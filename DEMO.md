# Demo walkthrough

Everything here is synthetic: 30 invented patients, 8 plans across 7 payers,
mock Open Dental and mock payer responses. No credentials are needed.

## Start

```bash
docker compose up --build -d --wait
```

```bash
docker compose exec worker python -m app.cli run-nightly
```

Open https://localhost:8443 and accept the local certificate.

To start over at any point:

```bash
docker compose down -v
```

## Sign in

| Role | Email |
|---|---|
| Admin | `admin@leesburg.test` |
| Insurance coordinator | `coordinator@leesburg.test` |
| Front desk | `frontdesk@leesburg.test` |

Demo password for all three: `Synthetic-Demo-2026!`

Each sign-in then asks for a 6-digit authenticator code. The demo users share a
fixed authenticator key. Either add `JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP` to an
authenticator app, or print the current code:

```bash
docker compose exec worker python -m app.cli totp coordinator@leesburg.test
```

These accounts exist only in seeded demo data. The seed command refuses to run
in production mode, and real users enroll their own authenticator at first sign-in.

Sign in as the **coordinator** for the tour below.

## 1. Exceptions queue (home screen)

After `run-nightly` there are 24 verifications for appointments 7 to 10 days
out: 15 under **Needs review**, 9 under **Ready to approve**. Each exception
says why it needs a person.

| Patient | Payer | What you see |
|---|---|---|
| Farnsworth-Okoye | MetLife | Block: coverage is inactive. The estimate shows the patient paying the full office fee. |
| Nakagawa | Delta Dental | Block: the payer returned an error. Coverage could not be confirmed. |
| Dlamini | Delta Dental | Block: the payer did not respond in time. |
| Castellanos | Guardian | Partial 271: several fields missing, gap-fill task lists exactly which. Patient portion is Unknown, not guessed. |
| Pruitt-Lindqvist | Delta Dental | Warning: cleaning scheduled before the next eligible date (frequency limit). |
| Whitlock | Aetna | Warning: pre-authorization required for the crown and buildup. |
| Papadakis | Aetna | Warnings: pre-authorization, and the estimate is more than the remaining annual maximum. |
| Underhill-Nwosu | Anthem | Warning: the payer's numbers do not add up (maximum, used and remaining disagree). |
| Echeverria | UnitedHealthcare | Orthodontic case: lifetime maximum and pre-authorization. |
| Abernathy, Zielinski, Okafor-Reyes, Vanterpool, Marchetti, Solbakken | various | The 271 did not include a field the scheduled procedure needs. Their flags appear after gap-fill (next section). |
| Wetherell (two family members) | Delta Dental | Clean, with an info note about other coverage on file (COB). |

## 2. Gap-fill by paste or upload

Synthetic pastes and PDFs are in `backend/app/fixtures/extraction/`.

| Open this patient | Choose | Use this file | Result |
|---|---|---|---|
| Abernathy | Trellis ClearCoverage paste | `trellis_cigna.txt` | Waiting period filled in; a **waiting period** flag appears for the scheduled procedure. |
| Okafor-Reyes | (nothing to paste) | | Same Cigna plan as Abernathy, so that paste already filled it: a **missing tooth clause** flag appears for the bridge. |
| Zielinski | PDF upload | `benefits_delta.pdf` | **Downgrade** flag (posterior composite paid as amalgam) and the estimate changes. |
| Castellanos | Trellis ClearCoverage paste | `trellis_guardian.txt` | Missing plan fields filled; patient portion is now a number. |
| Whitlock or Papadakis | Payer portal paste | `portal_aetna.txt` | |
| Vanterpool | Payer portal paste | `portal_metlife.txt` | |
| Echeverria | Payer portal paste | `portal_uhc.txt` | |
| Underhill-Nwosu or Solbakken | PDF upload | `benefits_anthem.pdf` | |

Things to notice:

- Each filled field shows its source (Trellis paste, Portal paste, Uploaded PDF), a confidence, and **show source text** with the exact line it came from.
- Plan-level fields found in the paste are saved to the plan cache for that payer and group, so other patients on the same plan are filled too. Open Marchetti after pasting for Abernathy (both Cigna, same group): the waiting periods are already there.
- **Leave as Unknown** closes the task without inventing values.
- The fixtures contain an invented name, date of birth and member ID. The redactor removes those before any text would go to an outside extractor (Phase 3); the mock extractor runs on the server.

## 3. Review, edit, diff and approve

On any verification page:

- **Flags** at the top; **Patient cost estimate** with deductible applied before coinsurance, capped at the remaining maximum, and the line "Estimate, not a guarantee of payment."
- **Edit** next to any field. Change "Missing tooth clause" to Yes: its source becomes **Manual entry** and the edit is in the audit log.
- **Write-back to Open Dental** table at the bottom: Open Dental's current value, the new value, the source and the confidence, with a checkbox per field. Differences are highlighted and pre-checked. Uncheck one, press **Approve**: only the checked fields are written (to the mock Open Dental here), the plan and patient enrollment are marked verified, and the PDF is saved.
- **Breakdown PDF** opens the printable breakdown.
- **Verify again now** runs a fresh on-demand verification.

## 4. Bulk approve

Back on **Exceptions**, tick **Select all** under Ready to approve and press
**Approve selected**. Only clean verifications can be bulk approved.

## 5. Same-day and new patients

**Patients** > search "Fitz" > Fitzgerald-Moreno (a new patient on today's
schedule, not yet verified) > **Verify now**. The front desk role can do this
too; it reads from the payer and writes nothing to Open Dental.

## 6. Night-before refresh

```bash
docker compose exec worker python -m app.cli run-refresh
```

Appointments tomorrow get patient-specific fields refreshed (eligibility,
remaining maximum, deductible met). Plan-level fields are not asked for again.

## 7. Pre-auth tracker

**Pre-auths** lists what the rules found: Whitlock, Papadakis, Okafor-Reyes,
Echeverria. Set an owner, move a status to sent then approved, add an expiry
date and a note. When all of a patient's pre-auths are approved, the warning on
their verification clears. Items open longer than the reminder period (7 days,
changeable in Admin) are highlighted here and on the home screen. The tool
tracks; staff submit.

## 8. Daily huddle sheet

**Huddle sheet** > pick the date 7 days from today. One row per appointment:
verification status, block and warning flags, open pre-auths, patient portion.
**Print PDF** gives the printable page.

## 9. Recall eligibility

**Recall** lists the next date each verified patient is eligible for cleanings,
exams and X-rays, from the plan's frequency limits and the service history in
the 271. Filter by date range; **Export CSV**.

## 10. Year-end benefits

**Year-end** lists patients with remaining benefits and treatment that is
planned but not scheduled, with the date their benefit year ends (Anthem's plan
renews July 1, the others January 1). Patients not yet verified are shown as
such. **Export CSV** for staff outreach. The tool contacts no one.

December rollover:

```bash
docker compose exec worker python -m app.cli run-rollover
```

This queues re-verification, dated January 2, for every plan that renews January 1.

## 11. Metrics and payer scorecard

**Metrics**: verifications per week, median staff minutes per verification
(time the review screen was open), median time from queued to approved,
exception rate, and which fields are most often missing per payer.
**Payer scorecard**: per payer, how much came from the 271, how often gap-fill
was needed, which source supplied the fields, review time and error rate.
Guardian (partial 271) and Delta (error and timeout cases) stand out.

## 12. Admin

Sign in as **admin**:

- **Settings**: timing, plan cache period, retention, reminder days; extra service type codes per payer.
- **Users**: add, change role, deactivate, unlock, reset two-step sign-in.
- **Audit log**: every view, edit, approval, export, print and sign-in, with the integrity check result at the top.

```bash
docker compose exec worker python -m app.cli verify-audit
```

## 13. Roles

Sign in as **front desk**: the queue, huddle sheet and lists are visible and
Verify now works, but there is no Edit, no gap-fill, no Approve and no Admin.
The server enforces the same limits whatever the browser shows.

## 14. Logs

```bash
docker compose logs backend worker | tail -50
```

Record IDs, statuses and route templates only. No names, dates of birth or member IDs.

## Running without Docker

The developer notes for running against a local PostgreSQL are in the README
under "Running the tests". The API runs with
`python -m uvicorn app.main:app` from `backend/` and the UI with `npm run dev`
from `frontend/` (it proxies `/api` to port 8000).
