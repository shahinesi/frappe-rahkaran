"""Validate application hook targets before publishing a runtime image."""

import argparse
import ast
import importlib
from pathlib import Path
import runpy
import subprocess
import sys


HOOKS = (
    "override_doctype_class", "override_whitelisted_methods", "doc_events",
    "permission_query_conditions", "has_permission", "after_install", "after_migrate",
    "before_install", "before_migrate", "before_uninstall", "after_uninstall",
)


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from strings(item)


def declared_names(path):
    names = set()
    for node in ast.parse(path.read_text(encoding="utf-8"), filename=str(path)).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update(alias.asname or alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.Assign):
            names.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def validate(root, require_tracked=False, runtime=False):
    root = Path(root).resolve()
    hooks = runpy.run_path(str(root / "frappe_rahkaran/hooks.py"))
    tracked = None
    if require_tracked:
        output = subprocess.check_output(["git", "-C", str(root), "ls-files", "-z"])
        tracked = set(output.decode().split("\0"))
    errors = []
    targets = sorted({target for key in HOOKS for target in strings(hooks.get(key))
                      if target.startswith("frappe_rahkaran.")})
    for target in targets:
        module, _, symbol = target.rpartition(".")
        relative = Path(*module.split("."))
        candidates = [relative.with_suffix(".py"), relative / "__init__.py"]
        source = next((root / p for p in candidates if (root / p).is_file()), None)
        if source is None:
            errors.append(f"{target}: module file missing")
            continue
        if tracked is not None and str(source.relative_to(root)) not in tracked:
            errors.append(f"{target}: module is not tracked by Git")
        if symbol not in declared_names(source):
            errors.append(f"{target}: symbol missing")
            continue
        if runtime:
            try:
                if not callable(getattr(importlib.import_module(module), symbol)):
                    raise TypeError("target is not callable")
            except Exception as exc:
                errors.append(f"{target}: {type(exc).__name__}: {exc}")
    return targets, errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--require-tracked", action="store_true")
    parser.add_argument("--runtime", action="store_true", help="Import targets in the Bench environment")
    args = parser.parse_args()
    targets, errors = validate(args.root, args.require_tracked, args.runtime)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(f"Validated {len(targets)} application hook targets")
    return 0


if __name__ == "__main__":
    sys.exit(main())
