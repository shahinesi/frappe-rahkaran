"""Local Docker release gate, deployment and retention planner. No database migrations."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import uuid


SERVICES = ("backend", "frontend", "websocket", "queue-short", "queue-long", "scheduler")
BENCH = "/home/frappe/frappe-bench"
APP = BENCH + "/apps/frappe_rahkaran"
SHADOW_FILES = {
    APP + "/frappe_rahkaran/" + name
    for name in ("hooks.py", "helpdesk_participants.py", "tests/test_helpdesk_participants.py")
}


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def inspect(image):
    return json.loads(docker("image", "inspect", image))[0]


def evidence(image):
    info = inspect(image)
    labels = info["Config"].get("Labels") or {}
    raw = docker("run", "--rm", "--network", "none", "--read-only", "--user", "frappe",
                 "-e", "PYTHONDONTWRITEBYTECODE=1", "--entrypoint", BENCH + "/env/bin/python",
                 info["Id"], APP + "/docker/participant_integrity.py")
    result = json.loads(raw)
    commit = result["commit"]
    if labels.get("io.shahinesi.rahkaran.commit") != commit:
        raise RuntimeError("Image application revision does not match installed Git commit")
    if labels.get("org.opencontainers.image.revision") != commit:
        raise RuntimeError("OCI revision does not match installed Git commit")
    if not labels.get("io.shahinesi.base.image-id"):
        raise RuntimeError("Missing base image provenance")
    digest = (info.get("Descriptor") or {}).get("digest")
    if not digest:
        raise RuntimeError("Docker did not expose an OCI image manifest digest")
    return {**result, "image_id": info["Id"], "repo_digests": sorted(info.get("RepoDigests") or []),
            "image_digest": digest, "build_timestamp": info["Created"],
            "base_image_id": labels["io.shahinesi.base.image-id"]}


def write_json(path, value):
    path = Path(path)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        json.dump(value, f, indent=2, sort_keys=True)
        f.write("\n")
        temp = f.name
    os.replace(temp, path)


def verify(path):
    manifest = json.loads(Path(path).read_text())
    actual = evidence(manifest["image"])
    # Registry digests can be added later without changing the local image.
    for key in actual.keys() - {"repo_digests"}:
        if actual[key] != manifest[key]:
            raise RuntimeError(f"Manifest mismatch: {key}")
    return manifest


def overlaps_app(destination):
    return destination == APP or APP.startswith(destination.rstrip("/") + "/") or destination.startswith(APP + "/")


def running_services(environment):
    prefix = "office-" + environment
    ids = docker("ps", "-q").split()
    containers = json.loads(docker("inspect", *ids)) if ids else []
    result = {}
    for container in containers:
        labels = container["Config"].get("Labels") or {}
        project = labels.get("com.docker.compose.project", "")
        service = labels.get("com.docker.compose.service")
        if (project == prefix or project.startswith(prefix + "-r-")) and service in SERVICES:
            if service in result:
                raise RuntimeError(f"{service}: multiple running containers")
            result[service] = container
    if set(result) != set(SERVICES):
        raise RuntimeError("Expected one running container for every release service")
    return result


def preserve_runtime_binds(current, service, volumes, extra_volumes):
    """Keep existing unrelated binds when legacy containers differ from Compose."""
    targets = {v["target"]: v for v in volumes}
    for mount in current["Mounts"]:
        target = mount["Destination"]
        if target in SHADOW_FILES:
            continue
        if overlaps_app(target):
            raise RuntimeError(f"{service}: unexpected running application mount {target}")
        if target in targets:
            if mount["Type"] == "bind" and targets[target].get("source") != mount["Source"]:
                raise RuntimeError(f"{service}: running bind differs from Compose: {target}")
        elif mount["Type"] == "bind":
            volume = {"type": "bind", "source": mount["Source"], "target": target,
                      "read_only": not mount["RW"]}
            volumes.append(volume)
            targets[target] = volume
            print(f"{service}: preserving existing unrelated bind {target}")
        elif mount["Type"] == "volume" and mount.get("Name"):
            # Dockerfile-declared volumes may have anonymous names. Reuse the
            # exact existing volume so a release never discards its contents.
            name = mount["Name"]
            key = "retained_" + hashlib.sha256(name.encode()).hexdigest()[:20]
            extra_volumes[key] = {"name": name, "external": True}
            volumes.append({"type": "volume", "source": key, "target": target,
                            "read_only": not mount["RW"]})
            print(f"{service}: preserving existing volume {target}")
        else:
            raise RuntimeError(f"{service}: running mount absent from Compose: {target}")


def invalidate_assets(container, environment):
    """Match the legacy deployment's site-scoped asset cache invalidation."""
    subprocess.run([
        "docker", "exec", "-u", "frappe", "-w", BENCH, container,
        "bench", "--site", f"office-{environment}.localhost", "execute",
        "frappe.client_cache.delete_value", "--args", '["assets_json"]',
        "--kwargs", '{"shared": True}',
    ], check=True)


def deploy(args):
    manifest = verify(args.manifest)
    if args.rollback and manifest.get("state") != "verified-rollback":
        raise RuntimeError("Rollback requires a verified rollback manifest")
    if args.apply and args.environment == "production" and os.environ.get("OFFICE_PRODUCTION_DEPLOY_APPROVED") != "YES":
        raise RuntimeError("Production deployment requires explicit approval")
    if args.apply and args.rollback and os.environ.get("OFFICE_SCHEMA_COMPATIBLE") != "YES":
        raise RuntimeError("Rollback requires explicit schema compatibility confirmation")
    base = ["compose", "--project-name", "office-" + args.environment,
            "--project-directory", args.project_directory, "--env-file", args.env_file]
    for file in args.compose_file:
        base += ["-f", file]
    config = json.loads(docker(*base, "config", "--format", "json"))
    current = running_services(args.environment)
    if len({c["Image"] for c in current.values()}) != 1:
        raise RuntimeError("Running services have inconsistent images; review before switching")
    legacy = [c["Id"] for c in current.values()
              if (c["Config"].get("Labels") or {}).get("com.docker.compose.oneoff", "").lower() == "true"]
    if legacy and (args.environment != "staging" or not args.replace_legacy_oneoffs):
        raise RuntimeError("Running Compose one-off containers require reviewed staging replacement")
    lines = ["services:"]
    extra_volumes = {}
    for service in SERVICES:
        entry = config["services"][service]
        volumes = []
        for volume in entry.get("volumes", []):
            target = volume["target"]
            if target in SHADOW_FILES:
                continue
            if overlaps_app(target):
                raise RuntimeError(f"{service}: unexpected application mount {target}")
            volumes.append(volume)
        if entry.get("container_name"):
            raise RuntimeError(f"{service}: fixed container name prevents isolated release")
        preserve_runtime_binds(current[service], service, volumes, extra_volumes)
        lines += [f"  {service}:", "    image: " + json.dumps(manifest["image"]),
                  "    pull_policy: never", "    volumes: !override " + json.dumps(volumes)]
    # Keep existing data volumes and networks while isolating release container names.
    for kind in ("networks", "volumes"):
        external = {key: {"name": value["name"], "external": True}
                    for key, value in (config.get(kind) or {}).items()}
        if kind == "volumes":
            if set(external) & set(extra_volumes):
                raise RuntimeError("Retained volume key collision")
            external.update(extra_volumes)
        lines.append(kind + ": !override " + json.dumps(external))
    project = "office-" + args.environment + "-r-" + manifest["image_id"][7:19]
    if args.apply:
        if not args.state_dir:
            raise RuntimeError("--state-dir is required for deployment")
        state = Path(args.state_dir).resolve()
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        override = state / f"{args.environment}-{uuid.uuid4().hex}.yaml"
        temporary = None
    else:
        temporary = tempfile.TemporaryDirectory()
        override = Path(temporary.name) / "release.yaml"
    try:
        override.write_text("\n".join(lines) + "\n")
        override.chmod(0o600)
        cmd = ["compose", "--project-name", project, *base[3:], "-f", str(override)]
        rendered = json.loads(docker(*cmd, "config", "--format", "json"))
        for service in SERVICES:
            entry = rendered["services"][service]
            if inspect(entry["image"])["Id"] != manifest["image_id"]:
                raise RuntimeError(f"{service}: image changed")
            if any(overlaps_app(v["target"]) for v in entry.get("volumes", [])):
                raise RuntimeError(f"{service}: application shadowed")
        if not args.apply:
            print("Validated plan; legacy staging containers to stop:", legacy)
            return
        if args.environment == "production":
            subprocess.run(["systemctl", "start", "office-production-backup.service"], check=True)
            status = subprocess.check_output(["systemctl", "show", "office-production-backup.service",
                                              "-p", "Result", "--value"], text=True).strip()
            if status != "success":
                raise RuntimeError("Production backup failed")
        if all(c["Image"] == manifest["image_id"] for c in current.values()):
            print("Requested image is already running")
            return
        # Prepare before stopping anything. A release project never touches legacy containers.
        docker(*cmd, "up", "--no-start", "--no-deps", *SERVICES)
        prepared = {}
        for service in SERVICES:
            ids = docker(*cmd, "ps", "-aq", service).split()
            if len(ids) != 1 or json.loads(docker("inspect", ids[0]))[0]["Image"] != manifest["image_id"]:
                raise RuntimeError(f"{service}: prepared image mismatch")
            prepared[service] = ids[0]
        previous = [c["Id"] for c in current.values()]
        try:
            docker("stop", "--time", "60", *previous)
            docker("start", *prepared.values())
            for service in SERVICES:
                ids = docker(*cmd, "ps", "-q", service).split()
                if len(ids) != 1:
                    raise RuntimeError(f"{service}: expected one running container")
                container = json.loads(docker("inspect", ids[0]))[0]
                if container["Image"] != manifest["image_id"]:
                    raise RuntimeError(f"{service}: running image mismatch")
            invalidate_assets(prepared["backend"], args.environment)
        except (RuntimeError, subprocess.CalledProcessError):
            subprocess.run(["docker", "stop", "--time", "60", *prepared.values()], check=False)
            docker("start", *previous)
            raise
        write_json(state / f"active-{args.environment}.json", {
            "manifest": str(Path(args.manifest).resolve()), "image_id": manifest["image_id"],
            "override": str(override), "compose_files": args.compose_file,
            "project_directory": args.project_directory, "env_file": args.env_file, "project": project,
        })
        print("Deployed and verified image:", manifest["image_id"])
    finally:
        if temporary:
            temporary.cleanup()


def retention(args):
    # Only inventory explicitly registered releases; unknown images are never candidates.
    paths = list(Path(args.directory).glob("*.json"))
    manifests = [json.loads(p.read_text()) for p in paths]
    protected = set()
    containers = docker("ps", "-aq").split()
    if containers:
        protected.update(c["Image"] for c in json.loads(docker("inspect", *containers)))
    for m in manifests:
        if m["state"] in ("pending", "active"):
            protected.add(m["image_id"])
    verified = sorted((m for m in manifests if m["state"] == "verified-rollback"),
                      key=lambda m: m["build_timestamp"], reverse=True)
    protected.update(m["image_id"] for m in verified[:args.keep])
    candidates = []
    for m in verified[args.keep:]:
        if m["image_id"] in protected:
            continue
        try:
            if inspect(m["image_id"])["Id"] != m["image_id"]:
                continue
        except subprocess.CalledProcessError:
            continue
        candidates.append(m["image_id"])
    removed = []
    if args.apply:
        for image_id in sorted(set(candidates)):
            records = [(p, m) for p, m in zip(paths, manifests) if m["image_id"] == image_id]
            if not records or any(m["state"] != "verified-rollback" for _, m in records):
                continue
            info = inspect(image_id)
            tags = set(info.get("RepoTags") or [])
            registered = {m["image"] for _, m in records}
            if not tags or not tags <= registered or any(
                not t.startswith("office-release/rahkaran:") for t in tags
            ):
                continue
            for path, _ in records:
                verify(path)
            for tag in sorted(tags):
                ids = docker("ps", "-aq").split()
                if ids and any(c["Image"] == image_id for c in json.loads(docker("inspect", *ids))):
                    break
                if inspect(tag)["Id"] != image_id:
                    break
                docker("image", "rm", tag)  # No force; Docker also rejects in-use images.
                removed.append(tag)
    print(json.dumps({"protected": sorted(protected), "review_candidates": sorted(set(candidates)),
                      "removed_tags": removed}, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create")
    create.add_argument("image")
    create.add_argument("manifest")
    create.add_argument("--state", choices=("pending", "active", "verified-rollback"), default="pending")
    check = sub.add_parser("verify")
    check.add_argument("manifest")
    run = sub.add_parser("deploy")
    run.add_argument("manifest")
    run.add_argument("--environment", choices=("staging", "production"), required=True)
    run.add_argument("--project-directory", required=True)
    run.add_argument("--env-file", required=True)
    run.add_argument("--compose-file", action="append", required=True)
    run.add_argument("--apply", action="store_true")
    run.add_argument("--rollback", action="store_true")
    run.add_argument("--replace-legacy-oneoffs", action="store_true")
    run.add_argument("--state-dir", help="Persistent release overrides and active pointers")
    gc = sub.add_parser("retention")
    gc.add_argument("directory")
    gc.add_argument("--keep", type=int, default=3)
    gc.add_argument("--apply", action="store_true", help="Remove only verified, unreferenced release tags")
    args = parser.parse_args()
    if args.command == "create":
        write_json(args.manifest, {**evidence(args.image), "image": args.image, "state": args.state})
        print("Manifest created:", args.manifest)
    elif args.command == "verify":
        print("Verified:", verify(args.manifest)["image_id"])
    elif args.command == "deploy":
        deploy(args)
    else:
        if args.keep < 0:
            parser.error("--keep must be nonnegative")
        retention(args)


if __name__ == "__main__":
    main()
