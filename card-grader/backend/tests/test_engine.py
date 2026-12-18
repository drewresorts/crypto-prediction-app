import pytest

from app.grading.engine import ConditionEstimate, label_value, point_grade, simulate


def test_distributions_sum_to_one():
    res = simulate(ConditionEstimate(9.0, 9.0, 9.0, 0.55, 0.6))
    for svc, r in res.items():
        assert sum(r["probabilities"].values()) == pytest.approx(1.0), svc
        assert r["most_likely"] in r["probabilities"]


def test_gem_card_is_likely_ten():
    est = ConditionEstimate(10, 10, 10, 0.505, 0.55, 0.2, 0.2, 0.2, 0.005, 0.01)
    res = simulate(est)
    assert res["PSA"]["point_estimate"] == "10"
    assert res["PSA"]["p_gem"] > 0.8
    assert point_grade("BGS", est) == "Black Label 10"


def test_centering_caps_psa():
    # Pristine corners/edges/surface but 70/30 centering: PSA tops out at 7.
    est = ConditionEstimate(10, 10, 10, 0.70, 0.6, 0.1, 0.1, 0.1, 0.002, 0.01)
    assert point_grade("PSA", est) == "7"
    res = simulate(est)
    assert all(label_value(lbl) <= 7 for lbl in res["PSA"]["probabilities"])


def test_worse_condition_never_grades_higher():
    good = simulate(ConditionEstimate(9.5, 9.5, 9.5, 0.52))
    worn = simulate(ConditionEstimate(7.0, 7.5, 7.0, 0.52))
    for svc in good:
        assert good[svc]["expected_grade"] > worn[svc]["expected_grade"], svc


def test_bgs_subgrades_reported():
    res = simulate(ConditionEstimate(9.5, 9.0, 9.5, 0.56))
    subs = res["BGS"]["subgrades"]
    assert set(subs) == {"centering", "corners", "edges", "surface"}
    assert subs["centering"] == 9.0
