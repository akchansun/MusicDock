from pathlib import Path

from fastapi.testclient import TestClient

from musicdock.account_sync import TOKEN_RE, clear_account, load_account, save_account
from musicdock.api import create_app


def test_account_file_roundtrip(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("musicdock.account_sync.HOME_DIR", tmp_path)
    token = "a" * 43
    assert TOKEN_RE.fullmatch(token)
    save_account(token, "测试用户", 7)
    loaded = load_account()
    assert loaded["display_name"] == "测试用户"
    assert loaded["user_id"] == 7
    clear_account()
    assert load_account() == {}


def test_account_me_when_logged_out(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("musicdock.account_sync.HOME_DIR", tmp_path)
    app = create_app()
    with TestClient(app) as client:
        payload = client.get("/api/account/me").json()
        assert payload["logged_in"] is False
        missing = client.get("/api/account/favorites")
        assert missing.status_code == 401
        page = client.get("/app-return?port=8765")
        assert page.status_code == 200
        assert "正在回到音乐坞" in page.text
        bad = client.get("/api/account/claim?token=bad")
        assert bad.status_code == 400
        assert "同步凭证无效" in bad.text
