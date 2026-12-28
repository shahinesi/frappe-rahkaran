"""Share individual Helpdesk tickets with users on authorized replies."""

from email.utils import getaddresses

import frappe
from frappe.share import add_docshare


def share_ticket_with_recipients(doc, method=None):
    """Grant read access to registered recipients on outgoing replies.

    A copied address is never taken from an incoming message. The current user
    must already have permission to share the ticket.
    """
    if (
        doc.get("reference_doctype") != "HD Ticket"
        or not doc.get("reference_name")
        or doc.get("sent_or_received") != "Sent"
        or doc.get("communication_type") != "Communication"
        or not (doc.get("recipients") or doc.get("cc") or doc.get("bcc"))
    ):
        return

    ticket = doc.reference_name
    if not frappe.has_permission("HD Ticket", "share", doc=ticket):
        return

    _share_with_recipients(ticket, doc.get("recipients"), doc.get("cc"), doc.get("bcc"))


@frappe.whitelist()
def get_ticket_for_participant(name):
    """Keep Helpdesk's permission checks and hide BCC from portal users."""
    from helpdesk.helpdesk.doctype.hd_ticket.api import get_one
    from helpdesk.utils import is_agent

    ticket = get_one(name)
    if not is_agent():
        for communication in ticket.get("communications", []):
            communication.pop("bcc", None)
    return ticket


def _share_with_recipients(ticket, *recipient_fields, only_user=None):
    addresses = {
        address.strip().lower()
        for _, address in getaddresses([value for value in recipient_fields if value])
        if address
    }
    for address in sorted(addresses):
        users = frappe.get_all(
            "User",
            filters={"email": address, "enabled": 1},
            fields=["name", "email"],
        )
        # Match the registered email exactly. Never infer identities from names.
        for user in users:
            if user.name in ("Guest", "Administrator") or user.email.lower() != address:
                continue
            if only_user and user.name != only_user:
                continue
            if frappe.db.exists(
                "DocShare", {"share_doctype": "HD Ticket", "share_name": ticket, "user": user.name}
            ):
                continue
            add_docshare("HD Ticket", ticket, user=user.name, read=1, notify=0)


def share_existing_ticket_with_recipient(ticket, only_user):
    """Administrator utility for a specific ticket's existing outgoing replies.

    Invoke explicitly from a trusted bench console. No historical tickets are
    processed automatically.
    """
    if frappe.session.user != "Administrator":
        frappe.throw("Administrator access is required", frappe.PermissionError)
    if not only_user:
        frappe.throw("A specific user is required")
    if not frappe.db.exists("HD Ticket", ticket):
        frappe.throw("HD Ticket not found", frappe.DoesNotExistError)
    replies = frappe.get_all(
        "Communication",
        filters={
            "reference_doctype": "HD Ticket",
            "reference_name": ticket,
            "sent_or_received": "Sent",
            "communication_type": "Communication",
        },
        fields=["recipients", "cc", "bcc"],
    )
    for reply in replies:
        _share_with_recipients(ticket, reply.recipients, reply.cc, reply.bcc, only_user=only_user)


from helpdesk.helpdesk.doctype.hd_ticket.hd_ticket import HDTicket


class ParticipantHDTicket(HDTicket):
    """Allow the native reply workflow to update a ticket shared with its author."""

    def on_communication_update(self, communication):
        user = frappe.session.user
        shared_reply = (
            user not in ("Guest", "Administrator")
            and communication.get("sent_or_received") == "Received"
            and communication.get("sender") == user
            and communication.get("owner") == user
            and communication.get("reference_doctype") == "HD Ticket"
            and communication.get("reference_name") == self.name
            and frappe.db.exists(
                "DocShare", {"share_doctype": "HD Ticket", "share_name": self.name,
                             "user": user, "read": 1}
            )
            and frappe.has_permission("HD Ticket", "read", self.name)
        )
        if not shared_reply:
            return super().on_communication_update(communication)
        previous = self.flags.get("ignore_permissions")
        try:
            self.flags.ignore_permissions = True
            return super().on_communication_update(communication)
        finally:
            self.flags.ignore_permissions = previous
