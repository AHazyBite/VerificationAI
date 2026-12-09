"""OpenDentalStoredEligibility: second source and cross-check (Phase 2).

Reads 271 responses Open Dental already received through ClaimConnect:
  GET /etranss?PatNum=...            -> rows with Etype and EtransMessageTextNum
  GET /etransmessagetexts/{num}      -> {"MessageText": "<raw X12>"}

What Open Dental's API docs confirm: both endpoints exist and MessageText is
the raw X12 envelope. What they do NOT confirm: that eligibility responses
are returned by GET /etranss (the docs only show Etype "ERA_835").
TODO(phase2): confirm on the office server that benefit responses come back
(expected Etype "BenefitResponse", possibly linked via AckEtransNum from a
"BenefitInquiry" row) before enabling ELIGIBILITY_FALLBACK=opendental_stored.
Until then this adapter also accepts any row whose text contains ST*271.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import httpx

from app.adapters.eligibility.base import EligibilityRequest, RawEligibilityResponse
from app.breakdown import SRC_OD271
from app.services.x12_271 import X12ParseError, parse_271

ELIGIBILITY_ETYPES = {"BenefitResponse", "BenefitInquiry", "TextReport"}


class OpenDentalStoredEligibility:
    source_name = SRC_OD271

    def __init__(self, base_url: str, developer_key: str, customer_key: str,
                 max_age_days: int = 30, transport: httpx.BaseTransport | None = None):
        self.max_age_days = max_age_days
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"ODFHIR {developer_key}/{customer_key}",
                     "Content-Type": "application/json"},
            timeout=60.0, transport=transport,
        )

    def check_eligibility(self, request: EligibilityRequest) -> RawEligibilityResponse:
        if not request.pms_patient_id:
            return RawEligibilityResponse(self.source_name, "error")
        try:
            resp = self._client.get("/etranss", params={"PatNum": request.pms_patient_id})
            resp.raise_for_status()
            rows = resp.json()
        except (httpx.HTTPError, ValueError):
            return RawEligibilityResponse(self.source_name, "error")

        cutoff = datetime.now() - timedelta(days=self.max_age_days)
        candidates = []
        for row in rows if isinstance(rows, list) else []:
            if not row.get("EtransMessageTextNum"):
                continue
            try:
                when = datetime.fromisoformat(str(row.get("DateTimeTrans")))
            except ValueError:
                continue
            if when >= cutoff:
                candidates.append((row.get("Etype") in ELIGIBILITY_ETYPES, when, row))
        candidates.sort(key=lambda c: (c[0], c[1]), reverse=True)

        for _, _, row in candidates[:6]:
            try:
                msg = self._client.get(f"/etransmessagetexts/{row['EtransMessageTextNum']}")
                msg.raise_for_status()
                text = msg.json().get("MessageText", "")
            except (httpx.HTTPError, ValueError):
                continue
            if "ST*271" not in text.replace(" ", ""):
                continue
            try:
                body = parse_271(text)
            except X12ParseError:
                continue
            codes = [e["code"] for e in body.get("errors", [])]
            return RawEligibilityResponse(self.source_name, "payer_error" if codes else "ok",
                                          body=body, raw_text=text, http_status=200, error_codes=codes)
        return RawEligibilityResponse(self.source_name, "error")
