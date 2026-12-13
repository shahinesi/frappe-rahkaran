frappe.ui.form.on("Rahkaran Sync Log", {
	refresh(frm) {
		if (frm.doc.status !== "Failed" || !frappe.user.has_role("System Manager")) return;
		frm.add_custom_button(__("Retry Synchronization"), () => {
			frappe.call({
				method: "frappe_rahkaran.api.retry_failed_sync",
				args: { log_name: frm.doc.name },
				freeze: true,
				callback(r) {
					const result = r.message;
					if (result) frappe.msgprint({ title: result.ok ? __("Synchronization Complete") : __("Synchronization Failed"), message: frappe.utils.escape_html(result.ok ? JSON.stringify(result, null, 2) : result.error) });
					frm.reload_doc();
				},
			});
		});
	},
});
