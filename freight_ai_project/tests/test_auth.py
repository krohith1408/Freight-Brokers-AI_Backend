import asyncio

import httpx
from fastapi.responses import JSONResponse

from app.auth import authenticate_headers
from app.config import settings
from app.main import AuthenticationMiddleware, app


def test_api_key_header_authentication(monkeypatch):
    monkeypatch.setattr(settings, "API_SECRET_KEY", "test-api-key")

    assert authenticate_headers({"x-api-key": "test-api-key"})["role"] == "ADMIN"
    assert authenticate_headers(httpx.Headers({"X-API-Key": " test-api-key "}))["role"] == "ADMIN"
    assert authenticate_headers({"X-API-Key": "wrong-key"}) is None
    assert authenticate_headers({}) is None


def test_swagger_openapi_exposes_api_key_authorization():
    schema = app.openapi()

    assert schema["components"]["securitySchemes"]["ApiKeyAuth"] == {
        "type": "apiKey",
        "in": "header",
        "name": "X-API-Key",
        "description": "Use the API_SECRET_KEY configured by the service operator.",
    }
    assert schema["paths"]["/api/v1/carriers"]["get"]["security"] == [{"ApiKeyAuth": []}]
    assert "security" not in schema["paths"]["/health"]["get"]


def test_authentication_middleware_accepts_key_and_rejects_missing_key(monkeypatch):
    monkeypatch.setattr(settings, "API_SECRET_KEY", "test-api-key")

    async def downstream(scope, receive, send):
        response = JSONResponse({"identity": scope["state"]["identity"]})
        await response(scope, receive, send)

    async def invoke(key):
        messages = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            messages.append(message)

        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
            "method": "GET", "scheme": "http", "path": "/api/v1/carriers",
            "raw_path": b"/api/v1/carriers", "query_string": b"",
            "headers": ([(b"x-api-key", key.encode())] if key else []),
            "client": ("test", 1), "server": ("test", 80), "state": {},
        }
        await AuthenticationMiddleware(downstream)(scope, receive, send)
        status = next(m["status"] for m in messages if m["type"] == "http.response.start")
        return status, scope

    rejected_status, _ = asyncio.run(invoke(""))
    accepted_status, accepted_scope = asyncio.run(invoke("test-api-key"))
    assert rejected_status == 401
    assert accepted_status == 200
    assert accepted_scope["state"]["identity"]["role"] == "ADMIN"
