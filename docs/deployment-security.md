# Deployment security

What must be true before anyone outside the team uses the app, and how to set it. Nothing here has been run against a real
pilot server yet.

## Accounts and access

Sign-in is on by default. `AUTH_DISABLED=1` opens every endpoint and is for tests and a private local API only.

    docker compose exec app python scripts/manage_access.py create-user <name> --role admin     # asks for the password
    docker compose exec app python scripts/manage_access.py create-key <client> --days 90       # printed once

| Role | May |
|---|---|
| admin | everything, including deletion, templates and the audit trail |
| operator | upload, read, export, look at the review queue |
| reviewer | read, export, review and correct |
| integration key | upload, read, export, and only the documents uploaded with that client's keys |

Staff see every document. Keeping two customers' documents apart from each other's **staff** is not built: run one stack per
customer, or add tenancy first.

Sessions end after 60 idle minutes or 12 hours. Five wrong passwords lock an account for 15 minutes. There is no per-address
rate limit: add one at the HTTPS proxy.

## HTTPS

The containers speak plain HTTP. Terminate TLS in front of the `frontend` service and publish nothing else. The session cookie
is marked `Secure`, so signing in from another machine fails over plain HTTP by design.

A minimal proxy on the host, in front of `FRONTEND_PORT=8080` (bind the frontend to 127.0.0.1 once the proxy is in place):

    server {
        listen 443 ssl;
        server_name awb.example.com;
        ssl_certificate     /etc/ssl/awb/fullchain.pem;
        ssl_certificate_key /etc/ssl/awb/privkey.pem;
        ssl_protocols TLSv1.2 TLSv1.3;
        add_header Strict-Transport-Security "max-age=31536000" always;
        client_max_body_size 800m;
        location / {
            proxy_pass http://127.0.0.1:8080;
            proxy_set_header Host $host;
            proxy_set_header X-Forwarded-Proto https;
            proxy_read_timeout 300s;
        }
    }
    server { listen 80; server_name awb.example.com; return 301 https://$host$request_uri; }

The link to the GPU reader carries page images. Keep it inside an SSH tunnel or TLS, with `VLM_READER_TOKEN` set.

## Secrets

* Keep them in `.env` (git-ignored) or the server's secret store, never in a tracked file or an image.
* Set `POSTGRES_PASSWORD` before the database volume is first created. On an existing volume also run
  `ALTER USER idp PASSWORD '...'`, or the app will not connect. The `idp` default is for a laptop only.
* API keys: one per integration, with an expiry (`--days`). Only their hash is stored. Revoke with `revoke-key`.
* Scripts that call a running API read the key from `IDP_API_KEY`.
* Keep the source repository private, and run `scripts/audit_sensitive.py` before sharing it.

## Upload limits

| Limit | Value | Where |
|---|---|---|
| one file | 15 MB | `MAX_UPLOAD_BYTES` in app/config.py |
| pages in a document | 20 | `MAX_PAGES` |
| files in a batch | 50 | `BATCH_MAX_DOCUMENTS` |
| one request | 800 MB | `client_max_body_size` in frontend/nginx.conf |

Requests with no credentials are refused before the body is read. A signed-in caller's oversized file is still received before
it is rejected, so the proxy limit is the one that protects the disk. Only PDF and image types are accepted, judged by content.

## Database and queue

* Postgres, Redis and the API port are published on 127.0.0.1 only. Redis has no password: never publish it wider.
* Turn on disk encryption for the volume and for wherever dumps are written. The app does not encrypt columns.
* The application connects as the table owner. For a pilot, a separate role without `ALTER` on `audit_events` would stop the
  app itself from switching off the append-only trigger; the retention run would then need the owner's login.
* The audit table holds corrected values: it is as confidential as the documents.

## Backups

No backup job ships with the app. To take one:

    docker compose exec postgres pg_dump -U idp -Fc -f /tmp/idp.dump idp_pipeline
    docker compose cp postgres:/tmp/idp.dump backups/idp-<date>.dump
    docker compose exec postgres rm /tmp/idp.dump

A dump contains every document. Encrypt it before it leaves the machine, and test a restore (`pg_restore`) before relying on it.

## Retention

No period has been approved, so nothing is deleted. To set one, copy `config/retention.example.json` to
`config/retention.json`, fill in days per category, and record who approved it and when.

    python scripts/apply_retention.py --policy config/retention.json            # counts only
    python scripts/apply_retention.py --policy config/retention.json --apply    # deletes, and records that it did

| Category | What goes |
|---|---|
| uploads | the uploaded file, if a finished document still holds it (it is normally dropped as soon as it is processed) |
| page_originals | each page as ingested |
| page_images | the page shown on the Review screen (the screen then has no image for that result) |
| ocr_evidence | the page's words and each value's source text |
| records | results, their review entries and labels, and batches (file names included). Also removes what field trust was built on |
| audit | audit events older than the period |
| backups | dump files directly inside `backups_dir` |

Not covered, and the policy's owner has to deal with them: exports people have downloaded, files written by the evaluation
scripts, `data/`, application logs, copies of backups elsewhere, and dead row versions in Postgres until `VACUUM` (and older
WAL). Run it from cron only after the policy is approved.
