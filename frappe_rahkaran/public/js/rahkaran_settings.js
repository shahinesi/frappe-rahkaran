frappe.ui.form.on("Rahkaran Settings", {
	refresh(frm) {
		if (!frappe.user.has_role("System Manager")) return;

		frm.add_custom_button(__("Test Login"), () =>
			save_then(frm, () => call_action(frm, "frappe_rahkaran.api.test_login", __("Testing Rahkaran login...")))
		);
		frm.add_custom_button(__("Test Connection"), () =>
			save_then(frm, () => call_action(frm, "frappe_rahkaran.api.test_connection", __("Testing Rahkaran connection...")))
		);
		frm.add_custom_button(__("Connect"), () =>
			save_then(frm, () => call_action(frm, "frappe_rahkaran.api.connect", __("Connecting to Rahkaran...")))
		);
		frm.add_custom_button(__("Test Employee Report"), () =>
			save_then(frm, () => inspect_report(frm, "employee"))
		);
		frm.add_custom_button(__("Test Organization Report"), () =>
			save_then(frm, () => inspect_report(frm, "organization"))
		);
		frm.add_custom_button(__("Dry Run"), () => save_then(frm, () => run_sync(frm, true)));
		frm.add_custom_button(__("Sync Now"), () => {
			frappe.confirm(__("Synchronize records using the configured Rahkaran reports?"), () =>
				save_then(frm, () => run_sync(frm, false))
			);
		});
		frm.add_custom_button(__("Disconnect"), () => {
			frappe.confirm(__("Disable the Rahkaran connection and clear its current session?"), () =>
				call_action(frm, "frappe_rahkaran.api.disconnect", __("Disconnecting..."))
			);
		});
	},
});

function save_then(frm, callback) {
	if (frm.is_dirty()) {
		frm.save().then(callback);
		return;
	}
	callback();
}

function call_action(frm, method, freeze_message) {
	frappe.call({
		method,
		freeze: true,
		freeze_message,
		callback(response) {
			const result = response.message;
			if (!result) return;
			frappe.msgprint({
				title: result.ok ? __("Operation Succeeded") : __("Operation Failed"),
				indicator: result.ok ? "green" : "red",
				message: result.ok ? __("The operation completed successfully.") : result.error,
			});
			frm.reload_doc();
		},
	});
}

function inspect_report(frm, report_type) {
	frappe.call({
		method: "frappe_rahkaran.api.test_report",
		args: { report_type },
		freeze: true,
		freeze_message: __("Requesting and validating the Rahkaran report..."),
		callback(response) {
			const result = response.message;
			if (!result) return;
			if (!result.ok) {
				frappe.msgprint({ title: __("Report Test Failed"), indicator: "red", message: result.error });
				frm.reload_doc();
				return;
			}
			const sections = result.sections || [];
			const options = sections.map((section) => {
				const title = frappe.utils.escape_html(section.title);
				const columns = section.columns.map((column) => column.name).join(", ");
				return `<li><strong>${title}</strong> — ${__("{0} rows", [section.total_rows])}<br>${frappe.utils.escape_html(columns)}</li>`;
			}).join("");
			frappe.msgprint({
				title: __("Report Received"),
				indicator: "green",
				message: `<p>${__("Section names and column identifiers below are returned by the configured report; they are not assumed by the connector.")}</p><ul>${options}</ul>`,
			});
			frm.reload_doc();
		},
	});
}

function run_sync(frm, dry_run) {
	frappe.call({
		method: "frappe_rahkaran.api.sync",
		args: { dry_run: dry_run ? 1 : 0 },
		freeze: true,
		freeze_message: dry_run
			? __("Validating synchronization without saving records...")
			: __("Synchronizing configured Rahkaran reports..."),
		callback(response) {
			const result = response.message;
			if (!result) return;
			frappe.msgprint({
				title: result.ok
					? (dry_run ? __("Dry Run Complete") : __("Synchronization Complete"))
					: __("Synchronization Failed"),
				indicator: result.ok ? "green" : "red",
				message: result.ok
					? __("Read {0}; Employees created {1}, updated {2}; Users created {3}, updated {4}.", [result.records_read, result.employees_created, result.employees_updated, result.users_created, result.users_updated])
					: result.error,
			});
			frm.reload_doc();
		},
	});
}
