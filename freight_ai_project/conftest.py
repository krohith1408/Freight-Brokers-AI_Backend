"""Keep the test suite offline: no PostgreSQL, RabbitMQ or public OSRM needed."""
import os
import tempfile

_tmp = tempfile.mkdtemp(prefix="freight-tests-")
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/test.db"
os.environ["EMAIL_CELERY_ENABLED"] = "false"
os.environ["EMAIL_AUTO_SYNC_ENABLED"] = "false"

import httpx  # noqa: E402
import pytest  # noqa: E402

from app.config import settings  # noqa: E402

settings.UPLOAD_DIR = os.path.join(_tmp, "uploads")
os.makedirs(settings.UPLOAD_DIR, exist_ok=True)

# Recorded road miles for the lanes whose prices the tests assert, keyed by origin longitude.
_ROAD_MILES = {"-118": 1443.12, "-87": 964.17}
_real_get = httpx.get


def _fake_get(url, *args, **kwargs):
    if "/route/v1/driving/" in str(url):
        start = str(url).split("/driving/")[1]
        for prefix, miles in _ROAD_MILES.items():
            if start.startswith(prefix + "."):
                route = {"distance": miles * 1609.344, "duration": miles / 55 * 3600}
                return httpx.Response(200, request=httpx.Request("GET", url), json={"code": "Ok", "routes": [route]})
        raise httpx.ConnectError("network disabled in tests")
    return _real_get(url, *args, **kwargs)


@pytest.fixture(autouse=True)
def offline_routing(monkeypatch):
    monkeypatch.setattr(httpx, "get", _fake_get)
