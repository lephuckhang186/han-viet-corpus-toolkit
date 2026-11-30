# Notebooks

Run the notebooks in this order:

1. [`han_viet_pipeline_demo.ipynb`](han_viet_pipeline_demo.ipynb) tests OCR
   parameters, reading order, character rules, and sentence boundaries on a small
   sample.
2. [`han_viet_pipeline.ipynb`](han_viet_pipeline.ipynb) runs the production workflow
   from source preparation to approved alignment export.

Every action that writes data or loads a large model has an explicit switch. Keep all
switches disabled in the committed notebook and enable only the current stage in a
working copy.

See the [project README](../README.md) for setup, architecture, output structure, and
verification commands.
