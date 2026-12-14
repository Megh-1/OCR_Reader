"""The benchmark tooling for the GPU run (scripts/bench_vlm_input.py, scripts/make_robustness_set.py): CPU only, no model, no database."""

import csv
import json
import socket

import pytest
import sqlalchemy
from PIL import Image

from scripts import bench_vlm_input as bench
from scripts import make_robustness_set as robustness
from tests.page_fixtures import text_page


def write_dev(tmp_path, with_labels=True, missing_file=False):
    d = tmp_path / "dev"
    d.mkdir()
    (d / "manifest.json").write_text(json.dumps([{"doc_id": "01", "file": "01.pdf", "kind": "scan"}]), encoding="utf-8")
    if not missing_file:
        (d / "01.pdf").write_bytes(b"%PDF")
    if with_labels:
        with (d / "labels.csv").open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["doc_id", "field_id", "value", "verified_by"])
            w.writerow(["01", "awb_number", "176-12345675", ""])
    return d


def test_a_good_dataset_has_no_problems(tmp_path):
    assert bench.check_dataset("dev", write_dev(tmp_path)) == []


def test_missing_labels_or_files_are_reported(tmp_path):
    assert any("labels.csv" in p for p in bench.check_dataset("dev", write_dev(tmp_path, with_labels=False)))
    other = tmp_path / "b"
    other.mkdir()
    assert any("missing" in p for p in bench.check_dataset("dev", write_dev(other, missing_file=True)))
    assert any("manifest.json is missing" in p for p in bench.check_dataset("dev", tmp_path / "nowhere"))


def test_the_test_split_is_refused(tmp_path):
    test = tmp_path / "eval_real" / "test"
    test.mkdir(parents=True)
    assert "never opened" in bench.check_dataset("dev", test)[0]


def test_modes_alternate_between_repeats():
    assert bench.order_for(["raw", "preprocessed"], 0) == ["raw", "preprocessed"]
    assert bench.order_for(["raw", "preprocessed"], 1) == ["preprocessed", "raw"]


def test_latency_and_totals():
    docs = {"a": {"seconds": 60.0, "pages": 1}, "b": {"seconds": 120.0, "pages": 2}, "c": {"seconds": None, "pages": 1}}
    assert bench.latency(docs) == {"median_s_per_doc": 90.0, "p90_s_per_doc": 120.0, "s_per_page": 60.0}
    score = {"labels_verified": False, "by_kind": {"scan": {"fields": 66, "right": 50, "auto": 20, "wrong_auto": 1, "hallucinations": 3},
                                                   "digital": {"fields": 66, "right": 60, "auto": 40, "wrong_auto": 0, "hallucinations": 0}}}
    t = bench.totals(score)
    assert (t["fields"], t["right"], t["auto"], t["wrong_auto"]) == (132, 110, 60, 1) and t["auto_precision"] == pytest.approx(98.3, abs=0.1)
    assert t["pct_auto_coverage"] == pytest.approx(45.5, abs=0.1)


def test_the_dev_report_shows_the_spread_between_repeats():
    runs = [{"mode": m, "repeat": r, "docs": {"a": {"seconds": 10.0, "pages": 1}}} for r in (1, 2) for m in bench.MODES]
    base = {"labels_verified": False, "by_kind": {"scan": {"fields": 33, "right": 30, "auto": 10, "wrong_auto": 0, "hallucinations": 0}}}
    other = {"labels_verified": False, "by_kind": {"scan": {"fields": 33, "right": 28, "auto": 9, "wrong_auto": 0, "hallucinations": 0}}}
    text = bench.render_dev(runs, [base, other, other, base])
    assert "noise, not a result" in text and "raw 28-30" in text


def test_robustness_scores_use_the_source_labels_and_the_report_says_synthetic():
    manifest = [{"doc_id": "08__rot90", "source_doc": "08", "transform": "rot90"}, {"doc_id": "08__blur2", "source_doc": "08", "transform": "blur2"}]
    labels = {"08": {"awb_number": "176-12345675", "carrier": "EMIRATES"}}
    results = {"docs": {
        "08__rot90": {"status": "ok", "fields": {"awb_number": {"value": "176-12345675", "tier": "auto"}, "carrier": {"value": "WRONG", "tier": "auto"}}},
        "08__blur2": {"status": "failed"},
    }}
    scores = bench.robustness_scores(results, manifest, labels)
    assert scores["rot90"] == {"fields": 2, "right": 1, "auto": 2, "wrong_auto": 1}
    assert scores["blur2"] == {"fields": 2}  # a failed page counts every field wrong
    text = bench.render_robustness([{"mode": "raw"}, {"mode": "preprocessed"}], [scores, scores])
    assert text.startswith("SYNTHETIC - NOT ACCURACY") and "rot90" in text


def test_the_robustness_set_is_labelled_synthetic_and_covers_every_transform(tmp_path):
    src = tmp_path / "dev"
    src.mkdir()
    (src / "manifest.json").write_text(json.dumps([{"doc_id": "08", "file": "08.pdf", "kind": "digital"}]), encoding="utf-8")
    text_page((400, 560)).convert("RGB").save(src / "08.png")
    entries = robustness.build(src, tmp_path / "out", None)
    assert {e["transform"] for e in entries} == set(robustness.TRANSFORMS) and all(e["synthetic"] for e in entries)
    assert all((tmp_path / "out" / e["file"]).exists() for e in entries)
    rot = next(e for e in entries if e["transform"] == "rot90")
    assert Image.open(tmp_path / "out" / rot["file"]).size == (560, 400)
    assert json.loads((tmp_path / "out" / "manifest.json").read_text(encoding="utf-8")) == entries


def test_a_document_processed_in_another_mode_stops_the_run():
    ok = {"status": "ok", "vlm_input": {"mode": "raw"}}
    bench.check_mode({"01": ok, "02": {"status": "failed"}}, "raw")  # a failed document records nothing and is scored as wrong
    for bad in ({"status": "ok", "vlm_input": {"mode": "preprocessed"}}, {"status": "ok"}):
        with pytest.raises(RuntimeError, match="another input mode"):
            bench.check_mode({"01": ok, "02": bad}, "raw")


def test_a_busy_port_stops_the_run_before_anything_is_started(monkeypatch):
    started = []
    monkeypatch.setattr(bench.subprocess, "Popen", lambda *a, **k: started.append(a))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        assert bench.port_in_use(port)
        with pytest.raises(RuntimeError, match="already in use"):
            bench.run_mode("raw", [], port - 8200, 1, False)
    assert not started


def test_a_database_that_does_not_answer_is_reported():
    problems, note = bench.check_database("postgresql+psycopg://idp:idp@127.0.0.1:1/none?connect_timeout=2")
    assert len(problems) == 1 and "does not answer" in problems[0] and note == ""


def test_a_database_without_the_current_schema_is_reported(tmp_path):
    problems, _ = bench.check_database(f"sqlite:///{tmp_path / 'old.db'}")
    assert problems == ["the database is not at the current schema: run  alembic upgrade head  with this DATABASE_URL"]


def test_a_database_without_the_air_waybill_template_is_reported(tmp_path):
    url = f"sqlite:///{tmp_path / 'fresh.db'}"
    with sqlalchemy.create_engine(url).begin() as c:
        c.execute(sqlalchemy.text("create table page_originals (id integer)"))
        c.execute(sqlalchemy.text("create table extraction_results (page_words text)"))
        c.execute(sqlalchemy.text("create table templates (doc_type text)"))
    assert "seed_templates.py" in bench.check_database(url)[0][0]
    with sqlalchemy.create_engine(url).begin() as c:
        c.execute(sqlalchemy.text("insert into templates values ('air_waybill')"))
    problems, note = bench.check_database(url)
    assert problems == [] and "1 templates" in note


def test_a_database_one_migration_behind_is_reported(tmp_path):
    url = f"sqlite:///{tmp_path / 'behind.db'}"
    with sqlalchemy.create_engine(url).begin() as c:
        c.execute(sqlalchemy.text("create table page_originals (id integer)"))
        c.execute(sqlalchemy.text("create table extraction_results (page_meta text)"))
    assert "alembic upgrade head" in bench.check_database(url)[0][0]


def test_a_redis_that_does_not_answer_is_reported():
    (problem,) = bench.check_redis("redis://127.0.0.1:1/0")
    assert "Redis" in problem and "does not answer" in problem
