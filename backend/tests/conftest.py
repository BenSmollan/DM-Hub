import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="dmc-test-")
os.environ["DMC_DATA_DIR"] = _TMP          # must be set before app.config is imported
os.environ["DMC_PHONE_MIC"] = "0"
os.environ["DMC_VOICE_ID"] = "0"           # keep tests fast; voice ID is exercised separately
os.environ["ANTHROPIC_API_KEY"] = ""
os.environ["DEEPGRAM_API_KEY"] = ""
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest  # noqa: E402

from app.db import init_engine, run_migrations  # noqa: E402


@pytest.fixture
def db_url(tmp_path):
    url = f"sqlite:///{tmp_path / 'test.db'}"
    run_migrations(url)
    init_engine(url)
    return url


@pytest.fixture
def client(tmp_path):
    from fastapi.testclient import TestClient

    from app.main import create_app

    app = create_app(f"sqlite:///{tmp_path / 'api.db'}", phone=False)
    with TestClient(app) as c:
        c.app_state = app.state
        yield c
