# Run taskforge on k3s (inside WSL Ubuntu), with Postgres

These steps run the app and its Postgres database in the k3s already installed in your WSL Ubuntu.
You run every command yourself. After typing or pasting each command, press **Enter**, then wait
until the window shows a new prompt before the next one. If a command prints something different
from what a step says to expect, **stop** and send the output to Claude.

Two kinds of window are used:
- **PowerShell window**: Start menu, type `PowerShell`, open "Windows PowerShell".
- **Ubuntu window**: Start menu, type `Ubuntu`, open "Ubuntu".

The first `sudo` command in an Ubuntu window asks for your Ubuntu password: type it (nothing shows
while you type), then press Enter. Docker Desktop must be running (whale icon in the taskbar tray)
for the PowerShell steps.

**Every time you open a new Ubuntu window**, first go to this folder (the commands below rely on it):

    cd "/mnt/c/Users/zekeh/Projects/Agentic Project/k8s"

Press Enter.

## What the files do

| File | What it does |
|---|---|
| `postgres-deployment.yaml` | Runs Postgres 19 (pinned to an exact image) as its own ordinary user, not root. Its admin (superuser) password comes from a Secret you create in step 4. |
| `postgres-pvc.yaml` | Postgres's own 1 GB disk (`taskforge-pgdata`). Tasks live here and survive restarts and new images. |
| `postgres-service.yaml` | Gives Postgres a fixed name inside k3s (`taskforge-db`). Reachable **only inside k3s**, never from your PC or network. |
| `postgres-networkpolicy.yaml` | A network rule: inside k3s, only the app's pods and the one-off jobs' pods may reach Postgres. Every other pod is blocked (step 18 checks it). |
| `deployment.yaml` | Runs 1 copy of the app as an ordinary user, using the image `taskforge:v2` you import below (never downloaded). It logs in to Postgres as the app user only. |
| `service.yaml` | Gives the app a fixed address inside k3s. Not opened to your network; you reach it from this PC only (step 13). |
| `pvc.yaml` | **The old SQLite disk (`taskforge-data`): do not delete.** It holds the tasks from before Postgres. Nothing uses it any more; it stays until you delete it by hand (step 16). |
| `adlab-ca-configmap.yaml` | The ADlab certificate authority's **public** certificate (not a secret). The app uses it to check it is really talking to your domain controller before sending a password. |
| `app-networkpolicy.yaml` | A network rule for the app's pod: it may only look up names, reach Postgres, and reach the domain controller on port 636 (LDAPS). Everything else going out is blocked. |
| `jobs/*.yaml` | One-off jobs (a Job runs a command once, then stops): create the database users, and run migrations (table changes). Each removes itself 10 minutes after it finishes, so **read its output straight away**. They are in their own folder so applying this folder never starts one by accident. |

**Logins (Part D):** the app checks each login against your Active Directory domain controller
(`WIN-CKNEPAOE9L0.ADlab.local`, 192.168.56.101) over LDAPS, as the person logging in. It holds **no
AD password of its own** (no service account), so this part needs **no new Secret**.

**What deleting a disk does:** k3s's default storage deletes the data together with its claim.
Deleting `taskforge-pgdata` erases every task in Postgres; deleting `taskforge-data` erases the old
SQLite file. Never run `kubectl delete -f` on this folder.

**A job's first lines may say it can't reach the database yet**, for example
`alembic: attempt 1: Could not connect to database 'taskforge' ... Trying again in 3s (gives up after 60s).`
That is normal: for its first few seconds a new pod is blocked by the network rule
(`postgres-networkpolicy.yaml`) until k3s has added it. Each job waits up to 60 seconds for its
first connection. Only if the last line still says it could not connect (without `Trying again`),
or says `FAILED`, did the job really fail. A wrong password or other login problem is never
retried: it fails at once.

**If a job's output never appears** (`logs` gives up after 2 minutes), run this, with the job's
name from that step (for example `migrate`), and send the output to Claude:

    sudo k3s kubectl describe pod -l job=migrate

**Passwords:** three Secrets (cluster objects for passwords) hold them: `taskforge-db-superuser`,
`taskforge-db-migration` and `taskforge-db-app`. You create them in step 4 from random passwords
that are never shown and never typed. The repo only names them. The app gets only the app
password; the other two are used only by the Postgres server and the one-off jobs.

---

# Part A: move from SQLite to Postgres (once)

**Done on 2026-12-13.** Part A is kept because Part B and Part D send you back to some of its
steps (1-3 build and load the image, 7 migrations, 12-13 start and open the app, 14-15 backups).
Its task-copy steps (8-11) used tools that were removed once the copy was finished
(SPEC.md 7.2, requirement 13); they are in git history (commit `1fdb925`) if ever needed.

Steps 1-16, in order. The old app keeps running until step 8. The new version gets its own image
name, `taskforge:v2`, so the old app's image (`taskforge:local`) is never replaced and you can go
back to the old app at any time (see "If something fails" after step 11, and "Going back" after step 13).

## 1. Build the image (PowerShell window)

    cd "C:\Users\zekeh\Projects\Agentic Project"

Press Enter.

    docker build -t taskforge:v2 .

Press Enter. Wait for it to finish (the last lines mention `naming to docker.io/library/taskforge:v2`).

## 2. Save the image to a file (same PowerShell window)

k3s does not use Docker's images, so the image is copied over as a file.

    docker save taskforge:v2 -o C:\Users\zekeh\taskforge-image.tar

Press Enter. It finishes with no message.

## 3. Load the image into k3s (Ubuntu window)

    sudo k3s ctr images import /mnt/c/Users/zekeh/taskforge-image.tar

Press Enter. It prints a line ending in `done` or `saved`.

Check it arrived:

    sudo k3s ctr images ls -q | grep taskforge

Press Enter. You should see `docker.io/library/taskforge:v2` (and `docker.io/library/taskforge:local`, the old app's image, which stays).

Delete the file, it is no longer needed:

    rm /mnt/c/Users/zekeh/taskforge-image.tar

Press Enter.

## 4. Make the three passwords and their Secrets (same Ubuntu window)

Make a private folder (only you can open it) and three random passwords in it. Each is 48
random characters, written straight to a file: you never see or type it. The folder is in
`/dev/shm`, which lives in memory only, so the files never reach the disk.

    mkdir -m 700 /dev/shm/taskforge-secrets

Press Enter.

    for n in superuser migration app; do openssl rand -hex 24 | tr -d '\n' > /dev/shm/taskforge-secrets/$n; done

Press Enter. It finishes with no message.

Create the three Secrets from those files, one command at a time:

    sudo k3s kubectl create secret generic taskforge-db-superuser --from-file=password=/dev/shm/taskforge-secrets/superuser

Press Enter. Expect `secret/taskforge-db-superuser created`.

    sudo k3s kubectl create secret generic taskforge-db-migration --from-file=password=/dev/shm/taskforge-secrets/migration

Press Enter. Expect `secret/taskforge-db-migration created`.

    sudo k3s kubectl create secret generic taskforge-db-app --from-file=password=/dev/shm/taskforge-secrets/app

Press Enter. Expect `secret/taskforge-db-app created`.

Now delete the password files; k3s keeps its own copy:

    shred -u /dev/shm/taskforge-secrets/* && rmdir /dev/shm/taskforge-secrets

Press Enter. It finishes with no message.

## 5. Start Postgres (same Ubuntu window)

    sudo k3s kubectl apply -f postgres-pvc.yaml -f postgres-service.yaml -f postgres-networkpolicy.yaml -f postgres-deployment.yaml

Press Enter. Expect four lines: `persistentvolumeclaim/taskforge-pgdata created`,
`service/taskforge-db created`, `networkpolicy.networking.k8s.io/taskforge-db-ingress created`,
`deployment.apps/taskforge-db created`.

    sudo k3s kubectl rollout status deployment/taskforge-db

Press Enter. Wait for `deployment "taskforge-db" successfully rolled out` (the first start can take
a minute or two while k3s downloads the Postgres image). If it stays stuck, press **Ctrl+C**, then
run this and send the output to Claude:

    sudo k3s kubectl describe pod -l app=taskforge-db

## 6. Create the two database users (same Ubuntu window)

The *migration user* owns the tables and is used only to change them; the *app user* can only
read and write tasks.

    sudo k3s kubectl create -f jobs/create-users.yaml

Press Enter. Expect `job.batch/taskforge-create-users created`. Then show its output:

    sudo k3s kubectl logs -f job/taskforge-create-users --pod-running-timeout=2m

Press Enter. Expect `create_db_users: created 'taskforge_migrator' (migrations) and 'taskforge_app' (app) in database 'taskforge'.`

## 7. Create the tables (same Ubuntu window)

    sudo k3s kubectl create -f jobs/migrate.yaml

Press Enter. Expect `job.batch/taskforge-migrate created`.

    sudo k3s kubectl logs -f job/taskforge-migrate --pod-running-timeout=2m

Press Enter. The last line should be `Running upgrade  -> 0001, Create the tasks table...`.
(When there is nothing new to run, as on later runs, the last line is `Will assume transactional DDL.` instead; that is fine too.)

## 8. Stop the old app (same Ubuntu window)

From here until step 12 the app is off, so no task can change during the copy.

    sudo k3s kubectl scale deployment/taskforge --replicas=0

Press Enter. Expect `deployment.apps/taskforge scaled`.

    sudo k3s kubectl get pods -l app=taskforge

Press Enter. Repeat it (press the Up arrow, then Enter) until it says `No resources found in default namespace.`

## 9-11. Copy the tasks, move the ID counter, check the copy (done 2026-12-13)

These steps were done on 2026-12-13 (1 task copied and checked). The three jobs they used and
the copy script were removed in phase 2, because tasks now need an owner and the copy could no
longer run (SPEC.md 7.2, requirement 13).
Git history keeps them (commit `1fdb925`). Do not repeat these steps.

### If something fails (steps 5-11)

A line with `FAILED` explains what went wrong; nothing is half-saved. Send the output to Claude.
To have the old app back meanwhile (your tasks are untouched on the old disk):

    sudo k3s kubectl scale deployment/taskforge --replicas=1

Press Enter. A job that failed or finished stays for 10 minutes; starting it again before then
says `AlreadyExists`. Wait 10 minutes, then repeat the step.

## 12. Start the new app (same Ubuntu window)

    sudo k3s kubectl apply -f .

Press Enter. Expect `deployment.apps/taskforge configured`, `persistentvolumeclaim/taskforge-data configured`
(that adds its "do not delete" label and removes its general `app` label), and `unchanged` for the
rest. (`-f .` applies this folder only, not `jobs/`.)

Check neither disk has an `app` label, so a delete by label can never catch it:

    sudo k3s kubectl get pvc --show-labels

Press Enter. In the `LABELS` column, `taskforge-data` must show only `taskforge/do-not-delete=true`
and `taskforge-pgdata` must show `<none>`. If `taskforge-data` still shows `app=taskforge`, remove it
(the `-` at the end means "remove"):

    sudo k3s kubectl label pvc taskforge-data app-

Press Enter. Expect `persistentvolumeclaim/taskforge-data unlabeled`.

    sudo k3s kubectl rollout status deployment/taskforge

Press Enter. Wait for `deployment "taskforge" successfully rolled out`. If it stays stuck, press
**Ctrl+C**, then run this and send the output to Claude:

    sudo k3s kubectl logs deployment/taskforge

Check the app no longer uses the old disk:

    sudo k3s kubectl get deployment taskforge -o jsonpath='{.spec.template.spec.volumes}'

Press Enter. It must print **nothing** (just a new prompt). If it prints anything, send it to Claude.

## 13. Open it and check your tasks (same Ubuntu window)

    sudo k3s kubectl port-forward svc/taskforge 8080:8000

Press Enter. It prints `Forwarding from 127.0.0.1:8080 -> 8000` and `Forwarding from [::1]:8080 -> 8000`
(both mean "this PC only"). **Leave this window open**: it is the bridge to the app.

Open a browser and go to **http://localhost:8080**. Check:
- every task you had is there, in the same order, with the same text and notes;
- done tasks are in the Completed list;
- add a new task: it appears at the bottom of the open tasks. (Delete it afterwards if you like.)

Port 8080 is used so it does not clash with Docker Compose, which uses 8000.

### Going back to the old app (after step 12)

If the new app is wrong and you want the old one back while Claude looks at it, use a second
Ubuntu window (do the `cd` first):

    sudo k3s kubectl rollout undo deployment/taskforge

Press Enter. This puts back the old app (old image, old SQLite disk) with the tasks as they were
at step 8; tasks added in the new app since then stay in Postgres but are not shown by the old app.

## 14. Make a backup (a second Ubuntu window)

Open a **second Ubuntu window** (the first is busy with the bridge) and do the `cd` from the top of
this page. Backups go to `C:\Users\zekeh\taskforge-backups`, outside the repo; they hold every task.

    mkdir -p /mnt/c/Users/zekeh/taskforge-backups

Press Enter.

Pick the new backup's file name (today's date and time, so no backup is ever overwritten):

    f=/mnt/c/Users/zekeh/taskforge-backups/taskforge-$(date +%Y-%m-%d-%H%M%S).dump

Press Enter. It finishes with no message.

    sudo k3s kubectl exec deploy/taskforge-db -- pg_dump -U taskforge_migrator -d taskforge -Fc > "$f.partial" && mv "$f.partial" "$f"

Press Enter. It finishes with no message. (`pg_dump` is Postgres's export tool; it runs inside the
Postgres pod as the migration user, which needs no password there.) The backup is first written
under a temporary name ending in `.partial` and only gets its real name once it is complete, so a
failed backup can never look like a good one. If it prints an error, send it to Claude.

    ls -l /mnt/c/Users/zekeh/taskforge-backups

Press Enter. You should see `taskforge-<today's date and time>.dump` with a size above 0.

Now take the backup's fingerprint (task count and a checksum of every task) to compare in step 15:

    sudo k3s kubectl exec deploy/taskforge-db -- psql -U taskforge_app -d taskforge -At -c "SELECT count(*), md5(string_agg(t::text, ',' ORDER BY id)) FROM tasks t"

Press Enter. It prints one line like `12|5d41402abc4b2a76b9719d911017c592` (the checksum covers
every column of every task, the task's owner included). Keep this window open.
Don't change any task until step 15 is done (or make the backup again).

## 15. Test the backup: restore it into a throwaway database (PowerShell window)

This restores the backup into a separate, temporary Postgres in Docker, never touching k3s.
It has no network at all (`--network none`: nothing else can reach it) and is deleted at the end.

    docker run -d --name taskforge-restore-test --network none -e POSTGRES_HOST_AUTH_METHOD=trust postgres:19@sha256:4ea94de574c17f0372722806c949757050fbb1cd7648410fe45d6bba275cc00e

Press Enter. It prints a long ID.

    docker exec taskforge-restore-test pg_isready -h 127.0.0.1 -U postgres

Press Enter. Repeat it (Up arrow, Enter) until it says `accepting connections`.

List the backups, oldest first, so you can see which one is newest:

    Get-ChildItem C:\Users\zekeh\taskforge-backups\*.dump -File | Sort-Object LastWriteTime

Press Enter. The **last file in the list** is the newest backup; it should be the one step 14 just made
(today's date in its name). The next command copies that newest file in for you; you don't type
its name:

    docker cp (Get-ChildItem C:\Users\zekeh\taskforge-backups\*.dump -File | Sort-Object LastWriteTime | Select-Object -Last 1).FullName taskforge-restore-test:/tmp/backup.dump

Press Enter. Expect `Successfully copied ...`.

    docker exec taskforge-restore-test createdb -U postgres restore_test

Press Enter. It finishes with no message.

    docker exec taskforge-restore-test pg_restore -U postgres -d restore_test --no-owner --no-privileges --exit-on-error /tmp/backup.dump

Press Enter. It finishes with **no message**; any message means it failed (send it to Claude).

    docker exec taskforge-restore-test psql -U postgres -d restore_test -At -c "SELECT count(*), md5(string_agg(t::text, ',' ORDER BY id)) FROM tasks t"

Press Enter. The line it prints must be **exactly** the same as the one from step 14. If it is, the
backup works.

Delete the throwaway database:

    docker rm -f taskforge-restore-test

Press Enter. It prints `taskforge-restore-test`.

## 16. The old SQLite disk: leave it for one week

Do nothing now. The old disk `taskforge-data` (with the SQLite file) stays untouched. **One week
after** steps 13-15 all worked, you can delete it by hand in an Ubuntu window:

    sudo k3s kubectl delete pvc taskforge-data

Press Enter. That erases the old SQLite file for good. No step here ever deletes it for you.
Then ask Claude to remove `pvc.yaml` from the repo; otherwise the next `apply -f .` would create
a new, empty disk with the same name.

---

# Part C: lock Postgres down further (steps 17-18)

These add three protections:
- **Only taskforge's own pods can reach Postgres** (`postgres-networkpolicy.yaml`). Any other pod in
  k3s, including the monitoring tools, is blocked. `kubectl exec` (used for backups) still works.
  Two limits of such a rule: programs running directly in WSL Ubuntu (not in a pod), and pods
  that use the machine's own network (`hostNetwork`), are not covered by it; and it trusts pod
  labels, so anyone who can create pods in k3s could copy the label. In both cases the database
  password still protects Postgres.
- **Neither database user can open Postgres's built-in databases** `postgres` and `template1`,
  only the `taskforge` database.
- **Every pod runs with the container runtime's standard limit on system calls** (`seccompProfile`).

Which steps to do:
- **You haven't started Part A yet:** Part A already includes all three. Skip step 17; do step 18
  right after step 15.
- **You ran step 5 or step 6 with an older copy of this guide** (Part A done, or half done): finish
  Part A up to step 15, then do step 17 once, then step 18. In that case step 12 may also say
  `networkpolicy.networking.k8s.io/taskforge-db-ingress created` and `deployment.apps/taskforge-db configured`;
  that is fine.

Step 17 is harmless to repeat.

## 17. Apply it to the running k3s (Ubuntu window)

Do the `cd` from the top of this page first. If the bridge from step 13 is open, close it (click its
window, press **Ctrl+C**): the app restarts in this step.

Block both users from the built-in databases. This runs inside the Postgres pod as the Postgres
admin user (superuser), once, like the user setup in step 6; it needs no password there:

    sudo k3s kubectl exec deploy/taskforge-db -- psql -U postgres -d taskforge -v ON_ERROR_STOP=1 -c "REVOKE ALL ON DATABASE postgres FROM PUBLIC" -c "REVOKE ALL ON DATABASE template1 FROM PUBLIC"

Press Enter. Expect `REVOKE` twice.

Add the network rule and the system-call limit:

    sudo k3s kubectl apply -f .

Press Enter. Expect `networkpolicy.networking.k8s.io/taskforge-db-ingress created`,
`deployment.apps/taskforge-db configured`, `deployment.apps/taskforge configured`, and `unchanged`
for the rest. Postgres and the app restart; for a few seconds the app may show an error.
(If step 17 was already done before, every line says `unchanged` and nothing restarts; that is fine.)

    sudo k3s kubectl rollout status deployment/taskforge-db

Press Enter. Wait for `deployment "taskforge-db" successfully rolled out`.

    sudo k3s kubectl rollout status deployment/taskforge

Press Enter. Wait for `deployment "taskforge" successfully rolled out`. If either stays stuck, press
**Ctrl+C**, then run `sudo k3s kubectl describe pod -l app=taskforge-db` (or `-l app=taskforge`)
and send the output to Claude.

## 18. Check it works (Ubuntu window)

Each command below starts a throwaway test pod (`np-test`) that tries to reach Postgres, prints
the answer, and deletes itself. It may also print `If you don't see a command prompt, try pressing
enter.`; you don't need to press anything, just wait for the result.

Each test pod first waits 15 seconds (`sleep 15`) before it tries. For its first few seconds a
brand-new pod is blocked by the network rule whatever its labels, until k3s's network policy
controller has added it; without the wait, check 2 could say `no response` even though the rule
lets it in. So expect each check to take 15 to 20 seconds. If a check is interrupted
(Ctrl+C or a closed window) and the next one says `AlreadyExists`, remove the leftover test pod
with `sudo k3s kubectl delete pod np-test` (add `-n monitoring` for check 3), press Enter, and repeat.

**1. A pod without taskforge's labels is blocked:**

    sudo k3s kubectl run np-test --rm -i --restart=Never --image=postgres:19@sha256:4ea94de574c17f0372722806c949757050fbb1cd7648410fe45d6bba275cc00e -- sh -c "sleep 15; pg_isready -h taskforge-db -p 5432 -t 5"

Press Enter. After about 20 seconds expect `taskforge-db:5432 - no response`, then
`pod "np-test" deleted` (a line saying `terminated (Error)` is expected too: "no response" counts
as an error). If it says `accepting connections`, the rule is not working (k3s may have been
installed with network policies turned off): send it to Claude.

**2. A pod with the Jobs' label gets through** (this proves Postgres itself is up):

    sudo k3s kubectl run np-test --rm -i --restart=Never --labels=app=taskforge-job --image=postgres:19@sha256:4ea94de574c17f0372722806c949757050fbb1cd7648410fe45d6bba275cc00e -- sh -c "sleep 15; pg_isready -h taskforge-db -p 5432 -t 5"

Press Enter. After about 15 seconds expect `taskforge-db:5432 - accepting connections`, then
`pod "np-test" deleted`.

**3. Pods in other namespaces are blocked, even with that label.** First check whether the
monitoring namespace exists:

    sudo k3s kubectl get namespace monitoring

Press Enter. If it says `NotFound`, skip to check 4. Otherwise:

    sudo k3s kubectl run np-test -n monitoring --rm -i --restart=Never --labels=app=taskforge-job --image=postgres:19@sha256:4ea94de574c17f0372722806c949757050fbb1cd7648410fe45d6bba275cc00e -- sh -c "sleep 15; pg_isready -h taskforge-db.default -p 5432 -t 5"

Press Enter. After about 20 seconds expect `taskforge-db.default:5432 - no response`, then `pod "np-test" deleted`.
If it prints anything else (for example a line with `forbidden`), send it to Claude.

**4. Neither user can open `template1`:**

    sudo k3s kubectl exec deploy/taskforge-db -- psql -U taskforge_app -d template1 -c "SELECT 1"

Press Enter. Expect an error with `User does not have CONNECT privilege.`, followed by
`command terminated with exit code 2`.

    sudo k3s kubectl exec deploy/taskforge-db -- psql -U taskforge_migrator -d template1 -c "SELECT 1"

Press Enter. Expect the same error.

**5. Every pod has the system-call limit:**

    sudo k3s kubectl get pods -l 'app in (taskforge, taskforge-db)' -o custom-columns=NAME:.metadata.name,SECCOMP:.spec.securityContext.seccompProfile.type

Press Enter. Both lines must say `RuntimeDefault` in the `SECCOMP` column. (The jobs' pods are gone
10 minutes after they finish, so they can't be listed here; the repo's tests check their files.)

**6. Jobs and backups still reach Postgres.** Repeat step 7 (migrations): it must end with
`Will assume transactional DDL.` and no error. Then run the fingerprint command from step 14
(the `psql ... md5(...)` one): it must print a line like `12|5d41...`.

**7. The app still works.** Do step 13: open http://localhost:8080, check your tasks are there, and
add a task. It must appear. (Delete it afterwards if you like.)

---

# Part D: turn on AD login (once, steps D1-D9)

This puts in the version with logins (SPEC.md 7.2). From then on only members of the AD group
`taskforge-users` can log in, and each person sees only their own tasks. **The 2 tasks in the app
now are deleted** (your decision); step D3 backs them up first.

Before you start: the domain controller VM (`WIN-CKNEPAOE9L0`) is running, and you know the
passwords of `zeke` and `testuser2`. Nothing in this part asks you to type a password into a
command; passwords are only ever typed into the app's login page.

## D1. Build and load the new image (PowerShell and Ubuntu windows)

Do steps 1, 2 and 3. Step 1 takes a few minutes longer than before: it compiles the AD library
(python-ldap) the first time.

## D2. Stop the app (Ubuntu window)

Do the `cd` from the top of this page first. If the bridge from step 13 is open, close it (click
its window, press **Ctrl+C**).

    sudo k3s kubectl scale deployment/taskforge --replicas=0

Press Enter. Expect `deployment.apps/taskforge scaled`.

    sudo k3s kubectl get pods -l app=taskforge

Press Enter. Repeat it (Up arrow, Enter) until it says `No resources found in default namespace.`

## D3. Back up the tasks that are about to be deleted

Do steps 14 and 15 (backup, then test it). Keep that backup: it is the only copy of the 2 old
tasks once D4 has run.

## D4. Update the tables (Ubuntu window)

This adds the task owner, the sessions, the login rate limit and the login audit log, and
deletes every existing task (they have no owner).

    sudo k3s kubectl create -f jobs/migrate.yaml

Press Enter. Expect `job.batch/taskforge-migrate created`.

    sudo k3s kubectl logs -f job/taskforge-migrate --pod-running-timeout=2m

Press Enter. The last line should be
`Running upgrade 0001 -> 0002, AD login (SPEC.md 7.2): task owners, sessions, the login rate limit and the login audit log.`
If it says `FAILED` or shows an error, stop and send the output to Claude.

## D5. Start the app with logins (same Ubuntu window)

    sudo k3s kubectl apply -f .

Press Enter. Expect `configmap/taskforge-adlab-ca created`,
`networkpolicy.networking.k8s.io/taskforge-app-egress created`, `deployment.apps/taskforge configured`,
and `unchanged` for the other six. (`-f .` applies this folder only, not `jobs/`.)

    sudo k3s kubectl rollout status deployment/taskforge

Press Enter. Wait for `deployment "taskforge" successfully rolled out`. If it stays stuck, press
**Ctrl+C**, then run this and send the output to Claude:

    sudo k3s kubectl logs deployment/taskforge

## D6. Check the app can reach the domain controller, and only over LDAPS (same Ubuntu window)

    sudo k3s kubectl exec deploy/taskforge -- python -c "import socket; socket.create_connection(('WIN-CKNEPAOE9L0.ADlab.local', 636), 5); print('reached the domain controller on 636')"

Press Enter. Expect `reached the domain controller on 636`. (An error ending in `timed out` or
`Name or service not known` means it can't: send it to Claude.)

    sudo k3s kubectl exec deploy/taskforge -- python -c "import socket; s=socket.socket(); s.settimeout(5); print('389 blocked' if s.connect_ex(('WIN-CKNEPAOE9L0.ADlab.local', 389)) else '389 OPEN')"

Press Enter. After about 5 seconds expect `389 blocked`: plain LDAP is shut off by
`app-networkpolicy.yaml`. If it says `389 OPEN`, send it to Claude.

## Known limits (accepted by Zeke, SPEC.md 7.2)

- **Passwords cross plain HTTP between your browser and the app, on this PC only** (the bridge
  listens on localhost:8080). Never open the app beyond this PC until phase 3 adds TLS.
- Removing someone from `taskforge-users` or disabling their account takes effect at their next
  login, up to 8 hours later (the app has no AD account to re-check them with).
- Anyone who can reach the login page can block a username for 30 minutes with 3 wrong passwords.

## D7. Open it (same Ubuntu window)

Do step 13 (the bridge). Leave that window open.

## D8. Live tests (a browser, the bridge window, and the domain controller)

Use Chrome. "Private window" below means Chrome's menu (the three dots, top right) > **New
Incognito window**: it has its own login, so two people can be logged in at once.

**AT-L1. zeke logs in.** Go to **http://localhost:8080**. You land on the login page. Type `zeke`
and zeke's password, click **Log in**. Expect your (empty) task list and `Logged in as zeke`.

**AT-L2. testuser2 can't see zeke's tasks, and the other way round.**
1. As zeke, add a task `zeke's task`. Click its **Edit** button. The address bar now shows
   something like `http://localhost:8080/tasks/1/edit`; copy that address. Click **Cancel**.
2. Open a private window, go to **http://localhost:8080**, log in as `testuser2`. Expect an empty
   list and `Logged in as testuser2`; `zeke's task` must **not** be there.
3. In the private window, paste the copied address into the address bar and press Enter.
   Expect `That task doesn't exist (it may have been deleted).`
4. Still as testuser2, add a task `testuser2's task`. In zeke's window, reload the page
   (press F5): `testuser2's task` must **not** be there.

**AT-L3. Someone outside the group is refused.** On the domain controller VM: Start menu, type
`PowerShell`, right-click "Windows PowerShell", choose **Run as administrator**, then:

    Remove-ADGroupMember -Identity taskforge-users -Members testuser2 -Confirm:$false

Press Enter. It finishes with no message. In the private window click **Log out**, then log in as
testuser2 again with the right password. Expect `Username or password is wrong, or you don't have
access.` Put testuser2 back in the group (same DC window):

    Add-ADGroupMember -Identity taskforge-users -Members testuser2

Press Enter. It finishes with no message.

**AT-L4. The rate limit stops before AD locks the account.** In the private window, log in as
`testuser2` with a **wrong** password three times (each time expect the same `Username or password
is wrong...` message). The fourth time use the **right** password: still refused (the app is not
even asking AD now). On the DC:

    Get-ADUser testuser2 -Properties LockedOut, badPwdCount | Format-List LockedOut, badPwdCount

Press Enter. Expect `LockedOut : False` and `badPwdCount : 3`. Wait **31 minutes** after the last
wrong try, then type three wrong passwords again, and run the `Get-ADUser` command again:
expect `LockedOut : False`. Wait another 31 minutes; then the right password logs testuser2 in.

**AT-L5 and AT-L6. The app refuses a domain controller it can't verify.** These two change the
app's settings for a moment and then put them back. In the Ubuntu window that is **not** the
bridge (open a second one and do the `cd` if needed):

    sudo k3s kubectl set env deployment/taskforge LDAP_CA_CERT_FILE=/etc/ssl/certs/ca-certificates.crt

Press Enter. Expect `deployment.apps/taskforge env updated`. This makes the app trust only the
public internet authorities, not your ADlab one. Wait for it:

    sudo k3s kubectl rollout status deployment/taskforge

Press Enter, wait for `successfully rolled out`. The restart ends the bridge: in the bridge window
press **Ctrl+C** if it is still open, and do step 13 again. Log in as zeke: expect
`The login service is unavailable right now. Please try again in a few minutes.` (AT-L5 passed.)
Now point it at the DC's address instead of its name (the certificate is for the name):

    sudo k3s kubectl set env deployment/taskforge LDAP_CA_CERT_FILE=/etc/taskforge/adlab-ca/adlab-ca.pem LDAP_URL=ldaps://192.168.56.101

Press Enter, then `rollout status` and the bridge again as above. Log in as zeke: expect the same
`unavailable` message. (AT-L6 passed.) Put the real settings back:

    sudo k3s kubectl apply -f deployment.yaml

Press Enter. Expect `deployment.apps/taskforge configured`. Then `rollout status` and the bridge
again, and check zeke can log in once more.

**The audit log.** In an Ubuntu window that is not the bridge:

    sudo k3s kubectl exec deploy/taskforge-db -- psql -U taskforge_migrator -d taskforge -c "SELECT at, event, username, success, reason FROM login_audit ORDER BY id"

Press Enter. Expect one line per login try and logout above, with reasons such as
`wrong password`, `not in group`, `rate limited` and `directory unreachable`. No column holds a
password.

## D9. If something fails

Send the output to Claude. Don't use `rollout undo`: the old version can't use the updated tables.
The 2 old tasks are in the backup from D3.

---

# Part B: everyday tasks

## After a code change: put the new version in

1. Close the bridge from step 13 (click its window, press **Ctrl+C**).
2. Repeat steps 1, 2 and 3.
3. If the change adds a migration (a new file in `migrations/versions/`), repeat step 7. Running it
   when nothing is new is harmless.
4. In the Ubuntu window:

        sudo k3s kubectl rollout restart deployment/taskforge

   Press Enter, then wait as in step 12 (`rollout status`) and open it as in step 13.

## Make a backup

Repeat steps 14 and 15. Backups are manual for now.

## Restore a backup into k3s (replaces every current task)

This throws away the tasks in Postgres now and puts back the ones in the backup. Ubuntu window.

**Never restore a backup made before Part D** (such as the one from step D3) into the version
with logins: its tasks have no owner and the restore would fail half-way. Keep it as a record
only; ask Claude if you need something from it.


    sudo k3s kubectl scale deployment/taskforge --replicas=0

Press Enter. Expect `deployment.apps/taskforge scaled`.

    sudo k3s kubectl get pods -l app=taskforge

Press Enter. Repeat it (Up arrow, Enter) until it says `No resources found in default namespace.`
Then list the backups, newest first:

    ls -ltd -- /mnt/c/Users/zekeh/taskforge-backups/*.dump

Press Enter. The **first** line is the newest backup, and the next command restores that one;
you don't type its name. Check two things before going on: it is the backup you tested in
step 15 (same date and time in its name), and its size is above 0. If either is not true, or you
want an older backup, stop here and ask Claude (then start the app again with the last command
of this section).

    sudo k3s kubectl exec -i deploy/taskforge-db -- pg_restore -U taskforge_migrator -d taskforge --clean --if-exists --single-transaction --exit-on-error < "$(ls -td -- /mnt/c/Users/zekeh/taskforge-backups/*.dump | head -n 1)"

Press Enter. It finishes with **no message**; any message means nothing was changed (send it to Claude).

Then repeat step 7 (migrations). This is required: a restore gives the app user back rights it
must not have, and step 7 takes them away again: writing to the migrations record, and changing
or deleting login audit entries (SPEC.md 7.2, requirement 19).
Then start the app again:

    sudo k3s kubectl scale deployment/taskforge --replicas=1

Press Enter, then repeat steps 12 (`rollout status` only) and 13.

## Check it is healthy (any time, Ubuntu window)

    sudo k3s kubectl get pods -l 'app in (taskforge, taskforge-db)'

Press Enter. Both lines should say `Running` under `STATUS` and `1/1` under `READY`.

## Stop the app but keep your tasks (Ubuntu window)

    sudo k3s kubectl scale deployment/taskforge deployment/taskforge-db --replicas=0

Press Enter. Tasks stay on the `taskforge-pgdata` disk. To start again, scale `taskforge-db` back
to 1 first, then `taskforge`:

    sudo k3s kubectl scale deployment/taskforge-db --replicas=1

Press Enter, wait for `rollout status deployment/taskforge-db` as in step 5, then:

    sudo k3s kubectl scale deployment/taskforge --replicas=1

Press Enter.

**Warning:** `sudo k3s kubectl delete -f .` in this folder would also delete both disks, which
**erases every task** and the old SQLite file. Never run it.
