import pytest

from app.vision.centering import measure_centering
from tests.helpers import synthetic_card


@pytest.mark.parametrize("borders", [(35, 35, 40, 40), (30, 40, 35, 45), (20, 50, 30, 50)])
def test_measures_known_borders(borders):
    left, right, top, bottom = borders
    res = measure_centering(synthetic_card(*borders))
    assert res is not None
    assert res.left == pytest.approx(left, abs=2)
    assert res.right == pytest.approx(right, abs=2)
    assert res.top == pytest.approx(top, abs=2)
    assert res.bottom == pytest.approx(bottom, abs=2)
    expected = max(max(left, right) / (left + right), max(top, bottom) / (top + bottom))
    assert res.worst_share == pytest.approx(expected, abs=0.02)


def test_tight_crop_uses_whole_image():
    res = measure_centering(synthetic_card(30, 40, 35, 45, margin=False))
    assert res is not None
    assert res.card_box == (0, 0, 629, 879)
    assert res.lr_label == "43/57"


def test_slight_rotation_still_close():
    res = measure_centering(synthetic_card(30, 40, 35, 45, rotate=1.0))
    assert res is not None
    assert res.lr_share == pytest.approx(40 / 70, abs=0.03)


def test_featureless_image_returns_none():
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (100, 100), (200, 200, 200)).save(buf, "PNG")
    assert measure_centering(buf.getvalue()) is None
