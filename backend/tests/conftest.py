"""pytest 公共配置：在导入 app 之前用环境变量指向临时 SQLite 与临时数据目录。"""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile

BACKEND_DIR = pathlib.Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

_TMP = pathlib.Path(tempfile.mkdtemp(prefix="iw_test_"))
(_TMP / "data").mkdir(parents=True, exist_ok=True)

os.environ["APP_ENV"] = "test"
os.environ["SECRET_KEY"] = "test-secret-key-0123456789abcdef0123456789abcdef"
os.environ["DATABASE_URL"] = "sqlite:///" + str(_TMP / "data" / "test.db").replace("\\", "/")
os.environ["DATA_DIR"] = str(_TMP / "data")
os.environ["NOTIFY_CHANNELS"] = "console"
os.environ["FEISHU_WEBHOOK_URL"] = ""
os.environ["FEISHU_SECRET"] = ""
os.environ["WECOM_WEBHOOK_URL"] = ""
os.environ["LLM_API_KEY"] = "test-key"
os.environ["LLM_BASE_URL"] = "http://llm.invalid/v1"
os.environ["LLM_MODELS"] = '[{"id":"deepseek-flash","name":"Test Flash","tag":"Fast","description":"test"},{"id":"deepseek-v4-pro","name":"Test Pro","tag":"Pro","description":"test"}]'
os.environ["LLM_DEFAULT_MODEL"] = "deepseek-flash"
os.environ["LLM_MAX_RETRIES"] = "0"
os.environ["EMBEDDING_PROVIDER"] = "hash"
os.environ["SEED_HISTORY_DAYS"] = "45"
os.environ["REQUIRE_WORKER"] = "false"
os.environ["ALERT_COOLDOWN_MINUTES"] = "360"

import pytest  # noqa: E402

PASSWORDS = {"admin": "Admin@12345", "analyst": "Analyst@12345", "viewer": "Viewer@12345"}


@pytest.fixture(scope="session")
def seeded():
    from app.seed import seed

    return seed(verbose=False)


@pytest.fixture(scope="session")
def client(seeded):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        yield c


def login_headers(client, username: str) -> dict:
    resp = client.post("/api/auth/login", json={"username": username, "password": PASSWORDS[username]})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.fixture(scope="session")
def admin_headers(client):
    return login_headers(client, "admin")


@pytest.fixture(scope="session")
def analyst_headers(client):
    return login_headers(client, "analyst")


@pytest.fixture(scope="session")
def viewer_headers(client):
    return login_headers(client, "viewer")


def parse_sse(text: str) -> list[dict]:
    import json

    events = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("data:"):
            events.append(json.loads(line[5:].strip()))
    return events
