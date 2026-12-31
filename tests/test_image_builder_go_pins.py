"""Go modules fetched by ``just build-image-builder`` must be pinned.

The shared pinned-fetches check has no rule for Go modules, so a branch name in
``go mod edit -replace`` or ``go get`` would let a push to that branch change
the code compiled into the image-builder container (#643).
"""

import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

# Pseudo-version (names a commit) or an exact release tag.
PSEUDO = re.compile(r"v\d+\.\d+\.\d+-(?:[0-9A-Za-z.]+\.)?\d{14}-[0-9a-f]{12}")
RELEASE = re.compile(r"v\d+\.\d+\.\d+")


def recipe_lines():
    """Command lines of the build-image-builder recipe, comments dropped."""
    text = (REPO / "justfile").read_text(encoding="utf-8")
    match = re.search(r"^build-image-builder:\n((?:[ \t]+.*\n|\n)+)", text, re.M)
    assert match, "build-image-builder recipe not found in justfile"
    lines = (line.strip() for line in match.group(1).splitlines())
    return [line for line in lines if line and not line.startswith("#")]


class TestImageBuilderGoPins(unittest.TestCase):
    def test_module_replacements_name_a_commit(self):
        targets = [
            m.group(1)
            for line in recipe_lines()
            for m in re.finditer(r"-replace[= ]\S+?=(\S+)", line)
        ]
        self.assertTrue(targets, "expected a go mod edit -replace in the recipe")
        for target in targets:
            _, _, version = target.partition("@")
            self.assertRegex(
                version, rf"^{PSEUDO.pattern}$",
                f"{target}: pin the replacement to a pseudo-version, not a branch",
            )

    def test_go_get_uses_exact_versions(self):
        modules = [
            module
            for line in recipe_lines()
            for m in re.finditer(r"\$GO_BIN get (.+)", line)
            for module in m.group(1).split()
        ]
        self.assertTrue(modules, "expected a go get in the recipe")
        for module in modules:
            _, _, version = module.partition("@")
            self.assertRegex(
                version, rf"^(?:{PSEUDO.pattern}|{RELEASE.pattern})$",
                f"{module}: pin to an exact version",
            )


if __name__ == "__main__":
    unittest.main()
