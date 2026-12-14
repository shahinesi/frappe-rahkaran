# Building an application runtime image

The app can be added to an existing Frappe and ERPNext v17 runtime image with
[`docker/Containerfile.runtime`](../docker/Containerfile.runtime). The build
extends the selected runtime, pins both HRMS and this app by commit, installs
HRMS and Rahkaran Python packages, and builds their assets. It does not
rebuild or upgrade Frappe, ERPNext, or other apps in the base image.

HRMS is supplied as a local BuildKit named context because its repository may
be private. Include the pinned `hrms`, `frontend`, `roster`, and `frappe-ui`
sources, the package manifests, and a `SOURCE_COMMIT.txt` containing the exact
upstream commit. Keep Git credentials outside the build context. The final
image contains the HRMS and Rahkaran source and their built assets, but no
repository credentials.

For an already assembled runtime, use the `assets-reindexed` target to refresh
the asset manifests without recompiling Frappe, ERPNext, HRMS, or other apps.
It uses Frappe's cached esbuild manifest generator to index the existing
`public/dist` bundles, then fails the build if the Desk, Report, or ERPNext RTL
manifest entry does not resolve to a file in the image. Keep the existing
runtime as `BASE_IMAGE` and pin the app source revision:

```sh
docker buildx build --load \
  --target assets-reindexed \
  --build-arg BASE_IMAGE=<existing-runtime-image> \
  --build-arg RAHKARAN_BRANCH=main \
  --build-arg RAHKARAN_COMMIT=<commit> \
  -f docker/Containerfile.runtime \
  -t <runtime-image-with-refreshed-assets> .
```

Use the target only when the base runtime already contains the pinned Rahkaran
app and its built assets. Build separate images from each environment's runtime
when installed app revisions differ; this preserves those revisions while
keeping site data and runtime services independent.

Example:

```sh
docker buildx build --load \
  --build-context hrms=/path/to/hrms-persian \
  --build-arg BASE_IMAGE=your-existing-v17-runtime:tag \
  --build-arg HRMS_COMMIT=<hrms-commit> \
  --build-arg RAHKARAN_BRANCH=<rahkaran-branch> \
  --build-arg RAHKARAN_COMMIT=<rahkaran-commit> \
  -f docker/Containerfile.runtime \
  -t your-runtime-with-rahkaran:tag .
```

Keep site data, credentials, database configuration, and runtime secrets in the
site's existing Frappe configuration. They are not build inputs.
