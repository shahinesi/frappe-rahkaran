frappe.ui.form.on("Rahkaran Settings", {
	refresh(frm) {
		if (!frappe.user.has_role("System Manager")) return;
		frm.add_custom_button(__("Connect / Login"), () => call(frm, "connect"));
		frm.add_custom_button(__("Test Login"), () => call(frm, "test_login"));
		frm.add_custom_button(__("Test Connection"), () => call(frm, "test_connection"));
		frm.add_custom_button(__("Inspect Employee Report"), () => call(frm, "inspect_employee_report"));
		frm.add_custom_button(__("Inspect Organization Report"), () => call(frm, "inspect_organization_report"));
		frm.add_custom_button(__("Dry Run"), () => sync(frm, true));
		frm.add_custom_button(__("Sync Now"), () => frappe.confirm(__("Synchronize Employee records using the configured report mapping?"), () => sync(frm, false)));
		frm.add_custom_button(__("Disconnect"), () => frappe.confirm(__("Disable the Rahkaran connection?"), () => call(frm, "disconnect")));
	},
});

function call(frm, method) {
	frappe.call({
		method: `frappe_rahkaran.api.${method}`,
		freeze: true,
		callback(r) {
			const value = r.message;
			if (Array.isArray(value)) {
				frappe.msgprint({ title: __("Report Structure"), message: frappe.utils.escape_html(JSON.stringify(value, null, 2)) });
			} else if (value?.ok) {
				frappe.show_alert({ message: __("Operation completed."), indicator: "green" });
			} else if (value) {
				frappe.msgprint({ title: __("Operation Failed"), message: frappe.utils.escape_html(value.error || __("Unknown error")) });
			}
			frm.reload_doc();
		},
	});
}

function sync(frm, dryRun) {
	frappe.call({
		method: "frappe_rahkaran.api.sync",
		args: { dry_run: dryRun ? 1 : 0 },
		freeze: true,
		callback(r) {
			const result = r.message;
			if (result) frappe.msgprint({ title: result.ok ? __("Synchronization Complete") : __("Synchronization Failed"), message: frappe.utils.escape_html(result.ok ? JSON.stringify(result, null, 2) : result.error) });
			frm.reload_doc();
		},
	});
}
