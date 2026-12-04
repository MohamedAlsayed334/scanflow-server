# Manual real-weight verification checklist

This is a **manual** checklist for a machine that already has the ONNX weights and system fonts.
It is **not** part of automated CI and performs no downloads: `pytest` uses stubbed stages and a
stub Translator, and must pass with an empty model directory. Never commit weights, font binaries,
or API keys.

## Preconditions

- Python 3.12 with `uv`, CPU-only ONNX Runtime, `QT_QPA_PLATFORM=offscreen`, and the installed
  project (`uv sync`).
- Noto Sans and Noto Naskh Arabic installed locally (`fc-list | grep -i "Noto Sans"` and
  `fc-list | grep -i "Noto Naskh"`). Fonts are a system requirement, not repository files.
- Models pre-staged under `$MODEL_DIR` (default `./models`), with checksums matching the registry in
  `src/scanflow/utils/download.py`:
  - `detection/detector-v4-s_int8.onnx` (RT-DETR)
  - `detection/script_id/osd_lstm.onnx`, `detection/script_id/osd_labels.json` (OSD)
  - `ocr/ppocr-v5-onnx/ch_PP-OCRv5_mobile_det.onnx` and the language recognition model/dict
    (`en_PP-OCRv5_rec_mobile_infer.onnx` + `ppocrv5_en_dict.txt`, or
    `ocr/ppocr-v6-onnx/PP-OCRv6_small_rec.onnx` + `PP-OCRv6_small_rec.txt`)
  - `ocr/manga-ocr-mobile-onnx/{encoder,decoder_init,decoder_step}.onnx`, `vocab.txt`
  - `inpainting/lama-manga-dynamic.onnx` (LaMa)
- Sample Pages (one each): English Bubbles, Chinese Free text, Japanese vertical text,
  Japanese large free text, a mixed-script Page, and a Page with no text.
- Offline provider for the check: `TRANSLATOR_PROVIDER=scanflow.translation.stub.StubTranslator`
  with no `OPENAI_API_KEY`. Do not use a real key for weight verification.

Start the server once for the whole checklist:

```bash
export QT_QPA_PLATFORM=offscreen MODEL_DIR=/path/to/prestaged/models
export TRANSLATOR_PROVIDER=scanflow.translation.stub.StubTranslator
uv run python -m scanflow.main
```

Record expected vs. observed for every row; a failed row blocks the release until diagnosed.

| # | Stage | Input | Expected observation | Observed / pass |
|---|---|---|---|---|
| 1 | Preflight | `GET /health` | `200`, `models: not_loaded`, `provider: configured`; no weights loaded at startup | |
| 2 | RT-DETR | English Bubble Page | Bubbles and Text blocks found; `X-Text-Block-Count` equals the number of Text blocks with readable text; no low-confidence Text blocks (below 0.3) drawn | |
| 3 | RT-DETR | Chinese Free text Page | Free text detected without a Bubble; translated text lands inside the original Free text area | |
| 4 | OSD | Same page with `source_lang` omitted | `X-Detected-Source-Lang` is `en` for Latin, `zh` for Han, `ja` for Japanese_vert | |
| 5 | OSD | Same Japanese page with `source_lang=en` | Header reports `en`; OSD is bypassed, so a deliberately Latin-dominant page does not flip the header | |
| 6 | PPOCR-en | English Page | Latin text recognized; recognition confidence appears in debug logs and never triggers a retry | |
| 7 | PPOCR-zh | Chinese Page | Han text recognized with the PP-OCRv6 small recognition model; no spaces inserted between Han characters | |
| 8 | PPOCR-ja | Japanese Free text taller than 30% or wider than 50% of the Page | Routed to PPOCR-ja (recognition model logged/observed as `ja`), not MangaOCR | |
| 9 | MangaOCR | Ordinary Japanese Text blocks | Recognized with the mobile ONNX model; no confidence score is emitted and no other engine is tried | |
| 10 | MangaOCR | Unavailable MangaOCR weights | Japanese Text blocks stay empty; the request still returns a Page with other text translated, with no cross-engine fallback | |
| 11 | LaMa | All pages above | Original glyphs are gone from the returned PNG; bubble interiors keep their original colour; translated text is drawn in the cleared area | |
| 12 | LaMa | Large Page with sparse text | CPU memory returns to its prior level after the response (ONNX sessions released); no weights remain loaded | |
| 13 | Rendering | Arabic target | RTL layout with shaped Arabic glyphs (compare `لا` with `ل ا`); no unshaped disconnected letters | |
| 14 | Rendering | Japanese target forced by the internal layout hook only | Vertical CJK layout fits inside the Bubble; public API still rejects `target_lang=zh`/`ja` | |
| 15 | Contract | Empty/corrupt/oversized upload, no-text Page, provider failure | `400`, `422`, `504` respectively; never a partial PNG; `504` also on a short `REQUEST_TIMEOUT_SECONDS` | |
| 16 | Health | Unset `OPENAI_API_KEY` with the default provider | `GET /health` returns `503` and `provider: unconfigured` | |

## Notes

- Keep the run fully offline; if a weight is missing or its checksum does not match, stop and
  provision it out of band rather than letting the server download it during verification.
- Automated tests cover configuration, Translator adapters, TextBlock, masks, OCR routing,
  rendering layout, and one stubbed end-to-end API smoke test. The checks above are the only place
  real weights, fonts, and script-specific recognition quality are exercised.
- After each request, verify no partial image is returned on failure and that the response headers
  match the number of Text blocks actually rendered.
