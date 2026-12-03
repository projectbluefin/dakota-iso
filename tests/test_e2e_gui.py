"""Pure parts of image-installer/e2e-gui.py: page classification and the disk row text."""
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("e2e_gui", ROOT / "image-installer" / "e2e-gui.py")
gui = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gui)


def node(text, role="label", states=("showing",), path="0"):
    return {"name": text, "text": "", "role": role, "states": list(states), "path": path, "ext": [0, 0, 10, 10]}


class SetupPageTest(unittest.TestCase):
    def test_pages_in_live_mode_order(self):
        cases = {
            "language": "Search languages",
            "keyboard": "Keyboard Layout",
            "prerelease": "Pre-release Software",
            "eula": "I have read and accept the Terms of Use",
            "try-or-install": "Install Now",
            "disk": "Select a Disk",
            "erase": "Erase and Install",
            "progress": "Copying Partition (40%)",
            "recovery-key": "Back Up Recovery Key",
            "done": "Installation Complete!",
            "failure": "Installation Failed",
        }
        for page, text in cases.items():
            with self.subTest(page=page):
                self.assertEqual(gui.setup_page([node(text)]), page)

    def test_failure_wins_over_completion_text(self):
        self.assertEqual(gui.setup_page([node("Installation Complete!"), node("Installation Failed")]), "failure")

    def test_erase_dialog_wins_over_disk_page_behind_it(self):
        self.assertEqual(gui.setup_page([node("Select a Disk"), node("Erase and Install", role="button")]), "erase")

    def test_page_panel_names_when_no_distinctive_text(self):
        frame = node("Setup", role="frame", path="0")
        frame["ext"] = [0, 0, 900, 650]
        self.assertEqual(gui.setup_page([frame, node("Language", role="panel", path="0.0")]), "language")
        self.assertEqual(gui.setup_page([frame, node("Terms of Use", role="panel", path="0.0")]), "eula")

    def test_off_screen_pages_do_not_count(self):
        frame = node("Setup", role="frame", path="0")
        frame["ext"] = [0, 0, 900, 650]
        later = node("Install Now", role="button", path="0.9")
        later["ext"] = [4500, 46, 900, 33]  # the page stack lays other pages out to the right
        self.assertEqual(gui.setup_page([frame, node("Language", role="panel", path="0.0"), later]), "language")
        self.assertEqual(gui.on_screen([frame, later]), [frame])

    def test_degenerate_extents_count_as_on_screen(self):
        # GTK reports (-2, -2, 0, 0) for every widget of the keyboard page.
        frame = node("Setup", role="frame", path="0")
        frame["ext"] = [0, 0, 900, 650]
        title = node("Keyboard Layout", role="panel", path="0.0")
        title["ext"] = [-2, -2, 0, 0]
        self.assertEqual(gui.setup_page([frame, title]), "keyboard")

    def test_unknown(self):
        self.assertEqual(gui.setup_page([node("Something else")]), "unknown")


class HelpersTest(unittest.TestCase):
    def test_disk_row_size_is_glib_si(self):
        self.assertEqual(gui.size_text("64G"), "68.7 GB")
        self.assertEqual(gui.size_text("40G"), "42.9 GB")

    def test_button_ignores_insensitive_and_labels(self):
        nodes = [node("Next", role="label", states=("showing", "sensitive")),
                 node("Next", role="button", states=("showing",))]
        self.assertIsNone(gui.button(nodes, "Next"))
        nodes.append(node("Next", role="button", states=("showing", "sensitive"), path="1"))
        self.assertEqual(gui.button(nodes, "Next")["path"], "1")

    def test_recovery_key_shape(self):
        self.assertTrue(gui.KEY_RE.fullmatch("-".join(["abcdefgh"] * 8)))
        self.assertFalse(gui.KEY_RE.fullmatch("-".join(["abcdefgh"] * 7)))


if __name__ == "__main__":
    unittest.main()
