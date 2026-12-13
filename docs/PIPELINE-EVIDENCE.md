# Pipeline evidence: mistakes the pipeline caught

These are real cases from building taskforge where a mistake was made and caught. Cases 1-7
were caught before they were merged; case 8 was caught after merge, during a live deploy. Each
one lists what went wrong, what caught it (where that's known), and what
changed.

**How to read the "Evidence" lines.** Each case was checked against the git history (the
saved record of every change, where each saved change is a **commit**) and the GitHub pull
requests (PRs). Where a commit or PR shows it, there's a link. Where the repo can only show
part of the story, the rest is marked **from session notes, not verifiable in repo**. Session
notes are the record from the AI working sessions. They aren't stored in this repo. Results
that Zeke saw on his own k3s cluster are marked **from the live k3s run, not verifiable in
repo**.

A note on authorship: every commit in this repo is recorded under Zeke's git name, including
the ones agents made. Agent-made commits usually end with a `Co-Authored-By: Claude` line, so
that line is the main way to tell them apart in the history.

---

## 1. The python-multipart minimum version was too low

- **What went wrong:** The add-task feature set the library `python-multipart` (FastAPI uses
  it to read form posts) to `>=0.0.18` in `requirements.txt`, so any version from 0.0.18 up
  could be installed.
- **What caught it:** An outside review (from session notes, not verifiable in repo) found
  that later releases (0.0.26 and 0.0.31) carried fixes. The 0.0.18 minimum would still allow
  installing a version without those fixes.
- **What changed:** The minimum went up to `>=0.0.31` before the feature merged. The next PR
  added a `pip-audit` job to CI (continuous integration: the checks GitHub runs on every pull
  request). It fails the build on any library with a known vulnerability. From session notes,
  not verifiable in repo: that this gap, with no automatic check looking for vulnerable
  libraries, is why `pip-audit` was added.
- **Evidence:**
  - `>=0.0.18` added in commit [`86c0141`](https://github.com/ezekiel06/taskforge/commit/86c0141).
  - Raised to `>=0.0.31` in commit [`97d5043`](https://github.com/ezekiel06/taskforge/commit/97d5043).
    Both commits are in [PR #2](https://github.com/ezekiel06/taskforge/pull/2).
  - The `pip-audit` job was added in commit [`9b5b3a0`](https://github.com/ezekiel06/taskforge/commit/9b5b3a0)
    ([PR #3](https://github.com/ezekiel06/taskforge/pull/3)), the PR that came right after.
    Later, [PR #4](https://github.com/ezekiel06/taskforge/pull/4) extended it to
    `requirements-dev.txt` and added a weekly scan.
  - From session notes, not verifiable in repo: that an outside review caught this, the
    specific 0.0.26 and 0.0.31 fixes, and that this gap is the reason `pip-audit` was added.
    The commit messages don't say why.

## 2. The README rewrite had factual errors and overstated claims

- **What went wrong:** The first draft of the README rewrite contained 3 factual errors and
  10 overstated claims.
- **What caught it:** The `code-reviewer` agent, which checked the README's claims against
  the repo.
- **What changed:** All of them were fixed before the merge (from session notes, not
  verifiable in repo: only the corrected README was committed).
- **Evidence:**
  - Commit [`dcdfc9a`](https://github.com/ezekiel06/taskforge/commit/dcdfc9a)
    ([PR #12](https://github.com/ezekiel06/taskforge/pull/12)) says: "Claims fact-checked
    against the repo by the code-reviewer agent."
  - From session notes, not verifiable in repo: the counts (3 errors, 10 overstated claims)
    and what each one was. Only the corrected README was committed.

## 3. The README's honesty note overstated Zeke's role

- **What went wrong:** The README note on how the code was made said that Zeke "wrote and
  approved the spec" and "reviewed each change". In fact the spec text was drafted by AI from
  his answers, and code review was done by AI review agents.
- **What caught it:** It was spotted while the README PR was still open. From session notes,
  not verifiable in repo: who or what noticed it.
- **What changed:** The note was rewritten before the merge (from session notes, not
  verifiable in repo: that the new wording is Zeke's own). It now says
  he set the requirements and made the decisions, the spec text was drafted by AI, he checked
  each feature in a real browser, he approved every merge and deploy, and code review was done
  by AI review agents.
- **Evidence:** The before and after text are both in the diff of commit
  [`c720e3b`](https://github.com/ezekiel06/taskforge/commit/c720e3b)
  ([PR #12](https://github.com/ezekiel06/taskforge/pull/12)).

## 4. The working folder switched to main right after branching

- **What went wrong:** During the reorder feature, seconds after the feature branch was
  created, the working folder was switched back to `main`. Without a fix, the work would have
  been committed to `main` on Zeke's PC. It would not have reached GitHub on its own, because
  the agent hooks block `git push`.
- **What caught it:** The `security-reviewer` agent, before anything was committed.
- **What changed:** The work was committed on the feature branch and merged through
  [PR #9](https://github.com/ezekiel06/taskforge/pull/9).
- **Evidence:** From session notes, not verifiable in repo. The history only shows the
  successful result (commit [`28196e0`](https://github.com/ezekiel06/taskforge/commit/28196e0)
  on the feature branch). It doesn't show the near-miss.

## 5. An agent's commit to SPEC.md was blocked

- **What went wrong:** An agent tried to commit a change to `SPEC.md`, the spec Zeke approves.
- **What caught it:** Claude Code's built-in safety check blocked the commit.
- **What changed:** Zeke now commits spec changes himself.
- **Evidence:**
  - The block itself: from session notes, not verifiable in repo. A blocked commit leaves no
    trace in git.
  - Consistent with the new rule: the spec-only commits
    [`c5a9874`](https://github.com/ezekiel06/taskforge/commit/c5a9874) (spec v1.2) and
    [`94faa2e`](https://github.com/ezekiel06/taskforge/commit/94faa2e) (spec v1.3) have no
    `Co-Authored-By: Claude` line, and neither does
    [`97d5043`](https://github.com/ezekiel06/taskforge/commit/97d5043), which changed both
    the spec and `requirements.txt`. From the repo alone, it can't be told which later commit
    carried the change that was blocked.

## 6. The first hooks called `python`, which doesn't exist on Zeke's PC

- **What went wrong:** The first version of the agent hooks (the guard scripts Claude Code runs
  before an agent's action) started them with `python`. Zeke's PC only has the `py` launcher.
  So the hooks would have failed silently, and the guardrails wouldn't have run.
- **What caught it:** It was found before the first commit. From session notes, not
  verifiable in repo: what found it.
- **What changed:** The hook commands were changed to `py`.
- **Evidence:**
  - The first committed version of `.claude/settings.json` (commit
    [`56ef32b`](https://github.com/ezekiel06/taskforge/commit/56ef32b)) already uses `py`.
  - The earlier `python` version exists only in a local backup that isn't in git
    (`backups/settings.v1.json`), so it can't be shown in the repo.
  - From session notes, not verifiable in repo: that Zeke's PC has only `py`, and that the
    hooks would have failed silently.

## 7. An agent added features nobody asked for

- **What went wrong:** An agent built extras that weren't in the request or the spec.
- **What caught it:** From session notes, not verifiable in repo: that this happened, and how
  the extras were found.
- **What changed:** Agent prompts now say "don't add anything not in this prompt or SPEC.md."
- **Evidence:**
  - Related, in the repo: spec v1.2 (commit
    [`c5a9874`](https://github.com/ezekiel06/taskforge/commit/c5a9874)) records Zeke's decision
    on two agent extras: "Kept agent extras: 'All tasks are done.' message and crossed-out
    completed tasks." The repo doesn't say whether this is the same incident.
  - The prompt wording: from session notes, not verifiable in repo. Prompts are given to the
    agents in each session and aren't stored here. In the repo, the
    [`code-reviewer`](../.claude/agents/code-reviewer.md) agent also checks that a change does
    what SPEC.md says, "nothing more".

## 8. New pods couldn't reach Postgres for their first few seconds

Unlike the cases above, this one was not caught before merge. The test suite passed; the
problem only showed up when Zeke ran the real deploy on k3s on 2026-12-13.

- **What went wrong:** Phase 1B added a NetworkPolicy (a k3s network rule) that lets only
  taskforge's own pods reach Postgres. On the live cluster, a brand-new pod is blocked for its
  first few seconds, until k3s has added that pod to the rule (from the live k3s run, not
  verifiable in repo). The one-off Jobs (create users,
  migrate, copy tasks, and so on) connect as soon as they start, so they could fail even though
  nothing was wrong with them. The automated tests run Postgres in Docker without k3s, so they
  could not see this.
- **What caught it:** Zeke's live run of the step 18 checks. A test pod with the right label
  got "no response" from Postgres right away, but "accepting connections" after `sleep 15`
  (from the live k3s run, not verifiable in repo).
- **What changed:** [PR #20](https://github.com/ezekiel06/taskforge/pull/20): every Job now
  retries its first connection for up to 60 seconds (`DB_CONNECT_WAIT_SECONDS=60`). Only
  "can't reach the database yet" errors are retried; a wrong password still fails at once. The
  app itself never waits. The step 18 checks in k8s/README.md now wait 15 seconds before
  testing, with the reason written next to them. The rebuilt image was deployed and a
  migrations Job passed with it (from the live k3s run, not verifiable in repo).
- **Evidence:**
  - Commit [`d9ce4b6`](https://github.com/ezekiel06/taskforge/commit/d9ce4b6)
    ([PR #20](https://github.com/ezekiel06/taskforge/pull/20)) describes the live finding and
    the fix, with tests in `tests/test_connect_retry.py`.
  - From the live k3s run, not verifiable in repo: the "no response" then "accepting
    connections" results, that 1 task was copied and checked, that the backup restore
    fingerprint matched, that all step 18 checks passed, and that the rebuilt image's migrate
    Job passed.
