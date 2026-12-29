"""Install guards on legacy deployment entry points. Run as root after review."""

import argparse
from pathlib import Path
import shutil
import time


OPS = Path("/srv/office-production/ops")
SOURCE = Path(__file__).resolve().parent / "release_ops.py"
MARKER = "# Participant release gate: use the versioned release pipeline"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    changes = {}
    for name in ("deploy.sh", "rollback.sh"):
        path = OPS / name
        text = path.read_text()
        if MARKER in text:
            continue
        # Both legacy scripts return from dry-run before this guard.
        anchor = 'if [[ $EUID -ne 0 ]]; then' if name == "deploy.sh" else '[[ $EUID -eq 0 ]]'
        if text.count(anchor) != 1:
            raise SystemExit(f"Unexpected {name} layout; review manually")
        guard = (MARKER + "\n"
                 "echo 'Legacy apply disabled. Use release_ops.py deploy with a verified manifest.' >&2\n"
                 "exit 9\n")
        changes[path] = text.replace(anchor, guard + anchor, 1)
    if not args.apply:
        print("Would guard:", ", ".join(str(p) for p in changes) or "already guarded")
        return
    stamp = str(int(time.time()))
    for path, text in changes.items():
        backup = path.with_name(path.name + ".before-participant-gate-" + stamp)
        shutil.copy2(path, backup)
        path.write_text(text)
        print("Guarded", path, "backup", backup)
    print("Use the release_ops.py from the approved release checkout.")


if __name__ == "__main__":
    main()
