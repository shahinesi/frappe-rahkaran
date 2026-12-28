"""Standalone checks for the release guard. Run with unittest discovery."""

import importlib.util
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_hook_imports", ROOT / "docker/check_hook_imports.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


class HookImportTests(unittest.TestCase):
    def test_repository_hooks_resolve(self):
        targets, errors = guard.validate(ROOT)
        self.assertTrue(targets)
        self.assertEqual(errors, [])

    def test_missing_module_and_symbol_fail(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "frappe_rahkaran"
            package.mkdir()
            (package / "hooks.py").write_text(
                'override_doctype_class = {"HD Ticket": "frappe_rahkaran.missing.Controller"}\n'
                'after_migrate = "frappe_rahkaran.present.absent"\n', encoding="utf-8"
            )
            (package / "present.py").write_text("def existing(): pass\n", encoding="utf-8")
            _, errors = guard.validate(root)
            self.assertTrue(any("module file missing" in error for error in errors))
            self.assertTrue(any("symbol missing" in error for error in errors))

    def test_untracked_module_is_rejected(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "frappe_rahkaran"
            package.mkdir()
            (package / "hooks.py").write_text(
                'after_migrate = "frappe_rahkaran.present.run"\n', encoding="utf-8"
            )
            (package / "present.py").write_text("def run(): pass\n", encoding="utf-8")
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            subprocess.run(["git", "-C", str(root), "add", "frappe_rahkaran/hooks.py"], check=True)
            _, errors = guard.validate(root, require_tracked=True)
            self.assertTrue(any("not tracked by Git" in error for error in errors))
            subprocess.run(["git", "-C", str(root), "add", "frappe_rahkaran/present.py"], check=True)
            self.assertEqual(guard.validate(root, require_tracked=True)[1], [])


if __name__ == "__main__":
    unittest.main()
