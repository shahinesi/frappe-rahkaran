"""Merge app build entries without dropping the base image asset manifest."""

import json
import os
from pathlib import Path

REQUIRED_RTL_KEYS = (
	"rtl_desk.bundle.css",
	"rtl_report.bundle.css",
	"rtl_erpnext.bundle.css",
)


def merge_asset_manifests(base_manifest, app_manifest, required_keys=()):
	if not isinstance(base_manifest, dict) or not isinstance(app_manifest, dict):
		raise ValueError("Asset manifests must both be JSON objects")

	merged = {**base_manifest, **app_manifest}
	for required_key in required_keys:
		if not merged.get(required_key):
			raise ValueError(f"Required Frappe asset is missing: {required_key}")
	return merged


def merge_manifest_file(base_path, app_path, required_keys=()):
	base_manifest = (
		json.loads(base_path.read_text(encoding="utf-8")) if base_path.is_file() else {}
	)
	app_manifest = (
		json.loads(app_path.read_text(encoding="utf-8")) if app_path.is_file() else {}
	)
	merged = merge_asset_manifests(base_manifest, app_manifest, required_keys)
	app_path.parent.mkdir(parents=True, exist_ok=True)
	temporary_path = app_path.with_suffix(app_path.suffix + ".tmp")
	temporary_path.write_text(
		json.dumps(merged, ensure_ascii=False, separators=(",", ":")) + "\n",
		encoding="utf-8",
	)
	os.replace(temporary_path, app_path)
	return merged


def validate_asset_targets(manifest, asset_root, required_keys, apps_root=None):
	asset_root = Path(asset_root).resolve()
	apps_root = Path(apps_root).resolve() if apps_root else (asset_root.parent / "apps").resolve()
	for key in required_keys:
		asset_url = manifest.get(key)
		if not isinstance(asset_url, str) or not asset_url.startswith("/assets/"):
			raise ValueError(f"Required Frappe asset has an invalid URL: {key}")

		relative_path = Path(asset_url.removeprefix("/assets/"))
		if relative_path.is_absolute() or ".." in relative_path.parts:
			raise ValueError(f"Required Frappe asset has an unsafe path: {key}")

		asset_path = (asset_root / relative_path).resolve()
		if not (
			asset_path.is_relative_to(asset_root)
			or asset_path.is_relative_to(apps_root)
		) or not asset_path.is_file():
			raise ValueError(f"Required Frappe asset file is missing: {key} -> {asset_url}")


def main():
	assets = Path("sites/assets")
	merge_manifest_file(
		Path("/tmp/rahkaran-build/base-assets.json"),
		assets / "assets.json",
		required_keys=("desk.bundle.js", "form.bundle.js", "libs.bundle.js"),
	)
	# Frappe v17 loads this manifest independently for RTL bundles. Preserve the
	# base runtime entries and merge bundles emitted by every app build as well.
	rtl_manifest = merge_manifest_file(
		Path("/tmp/rahkaran-build/base-assets-rtl.json"),
		assets / "assets-rtl.json",
		required_keys=REQUIRED_RTL_KEYS,
	)
	# Site assets resolve through the bench-level apps directory; sites/apps is
	# not a Frappe asset source directory.
	validate_asset_targets(rtl_manifest, assets, REQUIRED_RTL_KEYS, Path("apps"))
	validate_asset_targets(rtl_manifest, Path("assets"), REQUIRED_RTL_KEYS, Path("apps"))


if __name__ == "__main__":
	main()
