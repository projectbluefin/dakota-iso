"""Exercise when a green run is allowed to close the CI alert issue."""

import json
import os
from pathlib import Path
import subprocess

import pytest
import yaml


WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/ci-alert.yml"
REPO = "projectbluefin/dakota-iso"
RUN_NUMBER = 418


def alert_steps():
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]["alert"]["steps"]


def lookup_step():
    return next(s for s in alert_steps() if s.get("id") == "superseded")


def close_step():
    return next(s for s in alert_steps() if s.get("name") == "Close alert issue once main is green")


def test_lookup_covers_successful_and_cancelled_pushes_only():
    assert " ".join(lookup_step()["if"].split()) == (
        "github.event.workflow_run.event == 'push' && "
        "(github.event.workflow_run.conclusion == 'cancelled' || "
        "github.event.workflow_run.conclusion == 'success')"
    )


def test_close_step_reads_an_earlier_lookup():
    steps = alert_steps()
    assert steps.index(lookup_step()) < steps.index(close_step())
    assert close_step()["env"]["SUPERSEDED"] == "${{ steps.superseded.outputs.found }}"


@pytest.mark.parametrize(
    ("event", "newer_event", "closes"),
    [
        # main may have moved through a docs-only push, which starts no run (#608).
        pytest.param("push", None, True, id="push-without-newer-run"),
        pytest.param("push", "push", False, id="push-with-newer-push-run"),
        pytest.param("push", "schedule", True, id="push-with-newer-scheduled-run"),
        pytest.param("schedule", "push", True, id="schedule-is-never-superseded"),
    ],
)
def test_close_alert(tmp_path, event, newer_event, closes):
    runs = [{"id": 1, "run_number": RUN_NUMBER, "event": event}]
    if newer_event:
        runs.append({"id": 2, "run_number": RUN_NUMBER + 1, "event": newer_event})
    log = tmp_path / "closed"
    log.touch()
    output = tmp_path / "output"
    output.touch()
    gh = tmp_path / "gh"
    # Any other call fails, including a lookup of main's HEAD commit.
    gh.write_text(
        '#!/bin/sh\n'
        'case "$*" in\n'
        f'  "api "*"repos/{REPO}/actions/workflows/123/runs"*) printf "%s" "$API_RESPONSE" ;;\n'
        '  "issue view "*) echo OPEN ;;\n'
        '  "issue close "*) echo "$3" >> "$CLOSE_LOG" ;;\n'
        '  *) echo "unexpected gh call: $*" >&2; exit 1 ;;\n'
        'esac\n'
    )
    gh.chmod(0o755)
    env = os.environ | {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "API_RESPONSE": json.dumps([{"workflow_runs": runs}]),
        "CLOSE_LOG": str(log),
        "GITHUB_OUTPUT": str(output),
        "REPO": REPO,
        "WORKFLOW_ID": "123",
        "BRANCH": "main",
        "RUN_NUMBER": str(RUN_NUMBER),
        "EXISTING": "517",
        "RUN_URL": f"https://github.com/{REPO}/actions/runs/1",
        "WORKFLOW": "Plain Install E2E",
    }
    # The step's `if` skips the lookup for schedules, which leaves its output empty.
    if event == "push":
        subprocess.run(["bash", "-c", lookup_step()["run"]], env=env, check=True)
    env["SUPERSEDED"] = "true" if output.read_text() == "found=true\n" else ""
    # GitHub substitutes this expression before bash sees the script.
    script = close_step()["run"].replace("${{ github.repository }}", REPO)
    subprocess.run(["bash", "-c", script], env=env, check=True)
    assert log.read_text() == ("517\n" if closes else "")
