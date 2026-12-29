"""Verify the installed Git checkout and participant hooks inside a runtime image."""

import importlib
import json
from pathlib import Path
import runpy
import subprocess


ROOT = Path("/home/frappe/frappe-bench/apps/frappe_rahkaran")
REPOSITORY = "https://github.com/shahinesi/frappe-rahkaran.git"
REQUIRED = {
    "override_doctype_class": {
        "HD Ticket": "frappe_rahkaran.helpdesk_participants.ParticipantHDTicket",
    },
    "override_whitelisted_methods": {
        "helpdesk.helpdesk.doctype.hd_ticket.api.get_one":
            "frappe_rahkaran.helpdesk_participants.get_ticket_for_participant",
    },
    "doc_events": {
        "Communication": {
            "after_insert": "frappe_rahkaran.helpdesk_participants.share_ticket_with_recipients",
            "on_update": "frappe_rahkaran.helpdesk_participants.share_ticket_with_recipients",
        },
    },
}
MODULE = "frappe_rahkaran.helpdesk_participants"


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True).strip()


def validate_hooks(hooks):
    targets = set()
    for kind, entries in REQUIRED.items():
        for key, value in entries.items():
            actual = hooks.get(kind, {}).get(key)
            if isinstance(value, dict):
                for event, target in value.items():
                    if not isinstance(actual, dict) or actual.get(event) != target:
                        raise RuntimeError(f"Incorrect hook: {kind}.{key}.{event}")
                    targets.add(target)
            else:
                if actual != value:
                    raise RuntimeError(f"Incorrect hook: {kind}.{key}")
                targets.add(value)
    return targets


def verify():
    commit = git("rev-parse", "HEAD")
    if git("status", "--porcelain", "--untracked-files=all", "--", "frappe_rahkaran"):
        raise RuntimeError("Installed application has uncommitted source changes")
    for path in ("frappe_rahkaran/hooks.py", "frappe_rahkaran/helpdesk_participants.py",
                 "frappe_rahkaran/tests/test_helpdesk_participants.py",
                 "docker/participant_integrity.py"):
        git("ls-files", "--error-unmatch", path)
    hooks = runpy.run_path(str(ROOT / "frappe_rahkaran/hooks.py"))
    targets = validate_hooks(hooks)
    importlib.import_module(MODULE)
    resolved = {}
    for target in sorted(targets):
        module, symbol = target.rsplit(".", 1)
        obj = getattr(importlib.import_module(module), symbol)
        if not callable(obj):
            raise RuntimeError(f"Not callable: {target}")
        resolved[target] = obj
    from helpdesk.helpdesk.doctype.hd_ticket.hd_ticket import HDTicket

    cls = resolved[REQUIRED["override_doctype_class"]["HD Ticket"]]
    if not issubclass(cls, HDTicket):
        raise RuntimeError("HD Ticket override does not extend HDTicket")
    import frappe_rahkaran

    return {
        "repository": REPOSITORY, "commit": commit,
        "app_version": getattr(frappe_rahkaran, "__version__", "unknown"),
        "source_tree": git("rev-parse", "HEAD:frappe_rahkaran"),
        "required_modules": [MODULE],
        "required_hooks": REQUIRED,
    }


if __name__ == "__main__":
    print(json.dumps(verify(), sort_keys=True))
