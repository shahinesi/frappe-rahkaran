// Frappe dashboard islands isolate their styles in an open shadow root.
// Apply the Persian typography inside the dashboard island, including overlays.
(() => {
	const selector = "#page-dashboard-view .dashboard-view-island > .frappe-island";
	const stylesheet = "/assets/frappe_rahkaran/css/workforce_dashboard_typography.css";

	function apply(host) {
		if (document.documentElement.lang.split("-")[0] !== "fa" || !host.shadowRoot) return;
		if (host.shadowRoot.querySelector("link[data-rahkaran-typography]")) return;
		const link = document.createElement("link");
		link.rel = "stylesheet";
		link.href = stylesheet;
		link.dataset.rahkaranTypography = "";
		host.shadowRoot.appendChild(link);
	}

	function start() {
		document.querySelectorAll(selector).forEach(apply);
		// Islands are mounted asynchronously on navigation and dashboard refresh.
		new MutationObserver((records) => {
			for (const record of records) {
				for (const node of record.addedNodes) {
					if (node.nodeType === 1 && node.matches(selector)) apply(node);
				}
			}
		}).observe(document.body, { childList: true, subtree: true });
	}

	if (document.readyState === "loading") {
		document.addEventListener("DOMContentLoaded", start, { once: true });
	} else {
		start();
	}
})();
