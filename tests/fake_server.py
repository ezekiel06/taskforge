"""The real app, wired to the fake directory, for tests that run it in its own process:
    python -m uvicorn tests.fake_server:app

Everything except the AD connection is the real app (app/main.py). Not part of the image:
the Dockerfile copies app/ and migrations/ only.
"""
from app import main
from app.directory import Directory
from tests.fake_directory import FakeDirectory

fake = FakeDirectory()
main.make_directory = lambda settings: Directory(settings, connect=fake.connect)
app = main.app
