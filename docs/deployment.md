# Pilot deployment

How to run the app for a pilot: one Linux host for the app, and a model server (Ollama) on a GPU machine. Access rules, roles
and what must be true before outside users come in are in [deployment-security.md](deployment-security.md); read both.

The stack is `deploy/docker-compose.prod.yml`, run from the repository root:

    docker compose -f deploy/docker-compose.prod.yml --env-file deploy/pilot.env <command>

Below, `dc` stands for that prefix (`alias dc='docker compose -f deploy/docker-compose.prod.yml --env-file deploy/pilot.env'`).
In PowerShell, define it as a function instead (an alias cannot carry arguments):

    function dc { docker compose -f deploy/docker-compose.prod.yml --env-file deploy/pilot.env @args }

**Windows hosts.** The pilot host is Linux. On Windows (Docker Desktop) the same steps work, with the PowerShell forms given
below, and are fit for a rehearsal, not for the pilot: the stack runs only while Docker Desktop does, and Docker Desktop runs only
while a user is signed in. Set Docker Desktop to start at sign-in. When it restarts, every service comes back by itself.

| Service | What it is | Reachable from |
|---|---|---|
| `proxy` | Caddy: HTTPS, HSTS, redirect from HTTP | the network, ports 80 and 443 (the only published ports) |
| `frontend` | nginx: the UI, and forwarding of the API prefixes to `app` (frontend/nginx.conf) | `proxy` |
| `app` | FastAPI; migrates the database on start | `frontend` |
| `worker` | reads documents off the queue; `WORKER_REPLICAS` copies | - |
| `postgres` | Postgres 17: everything, including the uploads | `app`, `worker` |
| `redis` | Redis 7: the job queue, append-only file on | `app`, `worker` |

Every service restarts on failure and has a health check (`dc ps` shows it). A worker is healthy when it is registered in Redis
and its heartbeat is recent (`python -m app.worker --healthcheck`). The Python packages come from `requirements-lock.txt`, the
set CI runs the tests on.

## Hardware

These are estimates for a pilot of a few hundred AWBs a day, not measurements; check them on the pilot's first week.

- **App host:** 4 vCPU, 8 GB RAM, 100 GB SSD, Linux with Docker Engine 24+ and the compose plugin. Tesseract and page
  preparation run on the workers' CPU: one worker per 2 vCPU is a reasonable start. The database grows by roughly the size
  of the page images kept for review (a few hundred KB to ~1 MB per page) plus the originals until each document finishes.
- **Model server:** an NVIDIA GPU machine running Ollama with `qwen3-vl:8b-instruct` and `glm-ocr` pulled, context length
  12288 (`OLLAMA_CONTEXT_LENGTH=12288`, the setting every reported number was measured with). It needs no public address: only
  the app host must reach it, and the port should be firewalled to that host. 16 GB system RAM, 20 GB disk for the models.

  | Model (Ollama tag) | Download / weights | GPU memory when loaded (estimate) |
  |---|---|---|
  | `qwen3-vl:8b-instruct` (Q4_K_M) | 6.2 GB | ~8-10 GB: weights, vision encoder, KV cache for 12288 tokens |
  | `glm-ocr` (bf16) | 2.7 GB | ~4-5 GB |

  Download sizes are from ollama.com; the loaded figures are estimates, not measurements: check with `ollama ps` on the
  pilot GPU and correct this table.

  **One model at a time** (`OLLAMA_MAX_LOADED_MODELS=1`): the minimum is a **12 GB** GPU (e.g. RTX 3060 12 GB, RTX 4070,
  T4 16 GB). Every page is read by both models, so Ollama unloads one and loads the other for each page: a few seconds per
  swap from a fast SSD, paid twice per page. Set `OLLAMA_NUM_PARALLEL=2` to match the engines' `concurrency`.
  **Both loaded** (the default when they fit): **16 GB or more** (T4, RTX 4080, A4000/L4 and up) removes the swaps and is
  the recommendation for the pilot. Do not run other GPU work on the same card: when memory runs out Ollama falls back to
  the CPU and a page takes minutes, which the engines' 120 s timeout turns into retries and then review.
- **Backups:** space for the dumps elsewhere than the app host's disk (see [Backup](#backup)).

## Environment variables

Set in `deploy/pilot.env` (copy `deploy/pilot.env.example`; the real file is git-ignored; `chmod 600` it).

| Variable | Required | Default | Meaning |
|---|---|---|---|
| `SITE_ADDRESS` | yes | | the name users and clients use, e.g. `awb.cargo.example.com` |
| `TLS_MODE` | | `acme` | `acme`: a Let's Encrypt certificate (public DNS for `SITE_ADDRESS`, port 80 reachable from the internet). `internal`: Caddy's own CA, for an internal name or address |
| `POSTGRES_PASSWORD` | yes | | the database password; long and random (`openssl rand -base64 32`; in PowerShell `$b = New-Object byte[] 32; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); [Convert]::ToBase64String($b)`). `/`, `+` and `=` in it are fine |
| `OLLAMA_URL` | yes | | the model server's OpenAI-compatible base URL, e.g. `http://gpu-host.internal:11434/v1` |
| `OLLAMA_TOKEN` | | empty | a bearer token, if a proxy in front of Ollama asks for one |
| `READER_MODE` | | `page_first` | `page_first` reads every page with the page engines; `template` uses only the template path |
| `READER_PAGE_ENGINES` | | `page_qwen3vl,page_glmocr` | which engines in `config/reader_engines.production.json` read pages |
| `READER_PAGE_HALVES` | | `0` | `1` adds a second read of the top and bottom half of each page. Off: on DEV it changed 2 of 264 fields, with 0 wrong at auto either way, for 2.1x the GPU time per page (docs/halves-benchmark.md) |
| `TEMPLATE_ASSIGN` | | `grow_digital` | how a matched template reads its boxes: `grow_digital` (on text-layer pages, the page's words are assigned to the boxes and a value that runs past its box is recovered; scans and photos read inside the box), `crop` (inside the box only, the behaviour before 2026-12-18), `grow` (every page; slower and worse on scans). Docs: template-extraction.md, template-ab-benchmark.md |
| `TEMPLATE_COMBINE` | | `1` | compare the page engines' values with the template's box text on a matched page |
| `TEMPLATE_BOX_ASSOCIATION` | | `1` | a value equal to its template box's text counts as under its field when the printed label is not found |
| `TEMPLATE_HINT_FALLBACK` | | `1` | a page that fails the template chosen at upload, and that the page engines cannot read, is identified again instead of refused (it stays marked "set aside"). A chosen template that does not exist is always refused (`unknown_type_hint`) |
| `TEXT_LAYER_FORMATTING` | | `0` | on text-layer pages, keep the printed characters when they differ from the engine's value in formatting only ([error-levers.md](error-levers.md)) |
| `SECOND_READER_FALLBACK` | | `0` | keep the second page engine's value when the first one's fails the field's own rule and the second one's passes; such a value always goes to review ([error-levers.md](error-levers.md)) |
| `CANDIDATE_SELECTOR` | | `off` | `off`, `shadow` (the choice goes to the read trace only) or `on`: keep another page engine's value when it alone is on the page, under the field's own heading and passes the field's rule, and the primary's is not; such a value always goes to review ([error-levers.md](error-levers.md#4-candidate-selector-v14-day-2)) |
| `CROP_REREAD` | | `off` | `off`, `shadow` (the reread goes to the read trace only; the extra read is still made) or `on`: when the page engines disagree on a field the matched template places reliably, or the primary's value is not on the page, the primary engine reads that field's cell once more; kept only where its value alone is supported, always for review ([error-levers.md](error-levers.md#5-targeted-crop-reread-v14-day-3)) |
| `LABEL_RULES` | | `0` | [Flight, carrier and typography rules](label-rules.md). Retains the description and single-code contract. |
| `EXPAND_GOODS_CELL` | | `0` | With LABEL_RULES enabled, ask for the entire goods cell and every HS code. Both fields require human review. |
| `BATCH_RETRY_INTERVALS` | | `30,120,600,1800` | seconds between attempts at a document; also how long a model-server outage is waited out (below) |
| `WORKER_REPLICAS` | | `2` | number of worker containers |
| `INTEGRATION_API_ENABLED` | | `1` | the client API under `/api/v1` ([integration-guide.md](integration-guide.md)) |
| `READER_PROFILE_DIR` | | `../data/reader_profiles` | host directory with reader profiles, mounted read-only; relative paths are from `deploy/` |
| `HTTP_PORT`, `HTTPS_PORT` | | `80`, `443` | host ports of the proxy |
| `IMAGE_TAG` | | `local` | tag of the built images; set it to the release you deploy, so a rollback can name the previous one |
| `TZ` | | `UTC` | time zone of the logs |

The session cookie is always `Secure` here; sign-in only works over HTTPS.

### When the model server is down

Before a document is read, the worker asks each page engine for its model list (`GET {OLLAMA_URL}/models`, 5 s timeout).

- **At least one answers:** the document is read normally.
- **None answers and a retry is left:** nothing is read or written. The document waits for its next attempt (`BATCH_RETRY_INTERVALS`), the client API shows it as `processing`, and the job log says `InferenceUnavailable`. With the defaults this waits out about 40 minutes of outage.
- **None answers on the last attempt:** the document is read without the page engines. Pages that match a template get Tesseract values capped at spot_check. Others are refused. Either way the AWB ends as `needs_review` (`review_state` in the client API), and **no field is auto**. A person can still review it. Re-uploading it once the server is back gives a fresh read.

An engine that fails in the middle of a page has the same effect: when either page engine is missing, nothing on that page is auto
(app/modules/eligibility.py). To check the model server from the app's side:

    dc exec app python scripts/check_inference.py      # exit 0: up, 1: no engine answers, 2: page mode off

### A rehearsal without a GPU

Any server that answers the OpenAI API at `OLLAMA_URL` will do: `GET /models` and `POST /chat/completions` returning the field
JSON. Running it as a container on the stack's network (`--network awb-pilot_default`, after the first `dc up`) lets
`OLLAMA_URL` name it, e.g. `http://fake-inference:11434/v1`. To see the outage handling without waiting 40 minutes, set
`BATCH_RETRY_INTERVALS=15,30,45` for the rehearsal, then put the default back.

## First-time setup

On the app host, with Docker and the compose plugin installed and this repository checked out at the release to deploy:

1. **Settings.** `cp deploy/pilot.env.example deploy/pilot.env`, fill it in, `chmod 600 deploy/pilot.env` (Windows:
   `icacls deploy\pilot.env /inheritance:r /grant:r "$($env:USERNAME):F"`). `deploy/pilot.env` is the only settings file
   the pilot reads; the `.env.example` at the repository root is for development. For `TLS_MODE=acme`, point the DNS name at
   the host and open ports 80 and 443. For `internal`, open 443 (and 80 for the redirect).
2. **Start.** `dc up -d --build --wait`. The first build takes several minutes. `app` runs the database migrations (`alembic upgrade head`) before it answers, and the workers wait for it.
3. **Templates.** `dc exec app python scripts/seed_templates.py --only air_waybill,air_waybill_routing,air_waybill_bkk`
   writes the checked-in AWB templates. Always give `--only`: without it the script also writes `bits_goa_id_card`, an ID
   card template the tests use, which a pilot must not have. A misspelt id stops it before anything is written. It writes a new version only for a template whose checked-in definition differs from its latest stored one, so running it again is harmless; an archived template stays archived.
4. **First admin.** `dc exec app python scripts/manage_access.py create-user <name> --role admin` asks for the password
   twice (it is not echoed). Run it in a terminal: without one (`dc exec -T`), the password is read from standard input instead. Further staff accounts are made the same way, with `--role operator` or `--role reviewer`.
5. **API key for the client system.** Run `dc exec app python scripts/manage_access.py create-key <client> --days 90`. The key is printed once: hand it over through the client's secret store, never by email or chat. The default scopes are `upload,documents:read,export`; revoke with `revoke-key <id>`, and list everything with `list`.
6. **Check.**
   - `dc ps`: every service is healthy.
   - `dc exec app python scripts/check_inference.py`: the engines are up.
   - `https://SITE_ADDRESS/` shows the sign-in page.
   - `curl https://SITE_ADDRESS/api/v1/awbs/x` without a key answers 401. With `TLS_MODE=internal`, until the root is
     installed (next section), add `--cacert pilot-root.crt`; curl on Windows also needs `--ssl-no-revoke`, because the
     internal CA publishes no revocation list.
7. **Backups.** Schedule them (next section) before the first real document arrives.

### HTTPS without a public name

With `TLS_MODE=internal`, Caddy issues the certificate from its own root CA, kept in the `caddy_data` volume. Every browser and
client system must trust that root once. Export it with:

    dc cp proxy:/data/caddy/pki/authorities/local/root.crt ./pilot-root.crt

Then install it in each client's trust store (Windows: `certutil -addstore -f Root pilot-root.crt` as administrator, or
double-click it and choose the Trusted Root store). A browser shows a certificate error until then. Back up `caddy_data`
(the backup script does), or the clients must trust a new root after a rebuild.

## Backup

    scripts/backup.sh [--out DIR] [--keep N]                                         # Linux / macOS
    powershell -ExecutionPolicy Bypass -File scripts\backup.ps1 [-Out DIR] [-Keep N]  # Windows (PowerShell 5.1 or 7)

The two scripts write the same files and `MANIFEST`, so either restore script reads either backup. Both take the compose
and env files from `COMPOSE_FILE` and `ENV_FILE` when set (defaults as above).

This runs against the live stack and writes `DIR/awb-pilot-<UTC time>/` (default `backups/` in the checkout, git-ignored;
give `--out` / `-Out` a directory on other storage):

- `idp_pipeline.dump`, from `pg_dump -Fc`, checked with `pg_restore --list`;
- `caddy_data.tar.gz`;
- `reader_profiles.tar.gz`;
- a `MANIFEST` with the commit, the migration revision and a sha256 per file.

`--keep N` then deletes all but the newest N backups in `DIR`.

**What is stored where.** There is no upload directory. An uploaded file waits in `batch_documents.payload` until its document is finished, and the page images kept for review are in `extraction_results`, so the database dump holds the uploads. Results, review decisions, the audit trail, users and API keys (as hashes) are in it too. The Redis queue is not backed up; a restore re-queues what was mid-read.

The dump contains personal data and password hashes. Keep `DIR` on encrypted storage readable by the operator only, and copy each backup off the host. A cron line for a nightly backup that keeps two weeks:

    15 2 * * * cd /srv/OCR_Reader && scripts/backup.sh --keep 14 >> /var/log/awb-backup.log 2>&1

On Windows, a Task Scheduler task does the same: program `powershell.exe`, arguments
`-NoProfile -ExecutionPolicy Bypass -File scripts\backup.ps1 -Out D:\awb-backups -Keep 14`, start in the repository folder.

## Restore

    scripts/restore.sh backups/awb-pilot-<time> [--with-certificates] [--with-profiles] [--yes]
    powershell -ExecutionPolicy Bypass -File scripts\restore.ps1 backups\awb-pilot-<time> [-WithCertificates] [-WithProfiles] [-Yes]

The stack must be running: on a new or wiped host, run `dc up -d --wait` first (first-time setup, steps 1 and 2: the same
`deploy/pilot.env`, so the same `POSTGRES_PASSWORD`). That start makes an empty database and a new internal root;
`--with-certificates` / `-WithCertificates` puts the old root back, so clients keep trusting it. Without a running stack the
script stops at "loading the database" with `no container found for service "postgres"`; it has stopped the API, workers and
UI by then, but changed no data.

The script runs these steps in order:

1. Checks the files against the `MANIFEST` and asks you to type `restore`.
2. Stops the API, workers and UI.
3. Drops and recreates the database, then loads the dump.
4. Marks documents that were being read or waiting for a retry at backup time as `queued`. The API re-queues them on start.
5. Restores the certificates and the profiles, if asked.
6. Starts the API, which migrates a backup from an older release up to the current code, then the rest.

Everything written after the backup is lost, so take a fresh backup first if there is any doubt.

**Tested** on 2026-12-16 with synthetic data only, on a throwaway copy of this stack (internal TLS, model server deliberately unreachable). The test ran in this order:

1. Submitted a synthetic AWB through the client API over HTTPS. It retried twice, then ended `needs_review` with no auto field.
2. Created an admin and an API key, then ran a backup.
3. Changed the state: submitted a second AWB, revoked the key, disabled the admin and deleted the profile file.
4. Restored with `--with-certificates --with-profiles`.

Afterwards the first AWB was back with the same state, and the second was gone (404). The key worked, the admin was active and the profile file was back. Every service was healthy and the UI answered over HTTPS.

The same test was repeated on 2026-12-16 with `backup.ps1` and `restore.ps1` (Windows PowerShell 5.1, Docker Desktop), with the same result: the post-backup AWB 404, the revoked key and disabled admin back, the profile file back, all services healthy. `restore.ps1` also restored a backup made earlier by `backup.sh`, and `sha256sum --check` accepted the `MANIFEST` written by `backup.ps1`, so backups move between the two. Repeat the test on the pilot host before go-live, and then every quarter.

**Dry run** on 2026-12-18, following this page from an empty Docker Desktop on Windows 11 (internal TLS, `SITE_ADDRESS=localhost`,
a fake model server, synthetic AWBs only): setup, sign-in over HTTPS, upload, review with one correction, export, and the client API
(submit, poll, `?final=true` refused until reviewed, then 200) all worked. With the model server stopped mid-batch, the AWBs being
read went to review at once and the queued ones retried 4 times; all four ended `needs_review` with every field unverified, none
auto. After `backup.ps1`, `dc down -v`, `dc up -d --wait` and `restore.ps1 -WithCertificates -WithProfiles`, every table count was
back, the old API key and admin password worked, the old root still validated, and the reviewed AWB's final result was identical.

## Upgrade

1. Read the release notes for new variables in `deploy/pilot.env.example`, and for migrations.
2. `scripts/backup.sh`. This backup is also the rollback.
3. `git fetch && git checkout <release>`, then set `IMAGE_TAG=<release>` in `deploy/pilot.env`.
4. `dc up -d --build --wait`. The API migrates the database before it answers. Workers on the old image finish their current document when stopped (SIGTERM; RQ finishes the job in hand, and the compose file allows up to 10 minutes) and are replaced.
5. `dc exec app python scripts/seed_templates.py --only air_waybill,air_waybill_routing,air_waybill_bkk`: it prints `wrote`
   for each template that changed in this release and `unchanged` for the rest.
6. Run the checks from step 6 of first-time setup.

**Rollback.** Migrations are not guaranteed to run backwards. To roll back:

1. Check out the previous release.
2. Set its `IMAGE_TAG`.
3. `dc up -d --build`.
4. `scripts/restore.sh` with the backup from step 2.

Anything received since the upgrade must then be re-submitted.

## Day to day

- **Logs:** `dc logs -f app worker`. Each container keeps 5 files of 20 MB. Expected on every page, and harmless: `vision
  reader off: no reader engine is configured (set READER_ENGINES_FILE, or VLM_READER_URL)`. It is about the optional crop reader,
  not the page engines; `check_inference.py` is what tells you the page engines are up.
- **More throughput:** raise `WORKER_REPLICAS` and run `dc up -d`. The model server is usually the limit, not the workers.
- **Retention:** `scripts/apply_retention.py`, once a retention period is approved ([deployment-security.md](deployment-security.md)).
- **Stop:** `dc down` keeps the data. `dc down -v` **deletes every volume**, the database included. Never run it on the pilot.
