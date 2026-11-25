# Adapt scanflow modules instead of rewriting or depending on them

We copy and edit the reusable detection, OCR, inpainting, and Qt rendering modules from the sibling
`scanflow/` reference repo into this standalone server, rather than reimplementing them or keeping
a runtime dependency on `scanflow/`. This preserves proven model wiring and layout behavior at the
cost of stripping GUI and Torch coupling from the copied code.

## Considered Options

- **Clean-room rewrite**: rejected because it would re-solve hard model plumbing and rendering details for no functional gain.
- **Runtime dependency on `scanflow/`**: rejected because the final repository must stand alone.
- **Copy and adapt**: chosen; the reference folder stays for consultation but is never imported.

## Consequences

- Copied code includes local helpers such as `imkit/`, the model downloader with its URLs and hashes, detection utilities, and Qt rendering files.
- GUI state (`QSettings`, project state, signals, batch/webtoon processors, tool-selection settings) and unused Torch paths are removed during adaptation. All model resolution is CPU-only ONNX Runtime.
- Copied algorithm modules keep upstream identifiers (`image`, `box`, `speech bubble`, `text_free`) where renaming would add risk. New service code, APIs, and tickets follow `GLOSSARY.md` verbatim.
- Model storage is configured by server environment variables instead of the `Scanflow` user-data directory.
