"""Does what HeatCut asks for and needs root for: updates, and restarting or shutting down.

HeatCut has no root rights. It creates a file in REQUESTS; heatcut-update.path notices it and
starts heatcut-update.service, which runs this as root (./heatcut update-job). The results are in
OUTPUT, which only root can write and HeatCut reads:

  status.json  the update: state, step, result
  log.txt      everything the update printed
  check.json   the newer versions that the last check found
  power.json   whether the computer is about to restart or shut down

Uses only Python's standard library, because it runs before HeatCut's packages are installed.
"""

import fcntl
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HEATCUT = Path(__file__).resolve().parents[1] / "heatcut"
REQUESTS = Path("/var/lib/heatcut/update")
OUTPUT = Path("/run/heatcut-update")
SETTINGS = Path("/etc/heatcut/heatcut.env")
MAX_COMMITS = 50
POWER = {"restart": "reboot", "shutdown": "poweroff"}
POWER_REQUEST_TIMEOUT_S = 60

COLOURS = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
TASK = re.compile(r"^TASK \[(?:\w+ : )?(.*?)\] \**$")
REASON = re.compile(r"heatcut: ([A-Z].*)")
"""Written for the user by ./heatcut or the playbook."""


def write(name, content):
    """Replaces the file in one step, so HeatCut never reads half of it."""
    new = OUTPUT / (name + ".new")
    new.write_text(json.dumps(content))
    new.replace(OUTPUT / name)


def read(name):
    try:
        return json.loads((OUTPUT / name).read_text())
    except (OSError, ValueError):
        return {}


def take_request(name):
    """The request only starts the work; nothing in it is read. HeatCut owns the folder and could
    swap things in it for links, so the file is deleted as HeatCut's account, not as root."""
    command = ["runuser", "-u", "heatcut", "--", "rm", "-rf", "--", str(REQUESTS / name)]
    subprocess.run(command, check=True)


def installed():
    """The commit that runs now. After a failed update, the checkout is already newer than this."""
    found = re.search(r"^HEATCUT_COMMIT=(\w+)$", SETTINGS.read_text(), re.MULTILINE)
    return found[1] if found else ""


def update():
    status = {
        "state": "running",
        "message": "",
        "step": "Preparing",
        "step_number": 0,
        "step_count": 0,
        "from": installed(),
        "to": "",
        "started_at": time.time(),
        "finished_at": None,
    }
    write("status.json", status)
    reason = None
    process = subprocess.Popen(
        [HEATCUT, "update"],
        env={**os.environ, "HC_UPDATE_JOB": "1"},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    )
    with open(OUTPUT / "log.txt", "w") as log:
        for line in process.stdout:
            line = COLOURS.sub("", line).rstrip()
            print(line, flush=True)  # for the journal: ./heatcut logs update
            print(line, file=log, flush=True)
            if found := REASON.search(line):
                reason = found[1]
            if count := re.fullmatch(r"==> Steps: (\d+)", line):
                status["step_count"] = int(count[1])
            elif line.startswith("==> "):
                status["step"] = line[4:]
            elif task := TASK.match(line):
                status["step"] = task[1]
                status["step_number"] += 1
            else:
                continue
            write("status.json", status)
    succeeded = process.wait() == 0
    status.update(state="done" if succeeded else "failed", to=installed(), finished_at=time.time())
    if not succeeded:
        status["message"] = reason or "The update failed. The log shows where it stopped."
    elif status["from"] == status["to"]:
        status["message"] = "This is already the newest version."
    else:
        status["message"] = f"Updated to version {status['to'][:7]}."
    write("status.json", status)
    return succeeded


def check():
    result = {
        "state": "running",
        "message": "",
        "installed": installed(),
        "checked_at": None,
        "count": 0,
        "commits": [],
    }
    write("check.json", result)
    command = [HEATCUT, "changes", result["installed"] or "HEAD"]
    process = subprocess.run(command, capture_output=True, text=True, errors="replace")
    print(process.stdout + process.stderr, flush=True)
    result["checked_at"] = time.time()
    if process.returncode == 0:
        commits = [line.split("\x1f", 2) for line in process.stdout.splitlines()]
        names = ("commit", "date", "subject")
        result["commits"] = [dict(zip(names, c, strict=True)) for c in commits[:MAX_COMMITS]]
        result.update(state="done", count=len(commits))
    else:
        reason = REASON.search(process.stderr)
        result.update(
            state="failed", message=reason[1] if reason else "The check for updates failed."
        )
    write("check.json", result)
    return process.returncode == 0


def power(action):
    status = {"state": "running", "action": action, "message": "", "finished_at": None}
    write("power.json", status)
    time.sleep(1)  # so that the answer still reaches the browser
    # An update from a terminal must not be cut off. It holds this lock (hold_lock in ./heatcut).
    with open(HEATCUT.parent / ".hc.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            error = "An update or repair is running in a terminal. Try again when it has finished."
        else:
            command = ["systemctl", POWER[action]]
            process = subprocess.run(command, capture_output=True, text=True, errors="replace")
            print(process.stdout + process.stderr, flush=True)
            error = process.returncode and "The computer refused. The reason: ./heatcut logs update"
    state = "failed" if error else "done"
    write(
        "power.json", {**status, "state": state, "message": error or "", "finished_at": time.time()}
    )
    return not error


def ended():
    """Runs whenever the service ends: work that was killed must not look as if it still runs."""
    for name, message, end in (
        ("status.json", "The update was interrupted. Start it again.", "finished_at"),
        ("check.json", "The check was interrupted. Start it again.", "checked_at"),
        ("power.json", "This was interrupted. Try again.", "finished_at"),
    ):
        content = read(name)
        if content.get("state") == "running":
            write(name, {**content, "state": "failed", "message": message, end: time.time()})


def main():
    if sys.argv[1:] == ["ended"]:
        ended()
        return 0
    for name, work in (("request", update), ("check", check)):
        if os.path.lexists(REQUESTS / name):
            take_request(name)
            return 0 if work() else 1
    for action in POWER:
        try:
            age = time.time() - os.lstat(REQUESTS / action).st_mtime
        except FileNotFoundError:
            continue
        take_request(action)  # first, or the computer would restart again and again
        if age < POWER_REQUEST_TIMEOUT_S:  # an old one was forgotten, and nobody expects it now
            return 0 if power(action) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
