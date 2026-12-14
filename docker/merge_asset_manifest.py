"""Merge app build entries without dropping the base image asset manifest."""

import json
import os
from pathlib import Path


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


def main():
	assets = Path("sites/assets")
	merge_manifest_file(
		Path("/tmp/rahkaran-build/base-assets.json"),
		assets / "assets.json",
		required_keys=("desk.bundle.js", "form.bundle.js", "libs.bundle.js"),
	)
	# Frappe v17 loads this manifest independently for RTL bundles. Preserve the
	# base runtime entries and merge bundles emitted by every app build as well.
	merge_manifest_file(
		Path("/tmp/rahkaran-build/base-assets-rtl.json"),
		assets / "assets-rtl.json",
	)


if __name__ == "__main__":
	main()
