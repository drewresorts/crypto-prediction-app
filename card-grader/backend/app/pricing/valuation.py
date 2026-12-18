"""Graded-value tables, grading cost and the "which service?" recommendation."""

from __future__ import annotations

import math
from typing import Dict, List, Optional

from app.grading.engine import SERVICES, label_order, label_value, load_config


def _psa10_multiplier(model: dict, raw: float) -> float:
    for row in model["psa10_by_raw_price"]:
        if raw <= row["max_raw"]:
            return row["mult"]
    return model["psa10_by_raw_price"][-1]["mult"]


def _era(model: dict, year: Optional[int]) -> dict:
    if not year:
        return {"g10": 1.0, "g9": 1.0, "name": "unknown"}
    for name in ("vintage", "classic"):
        row = model["era_adjust"][name]
        if year < row["before_year"]:
            return {"g10": row["g10"], "g9": row["g9"], "name": name}
    return {"g10": 1.0, "g9": 1.0, "name": "modern"}


def psa_ladder(raw_nm: float, year: Optional[int], pc: Optional[dict] = None) -> Dict[str, float]:
    """PSA value for each whole grade 1-10 (dollars)."""
    model = load_config("pricing_model.json")
    era = _era(model, year)
    floors = model["floors"]
    ladder: Dict[str, float] = {}
    for grade, mult in model["psa_multipliers"].items():
        if grade == "10":
            mult = _psa10_multiplier(model, raw_nm) * era["g10"]
        elif grade == "9":
            mult = mult * era["g9"]
        ladder[grade] = max(floors.get(grade, floors["default"]), raw_nm * mult)
    if pc:
        for grade, price in pc.get("generic", {}).items():
            if grade in ladder:
                ladder[grade] = price
        if pc.get("service", {}).get("PSA", {}).get("10"):
            ladder["10"] = pc["service"]["PSA"]["10"]
    # Keep the ladder monotonic: a higher grade never sells for less.
    for g in range(2, 11):
        ladder[str(g)] = max(ladder[str(g)], ladder[str(g - 1)])
    return ladder


def _psa_at(ladder: Dict[str, float], grade: float) -> float:
    grade = min(max(grade, 1.0), 10.0)
    lo, hi = int(math.floor(grade)), int(math.ceil(grade))
    if lo == hi:
        return ladder[str(lo)]
    return math.sqrt(ladder[str(lo)] * ladder[str(hi)])


def price_tables(raw_nm: float, year: Optional[int], pc: Optional[dict] = None) -> Dict[str, Dict[str, float]]:
    """Estimated sale price for every label of every service."""
    model = load_config("pricing_model.json")
    ladder = psa_ladder(raw_nm, year, pc)
    tables: Dict[str, Dict[str, float]] = {}
    pc_service = (pc or {}).get("service", {})
    generic_95 = (pc or {}).get("generic", {}).get("9.5")
    for service in SERVICES:
        factors = model["service_factors"].get(service, {})
        default = factors.get("default", 1.0)
        table: Dict[str, float] = {}
        for label in label_order(service):
            if label in pc_service.get(service, {}):
                table[label] = pc_service[service][label]
                continue
            if label == "9.5" and generic_95 and service != "PSA":
                table[label] = generic_95
                continue
            spec = factors.get(label)
            if spec:
                table[label] = ladder[spec[0]] * spec[1]
            elif service == "PSA":
                table[label] = _psa_at(ladder, label_value(label))
            else:
                table[label] = _psa_at(ladder, min(label_value(label), 10.0)) * default
        # Monotonic from worst to best label.
        order = label_order(service)
        for worse, better in zip(order[::-1], order[::-1][1:]):
            table[better] = max(table[better], table[worse])
        tables[service] = {k: round(v, 2) for k, v in table.items()}
    return tables


def raw_condition(score: float) -> dict:
    model = load_config("pricing_model.json")
    for row in model["raw_condition_factors"]:
        if score >= row["min_score"]:
            return row
    return model["raw_condition_factors"][-1]


def _after_fees(value: float) -> float:
    sell = load_config("services.json")["selling"]
    return max(0.0, value * (1.0 - sell["fee_pct"]) - sell["fee_fixed"])


def choose_tier(service: str, declared_value: float, cards_in_submission: int) -> Optional[dict]:
    """Cheapest open tier that covers the declared value (and the order size)."""
    tiers = load_config("services.json")["services"][service]["tiers"]
    usable = [t for t in tiers if t.get("status") != "paused" and t.get("min_cards", 1) <= cards_in_submission]
    covering = [t for t in usable if t["max_value"] >= declared_value]
    if not covering:
        covering = sorted(usable, key=lambda t: t["max_value"])[-1:]
    if not covering:
        return None
    return dict(sorted(covering, key=lambda t: t["price"])[0])


def shipping_per_card(cards_in_submission: int) -> float:
    ship = load_config("services.json")["shipping"]
    return ship["per_submission"] / max(1, cards_in_submission) + ship["per_card_handling"]


def evaluate(grade_results: Dict[str, dict], raw_nm: float, condition_score_point: float,
             year: Optional[int], pc: Optional[dict] = None, cards_in_submission: int = 1) -> dict:
    """Expected profit of grading with each service vs. selling raw."""
    tables = price_tables(raw_nm, year, pc)
    cond = raw_condition(condition_score_point)
    raw_value = raw_nm * cond["factor"]
    raw_net = _after_fees(raw_value)
    ship = shipping_per_card(cards_in_submission)
    services_cfg = load_config("services.json")["services"]

    options: List[dict] = []
    for service in SERVICES:
        probs = grade_results[service]["probabilities"]
        table = tables[service]
        ev = sum(p * table[label] for label, p in probs.items())
        ev_net = sum(p * _after_fees(table[label]) for label, p in probs.items())
        likely = grade_results[service]["most_likely"]
        declared = max(ev, table[likely])
        tier = choose_tier(service, declared, cards_in_submission)
        fee = tier["price"] if tier else float("nan")
        cost = fee + ship
        gain = ev_net - cost - raw_net
        p_loss = sum(p for label, p in probs.items() if _after_fees(table[label]) - cost < raw_net)
        options.append({
            "service": service,
            "service_name": services_cfg[service]["name"],
            "summary": services_cfg[service]["summary"],
            "tier": tier,
            "grading_fee": round(fee, 2),
            "shipping_per_card": round(ship, 2),
            "total_cost": round(cost, 2),
            "expected_sale_price": round(ev, 2),
            "expected_net_after_selling_fees": round(ev_net, 2),
            "expected_gain_vs_raw": round(gain, 2),
            "roi": round(gain / cost, 3) if cost else None,
            "probability_of_loss": round(p_loss, 3),
            "most_likely_grade": likely,
            "most_likely_grade_price": table[likely],
            "price_table": table,
        })

    ranked = sorted(options, key=lambda o: o["expected_gain_vs_raw"], reverse=True)
    best = ranked[0]
    worth_it = best["expected_gain_vs_raw"] > max(5.0, 0.05 * raw_value)
    fastest_good = None
    for opt in ranked[1:]:
        if not opt["tier"] or not best["tier"]:
            continue
        close = opt["expected_gain_vs_raw"] >= 0.85 * best["expected_gain_vs_raw"] > 0
        if close and opt["tier"]["turnaround_days"][1] < best["tier"]["turnaround_days"][1]:
            fastest_good = opt["service"]
            break

    return {
        "raw": {
            "near_mint_market_price": round(raw_nm, 2),
            "estimated_condition": cond["label"],
            "condition_factor": cond["factor"],
            "estimated_raw_value": round(raw_value, 2),
            "net_after_selling_fees": round(raw_net, 2),
        },
        "options": ranked,
        "recommendation": _recommendation_text(best, worth_it, fastest_good, raw_value),
        "recommended_service": best["service"] if worth_it else None,
        "price_source": "pricecharting" if pc else "model",
    }


def _recommendation_text(best: dict, worth_it: bool, faster: Optional[str], raw_value: float) -> dict:
    if not worth_it:
        return {
            "verdict": "Don't grade",
            "detail": ("Expected gain from the best option (%s, $%.2f) doesn't justify the fees and wait. "
                       "Sell or keep the card raw (about $%.2f)."
                       % (best["service"], best["expected_gain_vs_raw"], raw_value)),
        }
    tier = best["tier"] or {}
    days = tier.get("turnaround_days", ["?", "?"])
    detail = ("%s %s tier ($%.2f + ~$%.2f shipping). Most likely grade %s (~$%.2f). "
              "Expected gain over selling raw: $%.2f; chance of losing money: %.0f%%. Turnaround about %s-%s business days."
              % (best["service"], tier.get("name", ""), best["grading_fee"], best["shipping_per_card"],
                 best["most_likely_grade"], best["most_likely_grade_price"], best["expected_gain_vs_raw"],
                 best["probability_of_loss"] * 100, days[0], days[1]))
    if tier.get("status") == "verify":
        detail += " Check that this tier is currently open: %s." % tier.get("note", "status uncertain")
    if faster:
        detail += " %s is nearly as profitable and faster." % faster
    return {"verdict": "Grade with %s" % best["service"], "detail": detail}
