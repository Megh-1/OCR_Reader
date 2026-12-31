# Day 8: local production drill

Date: 2026-12-31. Code: integration candidate `2aa29f3` (main plus every reviewed open PR), `deploy/docker-compose.prod.yml` as it stands
there. Host: a Windows laptop with Docker Desktop, standing in for the pilot host. Documents: 6 synthetic AWB pages (3 scans, 3 phone
photos) from the staging set; no real document was uploaded, though the backup included the local reader-profile folder. The numbers
describe the operations, not accuracy.

Env: a throwaway file with a random database password, `SITE_ADDRESS=localhost`, `TLS_MODE=internal`, ports 8080/8443, and `OLLAMA_URL`
pointing to a name that does not resolve, so every page engine was down for the whole drill. **`BATCH_RETRY_INTERVALS=5,10`**, much shorter
than the pilot default (`30,120,600,1800`), so that engine-down documents finish in minutes; the timings below depend on it. The operator's
`deploy/pilot.env` was not used or read.

## Results

| Check | Result |
|---|---|
| Build and start (`up -d --build --wait`) | 84 s with most image layers already cached (not a cold build), all 7 containers healthy (2 workers) |
| Published ports | only the proxy (8080, 8443); Postgres 5432, Redis 6379 and the API 8000 are closed on the host |
| HTTPS | 200 on 8443 with Caddy's internal CA; HTTP 308 to HTTPS; HSTS, X-Frame-Options and X-Content-Type-Options present |
| Egress from the worker | **reachable** (a request to a public site succeeds); see "Open points" |
| Both page engines unreachable (6 docs) | 6/6 completed in 96 s, 0 failed: each document used its two short retries, then was read without the engines and marked `engines_down` for both. With the default intervals the same wait is about 42 minutes per document |
| One worker stopped from the host (`docker kill`) at 20 s | 6/6 completed, 0 failed, in **930 s** instead of about 90 s. The killed container stays down: Docker does not restart a container stopped by hand. The document it held was recovered by RQ's abandoned-job cleanup on the surviving worker (it runs at worker maintenance, about every 10 minutes), then retried |
| The one non-PID-1 Python process in a worker killed (`kill -9`) at 15 s | 6/6 completed, 0 failed, in **490 s**. Which process it was (RQ's per-job work-horse or its scheduler) was not recorded, so this is not evidence of how an out-of-memory kill behaves; repeat it on the pilot host, checking the worker log for "Work-horse terminated unexpectedly" |
| SIGTERM sent inside a worker container to its main process | warm shutdown, exit 0, restarted by the `unless-stopped` policy, batch unaffected: 6/6 in 92 s. (`docker stop` is different: it counts as a manual stop and is not restarted; a host reboot was not drilled) |
| Backup (`scripts/backup.sh`) | 6 s, 13 MB for 2 batches / 12 documents (database, certificates, reader profiles, MANIFEST) |
| Total loss and restore | `down -v` (every volume gone), fresh empty stack up in 60 s with cached images, `scripts/restore.sh --with-certificates --yes` 39 s: **103 s from empty volumes to serving** |
| After restore | row counts identical (batches, documents, results, audit events, API keys, templates); HTTPS 200 (checked without verifying the certificate, so the restored CA was not confirmed); an API key made before the backup still works; a new batch completes 6/6 in 86 s |

## What this means for the pilot

* Recovery from a lost host takes minutes once a machine with Docker, the images (or time to build them), `deploy/pilot.env` and the
  backup are in hand. `pilot.env` is **not** in the backup: keep a copy with the operator's secrets. This drill held 13 MB; a pilot
  database grows with documents, and restore time with it. The data-loss window is the backup interval. Schedule `backup.sh --keep N`
  at least daily and copy the folder off the host. Restoring a backup taken while documents were queued or in flight was not drilled.
* A worker dying mid-document delayed that document by several minutes in every case here; none was lost. That holds only while the
  document has attempts left: see open point 2.
* With **both** engines down, documents were read without them and none can be auto-approved. With only one engine down and a matched
  template, the template read can act as the second reader and auto stays possible (`app/modules/page_tiers.py`); the drill did not
  record tier counts, so it does not test that case. `docs/deployment.md` states the both-down case more broadly than the code does.

## Open points

1. **Outbound traffic is not restricted.** The containers sit on Compose's default network, which reaches the internet. Workers must reach
   the model server, and the proxy must reach Let's Encrypt in `TLS_MODE=acme` (no fixed addresses), so a Compose `internal` network
   alone cannot do it. If the customer requires that no document can leave for an external AI service, the operator needs a host
   egress policy written and tested by whoever runs the host: it must keep established connections and traffic between containers
   working, allow the model server's address, and handle ACME (or use `TLS_MODE=internal`). Moving Postgres and Redis to an
   `internal: true` network is a sound, small Compose change, but it does not stop the app or workers, which hold the documents.
2. **A document can be left `processing` forever (code bug).** If a worker dies during a document's *last* attempt, RQ fails the job, but
   the database row is only set to `failed` by the job's own error handler (`app/modules/batch.py`), which never ran; the start-up sweep
   (`requeue_stranded`) only re-queues rows still `queued`. The batch then never finishes. Needs a fix before the pilot: a sweep that
   fails or re-queues `processing` rows whose job is no longer live.
3. **A worker stopped by hand stays stopped** until `docker compose up -d`. A stopped container reports no health status; check with
   `docker compose ps -a`, and put that in the runbook.
4. **Not drilled here:** full disk, a container memory limit, host reboot, a cold image build, and certificate trust after restore. All
   belong on the real pilot host, together with pinned image digests and model weights.
