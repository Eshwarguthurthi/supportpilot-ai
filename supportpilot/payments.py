"""Paying approved refunds.

Approval and payment are separate steps. The approval is saved first, then the provider is
called, then the result is saved. If anything fails in between, the refund stays approved and
unpaid, and staff can retry. Retrying is safe because the refund ID is the idempotency key:
a provider must treat a repeated key as the same refund.
"""

from typing import Protocol

from .store import Store


class PaymentGateway(Protocol):
    async def refund(self, *, idempotency_key: str, order_id: str, amount: int) -> str:
        """Refund `amount` paise and return the provider's reference. Raise if it fails."""
        ...


class SimulatedGateway:
    """Moves no money. Replace with your payment provider's client."""

    async def refund(self, *, idempotency_key: str, order_id: str, amount: int) -> str:
        return f"SIM-{idempotency_key}"


async def pay(store: Store, gateway: PaymentGateway, refund_id: str) -> dict:
    refund = store.get_refund(refund_id)
    try:
        reference = await gateway.refund(
            idempotency_key=refund_id, order_id=refund["order_id"], amount=refund["amount"])
    except Exception as e:  # any provider failure leaves the refund ready to retry
        return store.record_payment(refund_id, None, error=type(e).__name__)
    return store.record_payment(refund_id, reference)


async def decide_and_pay(
    store: Store, gateway: PaymentGateway, refund_id: str, approve: bool, reviewer: str, note: str
) -> dict:
    refund = store.decide_refund(refund_id, approve, reviewer, note)
    return await pay(store, gateway, refund_id) if refund["status"] == "approved" else refund
