"""Pure checks for the app-shipped Frappe Workspace document."""

import json
from pathlib import Path


def test_rahkaran_workspace_is_shippable_and_restricted():
    workspace_path = (
        Path(__file__).parents[1]
        / "rahkaran"
        / "workspace"
        / "rahkaran"
        / "rahkaran.json"
    )
    workspace = json.loads(workspace_path.read_text(encoding="utf-8"))

    assert workspace["doctype"] == "Workspace"
    assert workspace["name"] == workspace_path.parent.name.title()
    assert workspace["module"] == "Rahkaran"
    assert workspace["standard"] == 1
    assert workspace["public"] == 1
    assert workspace["roles"] == [{"role": "System Manager"}]
    assert json.loads(workspace["content"]) == []

    links = {item["link_to"] for item in workspace["sidebar_items"]}
    assert links == {
        "Rahkaran Settings",
        "Rahkaran Sync Log",
        "Rahkaran Organization Node",
    }
    assert all(item["link_type"] == "DocType" for item in workspace["sidebar_items"])
