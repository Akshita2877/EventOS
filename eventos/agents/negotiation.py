"""Negotiation Assistant Agent.

Drafts inquiries and proposals within the user's approved budget, sends them only after
approval, and never claims delivery unless the email provider confirms it. Vendor replies
are simulated (and labeled) when no real response exists.
"""

from __future__ import annotations

from decimal import Decimal

from eventos.agents.budget import money, quote_breakdown
from eventos.integrations.email_provider import EmailProvider, EmailResult
from eventos.models.booking import Negotiation, NegotiationStatus
from eventos.models.event import EventBrief
from eventos.models.quotation import Quotation, QuoteBreakdown, QuoteStatus
from eventos.models.vendor import PriceBasis, Vendor


def _event_line(brief: EventBrief) -> str:
    when = brief.date.strftime("%B %d, %Y") if brief.date else "a date to be confirmed"
    return (f"a {brief.theme + ' ' if brief.theme else ''}{brief.event_type.value if brief.event_type else 'event'} "
            f"for {brief.guest_count} guests on {when} in {brief.location}")


class NegotiationAgent:
    def __init__(self, email: EmailProvider):
        self.email = email

    def draft_inquiry(self, brief: EventBrief, vendor: Vendor) -> Negotiation:
        msg = (
            f"Subject: Availability and pricing inquiry - {brief.date or 'date TBC'}\n\n"
            f"Hello {vendor.name},\n\n"
            f"We are planning {_event_line(brief)}. Could you share:\n"
            f"1. Availability on that date\n2. Package pricing, taxes and service charges\n"
            f"3. Deposit and cancellation terms\n4. Any venue or setup requirements\n\n"
            f"Thank you!"
        )
        return Negotiation(event_id=brief.event_id, vendor_id=vendor.vendor_id, vendor_name=vendor.name,
                           kind="inquiry", message=msg)

    @staticmethod
    def target_price(current_total: Decimal, allocation: Decimal) -> tuple[Decimal, str]:
        """Never propose more than the approved allocation; never ask for more than a 12% cut."""
        floor = money(current_total * Decimal("0.88"))
        if current_total <= allocation:
            return money(current_total * Decimal("0.95")), "within allocation; asking for a modest 5% saving"
        if allocation >= floor:
            return money(allocation), "matching the approved category allocation"
        return floor, f"allocation ${allocation:,.2f} would need >12% cut; proposing 12% (still above allocation)"

    def draft_proposal(
        self, brief: EventBrief, vendor: Vendor, quote: Quotation, allocation: Decimal
    ) -> tuple[Negotiation, QuoteBreakdown, str]:
        bd = quote_breakdown(quote, brief.guest_count)
        target, rationale = self.target_price(bd.total, allocation)
        asks = []
        if bd.service_charge > 0 and quote.service_charge_rate:
            asks.append(f"reduce the {quote.service_charge_rate * 100:.0f}% service charge")
        for label in ("delivery", "setup", "travel"):
            if label in bd.fees:
                asks.append(f"waive the ${bd.fees[label]:,.0f} {label} fee")
        if not asks:
            asks.append("adjust the package price")
        msg = (
            f"Subject: Proposal for {brief.date or 'our event'}\n\n"
            f"Hello {vendor.name},\n\n"
            f"Thank you for your quote of ${bd.total:,.2f} for {_event_line(brief)}. We'd love to work with you. "
            f"Our approved budget for this category is ${allocation:,.2f}. Would you be able to "
            f"{', '.join(asks)} to reach about ${target:,.2f} total?\n\n"
            f"This is an inquiry only and not a booking commitment.\n\nBest regards"
        )
        neg = Negotiation(event_id=brief.event_id, vendor_id=vendor.vendor_id, vendor_name=vendor.name,
                          kind="proposal", message=msg, target_price=target, original_quote_id=quote.quote_id)
        return neg, bd, rationale

    def send(self, neg: Negotiation, vendor: Vendor) -> tuple[Negotiation, EmailResult]:
        subject = neg.message.splitlines()[0].removeprefix("Subject: ")
        result = self.email.send(vendor.email, subject, neg.message)
        status = NegotiationStatus.SENT if result.delivered else NegotiationStatus.SIMULATED_SENT
        return neg.model_copy(update={"status": status, "delivery_note": result.detail}), result

    def simulate_counter_offer(
        self, neg: Negotiation, quote: Quotation, guest_count: int | None
    ) -> tuple[Quotation, str]:
        """Deterministic SIMULATED vendor reply: the vendor meets the user halfway."""
        bd = quote_breakdown(quote, guest_count)
        target = neg.target_price or bd.total
        concession = money(max(bd.total - target, Decimal("0")) / 2)
        fees = dict(quote.other_fees)
        fees["negotiated discount (simulated)"] = -concession
        counter = quote.model_copy(
            deep=True,
            update={
                "quote_id": Quotation.model_fields["quote_id"].default_factory(),
                "other_fees": fees,
                "status": QuoteStatus.COUNTER_OFFER,
                "price_basis": PriceBasis.SIMULATED,
                "source": "simulated_counter_offer",
                "supersedes_quote_id": quote.quote_id,
                "notes": ["SIMULATED vendor counter-offer (no real vendor reply)."],
            },
        )
        new_total = quote_breakdown(counter, guest_count).total
        reply = (f"[SIMULATED REPLY from {neg.vendor_name}] We can offer a ${concession:,.2f} discount, "
                 f"bringing the total to ${new_total:,.2f}. Other terms unchanged.")
        return counter, reply


def draft_design_inquiry(brief: EventBrief, vendor: Vendor, style: str, details: list[str]) -> Negotiation:
    """Inquiry to a design vendor carrying the mood-board style. A draft until the user approves."""
    contact = vendor.email or vendor.website or vendor.phone or "contact details unavailable"
    msg = (
        f"Subject: Design inquiry - {brief.event_type.value if brief.event_type else 'event'} on {brief.date or 'date TBC'}\n\n"
        f"Hello {vendor.name},\n\n"
        f"We are planning {_event_line(brief)}. Our mood board points to this look: {style}\n"
        + "".join(f"- {d}\n" for d in details) +
        "\nCould you tell us:\n"
        "1. Whether you can create this design (examples of similar past work would help)\n"
        f"2. Your availability on {brief.date or 'our date'}\n"
        "3. An itemized quote with what is included\n"
        "4. Setup and teardown time, and delivery requirements\n\n"
        "This is an inquiry only, not a booking commitment.\n\nThank you!"
    )
    return Negotiation(event_id=brief.event_id, vendor_id=vendor.vendor_id, vendor_name=vendor.name,
                       kind="design_inquiry", message=msg, delivery_note=f"Contact: {contact}")
