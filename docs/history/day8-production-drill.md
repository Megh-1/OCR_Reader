# Day 8: local production drill

Date: 2026-12-31. Code: integration candidate `2aa29f3` (main plus every reviewed open PR), `deploy/docker-compose.prod.yml` as it stands
there. Host: a Windows laptop with Docker Desktop, standing in for the pilot host. Documents: 6 synthetic AWB pages (3 scans, 3 phone
photos) from the staging set. No real document was used; the numbers below describe the operations, not accuracy. Env: a throwaway file
with a random database password, `SITE_ADDRESS=localhost`, `TLS_MODE=internal`, ports 8080/8443, and `OLLAMA_URL` pointing to a name that
does not resolve, so every page engine is down for the whole drill. The operator's `deploy/pilot.env` was not used or read.

## Results

| Check | Result |
|---|---|
| Cold build and start (`up -d --build --wait`) | 84 s, all 7 containers healthy (2 workers) |
| Published ports | only the proxy (8080, 8443); Postgres 5432, Redis 6379 and the API 8000 are closed on the host |
| HTTPS | 200 on 8443 with Caddy's internal CA; HTTP 308 to HTTPS; HSTS, X-Frame-Options and X-Content-Type-Options present |
| Egress from the worker | **reachable** (a request to a public site succeeds); see "Open points" |
| Page engines unreachable (6 docs) | 6/6 completed in 96 s, 0 failed; every document retried, then read without the engines and marked `engines_down`, so none can be auto-approved |
| Worker stopped from the host (`docker kill`) at 20 s | 6/6 completed, 0 failed, but in **930 s** instead of about 90 s; the killed container stays down (Docker never restarts a container that was stopped by hand) and the document it held waited for the job to be declared lost |
| Worker's read process killed (`kill -9` on the RQ work-horse, what the kernel OOM killer does) | 6/6 completed, 0 failed, in **490 s** instead of about 90 s |
| Worker sent SIGTERM (what `docker stop` and a host shutdown do) | warm shutdown, restarted by the `unless-stopped` policy, batch unaffected: 6/6 in 92 s |
| Backup (`scripts/backup.sh`) | 6 s, 13 MB for 2 batches / 12 documents (database, certificates, reader profiles, MANIFEST) |
| Total loss and restore | `down -v` (every volume gone), fresh empty stack up in 60 s, `scripts/restore.sh --with-certificates --yes` 39 s: **103 s from empty host to serving** |
| After restore | row counts identical (batches, documents, results, audit events, API keys, templates); HTTPS 200 with the restored certificates; an API key made before the backup still works; a new batch completes 6/6 in 86 s |

## What this means for the pilot

* Recovery time from a lost host, once a machine with Docker and the backup is in hand, is under two minutes plus the image build (84 s
  here). The data-loss window is the backup interval: anything after the last `backup.sh` run is gone, and documents that were in Redis
  when it ran come back as `queued` and are read again. Schedule `backup.sh --keep N` at least daily and copy the folder off the host.
* A crash inside a worker loses no document, but the document in flight waits several minutes before it is read again. With 50-document
  batches this delays one document, not the batch. It is within the job timeout (`BATCH_JOB_TIMEOUT=600`) and does not need a change
  for the pilot; say it in the runbook so nobody restarts things while it waits.
* The model server being down never fails a document and never lets one through to auto: the reader falls back and everything goes to
  review. This is the behaviour the approval policy asks for.

## Open points (decisions for the operator)

1. **Outbound traffic is not restricted.** The containers sit on Compose's default network, which can reach the internet. The workers
   must reach the model server (`OLLAMA_URL`), and the proxy must reach Let's Encrypt in `TLS_MODE=acme`, so a Compose `internal` network
   alone cannot do it. If the customer requires that no document can leave for an external AI service, enforce it on the host: allow the
   Docker subnets to reach only the model server's address (and the ACME endpoints if used), deny the rest (`DOCKER-USER` chain on Linux).
   Postgres and Redis need no outbound access at all and could move to an `internal: true` network; that is a small Compose change worth
   making before the pilot.
2. **A worker stopped by hand stays stopped.** `docker kill` or `docker stop` on one worker leaves the stack with fewer workers until
   someone runs `docker compose up -d`. The health check reports it; the runbook should say to look.
3. **Not drilled here:** a full disk and a container memory limit (Docker Desktop shares one VM disk, so filling it would take the drill
   host down with it). Both belong on the real pilot host, together with the pinned image digests and model weights.
