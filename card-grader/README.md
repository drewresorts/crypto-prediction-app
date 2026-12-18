# Card Grade Estimator (Pokémon TCG)

Upload photos of a Pokémon card and get:

- **A rough grade estimate for each major grader**: PSA, CGC, Beckett (BGS, with sub-grades), SGC and TAG. You get a probability for each grade rather than a single number ("PSA: 62% a 9, 25% a 10").
- **A recommendation on which service to use**, or a "don't grade". It's based on the expected sale price at each grade minus the grading fee, shipping and selling fees, compared with selling the card raw.
- **Approximate value**: the raw near-mint market price, the likely raw value of *your* copy given its condition, and an estimated sale price for every grade at every service.

It's a pre-screen to help decide what's worth submitting. It doesn't replace a grader.

## How it works

| Step | What happens |
|---|---|
| Centering | Measured from the photo (`app/vision/centering.py`). The app finds the card's outline, then the inner frame, and computes left/right and top/bottom ratios. The UI draws the detected boxes on your photo so you can check them. |
| Corners, edges, surface | Claude (vision) scores each one on a 1–10 sub-grade scale, lists defects, identifies the card and flags authenticity concerns (`app/vision/ai_assessor.py`). Without an API key you set these with sliders. |
| Grade odds | Each grader's rules are applied: centering caps (e.g. PSA 10 needs ≤55/45 front, ≤75/25 back), how the worst flaw limits the grade, BGS sub-grade math including Black Label, and Pristine 10 labels. A Monte Carlo run over our own uncertainty plus grader-to-grader variation gives the probabilities (`app/grading/engine.py`, rules in `app/config/grading_standards.json`). |
| Prices | The raw market price comes from the free Pokémon TCG API (TCGplayer market price). Graded prices come from PriceCharting if you have a token. Otherwise they're estimated from the raw price using typical graded premiums, with extra weight for vintage cards (`app/config/pricing_model.json`). |
| Recommendation | For each service: expected net sale − (cheapest open tier that covers the card's value + shipping), compared with selling raw. The table also shows the chance of ending up worse off than selling raw (`app/pricing/valuation.py`). |

Grading fees are in `app/config/services.json`, gathered from late-2026 fee guides. **These change often.** PSA paused and reopened its Value tiers in 2026, and Beckett's cheaper tiers were reported paused. Tiers marked `verify` need checking on the grader's own site. Edit the JSON to update fees, turnaround times, shipping or selling fees.

## Run it

```bash
cd card-grader/backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
ant auth login            # or: export ANTHROPIC_API_KEY=...   (optional, enables AI assessment)
export PRICECHARTING_TOKEN=...   # optional, real graded sale prices
uvicorn app.main:app --reload
```

Open http://localhost:8000.

With Docker: `cd card-grader && docker compose up --build`. It passes `ANTHROPIC_API_KEY`, `PRICECHARTING_TOKEN` and `POKEMONTCG_API_KEY` through from your shell.

| Variable | Needed? | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` (or an `ant auth login` profile) | Optional | Claude vision: card ID and corner/edge/surface grading. Uses `claude-opus-5-5`; override with `CLAUDE_MODEL`. |
| `PRICECHARTING_TOKEN` | Optional (paid) | Recent graded sale prices by grade and company (PSA 10, BGS 10/Black Label, CGC 10/Pristine, SGC 10, TAG 10, grades 1–9.5). |
| `POKEMONTCG_API_KEY` | Optional | Higher rate limit on api.pokemontcg.io. |
| `CARD_GRADER_DISABLE_AI` | Optional | Set to turn off AI calls even when credentials exist. |

## Photo tips

- Lay the card flat on a plain, dark, non-reflective background and shoot straight down.
- Use even light with no glare; glare hides scratches and inflates the surface score.
- Leave about a finger-width of background around the card, or upload a tight scan of just the card.
- Include the **back**. Back-edge whitening is the most common reason Pokémon cards miss a 10. Without a back photo the app lowers corners and edges slightly and widens its uncertainty.
- Full-art and borderless cards are hard to measure automatically. If the overlay looks wrong, type the centering in by hand (e.g. `55/45, 52/48`).

## API

- `POST /api/analyze`: multipart form with `front` (required) and `back` images. Optional fields: `card_name`, `set_name`, `card_number`, `variant`, `raw_price`, `cards_in_submission`, `corners`, `edges`, `surface` (1–10), `centering_front`, `centering_back` (e.g. `55/45`) and `use_ai`.
- `POST /api/estimate`: JSON, no photos; your own condition read. For example: `{"card_name": "Charizard ex", "set_name": "151", "card_number": "199/165", "corners": 9.5, "edges": 9, "surface": 9.5, "centering_front": "53/47"}`.
- `GET /api/cards/search?name=&set_name=&number=`: card lookup.
- `GET /api/services`: the fee schedule in use.
- `GET /api/health`: shows whether AI and PriceCharting are configured.

## Tests

```bash
cd card-grader/backend
pip install -r requirements-dev.txt
pytest -q
```

Tests run offline. Network lookups and the Claude client are mocked.

## Limitations

- Photos can't show everything a grader sees under magnification and angled light: fine surface scratches, slight print lines, light dents, trimming. Treat the estimates as odds, not promises.
- Without PriceCharting data, graded prices are model estimates. Premiums for specific cards, especially vintage and chase cards, can be far higher or lower. Check recent sold listings before you submit.
- The grader rules are approximations of published standards plus each company's known tendencies (e.g. CGC is strict on surface, TAG is strict and machine-measured). Calibrate `grading_standards.json` against your own submission results over time.
