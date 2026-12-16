// Select HRMS's standard vertical team layout without modifying the upstream page.
(() => {
	const key = "hrms:organizational_chart:layout";
	const defaultVersionKey = "frappe_rahkaran:organizational_chart:layout_default";
	try {
		// Replace a saved pre-connector HRMS layout once. After that, HRMS's own
		// toggle remains authoritative and manual choices survive later reloads.
		if (window.localStorage.getItem(defaultVersionKey) !== "columns-v1") {
			window.localStorage.setItem(key, "columns");
			window.localStorage.setItem(defaultVersionKey, "columns-v1");
		}
	} catch {
		// HRMS uses its own fallback if browser storage is unavailable.
	}

	if (window.frappe && typeof window.frappe.provide === "function") {
		window.frappe.provide("frappe.treeview_settings");
		window.frappe.treeview_settings["Rahkaran Organization Node"] = {
			...(window.frappe.treeview_settings["Rahkaran Organization Node"] || {}),
			get_tree_nodes: "frappe_rahkaran.api.get_organization_tree_nodes",
		};
	}
})();
