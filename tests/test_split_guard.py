"""Invented inputs only. No database or model required."""
import csv
import json
import sys
import zipfile

import pytest

from app.schemas.document_types import AIR_WAYBILL
from scripts import build_eval_real, make_train_set, run_final_test
from scripts import split_guard as guard
from scripts.gpu.training_inputs import load_training_rows


def entry(role, key):
    sha = guard.digest(key.encode())
    return {"role": role, "id": key, "group": "g-" + key, "sha256": sha, "source_sha256": sha}


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))
    return guard.digest(path.read_bytes())


@pytest.fixture
def plan(tmp_path, monkeypatch):
    root = tmp_path / "eval_real"
    roles = {"dev": "d", "test": "t", "train": "91", "template": "sample", "calibration": "cal"}
    docs = [entry(r, k) for r, k in roles.items()]
    manifests = {}
    for role in ("dev", "test"):
        doc = roles[role]
        src = root / role / (doc + ".pdf")
        manifests[role] = write(src.parent / "manifest.json", [{"doc_id": doc, "file": src.name, "kind": "scan"}])
        src.write_bytes(doc.encode())
    labels = root / "test/labels.csv"
    with labels.open("w", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(["doc_id", "field_id", "value", "verified_by"])
        writer.writerows(("t", f, "", "reviewer") for f in AIR_WAYBILL.fields)
    spec = {"documents": docs, "manifest_sha256": manifests, "test_labels_sha256": guard.digest(labels.read_bytes())}
    templates = {name: {"train": [], "test": []} for name in guard.FORMS}
    templates[guard.FORMS[0]]["train"] = ["91"]
    write(tmp_path / "real_awb/split.json", {"templates": templates})
    monkeypatch.setenv("IDP_LINEAGE_SHA256", write(root / "lineage.json", spec))
    return spec


@pytest.mark.parametrize("attr", ["id", "sha256", "source_sha256", "group"])
@pytest.mark.parametrize("role", ["train", "dev", "template", "calibration", "archive"])
def test_cross_role_lineage(plan, attr, role):
    rows = plan["documents"]
    if role == "archive":
        rows.append(entry(role, "retired"))
    source = next(d for d in rows if d["role"] == role)
    rows[1][attr] = source[attr]
    with pytest.raises(guard.Blocked):
        guard.validate(rows)


def test_sibling_crops_and_renamed_source(plan):
    rows = plan["documents"]
    crop = entry("train", "another")
    crop["source_sha256"] = rows[2]["sha256"]
    crop["group"] = rows[2]["group"]
    rows.append(crop)
    assert len(guard.validate(rows)["train"]) == 2
    crop["source_sha256"] = rows[1]["sha256"]
    with pytest.raises(guard.Blocked):
        guard.validate(rows)


@pytest.mark.parametrize("field,value", [("id", "04"), ("id", "../x"), ("group", ""), ("role", "training"),
                                         ("sha256", "xyz"), ("source_sha256", None), ("id", "D")])
def test_invalid_inventory(plan, field, value):
    plan["documents"][1][field] = value
    with pytest.raises(guard.Blocked):
        guard.validate(plan["documents"])


def test_legacy_count_only(tmp_path, plan, capsys):
    root = tmp_path / "eval_real"
    write(root / "test/manifest.json", [{"doc_id": k, "kind": "scan", "file": k + ".pdf"} for k in ("03", "16")])
    write(root / "dev/manifest.json", [{"doc_id": "91", "kind": "scan", "file": "91.pdf"}])
    assert guard.main(tmp_path) == 1
    report = json.loads(capsys.readouterr().out)
    assert report == dict(dev=1, test=2, recipe_train=1, train_dev=1, train_test=0, legacy_test=2, prior_exposure_test=1)
    write(root / "dev/manifest.json", [{"doc_id": "private", "kind": "scan", "file": "../private.pdf"}])
    assert guard.main(tmp_path) == 2
    assert "private" not in capsys.readouterr().out


def test_clean_and_no_acceptance_file_access_in_training(tmp_path, plan):
    assert set(guard.preflight(tmp_path, "test")) == {"91"}
    assert guard.main(tmp_path) == 0
    (tmp_path / "eval_real/test/t.pdf").unlink()
    (tmp_path / "eval_real/test/labels.csv").unlink()
    assert set(guard.preflight(tmp_path, "train")) == {"91"}


@pytest.mark.parametrize("target", ["dev/d.pdf", "test/t.pdf", "test/labels.csv", "lineage.json", "test/manifest.json"])
def test_modified_file(tmp_path, plan, target):
    with (tmp_path / "eval_real" / target).open("ab") as stream:
        stream.write(b" ")
    with pytest.raises(guard.Blocked):
        guard.preflight(tmp_path, "test")


def test_missing_pin_or_changed_training(tmp_path, plan, monkeypatch):
    with pytest.raises(guard.Blocked):
        guard.preflight(tmp_path, "train", {k: {"train": [], "test": []} for k in guard.FORMS})
    monkeypatch.delenv("IDP_LINEAGE_SHA256")
    with pytest.raises(guard.Blocked):
        guard.preflight(tmp_path, "train")


@pytest.mark.parametrize("mode", ["missing", "unverified", "duplicate", "extra", "different"])
def test_grid(tmp_path, plan, mode):
    test = tmp_path / "eval_real/test"
    path = test / "labels.csv"
    lines = path.read_text().splitlines()
    if mode == "missing":
        lines.pop()
    elif mode == "unverified":
        lines[1] = lines[1].replace("reviewer", " ")
    elif mode == "extra":
        lines[1] += ",extra"
    elif mode == "different":
        lines[1] = "another" + lines[1]
    else:
        lines[1] = lines[2]
    path.write_text("\n".join(lines))
    with pytest.raises(guard.Blocked):
        guard.check_labels(test, guard.digest(path.read_bytes()))


def test_final_reserves_before_inference(tmp_path, plan, monkeypatch):
    test = tmp_path / "eval_real/test"
    monkeypatch.setattr(run_final_test, "TEST", test)
    monkeypatch.setattr(run_final_test, "commit", lambda: "synthetic")
    (test / "LABELS_VERIFIED").touch()

    def crash(*args):
        assert (test / "SPENT").exists()
        raise RuntimeError("simulated failure")

    monkeypatch.setattr(run_final_test, "run_one", crash)
    with pytest.raises(RuntimeError, match="simulated"):
        run_final_test.main()
    assert run_final_test.main() == 1


def test_no_pin_blocks_before_inference_or_crops(tmp_path, plan, monkeypatch):
    monkeypatch.delenv("IDP_LINEAGE_SHA256")
    test = tmp_path / "eval_real/test"
    (test / "LABELS_VERIFIED").touch()
    monkeypatch.setattr(run_final_test, "TEST", test)
    assert run_final_test.main() == 1
    assert not (test / "SPENT").exists()
    monkeypatch.setattr(make_train_set, "ROOT", tmp_path / "real_awb")
    monkeypatch.setattr(sys, "argv", ["builder", "real_train"])
    with pytest.raises(SystemExit, match="blocked"):
        make_train_set.main()


def test_builder_preserves_existing_labels(tmp_path, plan, monkeypatch):
    monkeypatch.setattr(build_eval_real, "OUT", tmp_path / "eval_real")
    with pytest.raises(SystemExit, match="protected"):
        build_eval_real.main()


@pytest.mark.parametrize("archived", [True, False])
def test_pinned_gpu_export(tmp_path, monkeypatch, archived):
    src = tmp_path / "real_train.jsonl"
    image = "real_train_91/crop.png"
    content = b"fake crop"
    src.write_text(json.dumps(dict(doc="real_train_91", set="real_train", image=image, lineage="pin",
                                   crop_sha256=guard.digest(content))))
    monkeypatch.setenv("IDP_LINEAGE_SHA256", "pin")
    monkeypatch.delenv("IDP_TRAIN_SHA256", raising=False)
    with pytest.raises(ValueError, match="Unapproved"):
        load_training_rows(src)
    monkeypatch.setenv("IDP_TRAIN_SHA256", guard.digest(src.read_bytes()))
    for data in (content, b"changed"):
        if archived:
            with zipfile.ZipFile(tmp_path / "crops.zip", "w") as z:
                z.writestr(image, data)
        else:
            path = tmp_path / "crops" / image
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        if data == content:
            assert len(load_training_rows(src)) == 1
        else:
            with pytest.raises(ValueError, match="crop changed"):
                load_training_rows(src)


def test_synthetic_train_and_renamed_validation(tmp_path):
    src = tmp_path / "syn_train.jsonl"
    for name in ("syn_train", "syn_val", "real_train"):
        doc = name + "_sample"
        src.write_text(json.dumps(dict(doc=doc, set=name, image=doc + "/sample.png")))
        if name == "syn_train":
            assert load_training_rows(src)[0]["set"] == name
        else:
            with pytest.raises(ValueError):
                load_training_rows(src)


def test_freeze_checks_supplied_inventory_and_never_overwrites(tmp_path, plan, monkeypatch):
    root = tmp_path / "eval_real"
    pin = root / "lineage.json"
    pin.unlink()
    write(root / "inventory.json", plan["documents"])
    assert guard.main(tmp_path, create=True) == 0
    assert json.loads(pin.read_bytes()) == plan
    monkeypatch.setenv("IDP_LINEAGE_SHA256", guard.digest(pin.read_bytes()))
    assert guard.preflight(tmp_path, "test")
    assert guard.main(tmp_path, create=True) == 2


def test_renamed_legacy_source_is_not_fresh_acceptance(tmp_path, plan):
    old = tmp_path / "real_awb/Easy/old.pdf"
    old.parent.mkdir()
    old.write_bytes(b"t")  # the test document's bytes, under another name in the legacy pool
    with pytest.raises(guard.Blocked, match="Legacy"):
        guard.preflight(tmp_path, "test")
    old.write_bytes(b"91")  # an approved training source stays allowed
    assert guard.preflight(tmp_path, "test")


@pytest.mark.parametrize("place", ["old.pdf", "Easy/batch/old.pdf"])
def test_legacy_pool_is_searched_at_every_depth(tmp_path, plan, place):
    old = tmp_path / "real_awb" / place
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_bytes(b"t")
    with pytest.raises(guard.Blocked, match="Legacy"):
        guard.preflight(tmp_path, "test")


def test_legacy_pool_follows_linked_folders(tmp_path, plan):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "old.pdf").write_bytes(b"t")
    try:
        (tmp_path / "real_awb/Easy").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Symlinks not permitted here")
    with pytest.raises(guard.Blocked, match="Legacy"):
        guard.preflight(tmp_path, "test")


def test_renamed_duplicate_inside_evaluation_rejected(plan):
    copy = entry("dev", "duplicate")
    copy["sha256"] = plan["documents"][0]["sha256"]
    with pytest.raises(guard.Blocked, match="Duplicate content"):
        guard.validate(plan["documents"] + [copy])


def test_train_export_rejects_swapped_source(tmp_path, plan, monkeypatch):
    import scripts
    from types import SimpleNamespace

    root = tmp_path / "real_awb"
    monkeypatch.setattr(make_train_set, "ROOT", root)
    monkeypatch.setattr(make_train_set, "OUT", tmp_path / "output")
    monkeypatch.setattr(make_train_set, "SPLIT_KEY", guard.FORMS[0])
    monkeypatch.setattr(make_train_set, "FORM", "B")
    monkeypatch.setattr(sys, "argv", ["builder", "real_train"])
    monkeypatch.setattr(scripts, "make_crops", SimpleNamespace(load_reference_printed=lambda: None), raising=False)
    write(root / "labels/91.json", dict(form="B", file="sample.pdf", fields={}))
    write(root / "work/tokens.json", {"91.json": {"native": ["word"]}})
    source = root / "train/sample.pdf"
    source.parent.mkdir()
    source.write_bytes(b"t")
    with pytest.raises(SystemExit, match="changed"):
        make_train_set.main()
    source.write_bytes(b"91")
    calls = []
    monkeypatch.setattr(make_train_set, "build", lambda name, rows, **kwargs: calls.append((name, rows[0][0])))
    make_train_set.main()
    assert calls == [("real_train", "91")]


@pytest.mark.parametrize("alias", ["./test", "TEST", "dev/../test", "../test", "test/"])
def test_scorer_does_not_accept_path_aliases(alias):
    from scripts.score_real import score
    with pytest.raises(SystemExit):
        score({}, alias)


def test_no_test_ocr_cache(tmp_path, monkeypatch):
    from scripts import score_real
    from app.modules.grounding import PageText
    monkeypatch.setattr(score_real, "EVAL", tmp_path)
    monkeypatch.setattr(score_real, "page_text", lambda *a: PageText(layer="", ocr="synthetic"))
    test = tmp_path / "test"
    test.mkdir()
    (test / "demo.png").write_bytes(b"image")
    assert score_real._page_text("test", dict(doc_id="demo", file="demo.png")).ocr == "synthetic"
    assert not (test / "_pagetext").exists()


def test_final_run_never_traces(tmp_path, monkeypatch):
    seen = []
    proc = type("Proc", (), {"terminate": lambda self: None})
    monkeypatch.setenv("READ_TRACE_DIR", str(tmp_path))  # inherited from the operator's shell
    monkeypatch.setattr(run_final_test.subprocess, "Popen", lambda *a, env, **k: seen.append(env) or proc())

    def stop(*args):
        raise RuntimeError("stop before any document is read")

    monkeypatch.setattr(run_final_test, "wait_for", stop)
    with pytest.raises(RuntimeError, match="stop before"):
        run_final_test.run_one("synthetic", {}, 0)
    assert seen and all(env["READ_TRACE_DIR"] == "" for env in seen)
