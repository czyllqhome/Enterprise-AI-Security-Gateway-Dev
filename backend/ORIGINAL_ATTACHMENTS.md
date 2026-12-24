# Original attachment review and forwarding

The gateway scans internal extraction/visual representations for security and privacy, then sends approved original bytes alongside the user's text. Review output is never appended to the business prompt.

## Services

Upload creates a durable database job in the same transaction as the file identity. The API runs the worker when `FILE_REVIEW_WORKER_MODE=embedded`. For a standalone worker use the external worker mode and the separate command below.

On a database managed by the existing Alembic revision chain, apply migrations before starting the services:

```powershell
uv run alembic upgrade head
uv run uvicorn app.main:app --host 127.0.0.1 --port 8002
```

In a separate terminal, from backend:

```powershell
uv run python -m app.workers.document_worker
```

For an existing database created only by `create_all`, verify its schema and migration history before baselining Alembic; do not blindly stamp a revision or run the initial create-table migration over existing tables.

Each worker processes one file at a time. PostgreSQL row locking permits multiple independent workers; model hardware capacity should determine worker count. Workers renew a 90-second lease every 15 seconds. Expired jobs can be recovered, and stale workers cannot publish approval. Failures retry with backoff up to three attempts. Successful visual, business, and privacy review units are persisted as policy/hash-bound checkpoints, so bounded retries do not repeat completed model calls. Production PostgreSQL concurrency/load testing remains required before rollout.

## Configuration

- `FILE_REVIEW_VISION_MODEL`: explicitly configured local vision-capable guardrail model. Empty means visual review is unavailable.
- `FILE_REVIEW_VISION_BASE_URL`: loopback Ollama endpoint; no external host, proxy or redirect is permitted for this pre-review path.
- `OFFICE_CONVERTER_PATH`: explicit LibreOffice/soffice executable used to render Office review copies. DOC requires it; DOCX/XLSX/PPTX stay unknown if required rendered coverage is unavailable.
- `ATTACHMENT_CAPABILITIES`: JSON mapping provider -> exact model ID -> MIME list, enabled only after testing that endpoint with original files. Defaults to `{}`.

The OpenAI-compatible Responses adapter sends original bytes as base64 data URLs. It uses `input_file` for PDFs and `input_image` for images. A local review approval and a matching provider/model MIME entry are both required. The gateway validates the original hash again before sending. Each follow-up in the same conversation can carry earlier approved attachments within the active context.

The following `backend/.env` value was verified in the [third frontend run](../docs/scanner-round3-20261222.md). Merge with existing entries on other deployments and restart the API. The default remains empty.

```dotenv
ATTACHMENT_CAPABILITIES={"openrouter":{"qwen/qwen3.8-flash":["application/pdf","image/png","image/jpeg","image/webp"]}}
```

JPEG includes both `.jpg` and `.jpeg`. Office files can pass review but remain excluded from this model's original-file list. OpenRouter may parse the uploaded PDF before presenting it to the model. See [PDF inputs](https://openrouter.ai/docs/guides/overview/multimodal/pdfs) and [image inputs](https://openrouter.ai/docs/guides/overview/multimodal/image-understanding).

## UI and API

- Upload: existing `/api/file-review/files/upload`.
- Progress without document content: `GET /api/file-review/files/{id}/status`.
- Authorized retry: `POST /api/file-review/files/{id}/retry`.
- Authorized revocation and local byte cleanup: `DELETE /api/file-review/files/{id}`. Access is revoked before cleanup is attempted.
- Chat preview returns `snapshot_id`; confirm must submit it with the same prompt and attachment reference. Duplicate confirmation does not issue another model call.
- Chat shows thumbnails for images and file cards for documents. Extracted content stays in the review details.
- `GET /api/sessions/{session_id}/messages/{message_id}/attachments/{file_id}/preview` returns a PNG thumbnail up to 560 pixels on its longest side. Add `?full=true` for the original image. Both requests require the sender's bearer token, a completed send in their session and a matching, reviewed original. Missing, revoked or inaccessible images return 404. Previewing history does not authorize a new send.

Unverified legacy files, incomplete coverage, unavailable required scanners, blocked business-sensitive content, private information requiring redaction, and changed file hashes cannot be forwarded. The gateway does not modify an original to bypass this decision.
