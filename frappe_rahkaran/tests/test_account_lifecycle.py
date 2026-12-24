import unittest
from unittest.mock import Mock, patch

from frappe_rahkaran.sync import organization_persistence, service


class UserStub(dict):
    def __getattr__(self, key):
        return self[key]

    def __setattr__(self, key, value):
        self[key] = value

    def save(self, **kwargs):
        pass

    def set(self, key, value):
        self[key] = value


class TestAccountLifecycle(unittest.TestCase):
    def test_exit_preserves_profile_and_roles(self):
        user = UserStub(
            name="1234567890@example.test",
            username="1234567890",
            email="1234567890@example.test",
            enabled=1,
            roles=["Employee", "Rahkaran Employee"],
            full_name="Original name",
        )
        callbacks = []
        with (
            patch.object(service, "_user_identity", return_value=(user.username, user.email)),
            patch.object(service, "_managed_user", return_value=True),
            patch.object(service, "_privileged_user", return_value=False),
            patch.object(service.frappe.db, "get_value", return_value=user.name),
            patch.object(service.frappe, "get_doc", return_value=user),
            patch.object(service.frappe.db, "after_commit", Mock(add=callbacks.append)),
        ):
            _, outcome = service._upsert_user(
                user.username, "Changed name", "09123456789", "Inactive", {}, False
            )
        self.assertEqual(outcome, "updated_inactive")
        self.assertEqual(user.enabled, 0)
        self.assertEqual(user.full_name, "Original name")
        self.assertEqual(user.roles, ["Employee", "Rahkaran Employee"])
        self.assertEqual(user.get(service.USER_DISABLED_BY_SYNC_FIELD), 1)
        self.assertEqual(len(callbacks), 1)

    def test_disabled_user_approver_roles_are_preserved(self):
        user = UserStub(enabled=0)
        with (
            patch.object(organization_persistence.frappe, "get_meta") as meta,
            patch.object(organization_persistence.frappe, "get_doc", return_value=user),
            patch.object(organization_persistence.frappe, "get_roles") as roles,
        ):
            meta.return_value.has_field.return_value = True
            result = organization_persistence._reconcile_approver_roles("test", [], "marker")
        self.assertEqual(result, {"added": 0, "removed": 0, "error": None})
        roles.assert_not_called()
