"""scripts/template_switches.py: a measuring script sets all four template switches from the configuration it names, never from the
app's defaults."""

import argparse

import pytest

from app import config
from scripts import template_switches as ts


@pytest.fixture(autouse=True)
def _restore(monkeypatch):
    for key in ts.KEYS:  # apply() writes os.environ and app.config; monkeypatch undoes both after each test
        monkeypatch.setenv(key, "")
        monkeypatch.delenv(key)
        monkeypatch.setattr(config, key, getattr(config, key))


def test_a_is_every_switch_off_whatever_the_app_default():
    assert config.TEMPLATE_ASSIGN == "grow_digital"  # the app default (configuration B)
    recorded = ts.apply("A")
    assert recorded == {"name": "A", "TEMPLATE_ASSIGN": "crop", "TEMPLATE_COMBINE": "0", "TEMPLATE_BOX_ASSOCIATION": "0",
                        "TEMPLATE_HINT_FALLBACK": "0"}
    assert (config.TEMPLATE_ASSIGN, config.TEMPLATE_COMBINE, config.TEMPLATE_BOX_ASSOCIATION, config.TEMPLATE_HINT_FALLBACK) == (
        "crop", False, False, False)
    assert not config.template_grows(text_layer=True)


def test_b_sets_every_switch_on_and_is_passed_to_what_the_script_starts():
    import os

    ts.apply("B")
    assert (config.TEMPLATE_ASSIGN, config.TEMPLATE_COMBINE, config.TEMPLATE_BOX_ASSOCIATION, config.TEMPLATE_HINT_FALLBACK) == (
        "grow_digital", True, True, True)
    assert {k: os.environ[k] for k in ts.KEYS} == ts.CONFIGS["B"]  # an API or worker started from here inherits them


def test_env_needs_every_switch_set(monkeypatch):
    monkeypatch.setenv("TEMPLATE_ASSIGN", "grow")
    with pytest.raises(SystemExit, match="missing TEMPLATE_COMBINE, TEMPLATE_BOX_ASSOCIATION, TEMPLATE_HINT_FALLBACK"):
        ts.apply("env")
    for key, value in (("TEMPLATE_COMBINE", "1"), ("TEMPLATE_BOX_ASSOCIATION", "0"), ("TEMPLATE_HINT_FALLBACK", "0")):
        monkeypatch.setenv(key, value)
    assert ts.apply("env")["TEMPLATE_ASSIGN"] == "grow" and config.TEMPLATE_COMBINE and not config.TEMPLATE_BOX_ASSOCIATION


def test_the_option_defaults_to_a():
    parser = argparse.ArgumentParser()
    ts.add_option(parser)
    assert parser.parse_args([]).template_config == "A"
    assert parser.parse_args(["--template-config", "B"]).template_config == "B"
