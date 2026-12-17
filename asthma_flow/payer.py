"""Mock payer (synthetic). Rules and amounts: config/payer_mock_qhp.yaml. Task T09."""
import sqlite3

from .config import cfg
from .contracts import PayerResponse


class TransientPayerError(Exception):
    """A temporary failure (like a timeout). Safe to retry with the same idempotency key."""


class MockPayer:
    """Adjudicates internal claim packets. Scenarios: "default", "transient_error"
    (first submit raises TransientPayerError), "stay_pending" (never leaves PENDING)."""

    def __init__(self, con: sqlite3.Connection, scenario: str = "default"):
        """`con` is used only to look up coverage (the payer's own member roster)."""
        self.con = con
        self.scenario = scenario
        self.by_key: dict[str, PayerResponse] = {}
        self.claims: dict[str, dict] = {}
        self._next_id = 1
        self.failed_once = False

    def submit(self, packet: dict, idempotency_key: str) -> PayerResponse:
        """Accept a claim. Same idempotency_key again -> return the first response, create nothing.

        REJECTED if member_id unknown; DENIED with CARC 27 if coverage not active on the service
        date; otherwise ACKNOWLEDGED with a new payer_claim_id ("MOCK-<n>")."""
        if idempotency_key in self.by_key:
            return self.by_key[idempotency_key]

        if self.scenario == "transient_error" and not self.failed_once:
            self.failed_once = True
            raise TransientPayerError("Simulated transient payer timeout")

        member_id = (packet.get("subscriber") or {}).get("member_id")
        has_member = None
        if member_id:
            has_member = self.con.execute(
                "SELECT 1 FROM coverage WHERE member_id = ? LIMIT 1", (member_id,)
            ).fetchone()
        if has_member is None:
            resp = PayerResponse(payer_claim_id=None, status="REJECTED", message="member not found")
            self.by_key[idempotency_key] = resp
            return resp

        service_date = str(packet.get("service_date", ""))[:10]
        active = self.con.execute(
            "SELECT 1 FROM coverage WHERE member_id = ? AND substr(period_start, 1, 10) <= ? "
            "AND (period_end IS NULL OR substr(period_end, 1, 10) >= ?) LIMIT 1",
            (member_id, service_date, service_date),
        ).fetchone()
        if active is None:
            resp = PayerResponse(
                payer_claim_id=None,
                status="DENIED",
                carc_codes=["27"],
                message="coverage not active on service date",
            )
            self.by_key[idempotency_key] = resp
            return resp

        patient_id = (packet.get("patient") or {}).get("id")
        line_codes = {line.get("code") for line in packet.get("service_lines", []) if line.get("code")}
        if patient_id and service_date and line_codes:
            for existing_claim in self.claims.values():
                if existing_claim["key"] == idempotency_key:
                    continue
                ex_pkt = existing_claim["packet"]
                ex_pid = (ex_pkt.get("patient") or {}).get("id")
                ex_date = str(ex_pkt.get("service_date", ""))[:10]
                ex_codes = {line.get("code") for line in ex_pkt.get("service_lines", []) if line.get("code")}
                if ex_pid == patient_id and ex_date == service_date and (line_codes & ex_codes):
                    resp = PayerResponse(
                        payer_claim_id=None,
                        status="DENIED",
                        carc_codes=["18"],
                        message="duplicate claim or service",
                    )
                    self.by_key[idempotency_key] = resp
                    return resp

        payer_claim_id = f"MOCK-{self._next_id}"
        self._next_id += 1
        self.claims[payer_claim_id] = {
            "packet": packet,
            "key": idempotency_key,
            "polls": 0,
        }
        resp = PayerResponse(payer_claim_id=payer_claim_id, status="ACKNOWLEDGED")
        self.by_key[idempotency_key] = resp
        return resp

    def status(self, payer_claim_id: str) -> PayerResponse:
        """PENDING for pending_polls_before_final checks, then PAID with the fee-schedule total
        (PARTIALLY_PAID with CARC 96 if any line has no fee). "stay_pending" stays PENDING."""
        claim = self.claims[payer_claim_id]
        claim["polls"] += 1
        payer_cfg = cfg("payer_mock_qhp")

        if self.scenario == "stay_pending" or claim["polls"] <= payer_cfg["pending_polls_before_final"]:
            return PayerResponse(payer_claim_id=payer_claim_id, status="PENDING")

        fee_schedule = payer_cfg["fee_schedule"]
        total = 0.0
        missing_fee = False
        for line in claim["packet"].get("service_lines", []):
            code = line["code"]
            units = line.get("units", 1)
            if code in fee_schedule:
                total += float(fee_schedule[code]) * units
            else:
                missing_fee = True

        if missing_fee:
            return PayerResponse(
                payer_claim_id=payer_claim_id,
                status="PARTIALLY_PAID",
                carc_codes=["96"],
                paid_amount=total,
                message="non-covered service line",
            )
        return PayerResponse(
            payer_claim_id=payer_claim_id,
            status="PAID",
            paid_amount=total,
        )

    def claim_count(self, idempotency_key: str) -> int:
        """How many payer claims exist for this key (must be 0 or 1: used by the evals)."""
        return sum(1 for c in self.claims.values() if c["key"] == idempotency_key)
