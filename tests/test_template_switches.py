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
    assert recorded == {"name": "A", **ts.CONFIGS["A"]}
    assert {v for k, v in recorded.items() if k not in ("name", "TEMPLATE_ASSIGN", "CANDIDATE_SELECTOR", "CROP_REREAD")} == {"0"}
    assert recorded["CANDIDATE_SELECTOR"] == recorded["CROP_REREAD"] == "off"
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
    with pytest.raises(SystemExit, match="missing TEMPLATE_COMBINE, TEMPLATE_BOX_ASSOCIATION, TEMPLATE_HINT_FALLBACK, "):
        ts.apply("env")
    for key in ts.KEYS[1:]:
        monkeypatch.setenv(key, "1" if key == "TEMPLATE_COMBINE" else "0")
    assert ts.apply("env")["TEMPLATE_ASSIGN"] == "grow" and config.TEMPLATE_COMBINE and not config.TEMPLATE_BOX_ASSOCIATION


def test_the_option_defaults_to_a():
    parser = argparse.ArgumentParser()
    ts.add_option(parser)
    assert parser.parse_args([]).template_config == "A"
    assert parser.parse_args(["--template-config", "B"]).template_config == "B"


def test_c_keeps_the_verified_goods_contract_even_if_the_environment_opts_in(monkeypatch):
    monkeypatch.setenv("EXPAND_GOODS_CELL", "1")
    monkeypatch.setattr(config, "EXPAND_GOODS_CELL", True)
    b, c = ts.CONFIGS["B"], ts.CONFIGS["C"]
    levers = {k for k in ts.KEYS if b[k] != c[k]}
    assert levers == {"LABEL_RULES", "TEXT_LAYER_FORMATTING", "SECOND_READER_FALLBACK"}
    assert all((b[k], c[k]) == ("0", "1") for k in levers)
    ts.apply("C")
    assert not config.EXPAND_GOODS_CELL
    assert all(getattr(config, k) is True for k in levers)


def test_the_v14_configurations_are_c_with_one_mode_changed():
    c = ts.CONFIGS["C"]
    assert c["CANDIDATE_SELECTOR"] == "off" and ts.CONFIGS["A"]["CANDIDATE_SELECTOR"] == ts.CONFIGS["B"]["CANDIDATE_SELECTOR"] == "off"
    for name, key, mode in (("C_SHADOW", "CANDIDATE_SELECTOR", "shadow"), ("C_SELECT", "CANDIDATE_SELECTOR", "on"), ("C_REREAD", "CROP_REREAD", "on")):
        assert {k for k in ts.KEYS if ts.CONFIGS[name][k] != c[k]} == {key}
        assert ts.CONFIGS[name][key] == mode
        ts.apply(name)
        assert getattr(config, key) == mode
    both = ts.CONFIGS["C_V14_SHADOW"]
    assert {k for k in ts.KEYS if both[k] != c[k]} == {"CANDIDATE_SELECTOR", "CROP_REREAD"}
    assert both["CANDIDATE_SELECTOR"] == both["CROP_REREAD"] == "shadow"
