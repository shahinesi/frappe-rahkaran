"""Pure checks for the app-shipped Frappe Workspace document."""

import json
from pathlib import Path


def test_rahkaran_workspace_is_shippable_and_restricted():
    app_path = Path(__file__).parents[1]
    workspace_path = app_path / "rahkaran" / "workspace" / "rahkaran" / "rahkaran.json"
    workspace = json.loads(workspace_path.read_text(encoding="utf-8"))

    assert workspace["doctype"] == "Workspace"
    assert workspace["name"] == workspace_path.parent.name.title()
    assert workspace["module"] == "Rahkaran"
    assert workspace["standard"] == 1
    assert workspace["public"] == 1
    assert workspace["roles"] == [{"role": "System Manager"}]
    content = json.loads(workspace["content"])
    card_names = {
        "Rahkaran Employees",
        "Rahkaran Managed Users",
        "Rahkaran Pending Activation",
        "Rahkaran Sync Runs with Errors",
    }
    assert {item["data"]["number_card_name"] for item in content} == card_names
    assert {item["number_card_name"] for item in workspace["number_cards"]} == card_names

    number_cards = {
        card["name"]: card
        for card_path in (app_path / "rahkaran" / "number_card").rglob("*.json")
        for card in [json.loads(card_path.read_text(encoding="utf-8"))]
    }
    assert set(number_cards) == card_names
    for card in number_cards.values():
        assert card["doctype"] == "Number Card"
        assert card["is_standard"] == 1
        assert card["module"] == "Rahkaran"
        assert card["function"] == "Count"
        assert json.loads(card["filters_json"])
        assert json.loads(card["dynamic_filters_json"]) == []

    pending = number_cards["Rahkaran Pending Activation"]
    assert pending["document_type"] == "User"
    assert json.loads(pending["filters_json"]) == [
        ["User", "custom_rahkaran_managed", "=", 1],
        ["User", "enabled", "=", 0],
        ["User", "custom_rahkaran_disabled_by_sync", "=", 0],
    ]
    assert any(
        item["document_type"] == "User"
        and item["label"] == "Rahkaran Users Pending Activation"
        for item in workspace["quick_lists"]
    )

    links = {
        item["link_to"]
        for item in workspace["sidebar_items"]
        if item["link_type"] == "DocType"
    }
    assert links == {
        "Rahkaran Settings",
        "Rahkaran Sync Log",
    }
    urls = {
        item["label"]: item["url"]
        for item in workspace["sidebar_items"]
        if item["link_type"] == "URL"
    }
    assert urls == {
        "Employee Management Chart": "/desk/hr-setup/organizational-chart",
        "Full Rahkaran Organization Tree": "/desk/Tree/Rahkaran%20Organization%20Node",
    }
    link_cards = {item["link_to"] for item in workspace["links"] if item["type"] == "Link"}
    assert link_cards == links | {"Rahkaran Organization Node"}


def test_hrms_layout_preference_is_not_overridden_and_tree_uses_source_order():
    app_path = Path(__file__).parents[1]
    hooks = (app_path / "hooks.py").read_text(encoding="utf-8")
    asset = (app_path / "public" / "js" / "rahkaran_organization_tree.js").read_text(
        encoding="utf-8"
    )

    assert "rahkaran_organization_tree.js" in hooks
    assert "localStorage" not in asset
    assert "organizational_chart_defaults.js" not in hooks
    assert 'get_tree_nodes: "frappe_rahkaran.api.get_organization_tree_nodes"' in asset

    assert "override_whitelisted_methods" in hooks
    assert "frappe_rahkaran.api.get_organizational_chart_children" in hooks
    assert "frappe_rahkaran.api.get_all_organizational_chart_nodes" in hooks


def test_source_order_migration_only_fills_unset_rows():
    app_path = Path(__file__).parents[1]
    install = (app_path / "install.py").read_text(encoding="utf-8")

    assert "def backfill_organization_source_order()" in install
    assert "SET source_order = lft" in install
    assert "(source_order IS NULL OR source_order = 0)" in install
