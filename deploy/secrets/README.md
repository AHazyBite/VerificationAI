# Secrets

Everything in this folder except this file is ignored by git. Create each file
on the office server as root, then lock the folder down:

```bash
sudo chown -R root:root deploy/secrets && sudo chmod 700 deploy/secrets && sudo chmod 400 deploy/secrets/*
```

| File | Contents | How to create |
|---|---|---|
| `owner_db_password` | Password of the database owner role (migrations only) | `openssl rand -base64 36 \| tr -d '/+=\n' > owner_db_password` |
| `app_db_password` | Password of the application role | same command |
| `owner_database_url` | `postgresql+psycopg://verify_owner:<owner_db_password>@db:5432/verify` | type it, using the password above |
| `database_url` | `postgresql+psycopg://verify_app:<app_db_password>@db:5432/verify` | type it, using the password above |
| `session_secret` | Signs session tokens | `openssl rand -hex 48 > session_secret` |
| `field_key` | AES-256-GCM key for member IDs, subscriber IDs and dates of birth (64 hex characters) | `openssl rand -hex 32 > field_key` |
| `stedi_api_key` | Stedi production API key | from the Stedi dashboard, after the BAA is signed |
| `opendental_keys` | `DeveloperKey/CustomerKey` on one line | from Open Dental, after API access is approved |
| `tls_cert.pem`, `tls_key.pem` | Certificate and key for `SITE_HOST` | only if `TLS_CONFIG` is not `internal`; otherwise create empty files |

Rules:

- `field_key` cannot be changed later without re-encrypting the data. Keep a
  copy offline (printed or in a password manager), separate from the backups.
  A backup is useless without it.
- The backup key pair (`age`) is separate; see the README section on backup and restore.
- Never put any of these values in `.env`, in a ticket, in chat or in git.
