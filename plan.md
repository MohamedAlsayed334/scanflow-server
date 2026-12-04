# Plan: scanflow-server v2 Roadmap & Architecture

## Status Summary (v1 Shipped)

v1 of `scanflow-server` is implemented and verified on `main`:

- **Synchronous HTTP API**: `GET /health` and `POST /translate-image` (PNG/JPEG/WebP up to 20 MB, resized to `<=1600 px` on the long side, 120s hard wall-clock budget).
- **CPU-only ONNX Pipeline** (one stage loaded at a time to fit ~800 MiB free RAM):
  1. Decode, validate, and resize Page (`detection/page_detection.py`).
  2. Bubble + Text block detection via RT-DETR ONNX (`detector-v4-s_int8.onnx`).
  3. Script detection via OSD LSTM (`osd_lstm.onnx`) when `source_lang` is omitted (`en`, `zh`, `ja`).
  4. Script-routed OCR (`PPOCR-en`, `PPOCR-zh` PP-OCRv6 small, `MangaOCR` mobile ONNX, and `PPOCR-ja` for large Japanese Free text).
  5. Translation via the `Translator` protocol (default OpenAI-compatible REST adapter, or custom import path via `TRANSLATOR_PROVIDER`).
  6. Text mask generation + LaMa ONNX inpainting (`lama-manga-dynamic.onnx`).
  7. Offscreen Qt rendering (`QT_QPA_PLATFORM=offscreen`) with bubble-aware word wrap, outlines, rotation, and Arabic RTL shaping, returning PNG with `X-Detected-Source-Lang` and `X-Text-Block-Count`.
- **Verification**: Offline unit + stubbed end-to-end API suite (`pytest`) and `ruff` linting, plus the real-weight checklist in [docs/manual-verification.md](docs/manual-verification.md).

Terminology follows [GLOSSARY.md](GLOSSARY.md); module reuse follows [ADR-0001](docs/adr/0001-adapt-scanflow.md).

---

## Phase 0: Repository Cleanup, Ergonomics & Documentation (Current Focus)

Before building v2 features, clean up the structure, usability, and docs so the server is easy to run, understand, and extend:

1. **Package & Architecture Cleanup**
   - Separate orchestration (`src/scanflow/pipeline/`) from inpainting domain logic (`src/scanflow/inpainting/`): move `pipeline/inpainting.py` and `pipeline/inpainting_boxes.py` into `inpainting/` (`handler.py` and `boxes.py`), leaving `pipeline/inpainting_stage.py` as the thin pipeline stage adapter.
   - Make `MODEL_DIR` resolution dynamic at runtime (`get_models_dir()` / `get_model_path()`) instead of freezing `models_base_dir` at module import time.
2. **Server Ergonomics & OpenAPI Polish**
   - Add a `scanflow-server` console script entry point in `pyproject.toml` alongside `python -m scanflow.main`.
   - Support `--host`, `--port`, `--env-file`, `--stub`, and `--reload` flags, plus optional `.env` auto-loading without overriding explicit environment variables.
   - Enrich `/docs` (Swagger UI / OpenAPI) with parameter descriptions, response header docs, status code documentation, and a typed `/health` schema.
3. **Complete User & Developer Documentation**
   - Make [README.md](README.md) a clear, friendly quickstart (stub mode, OpenAI mode, Docker, first request).
   - Add [docs/server-manual.md](docs/server-manual.md) (installation, fonts, `.env`, running the server, model cache, custom providers, troubleshooting).
   - Add [docs/api-reference.md](docs/api-reference.md) (`curl`, Python, and JS request examples, headers, error codes).
   - Add [docs/architecture.md](docs/architecture.md) (pipeline diagram, module map, memory lifecycle).
   - Keep [docs/manual-verification.md](docs/manual-verification.md) as the manual real-weight release gate.

---

## v2 Roadmap (Implemented on `main`)

All v2 features preserve the core runtime invariants: **CPU-only ONNX Runtime**, **single-stage model residency** (~800 MiB RAM cap), **no partial PNGs on failure**, and **offline stubbed CI tests**.

### v2.1 — CLI Helper & Full `.env` Ergonomics
- **Goal**: Make local development, testing, and scripted usage effortless.
- **Scope**:
  - Built-in `.env` loading across CLI and server entry points (explicit environment variables always win).
  - Client/utility CLI (e.g., `scanflow-translate`) to submit Pages to a running server or run a local single-page check in stub/real mode without hand-crafting `curl` flags.
  - Pre-flight check command (`--check` / `doctor`) verifying fonts (`Noto Sans`, `Noto Naskh Arabic`), provider configuration, and `MODEL_DIR` writeability.

### v2.2 — Async Job Queue API
- **Goal**: Remove the 120-second synchronous HTTP wall-clock timeout for slow CPU Pages and allow clients to poll safely.
- **Scope**:
  - Keep `POST /translate-image` working for synchronous callers.
  - Add async job endpoints:
    - `POST /v2/jobs` — validate upload and enqueue a translation job; return `202 Accepted` with `job_id` and status URL.
    - `GET /v2/jobs/{job_id}` — return job state (`queued`, `running`, `completed`, `failed`, `cancelled`), current pipeline stage, timestamps, and error detail on failure.
    - `GET /v2/jobs/{job_id}/result` — return the finished PNG with `X-Detected-Source-Lang` and `X-Text-Block-Count` headers.
    - `DELETE /v2/jobs/{job_id}` — cancel a queued job or clean up finished artifacts.
  - Bounded single-worker execution queue (one Page at a time so CPU memory stays within ~800 MiB) with configurable job TTL and disk/memory store cleanup.

### v2.3 — Batch & Multi-Page Translation
- **Goal**: Translate multi-page comic chapters cleanly without exhausting RAM.
- **Scope**:
  - Accept multi-file uploads or `.zip`/`.cbz` archives in an async batch job (`POST /v2/batches` or multi-Page job payload).
  - Track per-Page progress (`completed_pages / total_pages`) and isolate per-Page errors without losing already-completed Pages (or fail-fast mode via request option).
  - Process Pages strictly sequentially, releasing ONNX sessions between stages and between Pages.
  - Optional shared chapter/page context (`extra_context`) and return translated Pages as a `.zip`/`.cbz` archive.

### v2.4 — Cross-Engine OCR Retry & Expanded Languages
- **Goal**: Improve OCR recall on difficult typography and broaden supported source/target languages.
- **Scope**:
  - **Confidence-aware OCR retry**: Preserve and evaluate OCR confidence scores where available; when a Text block yields empty text or low confidence, retry with the secondary OCR engine/script fallback before dropping the block.
  - **Expanded languages**: Evaluate and expose additional source languages already supported by PPOCR (`ko`, `ru`, additional Latin scripts) and additional target languages in the public contract (including exposing vertical CJK rendering when `zh`/`ja` targets are enabled).
  - **Structured translation batching**: Optional context-window / glossary hints per batch to keep character names and terms consistent across Text blocks and Pages.

---

## Guardrails & Non-Goals

- **No runtime dependency on the sibling `scanflow/` folder**: keep `scanflow-server` 100% standalone.
- **No GPU requirement**: all inference paths remain CPU ONNX Runtime.
- **No weights, fonts, or API keys committed**: models live in `MODEL_DIR`, fonts come from OS packages, secrets come from env / `.env`.
- **Docker remains a deployment artifact**: CI verifies offline with `pytest` and `ruff`; real weights are checked via [docs/manual-verification.md](docs/manual-verification.md).
