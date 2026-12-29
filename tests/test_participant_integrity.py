import importlib.util
from pathlib import Path
import runpy
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("participant_integrity", ROOT / "docker/participant_integrity.py")
integrity = importlib.util.module_from_spec(spec)
spec.loader.exec_module(integrity)


class ParticipantIntegrityTests(unittest.TestCase):
    def test_required_hooks(self):
        hooks = runpy.run_path(str(ROOT / "frappe_rahkaran/hooks.py"))
        self.assertIn(integrity.MODULE + ".ParticipantHDTicket", integrity.validate_hooks(hooks))

    def test_missing_participant_hooks_are_rejected(self):
        for key in integrity.REQUIRED:
            hooks = runpy.run_path(str(ROOT / "frappe_rahkaran/hooks.py"))
            hooks.pop(key)
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                integrity.validate_hooks(hooks)

    def test_missing_update_event_is_rejected(self):
        hooks = runpy.run_path(str(ROOT / "frappe_rahkaran/hooks.py"))
        del hooks["doc_events"]["Communication"]["on_update"]
        with self.assertRaises(RuntimeError):
            integrity.validate_hooks(hooks)
