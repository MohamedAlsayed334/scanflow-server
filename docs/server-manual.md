# scanflow-server operator and user manual

This manual covers installing, configuring, running, and troubleshooting `scanflow-server`. For the
HTTP contract see [api-reference.md](api-reference.md); for the internal design see
[architecture.md](architecture.md).

## Requirements

- **Python 3.12** (`pyproject.toml` requires `>=3.12,<3.13`).
- **[`uv`](https://docs.astral.sh/uv/)** for dependency management and command execution.
- **CPU-only ONNX Runtime** — installed by `uv sync`; no GPU is required or used.
- **About 800 MiB of free RAM.** The pipeline loads one model-bearing stage at a time and releases
  its ONNX session immediately afterward, so peak memory stays near a single model plus the Page.
- **System fonts `Noto Sans` and `Noto Naskh Arabic`** for English and Arabic rendering. On
  Debian/Ubuntu, `fonts-noto-core` provides both:

  ```bash
  sudo apt-get install -y fonts-noto-core
  fc-list | grep -E 'Noto Sans|Noto Naskh Arabic'
  ```

  Without these families, translated text can render with missing glyphs or an unrelated fallback.
  Fonts are a system dependency and are never committed to the repository.

## Installation

```bash
git clone <repository-url> scanflow-server
cd scanflow-server
uv sync
```

`uv sync` creates the virtual environment and installs the project and its runtime dependencies. The
tests and the `scanflow-server` console script become available through `uv run`.

## Running the server

The installed console script and the module entry point are equivalent:

```bash
uv run scanflow-server
uv run python -m scanflow.main
```

By default the server listens on `127.0.0.1:8000` and serves the API, Swagger UI at `/docs`, and
the OpenAPI document at `/openapi.json`.

### CLI flags

| Flag | Default | Behavior |
|---|---|---|
| `--host HOST` | `HOST` env var, then `127.0.0.1` | Bind address passed to uvicorn. |
| `--port PORT` | `PORT` env var, then `8000` | Bind port passed to uvicorn. Must be an integer. |
| `--env-file PATH` | `.env` in the working directory, if present | Load `KEY=VALUE` pairs before building the app configuration. A missing explicit path is an error. |
| `--stub` | off | Force `TRANSLATOR_PROVIDER=scanflow.translation.stub.StubTranslator`, overriding the environment. No translation API key is needed. |
| `--reload` | off | Run uvicorn's auto-reloader against the import string `scanflow.app:app`. Intended for development. |
| `--check` | off | Run pre-flight diagnostics and exit `0` if ready or `1` if not ready. Does not start uvicorn. |

Examples:

```bash
# No translation provider or API key; model weights still download on first use.
uv run scanflow-server --stub

# Listen on all interfaces for a container or reverse proxy.
uv run scanflow-server --host 0.0.0.0 --port 8000

# Development reload, with a non-default env file.
uv run scanflow-server --reload --env-file config/dev.env
```


### Pre-flight check (`--check`)

`scanflow-server --check` validates the local setup without starting the HTTP server:

- Python version (`>= 3.12`).
- `QT_QPA_PLATFORM` (warns if not `offscreen`).
- `MODEL_DIR` resolution (`get_models_dir()`): reports whether it exists and is writable, or whether its parent is writable for lazy downloads.
- System fonts (`Noto Sans`, `Noto Naskh Arabic`) via `fc-list` when available, with a Qt font-database fallback; missing/unverifiable fonts are reported as `[WARN]` (not a hard failure).
- Translator readiness via `load_translator(Config.from_env()).is_configured()`.

`--check` honors `--env-file` and `--stub` before building the config, so these work as expected:

```bash
uv run scanflow-server --check
uv run scanflow-server --stub --check
uv run scanflow-server --env-file .env --check
```

Example output:

```text
scanflow-server preflight check

[OK]   Python           3.12.3 (>= 3.12)
[OK]   QT_QPA_PLATFORM  'offscreen'
[OK]   MODEL_DIR        /.../models (missing; parent /... is writable, will be created on first download)
[WARN] Font 'Noto Sans'        not found; install fonts-noto-core (rendering may use fallback glyphs)
[WARN] Font 'Noto Naskh Arabic' not found; install fonts-noto-core (rendering may use fallback glyphs)
[OK]   Translator       configured (scanflow.translation.stub.StubTranslator)

Result: READY (with warnings)
```

Exit codes: `0` when ready (warnings allowed), `1` when any check fails (for example an unconfigured provider).

### `.env` loading and precedence

At startup, `scanflow-server` calls `load_env_file()`:

1. If `--env-file PATH` is given, that file is loaded. A missing file raises an error.
2. Otherwise, `.env` in the current working directory is loaded if it exists; if it does not,
   startup continues with the process environment.
3. Blank lines and lines starting with `#` are ignored. An optional `export ` prefix is accepted.
   Values may be single- or double-quoted; an empty value (`KEY=`) is preserved.
4. Values are applied with `os.environ.setdefault`, so **explicit environment variables always win
   over the file**.
5. `--stub` is applied after loading and therefore overrides `TRANSLATOR_PROVIDER`.

`HOST` and `PORT` are read by the CLI after the env file is loaded. Explicit `--host` / `--port`
flags win over both the environment and the file. `Config.from_env()` reads the remaining settings.
Invalid numeric values for `REQUEST_TIMEOUT_SECONDS` or `MAX_UPLOAD_BYTES` fail at startup with a
`ValueError`.

### Docker

Docker is a **deployment artifact only** and is **not tested locally**. The image installs
`fonts-noto-core` and the headless Qt libraries, sets `QT_QPA_PLATFORM=offscreen`, binds to
`0.0.0.0:8000`, and runs `python -m scanflow.main`. Weights are downloaded lazily into `/models`.

```bash
docker build -t scanflow-server .
docker run --rm -p 8000:8000 \
  -e OPENAI_API_KEY \
  -v "$PWD/models:/models" \
  scanflow-server
```

To run the container without a translation provider:

```bash
docker run --rm -p 8000:8000 \
  -e TRANSLATOR_PROVIDER=scanflow.translation.stub.StubTranslator \
  -v "$PWD/models:/models" \
  scanflow-server
```


## Client CLI (`scanflow-translate`)

`scanflow-translate` is a small client for `POST /translate-image`. It validates the input file
locally, sends the request, and writes the translated PNG only after a successful response.

```bash
uv run scanflow-translate --help
```

Key options:

| Option | Default | Meaning |
|---|---|---|
| `input_path` | (required) | Path to the Page image (PNG/JPEG/WebP). Must exist. |
| `-t, --target-lang` | (required) | `en` or `ar`. |
| `-s, --source-lang` | auto-detect | `en`, `zh`, or `ja`. |
| `-c, --extra-context` | unset | Context hint passed to the translator. |
| `-o, --output` | `<input_stem>_<target_lang>.png` | Output PNG path. |
| `--url` | `SCANFLOW_URL` env or `http://127.0.0.1:8000` | Server base URL. |
| `--token` | `API_TOKEN` env | Bearer token sent as `Authorization: Bearer <token>`. |
| `--env-file` | none | Load env vars before resolving `--url`/`--token`. |
| `--timeout` | `180.0` | HTTP timeout (seconds). |

Examples:

```bash
# Minimal (uses SCANFLOW_URL/API_TOKEN from env or .env)
uv run scanflow-translate page.png -t ar

# Explicit auth and output
uv run scanflow-translate page.png -t en --token "$API_TOKEN" -o out.png

# Load credentials from a specific env file
uv run scanflow-translate page.png -t ar --env-file .env --url http://127.0.0.1:8000
```

On HTTP or transport errors the CLI prints a clear message to stderr (including the server `detail`
when present), does not write a partial output file, and exits non-zero.

## Environment variables

These are the exact names, defaults, and meanings read by `src/scanflow/config.py` and
`src/scanflow/main.py`. `.env.example` is a ready-to-copy template.

| Variable | Default | Read by | Purpose |
|---|---|---|---|
| `MODEL_DIR` | `./models` | `Config` and model downloader | Root directory for ONNX weights. Relative paths resolve from the process working directory. |
| `QT_QPA_PLATFORM` | `offscreen` (set by `Config.from_env()` if absent) | `Config` | Qt platform plugin used by the renderer. Keep `offscreen` on headless servers. |
| `TRANSLATOR_PROVIDER` | `scanflow.translation.openai_adapter.OpenAICompatibleTranslator` | `Config` | Import path of the translator class (or module-level instance) used for every request. |
| `OPENAI_BASE_URL` | `https://api.openai.com/v1` | `Config` | Base URL for the default provider. The adapter appends `/chat/completions`. |
| `OPENAI_MODEL` | `gpt-4o-mini` | `Config` | Model name sent to the chat-completions endpoint. |
| `OPENAI_API_KEY` | unset / `None` | `Config` | API key for the default provider. An empty value is treated as unset. Required for a healthy default provider. |
| `ADMIN_PASSWORD` | unset / `None` | `Config` | Password for the built-in Admin Studio at `/` and `/admin`. `POST /admin/login` verifies it and sets a signed `HttpOnly` session cookie. If unset, admin login falls back to `API_TOKEN`; if both are unset, the console is open (local development only). An empty value is treated as unset. |
| `ADMIN_SESSION_TTL_SECONDS` | `43200` (12 h) | `Config` | Lifetime of the Admin Studio session cookie in seconds. |
| `API_TOKEN` | unset / `None` | `Config` | Optional bearer/API-key token protecting translation endpoints (`/translate-image`, `/v2/jobs*`, `/v2/batches*`, `/v2/auth/verify`). When set, clients must send `Authorization: Bearer <API_TOKEN>` or `X-API-Key: <API_TOKEN>`. An empty value is treated as unset (unauthenticated). A valid Admin Studio session cookie is also accepted so the console works without pasting the token. `GET /`, `/admin`, `/static/*`, `/health`, `/v2/info`, `/docs`, and `/openapi.json` stay public. |
| `REQUEST_TIMEOUT_SECONDS` | `120.0` | `Config` | Hard wall-clock budget for a whole Page translation, also used as the provider HTTP client timeout. |
| `MAX_UPLOAD_BYTES` | `20971520` (20 MiB) | `Config` | Maximum multipart Page size in bytes. The endpoint reads at most this many bytes plus one. |
| `JOB_TTL_SECONDS` | `3600.0` | `Config` | Retention time in seconds for completed, failed, or cancelled `/v2/jobs` and `/v2/batches` records before eviction. |
| `MAX_QUEUED_JOBS` | `32` | `Config` | Maximum active (`queued` + `running`) async jobs/batches allowed before `503`. |
| `MAX_BATCH_PAGES` | `50` | `Config` | Maximum number of Pages allowed in one `POST /v2/batches` request. |
| `MAX_BATCH_BYTES` | `104857600` (100 MiB) | `Config` | Maximum total upload bytes for one `POST /v2/batches` request or archive. |
| `OCR_RETRY_ENABLED` | `false` | `Config` | Enable confidence-aware cross-engine OCR retry by default (`true`/`1`/`yes`). |
| `OCR_MIN_CONFIDENCE` | `0.5` | `Config` | Minimum PPOCR block confidence below which OCR retry runs when enabled. |
| `INPAINT_MODEL` | `aot` | `Config` | Default inpainting engine when omitted in requests (`aot` = ~23 MB ONNX, recommended; `lama` = ~197 MB ONNX). |
| `AUTO_INSTALL_FONTS` | `true` | `Config` | Auto-download and register bundled Noto/Arabic `.ttf` fonts into `$MODEL_DIR/fonts` on demand. |
| `CORS_ALLOW_ORIGINS` | `*` | `Config` / FastAPI | Comma-separated list of allowed CORS origins for browser frontends (`*` allows all; empty disables CORS middleware). |
| `HOST` | `127.0.0.1` | CLI (`main.py`) | Default bind address when `--host` is not supplied. Not part of `Config`. |
| `PORT` | `8000` | CLI (`main.py`) | Default bind port when `--port` is not supplied. Not part of `Config`. |

Notes:

- A real API key belongs in the environment or `.env`; never commit it.
- `OPENAI_BASE_URL` should point at the OpenAI-compatible API root, typically ending in `/v1`.
  Trailing slashes are stripped before `/chat/completions` is appended.
- `MAX_UPLOAD_BYTES` limits encoded upload bytes, not decoded dimensions. The Page's long side is
  independently resized to at most `1600 px` before detection.

## Admin Studio

Open `http://127.0.0.1:8000/` (or `/admin`) after starting the server. The console is a static,
dependency-free frontend (`public/index.html`, `public/styles.css`, `public/app.js`) served by
FastAPI.

The console has **two independent credentials**:

- `ADMIN_PASSWORD` — the login form password. It unlocks only the Admin Studio and is exchanged for
  a signed `HttpOnly` cookie (`ADMIN_SESSION_TTL_SECONDS`, default 12 hours). If unset, login falls
  back to `API_TOKEN`; if both are unset, the console opens without a password for local use.
- `API_TOKEN` — the credential for programmatic translation requests. External clients send
  `Authorization: Bearer <API_TOKEN>` or `X-API-Key: <API_TOKEN>`. The console shows this token in
  **Auth & Token** (reveal/copy/generate/verify) and uses the admin session for its own requests, so
  the token does not need to be pasted into the browser.

The sidebar includes Overview, Translation Studio, Endpoints (with a live request runner), Frontend
Integration (Node/Next.js, browser `fetch`, Python, and `curl` snippets), API Docs, Diagnostics, and
Auth & Token. See [admin-studio.md](admin-studio.md) for a walkthrough.

```bash
# Example .env
ADMIN_PASSWORD=replace-with-a-strong-admin-password
API_TOKEN=replace-with-a-strong-api-token
ADMIN_SESSION_TTL_SECONDS=43200
```

Rotate either secret independently by editing `.env` and restarting the server.

## Model weights and `MODEL_DIR`

Weights are not shipped in the repository. The first request that needs a stage downloads that
stage's weights from the URLs and SHA-256 checksums registered in
`src/scanflow/utils/download.py`. Downloads stream to a `.part` file, resume with HTTP Range when
supported, retry transient failures, and are verified before use.

**Lazy first-request download.** `GET /health` does not load or download weights. The first
`POST /translate-image` pays the download and initialization cost for detection, then OCR, then
inpainting, one stage at a time. Plan for a slow first request on a fresh `MODEL_DIR`.

**Pre-staging.** For production or the real-weight checklist, place the files under `MODEL_DIR`
before starting the server. Paths include:

```text
$MODEL_DIR/
├── detection/
│   ├── detector-v4-s_int8.onnx
│   └── script_id/
│       ├── osd_lstm.onnx
│       └── osd_labels.json
├── ocr/
│   ├── ppocr-v5-onnx/...
│   ├── ppocr-v6-onnx/...
│   └── manga-ocr-mobile-onnx/...
├── inpainting/
│   ├── aot.onnx                   (default, ~23 MB)
│   └── lama-manga-dynamic.onnx    (optional, ~197 MB)
└── fonts/
    └── *.ttf                      (auto-installed when AUTO_INSTALL_FONTS=true)
```

The exact pre-staged file list is in [manual-verification.md](manual-verification.md). Existing
files are checksum-verified when a checksum is registered; a mismatch triggers a re-download, and a
fresh download that still mismatches is removed and reported as an error.

**Dynamic `MODEL_DIR` resolution.** The downloader resolves the directory through
`get_models_dir()` / `get_model_path()` at runtime instead of freezing it at import time, so setting
`MODEL_DIR` before starting the process reliably redirects all model storage. A relative path is
relative to the process working directory. Change `MODEL_DIR` only with a restart.

**One-stage-at-a-time memory lifecycle.** The pipeline runs the Page through detection, OCR,
inpainting, and rendering sequentially. Each stage's `finally` block releases its ONNX session or
renderer before the next stage starts, and a final cleanup hook empties any cached detection/OCR
engines. This is why the service fits in roughly 800 MiB of free RAM and why two stages are never
resident together. See [architecture.md](architecture.md) for the request flow.

## Translation providers

The translation seam is the `Translator` protocol in
`scanflow.translation.protocol`. `TRANSLATOR_PROVIDER` names the implementation; no core code
changes are needed to swap providers.

### Default: `OpenAICompatibleTranslator`

```bash
export TRANSLATOR_PROVIDER=scanflow.translation.openai_adapter.OpenAICompatibleTranslator
export OPENAI_BASE_URL=https://api.openai.com/v1
export OPENAI_MODEL=gpt-4o-mini
export OPENAI_API_KEY=sk-...
```

The adapter requires `OPENAI_API_KEY`. It posts a deterministic prompt and a JSON array of source
strings to `POST {OPENAI_BASE_URL}/chat/completions` and expects a JSON array of the same length
back. Any compatible service that honors that request/response shape works. `/health` reports the
provider as configured when the key is present; it does not make a network call or verify the model
name.

### Offline: `StubTranslator`

```bash
uv run scanflow-server --stub
# or
export TRANSLATOR_PROVIDER=scanflow.translation.stub.StubTranslator
uv run scanflow-server
```

`StubTranslator` returns `"[<target_lang>] <original text>"` for each input, never contacts the
network, and reports itself as configured. Use it for API smoke tests, CI, and offline work. It does
not remove the need for real ONNX weights when a translation request runs.

### Custom: `TRANSLATOR_PROVIDER=my_pkg.MyTranslator`

Put the provider on the import path (installed into the environment or on `PYTHONPATH`) and point
`TRANSLATOR_PROVIDER` at the module and attribute:

```bash
export TRANSLATOR_PROVIDER=my_pkg.MyTranslator
uv run scanflow-server
```

The factory imports `my_pkg`, retrieves `MyTranslator`, and constructs it with the active `Config`
positionally. The resulting object must satisfy the protocol:

```python
class MyTranslator:
    def __init__(self, config): ...

    def translate(
        self,
        texts: list[str],
        *,
        source_lang: str | None,
        target_lang: str,
        extra_context: str | None = None,
    ) -> list[str]:
        # Return exactly one string per input string, in the same order.
        ...

    def is_configured(self) -> bool:
        # Drives GET /health: True -> 200, False -> 503.
        ...

    def close(self) -> None:
        # Optional. The pipeline calls it after the request when present.
        ...
```

A module-level Translator instance is also accepted instead of a class. Provider import, creation,
readiness, translation, or shape failures surface as `503` from `/health` and `504` from
`POST /translate-image`.

## Troubleshooting

### `/health` returns `503` with `provider: unconfigured`

The configured provider could not be loaded or reports itself unready. Common causes:

- `OPENAI_API_KEY` is unset or empty with the default provider.
- `TRANSLATOR_PROVIDER` has a typo, the module is not importable, or the attribute does not exist.
- A custom provider's constructor or `is_configured()` raised.
- A custom provider returned something that does not satisfy the `Translator` protocol.

Check the exact import path and key, then restart. `--stub` is a quick way to confirm the rest of
the service is healthy.

### Translated text has missing glyphs or the wrong font

Install `fonts-noto-core` (or the equivalent OS package) and confirm both families are visible:

```bash
fc-list | grep -E 'Noto Sans|Noto Naskh Arabic'
```

Restart the server after installing fonts so Qt's font database is rebuilt. Arabic needs
`Noto Naskh Arabic`; English uses `Noto Sans`.

### `400` — invalid upload or parameters

The endpoint returns `400` when:

- `file` is missing, empty, corrupt, or not a decodable PNG, JPEG, or WebP.
- The upload exceeds `MAX_UPLOAD_BYTES`.
- `target_lang` is missing or not `en` / `ar`.
- `source_lang` is present but not `en` / `zh` / `ja`.

Check the multipart field names and the file's real format. A truncated or renamed image is still
invalid.

### `422` — no text detected

The Page decoded, but no **Text blocks** were detected, or OCR found no non-empty source text. Use a
Page that actually contains lettering, and make sure the image is not blank, heavily cropped, or too
small. A malformed multipart request can also produce a framework-level `422`; check that the body
is valid `multipart/form-data` with the `file` part present.

### `504` — timeout or provider failure

`504` means the request exceeded `REQUEST_TIMEOUT_SECONDS` or the translation provider failed. Common
causes:

- The translation key, base URL, or model name is wrong, or the remote service is unreachable.
- The provider returned invalid JSON, a non-array, or the wrong number of translations.
- The whole Page exceeded the wall-clock budget, including model download/initialization.

Increase `REQUEST_TIMEOUT_SECONDS` for slow CPU hardware or slow providers. Failure responses never
contain a partial PNG: the pipeline returns only after the complete translated Page is ready.
