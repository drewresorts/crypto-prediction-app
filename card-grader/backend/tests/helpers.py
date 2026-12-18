import io

import numpy as np
from PIL import Image


def synthetic_card(left, right, top, bottom, margin=True, rotate=0.0):
    """A 630x880 'card' with a yellow border of the given widths and noisy artwork."""
    card = Image.new("RGB", (630, 880), (240, 210, 60))
    art = np.random.default_rng(1).integers(0, 255, (880 - top - bottom, 630 - left - right, 3), dtype=np.uint8)
    card.paste(Image.fromarray(art), (left, top))
    if margin:
        img = Image.new("RGB", (900, 1200), (30, 30, 30))
        img.paste(card, (130, 160))
    else:
        img = card
    if rotate:
        img = img.rotate(rotate, fillcolor=(30, 30, 30))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=92)
    return buf.getvalue()
