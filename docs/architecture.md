# Architecture

`scanflow-server` is a synchronous, CPU-only pipeline wrapped in a small FastAPI application. This
document explains the request flow, the memory lifecycle that keeps the service small, the package
layout, and how the offline test suite replaces model-bearing stages. The public contract is in
[api-reference.md](api-reference.md); operation details are in [server-manual.md](server-manual.md).

## End-to-end pipeline

```mermaid
flowchart TD
    A["Client sends POST /translate-image with one Page"] --> B["Validate target_lang, source_lang, and upload"]
    B --> C["Decode PNG, JPEG, or WebP; convert to RGB; resize if long side exceeds 1600 px"]
    C --> D["Detect Text blocks with RT-DETR"]
    D --> E{"source_lang supplied?"}
    E -- "yes" --> F["Use the supplied Source language"]
    E -- "no" --> G["Detect Script per Text block with the OSD LSTM"]
    G --> F
    F --> H["OCR each Text block with the Script-routed engine"]
    H --> I["Translate non-empty source text with the configured Translator"]
    I --> J["Generate text masks and erase original glyphs with AOT (default) or LaMa"]
    J --> K["Auto-install requested font if missing and render text with offscreen Qt"]
    K --> L["Encode PNG and return it with Source language, Text block count, model, and font headers"]
```

## Stage-by-stage walkthrough

### 1. Request validation and Page preparation

`src/scanflow/app.py` checks the multipart fields before any model runs:

- `target_lang` must be `en` or `ar`.
- `source_lang`, when present, must be `en`, `zh`, or `ja`.
- The upload must be non-empty, within `MAX_UPLOAD_BYTES`, and decodable as PNG, JPEG, or WebP.
- The decoded Page is converted to RGB and, if its long side exceeds `1600 px`, scaled down
  proportionally with Lanczos resampling.

`detection/page_detection.py` owns this decoding and sizing logic. A Page with no detected Text
blocks stops the request with `422` before OCR, translation, inpainting, or rendering runs.

### 2. Text block detection and Source language resolution

`detection/processor.py` drives the RT-DETR-v2 ONNX detector
(`detection/rtdetr_v2_onnx.py`, weights `detector-v4-s_int8.onnx`). It finds both Bubbles and Text
blocks and produces `TextBlock` objects.

If `source_lang` was supplied, it is used directly and the OSD model is skipped. Otherwise
`detection/script_detection.py` runs the OSD LSTM (`osd_lstm.onnx`) on each Text block, and the
area-dominant Script determines the Source language: Latin maps to `en`, Han to `zh`, and
Japanese to `ja`. The resolved value is later returned as `X-Detected-Source-Lang`.

Both the detector and the OSD session are released before OCR starts: the detector through the
`release_detection` hook in `pipeline/translation_pipeline.py`, and the per-request script detector
through its own `close()` in a `finally` block.

### 3. OCR

`ocr/processor.py` fills each Text block's `text` field. It routes by Source language and Script:

- English/Latin text uses the PPOCR English recognizer.
- Chinese/Han text uses PPOCR with the PP-OCRv6 small recognition model.
- Ordinary Japanese text uses the MangaOCR mobile ONNX model.
- Large Japanese Free text is overridden to PPOCR-ja.
- Korean, Cyrillic, and other Latin languages have factory buckets, but the public `source_lang`
  contract currently exposes only `en`, `zh`, and `ja`.

`ocr/factory.py` caches engines only within the OCR stage. The `release_ocr` hook closes that cache
immediately after the stage returns.

### 4. Translation

`pipeline/translation_pipeline.py` keeps only Text blocks with non-empty OCR text, calls the
configured `Translator` once with all source strings, and requires exactly one translation per
input, in the same order. `translation/factory.py` loads the provider named by
`TRANSLATOR_PROVIDER`; the default is `OpenAICompatibleTranslator`, with `StubTranslator` available
for offline runs. The pipeline assigns each translation back to its Text block.

Translation happens before inpainting so a provider failure can abort the request without touching
the Page. The provider is closed after the call when it exposes `close()`.

### 5. Erasing the original text

`pipeline/inpainting_stage.py` builds a mask from the Text blocks' text and translation geometry,
then calls `inpainting/handler.py`. The handler first attempts fast colour-based cleanup for Bubble
interiors. If residual mask pixels remain, it loads the selected inpainting ONNX model—`AOT`
(`inpainting/aot.py`, `aot.onnx`, ~23 MB default) or `LaMa` (`inpainting/lama.py`,
`lama-manga-dynamic.onnx`, ~197 MB)—and inpaints either merged patches or the full image based on an
estimated cost comparison. Mask merging lives in `inpainting/boxes.py`, the model interface in
`inpainting/base.py`, and the small config/strategy types in `inpainting/schema.py`.

The inpainting session is created for this stage only and is closed in the stage's `finally` block
before rendering begins.

### 6. Rendering

`rendering/compositor.py` renders translated text onto the cleaned Page with offscreen Qt.
`rendering/fonts.py` resolves `font_family` (`auto` picks `Noto Naskh Arabic` for Arabic or
`Noto Sans` for Latin, or an explicit preset/custom family) and, when `AUTO_INSTALL_FONTS=true`,
downloads and registers missing `.ttf` files into `$MODEL_DIR/fonts` via
`QFontDatabase.addApplicationFont`. The compositor then wraps text inside each Text block, fits the
font size, handles rotation and vertical CJK layout, applies outlines, and uses right-to-left
layout for Arabic. The result is encoded as an RGB PNG.

The renderer is closed in a `finally` block; the shared `QApplication` remains available across
requests because creating it per request is expensive and it does not hold model weights.

### 7. Response

The API returns the PNG with `X-Detected-Source-Lang` and `X-Text-Block-Count`. The count is the
number of Text blocks actually rendered, so blocks with empty OCR text or empty translations are
excluded. Failures return `400`, `422`, or `504` and never a partial PNG.

## Why every stage releases its ONNX session immediately

The design target is roughly **800 MiB of free RAM** on CPU-only hosts. RT-DETR, OSD, the PPOCR
recognizers, MangaOCR, and LaMa are not kept resident together. The pipeline runs stages
sequentially and, for every model-bearing stage, calls a release hook in a `finally` block:

| After stage | Released through |
|---|---|
| Detection / Script detection | `release_detection` plus `ScriptDetector.close()` |
| OCR | `release_ocr` |
| Inpainting | `InpaintingHandler.release()` via the stage |
| Rendering | per-render `ImageSaveRenderer.close()` |
| Whole request | `cleanup` / `release_models()` as a final safety net |

This keeps peak memory near one model plus the Page buffers, prevents a failed stage from leaking a
session, and makes consecutive requests predictable. It also means the **first** request is slower:
weights download lazily into `MODEL_DIR`, and each stage initializes its session on demand.

## Package and directory map

### Why `src/scanflow/` + top-level `public/`?

`scanflow-server` follows the standard Python **`src` packaging layout** (`[tool.hatch.build.targets.wheel] packages = ["src/scanflow"]` in `pyproject.toml`):

1. **Import safety (`src/scanflow/`):** Keeping Python package source under `src/` prevents accidental editable/local directory shadowing when running `pytest` or CLI tools from the repo root, ensuring tests validate the installed package rather than loose root modules. `scanflow` is the Python import namespace (`from scanflow.app import create_app`).
2. **Static web UI separation (`public/`):** Browser assets (`public/index.html`, `public/styles.css`, `public/app.js`) live at the repository root alongside `docs/`, `tests/`, and `models/` instead of mixed into Python source packages, keeping backend Python code cleanly separated from frontend HTML/CSS/JS while FastAPI mounts `public/` at `/` and `/static`.

```text
public/                      Built-in Admin Studio HTML/CSS/JS served at / and /admin
├── index.html               Admin-password login, sidebar, Studio, Endpoint explorer, Docs, Settings
├── styles.css               Sidebar layout, cards, forms, responsive breakpoints
└── app.js                   Session-aware API client, request runner, snippets, diagnostics

src/scanflow/
├── __init__.py              Package version
├── app.py                   FastAPI app, CORS, admin session auth, /v1 and /v2 APIs
├── preflight.py             Startup/CLI environment & font checks
├── jobs.py                  Single-Page async job queue (/v2/jobs)
├── batches.py               Multi-Page / .zip / .cbz batch processor (/v2/batches)
├── client_cli.py            scanflow-translate CLI client
├── config.py                Config.from_env() and .env file loading
├── main.py                  scanflow-server CLI and uvicorn launcher
├── languages.py             Public Source and target language sets
├── pipeline/
│   ├── translation_pipeline.py  Stage orchestration, timeout, cleanup, result
│   └── inpainting_stage.py      Thin erase stage adapter over inpainting/
├── detection/
│   ├── page_detection.py    Upload decode, resize, Text block prep
│   ├── processor.py         High-level TextBlockDetector
│   ├── rtdetr_v2_onnx.py    RT-DETR-v2 ONNX detector
│   ├── script_detection.py  OSD LSTM Script detection
│   ├── factory.py           Detection engine factory and release
│   ├── base.py              Detection engine interface
│   ├── backend.py           CPU ONNX backend selection
│   ├── heuristic_lines/     Text-line geometry and direction helpers
│   ├── utils/               Bubble, content, geometry, slicer, text-line helpers
│   └── font/                Foreground colour extraction for text crops
├── ocr/
│   ├── processor.py         Script/Source-language routing and OCR stage
│   ├── factory.py           OCR engine factory and release
│   ├── base.py              OCR engine interface
│   ├── ppocr/               PPOCR detection, recognition, pre/postprocessing
│   └── manga_ocr/mobile/    MangaOCR mobile ONNX engine
├── translation/
│   ├── protocol.py          Translator protocol and TranslationError
│   ├── factory.py           Import-path provider loader
│   ├── openai_adapter.py    Default OpenAI-compatible provider
│   └── stub.py              Deterministic offline provider
├── inpainting/
│   ├── handler.py           Mask cleanup, patch/full-image selection, AOT/LaMa switch
│   ├── boxes.py             Overlapping-box merge helpers
│   ├── aot.py               AOT ONNX wrapper (default, ~23 MB)
│   ├── lama.py              LaMa ONNX wrapper (~197 MB)
│   ├── base.py              InpaintModel base and high-resolution strategies
│   └── schema.py            Inpainting config and HDStrategy enum
├── rendering/
│   ├── fonts.py             Auto-installed Noto/Arabic font catalog and QFontDatabase registry
│   ├── compositor.py        Stage entry point, font choice, PNG encoding
│   ├── render.py            Bubble-aware wrapping and layout helpers
│   ├── save_renderer.py     Offscreen Qt image renderer
│   ├── text_item.py         Text item state and outline types
│   ├── hyphen_textwrap.py   Hyphenation-aware text wrapping
│   └── text/                Metrics, item properties, vertical CJK layout
├── imkit/                   Copied image-processing compatibility helpers
└── utils/
    ├── download.py          Model registry, SHA-256 checks, lazy downloads
    ├── download_file.py     Streaming download, retry, resume
    ├── paths.py             Dynamic MODEL_DIR resolution
    ├── model_release.py     Shared cached-engine teardown
    ├── textblock.py         TextBlock and geometry data
    ├── image_utils.py       Mask generation and Bubble clipping
    ├── inpainting.py        Inpainting image helpers
    ├── language_utils.py    Script and language mapping
    ├── onnx.py              ONNX session construction
    └── device.py            CPU provider selection
```

The copied algorithm modules retain upstream naming and layout; see
[ADR-0001](adr/0001-adapt-scanflow.md). New service code and documentation use the terms in
[GLOSSARY.md](../GLOSSARY.md).

## Testing architecture

Automated tests are **offline by design**: they use no weights, no network, no fonts, and no API key.

- `pipeline/translation_pipeline.py` defines `PipelineStages`, a bundle of callables for Page
  preparation, OCR, translation, erase, render, release hooks, and final cleanup. Tests replace
  those callables with deterministic stubs. This exercises ordering, header values, timeouts,
  release behavior, and error mapping without touching ONNX Runtime.
- `translation/stub.py` provides `StubTranslator`, which returns `"[<target>] <text>"` and reports
  itself configured. `--stub` selects it at runtime.
- `tests/` uses FastAPI's `TestClient`, temporary model directories, fake ONNX sessions, and
  synthetic Pages. `tests/test_translate_api.py` covers the success path, `400`/`422`/`504` paths,
  the hard wall-clock timeout, stage releases, and provider cleanup.
- Other test modules cover configuration and `.env` precedence, CLI flags, model path resolution,
  OCR routing and confidence handling, masks, TextBlock geometry, rendering layout, and an
  end-to-end stubbed API smoke test.

Run the gates with:

```bash
uv run python -m compileall -q src
uv run ruff check src tests
QT_QPA_PLATFORM=offscreen uv run pytest -q
```

Real model quality, fonts, checksum-matching weights, and Script-specific OCR behavior cannot be
validated offline. Those are covered by the manual checklist in
[manual-verification.md](manual-verification.md), which is a release gate rather than a CI job.
