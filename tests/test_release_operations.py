import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("release_ops", ROOT / "docker/release_ops.py")
ops = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ops)


class ReleaseOperationsTests(unittest.TestCase):
    def test_anonymous_volume_is_preserved(self):
        mounts = [{"Type": "volume", "Name": "existing-logs", "RW": True,
                   "Destination": "/home/frappe/frappe-bench/logs"}]
        volumes, external = [], {}
        ops.preserve_runtime_binds({"Mounts": mounts}, "backend", volumes, external)
        key = volumes[0]["source"]
        self.assertEqual(external[key], {"name": "existing-logs", "external": True})
        self.assertEqual(volumes[0]["target"], mounts[0]["Destination"])

    def test_unknown_application_mount_is_rejected(self):
        mounts = [{"Type": "bind", "Source": "/tmp/source", "RW": True,
                   "Destination": ops.APP}]
        with self.assertRaises(RuntimeError):
            ops.preserve_runtime_binds({"Mounts": mounts}, "backend", [], {})

    def test_pending_release_cannot_be_rollback(self):
        args = SimpleNamespace(manifest="unused", rollback=True)
        with patch.object(ops, "verify", return_value={"state": "pending"}):
            with self.assertRaisesRegex(RuntimeError, "verified rollback"):
                ops.deploy(args)
