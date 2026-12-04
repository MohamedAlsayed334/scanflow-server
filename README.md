# scanflow-server

`scanflow-server` is a standalone, CPU-only HTTP service for comic and manga translation. Send it
one **Page** image; it detects the **Text blocks**, erases the original text, translates each block,
renders the translation back onto the Page, and returns a PNG.

The service is synchronous: one upload in, one translated Page out. Terminology follows
[GLOSSARY.md](GLOSSARY.md); the design rationale is in [plan.md](plan.md) and
[ADR-0001](docs/adr/0001-adapt-scanflow.md).

## 5-Minute Quickstart

Choose one path. Python 3.12 and [`uv`](https://docs.astral.sh/uv/) are required.

### Path A: Offline / no-API-key test mode

Use the bundled `StubTranslator` to exercise the API without a translation provider.

```bash
uv sync
uv run scanflow-server --stub
```

The stub only removes the translation-provider requirement. Detection, OCR, inpainting, and
rendering still load real ONNX weights on the first `POST /translate-image`, downloading them into
`MODEL_DIR` (default `./models`) if they are not already pre-staged. `GET /health` works
immediately and reports the stub provider as configured.

### Path B: Real translation mode

```bash
cp .env.example .env
# Edit .env and set OPENAI_API_KEY to a real key.
# For the built-in Admin Studio, also set ADMIN_PASSWORD (console login) and
# API_TOKEN (programmatic requests).
uv sync
uv run scanflow-server
```

The server automatically loads `.env` from the current directory. Explicit environment variables
win over values in the file, so this also works:

```bash
OPENAI_API_KEY=sk-... uv run scanflow-server
```

`OPENAI_BASE_URL` and `OPENAI_MODEL` let you use OpenAI or any OpenAI-compatible endpoint.

### Docker option

Docker is a **deployment artifact only** and is **not tested locally**. The image installs the Noto
fonts, runs headless Qt, binds to `0.0.0.0:8000`, and downloads weights lazily into the `/models`
volume. The API key is supplied at run time, never baked into the image.

```bash
docker build -t scanflow-server .
docker run --rm -p 8000:8000 \
  -e OPENAI_API_KEY \
  -e ADMIN_PASSWORD \
  -e API_TOKEN \
  -v "$PWD/models:/models" scanflow-server
```

`ADMIN_PASSWORD` and `API_TOKEN` are optional at runtime, but set both for a public deployment:
the first unlocks the Admin Studio, the second authenticates API requests.

## Pre-flight check

Before running real workloads, verify the local environment (Python, `QT_QPA_PLATFORM`, `MODEL_DIR`,
system fonts, and translator readiness):

```bash
# Check the default provider configuration (reads .env if present)
uv run scanflow-server --check

# Check offline stub mode explicitly
uv run scanflow-server --stub --check

# Check using a specific env file
uv run scanflow-server --env-file .env --check
```

`--check` prints an `[OK]`/`[WARN]`/`[FAIL]` report and exits `0` when ready or `1` when not ready.
It never starts uvicorn or downloads models.

## Client CLI (`scanflow-translate`)

For scripted/local use without hand-crafting `curl`, use the bundled client:

```bash
# Uses SCANFLOW_URL / API_TOKEN from the environment or .env by default
uv run scanflow-translate page.png -t ar

# Explicit server, token, source language, and output path
uv run scanflow-translate page.png \
  --target-lang ar \
  --source-lang en \
  --inpaint-model aot \
  --font-family "Noto Naskh Arabic" \
  --url http://127.0.0.1:8000 \
  --token "$API_TOKEN" \
  --extra-context "Keep character names consistent" \
  -o translated.png
```

The client reads `SCANFLOW_URL` (default `http://127.0.0.1:8000`) and `API_TOKEN` from the
environment, or from `--env-file` if provided. It prints the detected Source language, rendered
Text block count, and the saved PNG path.

## Send your first request

These examples assume a server running at `http://127.0.0.1:8000` and a Page image named
`page.png` that contains at least one Text block.

Check readiness:

```bash
curl -sS http://127.0.0.1:8000/health
```

Expected response when the provider is configured:

```json
{"status":"ok","models":"not_loaded","provider":"configured"}
```

Translate a Page, save the PNG, and inspect the response headers:

```bash
curl -sS -D translated.headers -o translated.png \
  -F "file=@page.png;type=image/png" \
  -F "target_lang=ar" \
  http://127.0.0.1:8000/translate-image

cat translated.headers
```

If the server has `API_TOKEN` set, include either an auth header:

```bash
curl -sS -D translated.headers -o translated.png \
  -H "Authorization: Bearer $API_TOKEN" \
  -F "file=@page.png;type=image/png" \
  -F "target_lang=ar" \
  http://127.0.0.1:8000/translate-image
```

or `-H "X-API-Key: $API_TOKEN"`. `GET /health`, `/v2/info`, `/`, `/admin`, `/docs`, and `/openapi.json` do not require a token.

A successful response is `image/png`, with `X-Detected-Source-Lang`, `X-Text-Block-Count`,
`X-Inpaint-Model`, and `X-Font-Family` headers. Omit `source_lang` to auto-detect it, or set
`source_lang` to `en`, `zh`, or `ja` (`ko`, `ru`, `fr`, `de`, `es` also supported on `/v2/*`).
`target_lang` is required (`en` or `ar` on v1; also `ko`, `ru`, `fr`, `de`, `es`, `zh`, `ja` on `/v2/*`).
Optional `inpaint_model` selects `aot` (default, ~23 MB) or `lama` (~197 MB), and `font_family`
selects `auto` or a specific font (`Noto Sans`, `Noto Naskh Arabic`, `Noto Kufi Arabic`, `Cairo`, `Amiri`).

Open the Admin Studio UI at [http://127.0.0.1:8000/](http://127.0.0.1:8000/) (or `/admin`), or view the
raw Swagger UI at [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs). The raw OpenAPI document
is served at `http://127.0.0.1:8000/openapi.json`.

## Admin Studio: two separate credentials

The console uses **two independent secrets**:

| Secret | Unlocks | Used by |
|---|---|---|
| `ADMIN_PASSWORD` | The Admin Studio login at `/` and `/admin` | You, in the browser |
| `API_TOKEN` | Translation endpoints (`/translate-image`, `/v2/jobs*`, `/v2/batches*`) | Your frontend backend, scripts, `curl` |

Signing in with `ADMIN_PASSWORD` creates a signed `HttpOnly` session cookie. The console then calls
API routes with that session, so you never paste `API_TOKEN` into the browser. External clients keep
using `Authorization: Bearer <API_TOKEN>` or `X-API-Key: <API_TOKEN>`.

If `ADMIN_PASSWORD` is unset, the console falls back to `API_TOKEN` for login. If both are unset,
the console and API are open (local development only). Set both for any public deployment.

The redesigned console includes a sidebar, Translation Studio, endpoint explorer, request runner,
frontend integration snippets, readable API docs, diagnostics, and an Auth & Token panel. See
[docs/admin-studio.md](docs/admin-studio.md) for a full walkthrough.

## Auto-installed fonts (Arabic & Latin)

By default (`AUTO_INSTALL_FONTS=true`), `scanflow-server` automatically downloads and registers
requested font families into `$MODEL_DIR/fonts` on first render (`Noto Sans`, `Noto Naskh Arabic`,
`Noto Kufi Arabic`, `Cairo`, `Amiri`) using Qt's `QFontDatabase`, so **no manual `apt-get` font
installation is required** for Arabic or English output. System fonts (such as `fonts-noto-core` on
Debian/Ubuntu) remain optional if you disable `AUTO_INSTALL_FONTS=false`.

## Documentation

| Document | What it covers |
|---|---|
| [docs/server-manual.md](docs/server-manual.md) | Installation, every CLI flag and environment variable, model cache, providers, troubleshooting |
| [docs/admin-studio.md](docs/admin-studio.md) | Admin login vs API token, sidebar tour, request runner, frontend setup |
| [docs/api-reference.md](docs/api-reference.md) | HTTP contract, Admin Studio routes, headers, errors, and `curl` / Python / JavaScript clients |
| [docs/architecture.md](docs/architecture.md) | Pipeline diagram, `src/scanflow/` package layout rationale, stage-by-stage walkthrough |
| [docs/scanflow-translation-review.md](docs/scanflow-translation-review.md) | Audit of `backend/scanflow` translation bugs and server hardening |
| [docs/manual-verification.md](docs/manual-verification.md) | Manual real-weight release checklist |
| [plan.md](plan.md) | v1 status and the v2 roadmap |
| [GLOSSARY.md](GLOSSARY.md) | Canonical terms: Page, Text block, Bubble, Free text, Script, Source language |
| [docs/adr/0001-adapt-scanflow.md](docs/adr/0001-adapt-scanflow.md) | Why proven scanflow modules were copied and adapted |

## Verification

Run the offline test and lint gates:

```bash
QT_QPA_PLATFORM=offscreen uv run pytest -q
uv run ruff check src tests
```

Automated tests use stubbed pipeline stages and `StubTranslator`, so they need no weights, fonts,
network, or API key. Real-weight behavior is checked manually with
[docs/manual-verification.md](docs/manual-verification.md).
