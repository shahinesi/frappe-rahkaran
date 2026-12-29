"""Integration check for the staging site. Run explicitly with bench execute."""

from unittest.mock import patch

import frappe

from frappe_rahkaran.helpdesk_participants import (
    get_ticket_for_participant,
    share_ticket_with_recipients,
)


def check_release_acceptance():
    """Run on staging only; synthetic records are rolled back even on failure."""
    if frappe.local.site != "office-staging.localhost":
        frappe.throw("Staging only")
    from helpdesk.utils import is_agent
    method = "helpdesk.helpdesk.doctype.hd_ticket.api.get_one"
    resolved = frappe.override_whitelisted_method(method)
    assert resolved == "frappe_rahkaran.helpdesk_participants.get_ticket_for_participant"
    get_one = frappe.get_attr(resolved)

    original_user = frappe.session.user
    try:
        frappe.set_user("Administrator")
        from uuid import uuid4

        def test_user():
            email = f"participant-{uuid4().hex}@example.com"
            return frappe.get_doc({
                "doctype": "User", "email": email, "first_name": "Participant test",
                "send_welcome_email": 0, "roles": [{"role": "HD Customer"}],
            }).insert(ignore_permissions=True)

        with (patch("frappe.sendmail"), patch("frappe.enqueue"),
              patch("frappe.publish_realtime")):
            creator, participant, outsider = (test_user() for _ in range(3))

            def ticket(user):
                # Helpdesk's native first-ticket tagging requires write access.
                # Create as Administrator, then exercise permissions as the owner.
                frappe.set_user("Administrator")
                doc = frappe.new_doc("HD Ticket")
                doc.subject = "Participant release acceptance"
                doc.raised_by = user.email
                doc.via_customer_portal = 1
                doc.status = frappe.db.get_single_value("HD Settings", "default_ticket_status") or "Open"
                doc.insert(ignore_permissions=True)
                frappe.db.set_value("HD Ticket", doc.name, "owner", user.name, update_modified=False)
                return doc.name

            first = ticket(creator)
            second = ticket(outsider)
            frappe.set_user(creator.name)
            assert frappe.has_permission("HD Ticket", "read", first)
            assert get_one(first)["name"] == first
            frappe.set_user("Administrator")
            for field in ("recipients", "cc", "bcc"):
                frappe.db.savepoint("share_check")
                share_ticket_with_recipients(frappe._dict(
                    reference_doctype="HD Ticket", reference_name=first,
                    sent_or_received="Sent", communication_type="Communication",
                    **{field: participant.email}))
                assert frappe.db.exists("DocShare", {"share_doctype": "HD Ticket",
                    "share_name": first, "user": participant.name, "read": 1})
                frappe.db.rollback(save_point="share_check")
            def communication(recipient):
                return frappe.get_doc({
                    "doctype": "Communication", "reference_doctype": "HD Ticket",
                    "reference_name": first, "sent_or_received": "Sent",
                    "communication_type": "Communication", "communication_medium": "Email",
                    "sender": "Administrator", "recipients": recipient,
                    "subject": "Participant release acceptance", "content": "Acceptance test",
                }).insert(ignore_permissions=True)

            frappe.db.savepoint("insert_event")
            communication(participant.email)
            share_filter = {"share_doctype": "HD Ticket", "share_name": first,
                            "user": participant.name, "read": 1}
            assert frappe.db.exists("DocShare", share_filter)
            frappe.db.rollback(save_point="insert_event")
            message = communication(creator.email)
            message.cc = participant.email
            message.save(ignore_permissions=True)
            assert frappe.db.exists("DocShare", share_filter)
            frappe.set_user(participant.name)
            assert frappe.has_permission("HD Ticket", "read", first)
            assert first in frappe.get_list("HD Ticket", filters={"name": first}, pluck="name")
            assert get_ticket_for_participant(first)["name"] == first
            assert get_one(first)["name"] == first
            assert not frappe.has_permission("HD Ticket", "read", second)
            assert not frappe.get_list("HD Ticket", filters={"name": second}, pluck="name")
            try:
                get_one(second)
            except frappe.PermissionError:
                pass
            else:
                raise AssertionError("Unrelated ticket was accessible")
            frappe.set_user(outsider.name)
            assert not frappe.has_permission("HD Ticket", "read", first)
        return {"creator": True, "participant": True, "visibility": True,
                "get_one": True, "denial": True, "isolation": True, "sharing": True}
    finally:
        frappe.db.rollback()
        frappe.set_user(original_user)


def check_staging(ticket, participant):
    if frappe.local.site != "office-staging.localhost":
        frappe.throw("This check is restricted to office-staging.localhost")
    original_user = frappe.session.user
    try:
        frappe.set_user("Administrator")
        if not frappe.db.exists("HD Ticket", ticket) or not frappe.db.exists("User", participant):
            frappe.throw("Staging ticket or participant does not exist")
        with (
            patch("frappe.sendmail"),
            patch("frappe.enqueue"),
            patch("frappe.publish_realtime"),
        ):
            email = frappe.db.get_value("User", participant, "email")
            for field in ("recipients", "cc", "bcc"):
                frappe.db.savepoint("participant_check")
                share_ticket_with_recipients(
                    frappe._dict(
                        reference_doctype="HD Ticket",
                        reference_name=ticket,
                        sent_or_received="Sent",
                        communication_type="Communication",
                        **{field: email},
                    )
                )
                assert frappe.db.exists(
                    "DocShare", {"share_doctype": "HD Ticket", "share_name": ticket,
                                 "user": participant, "read": 1}
                )
                frappe.db.rollback(save_point="participant_check")
            share_ticket_with_recipients(
                frappe._dict(reference_doctype="HD Ticket", reference_name=ticket,
                             sent_or_received="Sent", communication_type="Communication", bcc=email)
            )
            frappe.set_user(participant)
            assert frappe.has_permission("HD Ticket", "read", ticket)
            rows = frappe.get_list("HD Ticket", filters={"name": ticket}, pluck="name")
            assert ticket in rows
            from helpdesk.helpdesk.doctype.hd_ticket.api import get_one

            assert get_one(ticket)["name"] == ticket
            assert all("bcc" not in row for row in get_ticket_for_participant(ticket)["communications"])
            doc = frappe.get_doc("HD Ticket", ticket, check_permission="read")
            doc.create_communication_via_contact("Staging participant access check")
            assert frappe.db.exists(
                "Communication",
                {"reference_doctype": "HD Ticket", "reference_name": ticket,
                 "sender": participant, "content": "Staging participant access check"},
            )
        return {"read": True, "list": True, "ticket_view": True, "reply": True}
    finally:
        frappe.db.rollback()
        frappe.set_user(original_user)

def check_synthetic():
    if frappe.local.site != "office-staging.localhost":
        frappe.throw("Staging only")
    from uuid import uuid4
    from helpdesk.utils import is_agent

    frappe.set_user("Administrator")
    users = frappe.get_all("User", filters={"enabled": 1, "user_type": "System User"},
                           fields=["name"], limit_page_length=100)
    participant = next(u.name for u in users if not is_agent(u.name) and u.name != "Administrator")
    ticket = "participant-test-" + uuid4().hex
    try:
        doc = frappe.new_doc("HD Ticket")
        doc.name = ticket
        doc.subject = "Temporary participant test"
        doc.raised_by = "Administrator"
        doc.status = frappe.db.get_single_value("HD Settings", "default_ticket_status") or "Open"
        doc.via_customer_portal = 1
        doc.db_insert()
        return check_staging(ticket, participant)
    finally:
        frappe.db.rollback()

def check_native_replies():
    if frappe.local.site != "office-staging.localhost":
        frappe.throw("Staging only")
    from uuid import uuid4
    from helpdesk.utils import is_agent
    frappe.set_user("Administrator")
    users = frappe.get_all("User", filters={"enabled": 1, "user_type": "System User"},
                           fields=["name", "email"], limit_page_length=100)
    user = next(u for u in users if not is_agent(u.name) and u.name != "Administrator")
    ticket = "participant-test-" + uuid4().hex
    try:
        doc = frappe.new_doc("HD Ticket")
        doc.name, doc.subject, doc.raised_by = ticket, "Temporary native reply test", "Administrator"
        doc.status = frappe.db.get_single_value("HD Settings", "default_ticket_status") or "Open"
        doc.via_customer_portal = 1
        doc.db_insert()
        with patch("frappe.sendmail"), patch("frappe.enqueue"), patch("frappe.publish_realtime"):
            for field in ("to", "cc", "bcc"):
                frappe.db.savepoint("native_reply")
                doc = frappe.get_doc("HD Ticket", ticket)
                with patch.object(type(doc), "skip_email_workflow", return_value=True):
                    doc.reply_via_agent("Native test", **{field: user.email})
                assert frappe.db.exists("DocShare", {"share_doctype": "HD Ticket",
                    "share_name": ticket, "user": user.name, "read": 1}), field
                frappe.db.rollback(save_point="native_reply")
        return {"native_to": True, "native_cc": True, "native_bcc": True}
    finally:
        frappe.db.rollback()
