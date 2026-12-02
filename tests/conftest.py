"""Tests run against a throw-away database; the trained models/KB from the pipeline are used if present."""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["DB_PATH"] = str(Path(tempfile.mkdtemp()) / "test.db")
os.environ["LLM_ENABLED"] = "false"  # deterministic: no Ollama calls in tests
os.environ["A2A_MODE"] = "inproc"
os.environ["BLACKBOARD_A2A_BASE"] = ""
os.environ["LEGACY_FEATURES"] = "false"

import pytest  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def society():
    from app.agents.registry import build
    from app.seed import seed
    build()
    seed()
    yield


@pytest.fixture(autouse=True)
def fresh_login_limiter():
    """Every test client signs in from the same address; the brute-force limiter is a real feature, so reset it per
    test instead of letting earlier tests' logins count against later ones."""
    from app import security
    security.auth_limiter.hits.clear()
    yield
