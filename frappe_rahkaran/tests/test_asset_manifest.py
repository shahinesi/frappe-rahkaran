import runpy
from pathlib import Path

from frappe.tests.utils import FrappeTestCase

MERGE_ASSET_MANIFEST = runpy.run_path(
	str(Path(__file__).parents[2] / "docker" / "merge_asset_manifest.py")
)["merge_asset_manifests"]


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
			{"rtl_hrms.bundle.css": "/assets/hrms/dist/css/rtl_hrms.bundle.css"},
		)
		self.assertEqual(
			merged["desk.bundle.css"], "/assets/frappe/dist/css/desk.bundle.base.css"
		)
		self.assertEqual(
			merged["erpnext.bundle.css"],
			"/assets/erpnext/dist/css/erpnext.bundle.base.css",
		)
		self.assertEqual(
			merged["rtl_hrms.bundle.css"], "/assets/hrms/dist/css/rtl_hrms.bundle.css"
		)
