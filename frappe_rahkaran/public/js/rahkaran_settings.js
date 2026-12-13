frappe.ui.form.on("Rahkaran Settings", {
	refresh(frm) {
		if (!frappe.user.has_role("System Manager")) return;

		frm.add_custom_button(__("Test Connection"), () => {
			frappe.call({
				method: "frappe_rahkaran.api.test_connection",
				freeze: true,
				freeze_message: __("Checking the SQL Server connection..."),
				callback(r) {
					if (r.message?.ok) {
						frappe.show_alert({ message: __("Connection succeeded."), indicator: "green" });
					}
				},
			});
		});

		frm.add_custom_button(__("Dry Run"), () => run_sync(frm, true));
		frm.add_custom_button(__("Run Synchronization"), () => {
			frappe.confirm(__("Synchronize Employee records from the configured read-only view?"), () => run_sync(frm, false));
		});
	},
});

function run_sync(frm, dry_run) {
	frappe.call({
		method: "frappe_rahkaran.api.sync",
		args: { dry_run: dry_run ? 1 : 0 },
		freeze: true,
		freeze_message: dry_run ? __("Checking synchronization without saving Employees...") : __("Synchronizing Employees..."),
		callback(r) {
			if (!r.message) return;
			const result = r.message;
			frappe.msgprint({
				title: result.ok ? __("Synchronization Complete") : __("Synchronization Failed"),
				indicator: result.ok ? "green" : "red",
				message: result.ok
					? __("Read {0}; created {1}; updated {2}; skipped {3}.", [result.records_read, result.created, result.updated, result.skipped])
					: result.error,
			});
			frm.reload_doc();
		},
	});
}
