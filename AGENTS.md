# Hán–Việt corpus preparation

## Sources of truth
- Read `CONTEXT.md` (the user's saved teacher rules), the local `Guideline.pdf`
  when available, and `guideline/phancong.md` before changing corpus behavior.
  PDFs are local inputs and are not distributed in Git. Preserve these files.
- `notebooks/han_viet_pipeline.ipynb` runs the stages from source preservation to reviewed export.
  `notebooks/han_viet_pipeline_demo.ipynb` runs small trials and shares the production OCR and text rules.
- `data/` contains immutable input PDFs. Never overwrite, rename or move them.
- Group material by **work and text version**, not by PDF page. A work can have
  several regions/pages; a page can contain several works.
- Retain Hán, dịch âm, dịch nghĩa, dịch thơ as distinct versions of the same work.
  Missing versions must be recorded explicitly; never fabricate a translation.
- Keep source footnotes intact at this stage. Step 5 removes notes outside the
  Hán main content; do not silently rewrite source text during cropping.

## Ownership and structure
- `hanviet_pipeline/core/config.py`: known input names, output root, topic code and naming rules only.
- Each `examples/prepare_*.py` module is a source-specific example with its book ranges and instructions.
  The main notebook accepts per-work configuration with no member namespace.
- `hanviet_pipeline/`: stage-owned modules documented in `ARCHITECTURE.md`.
- The source examples cover Lý–Trần works 131–207 / PDF 187–366 and Văn sách
  14–18 / PDF 188–365.
  Bắc sứ follows the updated table in `phancong.md`: Việt PDF 32–61 and Hán
  PDF 49–101, with Vietnamese start/end boundaries in `examples/prepare_bac_su.py`. For this
  handoff, keep large page crops grouped as the assigned part of each volume;
  do not split columns/paragraphs or extend to Hán 102. These ranges are
  **not** a translation mapping. Hịch is a shared review example.
- Latest user correction: Bắc sứ Việt is PDF Text, handed over as raw TXT
  source in step 3. Retain footnotes, indices, page numbers, source glyphs
  and line breaks. The older 30 cropped Việt PNGs are auxiliary previews,
  not the current submission; their prior footer trimming must not drive TXT.
- New per-work output belongs in `san_pham/<MA_DE_TAI>_<MA_TAC_PHAM>/`.
  Use an explicit legacy root and member when reading old manifests or alignment reviews.
- Read the current topic code from `hanviet_pipeline/core/config.py`; preserve the user's setting.
- This directory is a Git repository. Preserve existing work and the user's
  current branch; publish only when explicitly requested.

## Validation
- Python >=3.11 with Tkinter (Pillow 13 requires it). Dependencies are pinned in `requirements.txt`.
- `.venv/Scripts/python.exe -m unittest discover -s tests -v` runs focused tests.
- `.venv/Scripts/python.exe -m examples.prepare_ly_tran --check --output-root PATH` verifies saved hashes.
- The four `examples/prepare_*.py` entry points launch their GUI without arguments; `--info`
  is read-only; `--prepare` builds folders/backups; CSV plans preview by default.
- Source hashes, crop geometry, work assembly order, text boundaries and
  no-overwrite behavior need validation. Do not report a draft crop as complete.
- Export crops as PNG grouped by work/version, with optional raw TXT extraction.
  Do not generate or assemble cropped PDFs. Preserve original PDF backups and
  page/region order in the manifest.
- `source/regions.py` owns region edits/removal and review progress; `core/history.py`
  journals changed files and manifests for rollback/undo. Never modify source
  backups through edit/undo. Preserve legacy records without an `id` field.
- A source hash may be reused only within a process after full verification and
  while original/backup path, size, mtime and ctime match. `--check` stays a full
  hash verification. PDFium operations remain on the main thread.
- `complete` means a user confirmed a text version's coverage, not alignment or
  quota correctness. Invalidate it when that version's regions change.

## Bắc sứ submission update
- The user explicitly removed Hán PDF 57, 58, 63, 64, 71, 72, 79, 80, 91 and 92 from the delivered PNGs. Preserve them in the original PDF only; do not regenerate these 10 PNGs.
- Quyển 1 Hán PNGs are renumbered 0001–0034; keep the original pdfpXXXX suffix. Quyển 4 Hán stays 0001–0009.
- The current Việt handoff is two raw UTF-8 TXT files in 01_nguon/viet/dich_nghia/, grouped by the existing volume-part names. Use existing PDF text with only the assigned start/end selection, retaining footnotes and all source characters; no OCR, normalization, correction or paragraph joining. Preserve page boundaries as U+000C with an index in 05_quan_ly/nguon_tho_viet.json.
- The guideline technically describes PDF text extraction in step 4; saving this raw representation does not certify step 4/5 completion. Do not present 02_ocr_tho/viet or 03_text_sach/viet.txt as the current delivery. Previous processed exports remain recoverable in history.
- The Bắc sứ delivery contains 43 Hán regions. The historical
  `plans/trich_text_bac_su_viet.py` previews raw Việt TXT unless called with
  `--luu`. Use the configured PDF text stage for new entries.

- Viết code rõ và đơn giản. Ưu tiên mã dễ đọc.
