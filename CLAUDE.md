# taskforge: rules for every agent

Read SPEC.md first. It is the source of truth. If a request conflicts with SPEC.md, stop and ask Zeke.

## How work flows
1. Plan: work starts from SPEC.md or a GitHub issue.
2. Build: work on a branch, never on main.
3. Test: every feature gets tests, including bad input. Run `pytest` before saying anything is done.
4. Review: hand the change to the `security-reviewer` and `code-reviewer` agents before asking Zeke to merge.
5. Ship: Zeke approves every merge and deploy. Agents never push to main, merge, or deploy on their own.

## Security rules (non-negotiable)
- Never put passwords, keys, or tokens in code or commit them. Use environment variables; document them in `.env.example` with fake values only.
- Never write to `.env` files.
- Validate all input with FastAPI/Pydantic models before it reaches the database.
- Use parameterized SQL only. Never build SQL by joining strings with user text.
- Let Jinja2 autoescape user text. Never mark user text as `|safe`.
- Add a new dependency only when needed, and say why.

## Working style
- Plain language in summaries. Define jargon on first use.
- Don't guess. If something isn't in SPEC.md, ask.
- Before changing a file Zeke wrote, copy it into `backups/`.
- Say what was verified (tests run, scans run) and what was not.

## Stack
Python, FastAPI, Jinja2 templates + small JavaScript (delete popup, drag-and-drop), Postgres 19 (via SQLAlchemy, tables by Alembic), Docker Compose locally, then k3s. k3s still runs the v1 SQLite setup until SPEC 7.1 phase 1B: do not rebuild or redeploy k3s from current code before then (the image needs Postgres settings k3s lacks; it would crash-loop).

## Database (Postgres, SPEC 7.1)
- Settings come only from env vars: `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_APP_USER`/`DB_APP_PASSWORD` (app), `DB_MIGRATION_USER`/`DB_MIGRATION_PASSWORD` (Alembic). Read in `app/settings.py`; no defaults.
- Local: `docker compose up -d db`, then once `docker compose run --rm create-users`, then `docker compose run --rm migrate`, then `docker compose up -d --build app`. Zeke's `.env` supplies the values; agents never read or write it.
- Table changes only through a new Alembic migration in `migrations/versions/`, run as the migration user. The app never runs migrations and must never use the superuser.
- `pytest` needs Docker running: `tests/conftest.py` starts a throwaway Postgres (random passwords, 127.0.0.1, random port). Never point tests at the Compose database.
- The Postgres image digest is the same in `compose.yaml`, `.github/workflows/ci.yml` and `tests/conftest.py`; change all three together.
