# taskforge

taskforge is a small to-do list that runs in a web browser. People log in with their Active
Directory (Windows domain) account, and each person sees only their own tasks. The app itself is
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

- **Log in with Active Directory** (v2 phase 2, SPEC.md 7.2): only members of the AD group
  `taskforge-users` can log in. The password is checked by the domain controller over LDAPS
  (encrypted LDAP, the protocol apps use to talk to AD), as the person logging in: the app holds
  no AD password of its own. Every page needs a login except the login page and `/health`.
- **Each person sees only their own tasks.** A task belongs to the AD account that made it (its
  permanent ID, `objectGUID`, so a renamed account keeps its tasks). Another person's task looks
  exactly like one that doesn't exist.
- **Sessions** end after 30 minutes without use, and 8 hours after login no matter what. A
  **Log out** button is on every page.
- **Login protection:** after 3 wrong passwords for one username (each less than 30 minutes after
  the one before), the app stops asking AD for that username until 30 minutes after the last one,
  so AD's own lockout (after 5) is never reached through the app. Every login and logout is written
  to an **audit log** (time, username, success or failure and why; never a password), kept 90 days.
- **CSRF protection** on every form (CSRF: another website making your browser submit this app's
  forms while you are logged in).
- **Add a task**: a short line of text (1 to 200 characters) plus optional notes (up to 2,000).
- **Mark done / not done**: done tasks move to a separate "Completed" list, with their text crossed out.
- **Edit** a task's text and notes on its own edit page (Save or Cancel).
- **Delete** a task, after a browser popup asks "Are you sure?".
- **Reorder** open tasks by dragging and dropping them; the order is saved.
- **Everything on one page**, with an "All tasks are done." message once every task is completed.
- **Tasks are saved** in a Postgres database, so they survive a restart.
- A `/health` address that answers `{"status":"ok"}` without a login, used by the automated Docker check.

Built with Python, [FastAPI](https://fastapi.tiangolo.com/) (a web framework that also checks
incoming data), Jinja2 templates (the server builds each HTML page), a small amount of
JavaScript (the delete popup and drag-and-drop), and [Postgres](https://www.postgresql.org/) (a database
that runs as its own server program), reached through SQLAlchemy (a Python database library), with
the tables created by Alembic migrations (see below).

---

## How the agent-driven SDLC works

```
SPEC.md  ->  agents build on a branch  ->  CI checks on the pull request  ->  Zeke approves the merge
```

### 1. Spec
[SPEC.md](SPEC.md) is the source of truth: features, what is out of scope, the tech stack,
security rules and a decisions log. It is versioned (currently v1.8), and Zeke approves each new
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
| `tests` | The full `pytest` suite passes against a throwaway Postgres, including real-browser tests in headless Chromium (a browser with no visible window). |
| `pip-audit` | No library the app or its tests use has a known security vulnerability. |
| `gitleaks` | gitleaks finds no known kind of secret (password, key, token) in the commits it checks. |
| `docker-build` | The Docker image builds, holds no database credentials, starts against its own throwaway Postgres, and answers `/health` with `{"status":"ok"}` (with test AD settings and a throwaway CA), has no compiler or build headers left in it, and can load the AD library. |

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
- **Logins checked by AD, never stored.** The password goes only to the domain controller, over
  LDAPS with its certificate checked against the ADlab CA (never plain LDAP; the app's k3s pod can
  only reach the DC on port 636). Empty passwords are refused before AD is asked (an empty one
  would count as an anonymous login). Sessions are stored in Postgres as a hash of the cookie's
  random ID, so a backup holds no usable session; the cookie is `HttpOnly` and `SameSite=Lax`.
  The audit log can be added to but not changed or deleted by the app (only a locked-down database
  function removes entries over 90 days old).
- **Reachable from this PC only.** Logins go over plain HTTP until phase 3, so Docker is
  published on `127.0.0.1` and the k3s service is internal, reached only through a port-forward (a
  bridge that listens on this PC only). Postgres is never reachable from the PC or the network: no published port in Compose,
  and a cluster-internal address only in k3s.
- **Postgres is fenced in on k3s.** A network rule lets only taskforge's own pods reach it, the
  two database users can't open Postgres's built-in databases, and every pod runs with the
  container runtime's standard system-call limit (seccomp).
- **Database logins kept apart.** The app logs in as a user that can only read and write tasks;
  a separate migration user changes tables; the Postgres superuser is used only by Postgres itself
  and the one-time setup (creating the users, plus a one-time command for databases made before
  2026-12-13). In k3s each password is a Kubernetes Secret created by hand from a
  random value, never stored in git or in the image, and the app pod only gets its own.
- **Agents are fenced in** by the hooks described above.

---

## Run it locally with Docker Compose

**Docker Compose** starts the app and its Postgres database together from one file,
[`compose.yaml`](compose.yaml). With Docker Desktop running, in Command Prompt in the project folder:

1. **Settings file (once).** Copy `.env.example` to `.env` and replace every value; pick a different
   strong password for each of the three logins. `.env` is never committed (it is in `.gitignore`).

       copy .env.example .env
       notepad .env

2. **Start Postgres, create the two database users (once), create the tables, start the app:**

       docker compose up -d db
       docker compose run --rm create-users
       docker compose run --rm migrate
       docker compose up -d --build app

**Already had tasks locally?** The migration that adds logins deletes every existing task
(tasks need an owner, SPEC.md 7.2). Back them up first if they matter:
in Command Prompt in the project folder, with `docker compose up -d db` running, run this and press
Enter. It finishes with no message and leaves `local-backup.dump` in the project folder (git
ignores `.dump` files):

    docker compose exec -T db pg_dump -U postgres -Fc taskforge > local-backup.dump

Then open http://127.0.0.1:8000 and log in with your AD account (for example `zeke`). Logging in
needs the domain controller VM running: the app reaches it as `WIN-CKNEPAOE9L0.ADlab.local` at
192.168.56.101 (set in `compose.yaml`, with the ADlab CA certificate from
[`certs/adlab-ca.pem`](certs/adlab-ca.pem)). Whether Docker Desktop's containers can reach the
VirtualBox network has not been tried yet; k3s can (checked 2026-12-15). Tasks live in the `pgdata` Docker volume, so they survive
restarts and rebuilt images (`docker compose down -v` would delete them). Stop everything with
`docker compose down`.

What the steps mean:
- **Two database users** (SPEC.md 7.1): the *migration user* owns the tables and is used only to
  create or change them; the *app user* is what the running app logs in as and can only read and
  write tasks. The Postgres *superuser* (all-powerful admin login) is used only by Postgres itself
  and the one-time setup: `create-users`, plus the one-time command below for databases created
  before 2026-12-13.
- **Migrations** are small numbered scripts in [`migrations/versions/`](migrations/versions/) that
  create or change tables. [Alembic](https://alembic.sqlalchemy.org/) records which have run, so
  `migrate` is safe to run again. The app never runs them itself: after pulling a change that adds
  a migration, run `docker compose run --rm migrate` before restarting the app.
- **Postgres is not reachable from the PC**: it publishes no port; only the containers in
  `compose.yaml` talk to it. The app itself listens on `127.0.0.1` only.
- If a database setting is missing or Postgres can't be reached, the app stops at startup with a
  message saying which (it never shows a password).

**Existing local database (once).** `create-users` now blocks both users from Postgres's
built-in databases `postgres` and `template1`, but a database set up earlier (or with an older
`taskforge:dev` image) may not have it. Run this once, whatever the date: it is harmless if already
done. In Command Prompt in the project folder, with `docker compose up -d db` running, press Enter
after it. It runs inside the database container as the
Postgres admin user, needs no password there, and prints `REVOKE` twice:

    docker compose exec db psql -U postgres -d taskforge -v ON_ERROR_STOP=1 -c "REVOKE ALL ON DATABASE postgres FROM PUBLIC" -c "REVOKE ALL ON DATABASE template1 FROM PUBLIC"

To check it, run this and press Enter (use your `DB_APP_USER` from `.env` if you changed it).
It must show `User does not have CONNECT privilege.`:

    docker compose exec db psql -U taskforge_app -d template1 -c "SELECT 1"

Nothing else is needed locally: Docker already applies its standard system-call limit to every
container, and only the containers in `compose.yaml` can reach the database.

To turn on the local secret scan before each commit (one time, in the project's virtual environment):

    pre-commit install

## Test

Tests need Python 3.14 and **Docker Desktop running**: `pytest` starts its own throwaway Postgres
container (on a random local port, with random passwords), sets it up with the same commands as
above, and removes it at the end. It never touches the Compose database.

    py -3.14 -m venv .venv
    .venv\Scripts\activate.bat
    pip install -r requirements-dev.txt
    python -m playwright install chromium
    pytest

This runs every test, including browser tests in headless Chromium (that is why
`playwright install chromium` is in the setup above). No test talks to a real domain controller:
they use a fake AD (`tests/fake_directory.py`) that the app's real login rules run against.
python-ldap (the AD library) has no Windows version, so on Windows `pip` skips it and the few
tests that need it are skipped; they run in CI (Linux) and the library is checked in the image.
The real AD is proven by the live tests in Part D of [k8s/README.md](k8s/README.md).

## Deploy to k3s

**k3s** is a lightweight version of Kubernetes (a system that runs and restarts containers). Here
it runs inside WSL Ubuntu (Linux running inside Windows) on the same PC. The manifests (files
that tell k3s what to run) are in [`k8s/`](k8s/): the app, Postgres 19 with its own disk, and
one-off **Jobs** (commands k3s runs once, then removes 10 minutes later) in [`k8s/jobs/`](k8s/jobs/).

The full numbered guide is **[k8s/README.md](k8s/README.md)**. It covers:

- **Moving from SQLite to Postgres (once, done 2026-12-13):** create the three passwords as
  Secrets without ever seeing or typing them, start Postgres, create the two database users, run
  the migrations, then start the new app. The one-time task copy and its tools were removed once
  it was done (git history keeps them).
- **Turning on AD login (Part D, once):** back up the 2 old tasks, run the migration that deletes
  them and adds owners, sessions and the audit log, start the new app with the ADlab CA
  certificate (a ConfigMap) and a network rule that lets the app reach only DNS, Postgres and the
  domain controller on port 636, then the live tests with `zeke` and `testuser2`. No new Secret is
  needed.
- **Backups:** a manual `pg_dump` (Postgres's export tool) to `C:\Users\zekeh\taskforge-backups`,
  outside the repo, and a restore test into a throwaway Postgres in Docker that must give the same
  task count and checksum. Also how to restore a backup into k3s. Scheduled backups come later.
- **Locking Postgres down further (Part C):** only taskforge's own pods may reach Postgres (a
  NetworkPolicy), neither database user may open Postgres's built-in databases, and every pod runs
  with the standard system-call limit (seccomp). Includes test steps that prove each one.
- **Why the Jobs wait for the database:** with the NetworkPolicy in place, a brand-new pod is
  blocked for its first few seconds, until k3s has added it to the rule. So every Job retries its
  first connection for up to 60 seconds (`DB_CONNECT_WAIT_SECONDS=60`). Only "can't reach the
  database yet" errors are retried; a wrong password fails at once. The app itself never waits.
- Updating to a new version (run the migrations Job before restarting the app), health checks
  and stopping safely.

The old SQLite disk (`k8s/pvc.yaml`) is kept, labeled "do not delete", until one week after the
move is checked (phase 1 was verified on 2026-12-13); then Zeke deletes it by hand.

---

## Known limits

- **Plain HTTP on this PC until phase 3** (accepted by Zeke). The password travels unencrypted
  between the browser and the app, on this PC only (port-forward on localhost:8080, Compose on
  127.0.0.1:8000). The app must not be opened beyond this PC until TLS is added in phase 3. The
  session cookie is not marked `Secure` (HTTPS-only) for the same reason.
- **Removing someone from `taskforge-users`, or disabling their account, takes effect at their
  next login**, up to 8 hours later (accepted by Zeke): with no service account the app can't
  re-check a logged-in user.
- **Anyone who can reach the login page can block a username for 30 minutes** with 3 wrong
  passwords (accepted by Zeke): the cost of stopping before AD's lockout.
- **No request size limit.** Very large form submissions are not cut off before they fully
  arrive. Deferred as low risk on one PC.
- **Not cloud-hosted**, and no sharing of tasks between people.
- **Malformed task IDs** (letters, 0, out of range) get FastAPI's bare error response instead of
  a styled page (an accepted decision in SPEC.md). A task that doesn't exist shows the main page
  with a notice.
- **Backups are manual** (`pg_dump`, see k8s/README.md). Scheduled backups come later.
- **No encryption (TLS) between the app and Postgres**: one PC, cluster-internal traffic only.
  To be revisited in a later phase.

## v2 plan

v2 is the second trip through the same pipeline. Everything in this section is approved in
[SPEC.md](SPEC.md) (section 7). Phase 1 was built in two parts, and both are done:
**1A (built)**: Postgres for local development (Compose), CI and tests, as described above.
**1B (deployed to k3s on 2026-12-13)**: Postgres on k3s, the one-time copy of the k3s tasks, and
backups ([k8s/README.md](k8s/README.md)). The copy moved 1 task and was checked; a backup was
restored into a throwaway Postgres and its fingerprint (task count and checksum) matched. The
Part C lock-down is applied and every check in step 18 of k8s/README.md passed. The live run also found the
new-pod delay described under "Deploy to k3s", which the test suite had not caught; the fix
([PR #20](https://github.com/ezekiel06/taskforge/pull/20)) is deployed and a migrations Job
ran with it successfully.

**Phase 1: Postgres** (detailed in SPEC.md section 7.1). Replaced SQLite with
[Postgres](https://www.postgresql.org/), a database that runs as its own server program, everywhere
the app runs: locally (a Docker Compose file that starts the app and Postgres together), in CI,
and on k3s. This phase changed storage only; the app's features and look stayed the same. It
covered:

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

**Phase 2: AD login** (detailed in SPEC.md section 7.2; built on branch `feature/ad-login`, not
yet deployed): everything under "Log in with Active Directory" in Features above. Go-live and the
live tests are Part D of [k8s/README.md](k8s/README.md).

**Later phases:**

- **Test and live copies** of the app, both deployed from one
  [Helm](https://helm.sh/) chart (a reusable Kubernetes install package) with two values files
  (one settings file per copy).

Possible later upgrades named in the spec: cloud hosting and a request size limit.

## Related projects

- [agentic-python-template](https://github.com/ezekiel06/agentic-python-template): the reusable
  template made from this project.
- [homelab-monitoring](https://github.com/ezekiel06/homelab-monitoring): Prometheus (collects
  metrics) and Grafana (dashboards for those metrics) on k3s, monitoring the cluster and this
  app, including a "taskforge health" Grafana dashboard. It is a separate project, not part of
  taskforge v2 (SPEC.md section 8).
