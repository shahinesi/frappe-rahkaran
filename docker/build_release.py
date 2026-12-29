"""Build the participant release from a clean Git checkout and a pinned local base."""

import argparse
import json
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]


def out(*args):
    return subprocess.check_output(args, cwd=ROOT, text=True).strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="Local base image reference")
    parser.add_argument("--base-id", required=True, help="Expected sha256 image ID")
    args = parser.parse_args()
    if out("git", "status", "--porcelain", "--untracked-files=all"):
        raise SystemExit("Build checkout must be clean")
    commit = out("git", "rev-parse", "HEAD")
    base = json.loads(out("docker", "image", "inspect", args.base))[0]["Id"]
    if base != args.base_id:
        raise SystemExit("Base image ID mismatch")
    tag = f"office-release/rahkaran:{commit}-{base[7:19]}"
    try:
        existing = json.loads(out("docker", "image", "inspect", tag))[0]
    except subprocess.CalledProcessError:
        existing = None
    if existing:
        labels = existing["Config"].get("Labels") or {}
        if (labels.get("io.shahinesi.rahkaran.commit") != commit
                or labels.get("io.shahinesi.base.image-id") != base):
            raise SystemExit("Existing release tag has unexpected provenance")
    else:
        subprocess.run(["docker", "build", "--target", "assets-reindexed",
                        "--build-arg", "BASE_IMAGE=" + args.base,
                        "--build-arg", "BASE_IMAGE_ID=" + base,
                        "--build-arg", "RAHKARAN_COMMIT=" + commit,
                        "-f", "docker/Containerfile.runtime", "-t", tag, "."],
                       cwd=ROOT, check=True)
    if json.loads(out("docker", "image", "inspect", args.base))[0]["Id"] != base:
        raise SystemExit("Base tag changed during build")
    print(tag)


if __name__ == "__main__":
    main()
