"""ci-alert.yml must watch scheduled publishers and reports."""

import unittest
from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"


def load(name):
    return yaml.safe_load((WORKFLOWS / name).read_text())


class ScheduledWorkflowAlertTest(unittest.TestCase):
    def test_scheduled_publishers_and_reports_raise_alerts(self):
        # PyYAML reads the `on:` key as the boolean True.
        watched = load("ci-alert.yml")[True]["workflow_run"]["workflows"]
        for name in (
            "build-iso.yml",
            "publish-utah-installer.yml",
            "r2-download-stats.yml",
            "graduation-check.yml",
        ):
            with self.subTest(name):
                workflow = load(name)
                self.assertIn("schedule", workflow[True])
                self.assertIn(workflow["name"], watched)


if __name__ == "__main__":
    unittest.main()
