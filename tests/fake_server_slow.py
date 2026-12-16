"""The real app with the fake directory, where testuser2's bind takes 6 seconds (AT11):
    python -m uvicorn tests.fake_server_slow:app

Used by tests/test_ad_login_infra.py to show one slow login never stalls another user's page.
Not a test file (no test_ prefix). Never shipped in the image.
"""
import time

from tests import fake_server
from tests.fake_directory import FakeConnection

SLOW_S = 6.0
_bind = FakeConnection.bind


def _slow_bind(self, name: str, password: str) -> None:
    if name.lower().endswith("\\testuser2"):
        time.sleep(SLOW_S)
    _bind(self, name, password)


FakeConnection.bind = _slow_bind
app = fake_server.app
