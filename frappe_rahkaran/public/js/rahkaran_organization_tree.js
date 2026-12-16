// Register source-ordered children for the existing Frappe Tree View.
// HRMS keeps full control of the user's saved Tree or Columns chart preference.
(() => {
	if (window.frappe && typeof window.frappe.provide === "function") {
		window.frappe.provide("frappe.treeview_settings");
		window.frappe.treeview_settings["Rahkaran Organization Node"] = {
			...(window.frappe.treeview_settings["Rahkaran Organization Node"] || {}),
			get_tree_nodes: "frappe_rahkaran.api.get_organization_tree_nodes",
		};
	}
})();
