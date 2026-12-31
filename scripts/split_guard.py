"""Fail closed on overlapping document lineage. No values, paths or identifiers in reports."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

ROLES = {"train", "template", "dev", "calibration", "test", "archive"}
FORMS = ("B_bangkok_printer", "M_mumbai_printer")
# See scripts/make_gold_split.py exposure_disclosed. Reserve the entire legacy pool.
EXPOSED_TEST = {"03", "04", "07", "13", "14", "15"}
LEGACY = {f"{n:02}" for n in range(1, 17)}


class Blocked(ValueError):
    """Public messages must be constants."""


def require(condition, message="Invalid split metadata"):
    if not condition:
        raise Blocked(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_json(path):
    return json.loads(path.read_bytes())


def token(value):
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", value))
    return value.casefold()


def fingerprint(value):
    require(isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value))
    return value


def validate(rows):
    """One entry per artifact. Sibling crops may share a source and shipment within one role."""
    require(isinstance(rows, list) and rows)
    registry = defaultdict(dict)
    owners = {}
    artifacts = set()
    for row in rows:
        role = row["role"]
        require(role in ROLES)
        doc = token(row["id"])
        if role in {"test", "calibration"}:
            require(doc not in LEGACY, "Legacy corpus is development-only")
        sha = fingerprint(row["sha256"])
        for namespace, key in (("id", doc), ("group", token(row["group"])),
                               ("content", sha), ("content", fingerprint(row["source_sha256"]))):
            require(owners.setdefault((namespace, key), role) == role, "Cross-role document lineage")
        require(doc not in registry[role], "Duplicate document")
        require(sha not in artifacts, "Duplicate content")
        artifacts.add(sha)
        registry[role][doc] = sha
    require(registry["dev"] and registry["test"], "Missing development or acceptance partition")
    return registry


def unique(ids):
    keys = [token(i) for i in ids]
    require(len(set(keys)) == len(keys), "Duplicate document")
    return set(keys)


def manifests(root):
    result = {}
    for role in ("dev", "test"):
        rows = read_json(root / role / "manifest.json")
        require(isinstance(rows, list) and rows)
        ids = unique(m["doc_id"] for m in rows)
        for m in rows:
            name = m["file"]
            require(Path(name).stem == m["doc_id"] and Path(name).name == name
                    and Path(name).suffix.lower() in {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}
                    and m["kind"] in {"scan", "digital", "photo"})
        result[role] = ids
    require(result["dev"].isdisjoint(result["test"]), "Overlapping evaluation IDs")
    return result


def training_ids(templates):
    train = unique(i for name in FORMS for i in templates[name]["train"])
    reserved = {token(i) for t in templates.values() for i in t["test"]}
    require(train.isdisjoint(reserved), "Frozen split train/test collision")
    return train


def legacy_audit(data):
    """Read only metadata, never acceptance inputs, predictions or labels."""
    ids = manifests(data / "eval_real")
    train = training_ids(read_json(data / "real_awb/split.json")["templates"])
    return {"dev": len(ids["dev"]), "test": len(ids["test"]), "recipe_train": len(train),
            "train_dev": len(train & ids["dev"]), "train_test": len(train & ids["test"]),
            "prior_exposure_test": len(ids["test"] & EXPOSED_TEST),
            "legacy_test": len(ids["test"] & LEGACY)}


def pool_digests(root):
    """Every file at any depth, linked folders included. An unreadable folder or file raises instead of being skipped."""
    def fail(error):
        raise error

    return {digest(Path(folder, name).read_bytes())
            for folder, _, names in os.walk(root, onerror=fail, followlinks=True) for name in names}


def check_files(root, role, expected):
    directory = root / role
    for m in read_json(directory / "manifest.json"):
        path = directory / m["file"]
        require(path.resolve().parent == directory.resolve() and not path.is_symlink())
        require(digest(path.read_bytes()) == expected[token(m["doc_id"])], "Document changed")


def check_labels(test, expected_digest):
    from app.schemas.document_types import AIR_WAYBILL

    path = test / "labels.csv"
    require(digest(path.read_bytes()) == fingerprint(expected_digest), "Labels changed")
    pending = {(m["doc_id"], f) for m in read_json(test / "manifest.json") for f in AIR_WAYBILL.fields}
    with path.open(encoding="utf8", newline="") as fh:
        reader = csv.DictReader(fh)
        require(reader.fieldnames == ["doc_id", "field_id", "value", "verified_by"])
        for row in reader:
            key = row["doc_id"], row["field_id"]
            require(None not in row and key in pending and (row["verified_by"] or "").strip(), "Invalid label row")
            pending.remove(key)
    require(not pending, "Incomplete label grid")


def preflight(data, purpose, templates=None):
    """The trusted pin is supplied independently of the private data directory."""
    require(purpose in {"train", "test"})
    root = data / "eval_real"
    raw = (root / "lineage.json").read_bytes()
    require(digest(raw) == os.getenv("IDP_LINEAGE_SHA256"), "Missing or mismatched lineage pin")
    return check_plan(data, json.loads(raw), purpose, templates)


def check_plan(data, plan, purpose, templates=None):
    root = data / "eval_real"
    registry = validate(plan["documents"])
    for role, ids in manifests(root).items():
        require(ids == registry[role].keys(), "Manifest does not match approved partition")
        require(digest((root / role / "manifest.json").read_bytes()) == plan["manifest_sha256"][role],
                "Manifest changed")
    if templates is None:
        templates = read_json(data / "real_awb/split.json")["templates"]
    require(registry["train"].keys() == training_ids(templates), "Training recipe changed")
    if purpose == "test":
        # A renamed legacy file has a fresh ID and need not be listed in the inventory: compare bytes with the pool itself.
        pool = pool_digests(data / "real_awb")
        require(not any(pool & {r["sha256"], r["source_sha256"]} for r in plan["documents"]
                        if r["role"] in {"test", "calibration"}), "Legacy corpus is development-only")
        check_files(root, "dev", registry["dev"])
        check_files(root, "test", registry["test"])
        check_labels(root / "test", plan["test_labels_sha256"])
    return registry["train"]


def freeze(data):
    """Custodian-only operation. Review and pin the resulting file separately."""
    root = data / "eval_real"
    plan = {
        "documents": read_json(root / "inventory.json"),
        "manifest_sha256": {r: digest((root / r / "manifest.json").read_bytes()) for r in ("dev", "test")},
        "test_labels_sha256": digest((root / "test/labels.csv").read_bytes()),
    }
    check_plan(data, plan, "test")
    with (root / "lineage.json").open("x", encoding="utf-8") as out:
        json.dump(plan, out, sort_keys=True, indent=2)


def main(data, *, create=False):
    try:
        if create:
            freeze(data)
            print("Private lineage created. Review and pin separately before use.")
            return 0
        report = legacy_audit(data)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, csv.Error):
        print("Check failed. Verify inputs, historical exposure and existing freeze files.")
        return 2
    print(json.dumps(report, sort_keys=True))
    return int(bool(report["train_dev"] or report["train_test"] or report["legacy_test"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--freeze", action="store_true", help="Custodian only. Reads evaluation documents and labels.")
    args = parser.parse_args()
    if args.freeze:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.exit(main(Path(__file__).resolve().parents[1] / "data", create=args.freeze))
