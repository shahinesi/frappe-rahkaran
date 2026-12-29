"""Run the release gate with the reviewed environment Compose files."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("environment", choices=("staging", "production"))
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--rollback", action="store_true")
    parser.add_argument("--replace-legacy-oneoffs", action="store_true")
    parser.add_argument("--state-dir", default="/var/lib/office-participant-releases")
    args = parser.parse_args()
    config = json.loads((ROOT / "environments" / (args.environment + ".json")).read_text())
    if config["environment"] != args.environment:
        raise SystemExit("Environment descriptor mismatch")
    for path in config["compose_files"]:
        if hashlib.sha256(Path(path).read_bytes()).hexdigest() != config["compose_sha256"][path]:
            raise SystemExit(f"Compose file changed since review: {path}")
    command = [sys.executable, str(ROOT / "release_ops.py"), "deploy",
               str(args.manifest.resolve()), "--environment", args.environment,
               "--project-directory", config["project_directory"],
               "--env-file", config["env_file"], "--state-dir", args.state_dir]
    for path in config["compose_files"]:
        command += ["--compose-file", path]
    for flag in ("apply", "rollback", "replace_legacy_oneoffs"):
        if getattr(args, flag):
            command.append("--" + flag.replace("_", "-"))
    raise SystemExit(subprocess.call(command))


if __name__ == "__main__":
    main()
