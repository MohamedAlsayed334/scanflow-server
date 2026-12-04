# Admin Studio guide

The Admin Studio is the built-in control panel served at `/` (and `/admin`). It is a static,
dependency-free frontend (`public/index.html`, `public/styles.css`, `public/app.js`) backed by the
same FastAPI app as the translation API.

Open <http://127.0.0.1:8000/> after starting the server.

## Two passwords, two jobs

The server deliberately separates **console access** from **API access**:

| Secret | What it unlocks | Who uses it |
|---|---|---|
| `ADMIN_PASSWORD` | The Admin Studio login form | You, in the browser |
| `API_TOKEN` | `/translate-image`, `/v2/jobs*`, `/v2/batches*`, `/v2/auth/verify` | Your frontend backend, scripts, `curl` |

How the flow works:

1. You submit `ADMIN_PASSWORD` at the login screen.
2. The server verifies it and sets a signed `HttpOnly`, `SameSite=Lax` cookie
   (`scanflow_admin_session`).
3. The console calls API routes with that cookie. You never paste `API_TOKEN` into the browser.
4. External clients never use the admin cookie. They send
   `Authorization: Bearer <API_TOKEN>` or `X-API-Key: <API_TOKEN>`.
5. `ADMIN_PASSWORD` and `API_TOKEN` can be rotated independently by editing `.env` and restarting.

Fallbacks:

- `ADMIN_PASSWORD` unset → the login form accepts `API_TOKEN` for backward compatibility.
- Both unset → the console and API are open. Use this only for local development.

```bash
# .env
ADMIN_PASSWORD=replace-with-a-strong-admin-password
API_TOKEN=replace-with-a-strong-api-token
ADMIN_SESSION_TTL_SECONDS=43200          # 12 hours
CORS_ALLOW_ORIGINS=https://your-frontend.example
```

The **Auth & Token** panel shows which login mode is active, the session lifetime, and the API token
(reveal, copy, generate, verify).

## Sidebar tour

| Section | What it does |
|---|---|
| **Overview** | Health, provider, auth mode, upload limits, quick-start checklist, and a route map. |
| **Translation Studio** | Interactive run: sync `/translate-image`, async `/v2/jobs`, or batch `/v2/batches`, with language/font/inpainting controls, OCR retry, glossary, previews, and response headers. |
| **Endpoints** | Every route grouped by workflow, with parameters, return shape, examples, and a live request runner. |
| **Frontend Integration** | Connection facts, CORS status, and copyable Node/Next.js, browser `fetch`, Python, and `curl` clients. |
| **API Docs** | Readable auth, headers, status codes, and async lifecycle reference, plus links to Swagger and the OpenAPI document. |
| **Diagnostics** | Live `/health` + `/v2/info` JSON and font auto-install status. |
| **Auth & Token** | Explains and manages the two credentials, reveals/copies/generates `API_TOKEN`, and verifies a candidate token. |

The sidebar collapses into a menu button on small screens. The last section you opened is remembered
in `localStorage`.

## Translation Studio

1. Choose an **execution mode**:
   - **Async job** (`POST /v2/jobs`) — recommended for web apps; poll for completion.
   - **Sync** (`POST /translate-image`) — one connection, one PNG.
   - **Batch chapter** (`POST /v2/batches`) — multiple Pages or one `.zip`/`.cbz` archive.
2. Pick source/target languages, inpainting model, and font. Source can stay on
   **Auto-detect (OSD Script)**.
3. Optionally add `extra_context`, enable `ocr_retry`, or paste a glossary JSON object (v2 modes).
4. Upload the Page(s) and press **Translate now**.

The Studio polls async jobs and batches, shows progress, renders the returned PNG, and displays
`X-Detected-Source-Lang`, `X-Text-Block-Count`, `X-Inpaint-Model`, `X-Font-Family`,
`X-Completed-Pages`, and `X-Failed-Pages`.

## Endpoint explorer

The **Endpoints** section lists every public, job, batch, and admin route. Expand a card to see:

- method, path, auth layer, and a short description;
- multipart/form/path/JSON parameters;
- the return shape and status code notes;
- a ready-to-copy `curl` example.

Use **Use in runner** (or the request runner at the top) to send a live request. The runner uses your
admin session and prints the status line, content type, relevant response headers, and body. It only
sends JSON bodies; use Translation Studio for multipart uploads.

## Frontend integration

The safest production pattern is **browser → your backend → scanflow-server**:

- Keep `API_TOKEN` on the server. Never ship it to browser JavaScript.
- Your backend submits the Page to `/v2/jobs`, polls `/v2/jobs/{id}`, downloads the PNG from
  `/v2/jobs/{id}/result`, then deletes the job.
- For whole chapters, submit to `/v2/batches` and download the returned `.zip`/`.cbz`.
- Browser-direct `fetch()` only works when `CORS_ALLOW_ORIGINS` includes the frontend origin and you
  accept that the browser can see the token. The integration panel includes both patterns.

The panel shows the current base URL, auth mode, token mode, upload limits, batch limits, provider,
and CORS origins, plus copyable snippets for Node/Next.js, browser `fetch`, Python `httpx`, and
`curl`.

## Security notes

- Admin sessions are signed with HMAC-SHA256 and invalidated when `ADMIN_PASSWORD` changes.
- Cookies are `HttpOnly` and `SameSite=Lax`; the `Secure` flag is set automatically for HTTPS
  requests (including `X-Forwarded-Proto: https`).
- `/admin/api-token` reveals `API_TOKEN` only to a valid admin session. The UI calls it only when you
  press **Reveal** or **Copy**.
- `/admin/login` is intentionally public so you can sign in. Protect it with HTTPS and a strong
  password in public deployments.
- `GET /health`, `GET /v2/info`, `/docs`, and `/openapi.json` are public by design.

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| Login says invalid password | Wrong secret, or `ADMIN_PASSWORD` was changed and the server restarted | Use the current `ADMIN_PASSWORD`; the login form falls back to `API_TOKEN` only when `ADMIN_PASSWORD` is unset. |
| Console keeps returning to login | Cookie blocked or session expired | Allow cookies for the origin, check `ADMIN_SESSION_TTL_SECONDS`, and sign in again. |
| API returns `401` from a script | Missing or wrong `API_TOKEN` | Send `Authorization: Bearer <API_TOKEN>` or `X-API-Key`. Verify the token in **Auth & Token**. |
| Browser call fails with CORS | Origin not allowed | Add it to `CORS_ALLOW_ORIGINS` and restart, or proxy through your backend. |
| **Reveal** shows "(no API_TOKEN configured)" | API auth is disabled | Set `API_TOKEN` in `.env` and restart to require request auth. |
