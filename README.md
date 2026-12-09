# Leesburg Verify

In-office dental insurance verification for Leesburg Bright Dental. It runs on a
server in the office, pulls the upcoming schedule from Open Dental, gathers
benefits from several sources, checks them against the scheduled procedures,
sends only the exceptions to a person, and writes approved results back to
Open Dental.

Single practice. Every tenant table carries `practice_id`; there is no billing,
signup or multi-tenant admin.

## Screenshots

All data shown is synthetic. There is no hosted demo; to try it yourself, see
[Quick start](#quick-start-demo-synthetic-data) and [DEMO.md](DEMO.md).

**Exceptions queue (home screen).** Only verifications that need a person, each with the reason.

![Exceptions queue](docs/screenshots/exceptions-queue.png)

**One verification.** Flags, the gap-fill task naming the exact missing fields, and the patient cost estimate.

![Verification with flags, gap-fill and estimate](docs/screenshots/verification-flags-gapfill-estimate.png)

**Write-back review.** Open Dental's current value beside the new value, its source and confidence, with a checkbox per field.

![Write-back diff](docs/screenshots/write-back-diff.png)

**Pre-authorization tracker, daily huddle sheet, metrics and payer scorecard.**

![Pre-auth tracker](docs/screenshots/preauth-tracker.png)
![Daily huddle sheet](docs/screenshots/huddle-sheet.png)
![Metrics and payer scorecard](docs/screenshots/metrics-scorecard.png)

## Rules this code holds to

1. No real patient data in development. Seed data, fixtures and tests are synthetic.
2. Nothing is written to Open Dental unless a person approved that verification, and only the fields they left checked.
3. No patient data in logs, error messages, stack traces or test snapshots. Logs carry record IDs and short codes only; a test scans the logs of a full pipeline run for every seeded name, date of birth and member ID.
4. Every outside system sits behind an interface with a mock. `docker compose up` runs the whole app with no credentials.
5. No automated sign-in to payer portals or vendor websites, Vyne Trellis included. Outside content enters only when staff paste text or upload a file.
6. Nothing is sent to patients. The tool produces screens, lists, PDFs and exports.
7. The tool never submits claims, appeals or pre-authorizations. It flags and tracks.
8. No paid service or dependency that receives patient data is added without the owner's say-so.
9. Postgres plus a Python worker. No Redis, broker or microservices.
10. No secrets, real data or `.env` files in git.

## Quick start (demo, synthetic data)

Needs Docker with Compose v2.24 or later.

```bash
docker compose up --build -d --wait
```

```bash
docker compose exec worker python -m app.cli run-nightly
```

Open https://localhost:8443. The certificate comes from Caddy's local
certificate authority, so the browser warns once. Sign-in details and a tour of
every feature are in [DEMO.md](DEMO.md).

## Architecture

```mermaid
flowchart LR
  subgraph Office LAN
    Staff[Staff browsers] -->|HTTPS only| Caddy
    subgraph Server [Office server - Docker]
      Caddy[Caddy proxy<br/>TLS, static app] --> API[FastAPI backend]
      API --> PG[(PostgreSQL 16<br/>data, jobs table, audit log)]
      Worker[Python worker<br/>scheduler + job runner] --> PG
      API --> Files[/Data volume<br/>PDFs and uploads/]
      Worker --> Files
    end
    OD[Open Dental<br/>API Service :30223]
  end
  API -->|PMS interface| OD
  Worker -->|PMS interface| OD
  API -->|Eligibility interface 270/271| Stedi[Stedi]
  Worker -->|Eligibility interface 270/271| Stedi
  Paste[Staff paste or upload<br/>Trellis, portal, PDF] --> API
  API -.->|Extractor interface, Phase 3,<br/>redacted text only| Claude[Claude API]
```

How one verification moves through the system:

```mermaid
flowchart TD
  A[Nightly job or Verify now] --> B{Plan cache fresh?<br/>payer ID + group}
  B -->|yes| C[Use cached plan-level fields]
  B -->|no or benefit year rolled| D
  C --> D[271 from Stedi<br/>fallback: 271 stored in Open Dental]
  D --> E[Normalize to one benefit breakdown<br/>every field keeps source, confidence, date]
  E --> F{All fields needed for the<br/>scheduled CDT codes present?}
  F -->|no| G[Gap-fill task: exact fields + payer<br/>staff paste or upload]
  G --> E
  F -->|yes or left Unknown| H[Rules: block / warn / info]
  H --> I{Clean?}
  I -->|yes| J[Ready to approve - bulk approve]
  I -->|no| K[Exceptions queue]
  J --> L[Approve]
  K --> L
  L --> M[PDF saved, checked fields written to Open Dental,<br/>InsVerify dates set, audit entry]
```

Missing values are shown as Unknown. Nothing is guessed.

### Layout

| Path | What |
|---|---|
| `backend/app/adapters/` | PMS, eligibility and extractor interfaces with their mocks and real adapters |
| `backend/app/services/` | Normalizer, X12 271 parser, waterfall, plan cache, estimates, reports, PDF, redactor |
| `backend/app/rules/` | Rule engine |
| `backend/app/worker/` | Jobs table worker and scheduler |
| `backend/app/api/` | HTTP API, role checks on every route |
| `backend/alembic/` | Migrations (run as the owner role) |
| `frontend/` | React, TypeScript, Vite, Tailwind |
| `deploy/` | Caddy, Postgres init, backup and restore scripts, secrets folder, outbound allowlist |
| `e2e/` | Playwright happy-path test |

## Adapters and their settings

Each adapter is chosen by an environment variable. Secrets come from files
(`*_FILE`), never from `.env`.

| Interface | Variable | Values | Notes |
|---|---|---|---|
| PMS | `PMS_ADAPTER` | `mock` (default), `csv`, `opendental` | `mock` is the 30 seeded patients. `csv` reads Open Dental exports from `CSV_IMPORT_DIR` (file layouts are in `backend/app/adapters/pms/csv_import.py`; mount the folder read-only into `backend` and `worker`). `opendental` uses the API Service. |
| | `OPENDENTAL_BASE_URL` | `http://<OD server>:30223/api/v1` | API Service mode on the LAN. |
| | `OPENDENTAL_KEYS_FILE` | file with `DeveloperKey/CustomerKey` | Sent as `Authorization: ODFHIR dev/cust`. |
| | `OD_WRITE_ENABLED` | `false` (default in production), `true` | Feature flag for write-back (Phase 4). With it off, approving saves the PDF and the approval only. Verified dates go to Open Dental's InsVerifies; there is no separate tracking list. |
| Eligibility | `ELIGIBILITY_ADAPTER` | `mock` (default), `stedi` | |
| | `STEDI_API_KEY_FILE` | file with the key | Test-mode key for the integration test, production key at go-live. |
| | `STEDI_BASE_URL` | `https://healthcare.us.stedi.com/2026-06-01` | |
| | `PROVIDER_NPI` | practice NPI | |
| | `ELIGIBILITY_FALLBACK` | `none` (default), `opendental_stored` | Reads the raw 271 Open Dental stored (Etrans / EtransMessageTexts) and parses it into the same shape. Phase 2: see "Open questions". |
| Extractor | `EXTRACTOR` | `mock` (default), `claude` | `claude` is a stub until Phase 3. Text is redacted (names, dates of birth, member and subscriber IDs, addresses, phones) before it would leave the server. |
| Timing | `PRIMARY_DAYS_MIN`, `PRIMARY_DAYS_MAX`, `NIGHTLY_HOUR`, `PLAN_CACHE_TTL_DAYS`, `RETENTION_DAYS`, `PREAUTH_REMINDER_DAYS`, `YEAREND_MIN_REMAINING`, `TIMEZONE` | 7, 10, 1, 90, 365, 7, 300, America/New_York | Most can also be changed by an admin under Admin > Settings. |

Service type codes: 35 is always sent. The category codes (23, 41, 25, 26, 24,
36, 39, 40, 38) are turned on per payer under Admin > Settings, because Stedi
advises one service type per request unless the payer is known to handle more.
Every raw response is stored word for word.

There is no Vyne Trellis adapter and there will not be one. DentalXChange is a stub.

## Command line

Run inside the stack with `docker compose exec worker python -m app.cli <command>`.

| Command | What it does |
|---|---|
| `run-nightly` | Primary verification for appointments 7 to 10 days out |
| `run-refresh` | Night-before refresh of patient-specific fields for tomorrow's appointments |
| `run-today` | Verify today's unverified appointments |
| `run-rollover` | Queue January re-verification for plans that renew January 1 |
| `purge` | Apply the retention period to raw responses and uploads |
| `verify-audit` | Check the audit log hash chain |
| `create-user <email> "<name>" <role>` | Add a user (asks for the password) |
| `worker [--once]` | The job runner and scheduler (the `worker` service runs this) |
| `migrate`, `seed`, `totp <email>` | Schema, synthetic data, and a demo sign-in code (development only) |

## Running the tests

Backend tests need PostgreSQL 16 because they exercise roles, triggers and
`SKIP LOCKED`. Point them at an empty database that has the `verify_owner` and
`verify_app` roles:

```bash
export TEST_OWNER_DATABASE_URL=postgresql+psycopg://verify_owner:dev_owner_password@127.0.0.1:5432/verify_test
export TEST_DATABASE_URL=postgresql+psycopg://verify_app:dev_app_password@127.0.0.1:5432/verify_test
cd backend && pip install -r requirements-dev.txt && python -m pytest tests -q -p no:logging
```

- The Stedi integration test sends Stedi's published mock dental requests. It runs when `STEDI_API_KEY` holds a test-mode key and is skipped otherwise.
- `make e2e` resets the demo stack and runs the Playwright happy path.
- `make security` runs pip-audit, npm audit, Trivy (images and config) and an OWASP ZAP baseline scan, and fails on any high-severity finding. pip-audit fails on any known vulnerability, since its sources carry no severity.

## Security summary

- Sign-in: argon2id password hashes, TOTP for every user (enrolled at first sign-in), lockout after 5 failures, 15-minute idle timeout on the server and in the browser.
- Sessions: server-side, cookies are `Secure`, `HttpOnly`, `SameSite=Strict`; every unsafe request needs the CSRF token.
- Roles: admin, coordinator, front desk. Checked on the server for every route; a test walks the route table and fails if a route has no role check.
- Member IDs, subscriber IDs and dates of birth are encrypted in the database with AES-256-GCM. The key is read from a root-only file. Social Security numbers are never stored.
- Audit log: every view, edit, approval, export, print, sign-in and failed sign-in. Append-only and hash-chained. The application's database role cannot UPDATE or DELETE it, and a trigger blocks every role.
- Raw payer responses and uploaded documents are purged after the retention period (default 365 days).
- Uploads: type checked from the content, size capped, stored outside the web root, served only through signed-in routes.
- Production mode refuses to start while any development secret is in place.

## Deploying on the office server

### 1. Harden the server

- Dedicated machine or VM, Ubuntu Server LTS, full-disk encryption (LUKS) with the passphrase held by the practice owner.
- Automatic security updates (`unattended-upgrades`), accurate clock (TOTP depends on it).
- SSH: keys only, no root login, reachable from the LAN only. No other services on the box.
- Docker: current release, only administrators in the `docker` group. No container mounts the Docker socket.
- Firewall: inbound 443 from the office LAN only; outbound limited to [deploy/OUTBOUND_ALLOWLIST.md](deploy/OUTBOUND_ALLOWLIST.md).
- Physical: locked room or cabinet, UPS.
- The stack itself: only the proxy publishes a port, bound to the LAN address, TLS only. Containers run as non-root users with read-only root filesystems, all capabilities dropped and `no-new-privileges`. Base images are pinned by digest. The database is on an internal Docker network with no route out.

### 2. Configure

```bash
cp .env.example .env
```

Edit `.env` (addresses and adapter choices; no secrets). Then create the secret
files listed in [deploy/secrets/README.md](deploy/secrets/README.md).

### 3. Start

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build --wait
```

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml run --rm migrate python -m app.cli create-user owner@example.com "Practice Admin" admin
```

The first admin enrolls an authenticator app at first sign-in, then adds the
other users under Admin > Users.

`/api/health` returns an empty 204 for monitoring. It reveals nothing.

### 4. Backup and restore

Backups are encrypted with [age](https://age-encryption.org) before they touch
the disk. Create the key pair once, on a different machine:

```bash
age-keygen -o backup-identity.txt
```

Keep `backup-identity.txt` offline (password manager and a printed copy in the
safe). Put only the public key (`age1...`) on the server, for example in
`/etc/leesburg-verify/backup.pub`.

Nightly, from root's crontab:

```bash
30 2 * * * cd /opt/leesburg-verify && AGE_RECIPIENT_FILE=/etc/leesburg-verify/backup.pub deploy/scripts/backup.sh
```

This writes `db-<time>.dump.age` (pg_dump) and `documents-<time>.tar.age`
(PDFs and uploads) to `/var/backups/leesburg-verify` and deletes files older
than 35 days. Copy that folder off the server every night to encrypted storage
covered by a BAA, or to an encrypted external drive that is rotated off site.

Three things are needed to recover: the backup files, the age private key, and
`deploy/secrets/field_key`. Without the field key the encrypted member IDs and
dates of birth cannot be read. Store it with the age key, not with the backups.

**Restore test (do this monthly and before go-live):**

1. Bring the age private key to the server for the test only.
2. Restore into a scratch database. This never touches live data:

   ```bash
   AGE_IDENTITY_FILE=/root/backup-identity.txt deploy/scripts/restore.sh /var/backups/leesburg-verify/db-<time>.dump.age /var/backups/leesburg-verify/documents-<time>.tar.age
   ```

3. Check that the printed counts of patients, verification runs and audit entries match what you expect, and that the documents archive lists entries.
4. Drop the scratch database and remove the private key from the server:

   ```bash
   docker compose -f docker-compose.yml -f docker-compose.prod.yml exec db psql -U verify_owner -d postgres -c 'DROP DATABASE verify_restore_test'
   ```

5. Write the date and result in the practice's HIPAA log.

**Real restore after a failure:** rebuild the server, put the secrets back
(including the original `field_key`), start only the database
(`... up -d db`), run `restore.sh` with `TARGET_DB=verify CONFIRM_OVERWRITE=yes`,
then start the rest. Run `verify-audit` afterwards.

## Go-live checklist

- [ ] BAA signed with Stedi.
- [ ] BAA signed with anyone who stores the off-site backups.
- [ ] (Phase 3 only) BAA signed with Anthropic on a HIPAA-ready organization before `EXTRACTOR=claude` is ever set.
- [ ] Open Dental API access approved; developer and customer keys issued; API Service running on the Open Dental server and reachable from this server on port 30223.
- [ ] Open Dental API permissions limited to what the adapter uses (Appointments, Patients, PatPlans, InsSubs, InsPlans, Carriers, Benefits, CovCats, ProcedureLogs, InsVerifies, and Etrans/EtransMessageTexts if the fallback is used).
- [ ] Stedi production key in `deploy/secrets/stedi_api_key`; the practice NPI in `.env`; the practice enrolled with each payer where Stedi requires it.
- [ ] Stedi integration test passes with the test-mode key.
- [ ] Server hardened as above; outbound allowlist applied; `make security` passes on the build that is deployed.
- [ ] All secret files created, root-only; `field_key` and the age private key stored offline in two places.
- [ ] Backup cron running; one restore test completed and logged.
- [ ] Each staff member has their own account and has enrolled an authenticator app. No shared sign-ins.
- [ ] `OD_WRITE_ENABLED=false` to start.
- [ ] **Parallel run for two weeks:** staff verify by hand as they do today while the tool runs alongside. Compare every difference. Tune per-payer service type codes and note which payers need gap-fill.
- [ ] After the parallel run, the owner decides whether to turn on `OD_WRITE_ENABLED`. Write-back still happens only on approval, field by field.
- [ ] Staff trained: Unknown means unknown; estimates are not guarantees; nothing here contacts patients or submits anything to payers.

## Phases

Phase 1 (this build) is complete end to end on mocks. Later phases exist only
as interfaces, stubs and flags:

| Phase | What | State |
|---|---|---|
| 2 | Live Open Dental reads and Stedi production; stored-271 fallback | Adapters written and tested against mock transports; not yet run against a live system |
| 3 | Claude extractor for pastes and PDFs | Stub behind `EXTRACTOR=claude`; redactor is built and tested. Needs approval and a BAA first (paid service that receives patient data) |
| 4 | Write-back to the live Open Dental | Built behind `OD_WRITE_ENABLED`; exercised against the mock only |
| 5 to 9 (claims, denials and other roadmap items) | | Tables exist (`claims`, `claim_procedures`, `denials`), filled from the mock only. No features |

## Open questions found in the vendor documentation

- **271s stored in Open Dental.** The API documents `GET /etranss` and `GET /etransmessagetexts/{id}`, but its examples only show ERA (835) rows. Whether 271 responses fetched through ClaimConnect are returned there has to be checked against the practice's own Open Dental in Phase 2. Until then `ELIGIBILITY_FALLBACK` stays `none`.
- **Stedi service type codes.** Stedi's mock dental payers answer service type 35 only, and Stedi recommends one service type per request. The extra category codes are therefore a per-payer setting, off by default.
- **Pre-authorization indicator.** The field name in Stedi's JSON was not confirmed from the documentation; the normalizer accepts either spelling it could find. Confirm with a real response during the parallel run.
