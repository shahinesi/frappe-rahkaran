# Participant release procedure

Build from a clean checkout with `docker/build_release.py --base REF --base-id sha256:…`.
The base must be an approved, complete Frappe runtime. The build fetches the exact
application commit and checks its hooks in the final runtime. The base ID is recorded
in the image labels. Retain the base image and its release provenance.

The legacy production base has 443 layers. On this host Docker 29's builder failed
with `mount options is too long`. For such a base, run
`docker/flatten_base.py --base REF --base-id sha256:…` first and use its returned
reference and ID as the build base. It streams the unchanged filesystem and
restores and checks runtime configuration. It refuses unsupported configuration
and checks free disk space. Prefer a clean upstream base for future releases.

Create a manifest with `python3 docker/release_ops.py create IMAGE MANIFEST`,
then run `python3 docker/release_ops.py verify MANIFEST`. Manifests contain the
local image ID and any available registry digests; local image IDs are not registry
manifest digests. Publish and record a registry digest when using a registry.

Use `release_ops.py deploy MANIFEST --environment staging --project-directory DIR
--env-file FILE --compose-file FILE` with every approved Compose file in order.
The default is a dry run. Add `--apply` after reviewing the plan. The same command
with `--rollback` restores a verified manifest and requires
`OFFICE_SCHEMA_COMPATIBLE=YES`. Production additionally requires explicit
`OFFICE_PRODUCTION_DEPLOY_APPROVED=YES` and a successful backup service.
No migrations are run. Verify application behavior after deployment.
Apply requires `--state-dir DIR`. The pipeline retains the Compose override and
writes an active pointer after verifying running image IDs. Use the recorded
override with the recorded Compose files for subsequent Compose operations.
Each image uses its own Compose project. The pipeline prepares containers against
the existing networks and volumes before stopping the previous services. This
avoids name collisions with historical containers.
The deployment preserves existing unrelated bind mounts absent from legacy Compose
files and rejects unexpected application mounts or conflicting binds. Review the
printed targets before applying; these legacy mounts require their own migration
to versioned images.
The first staging release may require `--replace-legacy-oneoffs` to stop the
legacy Compose run containers before creating regular services. The stopped
containers are retained for audit. This flag is unavailable for production.

The legacy deploy and rollback scripts can be guarded with
`python3 docker/install_release_gate.py` (preview), then `--apply` as root.
The guard preserves dry runs and prevents legacy apply from bypassing the gate.
Keep the approved checkout and manifests available to operators.

Use `release_ops.py retention DIRECTORY --keep 3` to inventory registered releases.
Mark pending and active releases in their manifests, and register verified rollback
releases as `verified-rollback`. The planner protects every existing container
reference and the most recent configured rollback releases. It reports review
candidates by default. With `--apply`, it rechecks the manifest, tags and all
container references before removing eligible release tags without force.
Unregistered images are never candidates. Volumes, databases and backups are
never removed.

For this host, prefer the reviewed environment wrapper.

    python3 docker/operate_release.py production /path/to/manifest.json

This validates the SHA-256 of every Compose file before the dry run. The
environment descriptors are versioned in `docker/environments`. Review and
commit descriptor changes when a Compose file changes. Environment files remain
on the host and their contents are never stored in the repository. Add
`--apply` only after approval. Production requires
`OFFICE_PRODUCTION_DEPLOY_APPROVED=YES`. For rollback also add `--rollback`
and explicitly confirm schema compatibility with `OFFICE_SCHEMA_COMPATIBLE=YES`.
The default state directory is `/var/lib/office-participant-releases`.
