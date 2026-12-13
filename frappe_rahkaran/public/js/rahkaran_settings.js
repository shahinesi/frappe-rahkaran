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
				message: result.ok
					? __("The operation completed successfully.")
					: safe_message(result.error),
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
				frm.reload_doc().then(() => show_report_result(frm, report_type, false, result.error));
				return;
			}
			const sections = result.sections || [];
			const candidates = sections.filter((section) => is_schema_compatible(report_type, section));
			if (candidates.length > 1 && !candidates.some((section) => section.title === frm.doc[`${report_type}_report_title`])) {
				choose_report_section(frm, report_type, candidates);
				return;
			}
			frm.reload_doc().then(() => show_report_result(
				frm, report_type, true, null, sections, result.missing_columns || []
			));
		},
	});
}

function is_schema_compatible(report_type, section) {
	const required = report_type === "employee"
		? ["id", "employeeCode", "fullName", "nationalId", "employeeStatusTitle"]
		: ["NodeKey", "ParentKey", "NodeType", "DepartmentCode", "DepartmentTitle", "PostCode", "PostTitle", "EmployeeCode", "EmploymentDate"];
	const names = (section.columns || []).map((column) => column.name);
	return required.every((name) => names.includes(name));
}

function show_report_result(frm, report_type, ok, error, sections = [], missing_columns = []) {
	const status = frm.doc[`${report_type}_report_status`] || __("Not Checked");
	const raw_validated = frm.doc[`${report_type}_report_validated_at`];
	const validated = raw_validated ? frappe.datetime.str_to_user(raw_validated) : __("Not Validated");
	const details = sections.map((section) => {
		const columns = (section.columns || []).map((column) => column.name).join(", ");
		const compatibility = is_schema_compatible(report_type, section) ? __("Schema Compatible") : __("Schema Mismatch");
		const node_types = report_type === "organization" && Array.isArray(section.node_type_counts)
			? `<br>${escape_text(__("Node types"))}: <ul>${section.node_type_counts.map((item) => {
				const label = item.value === null
					? __("Empty")
					: item.value === "__redacted__" || item.value === "__invalid__"
						? __("Sensitive or invalid value")
						: item.value;
				return `<li>${escape_text(label)}: ${escape_text(__("{0} rows", [item.count]))}</li>`;
			}).join("")}</ul>`
			: "";
		return `<li><strong>${escape_text(section.title)}</strong> — ${escape_text(__("{0} rows", [section.total_rows]))}<br>${escape_text(columns)}<br>${escape_text(compatibility)}${node_types}</li>`;
	}).join("");
	const error_block = error ? `<p>${escape_text(error)}</p>` : "";
	const missing_block = missing_columns.length
		? `<p>${escape_text(__("Missing columns"))}: ${escape_text(missing_columns.join(", "))}</p>`
		: "";
	const message = `<p>${escape_text(__("Report Status"))}: ${escape_text(status)}</p><p>${escape_text(__("Last Validated"))}: ${escape_text(validated)}</p>${missing_block}${error_block}${details ? `<ul>${details}</ul>` : ""}`;
	frappe.msgprint({
		title: ok ? __("Report Received") : __("Report Test Failed"),
		indicator: ok ? (status === "Verified" ? "green" : "orange") : "red",
		message,
	});
}

function escape_text(value) {
	return frappe.utils.escape_html(value == null ? "" : String(value)).replace(/\r?\n/g, "<br>");
}

function safe_message(value) {
	const source = value == null ? "" : String(value);
	const plain = new DOMParser().parseFromString(source, "text/html").body.textContent || "";
	return escape_text(plain);
}

function choose_report_section(frm, report_type, sections) {
	const fieldname = `${report_type}_report_title`;
	const dialog = new frappe.ui.Dialog({
		title: __("Select Report Section"),
		fields: [{
			fieldname: "section_title",
			label: __("Schema-Compatible Section"),
			fieldtype: "Select",
			options: sections.map((section) => section.title),
			reqd: 1,
		}],
		primary_action_label: __("Save and Validate"),
		primary_action(values) {
			const selected = sections.find((section) => section.title === values.section_title);
			if (!selected) return;
			dialog.get_primary_btn().prop("disabled", true);
			frm.set_value(fieldname, selected.title).then(() => frm.save()).then(() => {
				dialog.hide();
				frappe.call({
					method: "frappe_rahkaran.api.test_report",
					args: { report_type },
					freeze: true,
					freeze_message: __("Validating selected report section..."),
					callback(response) {
						const result = response.message;
						frm.reload_doc().then(() => show_report_result(
							frm,
							report_type,
							Boolean(result && result.ok),
							result && result.error,
					result && result.sections || [],
					result && result.missing_columns || []
						));
					},
				});
			}).catch(() => dialog.get_primary_btn().prop("disabled", false));
		},
	});
	dialog.show();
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
					: safe_message(result.error),
			});
			frm.reload_doc();
		},
	});
}
