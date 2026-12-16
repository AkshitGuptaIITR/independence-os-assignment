"""Mock payer (synthetic). Rules and amounts: config/payer_mock_qhp.yaml. Task T09."""
import sqlite3

from .contracts import PayerResponse


class TransientPayerError(Exception):
    """A temporary failure (like a timeout). Safe to retry with the same idempotency key."""


class MockPayer:
    """Adjudicates internal claim packets. Scenarios: "default", "transient_error"
    (first submit raises TransientPayerError), "stay_pending" (never leaves PENDING)."""

    def __init__(self, con: sqlite3.Connection, scenario: str = "default"):
        """`con` is used only to look up coverage (the payer's own member roster)."""
        raise NotImplementedError("T09")

    def submit(self, packet: dict, idempotency_key: str) -> PayerResponse:
        """Accept a claim. Same idempotency_key again -> return the first response, create nothing.

        REJECTED if member_id unknown; DENIED with CARC 27 if coverage not active on the service
        date; otherwise ACKNOWLEDGED with a new payer_claim_id ("MOCK-<n>")."""
        raise NotImplementedError("T09")

    def status(self, payer_claim_id: str) -> PayerResponse:
        """PENDING for pending_polls_before_final checks, then PAID with the fee-schedule total
        (PARTIALLY_PAID with CARC 96 if any line has no fee). "stay_pending" stays PENDING."""
        raise NotImplementedError("T09")

    def claim_count(self, idempotency_key: str) -> int:
        """How many payer claims exist for this key (must be 0 or 1: used by the evals)."""
        raise NotImplementedError("T09")
