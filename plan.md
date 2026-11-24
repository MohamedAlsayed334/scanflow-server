# Plan: Image-to-Image Translation Server

## Context

Build a backend server that accepts a comic/manga page image and returns the same page with the
original text removed and the translated text rendered in its place. The cloned `scanflow/` repo
is a reference only: use it to learn which models and algorithms work, copy and adapt the parts
that save work, and keep the final repository standalone. Nothing in this plan depends on the
scanflow folder at runtime.

This plan was produced by a `grill-me` interview. It is the input for `grill-with-docs`, which
will turn it into specs and tickets. No code has been written and nothing has been deleted.

## Decisions

| # | Decision |
|---|---|
| 1 | Full clean + render: erase original text (inpainting), draw translation in place. No text-only output, no plain overlay. |
| 2 | CPU-only, Python 3.12 venv. Models loaded one stage at a time to fit ~800 MB free RAM. Input capped at 1600 px long side. Docker is a deployment artifact only; not tested locally (Docker is not installed). |
| 3 | Synchronous API in v1: `POST` image, wait, receive PNG. 120-second timeout. Async job queue is a v2 ticket. |
| 4 | Source languages: English, Chinese, Japanese. Target languages: English, Arabic. |
| 5 | `source_lang` is an **optional** request parameter. If provided, use it directly; if omitted, detect it. |
| 6 | Translation is behind a provider-agnostic interface; one OpenAI-compatible REST adapter ships in v1. Other providers are later adapters. |
| 7 | All rendering cases are in v1: bubble-aware fitting, outlines, rotated boxes, vertical CJK, and Arabic RTL/shaping. |
| 8 | Specs/tickets will live in GitHub, but not now. The plan stays in conversation/local file until the user creates the repo, then `grill-with-docs` runs on it. |
| 9 | The user creates the repository; no repo is initialized by this plan. |
| 10 | Reuse rule (supersedes earlier clean-room proposal): copy and edit scanflow source where it saves real work; the resulting repo must stand alone with no runtime dependency on `scanflow/`. |
| 11 | Keep the `scanflow/` folder as reference. Its deletion is deferred to the user. |

## Rendering stack (matching the reference)

Scanflow uses PySide6/Qt, and we adopt the same approach:

- `QTextDocument` + word-wrap logic for font-size fitting and line layout.
- Custom `VerticalTextDocumentLayout` (a `QAbstractTextDocumentLayout`) for vertical CJK text.
- `TextBlockItem` (`QGraphicsTextItem`) with `Qt.LayoutDirection.RightToLeft` for Arabic; Qt itself handles bidi/text shaping, so no `arabic-reshaper` is needed.
- Outline rendering via a cloned document painted with `QPainter`.
- `ImageSaveRenderer` (`QGraphicsScene` + `QPixmap`) composites the cleaned image and text items into the final image.
- Server runs with `QT_QPA_PLATFORM=offscreen`; Noto Sans / Noto Naskh Arabic fonts must be installed.

## Service contract

- `POST /translate-image`
  - multipart fields: `file` (image), `target_lang` (required: `en` | `ar`), `source_lang` (optional: `en` | `zh` | `ja`), `extra_context` (optional).
  - response: `image/png`, with headers reporting detected source language and block count.
- `GET /health`: model and provider readiness.
- Errors: `400` invalid input, `422` no text detected, `504` timeout/translation failure.

## Pipeline (all stages in v1)

```
image upload
  → decode + resize (long side <= 1600 px)
  → bubble + text detection (RT-DETR-v2 ONNX)
  → script detection (only when source_lang omitted) → EN / ZH / JA
  → OCR routing: Latin -> PPOCR-en, Han -> PPOCR-zh, Kana -> MangaOCR
                  retry with another engine when confidence is low
  → translation through provider interface -> EN / AR text
  → text mask -> LaMa ONNX inpainting
  → Qt renderer: fitting, outlines, RTL Arabic, vertical CJK, rotated boxes
  → PNG response
```

## Reuse strategy

- **Public model weights:** RT-DETR-v2, PPOCRv5, MangaOCR, OSD script detector, LaMa.
- **Adapted from scanflow:** detection/OCR engines and factories, script detector, textblock data
  model, mask utilities, inpainting handler, `pyside_word_wrap`, `VerticalTextDocumentLayout`,
  `TextBlockItem`, `ImageSaveRenderer`.
- **New code:** FastAPI app, orchestration service, env-based config, translator interface and
  adapter, request validation, error handling, tests.
- The adapted files are copied into the new repository and edited to remove GUI coupling. No
  import from or path reference to `scanflow/` remains.

## Runtime constraints

- ~2 CPUs, ~1.9 GiB RAM (~800 MiB free), 2 GiB swap, 81 GiB disk free.
- Python 3.12 virtualenv via `uv`; ONNX Runtime on CPU; `QT_QPA_PLATFORM=offscreen`.
- Models downloaded at first start, loaded one stage at a time, released after use.
- No GPU, no local Docker testing.

## Accepted tradeoffs

- A page may take 30–120 seconds; no async queue in v1.
- Output quality depends on public model weights and installed fonts.
- Vertical CJK rendering is in scope because it was explicitly requested, even though EN/AR
  targets will not exercise it yet.
- The concrete translation provider and API key are chosen later; only the interface is fixed.

## Remaining unknowns and owners

- **User:** repository name/creation, GitHub specs and tickets, translation provider + key, when
  to delete the scanflow reference folder.
- **Implementation owner:** font packaging, memory-safe model lifecycle, failure behavior, tests.

## Next steps

1. User creates the repository.
2. Run `grill-with-docs` on this plan to produce specs and tickets.
3. Implement tickets in phase order against the specs.
4. Delete the reference repo only when the user decides.
