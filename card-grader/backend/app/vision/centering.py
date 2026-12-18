"""Measure card centering from a photo or scan.

1. Find the card: compare every pixel to the background colour sampled at the
   image frame (or use the alpha channel when the image has one).
2. Sample the border colour just inside each card edge.
3. Walk inward along many scan lines on each side until the colour stops
   matching the border; the median distance is that side's border width.

Works best on a flat, straight-on photo against a plain contrasting
background, or a flatbed scan. Results come with a confidence value so the
grading model widens its uncertainty when the measurement is shaky.
"""

from __future__ import annotations

import io
from dataclasses import asdict, dataclass
from typing import Dict, Optional, Tuple

import numpy as np
from PIL import Image, ImageOps

CARD_ASPECT = 63.0 / 88.0  # width / height of a standard Pokemon card
MAX_SIDE = 1400


@dataclass
class CenteringResult:
    left: float
    right: float
    top: float
    bottom: float
    lr_share: float          # larger share of the left/right axis, 0.5-1.0
    tb_share: float
    worst_share: float
    lr_label: str            # e.g. "55/45"
    tb_label: str
    confidence: float        # 0-1
    card_box: Tuple[int, int, int, int]   # x0, y0, x1, y1 in the analysed image
    inner_box: Tuple[int, int, int, int]
    image_size: Tuple[int, int]
    notes: list

    def to_dict(self) -> dict:
        return asdict(self)


def load_image(data: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(data))
    img = ImageOps.exif_transpose(img)
    if max(img.size) > MAX_SIDE:
        scale = MAX_SIDE / float(max(img.size))
        img = img.resize((int(img.width * scale), int(img.height * scale)), Image.LANCZOS)
    return img


def _longest_run(mask: np.ndarray) -> Tuple[int, int]:
    best, start = (0, len(mask) - 1), None
    best_len = 0
    for i, v in enumerate(list(mask) + [False]):
        if v and start is None:
            start = i
        elif not v and start is not None:
            if i - start > best_len:
                best_len, best = i - start, (start, i - 1)
            start = None
    return best if best_len else (0, len(mask) - 1)


def find_card(rgb: np.ndarray, alpha: Optional[np.ndarray] = None) -> Tuple[Tuple[int, int, int, int], list]:
    h, w, _ = rgb.shape
    notes = []
    if alpha is not None and (alpha < 128).mean() > 0.0005:
        fg = alpha >= 128
    else:
        frame = max(2, int(0.02 * min(h, w)))
        border_px = np.concatenate([rgb[:frame].reshape(-1, 3), rgb[-frame:].reshape(-1, 3),
                                    rgb[:, :frame].reshape(-1, 3), rgb[:, -frame:].reshape(-1, 3)])
        bg = np.median(border_px, axis=0)
        spread = np.median(np.abs(border_px - bg), axis=0).mean()
        dist = np.sqrt(((rgb - bg) ** 2).sum(axis=2))
        fg = dist > max(35.0, 4.0 * spread + 20.0)
        if fg.mean() > 0.95:
            notes.append("card fills the frame; treating the whole image as the card")
            return (0, 0, w - 1, h - 1), notes
    rows = fg.mean(axis=1) > 0.4
    cols = fg.mean(axis=0) > 0.4
    y0, y1 = _longest_run(rows)
    x0, x1 = _longest_run(cols)
    area = (x1 - x0 + 1) * (y1 - y0 + 1) / float(h * w)
    image_is_card = abs(w / float(h) - CARD_ASPECT) / CARD_ASPECT < 0.05
    thin_margins = max(x0 / float(w), (w - 1 - x1) / float(w), y0 / float(h), (h - 1 - y1) / float(h)) < 0.09
    if image_is_card and (area < 0.5 or thin_margins):
        # The frame we sampled as "background" is really the card's own border:
        # the image is a tight crop or a scan of just the card.
        notes.append("image looks tightly cropped to the card; using the full image as the card outline")
        return (0, 0, w - 1, h - 1), notes
    return (x0, y0, x1, y1), notes


def _side_width(strip: np.ndarray, border_color: np.ndarray, threshold: float,
                max_depth: int) -> Optional[Tuple[int, float]]:
    """Border width for one side.

    strip: (n_lines, depth, 3) pixels ordered from the card edge inward. We build
    a profile of how many scan lines have left the border colour at each depth
    and take the first depth where most lines have left it *and stay out*. Text
    printed on the border (set numbers, copyright lines) only covers some lines
    for a few pixels, so it does not trigger the edge.
    """
    dist = np.sqrt(((strip[:, :max_depth].astype(float) - border_color) ** 2).sum(axis=2))
    off = dist > threshold
    frac = off.mean(axis=0)
    window = max(4, int(0.04 * max_depth))
    if frac.size <= window:
        return None
    sustained = np.convolve(frac, np.ones(window) / window, mode="valid")
    hits = np.flatnonzero((frac[:sustained.size] > 0.6) & (sustained > 0.7))
    if not hits.size:
        return None
    edge = int(hits[0])
    # spread: how far individual lines disagree with the profile edge
    per_line = []
    for line in off[:, max(0, edge - window):edge + window]:
        idx = np.flatnonzero(line)
        if idx.size:
            per_line.append(max(0, edge - window) + int(idx[0]))
    spread = float(np.median(np.abs(np.array(per_line) - edge))) if per_line else float(window)
    return edge, spread


def _share(a: float, b: float) -> float:
    total = a + b
    return 0.5 if total <= 0 else max(a, b) / total


def _label(a: float, b: float) -> str:
    total = a + b
    if total <= 0:
        return "50/50"
    first = int(round(100.0 * a / total))
    return "%d/%d" % (first, 100 - first)


def measure_centering(data: bytes) -> Optional[CenteringResult]:
    img = load_image(data)
    alpha = np.asarray(img.convert("RGBA"))[:, :, 3] if img.mode in ("RGBA", "LA", "PA") else None
    rgb = np.asarray(img.convert("RGB")).astype(float)
    (x0, y0, x1, y1), notes = find_card(rgb, alpha)
    cw, ch = x1 - x0 + 1, y1 - y0 + 1
    if cw < 120 or ch < 160:
        return None
    aspect = cw / float(ch)
    aspect_err = abs(aspect - CARD_ASPECT) / CARD_ASPECT
    if aspect_err > 0.08:
        notes.append("card outline aspect %.3f differs from a standard card (%.3f); photo may be tilted or cropped"
                     % (aspect, CARD_ASPECT))
    card = rgb[y0:y1 + 1, x0:x1 + 1]
    inset = max(2, int(0.012 * cw))
    sample = max(2, int(0.012 * cw))
    border_px = np.concatenate([
        card[int(ch * .25):int(ch * .75), inset:inset + sample].reshape(-1, 3),
        card[int(ch * .25):int(ch * .75), cw - inset - sample:cw - inset].reshape(-1, 3),
        card[inset:inset + sample, int(cw * .25):int(cw * .75)].reshape(-1, 3),
        card[ch - inset - sample:ch - inset, int(cw * .25):int(cw * .75)].reshape(-1, 3),
    ])
    border_color = np.median(border_px, axis=0)
    border_spread = np.median(np.sqrt(((border_px - border_color) ** 2).sum(axis=1)))
    threshold = max(28.0, 3.0 * border_spread + 18.0)

    lines_y = np.linspace(ch * 0.2, ch * 0.8, 40).astype(int)
    lines_x = np.linspace(cw * 0.2, cw * 0.8, 40).astype(int)
    depth_x, depth_y = int(cw * 0.22), int(ch * 0.22)
    strips = {
        "left": card[lines_y, inset:inset + depth_x],
        "right": card[lines_y, cw - 1 - inset:cw - 1 - inset - depth_x:-1],
        "top": card[inset:inset + depth_y, lines_x].transpose(1, 0, 2),
        "bottom": card[ch - 1 - inset:ch - 1 - inset - depth_y:-1, lines_x].transpose(1, 0, 2),
    }
    widths: Dict[str, float] = {}
    spreads = []
    for side, strip in strips.items():
        depth = depth_x if side in ("left", "right") else depth_y
        res = _side_width(strip, border_color, threshold, depth)
        if res is None:
            return None
        widths[side] = res[0] + inset
        spreads.append(res[1])

    lr, tb = _share(widths["left"], widths["right"]), _share(widths["top"], widths["bottom"])
    mean_border = np.mean(list(widths.values()))
    confidence = 1.0
    confidence -= min(0.5, aspect_err * 4.0)
    confidence -= min(0.4, (np.mean(spreads) / max(mean_border, 1.0)) * 2.0)
    for a, b in (("left", "right"), ("top", "bottom")):
        ratio = max(widths[a], widths[b]) / max(1.0, min(widths[a], widths[b]))
        if ratio > 2.0:
            notes.append("%s/%s borders differ by %.1fx; either badly off-center or the art blends into the border "
                         "(common on full-art cards) - double-check by eye" % (a, b, ratio))
            confidence -= 0.3
    if mean_border < 0.015 * cw:
        notes.append("borders look very thin; full-art or borderless card? centering is approximate")
        confidence -= 0.3
    inner = (int(x0 + widths["left"]), int(y0 + widths["top"]),
             int(x1 - widths["right"]), int(y1 - widths["bottom"]))
    return CenteringResult(
        left=float(widths["left"]), right=float(widths["right"]),
        top=float(widths["top"]), bottom=float(widths["bottom"]),
        lr_share=round(lr, 4), tb_share=round(tb, 4), worst_share=round(max(lr, tb), 4),
        lr_label=_label(widths["left"], widths["right"]), tb_label=_label(widths["top"], widths["bottom"]),
        confidence=round(float(np.clip(confidence, 0.05, 1.0)), 2),
        card_box=(int(x0), int(y0), int(x1), int(y1)), inner_box=inner,
        image_size=(int(rgb.shape[1]), int(rgb.shape[0])), notes=notes,
    )
