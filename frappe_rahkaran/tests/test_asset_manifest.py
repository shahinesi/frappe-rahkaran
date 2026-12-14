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
		)

		self.assertEqual(
			merged["desk.bundle.js"], "/assets/frappe/dist/js/desk.bundle.base.js"
		)
		self.assertEqual(
			merged["hrms.bundle.js"], "/assets/hrms/dist/js/hrms.bundle.js"
		)

	def test_missing_base_desk_bundle_is_rejected(self):
		with self.assertRaisesRegex(ValueError, "desk.bundle.js"):
			MERGE_ASSET_MANIFEST({}, {"hrms.bundle.js": "/assets/hrms/hrms.bundle.js"})
