from app.grading.engine import ConditionEstimate, label_order, simulate
from app.pricing.valuation import choose_tier, evaluate, price_tables


def test_price_tables_monotonic():
    tables = price_tables(120.0, 2023)
    for svc, table in tables.items():
        order = label_order(svc)
        values = [table[label] for label in order]
        assert values == sorted(values, reverse=True), svc


def test_vintage_premium():
    modern = price_tables(100.0, 2023)["PSA"]["10"]
    vintage = price_tables(100.0, 1999)["PSA"]["10"]
    assert vintage > 3 * modern


def test_pricecharting_overrides():
    pc = {"generic": {"9": 410.0, "ungraded": 150.0}, "service": {"PSA": {"10": 1500.0}, "CGC": {"10": 700.0}}}
    tables = price_tables(150.0, 2023, pc)
    assert tables["PSA"]["10"] == 1500.0
    assert tables["PSA"]["9"] == 410.0
    assert tables["CGC"]["10"] == 700.0


def test_choose_tier_covers_value_and_skips_bulk_minimum():
    assert choose_tier("PSA", 1200, 1)["name"] == "Priority"
    assert choose_tier("CGC", 100, 1)["name"] == "Economy"
    assert choose_tier("CGC", 100, 30)["name"].startswith("Bulk")


def test_cheap_card_not_worth_grading():
    grades = simulate(ConditionEstimate(9.0, 9.0, 9.0, 0.55))
    res = evaluate(grades, 0.50, 9.0, 2023)
    assert res["recommended_service"] is None
    assert res["recommendation"]["verdict"] == "Don't grade"


def test_valuable_gem_worth_grading():
    grades = simulate(ConditionEstimate(9.5, 9.5, 9.5, 0.52, 0.55, 0.3, 0.3, 0.3))
    res = evaluate(grades, 300.0, 9.5, 2023, cards_in_submission=5)
    assert res["recommended_service"] is not None
    best = res["options"][0]
    assert best["expected_gain_vs_raw"] > 0
    assert best["total_cost"] == best["grading_fee"] + best["shipping_per_card"]
