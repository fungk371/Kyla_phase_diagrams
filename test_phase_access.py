"""Tests for the viewer / admin access rules (run from this folder: python -m pytest -q)."""
import pytest
from flask import Flask, jsonify

import phase_access


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("PHASE_ADMINS", "owner@pg.com")
    monkeypatch.setenv("PHASE_VIEWERS", "*")
    app = Flask(__name__)
    phase_access.install(app)
    for path in ("/", "/api/experiments", "/api/plan/save", "/api/upload/commit", "/api/names/apply"):
        app.add_url_rule(path, path, lambda: jsonify(ok=True), methods=["GET", "POST"])
    for path in ("/api/report", "/api/report/docx", "/api/factors"):
        app.add_url_rule(path, path, lambda: jsonify(ok=True), methods=["POST"])
    return app.test_client()


def test_viewer_can_analyze_but_not_change_data(client):
    viewer = {"X-User-Email": "someone@pg.com"}
    assert client.get("/api/experiments", headers=viewer).status_code == 200
    assert client.post("/api/report", headers=viewer).status_code == 200
    assert client.post("/api/report/docx", headers=viewer).status_code == 200
    for blocked in ("/api/plan/save", "/api/upload/commit", "/api/names/apply"):
        assert client.post(blocked, headers=viewer).status_code == 403


def test_owner_can_do_everything_and_strangers_are_blocked(client, monkeypatch):
    owner = {"X-User-Email": "owner@pg.com"}
    assert client.post("/api/upload/commit", headers=owner).status_code == 200
    monkeypatch.setenv("PHASE_VIEWERS", "")
    assert client.get("/api/experiments", headers={"X-User-Email": "someone@pg.com"}).status_code == 403
    assert client.get("/api/me", headers=owner).get_json() == {"email": "owner@pg.com", "role": "admin"}
