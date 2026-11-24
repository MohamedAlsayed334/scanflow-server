# Comic Page Translation

A service that takes one comic or manga page, removes its original text, and renders translated
text in the resulting empty spaces.

## Page and text

**Page**:
A single comic or manga image treated as one translation unit.
_Avoid_: image, document, project

**Text block**:
One region of original text on a Page, either a Bubble or Free text.
_Avoid_: region, box, detection

**Bubble**:
A Text block enclosed by a drawn speech or thought container.
_Avoid_: balloon, speech bubble

**Free text**:
A Text block that is not enclosed by a Bubble, such as a caption or sound effect.
_Avoid_: caption, label, raw text

## Language

**Script**:
The writing system observed in a Text block, which can imply a Source language.
_Avoid_: OCR language, detected language

**Source language**:
The language of the original text on a Page, limited to English, Chinese, or Japanese.
_Avoid_: from language, input language

## Scope

New service code, APIs, and tickets use these terms verbatim. Copied algorithm modules retain
upstream identifiers (`image`, `box`, `speech bubble`) to preserve proven behavior; see ADR-0001.
