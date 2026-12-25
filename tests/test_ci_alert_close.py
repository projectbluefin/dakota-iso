"""Exercise when a green run is allowed to close the CI alert issue."""

import os
from pathlib import Path
import subprocess

import pytest
import yaml


WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/ci-alert.yml"
REPO = "projectbluefin/dakota-iso"
HEAD_SHA = "b" * 40
OLD_SHA = "a" * 40


def close_step():
    workflow = yaml.safe_load(WORKFLOW.read_text())
    return next(
        s for s in workflow["jobs"]["alert"]["steps"]
        if s.get("name") == "Close alert issue once main is green"
    )


def test_run_event_comes_from_triggering_run():
    assert close_step()["env"]["RUN_EVENT"] == "${{ github.event.workflow_run.event }}"


@pytest.mark.parametrize(
    ("event", "run_sha", "closes"),
    [
        ("schedule", OLD_SHA, True),
        ("push", OLD_SHA, False),
        ("push", HEAD_SHA, True),
    ],
)
def test_close_alert(tmp_path, event, run_sha, closes):
    # GitHub substitutes this expression before bash sees the script.
    script = close_step()["run"].replace("${{ github.repository }}", REPO)
    log = tmp_path / "closed"
    log.touch()
    gh = tmp_path / "gh"
    gh.write_text(
        '#!/bin/sh\n'
        'case "$1 $2" in\n'
        f'  "api repos/{REPO}/commits/main") echo {HEAD_SHA} ;;\n'
        '  "issue view") echo OPEN ;;\n'
        '  "issue close") echo "$3" >> "$CLOSE_LOG" ;;\n'
        '  *) echo "unexpected gh call: $*" >&2; exit 1 ;;\n'
        'esac\n'
    )
    gh.chmod(0o755)
    env = os.environ | {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "CLOSE_LOG": str(log),
        "EXISTING": "517",
        "RUN_URL": f"https://github.com/{REPO}/actions/runs/1",
        "RUN_SHA": run_sha,
        "RUN_EVENT": event,
        "WORKFLOW": "Build and Publish Dakota Live ISO",
    }
    subprocess.run(["bash", "-c", script], env=env, text=True, capture_output=True, check=True)
    assert log.read_text() == ("517\n" if closes else "")
