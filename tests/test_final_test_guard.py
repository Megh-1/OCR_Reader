"""scripts/run_final_test.py runs only on verified labels and only once; it opens no test file otherwise."""

import scripts.run_final_test as final


def test_it_waits_for_verified_labels(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(final, "TEST", tmp_path)
    assert final.main() == 1
    assert "waiting for verified labels" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []  # nothing written


def test_a_spent_split_is_refused(tmp_path, monkeypatch, capsys):
    (tmp_path / "LABELS_VERIFIED").write_text("x")
    (tmp_path / "SPENT").write_text("2026-11-16 abc")
    monkeypatch.setattr(final, "TEST", tmp_path)
    assert final.main() == 1
    assert "already spent" in capsys.readouterr().out


def test_the_four_configurations_asked_for():
    names = [n for n, _ in final.configurations()]
    assert names == ["current app configuration", "default configuration", "page_qwen3vl alone", "page_glmocr alone"]


def test_the_final_test_measures_the_production_configuration():
    """The default configuration of the final test is what deploy/docker-compose.prod.yml runs with deploy/pilot.env.example."""
    import re
    from pathlib import Path

    import yaml

    from scripts import run_final_test

    root = Path(__file__).resolve().parent.parent
    pilot = dict(line.split("=", 1) for line in (root / "deploy" / "pilot.env.example").read_text(encoding="utf-8").splitlines()
                 if line and not line.startswith("#") and "=" in line)
    env = yaml.safe_load((root / "deploy" / "docker-compose.prod.yml").read_text(encoding="utf-8"))["x-app-env"]

    def production(key):
        value = str(env.get(key, ""))
        m = re.fullmatch(r"\$\{(\w+):-(.*)\}", value)
        return pilot.get(m.group(1), m.group(2)) if m else value

    for key, value in run_final_test.DEFAULTS.items():
        expected = production(key) if key in env else {"READER_CROP_ENGINE": "template_path"}[key]  # not set by the compose file: app default
        assert value == expected, (key, value, expected)
    assert run_final_test.DEFAULTS["READER_PAGE_HALVES"] == "0" and run_final_test.DEFAULTS["TEMPLATE_ASSIGN"] == "grow_digital"
