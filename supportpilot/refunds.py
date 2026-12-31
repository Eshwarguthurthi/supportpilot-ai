"""Refund eligibility rules.

Pure functions only: no database, no network and no language model. The agent can
ask for a decision, but it cannot influence how the decision is made, and it never
supplies the amount.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum


class Reason(StrEnum):
    CHANGED_MIND = "changed_mind"
    DAMAGED = "damaged"
    DEFECTIVE = "defective"
    WRONG_ITEM = "wrong_item"


class Outcome(StrEnum):
    ELIGIBLE = "eligible"
    INELIGIBLE = "ineligible"
    ESCALATE = "escalate"  # allowed by policy, but over a limit the agent may not exceed


STORE_FAULT = {Reason.DAMAGED, Reason.DEFECTIVE, Reason.WRONG_ITEM}


@dataclass(frozen=True)
class RefundPolicy:
    """All money is in paise (1/100 rupee), so there is no floating-point rounding."""

    return_window_days: int = 30
    fault_window_days: int = 90
    max_refund: int = 25_000_00
    max_refunds_per_customer: int = 3
    customer_limit_days: int = 30
    max_daily_total: int = 100_000_00


POLICY = RefundPolicy()


@dataclass(frozen=True)
class Line:
    """One order line, with the order facts the rules need."""

    order_status: str
    delivered_at: datetime | None
    unit_price: int
    quantity: int
    category: str  # physical | gift_card | digital
    final_sale: bool


@dataclass(frozen=True)
class Usage:
    """Refunds already pending or paid. Pending ones count, so limits cannot be raced."""

    line_already_refunded: bool = False
    customer_refunds_in_period: int = 0
    store_total_today: int = 0


@dataclass(frozen=True)
class Decision:
    outcome: Outcome
    amount: int
    codes: tuple[str, ...]
    explanation: str


def money(paise: int) -> str:
    return f"₹{paise / 100:,.2f}"


def evaluate(
    line: Line, reason: Reason, now: datetime, usage: Usage, policy: RefundPolicy = POLICY
) -> Decision:
    amount = line.unit_price * line.quantity
    fault = reason in STORE_FAULT
    blocks: list[tuple[str, str]] = []

    if usage.line_already_refunded:
        blocks.append(("already_requested", "A refund for this item is already pending or paid."))

    if line.order_status != "delivered" or line.delivered_at is None:
        blocks.append(("not_delivered", "Refunds are only available once the order is delivered."))
    else:
        window = policy.fault_window_days if fault else policy.return_window_days
        if now - line.delivered_at > timedelta(days=window):
            blocks.append(
                ("window_expired", f"The {window}-day refund window for this reason has passed.")
            )

    if line.category in {"gift_card", "digital"}:
        blocks.append(("non_refundable_category", "Gift cards and digital items are non-refundable."))
    if line.final_sale and not fault:
        blocks.append(
            ("final_sale", "Final-sale items are refunded only if damaged, defective or wrong.")
        )

    if blocks:
        return Decision(
            Outcome.INELIGIBLE, 0, tuple(c for c, _ in blocks), " ".join(t for _, t in blocks)
        )

    limits: list[tuple[str, str]] = []
    if amount > policy.max_refund:
        limits.append(
            ("over_refund_limit", f"{money(amount)} is above the {money(policy.max_refund)} limit.")
        )
    if usage.customer_refunds_in_period >= policy.max_refunds_per_customer:
        limits.append(
            (
                "customer_limit",
                f"This account has reached {policy.max_refunds_per_customer} refunds in "
                f"{policy.customer_limit_days} days.",
            )
        )
    if usage.store_total_today + amount > policy.max_daily_total:
        limits.append(("daily_limit", "The store's automated refund limit for today is reached."))
    if limits:
        return Decision(
            Outcome.ESCALATE,
            amount,
            tuple(c for c, _ in limits),
            " ".join(t for _, t in limits) + " A support specialist must handle this one.",
        )

    return Decision(
        Outcome.ELIGIBLE, amount, ("eligible",), f"Eligible for a refund of {money(amount)}."
    )
