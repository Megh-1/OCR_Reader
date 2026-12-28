"""Validate crop provenance before loading model weights. No GPU dependencies."""
import hashlib
import json
import os
from contextlib import ExitStack
from pathlib import PurePosixPath
from zipfile import ZipFile


def load_training_rows(path):
    payload = path.read_bytes()
    rows = [json.loads(line) for line in payload.splitlines() if line.strip()]
    name = path.stem
    if not rows or name not in {"real_train", "syn_train", "syn_hard"}:
        raise ValueError("Expected a training set")
    real = name == "real_train"
    if real:
        pins = os.environ.get("IDP_TRAIN_SHA256", "").split(",")
        if hashlib.sha256(payload).hexdigest() not in pins:
            raise ValueError("Unapproved training export")
    root = path.parent
    archive = root / "crops.zip"
    with ExitStack() as stack:
        zipped = stack.enter_context(ZipFile(archive)) if real and archive.exists() else None
        for row in rows:
            doc = row["doc"]
            image = row["image"].replace("\\", "/")
            parts = PurePosixPath(image).parts
            if (row["set"] != name or not doc.startswith(name + "_") or len(parts) != 2
                    or parts[0] != doc or parts[1] == ".." or ":" in image):
                raise ValueError("Invalid crop partition")
            if real:
                if not row.get("lineage") or row["lineage"] != os.getenv("IDP_LINEAGE_SHA256"):
                    raise ValueError("Different lineage revision")
                data = zipped.read(image) if zipped else (root / "crops" / image).read_bytes()
                if hashlib.sha256(data).hexdigest() != row["crop_sha256"]:
                    raise ValueError("Training crop changed")
            row["_root"] = str(root)
    return rows
