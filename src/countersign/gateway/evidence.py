"""Builds a dispute evidence draft: a local file for a human to check, complete and submit.

The facts and the list of gaps come from code. Only the argument is written by the model.
"""

import os
from pathlib import Path

from countersign.domain.models import Charge, Dispute
from countersign.orders import Order

# What an issuer usually expects and Countersign has no source for.
_ALWAYS_MISSING = {
    "product_not_received": ("Proof of delivery to the customer's own address",),
    "fraudulent": (
        "Proof that the cardholder made the purchase, such as address and security code checks",
        "Earlier undisputed payments from the same customer and device",
    ),
    "duplicate": ("Records showing that the two payments were for different things",),
    "subscription_canceled": ("The cancellation policy, and proof the customer accepted it",),
    "product_unacceptable": (
        "A description or photos of the product as sold",
        "The refund policy, and proof the customer accepted it",
    ),
    "credit_not_processed": ("The refund policy, and proof the customer accepted it",),
}


def find_gaps(dispute: Dispute, order: Order | None) -> list[str]:
    gaps: list[str] = []
    if order is None:
        gaps.append("The order record: none was found for this charge")
    else:
        for value, name in (
            (order.shipped_at, "Shipping date"),
            (order.carrier, "Carrier"),
            (order.tracking_number, "Tracking number"),
            (order.delivered_at, "Delivery date"),
            (order.messages, "Messages with the customer"),
        ):
            if not value:
                gaps.append(name)
    other = ("Documents that answer this dispute reason",)
    return [*gaps, *_ALWAYS_MISSING.get(dispute.reason, other)]


def write_draft(
    path: Path,
    ticket_id: str,
    dispute: Dispute,
    charge: Charge,
    order: Order | None,
    argument: str,
    *,
    tainted: bool,
) -> None:
    """Create the file, readable only by this user. Never overwrites a human's edits."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    text = _render(ticket_id, dispute, charge, order, argument, tainted=tainted)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        file.write(text)


def _render(
    ticket_id: str,
    dispute: Dispute,
    charge: Charge,
    order: Order | None,
    argument: str,
    *,
    tainted: bool,
) -> str:
    due = dispute.evidence_due_by
    lines = [
        f"# Evidence draft for {dispute.id}",
        "",
        "**DRAFT. Not submitted.** Countersign can't submit evidence. Check everything, fill the "
        "gaps, then submit it yourself in Stripe. This file may contain personal data.",
        "",
    ]
    if tainted:
        lines += ["**Warning:** text on this ticket looked like instructions to the agent.", ""]
    if dispute.evidence_submitted:
        lines += ["**Warning:** evidence was already submitted for this dispute.", ""]
    lines += [
        "## Facts",
        "",
        f"- Ticket: {ticket_id}",
        f"- Dispute: {dispute.reason}, {dispute.status}, {dispute.amount}",
        f"- Respond by: {due.isoformat() if due else 'unknown'}",
        f"- Charge: {charge.id}, {charge.amount}, {charge.created.isoformat()}",
        f"- Already refunded: {charge.refunded}",
    ]
    if order:
        shipped, delivered = order.shipped_at, order.delivered_at
        lines += [
            f"- Order: {order.order_id}",
            f"- Shipped: {shipped.isoformat() if shipped else 'unknown'}",
            f"- Carrier and tracking: {order.carrier or 'unknown'}, "
            f"{order.tracking_number or 'unknown'}",
            f"- Delivered: {delivered.isoformat() if delivered else 'unknown'}",
        ]
    lines += ["", "## Gaps to fill", "", *(f"- [ ] {gap}" for gap in find_gaps(dispute, order))]
    lines += ["", "## Argument", "", "Written by an AI model. Check every statement.", ""]
    lines += _quote(argument)
    for message in order.messages if order else ():
        lines += ["", f"## Message from {message.sender}, {message.at.isoformat()}", ""]
        lines += _quote(message.text)
    return "\n".join(lines) + "\n"


def _quote(text: str) -> list[str]:
    """Quoted, so that outside text can't pass for a heading or a fact."""
    return [f"> {line}" for line in text.splitlines()]
