"""Apply the small, version-guarded Hybrid layout extension to HRMS."""

from __future__ import annotations

import argparse
from pathlib import Path


def replace_once(path: Path, source: str, replacement: str) -> None:
	content = path.read_text(encoding="utf-8")
	count = content.count(source)
	if count != 1:
		raise SystemExit(
			f"Expected one HRMS chart patch anchor in {path.name}, found {count}. "
			"Review the upstream HRMS change before updating this patch."
		)
	path.write_text(content.replace(source, replacement, 1), encoding="utf-8")


def patch_chart(hrms_root: Path) -> None:
	page = hrms_root / "organizational_chart.vue"
	tree_node = hrms_root / "components" / "TreeNode.vue"

	replace_once(
		page,
		'''\t{
		value: "columns",
		label: frappe.utils.is_rtl() ? __("Right to left") : __("Left to right"),
		icon: "lucide-columns-3",
	},
];''',
		'''\t{
		value: "columns",
		label: frappe.utils.is_rtl() ? __("Right to left") : __("Left to right"),
		icon: "lucide-columns-3",
	},
	{ value: "hybrid", label: __("Hybrid"), icon: "lucide-network" },
];''',
	)
	replace_once(
		page,
		'const chosen_layout = ref(read_saved(LAYOUT_KEY, LAYOUTS, "tree"));',
		'const chosen_layout = ref(read_saved(LAYOUT_KEY, LAYOUTS, "hybrid"));',
	)
	replace_once(
		page,
		'''<div class="flex items-start" :class="view === 'tree' ? 'gap-8' : 'flex-col gap-6'">''',
		'''<div
				class="flex items-start"
				:class="view === 'columns' ? 'flex-col gap-6' : 'flex-row gap-8'"
			>''',
	)
	replace_once(
		tree_node,
		'''const columns_view = computed(() => chart.view.value === "columns");

// Stack every reporting team vertically at every depth in the top-to-bottom view.
// The separate columns layout remains available when managers should sit beside their teams.
const stacked = computed(() => true);''',
		'''const columns_view = computed(() => chart.view.value === "columns");
const hybrid_view = computed(() => chart.view.value === "hybrid");
const hybrid_managers = computed(() =>
	team.value.filter((member) => Number(chart.nodes[member]?.reports) > 0),
);
const hybrid_employees = computed(() =>
	team.value.filter((member) => !(Number(chart.nodes[member]?.reports) > 0)),
);

function hybrid_manager_connector(index) {
	const last = hybrid_managers.value.length - 1;
	if (!last) return "start-1/2 top-0 h-8 border-s";
	if (index === 0) return "start-1/2 end-0 top-0 h-8 rounded-ss-[12px] border-s border-t";
	if (index === last) {
		return "start-0 end-[calc(50%_-_1px)] top-0 h-8 rounded-se-[12px] border-e border-t";
	}
	return "inset-x-0 top-0 h-8 border-t";
}

function hybrid_employee_line_above(index) {
	const last = index === hybrid_employees.value.length - 1;
	if (index === 0) return last ? "-top-8 h-12" : "-top-8 h-[60px]";
	return last ? "-top-2 h-6" : "-top-2 h-9";
}

// In Hybrid, each manager branch stays beside its peers while direct employees
// without reports form a separate vertical group under the same manager.
const stacked = computed(() => true);''',
	)

	marker = '''<template>
	<div v-if="columns_view" class="flex items-start">'''
	branch = '''<template>
	<div v-if="hybrid_view" class="flex flex-col items-center">
		<div class="relative">
			<EmployeeCard :node="node" />
			<TeamToggle
				v-if="node.reports"
				:node="node"
				:open="open"
				class="absolute left-1/2 top-full z-10 -mt-1.5 -translate-x-1/2"
				@toggle="chart.toggle(id)"
			/>
		</div>

		<div v-if="team.length" class="relative mt-8 flex items-start gap-8 pt-8">
			<span
				class="pointer-events-none absolute start-1/2 -top-8 h-8 border-s border-outline-gray-3"
			/>
			<span
				v-if="hybrid_employees.length && hybrid_managers.length"
				class="pointer-events-none absolute inset-x-0 top-0 border-t border-outline-gray-3"
			/>
			<span
				v-else-if="hybrid_employees.length"
				class="pointer-events-none absolute start-[60px] end-1/2 top-0 border-t border-outline-gray-3"
			/>
			<div v-if="hybrid_employees.length" class="relative flex flex-col gap-2 ps-12 pt-8">
				<span
					class="pointer-events-none absolute start-[60px] -top-8 h-8 border-s border-outline-gray-3"
				/>
				<div v-for="(member, index) in hybrid_employees" :key="member" class="relative">
					<span
						class="pointer-events-none absolute -start-3 border-s border-outline-gray-3"
						:class="hybrid_employee_line_above(index)"
					/>
					<template v-if="index < hybrid_employees.length - 1">
						<span
							class="pointer-events-none absolute -start-3 bottom-0 top-7 border-s border-outline-gray-3"
						/>
						<span
							class="pointer-events-none absolute -start-3 top-7 w-3 border-t border-outline-gray-3"
						/>
					</template>
					<span
						v-else
						class="pointer-events-none absolute -start-3 top-4 h-3 w-3 rounded-es-[12px] border-b border-s border-outline-gray-3"
					/>
					<TreeNode :id="member" />
				</div>
			</div>
			<div v-if="hybrid_managers.length" class="relative flex items-start pt-8">
				<span
					class="pointer-events-none absolute start-1/2 -top-8 h-16 border-s border-outline-gray-3"
				/>
				<div v-for="(member, index) in hybrid_managers" :key="member" class="relative px-2.5 pt-8">
					<span
						class="pointer-events-none absolute border-outline-gray-3"
						:class="hybrid_manager_connector(index)"
					/>
					<span
						v-if="index > 0 && index < hybrid_managers.length - 1"
						class="pointer-events-none absolute start-1/2 top-0 h-8 border-s border-outline-gray-3"
					/>
					<TreeNode :id="member" />
				</div>
			</div>
		</div>
	</div>

	<div v-else-if="columns_view" class="flex items-start">'''
	if tree_node.read_text(encoding="utf-8").count(marker) != 1:
		raise SystemExit("Expected one HRMS TreeNode template anchor; refusing an unsafe patch.")
	replace_once(tree_node, marker, branch)


def main() -> None:
	parser = argparse.ArgumentParser()
	parser.add_argument("--hrms-root", required=True, type=Path)
	args = parser.parse_args()
	patch_chart(args.hrms_root)


if __name__ == "__main__":
	main()
