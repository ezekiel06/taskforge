"""Helpers for tests that start the real app (uvicorn) in its own process.

Not a test file (no test_ prefix), so pytest does not collect it.
"""
import contextlib
import http.cookiejar
import re
import secrets
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request

from tests.conftest import ROOT, clean_env

EXIT_TIMEOUT_S = 60
# The real app with the fake directory (tests/fake_server.py): everything but AD is real.
APP_MODULE = "tests.fake_server:app"
STARTUP_TIMEOUT_S = 30


def free_port() -> int:
    """A local port with nothing listening on it (right now)."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def distinctive_password() -> str:
    """A random password nothing else could contain by chance, with characters that need
    quoting in a connection string, so a 'not in the output' check means something."""
    return f"Zx9-{secrets.token_hex(12)}-p@ss:w/rd?#%'\"<b>"


def password_forms(password: str) -> list[str]:
    """The ways a password could show up in output: as-is, URL-quoted, and the random core."""
    core = password.split("-")[1] if password.startswith("Zx9-") else password
    return [password, urllib.parse.quote(password, safe=""), urllib.parse.quote_plus(password), core]


def assert_no_password(output: str, *passwords: str) -> None:
    for pw in passwords:
        for form in password_forms(pw):
            # Never print the password itself in the failure message.
            assert form not in output, "a password appears in the output"


def run_app_until_exit(env: dict, timeout: float = EXIT_TIMEOUT_S, app_module: str = APP_MODULE) -> tuple[int | None, str]:
    """Start uvicorn with exactly these DB settings and wait for it to exit.

    Returns (exit code, combined stdout+stderr). If it is still running after `timeout`
    (it started successfully), it is stopped and the exit code is None.
    """
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", app_module, "--host", "127.0.0.1", "--port", str(free_port())],
        cwd=ROOT,
        env=clean_env() | env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        out, _ = proc.communicate(timeout=timeout)
        return proc.returncode, out
    except subprocess.TimeoutExpired:
        proc.kill()
        out, _ = proc.communicate()
        return None, out


@contextlib.contextmanager
def running_app(env: dict, app_module: str = APP_MODULE):
    """Run the app against the given database settings until the block ends; yields its URL."""
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", app_module, "--host", "127.0.0.1", "--port", str(port)],
        cwd=ROOT,
        env=clean_env() | env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + STARTUP_TIMEOUT_S
        while True:
            if proc.poll() is not None:
                raise AssertionError(f"app exited at startup with code {proc.returncode}")
            try:
                with urllib.request.urlopen(f"{url}/health", timeout=1) as r:
                    if r.status == 200:
                        break
            except OSError:
                pass
            if time.monotonic() > deadline:
                raise AssertionError(f"app did not start within {STARTUP_TIMEOUT_S}s")
            time.sleep(0.1)
        yield url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def logged_in_opener(url: str, username: str = "zeke"):
    """A urllib opener logged in to the app at url through its real login page (fake directory).
    Returns (opener, csrf_token) for posting forms."""
    from tests.fake_directory import PASSWORDS

    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    with opener.open(f"{url}/login", timeout=10) as r:
        token = re.search(r'name="csrf_token" value="([^"]+)"', r.read().decode()).group(1)
    body = urllib.parse.urlencode({"username": username, "password": PASSWORDS[username], "csrf_token": token})
    with opener.open(urllib.request.Request(f"{url}/login", data=body.encode()), timeout=10) as r:
        page = r.read().decode()  # urllib follows the 303 to the main page
    match = re.search(r'<meta name="csrf-token" content="([^"]+)">', page)
    assert match, "login through the real login page failed"
    return opener, match.group(1)
