# scanflow-server

Standalone, CPU-only service that accepts one comic/manga Page, erases its original text, renders
the translation in place, and returns a PNG. Terminology follows [GLOSSARY.md](GLOSSARY.md); the
design decisions are in [plan.md](plan.md) and [ADR-0001](docs/adr/0001-adapt-scanflow.md).

## API

- `GET /health` — reports model and translation provider readiness (`503` when the provider is
  unconfigured).
- `POST /translate-image` — multipart `file` (PNG/JPEG/WebP, up to 20 MB, long side resized to
  ≤1600 px), required `target_lang` (`en` or `ar`), optional `source_lang` (`en`, `zh`, `ja`), and
  optional `extra_context` (translator context only, never rendered). Returns `image/png` with
  `X-Detected-Source-Lang` and `X-Text-Block-Count` headers. Invalid input is `400`, no detected
  text is `422`, and timeouts or translation failures are `504` without a partial image.

## Local Python setup (uv)

Requires Python 3.12. Dependencies are locked in `uv.lock` and installed with `uv`.

```bash
uv sync
export OPENAI_API_KEY=your-key        # required by the default OpenAI-compatible provider
uv run python -m scanflow.main
```

The entry point is `python -m scanflow.main`, which builds the app from `Config.from_env()` and
runs uvicorn. By default it listens on `127.0.0.1:8000`. `.env.example` is a template of the
environment variables below; this service reads real environment variables (it does not load
`.env` automatically), so export them or use `uv run --env-file .env python -m scanflow.main`.

Run the test suite with `uv run pytest`.

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `MODEL_DIR` | `./models` | Directory for lazily downloaded ONNX weights; the server creates/loads models here. |
| `QT_QPA_PLATFORM` | `offscreen` | Qt rendering backend. The config defaults to `offscreen`, and the image sets it explicitly. |
| `TRANSLATOR_PROVIDER` | `scanflow.translation.openai_adapter.OpenAICompatibleTranslator` | Import path of the translator provider. |
| `OPENAI_BASE_URL` | `https://api.openai.com/v1` | Base URL for the OpenAI-compatible chat-completions endpoint. |
| `OPENAI_MODEL` | `gpt-4o-mini` | Model name sent to that endpoint. |
| `OPENAI_API_KEY` | unset | API key for the default provider. Required for `200` from `/health`; never commit it. |
| `REQUEST_TIMEOUT_SECONDS` | `120` | Per-request wall-clock timeout (also used as the HTTP client timeout). |
| `MAX_UPLOAD_BYTES` | `20971520` | Maximum multipart Page size (20 MiB). |
| `HOST` | `127.0.0.1` | Uvicorn bind address, read by `src/scanflow/main.py` (not by `Config`). |
| `PORT` | `8000` | Uvicorn bind port, read by `src/scanflow/main.py` (not by `Config`). |

## Custom translator providers

Set `TRANSLATOR_PROVIDER` to the import path of a provider class, for example
`my_pkg.MyTranslator`. The module must be importable by the server process (installed into the uv
environment or present on `PYTHONPATH`). The class is constructed with the `Config` object and must
satisfy the `Translator` protocol in `scanflow.translation.protocol`:

- `translate(texts, *, source_lang, target_lang, extra_context=None) -> list[str]` — one translated
  string per input string, in the same order.
- `is_configured() -> bool` — used by `/health` to decide between `200` and `503`.

No core code changes are needed. For a no-network smoke test, use the bundled
`scanflow.translation.stub.StubTranslator` as the import path. API keys stay in the environment,
never in the repository.

## Font requirement for local runs

The Qt renderer needs **Noto Sans** and **Noto Naskh Arabic** installed as system fonts for English
and Arabic text; font binaries are not committed to this repository. On Debian/Ubuntu:

```bash
sudo apt-get install -y fonts-noto-core
fc-list | grep -E 'Noto Sans|Noto Naskh Arabic'
```

`fonts-noto-core` provides both families. Choose similar OS packages on other platforms. Without
them, translated text may render with missing glyphs or fall back to an unrelated font.

## Manual real-weight verification

Tests and the API smoke test use stubs; they do not validate public model weights. Before a release
that will run real weights, manually verify each stage on a machine with the weights downloaded
into `MODEL_DIR`:

- **RT-DETR** — `detector-v4-s_int8.onnx` detects Bubbles and Text blocks.
- **OSD** — the LSTM script detector maps Latin/Han/Japanese_vert to `en`/`zh`/`ja` when
  `source_lang` is omitted.
- **PPOCR** — Latin and Han routing, including the PP-OCRv6 small recognizer and the large Japanese
  free-text override to PPOCR-ja.
- **MangaOCR** — the mobile ONNX model handles Japanese Text blocks.
- **LaMa** — `lama-manga-dynamic.onnx` erases the original text before rendering.

See [docs/manual-verification.md](docs/manual-verification.md) for the detailed checklist. This is
a documented manual check, not a CI gate.

## Docker

Docker is a **deployment artifact only** and is **not tested locally**. The image installs the Noto
fonts, sets `QT_QPA_PLATFORM=offscreen`, binds to `0.0.0.0:8000`, and starts the same
`python -m scanflow.main` entry point; weights are downloaded lazily into the `/models` volume. The
API key is supplied at run time and is never baked into the image.

```bash
docker build -t scanflow-server .
docker run --rm -p 8000:8000 -e OPENAI_API_KEY -v "$PWD/models:/models" scanflow-server
```
