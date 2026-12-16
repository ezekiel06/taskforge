# Spec: taskforge (Agentic SDLC Pilot)

Status: v1.8, approved by Zeke 2026-12-15; v1.8.1 (2026-12-15) only marks the 7.2 open items resolved, at Zeke's request, with no requirement changed. Changes need a new version + backup.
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

### 7.2 v2 phase 2: AD login (approved 2026-12-15; built on branch feature/ad-login, not yet deployed)
Goal: only people in the Active Directory group `taskforge-users` can use the app, and each person sees and changes only their own tasks. Adds login, logout, session timeouts, a login rate limit, a login audit log and CSRF protection (section 2). Task features (section 1) and look otherwise stay the same. Login ships before the Helm chart work.

Words used here:
- Active Directory (AD): the Windows server program that holds user accounts and groups. Here: domain `ADlab.local` (short name `ADLAB`), on the domain controller (DC) `WIN-CKNEPAOE9L0.ADlab.local`, 192.168.56.101, a VirtualBox host-only network.
- LDAP: the protocol apps use to talk to AD. Plain LDAP (port 389) is unencrypted. LDAPS (port 636) is LDAP inside TLS encryption. StartTLS (switching a plain LDAP connection to encrypted partway through) is not used.
- Bind: logging in to AD over LDAP with a username and password. A successful bind proves the password is right.
- CA certificate: the public certificate of the authority that signed the DC's LDAPS certificate (here `ADlab-WIN-CKNEPAOE9L0-CA`). The app uses it to check it is talking to the real DC. It is public, not a secret.
- DN (distinguished name): an object's full address in AD, for example `CN=taskforge-users,CN=Users,DC=ADlab,DC=local`.
- `objectGUID`: AD's permanent ID for an account. It never changes, even if the account is renamed.
- Session: the app's server-side record that a browser is logged in. The browser holds only a random ID in a cookie.
- Cookie flags: `HttpOnly` (page scripts cannot read the cookie), `SameSite=Lax` (the browser does not send it with forms posted from other sites), `Secure` (sent over HTTPS only).
- CSRF (cross-site request forgery): another website making your browser submit this app's forms while you are logged in. A CSRF token is a random value the app puts in its own forms and checks on every submit.
- POST: a browser request that changes something (as opposed to just showing a page).
- Escaped: special characters made harmless before text goes into an LDAP search.
- ConfigMap: a k3s object holding non-secret settings or files.
- NetworkPolicy: a k3s rule limiting which connections a pod may make or receive. "Egress" means outgoing.

#### Requirements
Login and AD
1. Every page and action needs a logged-in session, except the login page, the login form submit, static files, and `/health` (which shows no task or user data). A request without a valid session goes to the login page; nothing else is shown. After login the app always goes to `/`; it never takes a redirect target from the request.
2. Login checks the username and password by binding to the DC over LDAPS (port 636) only. Plain LDAP (389) and StartTLS are never used. The app refuses to start if the directory address is not `ldaps://`.
3. The DC's certificate is always checked against the ADlab CA certificate, and its name must match the DC's name. Checking is never turned off, including in tests run against the real DC. On each connection (never as process-wide defaults) the app sets: certificate required (`OPT_X_TLS_REQUIRE_CERT` = demand), the CA file, TLS 1.2 minimum, referrals off (AD pointing the app at another server is not followed), connect limit 5 seconds and per-operation limit 10 seconds, and then `OPT_X_TLS_NEWCTX` last (python-ldap ignores the TLS settings without it).
4. The user types a plain username (`zeke`); the app adds the domain itself and binds as `ADLAB\zeke` (this form matches only the account's own logon name, never another account's alternative login name). Allowed usernames: letters a-z, digits, `.`, `-`, `_`, 1-20 characters (AD's limit for the plain logon name). Anything else (including `@` and `\`) is refused before contact with AD. Usernames are compared without regard to upper/lower case, as AD does. The password is sent exactly as typed (not trimmed), 1-256 characters.
5. An empty password, or one of only whitespace, is refused before any contact with AD (an LDAP bind with an empty password can succeed as an anonymous login and must never count as a login).
6. After the bind succeeds, using that same bind (the user's own login; there is no service account and no stored AD password of any kind) the app: asks AD who it is logged in as (LDAP "Who am I?") and refuses the login if the answer is empty (anonymous) or is not `ADLAB\<username>`; then searches the search base for `sAMAccountName=<escaped username>` and requires exactly one real entry (zero, or more than one, refuses the login); then reads that entry's `objectGUID` and direct group memberships (`memberOf`).
7. Only direct members of `taskforge-users` may log in; membership through a group nested inside it does not count. The check compares the group's full DN with the configured value (requirement 22) after parsing both, ignoring upper/lower case; the whole DN must match, so a different group with the same short name does not count. A correct password from a non-member is refused.
8. Every failed login shows the same message ("Username or password is wrong, or you don't have access"), whatever the reason: wrong password, unknown user, not in the group, locked or disabled account, expired account, expired password or password that must be changed, or rate-limited. The real reason goes only to the audit log (requirement 18). Exception: if the DC cannot be reached or does not answer within the limits in requirement 3, the message says the login service is unavailable (this reveals nothing about the account).
9. Directory calls run outside the app's main request loop (python-ldap waits while AD answers), so one slow login never stalls other users' pages.
10. A login form that fails validation shows the normal login page with the generic message. It never returns FastAPI's default error body (which contains the submitted values), and request bodies are never logged.

Tasks
11. Each task belongs to one user: an owner column holding the user's `objectGUID` (stored as a Postgres `uuid`, converted from AD's bytes the same way everywhere), added by an Alembic migration. The owner always comes from the session, never from the form. Every task query includes it, so a user can list, add, edit, mark done, reorder and delete only their own tasks. Asking for another user's task by ID gets the same "not found" as a task that doesn't exist. Order (position) and reordering are per user.
12. The migration that adds the owner column deletes every existing task (they have no owner); this carries out Zeke's decision to delete the 2 existing tasks at go-live. Before that migrate step runs in k3s, Zeke takes a `pg_dump` backup kept outside the repo (7.1 backup procedure); `k8s/README.md` puts the backup step before the migrate Job.
13. The one-time SQLite copy (7.1 requirement 13) is finished and inserts tasks without an owner, so it cannot run after this migration. This phase removes `scripts/copy_tasks.py`, its tests, and its three Jobs in `k8s/jobs/` (`copy-tasks`, `move-id-counter`, `verify-copy`); git history keeps them. Docs and tests that mention them are updated.

Sessions and CSRF
14. Sessions are stored server-side, in a Postgres table. The cookie holds only a random session ID (at least 32 random bytes from a cryptographic source), `Path=/`, no `Domain`; the table stores only a hash (one-way fingerprint) of it, so a database backup holds no usable session. The cookie is set `HttpOnly` and `SameSite=Lax`. It is not set `Secure` in this phase, because the app is served over plain HTTP (known limit 2); `Secure` is turned on with TLS in phase 3. A new session ID is issued at login (any earlier one discarded). Expired sessions are deleted.
15. Session timeouts, enforced by the server, fixed at Zeke's values (not settings): logged out after 30 minutes with no requests, and 8 hours after login no matter what. An expired session goes back to the login page.
16. A Log out button on every logged-in page. Log out deletes the session on the server (not only the cookie), and is a CSRF-protected POST. Every logged-in page is sent with `Cache-Control: no-store`, so the browser's Back button does not show tasks after logout.
17. CSRF protection on every form and POST, including login, logout and the drag-and-drop reorder (token sent in a request header). Tokens are random and checked on the server against the session. Before login, the login page gets a short-lived pre-login session holding only a CSRF token; at login it is replaced by a new session and a new token, and the old ones stop working. A request with a missing or wrong token is refused and changes nothing.

Audit log and rate limit
18. Login audit log, in a Postgres table: one entry per login attempt and per logout, with time (UTC, set by the database, not by the app), the username, success or failure, and the failure reason. The username is stored (lower-cased) only if it passed requirement 4 and AD did not report it unknown; otherwise `(invalid username)` or `(unknown user)` is stored, so a password typed into the username box is not kept. Never the password, the session ID or the cookie.
19. The app user may add audit entries and read them, but may never change or delete them. The audit table's migration revokes UPDATE, DELETE and TRUNCATE on it from the app user (overriding 7.1 requirement 16's automatic grants), and `migrations/env.py` re-applies that on every migrate run, as it already does for `alembic_version`, so restoring a backup cannot bring those rights back.
20. Audit entries are kept 90 days. Only the retention step removes them, and only entries older than 90 days. The retention step is a locked-down database function, created by an Alembic migration and owned by the migration user: it takes no input, has the 90 days fixed inside it, runs with its owner's rights (`SECURITY DEFINER`, with a fixed `search_path`), and only the app user may run it (`REVOKE EXECUTE ... FROM PUBLIC`, then `GRANT EXECUTE` to the app user). The app runs it once a day. Because the audit time is set by the database (requirement 18), the app cannot back-date entries to get them deleted early.
21. App-side login rate limit, in addition to AD's lockout (threshold 5, `LockoutObservationWindow` 30 minutes, checked on the DC by Zeke; AD is left unchanged). AD forgets failed tries only after 30 minutes with no new failure, so the app follows the same clock: once a username has 3 failed tries, each less than 30 minutes after the one before, the app refuses further tries for that username, without contacting AD, until 30 minutes have passed since the last of those failures. This is Zeke's "3 failed tries per 30 minutes per username", counted so that AD's count for this app's tries never passes 3.
    - Counted as failures: every try that reached the bind and did not succeed, including a timeout after the request was sent (AD may have counted it). Not counted: "not in group" (the password was right), tries refused before contacting AD (bad input, rate-limited, DC unreachable at connect). A successful login does not reset the count.
    - Counted from Postgres (a hash of the lower-cased username, so the count works even when the audit entry says `(unknown user)`), so it survives restarts.
    - Checking the count and recording the try happen together per username (for example a Postgres advisory lock held from the check until the result is written); the try is recorded before the bind, so tries sent at the same moment still reach AD at most 3 times.
    - Wrong passwords typed elsewhere (for example a Windows login) still count toward AD's 5.

Settings, build and deployment
22. Directory settings come only from environment variables, no defaults, documented in `.env.example` with fake values: directory address (`ldaps://...`), domain, NetBIOS domain name (`ADLAB`), search base, the group's full DN, and the path of the CA certificate file. Missing, bad or unreadable settings (including a CA file that is missing) stop the app at startup with a clear error. The app does not contact the DC at startup. In k3s the CA certificate is mounted from a ConfigMap (not a Secret; it is public).
23. LDAP library: `python-ldap` (Zeke's decision: `ldap3`'s last stable release is 2.9.1 from July 2021, with only release candidates since, while `python-ldap` is actively released, with releases in 2026; dates verified by Zeke 2026-12-15). It is built from source and needs system packages: to build, a C compiler and the OpenLDAP and SASL (login-method library) development headers; to run, the OpenLDAP client and SASL libraries. The Dockerfile installs these, and the build-only packages are not left in the final image (a multi-stage build: one stage compiles, a clean stage receives only the result). CI installs the same build packages before installing Python packages. Exact package names for the image's Debian release are listed in the PR.
24. CI's image check (the `docker-build` job) gives the container fake directory settings and a throwaway CA file, so the app starts without a DC.
25. An egress NetworkPolicy on the app's pods (`app=taskforge`) allows only DNS, Postgres (`taskforge-db:5432`) and the DC on port 636. Checked in `tests/test_k8s_manifests.py`.
26. Phase 1's database rules still hold (app user only, parameterized SQL, migrations by Alembic as the migration user). The new tables (sessions, audit log) are created by an Alembic migration.
27. Tests (automated, `pytest`, no real AD; CI cannot reach the lab): a fake directory inside Python stands in for AD and covers every automated acceptance test below. Real AD behavior is proven only by the live tests AT-L1 to AT-L6, run by hand.
28. Docs: README, `k8s/README.md` and project `CLAUDE.md` explain the new settings, getting the CA certificate into the app, the backup before the go-live migration, the known limits below, and how to run the live tests.

#### Known limits
1. Removal from `taskforge-users`, or disabling the account in AD, takes effect at the user's next login, up to 8 hours later (accepted by Zeke). With no service account the app cannot re-check a logged-in user.
2. Plain HTTP only, on this PC (accepted by Zeke): the k3s port-forward on localhost:8080 and Compose on 127.0.0.1:8000. The password travels unencrypted between browser and app, on this PC only. TLS is planned for phase 3; until then the app is never published beyond this PC.
3. Anyone who can reach the login page can block a user's logins for 30 minutes by typing 3 wrong passwords for that username (accepted by Zeke). This is the cost of stopping before AD's lockout.

#### Security rules for this phase
- No AD password is ever stored, logged, printed, put in an error message or response, or sent anywhere except the LDAPS bind.
- No service account; the app holds no AD credentials at all.
- LDAPS only, certificate checked (requirements 2 and 3).
- The login page never echoes the password back, including after a failed validation (requirement 10).
- The app connects to the DC on port 636 only, enforced by the egress NetworkPolicy (requirement 25).
- The app is not published beyond this PC until TLS is added (known limit 2).
- gitleaks and the dependency scan still pass; each new dependency is named with the reason it is needed.

#### Acceptance tests
Automated (pytest, fake directory):
- AT1. Not logged in: every task page and action redirects to login or is refused; no task text appears in any response. `/health` still answers. A redirect target given in the request after login is ignored.
- AT2. Correct password, direct member of `taskforge-users`: logged in, sees own task list. The bind used `ADLAB\<username>`, over `ldaps://`, and StartTLS was never called.
- AT3. Correct password, not in the group: refused, generic message, audit entry "not in group".
- AT4. Correct password, member only through a nested group: refused. Member of a different group also named `taskforge-users` (different DN): refused. Group DN returned in different upper/lower case: accepted.
- AT5. Wrong password, unknown user, locked account, disabled account, expired account, expired password, password that must be changed: each refused with the identical message; each audit entry has the right reason.
- AT6. Empty password, and a whitespace-only password: refused with no directory call made. A password with spaces at the ends reaches the directory unchanged.
- AT7. Usernames containing `@`, `\`, LDAP special characters (`*`, `(`, `)`, NUL, `,`, `=`), over-long, or empty, and an over-long password: refused with no directory call made, the normal login page shown, and neither value appears in the response or the audit table.
- AT8. `Zeke` and `zeke` are the same user (same tasks, same rate-limit count).
- AT9. "Who am I?" returns anonymous or a different account: refused. The user search returns 0 entries, or 2 entries: refused.
- AT10. App started with an `ldap://` address, with any directory setting missing, or with a CA file path that does not exist: exits with a clear error, no password shown.
- AT11. DC unreachable or not answering: login fails within the time limits with the "unavailable" message; no session created; while one login hangs, another logged-in user's task page still loads.
- AT12. The LDAP connection has certificate checking set to demand, the CA file, TLS 1.2 minimum, referrals off, the time limits, and a new TLS context made after those settings.
- AT13. User A cannot see, edit, mark done, reorder or delete user B's tasks, including by guessing task IDs or sending an owner in the form; each attempt gets "not found" and B's task is unchanged. A reorders their own tasks while B has open tasks: it succeeds and B's order is unchanged. Tasks are stored under the `objectGUID`; a user renamed in the fake directory (same `objectGUID`) still sees their tasks.
- AT14. Idle 30 minutes: next request goes to login. 8 hours after login, even with steady activity: goes to login. (Clock is faked in tests.) Expired sessions are removed from the sessions table.
- AT15. Log out: the old session ID no longer works, even if the cookie is replayed. Every logged-in page has a Log out button and `Cache-Control: no-store`.
- AT16. Session ID and CSRF token change at login; a session ID or CSRF token from before login is not accepted afterwards. The sessions table holds no raw session ID.
- AT17. Cookie has `HttpOnly`, `SameSite=Lax`, `Path=/` and no `Domain`.
- AT18. Rate limit: after 3 failures for one username, each less than 30 minutes after the one before, the 4th try is refused without a directory call, even with the right password; another username is unaffected; refused tries and "not in group" do not count; a success does not reset the count; failures at minutes 0, 1 and 2 keep the username refused until minute 32 (30 minutes after the last failure), not minute 30; tries work again after that; the count survives an app restart; 10 tries for one username sent at the same moment make at most 3 directory calls.
- AT19. CSRF: every POST (login, logout, add, edit, done, reorder, delete) with a missing or wrong token is refused and changes nothing.
- AT20. Audit log: entries for success, each failure reason, rate-limited tries and logout, with the time set by the database; the test password string appears nowhere in the audit table, the sessions table or app output; a password-like string typed as the username of an account that doesn't exist is stored as `(unknown user)`.
- AT21. Audit retention: entries older than 90 days are deleted; younger ones are kept.
- AT22. Go-live migration: on a database holding tasks, the migration leaves zero tasks and the owner column in place; running it twice changes nothing the second time.
- AT23. The app user cannot change tables, and cannot change, delete or truncate audit entries, including after a backup is restored and migrations are run.
- AT24. The built image contains no C compiler or development headers. The `docker-build` CI job starts the image with fake directory settings.
- AT25. The egress NetworkPolicy exists and allows only DNS, Postgres 5432 and the DC on 636.
- AT26. `scripts/copy_tasks.py`, its tests and its three Jobs are gone, and no doc or test still refers to them.

Live, by hand against ADlab (Zeke, or an agent with Zeke watching):
- AT-L1. `zeke` logs in through the k3s copy over LDAPS; certificate checked.
- AT-L2. `testuser2` logs in (another browser or private window). Each adds a task; neither sees the other's task, and opening the other's task ID by URL gets "not found".
- AT-L3. An AD account not in `taskforge-users` is refused with the generic message.
- AT-L4. Wrong password 3 times for `testuser2`: the app's rate limit stops the 4th try. Wait just over 30 minutes after the last wrong try, then 3 wrong again: the AD account is still not locked (it still logs in after the next wait). The audit log shows every attempt and no password.
- AT-L5. With a wrong CA certificate file mounted, login fails (the app does not connect to an unchecked DC).
- AT-L6. With the directory address set to `ldaps://192.168.56.101` (the IP, which does not match the certificate's name), login fails.

#### Definition of done (phase 2)
- Every acceptance test above passes (automated in CI, live ones run and recorded)
- The 2 old tasks backed up, then deleted at go-live
- Secret scan and dependency scan pass; built image checked for credentials and for build-only packages
- README.md, `k8s/README.md`, project `CLAUDE.md` updated, including the known limits
- Zeke has approved the merge and each deploy

#### Open items (all resolved, verified 2026-12-15)
- Resolved: the CA's public certificate was taken out of the DC VM (DER, SHA-256 fingerprint 06:61:E3:C5:7E:9B:9E:CB:8C:7C:96:1C:32:49:34:98:14:17:D7:69:42:B7:69:25:A6:D4:CB:A4:EE:D7:3E:44; `openssl s_client` with it returns "Verify return code: 0"). It is in the repo as PEM, `certs/adlab-ca.pem`, and in the ConfigMap `k8s/adlab-ca-configmap.yaml`.
- Resolved: k3s resolves `WIN-CKNEPAOE9L0.ADlab.local` to 192.168.56.101 through `hostAliases` in the app's Deployment (not a CoreDNS change). Docker Compose does the same with `extra_hosts`.
- Resolved: the DC's clock is fixed (Central time, w32time syncing).
- Resolved: port 636 is reachable from a k3s pod.
- Resolved: the group's DN is `CN=taskforge-users,CN=Users,DC=ADlab,DC=local`.

#### Open questions for Zeke
None. The 6 questions of draft 2 (kept in `backups/SPEC.v1.8-draft2.md`) were answered by Zeke on 2026-12-15; see the decisions log (section 9).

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
- v2 phase 2 tasks: each user sees only their own tasks; the owner is the user's `objectGUID`, not the username (Zeke, 2026-12-15)
- v2 phase 2 access: only direct members of the AD group `taskforge-users` may log in, not members of nested groups; the group check uses the user's own bind, no service account (Zeke, 2026-12-15)
- v2 phase 2 username: the user types plain `zeke`; the app adds the domain (Zeke, 2026-12-15)
- v2 phase 2 data: the 2 existing tasks are deleted at go-live (Zeke, 2026-12-15)
- v2 phase 2 directory: LDAPS only, never plain LDAP (Zeke, 2026-12-15)
- v2 phase 2 sessions: 30 minutes idle and 8 hours absolute timeout, enforced server-side, plus a Log out button; sessions in a Postgres table (Zeke, 2026-12-15)
- v2 phase 2 rate limit: app-side, 3 failed tries per 30 minutes per username, in addition to AD's lockout (threshold 5); 30 matches AD's `LockoutObservationWindow` (30 minutes, checked on the DC), so the app always stops before AD locks the account; AD left unchanged (Zeke, 2026-12-15)
- v2 phase 2 audit: login audit log with time, username, success/fail, never passwords; in a Postgres table; entries kept 90 days (Zeke, 2026-12-15)
- v2 phase 2 known limit: removal from `taskforge-users`, or disabling the account, takes effect at the next login (up to 8 hours); documented (Zeke, 2026-12-15)
- v2 phase 2 known limit: plain HTTP only, on this PC (127.0.0.1), until TLS in phase 3; documented (Zeke, 2026-12-15)
- v2 phase 2 LDAP library: `python-ldap`, not `ldap3` (`ldap3`'s last stable release is 2.9.1, July 2021, only release candidates since; `python-ldap` is actively released, with releases in 2026; dates verified by Zeke 2026-12-15); its system packages are noted for the Dockerfile (Zeke, 2026-12-15)
- v2 phase 2 tests: a fake directory for automated tests; real AD proven by live tests, including a second account, `testuser2`, proving users cannot see each other's tasks (Zeke, 2026-12-15)
- v2 phase 2 audit retention: a locked-down database function deletes audit entries older than 90 days, run once a day (Zeke, 2026-12-15)
- v2 phase 2 known limit: anyone reaching the login page can block a username for 30 minutes with 3 wrong passwords; documented (Zeke, 2026-12-15)
- v2 phase 2 cleanup: the SQLite copy script, its tests and its 3 k3s Jobs are removed in this phase; git history keeps them (Zeke, 2026-12-15)
- v2 phase 2 usernames: letters a-z, digits, `.`, `-`, `_`, 1-20 characters; `zeke` and `testuser2` fit (Zeke, 2026-12-15)
- v2 phase 2 order: login ships before the Helm chart work (Zeke, 2026-12-15)
- SPEC v1.8 approved: section 7.2, v2 phase 2: AD login (Zeke, 2026-12-15)

## 10. Open questions
None. Phase 2's questions were all answered by Zeke on 2026-12-15; see the decisions log.
