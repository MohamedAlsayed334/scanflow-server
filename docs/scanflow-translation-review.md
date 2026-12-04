# Audit of `backend/scanflow` translation path

This note summarizes concrete bugs found while auditing the translation stage of the sibling
desktop project (`/home/ubuntu/mohamed/backend/scanflow`) and explains how `scanflow-server` avoids
or fixes them.

## Summary of issues found in `backend/scanflow`

1. **Greedy regex & silent JSON failure (`modules/utils/translator_utils.py`, lines 59, 68, 71–72)**
   - `get_raw_translation()` / `set_texts_from_json()` uses `match = re.search(r"\{[\s\S]*\}", json_string)`,
     which greedily matches from the first `{` to the last `}` even if the LLM adds commentary with
     braces before or after the JSON object.
   - When `match` is missing or invalid, lines 71–72 print `"No JSON found..."` and return silently,
     leaving `blk.translation` unset without raising an actionable error.
   - `blk.translation = translation_dict[block_key]` (line 68) does not validate that the parsed value
     is a `str` (a `null` or number value causes `.strip()` crashes downstream).

2. **Duplicated formatting loops & destructive casing (`modules/utils/translator_utils.py`, lines 74–96)**
   - `set_upper_case()` (lines 74–84) and `format_translations()` (lines 86–96) duplicate the same
     iteration and case-normalization logic.
   - When `upper_case=False`, line 82 calls `translation.lower().capitalize()`, destroying proper
     nouns, acronyms, and mid-sentence capitalization (and affecting non-Latin scripts unnecessarily).

3. **Dead `preprocess_text`, hardcoded CJK system prompt, and docstring drift**
   - `modules/translation/base.py` (lines 41–63) defines `preprocess_text()`, which `BaseLLMTranslation`
     does not invoke in its translation flow.
   - `modules/translation/base.py` (`get_system_prompt()`, lines 125–131) injects a Korean/Japanese
     pronoun rule (`NEVER USE 당신, 그녀, 그 or its Japanese equivalents`) regardless of whether the
     source/target pair is CJK-to-English or e.g. English-to-Arabic.
   - `modules/translation/llm/base.py` (lines 59, 81–87): `user_prompt = f"{extra_context}\nMake the translation..."`
     emits a leading blank newline when `extra_context` is empty, and `encode_image(self, image, ext=".jpg")`
     has a docstring claiming `.png` is the default.

4. **Provider crashes & compatibility gaps (`modules/translation/llm/gpt.py`, lines 39, 64, 95)**
   - Line 64 calls `self.encode_image(image)` without guarding `image is None` when
     `img_as_llm_input` is enabled, even though `Translator.translate(..., image=None)` allows `None`.
   - Line 95 sends `"max_completion_tokens": self.max_tokens`, which fails on older or custom
     OpenAI-compatible routers that only accept `max_tokens`.
   - Line 39 imports `PROVIDER_DEFAULTS` from `modules.utils.test_api` at runtime, coupling production
     code to a test helper module.

5. **Uncached/null guard bug (`pipeline/translation_handler.py`, lines 100–101)**
   - When copying cached translations back onto blocks (`all_blocks_copy`), line 101 assigns
     `blk.translation = cached_translation` without guarding `cached_translation is None`, which can
     trigger `.strip()` `AttributeError` failures later in rendering/formatting.

## How `scanflow-server` handles translation

- **Strict JSON array contract with fence stripping (`src/scanflow/translation/openai_adapter.py`)**:
  `OpenAICompatibleTranslator` sends a JSON array of input strings and requires a JSON array of
  translated strings matching the exact count and order, strips optional Markdown code fences
  (` ```json ... ``` `) emitted by routers like 9router / `big-pickle`, validates string types,
  and raises `TranslationError` on mismatches instead of failing silently.
- **Language-aware system prompts without CJK leakage**: Prompts specify clear target language
  names (e.g. Arabic, English, Korean, Japanese) without hardcoded CJK pronoun rules when translating
  other language pairs.
- **Optional glossary & extra context cleanly scoped**: Both `/translate-image` and `/v2/*` attach
  `extra_context` and `glossary` only when non-empty.
- **Auto-installed Arabic & Latin fonts (`src/scanflow/rendering/fonts.py`)**: Missing Noto/Arabic
  fonts (`Noto Sans`, `Noto Naskh Arabic`, `Noto Kufi Arabic`, `Cairo`, `Amiri`) are downloaded to
  `$MODEL_DIR/fonts` and registered in Qt automatically when `AUTO_INSTALL_FONTS=true`.
