#!/usr/bin/env python
"""Builds phase_b_kaggle.ipynb from notebook_cells.py, with the helper scripts inside it so that the notebook is the only file to upload.

python kaggle/build_notebook.py          # scripts/bench_page_engines.py is taken from the local branch gpu-benchmark
"""

import json
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
# The versions the test suite passed with on the laptop. python-magic is left free: its Windows package is a different one.
CONSTRAINTS = """fastapi==0.168.0 uvicorn==0.56.0 python-multipart==0.0.34 PyMuPDF==2.2 Pillow==13.0.0 pydantic==2.14.4 pytest==9.2.0 httpx==0.29.0
numpy==2.5.5 opencv-python-headless==5.1.0.95 pytesseract==0.3.13 sqlalchemy==2.1.10 psycopg==3.3.10 alembic==1.20.1 rapidfuzz==3.14.7 rq==3.1.0
redis==8.2.0 fakeredis==2.41.0""".split()


def cell(kind: str, source: str) -> dict:
    base = {"cell_type": kind, "metadata": {}, "source": source.strip("\n").splitlines(keepends=True)}
    return base | ({"execution_count": None, "outputs": []} if kind == "code" else {})


def main() -> None:
    bench = subprocess.run(["git", "show", "gpu-benchmark:scripts/bench_page_engines.py"], cwd=HERE, capture_output=True, check=True).stdout
    embedded = {
        "BENCH_SOURCE": bench.decode("utf-8").replace("\r\n", "\n"),
        "TOOLS_SOURCE": (HERE / "phase_b_tools.py").read_text(encoding="utf-8"),
        "CROP_SOURCE": (HERE / "serve_crop_reader.py").read_text(encoding="utf-8"),
    }
    for name, text in embedded.items():
        if "'''" in text:
            raise SystemExit(f"{name} contains ''' and cannot be embedded")
    scripts = "# THE HELPER SCRIPTS, written into the clone by the next cell. Nothing to edit here; collapse this cell.\n"
    scripts += "\n".join(f"{name} = r'''{text}'''" for name, text in embedded.items())
    cells = []
    for block in ("\n" + (HERE / "notebook_cells.py").read_text(encoding="utf-8")).split("\n# %%")[1:]:
        head, _, body = block.partition("\n")
        if "[markdown]" in head:
            cells.append(cell("markdown", "\n".join(line.removeprefix("#").removeprefix(" ") for line in body.splitlines())))
            continue
        if body.startswith("# PROGRAMS"):
            cells.append(cell("code", scripts))
        cells.append(cell("code", body.replace("@@CONSTRAINTS@@", "\n".join(CONSTRAINTS) + "\n")))
    for c in cells:
        if c["cell_type"] == "code":
            compile("".join(c["source"]), "cell", "exec")
    kernel = {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"}, "language_info": {"name": "python"}}
    out = HERE / "phase_b_kaggle.ipynb"
    out.write_text(json.dumps({"cells": cells, "metadata": kernel, "nbformat": 4, "nbformat_minor": 4}, indent=1, ensure_ascii=False), encoding="utf-8", newline="\n")
    print(f"{out}: {len(cells)} cells")


if __name__ == "__main__":
    main()
