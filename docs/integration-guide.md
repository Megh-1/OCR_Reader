# Integration guide: the v1 AWB API

For a client system that submits AWBs and takes back the structured JSON. The routes are off unless the server runs with
`INTEGRATION_API_ENABLED=1`, and they must not be opened to a client until auth, HTTPS and audit are in place
(docs/deployment-security.md).

## Authentication

Send `Authorization: Bearer <api key>` on every call. A key belongs to one client and needs these scopes:

| route | scope |
|---|---|
| `POST /api/v1/awbs` | `upload` |
| `GET /api/v1/awbs/{awb_id}` | `documents:read` |
| `GET /api/v1/awbs/{awb_id}/result` | `export` |

A client sees only the AWBs it submitted. Any other id returns 404 `not_found`, whether or not it exists.

## Submit: `POST /api/v1/awbs`

Multipart form: `file` (PDF or image, required), `type_hint` (optional; narrows template matching) and `read_all_pages`
(optional, default false; reads every page even when the server sets attachment pages aside, `PAGE_ROUTING=skip_attachments`).
Returns 202 with `awb_id`, `status` (`processing`), `status_url` and `result_url`.

Send an `Idempotency-Key` header (1 to 255 printable characters) so that a retry cannot create a second AWB. The key is
scoped to your client:

* the same key with the same file, type_hint and read_all_pages returns the original `awb_id` with 200 and queues nothing new;
* the same key with a different file, type_hint or read_all_pages returns 409 `idempotency_key_reused`;
* without a key, every call creates a new AWB.

A 503 `queue_unavailable` that carries an `awb_id` means the AWB was registered but not yet queued: retry with the same
key, and it will be queued then.

## Status: `GET /api/v1/awbs/{awb_id}`

Poll this until `status` is no longer `processing`.

| `status` | meaning |
|---|---|
| `processing` | queued or being read |
| `failed` | reading failed; `error` says why |
| `awaiting_review` | read; some values are still held for a person to check |
| `completed` | read; nothing is held |

### `review_state`: has a person checked the result?

`review_state` is null while the AWB is `processing` or `failed`. Once it has been read, it takes one of three values,
and `status` follows from it:

| `review_state` | `status` | meaning |
|---|---|---|
| `needs_review` | `awaiting_review` | At least one field is held (approval tier `spot_check` or `review`) and no person has settled it yet. Also used when a page could not be placed on a known layout, or when no field was read at all. |
| `reviewed` | `completed` | Nothing is held, and a person settled at least one field: confirmed or corrected it on the Review screen, or accepted it in a group accept. Fields that were never held stay as they were approved, automatically. |
| `auto_complete` | `completed` | Every field was approved automatically. No person was needed and none looked. |

These states come from each field's approval tier and who verified it, the same rule the result JSON uses for each
field's own `status` (`auto`, `confirmed`, `accepted`, `unverified`). They report the approval decision; they do not
change it.

`review` gives the counts: `fields`, `settled`, `awaiting_review` and `unrecognised_pages`.

## Result: `GET /api/v1/awbs/{awb_id}/result`

The structured JSON, in the same strict schema as the batch export. The `X-AWB-Status` header carries `status`.

* While `awaiting_review`, a held field is emitted with `value: null` and the machine read beside it as `suggested`.
  Never treat `suggested` as a settled value.
* `?final=true` returns the result only when `review_state` is `reviewed` or `auto_complete`, and 409 `review_pending`
  otherwise. Use it when your system must act on settled values only. The JSON is identical with or without it.
* 409 `not_ready` while `processing`; 422 `processing_failed` if reading failed.

## Errors

Every error body is `{"detail": {"reason_code": ..., "message": ...}}`, sometimes with extra keys such as `awb_id`,
`status` or `review_state`.

| HTTP | `reason_code` | when |
|---|---|---|
| 404 | `not_found` | unknown id, or another client's AWB |
| 409 | `not_ready` | result requested while processing |
| 409 | `review_pending` | `final=true` while a value is still held |
| 409 | `idempotency_key_reused` | same key, different file, type_hint or read_all_pages |
| 422 | `processing_failed` | reading failed |
| 422 | `invalid_idempotency_key` | key empty, too long or not printable |
| 503 | `queue_unavailable` | queue down; retry, with the same key if you sent one |
