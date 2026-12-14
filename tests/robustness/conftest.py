"""
The robustness suite is separate from the ordinary tests and from every accuracy number: it is skipped unless RUN_ROBUSTNESS=1.

    RUN_ROBUSTNESS=1 python -m pytest tests/robustness -v

Its pages are synthetic (tests/page_fixtures.py) put through known degradations. A test here passes or fails on what a PIPELINE STEP does with a degraded
page (is the page turned upright, is the skew removed, is the page found and flattened, do the measurements move the right way). Nothing here measures how
accurately the app reads documents, and no figure from it belongs in docs/reader-results.md.
"""

import os

import pytest


def pytest_collection_modifyitems(config, items):
    if os.environ.get("RUN_ROBUSTNESS") == "1":
        return
    skip = pytest.mark.skip(reason="robustness suite: set RUN_ROBUSTNESS=1 to run it (synthetic pages; never an accuracy figure)")
    for item in items:
        if "tests/robustness" in str(item.fspath).replace("\\", "/"):
            item.add_marker(skip)
