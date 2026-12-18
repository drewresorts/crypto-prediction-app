"""End-to-end analysis: photos -> condition -> grade odds -> prices -> recommendation."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import List, Optional

from app.grading.engine import ConditionEstimate, condition_score, simulate
from app.pricing import market
from app.pricing.valuation import evaluate
from app.vision import ai_assessor
from app.vision.centering import measure_centering

log = logging.getLogger(__name__)

UNCERTAINTY_SIGMA = {"low": 0.4, "medium": 0.6, "high": 0.9}


@dataclass
class AnalyzeRequest:
    front: Optional[bytes] = None
    back: Optional[bytes] = None
    card_name: str = ""
    set_name: str = ""
    card_number: str = ""
    variant: str = ""
    raw_price: Optional[float] = None
    release_year: Optional[int] = None
    cards_in_submission: int = 1
    corners: Optional[float] = None
    edges: Optional[float] = None
    surface: Optional[float] = None
    centering_front: str = ""
    centering_back: str = ""
    use_ai: bool = True
    warnings: List[str] = field(default_factory=list)


def _clamp(x: float, lo: float = 1.0, hi: float = 10.0) -> float:
    return max(lo, min(hi, float(x)))


def parse_centering_text(text: str) -> Optional[float]:
    """'55/45' or '55/45, 60/40' (left/right, top/bottom) -> worst larger share."""
    import re
    vals = [ai_assessor.parse_ratio(m) for m in re.findall(r"\d+(?:\.\d+)?\s*/\s*\d+(?:\.\d+)?", text or "")]
    vals = [v for v in vals if v is not None]
    return max(vals) if vals else None


def _ai_worst(guess) -> Optional[float]:
    if guess is None:
        return None
    vals = [v for v in (ai_assessor.parse_ratio(guess.left_right), ai_assessor.parse_ratio(guess.top_bottom))
            if v is not None]
    return max(vals) if vals else None


def _centering_choice(override: str, measured, ai_val: Optional[float], side: str, warnings: List[str]):
    """Pick a centering value and its uncertainty: user > measured > AI > none."""
    manual = parse_centering_text(override) if override else None
    if manual is not None:
        return manual, 0.01, "entered"
    if measured is not None and measured.confidence >= 0.5:
        sigma = 0.01 + 0.03 * (1.0 - measured.confidence)
        if ai_val is not None and abs(ai_val - measured.worst_share) > 0.08:
            m, a = measured.worst_share * 100, ai_val * 100
            warnings.append("%s centering: photo measurement (%.0f/%.0f) and AI estimate (%.0f/%.0f) disagree; "
                            "check the overlay." % (side, m, 100 - m, a, 100 - a))
            sigma += 0.02
        return measured.worst_share, sigma, "measured"
    if measured is not None and ai_val is not None:
        w = measured.confidence
        return w * measured.worst_share + (1 - w) * ai_val, 0.04, "measured+ai"
    if ai_val is not None:
        return ai_val, 0.04, "ai"
    if measured is not None:
        return measured.worst_share, 0.05, "measured (low confidence)"
    return None, None, "unknown"


def analyze(req: AnalyzeRequest) -> dict:
    warnings = list(req.warnings)
    front_c = back_c = None
    if req.front:
        try:
            front_c = measure_centering(req.front)
        except Exception as exc:  # noqa: BLE001 - a bad image should not kill the whole report
            log.warning("front centering failed: %s", exc)
        if front_c is None:
            warnings.append("Couldn't measure front centering from the photo. Use a straight-on photo on a plain, "
                            "contrasting background, or enter centering by hand.")
    if req.back:
        try:
            back_c = measure_centering(req.back)
        except Exception as exc:  # noqa: BLE001
            log.warning("back centering failed: %s", exc)

    ai = None
    ai_status = "disabled"
    if req.use_ai and req.front:
        if ai_assessor.ai_enabled():
            hint = " ".join(p for p in [req.card_name, req.set_name, req.card_number, req.variant] if p)
            try:
                ai = ai_assessor.assess(req.front, req.back, hint)
                ai_status = "ok"
            except ai_assessor.AIError as exc:
                ai_status = "error"
                warnings.append("AI assessment unavailable: %s" % exc)
        else:
            ai_status = "no_credentials"
            warnings.append("AI assessment is off (no Anthropic credentials). Set the condition sliders yourself.")

    # --- condition estimate -------------------------------------------------
    base_sigma = 1.2
    sources = {}
    if ai is not None:
        base_sigma = UNCERTAINTY_SIGMA.get(ai.uncertainty, 0.6) + (0.3 if ai.image_quality == "poor" else 0.0)
    attrs = {}
    for name in ("corners", "edges", "surface"):
        manual = getattr(req, name)
        if manual is not None:
            attrs[name], attrs[name + "_sigma"], sources[name] = _clamp(manual), 0.5, "entered"
        elif ai is not None:
            attrs[name], attrs[name + "_sigma"], sources[name] = _clamp(getattr(ai, name).score), base_sigma, "ai"
        else:
            attrs[name], attrs[name + "_sigma"], sources[name] = 8.5, 1.2, "default"
    if all(sources[k] == "default" for k in ("corners", "edges", "surface")):
        warnings.append("No condition information for corners/edges/surface; assuming near mint (8.5) with wide "
                        "uncertainty.")
    if not req.back and sources["corners"] == "ai":
        # Back whitening is the #1 grade killer on Pokemon cards and we can't see it.
        attrs["corners"] = _clamp(attrs["corners"] - 0.25)
        attrs["edges"] = _clamp(attrs["edges"] - 0.25)
        attrs["corners_sigma"] += 0.2
        attrs["edges_sigma"] += 0.2
        warnings.append("No back photo: corners/edges were lowered slightly and uncertainty widened, since back "
                        "whitening can't be seen.")

    cf, cf_sigma, cf_src = _centering_choice(
        req.centering_front, front_c, _ai_worst(ai.front_centering if ai else None), "Front", warnings)
    if cf is None:
        cf, cf_sigma, cf_src = 0.56, 0.05, "default"
    cb, cb_sigma, cb_src = _centering_choice(
        req.centering_back, back_c, _ai_worst(ai.back_centering if ai else None), "Back", warnings)

    est = ConditionEstimate(
        corners=attrs["corners"], edges=attrs["edges"], surface=attrs["surface"],
        corners_sigma=attrs["corners_sigma"], edges_sigma=attrs["edges_sigma"], surface_sigma=attrs["surface_sigma"],
        centering_front=cf, centering_front_sigma=cf_sigma,
        centering_back=cb, centering_back_sigma=cb_sigma if cb_sigma else 0.04,
    )
    grades = simulate(est)
    score = float(condition_score(est.corners, est.edges, est.surface))

    # --- identify and price ------------------------------------------------
    ident = {
        "name": req.card_name or (ai.identity.name if ai else ""),
        "set_name": req.set_name or (ai.identity.set_name if ai else ""),
        "card_number": req.card_number or (ai.identity.card_number if ai else ""),
        "variant": req.variant or (ai.identity.variant if ai else ""),
    }
    matches = market.find_card(ident["name"], ident["set_name"], ident["card_number"]) if ident["name"] else []
    card = matches[0] if matches else None
    raw_nm, price_note = None, None
    if req.raw_price:
        raw_nm, price_note = float(req.raw_price), "entered by you"
    elif card:
        picked = market.pick_variant_price(card, ident["variant"])
        if picked:
            raw_nm = picked["price"]
            price_note = "TCGplayer market (%s), updated %s" % (picked["variant"], card.get("prices_updated"))
    year = req.release_year or (card or {}).get("release_year")
    if not year and ai is not None and ai.identity.year[:4].isdigit():
        year = int(ai.identity.year[:4])
    pc = None
    if ident["name"] and market.pricecharting_enabled():
        pc = market.pricecharting_prices(ident["name"], (card or {}).get("set_name") or ident["set_name"],
                                         ident["card_number"])
        if pc and raw_nm is None and pc["generic"].get("ungraded"):
            raw_nm, price_note = pc["generic"]["ungraded"], "PriceCharting ungraded average"

    valuation = None
    if raw_nm is not None and raw_nm > 0:
        valuation = evaluate(grades, raw_nm, score, year, pc, max(1, req.cards_in_submission))
        valuation["raw"]["price_source"] = price_note
    else:
        warnings.append("Couldn't find a market price for this card. Enter the card name/set/number or a raw "
                        "price to get value estimates and a recommendation.")

    return {
        "card": {
            "identified": ident,
            "ai_identity": ai.identity.model_dump() if ai else None,
            "match": card,
            "other_matches": matches[1:6],
            "release_year": year,
        },
        "condition": {
            "corners": round(est.corners, 2), "edges": round(est.edges, 2), "surface": round(est.surface, 2),
            "sigma": {"corners": round(est.corners_sigma, 2), "edges": round(est.edges_sigma, 2),
                      "surface": round(est.surface_sigma, 2)},
            "sources": sources,
            "condition_score": round(score, 2),
            "centering": {
                "front_worst_share": round(cf, 4), "front_source": cf_src,
                "back_worst_share": round(cb, 4) if cb is not None else None, "back_source": cb_src,
                "front_measurement": front_c.to_dict() if front_c else None,
                "back_measurement": back_c.to_dict() if back_c else None,
            },
            "ai": ai.model_dump() if ai else None,
            "ai_status": ai_status,
        },
        "grades": {svc: {k: v for k, v in res.items() if k != "probabilities"} for svc, res in grades.items()},
        "valuation": valuation,
        "pricecharting": pc,
        "warnings": warnings,
        "disclaimer": ("Rough estimate from photos. Real grades depend on details photos can't show, and grading fees, "
                       "turnaround and market prices change often - verify before submitting or selling."),
    }
