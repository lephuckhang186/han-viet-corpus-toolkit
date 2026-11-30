# Hán–Việt Corpus Pipeline

A traceable, human-in-the-loop pipeline for building sentence-aligned Hán–Việt
corpora from historical PDFs and text files. The project covers source preservation,
OCR, text cleaning, sentence segmentation, multilingual alignment, manual review,
and four-column TSV/XLSX export.

The repository was developed for historical Vietnamese NLP, where degraded scans,
vertical Hán text, missing punctuation, explanatory translations, and incomplete
text versions make fully automatic alignment unreliable.

## What the project demonstrates

- Reproducible document processing with source hashes and immutable backups.
- OCR for Hán and Vietnamese with reading-order and polygon metadata.
- Review-assisted cleaning that flags suspicious text without silently rewriting it.
- Pluggable alignment using Levenshtein/Lab tools, CLC, and Bertalign fallback.
- Human approval gates before a candidate alignment becomes an export.
- Regression-tested notebook and Python workflows.

## Workflow

```mermaid
flowchart LR
    A[PDF scans / PDF text / TXT] --> B[1. Source preparation]
    B --> C{Source type}
    C -->|Image| D[2. OCR]
    C -->|Text layer or TXT| E[2. Text import]
    D --> F[3. Cleaning and review flags]
    E --> F
    F --> G[4. Sentence segmentation]
    G --> H[Alignment proposals]
    H --> I[5. Human review]
    I --> J[TSV / XLSX / notes]

    D -. PaddleOCR / VietOCR .-> D
    F -. Python rules + source lookup .-> F
    H -. Lab / CLC / Bertalign .-> H
    I -. review.json approval .-> I
```

| Stage | Code owner | Main tools | Output |
| --- | --- | --- | --- |
| 1. Source preparation | `hanviet_pipeline.source` | PDFium, Pillow, source hashing | Backups, regions, raw TXT |
| 2. OCR or import | `hanviet_pipeline.ocr` | PaddleOCR, VietOCR, PDF text extraction | OCR TXT and JSON metadata |
| 3. Cleaning | `hanviet_pipeline.cleaning` | Unicode rules, duplicate/encoding flags | Reviewed clean text by work |
| 4. Alignment | `hanviet_pipeline.alignment` | Levenshtein/Lab, CLC, Bertalign | Candidate links and review template |
| 5. Review and evaluation | `hanviet_pipeline.review` | Coverage checks, source comparison | Approved links and audit report |
| User interfaces | `hanviet_pipeline.interface` | CLI, Tkinter, Jupyter | Operator controls and previews |

See [ARCHITECTURE.md](ARCHITECTURE.md) for module ownership and dependency rules.

## Repository structure

```text
hanviet_pipeline/
  core/          shared configuration, models, storage, history
  source/        PDF operations, text import, workspace, region editing
  ocr/           OCR inventory, recognition, reading order, raw export
  cleaning/      review flags, cleaning decisions, clean-text export
  alignment/     segmentation, alignment backends, notebook orchestration
  review/        pilot comparison and alignment evaluation
  interface/     command-line and desktop interfaces
examples/        source-specific preparation configurations
notebooks/       production and experiment notebooks
tests/           focused regression tests
```

## Quick start

Python 3.11 or newer is required. Tkinter is needed for the desktop review tools.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install notebook pandas xlsxwriter tqdm
```

Install the optional semantic-alignment backend when CLC is unavailable:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-bertalign.txt
```

Launch Jupyter and open the demo notebook before the production notebook:

```powershell
.\.venv\Scripts\python.exe -m notebook
```

1. [`han_viet_pipeline_demo.ipynb`](notebooks/han_viet_pipeline_demo.ipynb) tests
   reading order, image size, OCR settings, character rules, and segmentation.
2. [`han_viet_pipeline.ipynb`](notebooks/han_viet_pipeline.ipynb) runs the full
   workflow from source preparation to reviewed export.

For Kaggle or Colab, set `PROJECT_ROOT` to the repository checkout. Use
[`authorize_google_drive.py`](notebooks/authorize_google_drive.py) only when a
refreshable Google Drive token is required.

## Configuration

Edit [`hanviet_pipeline/core/config.py`](hanviet_pipeline/core/config.py) to set the
registered topic code, known source paths, output root, work codes, and naming rules.
Per-source page ranges remain in the examples:

```powershell
.\.venv\Scripts\python.exe -m examples.prepare_ly_tran --info
.\.venv\Scripts\python.exe -m examples.prepare_van_sach --info
.\.venv\Scripts\python.exe -m examples.prepare_bac_su --info
.\.venv\Scripts\python.exe -m examples.prepare_hich_tuong_si --info
```

The source scripts are read-only with `--info`. `--prepare` creates workspace
folders and backups; `--check` verifies saved hashes. Running a source example
without arguments opens the desktop interface.

## Output contract

Outputs are grouped by work and text version, not by PDF page. A work may span
multiple pages, while one page may contain several works.

```text
san_pham/<TOPIC_CODE>_<WORK_CODE>/
  01_nguon/       immutable source backups and selected raw text
  02_ocr_tho/     OCR text and recognition metadata
  03_text_sach/   clean text split by work and text version
  04_dong_hang/   reviewed TSV/XLSX alignment exports
  05_quan_ly/     manifests, hashes, review records, and audit history
```

Final alignment tables keep four separate columns:

1. Hán
2. Phonetic reading (`Dịch âm`)
3. Meaning translation (`Dịch nghĩa`)
4. Poetry translation (`Dịch thơ`)

Empty cells represent a missing text version. The pipeline never invents a
translation. `[MASK]` marks an unreadable source character that requires review.

## Alignment strategy

- Hán–phonetic reading uses the Lab's Levenshtein-based aligner when configured.
- Hán–meaning translation uses cached CLC output when available.
- Bertalign can generate fallback proposals when CLC is unavailable.
- Poetry alignment is review-first because translations may merge, reorder, or
  paraphrase the source.
- Every automated link remains a proposal until `review.json` is approved.

Secrets are read from environment variables. Direct CLC requests require both
`CHO_GOI_CLC=True` and `CLC_API_KEY`; credentials are never stored in the repository.

## Verification

Run the focused regression suite and source smoke check from the repository root:

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m examples.prepare_ly_tran --info
```

The tests cover OCR reading order and polygons, clean-text review, legacy naming,
sentence offsets, reviewed export, notebook defaults, CLC fallback behavior, and
Bertalign review links.

## Data and reproducibility

Copyrighted PDFs, generated corpora, credentials, local model caches, and submission
artifacts are intentionally excluded from Git. The repository contains the pipeline,
configuration examples, documentation, and tests needed to reproduce the workflow
with authorized source material.
