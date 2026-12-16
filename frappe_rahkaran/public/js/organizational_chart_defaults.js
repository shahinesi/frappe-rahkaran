// Keep HRMS's own chart and layout control; only choose its vertical default for new users.
(() => {
	const key = "hrms:organizational_chart:layout";
	try {
		if (!window.localStorage.getItem(key)) {
			window.localStorage.setItem(key, "columns");
		}
	} catch {
		// HRMS falls back to its built-in layout if browser storage is unavailable.
	}
})();
