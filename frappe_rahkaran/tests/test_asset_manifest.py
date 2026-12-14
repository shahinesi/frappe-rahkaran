import runpy
from pathlib import Path
from tempfile import TemporaryDirectory

from frappe.tests.utils import FrappeTestCase

ASSET_MANIFEST_HELPERS = runpy.run_path(
	str(Path(__file__).parents[2] / "docker" / "merge_asset_manifest.py")
)
MERGE_ASSET_MANIFEST = ASSET_MANIFEST_HELPERS["merge_asset_manifests"]
VALIDATE_ASSET_TARGETS = ASSET_MANIFEST_HELPERS["validate_asset_targets"]
REQUIRED_RTL_KEYS = ASSET_MANIFEST_HELPERS["REQUIRED_RTL_KEYS"]


class TestAssetManifest(FrappeTestCase):
	def test_app_assets_preserve_base_frappe_bundles(self):
		merged = MERGE_ASSET_MANIFEST(
			{
				"desk.bundle.js": "/assets/frappe/dist/js/desk.bundle.base.js",
				"form.bundle.js": "/assets/frappe/dist/js/form.bundle.base.js",
				"libs.bundle.js": "/assets/frappe/dist/js/libs.bundle.base.js",
			},
			{"hrms.bundle.js": "/assets/hrms/dist/js/hrms.bundle.js"},
			required_keys=("desk.bundle.js", "form.bundle.js", "libs.bundle.js"),
		)

		self.assertEqual(
			merged["desk.bundle.js"], "/assets/frappe/dist/js/desk.bundle.base.js"
		)
		self.assertEqual(
			merged["hrms.bundle.js"], "/assets/hrms/dist/js/hrms.bundle.js"
		)

	def test_missing_base_desk_bundle_is_rejected(self):
		with self.assertRaisesRegex(ValueError, "desk.bundle.js"):
			MERGE_ASSET_MANIFEST(
				{},
				{"hrms.bundle.js": "/assets/hrms/hrms.bundle.js"},
				required_keys=("desk.bundle.js", "form.bundle.js", "libs.bundle.js"),
			)

	def test_rtl_manifest_keeps_base_and_app_entries(self):
		merged = MERGE_ASSET_MANIFEST(
			{
				"desk.bundle.css": "/assets/frappe/dist/css/desk.bundle.base.css",
				"erpnext.bundle.css": "/assets/erpnext/dist/css/erpnext.bundle.base.css",
			},
			{"rtl_hrms.bundle.css": "/assets/hrms/dist/css-rtl/hrms.bundle.456.css"},
		)
		self.assertEqual(
			merged["desk.bundle.css"], "/assets/frappe/dist/css/desk.bundle.base.css"
		)
		self.assertEqual(
			merged["erpnext.bundle.css"],
			"/assets/erpnext/dist/css/erpnext.bundle.base.css",
		)
		self.assertEqual(
			merged["rtl_hrms.bundle.css"],
			"/assets/hrms/dist/css-rtl/hrms.bundle.456.css",
		)

	def test_rtl_manifest_rejects_missing_core_entries(self):
		with self.assertRaisesRegex(ValueError, "rtl_desk.bundle.css"):
			MERGE_ASSET_MANIFEST(
				{},
				{"rtl_hrms.bundle.css": "/assets/hrms/dist/css/hrms.bundle.css"},
				required_keys=REQUIRED_RTL_KEYS,
			)

	def test_rtl_manifest_requires_existing_hashed_files(self):
		manifest = {
			"rtl_desk.bundle.css": "/assets/frappe/dist/css-rtl/desk.bundle.123.css",
			"rtl_report.bundle.css": "/assets/frappe/dist/css-rtl/report.bundle.123.css",
			"rtl_erpnext.bundle.css": "/assets/erpnext/dist/css-rtl/erpnext.bundle.123.css",
		}
		with TemporaryDirectory() as temporary_directory:
			asset_root = Path(temporary_directory)
			for asset_url in manifest.values():
				asset = asset_root / asset_url.removeprefix("/assets/")
				asset.parent.mkdir(parents=True, exist_ok=True)
				asset.write_text("/* built asset */", encoding="utf-8")

			VALIDATE_ASSET_TARGETS(manifest, asset_root, REQUIRED_RTL_KEYS)
			(asset_root / "frappe/dist/css-rtl/desk.bundle.123.css").unlink()
			with self.assertRaisesRegex(ValueError, "rtl_desk.bundle.css"):
				VALIDATE_ASSET_TARGETS(manifest, asset_root, REQUIRED_RTL_KEYS)

	def test_site_asset_symlinks_resolve_to_bench_apps(self):
		manifest = {
			"rtl_desk.bundle.css": "/assets/frappe/dist/css-rtl/desk.bundle.123.css",
			"rtl_report.bundle.css": "/assets/frappe/dist/css-rtl/report.bundle.123.css",
			"rtl_erpnext.bundle.css": "/assets/erpnext/dist/css-rtl/erpnext.bundle.123.css",
		}
		with TemporaryDirectory() as temporary_directory:
			bench_root = Path(temporary_directory)
			site_assets = bench_root / "sites" / "assets"
			apps_root = bench_root / "apps"
			asset_sources = {
				key: "erpnext" if key.startswith("rtl_erpnext") else "frappe"
				for key in manifest
			}
			for app in ("frappe", "erpnext"):
				public_dist = apps_root / app / app / "public" / "dist"
				public_dist.mkdir(parents=True, exist_ok=True)
				for key, asset_url in manifest.items():
					if asset_sources[key] == app:
						asset = public_dist / "css-rtl" / Path(asset_url).name
						asset.parent.mkdir(parents=True, exist_ok=True)
						asset.write_text("/* built asset */", encoding="utf-8")
				site_assets.mkdir(parents=True, exist_ok=True)
				(site_assets / app).symlink_to(
					apps_root / app / app / "public", target_is_directory=True
				)

			VALIDATE_ASSET_TARGETS(
				manifest, site_assets, REQUIRED_RTL_KEYS, apps_root
			)
