# taskforge

A small to-do app used as the pilot for an agent-driven software development lifecycle (SDLC).
See SPEC.md for what it does and CLAUDE.md for the rules agents follow.

## Run it (Windows Command Prompt)
    py -m venv .venv
    .venv\Scripts\activate.bat
    pip install -r requirements-dev.txt
    python -m playwright install chromium
    pytest
    uvicorn app.main:app --reload
Then open http://127.0.0.1:8000
