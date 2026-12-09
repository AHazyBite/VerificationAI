"""StediEligibility: primary source. Real-time eligibility check, JSON endpoint.

POST {base}/eligibility-check   (base = https://healthcare.us.stedi.com/2026-06-01)
Header: "Authorization: Key <api key>". A test-mode key only accepts Stedi's
published mock requests and is free.

Stedi holds a request for up to 120 seconds while it retries the payer, so
we wait that long and never cancel-and-resend (that duplicates payer traffic).
Retryable payer errors (AAA 42, 80) are retried by the jobs table with backoff.
"""
from __future__ import annotations

import httpx

from app.adapters.eligibility.base import EligibilityRequest, RawEligibilityResponse
from app.breakdown import SRC_STEDI

RETRYABLE_AAA = {"42", "80"}
# Follow-up actions that mean "the request is wrong", so retrying 42 is pointless.
NO_RETRY_ACTIONS = ("Please Correct and Resubmit", "Resubmission Not Allowed", "Do Not Resubmit")


def build_request_body(request: EligibilityRequest, provider_npi: str, provider_name: str) -> dict:
    subscriber: dict = {
        "memberId": request.member_id,
        "name": {"person": {"firstName": request.subscriber_first_name,
                            "lastName": request.subscriber_last_name}},
    }
    if request.subscriber_dob:
        subscriber["dateOfBirth"] = request.subscriber_dob
    services = [{"value": code, "system": "STC"} for code in request.service_type_codes]
    services += [{"value": code, "system": "CDT"} for code in request.cdt_codes]
    body: dict = {
        "payerId": request.payer_id,
        "provider": {"name": {"organization": provider_name}, "npi": provider_npi},
        "subscriber": subscriber,
        "encounter": {"services": services,
                      "dates": {"service": {"start": request.date_of_service.isoformat()}}},
        # Our run ID only. Never a patient identifier.
        "externalPatientId": f"run-{request.run_id}",
    }
    if request.dependent_first_name and request.dependent_last_name:
        dependent: dict = {"name": {"person": {"firstName": request.dependent_first_name,
                                               "lastName": request.dependent_last_name}}}
        if request.dependent_dob:
            dependent["dateOfBirth"] = request.dependent_dob
        body["dependent"] = dependent
    return body


class StediEligibility:
    source_name = SRC_STEDI

    def __init__(self, api_key: str, base_url: str, provider_npi: str, provider_name: str,
                 timeout_seconds: float = 120.0, transport: httpx.BaseTransport | None = None):
        self.provider_npi = provider_npi
        self.provider_name = provider_name
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Key {api_key}", "Content-Type": "application/json"},
            timeout=httpx.Timeout(timeout_seconds + 10, connect=10.0),
            transport=transport,
        )

    def check_eligibility(self, request: EligibilityRequest) -> RawEligibilityResponse:
        body = build_request_body(request, self.provider_npi, self.provider_name)
        try:
            resp = self._client.post("/eligibility-check", json=body)
        except httpx.TimeoutException:
            return RawEligibilityResponse(self.source_name, "timeout")
        except httpx.HTTPError:
            return RawEligibilityResponse(self.source_name, "error")
        try:
            payload = resp.json()
        except ValueError:
            return RawEligibilityResponse(self.source_name, "error", http_status=resp.status_code)
        if not isinstance(payload, dict):
            return RawEligibilityResponse(self.source_name, "error", http_status=resp.status_code)
        codes = [str(e.get("code")) for e in payload.get("errors") or [] if isinstance(e, dict)]
        if resp.status_code >= 400 or codes:
            return RawEligibilityResponse(self.source_name, "payer_error", payload,
                                          http_status=resp.status_code, error_codes=codes)
        return RawEligibilityResponse(self.source_name, "ok", payload, http_status=resp.status_code)


def is_retryable(response: RawEligibilityResponse) -> bool:
    if response.outcome == "timeout":
        return True
    if response.outcome != "payer_error" or not response.body:
        return False
    for err in response.body.get("errors") or []:
        if str(err.get("code")) in RETRYABLE_AAA and err.get("followupAction") not in NO_RETRY_ACTIONS:
            return True
    return False
