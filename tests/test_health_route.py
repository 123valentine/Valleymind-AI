"""Lightweight verification for the chat connectivity health endpoint."""

import app as app_module


def test_health_route_is_minimal_and_no_store():
    client = app_module.app.test_client()
    resp = client.get("/api/health")

    assert resp.status_code == 200
    assert resp.get_json() == {"status": "ok"}
    assert resp.headers.get("Cache-Control") == "no-store"
    assert resp.headers.get("Access-Control-Allow-Origin") == "*"
    assert "GET" in resp.headers.get("Access-Control-Allow-Methods", "")


def test_health_route_echoes_web_and_webview_origins():
    client = app_module.app.test_client()

    web = client.get("/api/health", headers={"Origin": "https://valleymind.ai"})
    assert web.headers.get("Access-Control-Allow-Origin") == "https://valleymind.ai"
    assert "Origin" in web.headers.get("Vary", "")

    webview = client.get("/api/health", headers={"Origin": "null"})
    assert webview.headers.get("Access-Control-Allow-Origin") == "null"


def test_health_route_preflight():
    client = app_module.app.test_client()
    resp = client.options(
        "/api/health",
        headers={
            "Origin": "https://valleymind.ai",
            "Access-Control-Request-Method": "GET",
        },
    )

    assert resp.status_code in (200, 204)
    assert resp.headers.get("Cache-Control") == "no-store"
    assert resp.headers.get("Access-Control-Allow-Origin") == "https://valleymind.ai"
