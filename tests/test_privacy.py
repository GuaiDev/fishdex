"""The privacy note must work before authentication, without opening user data."""

from fastapi.testclient import TestClient

from src.api.main import app


def test_privacy_is_public_html_without_database_access(monkeypatch):
    def no_database(*args, **kwargs):
        raise AssertionError("Privacy must not need the database")

    monkeypatch.setattr("src.storage.database.get_db", no_database)
    # No lifespan: the public document does not require application startup data.
    client = TestClient(app)
    response = client.get("/privacy")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "Privacy in FishDex" in response.text
    assert "Anthropic" in response.text
    assert "GPS tags" in response.text
    assert "operator" in response.text

