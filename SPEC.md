# Spec: taskforge (Agentic SDLC Pilot)

Status: v1.8 DRAFT (adds section 7.2, v2 phase 2: AD login), awaiting Zeke's approval. v1.7 approved by Zeke 2026-12-13. Changes need a new version + backup.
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

### 7.2 v2 phase 2: AD login (DRAFT, not approved, nothing built)
Goal: only people in the Active Directory group `taskforge-users` can use the app, and each person sees and changes only their own tasks. Adds login, logout, session timeouts, a login rate limit, a login audit log and CSRF protection (section 2). Task features (section 1) and look otherwise stay the same.

Words used here:
- Active Directory (AD): the Windows server program that holds user accounts and groups. Here: domain `ADlab.local` (short name `ADLAB`), on the domain controller (DC) `WIN-CKNEPAOE9L0.ADlab.local`, 192.168.56.101, a VirtualBox host-only network.
- LDAP: the protocol apps use to talk to AD. Plain LDAP (port 389) is unencrypted. LDAPS (port 636) is LDAP inside TLS encryption.
- Bind: logging in to AD over LDAP with a username and password. A successful bind proves the password is right.
- CA certificate: the public certificate of the authority that signed the DC's LDAPS certificate (here `ADlab-WIN-CKNEPAOE9L0-CA`). The app uses it to check it is talking to the real DC. It is public, not a secret.
- Session: the app's server-side record that a browser is logged in. The browser holds only a random ID in a cookie.
- CSRF (cross-site request forgery): another website making your browser submit this app's forms while you are logged in.

#### Requirements
1. Every page and action needs a logged-in session, except the login page, the login form submit, and static files. A request without a valid session goes to the login page; nothing else is shown.
2. Login checks the username and password by binding to the DC over LDAPS (port 636) only. Plain LDAP (389) and StartTLS are never used. The app refuses to start if the directory address is not `ldaps://`.
3. The DC's certificate is always checked against the ADlab CA certificate, and its name must match the DC's name. Checking is never turned off, including in tests run against the real DC.
4. After the bind succeeds, the app checks membership of `taskforge-users` using that same bind (the user's own login). There is no service account and no stored AD password of any kind.
5. Only members of `taskforge-users` may log in. A correct password from a non-member is refused.
6. An empty password is refused before any contact with AD (an LDAP bind with an empty password can succeed as an anonymous login and must never count as a login). The username is length-checked and limited to a safe character set by a Pydantic model, and is escaped wherever it goes into an LDAP search or name.
7. Every failed login shows the same message ("Username or password is wrong, or you don't have access"), whatever the reason: wrong password, unknown user, not in the group, locked, disabled or expired account. The real reason goes only to the audit log (requirement 14).
8. Each task belongs to one user (an owner column added by an Alembic migration). Every task query includes the logged-in user, so a user can list, add, edit, mark done, reorder and delete only their own tasks. Asking for another user's task by ID gets the same "not found" as a task that doesn't exist. Order (position) is per user.
9. At go-live the 2 existing tasks are deleted (Zeke's decision). A `pg_dump` backup is taken first and kept outside the repo, per the 7.1 backup procedure.
10. Sessions are stored server-side. The cookie holds only a long random session ID, set `HttpOnly` and `SameSite=Lax`; `Secure` depends on question 7. A new session ID is issued at login (old one discarded).
11. Session timeouts, enforced by the server: logged out after 30 minutes with no requests, and after 8 hours since login no matter what. An expired session goes back to the login page.
12. A Log out button on every page. Log out deletes the session on the server (not only the cookie), and is a CSRF-protected POST.
13. App-side login rate limit per username, in addition to AD's lockout (threshold 5): when exceeded, the app refuses further tries for that username without contacting AD, and shows the same message as requirement 7. Exact numbers: question 4.
14. Login audit log: one entry per login attempt and per logout, with time (UTC), username as typed, success or failure, and the failure reason. Never the password, the session ID or the cookie. Where it is kept: question 5.
15. CSRF protection on every form and POST, including login and logout. A request with a missing or wrong CSRF token is refused and changes nothing.
16. Directory settings come only from environment variables, no defaults, documented in `.env.example` with fake values: directory address (`ldaps://...`), domain, search base, group name, and the path of the CA certificate file. Missing or bad settings stop the app at startup with a clear error. In k3s the CA certificate is mounted from a ConfigMap (not a Secret; it is public).
17. Phase 1's database rules still hold (app user only, parameterized SQL, migrations by Alembic as the migration user). Any new table (sessions, audit log, rate limit) is created by an Alembic migration.
18. Tests (automated, `pytest`, no real AD; CI cannot reach the lab): a stand-in for the directory covers every case in the acceptance tests below except AT-L1 to AT-L4, which are run live by hand.
19. Docs: README, `k8s/README.md` and project `CLAUDE.md` explain the new settings, getting the CA certificate into the app, and how to run the live tests.

#### Security rules for this phase
- No AD password is ever stored, logged, printed, put in an error message, or sent anywhere except the LDAPS bind.
- No service account; the app holds no AD credentials at all.
- LDAPS only, certificate checked (requirements 2 and 3).
- The login form never echoes the password back into the page.
- The k3s app pod may reach the DC on port 636 only; port 389 is not used.
- gitleaks and the dependency scan still pass; each new dependency is named with the reason it is needed.

#### Acceptance tests
Automated (pytest, directory stand-in):
- AT1. Not logged in: every task page and action redirects to login or is refused; no task text appears in any response.
- AT2. Correct password, in `taskforge-users`: logged in, sees own task list.
- AT3. Correct password, not in the group: refused, generic message, audit entry "not in group".
- AT4. Wrong password, unknown user, locked account, disabled account: each refused with the identical message; each audit entry has the right reason.
- AT5. Empty password, and a password of only spaces: refused with no directory call made.
- AT6. Usernames with LDAP special characters (`*`, `(`, `)`, `\`, NUL, `,`, `=`), over-long, or empty: refused or escaped; never widen a search or log in.
- AT7. App started with an `ldap://` address, or with any directory setting missing: exits with a clear error, no password shown.
- AT8. User A cannot see, edit, mark done, reorder or delete user B's tasks, including by guessing task IDs; each attempt gets "not found" and B's task is unchanged.
- AT9. Idle 30 minutes: next request goes to login. 8 hours after login, even with steady activity: goes to login. (Clock is faked in tests.)
- AT10. Log out: the old session ID no longer works, even if the cookie is replayed.
- AT11. Session ID changes at login; a session ID set before login is not accepted afterwards.
- AT12. Cookie has `HttpOnly` and `SameSite=Lax` (and `Secure` if question 7 says so).
- AT13. Rate limit: after the limit is reached for one username, further tries are refused without a directory call; another username is unaffected; tries work again after the window.
- AT14. CSRF: every POST (login, logout, add, edit, done, reorder, delete) with a missing or wrong token is refused and changes nothing.
- AT15. Audit log: entries for success, each failure reason and logout; the test password string appears nowhere in the log, the database or app output.
- AT16. Go-live migration: on a database holding tasks, the migration leaves zero tasks and the owner column in place; running it twice changes nothing the second time.
- AT17. The app user still cannot change tables, and cannot change or delete audit entries if they live in Postgres.

Live, by hand against ADlab (Zeke or an agent with Zeke watching):
- AT-L1. `zeke` logs in through the k3s copy over LDAPS; certificate checked.
- AT-L2. `testuser2` logs in (another browser or private window). Each adds a task; neither sees the other's task, and opening the other's task ID by URL gets "not found".
- AT-L3. An AD account not in `taskforge-users` is refused with the generic message.
- AT-L4. Wrong password repeated: the app's rate limit stops further tries; the audit log shows every attempt and no password.

#### Definition of done (phase 2)
- Every acceptance test above passes (automated in CI, live ones run and recorded)
- The 2 old tasks backed up, then deleted at go-live
- Secret scan and dependency scan pass; built image checked for credentials
- README.md, `k8s/README.md`, project `CLAUDE.md` updated
- Zeke has approved the merge and each deploy

#### Open items (known, not solved by this spec)
- Getting the CA's public certificate out of the DC VM and into the repo or a ConfigMap.
- Making k3s (and Docker Compose) resolve `WIN-CKNEPAOE9L0.ADlab.local`; the certificate name check (requirement 3) needs the name, not the IP.
- The DC's clock was about 3h42m wrong (being fixed). A wrong clock can make certificate dates and session/lockout times look wrong.
- Port 636 has not been confirmed reachable from a k3s pod (only 389 has); needs a check.
- Whether login (this phase) ships before the Helm chart work.

#### Open questions for Zeke
1. Username format typed at login: plain `zeke`, or `zeke@ADlab.local`, or `ADLAB\zeke`? (Suggest plain `zeke`; the app adds the domain.)
2. Group membership: direct members of `taskforge-users` only, or also members of groups nested inside it? (Suggest direct only; simpler.)
3. What identifies a task's owner: the AD username, or AD's permanent account ID (`objectGUID`, survives a rename)? (Suggest `objectGUID`.)
4. Rate limit numbers. AD locks the account after 5 wrong passwords; if the app allows 5 per minute, someone guessing through the app still locks the real AD account. Suggest the app limit be below AD's: 3 failed tries per username per 15 minutes. Your call.
5. Where the audit log and sessions are kept: Postgres tables (survive restarts; suggested) or memory and the pod's log output (lost on restart). And how long audit entries are kept.
6. If a user is removed from `taskforge-users` or disabled in AD while logged in, they keep access until their session ends (up to 8 hours), because the app has no service account to re-check. Is that acceptable?
7. The app is reached over plain HTTP (`localhost` via port-forward, Compose on 127.0.0.1:8000), so the password travels unencrypted between browser and app on this PC. Is that acceptable for this phase, with HTTPS in phase 3? This also decides the cookie `Secure` flag.
8. Which LDAP library? Options: `ldap3` (pure Python, no system packages) or `python-ldap` (needs C libraries in the image). (Suggest `ldap3`.)
9. Automated tests: a fake inside Python, or a throwaway test LDAP server container? (Suggest the fake; AD behavior is then proven by the live tests AT-L1 to AT-L4.)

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

- v2 phase 2 login: each user sees only their own tasks (Zeke, 2026-12-15)
- v2 phase 2 login: only members of the AD group `taskforge-users` may log in (Zeke, 2026-12-15)
- v2 phase 2 data: the 2 existing tasks are deleted at go-live (Zeke, 2026-12-15)
- v2 phase 2 directory: LDAPS only, never plain LDAP (Zeke, 2026-12-15)
- v2 phase 2 sessions: 30 minutes idle and 8 hours absolute timeout, enforced server-side, plus a Log out button (Zeke, 2026-12-15)
- v2 phase 2 rate limit: app-side login rate limit per username, in addition to AD lockout (threshold 5) (Zeke, 2026-12-15)
- v2 phase 2 group check: uses the user's own bind; no service account (Zeke, 2026-12-15)
- v2 phase 2 audit: login audit log with time, username, success/fail; never passwords (Zeke, 2026-12-15)
- v2 phase 2 live test: a second account, `testuser2`, proves users cannot see each other's tasks (Zeke, 2026-12-15)

## 10. Open questions
Phase 2 (AD login): 9 questions, listed at the end of section 7.2.
