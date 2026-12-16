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
Python, FastAPI, Jinja2 templates + small JavaScript (delete popup, drag-and-drop), Postgres 19 (via SQLAlchemy, tables by Alembic), Docker Compose locally, then k3s. k3s runs Postgres: Zeke did Part A of `k8s/README.md` (the one-time move from SQLite) and Part C (hardening) on 2026-12-13. Later k3s updates follow "After a code change" in `k8s/README.md` (migrations Job before restarting the app).

## Database (Postgres, SPEC 7.1)
- Settings come only from env vars: `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_APP_USER`/`DB_APP_PASSWORD` (app), `DB_MIGRATION_USER`/`DB_MIGRATION_PASSWORD` (Alembic). Read in `app/settings.py`; no defaults.
- Local: `docker compose up -d db`, then once `docker compose run --rm create-users`, then `docker compose run --rm migrate`, then `docker compose up -d --build app`. Zeke's `.env` supplies the values; agents never read or write it.
- Table changes only through a new Alembic migration in `migrations/versions/`, run as the migration user. The app never runs migrations and must never use the superuser.
- `pytest` needs Docker running: `tests/conftest.py` starts a throwaway Postgres (random passwords, 127.0.0.1, random port). Never point tests at the Compose database.
- The Postgres image digest is the same in `compose.yaml`, `.github/workflows/ci.yml`, `tests/conftest.py`, `k8s/postgres-deployment.yaml` and the restore-test command in `k8s/README.md`; change them all together (tests check this).
- k3s: Postgres is `k8s/postgres-*.yaml` (Service `taskforge-db`, ClusterIP only; disk `taskforge-pgdata`; `postgres-networkpolicy.yaml` admits only pods labeled `app=taskforge` or `app=taskforge-job`, so any new pod that needs Postgres must carry one of those, and no other pod may). Every pod sets `seccompProfile: RuntimeDefault`. `app/create_db_users.py` revokes PUBLIC access to `postgres` and `template1` (`BUILT_IN_DATABASES`); databases made before 2026-12-13 need the one-time command in k8s/README.md step 17 / README.md. Passwords are three Secrets Zeke creates by hand: `taskforge-db-superuser` (Postgres pod only, as a file), `taskforge-db-migration`, `taskforge-db-app` (the only one the app gets). One-off Jobs in `k8s/jobs/` (create-users, migrate) are started with `kubectl create -f`, delete themselves 10 minutes after finishing, and are kept out of `k8s/` so `apply -f .` never runs them.
- `DB_CONNECT_WAIT_SECONDS` (0-600, default 0): one-off tools (create_db_users, Alembic) retry their first connection that long, via `settings.connect_with_retry`; only unreachable/starting-up errors are retried (an allow-list of driver messages, `UNREACHABLE_MESSAGES`, because psycopg gives a wrong password no error code), never a wrong password. Every k3s Job sets 60 because a new pod is blocked by the NetworkPolicy for its first few seconds; the app never waits (SPEC 7.1 req 3).
- No code reads SQLite any more (the one-time copy script and its Jobs were removed in phase 2; git history, commit `1fdb925`). `k8s/pvc.yaml` (`taskforge-data`) is the old SQLite disk: never delete it; Zeke does, by hand.
- After any `pg_restore`, run the migrate step: a restore re-creates `alembic_version` and `login_audit`, and default privileges give the app user write access again; `migrations/env.py` runs `app/privileges.py` `LOCK_DOWN` to take it back (no writes to `alembic_version`; no UPDATE/DELETE/TRUNCATE on `login_audit`).

## AD login (SPEC 7.2, branch feature/ad-login; go-live is k8s/README.md Part D, not done yet)
- Login: `app/directory.py` (rules: bind `ADLAB\<user>`, "who am I?", exactly one entry, `objectGUID` via `uuid.UUID(bytes_le=...)`, direct `memberOf` by full DN via `app/dn.py`). `app/ldap_connection.py` is the only python-ldap code (per-connection TLS options, `OPT_X_TLS_NEWCTX` last). `app/auth.py`: sessions, CSRF, rate limit, audit, daily maintenance. `app/main.py` `session_gate` middleware requires a login on every path except `/login`, `/health`, `/static/`.
- Settings: `LDAP_URL` (must be `ldaps://`), `LDAP_DOMAIN`, `LDAP_NETBIOS_DOMAIN`, `LDAP_SEARCH_BASE`, `LDAP_GROUP_DN`, `LDAP_CA_CERT_FILE`; read and checked in `app/directory_settings.py` at startup, no defaults, not secrets. No service account and no AD password anywhere; no new Secret.
- CA: `certs/adlab-ca.pem` (Compose mounts it) and `k8s/adlab-ca-configmap.yaml` (ConfigMap `taskforge-adlab-ca`) hold the same PEM; SHA-256 `06:61:E3:...:3E:44`. k3s resolves the DC by `hostAliases` in `k8s/deployment.yaml` (not CoreDNS); `k8s/app-networkpolicy.yaml` limits the app pod's egress to DNS, Postgres 5432, 192.168.56.101:636.
- Every time check uses the database clock (`now()`); tests shift stored timestamps as the migration user. `login_audit.at` is forced by a trigger; only `purge_old_login_audit()` (SECURITY DEFINER) deletes audit rows. Rate limit counts rows in `login_attempts` under a per-username advisory lock.
- python-ldap has no Windows build: `requirements.txt` skips it on win32; locally the tests use `tests/fake_directory.py` (via `tests/helpers.py` `AuthedClient`, `tests/fake_server.py` for uvicorn subprocesses); tests needing the real library run in CI. The Dockerfile compiles it in a build stage; the final image has no compiler.
- `.claude/hooks/guard_bash.py` blocks any Bash command whose text holds a recursive force delete or kubectl's apply/delete verbs, even inside a heredoc: edit files containing them (Dockerfile, k8s/README.md) with the file tools.
- Known limits (accepted, SPEC 7.2): plain HTTP between browser and app on this PC only until phase 3 (never expose it); group removal/disable takes effect at next login (up to 8 h); 3 wrong passwords block a username for 30 min. Live tests AT-L1..AT-L6 are k8s/README.md D8 (Zeke runs them).
- `auth.login` allows `LOGIN_SLOTS` (4) logins at once and waits at most `LOCK_WAIT_S` for a username's advisory lock; otherwise "unavailable", not counted, AD not asked (keeps slow logins from starving the DB pool).
