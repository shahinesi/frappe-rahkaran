"""Flatten an unchanged local base filesystem for Docker builds with deep layer chains."""

import argparse
import json
import shutil
import subprocess


def out(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def inspect(ref):
    return json.loads(out("image", "inspect", ref))[0]


def quote(value):
    return json.dumps(value, ensure_ascii=False).replace("$", "\\$")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--base-id", required=True)
    parser.add_argument("--min-free-gib", type=int, default=20)
    args = parser.parse_args()
    image = inspect(args.base)
    if image["Id"] != args.base_id:
        raise SystemExit("Base image ID mismatch")
    tag = "office-release/flattened-base:" + args.base_id[7:]
    try:
        previous = inspect(tag)
    except subprocess.CalledProcessError:
        previous = None
    if previous:
        if (previous["Config"].get("Labels") or {}).get("io.shahinesi.flattened-from") != args.base_id:
            raise SystemExit("Unexpected existing flattened base")
        print(tag, previous["Id"])
        return
    if shutil.disk_usage("/var/lib/docker").free < args.min_free_gib * 1024**3:
        raise SystemExit("Insufficient free disk for flattening")
    config = image["Config"]
    # Import cannot restore these settings; refuse images that use them.
    for key in ("Healthcheck", "OnBuild", "Shell"):
        if config.get(key):
            raise SystemExit(f"Cannot preserve {key}; use a clean upstream base")
    changes = []
    for env in config.get("Env") or []:
        key, value = env.split("=", 1)
        changes.append(f"ENV {key}={quote(value)}")
    for key, value in (config.get("Labels") or {}).items():
        changes.append(f"LABEL {key}={quote(value)}")
    changes.append("LABEL io.shahinesi.flattened-from=" + quote(args.base_id))
    for key, instruction in (("User", "USER"), ("WorkingDir", "WORKDIR"),
                             ("StopSignal", "STOPSIGNAL")):
        if config.get(key):
            changes.append(instruction + " " + config[key])
    for key, instruction in (("Entrypoint", "ENTRYPOINT"), ("Cmd", "CMD")):
        if config.get(key):
            changes.append(instruction + " " + json.dumps(config[key]))
    for port in config.get("ExposedPorts") or {}:
        changes.append("EXPOSE " + port)
    volumes = list(config.get("Volumes") or {})
    if volumes:
        changes.append("VOLUME " + json.dumps(volumes))
    create = ["create", "--entrypoint", "/bin/true"]
    # Do not allocate anonymous volumes for the temporary, never-started container.
    for volume in volumes:
        create += ["--tmpfs", volume]
    container = out(*create, args.base_id)
    try:
        export = subprocess.Popen(["docker", "container", "export", container], stdout=subprocess.PIPE)
        cmd = ["docker", "image", "import", "--quiet", "--platform", image["Os"] + "/" + image["Architecture"]]
        for change in changes:
            cmd += ["--change", change]
        try:
            subprocess.run([*cmd, "-", tag], stdin=export.stdout, check=True, stdout=subprocess.PIPE)
        finally:
            export.stdout.close()
        if export.wait() != 0:
            raise RuntimeError("Base export failed")
    finally:
        subprocess.run(["docker", "container", "rm", container], check=True, stdout=subprocess.PIPE)
    flat = inspect(tag)
    for key in ("Env", "User", "WorkingDir", "Entrypoint", "Cmd", "Volumes", "ExposedPorts", "StopSignal"):
        if (flat["Config"].get(key) or None) != (config.get(key) or None):
            raise RuntimeError(f"Flattened base configuration differs: {key}")
    if len(flat["RootFS"]["Layers"]) != 1:
        raise RuntimeError("Expected a single filesystem layer")
    print(tag, flat["Id"])


if __name__ == "__main__":
    main()
