# Spec: taskforge (Agentic SDLC Pilot)

Status: v1.7, approved by Zeke 2026-12-13. Changes need a new version + backup.
Purpose: a small app used to build and test a reusable, agent-driven software development lifecycle (SDLC). The app is the test subject; the pipeline is the real goal.

## 1. What the app does (v1)
- Add a task (a short line of text, plus optional notes)
- Mark a task done / not done (done tasks move to a separate "Completed" list)
- Edit a task's text and notes
- Delete a task (browser popup asks "Are you sure?" first)
- Reorder tasks by drag-and-drop
- See all tasks on one page
- Tasks are saved, so they survive a restart

Single user. No login in v1. Logins are planned as v2 (the second trip through the pipeline); see section 7.

## 2. Out of scope for v1
- User accounts / logins (v2). v2 must also add CSRF protection (blocks other websites from submitting this app's forms from your browser)
- Sharing tasks, multiple users
- A full JavaScript front end (small JavaScript for the delete popup and drag-and-drop is allowed)
- Cloud hosting (possible later upgrade)
- Request size limit: reject very large form submissions before they fully arrive (possible later upgrade; low risk for one user)

## 3. Tech stack (decided)
| Part | Choice | Plain meaning |
|---|---|---|
| Language | Python | The code |
| Framework | FastAPI | Handles web requests and checks incoming data automatically |
| Pages | Jinja2 templates + a little JavaScript | Server builds each page; small scripts handle the delete popup and drag-and-drop |
| Database | SQLite (v1); Postgres from v2 phase 1 (section 7.1) | v1: the whole database is one file. Postgres: a separate database server |
| Packaging | Docker | Bundles the app so it runs the same anywhere |
| Running it | Docker first, then k3s (light Kubernetes) | k3s runs inside Linux (WSL2 or a VirtualBox VM) on Zeke's PC |
| Code home | GitHub | Version history, pull requests, automated checks |

## 4. Security rules (every stage)
- No passwords, keys or tokens in the code, ever. Secrets live in environment settings / GitHub Secrets.
- Secret scanning runs locally before each commit (gitleaks), so it works for public or private repos.
- All input is validated before it touches the database (FastAPI does this by default; tests confirm it).
- Database queries never paste user text directly into SQL (prevents SQL injection).
- Pages escape user text so a task can't inject scripts (prevents cross-site scripting, XSS).
- Agents only get the files and commands they need.
- Dependencies (outside libraries) are checked for known vulnerabilities.

## 5. Pipeline rules (how agents work)
- Plan: work starts from this spec or a GitHub issue.
- Build: agents write code on a branch, never directly on main.
- Test: tests + security scans run automatically; failing work can't merge.
- Review: a separate review agent checks the change, with a focus on security.
- Ship: Zeke approves every merge and every deploy. No exceptions.

## 6. Definition of done (v1)
- All features in section 1 work in a browser
- Automated tests cover each feature, including bad input
- Secret scan and dependency scan pass
- App runs in Docker on Zeke's PC
- App runs in k3s on Zeke's PC
- Zeke has approved the merge

## 7. Planned for v2
- Logins, with CSRF protection (already required in section 2)
- A Postgres database (a separate database server), replacing SQLite
- Test and live copies of the app, both deployed from one Helm chart (a reusable Kubernetes install package) with two values files (one settings file per copy)

### 7.1 v2 phase 1: Postgres
Goal: replace SQLite with Postgres everywhere the app runs, add a database migrations tool, and keep the existing tasks. Logins and the Helm chart are later phases; Postgres ships before the Helm chart work, so this phase updates the current `k8s/` files. This phase changes storage only. The app's features (section 1) and look do not change.

Words used here:
- Postgres: a database that runs as its own server program, separate from the app.
- Migration: a small, numbered script that changes the database's layout (tables, columns). A migrations tool records which scripts have already run, so each runs exactly once, in order.
- Connection string: one line of text telling the app where the database is and how to log in (it includes the password, so it is a secret).

#### Requirements
1. SQLite is removed from the app code, the Dockerfile, CI (GitHub Actions, the automated checks that run on every pull request) and the tests. The only code that still reads a SQLite file is the one-time copy script (requirement 13) and its tests.
2. The app reads its database settings only from environment variables. Exact names are chosen while building, with separate settings for the app user and the migration user (requirement 16). They are documented in `.env.example` with fake values only. Zeke creates `.env` by hand; agents never write it.
3. If the database settings are missing, or the database cannot be reached, the app exits at startup with a clear error that does not include the password. It never falls back to a built-in default.
4. Local development: a Docker Compose file (one file that starts the app and Postgres together) runs both on Zeke's PC. Postgres publishes no port to the PC; if one is ever needed, it listens on 127.0.0.1 only.
5. CI: every test run uses a real, throwaway Postgres server, started after the random password is generated (a GitHub "service container" starts before any step runs, so it cannot use that password). The CI image check (the `docker-build` job) also starts a throwaway Postgres for the app to connect to. Tests never touch a shared or live database.
6. k3s: Postgres runs from plain manifests (Kubernetes setup files) in `k8s/`, next to the app's, with its own disk that survives restarts and new images. Postgres's Service is reachable only inside the cluster (type ClusterIP; no NodePort, LoadBalancer or hostPort). `k8s/README.md` states what happens to data when a disk's claim is deleted: k3s's default storage deletes the data with it.
7. The old SQLite disk, `k8s/pvc.yaml` (`taskforge-data`), stays in `k8s/`, marked "old SQLite disk, do not delete", until Zeke deletes it by hand (requirement 14). The app no longer mounts it. No doc tells anyone to delete everything in `k8s/` at once.
8. Postgres version: 19, the newest stable major version (released 2026-11-19, per postgresql.org), in every place: Compose, CI and k3s. Every Postgres image is pinned by digest (an exact image fingerprint), as the Dockerfile's base image is today.
9. The app talks to Postgres through SQLAlchemy (a Python database library), with queries kept close to plain SQL. SQLAlchemy's query logging (`echo`) stays off.
10. Migrations tool: Alembic. The table layout is created and changed only by Alembic migrations, kept in the repo. The first migration creates today's `tasks` table: the same columns (id, text, notes, done, position) holding the same values. The hand-written "add missing columns" code in `app/db.py` is retired.
11. Migrations are a separate step Zeke runs before each deploy. The app never runs them itself at startup. Migrations and the data copy reach Postgres without exposing it outside the cluster (for example `kubectl port-forward` bound to 127.0.0.1, never `--address 0.0.0.0`, or a one-off Kubernetes Job); `k8s/README.md` gives the exact commands.
12. Running migrations twice in a row is safe and changes nothing the second time.
13. Existing data is kept: a one-time copy moves every task from the k3s copy's SQLite file into Postgres with the same ID, text, notes, done state and order. The task rows are copied as the app user. Afterwards, in the same documented procedure, the migration user moves Postgres's ID counter past the highest copied ID, so new tasks still save (the app user is not allowed to change the counter). Any SQLite file pulled out of the cluster for the copy goes to a folder outside the repo and is deleted once the copy is verified. Verification: task counts match, every task matches, and adding a new task works. The local `taskforge.db` file and the Docker volume copy are test data and are not copied.
14. No step of this phase deletes the k3s SQLite file or its k3s disk. They stay until one week after phase 1 is verified; then Zeke deletes them by hand.
15. All queries stay parameterized (user text is never joined into SQL).
16. Two database users. The migration user owns the tables and is used only to run migrations. The app user, used by the running app, gets only SELECT, INSERT, UPDATE and DELETE on the app's tables and USAGE on their ID counters (sequences). Tables added later get the same grants automatically (`ALTER DEFAULT PRIVILEGES FOR ROLE` the migration user, since that user creates the tables). The app user gets USAGE but not CREATE on the schema, no TRUNCATE, no ownership, and no write access to Alembic's bookkeeping table `alembic_version` (its record of which migrations have run). Zeke creates both users once in k3s, as the Postgres superuser, with a documented command. Throwaway test and CI databases create both users with the same command during test setup. Apart from that setup and the Postgres server itself, nothing uses the superuser.
17. Backups: a documented manual backup command (`pg_dump`, Postgres's standard export tool) and how to restore from it. Backup files are saved outside the repo. Scheduled backups come later.
18. The app connects to Postgres without TLS (encryption) in this phase: one PC, cluster-internal traffic. To be revisited in phase 3.
19. Tests: Docker must be running to run `pytest`. `pytest` starts its own throwaway Postgres container; it never uses the Compose database. Every existing test passes against Postgres. The k3s manifest tests (`tests/test_k8s_manifests.py`) are updated for the new Postgres files and for the app no longer mounting the old SQLite disk. New tests cover: missing database settings, database unreachable at startup (error shown without the password), migrations on an empty database, migrations run twice, the app user being refused when it tries to change tables, and the SQLite-to-Postgres copy (including tasks with quotes, emoji, maximum-length text and notes, done tasks, reordered tasks, and adding a new task after the copy).
20. Docs: README, `k8s/README.md` and project `CLAUDE.md` explain how to start Postgres locally with Compose, create the two users, run migrations, run the data copy, back up and restore, and run tests.

#### Security rules for this phase
- Three database credentials exist: the superuser's (the Postgres image's `POSTGRES_PASSWORD`), the migration user's and the app user's. None of them, nor any connection string, is ever in git (code, YAML, Dockerfile, CI files, tests or docs) or in a Docker image (`ENV`, `ARG` or copied files). Images are checked by inspecting the built image's settings and layer history, not only the source. `.env.example` holds obviously fake values only.
- In k3s each password lives in a Kubernetes Secret (a cluster object for sensitive settings) created outside git; the repo only refers to Secrets by name. The app pod receives only the app user's credentials. The superuser and migration credentials are in separate Secrets that no long-running pod mounts, with one exception: the Postgres server pod receives the superuser Secret only (as a file, via `POSTGRES_PASSWORD_FILE`), because it needs it to set up its database. Any one-off migration or copy Job is removed automatically after it finishes (`ttlSecondsAfterFinished`).
- Passwords are never typed into a command line that shell history keeps (no `PGPASSWORD=...`, no `kubectl create secret --from-literal`). Use a password file (such as `.pgpass`, which Postgres tools read) or a prompt, and create Secrets `--from-file` from a file deleted afterwards.
- In CI every database password (superuser, migration user and app user) is generated randomly at the start of each run, masked in the logs (`::add-mask::`) before first use, never written to the repo and never printed.
- The app, Alembic and the copy script never log or print a connection string or password, including in error messages.
- Postgres is not reachable from outside: no published port locally unless bound to 127.0.0.1 (requirement 4); ClusterIP only in k3s (requirement 6).
- Neither the app nor migrations use the Postgres superuser (all-powerful admin account). The app user cannot change tables; only the migration user can (requirement 16).
- Backup files and copied SQLite files hold every task: they live outside the repo, and their file patterns (for example `*.dump`, `*.sql.gz`, `*.db*`, `*.sqlite*`) are added to both `.gitignore` and `.dockerignore`, so they can never be committed or copied into an image.
- gitleaks and the dependency scan still pass; each new dependency is named with the reason it is needed.

#### Definition of done (phase 1)
- All features in section 1 work in a browser against Postgres: locally in Docker, and in k3s
- All tests pass in CI against Postgres, including the new ones in requirement 19
- The k3s copy's tasks were copied into Postgres and verified (requirement 13)
- The backup command was run once and its file restored into a separate, throwaway database successfully
- Secret scan and dependency scan pass; built image checked for credentials
- README.md updated to match what was built
- Zeke has approved the merge and each deploy

#### Open questions for Zeke
None. All 14 were answered by Zeke on 2026-12-12; see the decisions log (section 9).

## 8. Separate follow-on project (not part of taskforge v2)
- Install Prometheus (collects metrics) and Grafana (dashboards for those metrics) on Zeke's k3s with Helm
- They monitor the cluster and taskforge

## 9. Decisions log
- Tasks have text + optional notes (Zeke, 2026-12-12)
- Done tasks move to a separate "Completed" list (Zeke, 2026-12-12)
- GitHub repo will be public (Zeke, 2026-12-12)
- Delete asks "Are you sure?" first (Zeke, 2026-12-12)
- App name: taskforge (Zeke, 2026-12-12)
- Tasks (text and notes) can be edited (Zeke, 2026-12-12)
- Small JavaScript allowed: drag-and-drop reorder + browser delete popup (Zeke, 2026-12-12)
- Length limits: task text 1-200 chars, notes up to 2000 chars; can be adjusted later (Zeke, 2026-12-12)
- Kept agent extras: "All tasks are done." message and crossed-out completed tasks (Zeke, 2026-12-12)
- Bad task IDs may show a plain-text error (Zeke, 2026-12-12)
- CSRF protection is required in v2, when logins arrive (Zeke, 2026-12-12)
- Request size limit deferred to later; low risk for one user (Zeke, 2026-12-12)
- v2 plan: logins with CSRF protection, a Postgres database, and test and live copies deployed from one Helm chart with two values files (Zeke, 2026-12-12)
- Separate follow-on project: Prometheus and Grafana on Zeke's k3s, installed with Helm, monitoring the cluster and taskforge (Zeke, 2026-12-12)
- v2 phase 1 migrations tool: Alembic (Zeke, 2026-12-12)
- v2 phase 1 database access: SQLAlchemy, with queries kept close to plain SQL (Zeke, 2026-12-12)
- v2 phase 1 Postgres version: newest stable major version, looked up rather than guessed; that is 19, released 2026-11-19 per postgresql.org (Zeke, 2026-12-12)
- v2 phase 1 local dev: a Docker Compose file (Zeke, 2026-12-12)
- v2 phase 1 k3s: Postgres from plain manifests in `k8s/` for now (Zeke, 2026-12-12)
- v2 phase 1 CI: a random Postgres password generated at the start of each run (Zeke, 2026-12-12)
- v2 phase 1 data: keep only the k3s copy's tasks; the local file and Docker volume copies are test data and can be discarded (Zeke, 2026-12-12)
- v2 phase 1 cleanup: keep the k3s SQLite file and its k3s disk until one week after phase 1 is verified; Zeke deletes them by hand (Zeke, 2026-12-12)
- v2 phase 1 migrations: a separate step Zeke runs before each deploy, not run by the app at startup (Zeke, 2026-12-12)
- v2 phase 1 database users: a migration user that can change tables, and an app user that can only read and write data (Zeke, 2026-12-12)
- v2 phase 1 TLS: none for now (one PC, cluster-internal); revisit in phase 3 (Zeke, 2026-12-12)
- v2 phase 1 backups: a documented manual `pg_dump` command in this phase; scheduled backups later (Zeke, 2026-12-12)
- v2 phase 1 tests: requiring Docker to run `pytest` is acceptable (Zeke, 2026-12-12)
- v2 phase 1 order: Postgres ships before the Helm chart work (Zeke, 2026-12-12)
- v2 phase 1 hardening, network: in k3s a NetworkPolicy lets only the app's pods (`app=taskforge`) and the one-off Jobs' pods (`app=taskforge-job`) in the same namespace reach Postgres on port 5432; every other pod is blocked, including the monitoring namespace. `kubectl exec` into the Postgres pod (used for backups) is not affected (Zeke, 2026-12-13)
- v2 phase 1 hardening, built-in databases: neither database user may connect to `postgres` or `template1`, the same way for both (`REVOKE ALL ... FROM PUBLIC`, done by the user-setup command). Databases created before this get it once by hand, run by Zeke as the superuser like the user setup, with the documented command (Zeke, 2026-12-13)
- v2 phase 1 hardening, system calls: every k3s pod (the app, Postgres and all Jobs) runs with `seccompProfile: RuntimeDefault`, the container runtime's standard system-call filter (Zeke, 2026-12-13)
- v2 phase 1 Job connection retry: the one-off tools (user setup, Alembic migrations, the task copy) retry their first database connection for up to `DB_CONNECT_WAIT_SECONDS` (0-600, default 0 = off); every k3s Job sets 60, because the live k3s run showed a brand-new pod is blocked by the NetworkPolicy for its first few seconds. Only "can't reach / starting up" errors are retried; a wrong password, missing user or missing database fails at once. The app never waits and still exits at startup if it can't connect (req 3). Built in PR #20 (Zeke, 2026-12-13)

## 10. Open questions
None.
