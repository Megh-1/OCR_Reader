"""
The four template-reader switches (app/config.py), set explicitly by every script that measures a configuration.

The app's defaults changed from configuration A to configuration B on 2026-12-18 (docs/template-ab-benchmark.md). A measurement must
not depend on whichever default the code has that day: a replay or benchmark names its configuration with `--template-config`, and
the four switches are set from it before anything is read, in this process (app.config) and in the environment its API and workers
are started with.

    A    TEMPLATE_ASSIGN=crop          TEMPLATE_COMBINE=0  TEMPLATE_BOX_ASSOCIATION=0  TEMPLATE_HINT_FALLBACK=0   (switches off)
    B    TEMPLATE_ASSIGN=grow_digital  TEMPLATE_COMBINE=1  TEMPLATE_BOX_ASSOCIATION=1  TEMPLATE_HINT_FALLBACK=1   (the app default)
    env  all four taken from the environment, each of which must be set: for any other combination

Scripts with the option: eval_configs.py (the dev replay), loop_taxonomy.py, evaluate_forms.py, evaluate_layer_registration.py,
evaluate_deskew.py, bench_vlm_input.py; run_final_test.py sets them in every run's settings. Not changed, because the Tesseract loop's brief
fixes their SHA-256 (docs/tesseract-loop-log.md): evaluate_accuracy.py and evaluate_reader.py read the switches from the app, so run them
with all four set in the environment, e.g. with the values of A above. API clients (run_eval_real.py, evaluate_batch.py, evaluate_gold.py,
export_batch_json.py) measure whatever the API they talk to was started with: start it with all four set.
"""

from __future__ import annotations

import argparse
import os
import sys

CONFIGS: dict[str, dict[str, str]] = {
    "A": {"TEMPLATE_ASSIGN": "crop", "TEMPLATE_COMBINE": "0", "TEMPLATE_BOX_ASSOCIATION": "0", "TEMPLATE_HINT_FALLBACK": "0"},
    "B": {"TEMPLATE_ASSIGN": "grow_digital", "TEMPLATE_COMBINE": "1", "TEMPLATE_BOX_ASSOCIATION": "1", "TEMPLATE_HINT_FALLBACK": "1"},
}
KEYS = tuple(CONFIGS["A"])
CHOICES = (*CONFIGS, "env")


def add_option(parser: argparse.ArgumentParser, default: str = "A") -> None:
    parser.add_argument(
        "--template-config", choices=CHOICES, default=default,
        help=f"the template-reader switches to measure with (default {default}): A = all off, B = the app default, env = all four from "
             "the environment (each must be set). Set explicitly, never left to the app's default (scripts/template_switches.py)",
    )


def settings(name: str) -> dict[str, str]:
    """The four switches of configuration `name` as environment values."""
    if name == "env":
        missing = [k for k in KEYS if not os.environ.get(k)]
        if missing:
            raise SystemExit(f"--template-config env: set every switch in the environment; missing {', '.join(missing)}")
        return {k: os.environ[k] for k in KEYS}
    return dict(CONFIGS[name])


def apply(name: str) -> dict[str, str]:
    """Sets the four switches of `name` in this process (app.config and os.environ, so anything started from here inherits them), prints
    them on stderr, and returns them for the script to record with its results."""
    values = settings(name)
    os.environ.update(values)
    from app import config

    config.TEMPLATE_ASSIGN = values["TEMPLATE_ASSIGN"]
    config.TEMPLATE_COMBINE = values["TEMPLATE_COMBINE"] == "1"
    config.TEMPLATE_BOX_ASSOCIATION = values["TEMPLATE_BOX_ASSOCIATION"] == "1"
    config.TEMPLATE_HINT_FALLBACK = values["TEMPLATE_HINT_FALLBACK"] == "1"
    print(f"template switches ({name}): " + " ".join(f"{k}={v}" for k, v in values.items()), file=sys.stderr)
    return {"name": name, **values}
