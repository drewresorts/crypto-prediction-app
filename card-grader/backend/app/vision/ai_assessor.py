"""Card identification and condition assessment with Claude vision.

Claude looks at the front (and optional back) photo, identifies the card and
scores corners, edges and surface. Output is constrained to a JSON schema with
structured outputs, then validated with Pydantic.

Needs Anthropic credentials (ANTHROPIC_API_KEY, or a profile from
`ant auth login`). Without them the app still works from the measured
centering plus the user's own condition inputs.
"""

from __future__ import annotations

import base64
import io
import logging
import os
from typing import List, Optional

import anthropic
from PIL import Image
from pydantic import BaseModel, ValidationError

log = logging.getLogger(__name__)

MODEL = os.getenv("CLAUDE_MODEL", "claude-opus-5-5")
MAX_IMAGE_SIDE = 1568  # larger images are downscaled by the API anyway


class CardIdentity(BaseModel):
    name: str
    set_name: str
    card_number: str
    variant: str
    language: str
    year: str
    confidence: float


class Attribute(BaseModel):
    score: float
    notes: str


class Defect(BaseModel):
    side: str
    location: str
    kind: str
    severity: str


class CenteringGuess(BaseModel):
    left_right: str
    top_bottom: str


class AIAssessment(BaseModel):
    identity: CardIdentity
    image_quality: str
    image_issues: List[str]
    corners: Attribute
    edges: Attribute
    surface: Attribute
    front_centering: CenteringGuess
    back_centering: CenteringGuess
    defects: List[Defect]
    authenticity_concerns: List[str]
    overall_notes: str
    uncertainty: str


def _schema() -> dict:
    def obj(props: dict) -> dict:
        return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}

    s = {"type": "string"}
    n = {"type": "number"}
    attribute = obj({"score": n, "notes": s})
    centering = obj({"left_right": s, "top_bottom": s})
    return obj({
        "identity": obj({"name": s, "set_name": s, "card_number": s, "variant": s, "language": s,
                         "year": s, "confidence": n}),
        "image_quality": {"type": "string", "enum": ["good", "fair", "poor"]},
        "image_issues": {"type": "array", "items": s},
        "corners": attribute,
        "edges": attribute,
        "surface": attribute,
        "front_centering": centering,
        "back_centering": centering,
        "defects": {"type": "array", "items": obj({
            "side": {"type": "string", "enum": ["front", "back"]},
            "location": s,
            "kind": s,
            "severity": {"type": "string", "enum": ["minor", "moderate", "major"]},
        })},
        "authenticity_concerns": {"type": "array", "items": s},
        "overall_notes": s,
        "uncertainty": {"type": "string", "enum": ["low", "medium", "high"]},
    })


SYSTEM_PROMPT = """You are an experienced trading-card grader assessing a Pokemon card from photos, as a \
pre-screen before the owner pays to submit it to PSA, CGC, Beckett, SGC or TAG.

Identify the card: Pokemon/trainer name as printed, the English set name, the collector number as printed \
(e.g. "4/102" or "199/165"), the printing variant (one of: holofoil, reverseHolofoil, normal, \
1stEditionHolofoil, 1stEditionNormal, unlimitedHolofoil), language, and the release year. Use an empty string \
for anything you cannot read. Confidence is 0-1.

Score corners, edges and surface on a 1-10 scale in 0.5 steps, judged like Beckett sub-grades:
10 = flawless even under magnification; 9.5 = gem mint, at most one tiny flaw visible only on close \
inspection; 9 = mint, a couple of minor flaws (a speck of whitening, a faint print line); 8.5-8 = near \
mint-mint, light whitening on a few corners or edges, minor surface scratches; 7-6 = clear wear, noticeable \
whitening, light scuffs; 5-4 = rounded corners, heavy whitening, creases starting; 3 or below = creases, \
bends, tears, heavy damage. Judge corners and edges on both sides when a back photo is given; whitening on \
Pokemon card backs (blue border) is the most common reason cards miss a 10. Surface covers scratches, \
scuffs, print lines, holo scratches, dents, indentations, stains and fingerprints.

Be calibrated, not generous: photos hide flaws, so if a region is blurry, glare-covered or out of frame, \
say so in image_issues and raise uncertainty rather than assuming it is perfect.

Estimate centering as border ratios like "55/45" (left/right and top/bottom), front and back. Use "" for \
the back if there is no back photo.

List each visible defect with side, location (e.g. "top-left corner"), kind and severity. Note anything \
that suggests the card is fake, trimmed, recoloured or resealed under authenticity_concerns. Keep notes short."""


def ai_enabled() -> bool:
    if os.getenv("CARD_GRADER_DISABLE_AI"):
        return False
    if os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN") or os.getenv("ANTHROPIC_PROFILE"):
        return True
    return os.path.isdir(os.path.expanduser("~/.config/anthropic"))


def _image_block(data: bytes) -> dict:
    img = Image.open(io.BytesIO(data))
    img = img.convert("RGB")
    if max(img.size) > MAX_IMAGE_SIDE:
        img.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92)
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                        "data": base64.standard_b64encode(buf.getvalue()).decode("ascii")}}


class AIError(RuntimeError):
    pass


def assess(front: bytes, back: Optional[bytes] = None, hint: str = "") -> AIAssessment:
    """Ask Claude to identify and assess the card. Raises AIError on failure."""
    content: list = [{"type": "text", "text": "Front of the card:"}, _image_block(front)]
    if back:
        content += [{"type": "text", "text": "Back of the card:"}, _image_block(back)]
    request = "Assess this card for grading."
    if hint:
        request += " The owner says it is: %s (verify against the image)." % hint
    if not back:
        request += " No back photo was provided."
    content.append({"type": "text", "text": request})

    client = anthropic.Anthropic()
    try:
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": content}],
            thinking={"type": "adaptive"},
            output_config={"effort": "high", "format": {"type": "json_schema", "schema": _schema()}},
            # If a safety classifier declines, let the API re-run on its recommended fallback model.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except anthropic.AuthenticationError as exc:
        raise AIError("Anthropic credentials were rejected: %s" % exc.message) from exc
    except anthropic.RateLimitError as exc:
        raise AIError("Anthropic rate limit reached; try again shortly.") from exc
    except anthropic.APIStatusError as exc:
        raise AIError("Anthropic API error %s: %s" % (exc.status_code, exc.message)) from exc
    except anthropic.APIConnectionError as exc:
        raise AIError("Could not reach the Anthropic API: %s" % exc) from exc

    if response.stop_reason == "refusal":
        raise AIError("The model declined to assess this image.")
    if response.stop_reason == "max_tokens":
        raise AIError("The assessment was cut off before it finished.")
    text = next((b.text for b in response.content if b.type == "text"), None)
    if not text:
        raise AIError("The model returned no assessment.")
    try:
        return AIAssessment.model_validate_json(text)
    except ValidationError as exc:
        raise AIError("Could not parse the assessment: %s" % exc) from exc


def parse_ratio(value: str) -> Optional[float]:
    """'55/45' -> 0.55 (larger share). Returns None if unparseable."""
    try:
        a, b = [float(x) for x in value.replace(" ", "").split("/")[:2]]
    except (ValueError, AttributeError):
        return None
    if a <= 0 and b <= 0:
        return None
    return max(a, b) / (a + b)
