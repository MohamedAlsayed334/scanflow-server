# Plan: Image-to-Image Translation Server

## Context

Build a backend server that accepts a comic/manga page image and returns the same page with the
original text removed and the translated text rendered in its place. The sibling `scanflow/` repo
is a reference only: use it to learn which models and algorithms work, copy and adapt the parts
that save work, and keep this repository standalone. Nothing in this plan depends on the
`scanflow/` folder at runtime.

This plan was produced by a `grill-me` interview and refined by `grill-with-docs`. The refinements
below settle the remaining decisions and contradictions found by reading the reference code. Those
settled decisions (8, 9 and the corrections to OCR/health behavior) predate implementation, so this
file is the spec source of truth; implementation tickets that still show earlier wording are stale
and must be reconciled to it.

## Decisions

| # | Decision |
|---|---|
| 1 | Full clean + render: erase original text (inpainting), draw translation in place. No text-only output, no plain overlay. |
| 2 | CPU-only, Python 3.12 virtualenv via `uv`. Models are loaded one stage at a time to fit ~800 MB free RAM. Input is capped at 1600 px on the long side. Docker is a deployment artifact only; it is not tested locally. |
| 3 | Synchronous API in v1: `POST` image, wait, receive PNG. 120-second hard wall clock. Async job queue is a v2 ticket. |
| 4 | Source languages: English, Chinese, Japanese. Target languages: English, Arabic. |
| 5 | `source_lang` is an optional request parameter. If provided, use it directly; if omitted, detect it. |
| 6 | Translation is behind a provider-agnostic `Translator` interface. The default adapter is OpenAI-compatible and configured by env vars (base URL, model, key). Users can register custom providers by import path via `TRANSLATOR_PROVIDER=my_pkg.MyTranslator`, with no core code edits. The key is never stored in the repo. Tests use a stub provider. |
| 7 | All rendering cases are in v1: bubble-aware fitting, outlines, rotated boxes, vertical CJK, and Arabic RTL/shaping. Vertical CJK is covered by isolated layout tests that force a `zh` target internally; `zh`/`ja` are not added to the public API. |
| 8 | This repository (`MohamedAlsayed334/scanflow-server`) is the target repo. Specs and phase-ordered tickets are filed as GitHub issues with `gh`, using `ready-for-agent` labels and native blocked-by links. |
| 9 | Reuse rule: copy and edit scanflow source where it saves real work, including `imkit/`, the model downloader, detection utilities, and the Qt rendering files. Strip GUI/Torch coupling. The result stands alone with no runtime dependency on `scanflow/`. Recorded as ADR-0001. |
| 10 | Keep the `scanflow/` folder as reference. Deletion is deferred to the user. |
| 11 | Do not copy a `LICENSE` or `NOTICE` file into this repo (both repos are owned by the same author). |
| 12 | Canonical vocabulary is in root `GLOSSARY.md`: Page, Text block, Bubble, Free text, Script, Source language. Response headers are `X-Detected-Source-Lang` and `X-Text-Block-Count`; the count is text blocks actually rendered (blocks with empty OCR/translation excluded). |
| 13 | OCR follows scanflow exactly: route each text block by script (Latin → PPOCR-en, Han → PPOCR-zh, Japanese → MangaOCR mobile), with the large-Japanese-free-text override to PPOCR-ja. PPOCR confidences are discarded and MangaOCR emits no score; there is no cross-engine confidence retry in v1. |
| 14 | Failure contract: `400` for invalid input, `422` when no text is detected, `504` for timeout or translation failure, no partial image. Models are unloaded after each request. |
| 15 | Upload limits: PNG/JPEG/WebP up to 20 MB; long side auto-resized to ≤1600 px. Empty, corrupt, oversized, or other formats return `400`. |
| 16 | `GET /health` returns `200` with per-stage status (`models: not_loaded`, `provider: configured`) when the configured provider reports itself ready via `Translator.is_configured()`; otherwise `503`. The OpenAI-compatible adapter checks for its API key; custom providers decide their own readiness. |
| 17 | Acceptance bar: unit tests plus a stubbed end-to-end API smoke test (stub provider and stubbed heavy stages). Real-model verification is a documented manual check, not a CI gate. |
| 18 | Noto Sans and Noto Naskh Arabic are installed in the Dockerfile and documented as a system requirement for local runs. Font binaries are not committed. |
| 19 | Package layout is `src/scanflow/` with domain folders (`detection/`, `ocr/`, `inpainting/`, `rendering/`, `translation/`, `pipeline/`, `utils/`, `imkit/`). There is no `reuse/` folder and no `scanflow_server/` package nested inside `scanflow-server/`. This supersedes the earlier path in scaffold ticket #2. |

## Glossary

See `GLOSSARY.md` at the repo root. New service code, APIs, and tickets use those terms verbatim;
copied algorithm modules keep upstream identifiers to preserve proven behavior (see ADR-0001).

## Service contract

- `POST /translate-image`
  - multipart fields: `file` (image), `target_lang` (required: `en` | `ar`), `source_lang` (optional: `en` | `zh` | `ja`), `extra_context` (optional; passed to the translator, never rendered).
  - response: `image/png`, with headers `X-Detected-Source-Lang` and `X-Text-Block-Count`.
- `GET /health`: model and provider readiness as described in decision 16.
- Errors: `400` invalid input, `422` no text detected, `504` timeout/translation failure.

## Pipeline (all stages in v1)

```
image upload
  → decode + validate (PNG/JPEG/WebP, <=20 MB) + resize (long side <= 1600 px)
  → bubble + text detection (RT-DETR ONNX: detector-v4-s_int8.onnx, 640x640, conf 0.3)
  → script detection (only when source_lang omitted): OSD LSTM → Latin/Han/Japanese_vert → en/zh/ja
  → OCR routing: Latin -> PPOCR-en, Han -> PPOCR-zh (PP-OCRv6 small rec),
                  Japanese -> MangaOCR mobile ONNX,
                  large Japanese free text -> PPOCR-ja
  → translation through provider interface -> EN / AR text
  → text mask -> LaMa ONNX inpainting (lama-manga-dynamic.onnx)
  → Qt renderer (offscreen): fitting, outlines, RTL Arabic, rotated boxes, vertical CJK (test hook)
  → PNG response
```

## Reuse strategy

Adapted from scanflow: detection engines and factories (`modules/detection/`), OCR engines,
factories and processor (`modules/ocr/`), script detector, `TextBlock` data model, mask utilities,
inpainting handler and LaMa wrapper, `pyside_word_wrap`, `VerticalTextDocumentLayout` +
`metrics.py`, `TextBlockItem` + text item properties, `ImageSaveRenderer`, local `imkit/`, model
downloader and model URLs/hashes. Qt remains a rendering dependency with
`QT_QPA_PLATFORM=offscreen`.

New code: FastAPI app, orchestration service, env-based config, translator interface, OpenAI
adapter and custom-provider loader, request validation, error handling, and tests.

Runtime model paths come from an env-configurable model directory, never a hard-coded
`Scanflow` user-data directory. GUI-only code (`QSettings`, project state, signals, Torch paths,
batch/webtoon processors) is not copied.

## Runtime constraints

- ~2 CPUs, ~1.9 GiB RAM (~800 MiB free), 2 GiB swap, 81 GiB disk free.
- Python 3.12 virtualenv via `uv`; ONNX Runtime on CPU; `QT_QPA_PLATFORM=offscreen`.
- Models are downloaded lazily at first use, loaded one stage at a time, and released after use.
- No GPU, no local Docker testing.

## Accepted tradeoffs

- A page may take 30–120 seconds; no async queue in v1.
- Output quality depends on public model weights and installed fonts.
- Vertical CJK rendering is implemented and unit-tested in isolation but cannot be triggered by
  the public API, whose targets are `en`/`ar`.
- The concrete translation provider and API key are chosen later; only the interface and the
  OpenAI-compatible default adapter are fixed.
- No cross-engine OCR retry in v1; scanflow never implemented one.

## Remaining unknowns and owners

- **User:** concrete translation provider/model and API key; when to delete the `scanflow/`
  reference folder.
- **Implementation owner:** font packaging, memory-safe model lifecycle, failure behavior, tests.

## Next steps

1. Spec and phase-ordered tickets are filed in GitHub Issues.
2. Implement tickets in phase order against the spec.
3. Delete the reference repo only when the user decides.
