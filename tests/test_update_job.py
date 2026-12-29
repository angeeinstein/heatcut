"""The script that systemd runs as root, with a stand-in for ./heatcut."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).parents[1] / "tools" / "update_job.py"
UPDATE = """#!/bin/sh
echo "==> Getting the newest version of main"
echo "==> Steps: 3"
echo
echo "TASK [base : Install packages] ********"
printf '\\033[0;32mok: [localhost]\\033[0m\\n'
echo "TASK [app : Read the [version]] ********"
"""


@pytest.fixture
def job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    spec = importlib.util.spec_from_file_location("update_job", SCRIPT)
    assert spec and spec.loader
    module: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name in ("requests", "output"):
        (tmp_path / name).mkdir()
        monkeypatch.setattr(module, name.upper(), tmp_path / name)
    settings = tmp_path / "heatcut.env"
    settings.write_text("HEATCUT_PORT=80\nHEATCUT_COMMIT=aaaaaaaa1\nHEATCUT_BRANCH=main\n")
    monkeypatch.setattr(module, "SETTINGS", settings)
    monkeypatch.setattr(module, "HEATCUT", tmp_path / "heatcut")
    monkeypatch.setattr(module, "take_request", lambda name: (module.REQUESTS / name).unlink())
    monkeypatch.setattr(sys, "argv", ["update_job.py"])
    return module


def run(job: Any, request: str, script: str) -> int:
    job.HEATCUT.write_text(script)
    job.HEATCUT.chmod(0o755)
    (job.REQUESTS / request).touch()
    result: int = job.main()
    assert not (job.REQUESTS / request).exists()
    return result


def test_update(job: Any) -> None:
    new = f"echo HEATCUT_COMMIT=bbbbbbbb2 > {job.SETTINGS}\n"
    assert run(job, "request", UPDATE + new) == 0
    status = job.read("status.json")
    assert status["state"] == "done" and status["message"] == "Updated to version bbbbbbb."
    assert status["step"] == "Read the [version]"
    assert (status["step_number"], status["step_count"]) == (2, 3)
    log = (job.OUTPUT / "log.txt").read_text()
    assert "ok: [localhost]\n" in log and "\x1b" not in log


def test_failed_update_gives_the_reason(job: Any) -> None:
    assert run(job, "request", UPDATE + "echo 'heatcut: No internet.' >&2; exit 1\n") == 1
    status = job.read("status.json")
    assert status["state"] == "failed" and status["message"] == "No internet."


def test_interrupted_update(job: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    job.write("status.json", {"state": "running", "step": "x"})
    monkeypatch.setattr(sys, "argv", ["update_job.py", "ended"])
    job.main()
    status = job.read("status.json")
    assert status["state"] == "failed" and status["finished_at"] and status["step"] == "x"


def test_check(job: Any) -> None:
    line = "printf '%s\\037%s\\037%s\\n' \"$2\" 2026-12-29T12:00:00+01:00 'One: \"two\"'\n"
    assert run(job, "check", "#!/bin/sh\n" + line * 60) == 0
    check = json.loads((job.OUTPUT / "check.json").read_text())
    assert (check["state"], check["installed"], check["count"]) == ("done", "aaaaaaaa1", 60)
    assert len(check["commits"]) == 50
    assert check["commits"][0]["commit"] == "aaaaaaaa1"  # compared with the installed version
    assert check["commits"][0]["subject"] == 'One: "two"'

    assert run(job, "check", "#!/bin/sh\necho 'heatcut: No internet.' >&2; exit 1\n") == 1
    assert job.read("check.json")["message"] == "No internet."


def test_script_needs_no_packages() -> None:
    subprocess.run([sys.executable, "-I", "-S", str(SCRIPT), "ended"], check=True)
