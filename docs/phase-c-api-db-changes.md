# Phase C: what changes for anyone sharing the API or the database

Branch `phase-c-pilot-readiness`. Read before merging it or running it against a database the Phase B benchmark also uses.

## Database

| Migration | Change |
|---|---|
| 0011 | new tables `users`, `sessions`, `api_keys`; nullable `owner` column on `batches` and `extraction_results` |
| 0012 | new table `audit_events`, with a trigger that refuses UPDATE and DELETE |

**Do not point the frozen benchmark branch at a database this branch has migrated.** Its Alembic history stops at 0010, so its
`alembic upgrade head` fails on the unknown revision. Give it its own database (`DATABASE_URL`).

Rows written before 0011 have no owner: staff see them, integration keys do not.

## API

* Every route needs a signed-in person or an API key (`Authorization: Bearer ...`), except `GET /health` and
  `POST /auth/login`. 401 without one, 403 when the role or scope does not allow it, 404 for another client's document.
* A session's state-changing requests must send `X-CSRF-Token` (returned by login and `GET /auth/me`).
* New routes: `/auth/login`, `/auth/logout`, `/auth/me`, `/audit`, `/health`. `/docs` and `/openapi.json` exist only with
  authentication off.
* A new route needs a rule in `app/modules/auth.py` (it is refused otherwise), and a new prefix needs both proxy entries.
* Field results gained `field_associated` and `association`. Spot-check `why` can be `needs_second_reader` or `unconfirmed`;
  `unconfirmed` values are never accepted in bulk. The strict export's shape is unchanged.

## Scripts and benchmarks

* `run_eval_real.py`, `export_batch_json.py`, `evaluate_gold.py`, `evaluate_batch.py` take an API key from `IDP_API_KEY`.
* `run_final_test.py` and `bench_vlm_input.py` start their own API on 127.0.0.1 and set `AUTH_DISABLED=1` for it. Nothing else
  in either was changed; `run_final_test.py` was not run.
* **The approval rules changed** (docs/approval-policy.md), so "% auto" from this branch is not comparable with the benchmark
  branch's. Extraction, prompts and engines are unchanged, so "fields right" should be.

## Deployment

* Make the first account with `scripts/manage_access.py create-user <name> --role admin`, or nobody can sign in.
* docker-compose now publishes Postgres, Redis and the API on 127.0.0.1 only (`DB_BIND` widens the first two).
* See docs/deployment-security.md.
