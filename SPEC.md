# Spec: taskforge (Agentic SDLC Pilot)

Status: v1.4, approved by Zeke 2026-12-12. Changes need a new version + backup.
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
| Database | SQLite | The whole database is one file |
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

## 10. Open questions
None.
