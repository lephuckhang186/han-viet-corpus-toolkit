# Architecture

## Design goals

The pipeline separates document processing by stage while preserving traceability
from every clean or aligned unit back to its source. Refactoring must keep source
PDFs immutable, retain text-version boundaries, and require explicit review before
export.

## Module ownership

| Package | Pipeline role | Responsibilities |
| --- | --- | --- |
| `core` | Shared foundation | Configuration, domain models, atomic storage, history |
| `source` | Stage 1 | PDF inspection, workspace state, text extraction, source selection, region replacement/removal |
| `ocr` | Stage 2 | Runtime detection, OCR inventory, model loading, reading order, raw OCR export |
| `cleaning` | Stage 3 | Review flags, source comparison, clean-text decisions, clean export |
| `alignment` | Stage 4 | Segmentation, boundary review, Lab/CLC/Bertalign proposals, table export |
| `review` | Stage 5 | Coverage checks and controlled comparison of alignment approaches |
| `interface` | Cross-cutting | CLI, Tkinter workspace, region panel, text review interface |

## Dependency direction

```text
interface ──> source ──> core
    │             │
    └──> alignment ──> core
             ▲
cleaning ────┘
review ──> cleaning + alignment
ocr ──> core
```

`core` does not depend on OCR, cleaning, alignment, review, or user interfaces.
Source preparation may use shared models and persistence. Higher stages can consume
lower-stage artifacts, but lower stages do not import notebook orchestration.

## Stable behavior

- Original source files are copied and hashed before processing.
- New artifacts use no-overwrite writes unless an explicit reviewed replacement is
  recorded in history.
- Corpus units are grouped by work and text version.
- Missing versions remain explicit; translations are never synthesized.
- OCR polygons, source paths, fingerprints, and work order remain available for
  review.
- Alignment candidates support 1–1, 1–n, n–1, and n–m links.
- An approved review with a matching fingerprint is required for final export.

## Refactor acceptance criteria

- Python package and module filenames use English names.
- Each module has one stage owner documented above.
- Production and demo notebooks have unique cell IDs and no stored outputs.
- The regression suite passes in a fresh Python process.
- Source examples retain `--info`, `--prepare`, and `--check` behavior.
