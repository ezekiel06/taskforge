# taskforge

taskforge is a small, single-user to-do list that runs in a web browser. The app itself is
deliberately simple: it is the test subject for the real project, a repeatable **agent-driven
software development lifecycle** (SDLC: the steps code goes through from idea to running
software), where AI coding agents do the building and a human approves every merge and deploy.

The written spec is [SPEC.md](SPEC.md). The rules every agent follows are in [CLAUDE.md](CLAUDE.md).

> **How this code was made.** The code, tests, workflows and docs in this repo were written by
> AI agents (Claude Code) under Zeke Horton's direction. Zeke set the requirements and made
> every decision recorded in SPEC.md (the text was drafted by AI from his answers), checked each
> feature in a real browser, and approved every merge and deploy. Code review was done by AI
> review agents. The point of the project is to show that process working with guardrails, not
> to claim hand-written code.

---

## Features

- **Add a task**: a short line of text (1 to 200 characters) plus optional notes (up to 2,000).
- **Mark done / not done**: done tasks move to a separate "Completed" list, with their text crossed out.
- **Edit** a task's text and notes on its own edit page (Save or Cancel).
- **Delete** a task, after a browser popup asks "Are you sure?".
- **Reorder** open tasks by dragging and dropping them; the order is saved.
- **Everything on one page**, with an "All tasks are done." message once every task is completed.
- **Tasks are saved** in a database file, so they survive a restart.
- A `/health` address that answers `{"status":"ok"}`, used by the automated Docker check.

Built with Python, [FastAPI](https://fastapi.tiangolo.com/) (a web framework that also checks
incoming data), Jinja2 templates (the server builds each HTML page), a small amount of
JavaScript (the delete popup and drag-and-drop), and SQLite (a database stored in one file).

---

## How the agent-driven SDLC works

```
SPEC.md  ->  agents build on a branch  ->  CI checks on the pull request  ->  Zeke approves the merge
```

### 1. Spec
[SPEC.md](SPEC.md) is the source of truth: features, what is out of scope, the tech stack,
security rules and a decisions log. It is versioned (currently v1.5), and Zeke approves each new
version. If a request conflicts with the spec, agents stop and ask instead of guessing.

### 2. Agents
Work is done on a **branch** (a separate copy of the code where changes are made), never directly
on `main`, then offered back as a **pull request** (a proposed change that can be checked and
reviewed before it is merged into `main`). Three project agents are defined in
[`.claude/agents/`](.claude/agents/):

| Agent | What it does | Can it edit files? |
|---|---|---|
| `test-writer` | Writes and runs `pytest` (Python's test runner) tests for each feature: normal use, empty input, too-long input, wrong types, and attempts to inject HTML or SQL. Never weakens a test to make it pass. | Yes |
| `code-reviewer` | Checks a change does what the spec says and nothing more; flags missing tests, unclear names and dead code. | No (read-only) |
| `security-reviewer` | Checks a change for secrets in code, SQL built from user text, unescaped user text, missing input validation and unneeded new dependencies. | No (read-only) |

Per [CLAUDE.md](CLAUDE.md), every change goes to both reviewers before Zeke is asked to merge.

### 3. Hooks (guardrails on the agents)
A **hook** is a small script Claude Code runs before an agent's action; it can block the action.
Two are configured in [`.claude/settings.json`](.claude/settings.json). They apply to Claude Code
sessions in this project, and they match the usual way of writing each command, so they are a
guardrail against mistakes rather than a hard security boundary:

- [`guard_bash.py`](.claude/hooks/guard_bash.py) blocks shell commands such as `git push`,
  `git merge`, `gh pr merge`, changing GitHub settings (`gh api`, `gh ruleset`, `gh repo edit`),
  force-deleting folders (`rm -rf`), deploying (`kubectl apply/delete`, `docker push`), and
  touching the `.env` file.
- [`guard_files.py`](.claude/hooks/guard_files.py) blocks agents' Edit and Write tools from
  writing secrets files: `.env`, `.env.*` (except `.env.example`), `*.pem` and `*.key`.

A third check runs on your own machine: a **pre-commit hook** ([`.pre-commit-config.yaml`](.pre-commit-config.yaml))
runs [gitleaks](https://github.com/gitleaks/gitleaks), a secret scanner, before every commit.

### 4. CI checks
**CI** (continuous integration) means GitHub runs automatic checks on every pull request and
every push to `main` ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)). These four jobs
are required checks: a pull request cannot be merged until they pass.

| Check | What it proves |
|---|---|
| `tests` | The full `pytest` suite passes, including real-browser tests in headless Chromium (a browser with no visible window). |
| `pip-audit` | No library the app or its tests use has a known security vulnerability. |
| `gitleaks` | gitleaks finds no known kind of secret (password, key, token) in the commits it checks. |
| `docker-build` | The Docker image builds, starts, and answers `/health` with `{"status":"ok"}`. |

A separate **workflow** (a set of automatic GitHub jobs), [`weekly-audit.yml`](.github/workflows/weekly-audit.yml), re-runs the
`pip-audit` scan every Monday, because new vulnerabilities get published for libraries even when
the code doesn't change.

### 5. Human approval
Zeke approves every merge and every deploy. The hooks above block the usual commands agents
would use to push, merge or deploy, and the k3s deploy steps are run by hand.

### What the pipeline has caught
[docs/PIPELINE-EVIDENCE.md](docs/PIPELINE-EVIDENCE.md) lists real mistakes made while building
taskforge, what caught each one where that's known, and what changed, linked to the commits
and pull requests where the repo shows it.

---

## Security measures

- **No secrets in code.** Settings come from environment variables; [`.env.example`](.env.example)
  documents them with fake values only. Secrets are scanned for locally (gitleaks pre-commit
  hook) and in CI (`gitleaks` job).
- **Input is validated before it reaches the database.** Task text and notes go through a
  Pydantic model (a data-checking class) with length limits; reorder requests must be a list of
  whole-number task IDs. Bad input is rejected with an error, not stored.
- **No SQL injection.** SQL injection is tricking a database by smuggling commands inside user
  text. Every query that uses user data passes it as a parameter, never pasted into the SQL text.
- **No cross-site scripting (XSS).** XSS is getting a page to run someone else's script.
  Jinja2 escapes user text when it builds the page, and user text is never marked as "safe".
- **Dependencies are scanned** for known vulnerabilities on every pull request and weekly.
- **CI runs with least privilege.** Workflows have read-only access by default. Actions (reusable
  CI steps) are pinned to an exact commit, because a version tag can be moved and a commit can't;
  the exception is the `gitleaks` job, which still uses version tags. Except in that job, checkouts
  also don't leave a git access token on disk.
- **The container (the running copy of the image) runs as an ordinary user, not root**, from a
  base image pinned to an exact digest (a fingerprint of one specific image). On k3s it also
  drops all extra Linux permissions, can't gain new ones, and gets no Kubernetes credentials.
- **Reachable from this PC only.** v1 has no login, so Docker is published on `127.0.0.1` and the
  k3s service is internal, reached only through a port-forward (a bridge that listens on this PC
  only).
- **Agents are fenced in** by the hooks described above.

---

## Run it locally (Windows Command Prompt)

Tested on Python 3.14 (the version CI uses). The first two lines create and switch on a
**virtual environment** (a private folder of libraries just for this project).

    py -3.14 -m venv .venv
    .venv\Scripts\activate.bat
    pip install -r requirements-dev.txt
    python -m playwright install chromium
    uvicorn app.main:app --reload

Then open http://127.0.0.1:8000. Tasks are saved in `taskforge.db` in the folder you start it
from (the project folder, following the steps above; change this with the `DATABASE_PATH` environment variable).

To turn on the local secret scan before each commit (one time):

    pre-commit install

## Test

    pytest

This runs every test, including browser tests in headless Chromium (that is why
`playwright install chromium` is in the setup above).

## Run in Docker

**Docker** bundles the app and everything it needs into an **image**, so it runs the same anywhere.
With Docker Desktop running:

    docker build -t taskforge .
    docker run -d --name taskforge -p 127.0.0.1:8000:8000 -v taskforge-data:/data taskforge

Then open http://127.0.0.1:8000. Tasks live in the `taskforge-data` volume (Docker-managed
storage), so they survive restarts and rebuilt images.

## Deploy to k3s

**k3s** is a lightweight version of Kubernetes (a system that runs and restarts containers). Here
it runs inside WSL Ubuntu (Linux running inside Windows) on the same PC. The manifests (files
that tell k3s what to run) are in [`k8s/`](k8s/) and the full
step-by-step guide, including updating, health checks and stopping safely, is in
**[k8s/README.md](k8s/README.md)**.

---

## Known limits (v1)

- **Single user, no login.** Anyone who can reach the app can change the tasks, which is why it
  only listens on this PC.
- **No CSRF protection yet.** CSRF (cross-site request forgery) is another website submitting
  this app's forms from your browser. It is required in v2, when logins arrive.
- **No request size limit.** Very large form submissions are not cut off before they fully
  arrive. Deferred as low risk for one user.
- **Not cloud-hosted**, and no sharing or multiple users.
- **Malformed task IDs** (letters, 0, out of range) get FastAPI's bare error response instead of
  a styled page (an accepted decision in SPEC.md). A task that doesn't exist shows the main page
  with a notice.
- **SQLite on one disk**: only one copy of the app may run at a time (the k3s setup enforces this).

## Planned for v2 (not built yet)

v2 is the second trip through the same pipeline. Everything in this section is approved in
[SPEC.md](SPEC.md) (section 7) but **planned, not built**: the app described above is still v1.

**Phase 1: Postgres** (detailed in SPEC.md section 7.1). Replace SQLite with
[Postgres](https://www.postgresql.org/), a database that runs as its own server program, everywhere
the app runs: locally (a Docker Compose file that starts the app and Postgres together), in CI,
and on k3s. This phase changes storage only; the app's features and look stay the same. It plans:

- Postgres 19, with every Postgres image pinned to an exact digest.
- SQLAlchemy (a Python database library) for queries, and Alembic (a migrations tool) for
  creating and changing tables. A migration is a small, numbered script that changes the
  database's layout; the tool makes sure each one runs exactly once, in order. Migrations are a separate step run by hand before each deploy.
- Two database users: one that can change tables (used only for migrations) and one for the app
  that can only read and write data.
- A one-time, verified copy of the existing k3s tasks into Postgres, and a documented manual
  backup and restore command.
- Database passwords kept out of git and out of images; Postgres not reachable from outside the
  PC or the cluster.

**Later phases:**

- **Logins**, with **CSRF protection** added as part of them.
- **Test and live copies** of the app, both deployed from one
  [Helm](https://helm.sh/) chart (a reusable Kubernetes install package) with two values files
  (one settings file per copy).

Possible later upgrades named in the spec: cloud hosting and a request size limit.

## Related projects

- [agentic-python-template](https://github.com/ezekiel06/agentic-python-template): the reusable
  template made from this project.
- [homelab-monitoring](https://github.com/ezekiel06/homelab-monitoring): Prometheus (collects
  metrics) and Grafana (dashboards for those metrics) on k3s, monitoring the cluster and this
  app. It is a separate project, not part of taskforge v2 (SPEC.md section 8).
