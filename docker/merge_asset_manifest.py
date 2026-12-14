"""Merge app build entries without dropping the base image asset manifest."""

import json
import os
from pathlib import Path


def merge_asset_manifests(base_manifest, app_manifest):
	if not isinstance(base_manifest, dict) or not isinstance(app_manifest, dict):
		raise ValueError("Asset manifests must both be JSON objects")

	merged = {**base_manifest, **app_manifest}
	for required_key in ("desk.bundle.js", "form.bundle.js", "libs.bundle.js"):
		if not merged.get(required_key):
			raise ValueError(f"Required Frappe asset is missing: {required_key}")
	return merged


def main():
	base_path = Path("/tmp/rahkaran-build/base-assets.json")
	app_path = Path("sites/assets/assets.json")
	if not base_path.is_file() or not app_path.is_file():
		raise FileNotFoundError("Expected base and app asset manifests")

	base_manifest = json.loads(base_path.read_text(encoding="utf-8"))
	app_manifest = json.loads(app_path.read_text(encoding="utf-8"))
	merged = merge_asset_manifests(base_manifest, app_manifest)
	temporary_path = app_path.with_suffix(".json.tmp")
	temporary_path.write_text(
		json.dumps(merged, ensure_ascii=False, separators=(",", ":")) + "\n",
		encoding="utf-8",
	)
	os.replace(temporary_path, app_path)


if __name__ == "__main__":
	main()
