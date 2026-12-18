import os
import sys

import pytest

# The repo-wide CI job runs plain `pytest` without this app's dependencies;
# skip cleanly there. The card-grader workflow installs them and runs everything.
for _mod in ("numpy", "PIL", "fastapi", "httpx", "anthropic"):
    pytest.importorskip(_mod)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """Keep tests off the network and away from real credentials."""
    from app.pricing import market

    monkeypatch.setenv("CARD_GRADER_DISABLE_AI", "1")
    monkeypatch.delenv("PRICECHARTING_TOKEN", raising=False)
    monkeypatch.setattr(market, "find_card", lambda *a, **k: [])
    yield
