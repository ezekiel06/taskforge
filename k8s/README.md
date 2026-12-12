# Run taskforge on k3s (inside WSL Ubuntu)

These steps put the app into the k3s already installed in your WSL Ubuntu.
You run every command yourself. After typing or pasting each command, press **Enter**,
then wait until the window shows a new prompt before the next one.

Two kinds of window are used:
- **PowerShell window**: Start menu, type `PowerShell`, open "Windows PowerShell".
- **Ubuntu window**: Start menu, type `Ubuntu`, open "Ubuntu".

Docker Desktop must be running (whale icon in the taskbar tray) for steps 1-2.

What the files in this folder do:
| File | What it does |
|---|---|
| `deployment.yaml` | Runs 1 copy of the app as an ordinary user (not root), using the image `taskforge:local` you import below. It never downloads an image. |
| `pvc.yaml` | Asks k3s for 1 GB of disk (k3s's default storage) for `/data`, where the task database lives. Tasks survive restarts. |
| `service.yaml` | Gives the app a fixed address inside k3s. It is **not** opened to your network; you reach it from this PC only (step 6). |

---

## 1. Build the image (PowerShell window)

    cd "C:\Users\zekeh\Projects\Agentic Project"

Press Enter.

    docker build -t taskforge:local .

Press Enter. Wait for it to finish (the last lines mention `naming to docker.io/library/taskforge:local`).

## 2. Save the image to a file (same PowerShell window)

k3s does not use Docker's images, so the image is copied over as a file.

    docker save taskforge:local -o C:\Users\zekeh\taskforge-image.tar

Press Enter. It finishes with no message.

## 3. Load the image into k3s (Ubuntu window)

    sudo k3s ctr images import /mnt/c/Users/zekeh/taskforge-image.tar

Press Enter. Type your Ubuntu password when asked (nothing shows while you type), then press Enter.
It prints a line ending in `done` or `saved`.
If it shows an error instead (for example one mentioning `not found`), stop here and send the
error to Claude.

Check it arrived:

    sudo k3s ctr images ls -q | grep taskforge

Press Enter. You should see `docker.io/library/taskforge:local`.

Delete the file, it is no longer needed:

    rm /mnt/c/Users/zekeh/taskforge-image.tar

Press Enter.

## 4. Start the app in k3s (same Ubuntu window)

    sudo k3s kubectl apply -f "/mnt/c/Users/zekeh/Projects/Agentic Project/k8s/"

Press Enter. You should see three lines: `deployment.apps/taskforge created`,
`persistentvolumeclaim/taskforge-data created`, `service/taskforge created`.

## 5. Wait until it is running (same Ubuntu window)

    sudo k3s kubectl rollout status deployment/taskforge

Press Enter. Wait for `deployment "taskforge" successfully rolled out` (up to a minute or two).

If it stays stuck, press **Ctrl+C**, then run this and send the output to Claude:

    sudo k3s kubectl describe pod -l app=taskforge

## 6. Open it from this PC (same Ubuntu window)

    sudo k3s kubectl port-forward svc/taskforge 8080:8000

Press Enter. It prints two lines, `Forwarding from 127.0.0.1:8080 -> 8000` and
`Forwarding from [::1]:8080 -> 8000` (both mean "this PC only"). **Leave this window open**:
it is the bridge to the app. It listens on this PC only (127.0.0.1), not your network.

Open a browser and go to **http://localhost:8080**

Port 8080 is used so it does not clash with the Docker container from the Docker
step, which uses 8000.

To close the bridge, click the Ubuntu window and press **Ctrl+C**. The app keeps running in
k3s; repeat step 6 to reach it again.

---

The sections below need an Ubuntu window that is free to type in. The window from step 6 is
busy, so first click it and press **Ctrl+C** to close the bridge (or open a second Ubuntu window).

## After a code change: put the new version in

Close the bridge from step 6 first (Ctrl+C in that window): the update replaces the app, which
breaks the old bridge anyway. Repeat steps 1, 2 and 3, then in the Ubuntu window:

    sudo k3s kubectl rollout restart deployment/taskforge

Press Enter, then repeat steps 5 and 6. The image name does not change, so this restart is
what makes k3s pick up the new image. Your tasks are kept (they live on the disk from `pvc.yaml`).

## Check it is healthy (any time, Ubuntu window)

    sudo k3s kubectl get pods -l app=taskforge

Press Enter. `STATUS` should say `Running` and `READY` should say `1/1`.

## Stop the app but keep your tasks (Ubuntu window)

    sudo k3s kubectl delete deployment/taskforge service/taskforge

Press Enter. Running step 4 again brings it back with the same tasks.

**Warning:** `sudo k3s kubectl delete -f ".../k8s/"` would also delete `taskforge-data`,
which **erases every task**. Only do that if you mean to wipe the data.
