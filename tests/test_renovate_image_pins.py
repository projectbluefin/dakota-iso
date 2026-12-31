"""Renovate must track the image digests pinned outside Dockerfiles (issue #536).

Renovate's built-in managers do not read a justfile or a shell script. A digest
pin in one of those files receives updates only when a ``customManagers`` entry
in ``renovate.json`` matches it, so an unmatched pin silently ages, security
fixes included.
"""

import fnmatch
import json
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TRACKED = ("justfile", "image-installer/build-erofs-medium.sh")

# An image reference with a tag and a sha256 digest, e.g. repo/name:tag@sha256:<hex>.
PIN_RE = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9._/-]*:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}"
)


def manager_matches(path, manager):
    """True when one of the manager's file patterns selects ``path``."""
    for pattern in manager["managerFilePatterns"]:
        if len(pattern) > 1 and pattern.startswith("/") and pattern.endswith("/"):
            if re.search(pattern[1:-1], path):
                return True
        elif fnmatch.fnmatch(path, pattern):
            return True
    return False


def renovate_regex(expression):
    """Translate Renovate's RE2 named groups (``(?<name>``) to Python's."""
    return re.sub(r"\(\?<([A-Za-z_][A-Za-z0-9_]*)>", r"(?P<\1>", expression)


def extracted_pins(path, text, config):
    """Image references in ``text`` that the config's custom managers extract."""
    found = set()
    for manager in config.get("customManagers", []):
        if manager.get("customType") != "regex" or not manager_matches(path, manager):
            continue
        for expression in manager.get("matchStrings", []):
            for match in re.finditer(renovate_regex(expression), text):
                found.add(match.group(0))
    return found


class RenovateImagePinsTest(unittest.TestCase):
    def setUp(self):
        self.config = json.loads((REPO / "renovate.json").read_text())

    def test_every_pinned_image_is_matched_by_a_custom_manager(self):
        for path in TRACKED:
            with self.subTest(path=path):
                text = (REPO / path).read_text()
                pins = set(PIN_RE.findall(text))
                self.assertTrue(pins, f"no digest-pinned image found in {path}")
                self.assertEqual(
                    extracted_pins(path, text, self.config),
                    pins,
                    f"renovate.json must match every digest-pinned image in "
                    f"{path}, or that pin never receives an update",
                )

    def test_custom_managers_use_the_docker_datasource(self):
        managers = self.config.get("customManagers", [])
        self.assertTrue(managers, "renovate.json declares no customManagers")
        for manager in managers:
            with self.subTest(description=manager.get("description", "")):
                self.assertEqual(manager["customType"], "regex")
                self.assertEqual(manager["datasourceTemplate"], "docker")

    def test_installer_build_tools_use_one_fedora_release(self):
        """Renovate updates a digest but skips to the newest major, a Rawhide tag
        included (#418), so a tool left behind stays on its old release after
        that release stops getting security updates."""
        releases = {}
        for path in ("image-installer/Containerfile", "image-installer/build-erofs-medium.sh"):
            text = (REPO / path).read_text()
            found = re.findall(r"registry\.fedoraproject\.org/fedora:(\d+)@sha256:", text)
            self.assertTrue(found, f"no Fedora image found in {path}")
            releases[path] = set(found)
        self.assertEqual(len(set().union(*releases.values())), 1, releases)


if __name__ == "__main__":
    unittest.main()
