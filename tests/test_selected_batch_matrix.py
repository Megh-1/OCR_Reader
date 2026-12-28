"""Selected AWB fields through the worker, both prompt styles, review and strict JSON."""
import io
import json
import re
from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw

from app import config, job_queue
from app.db import SessionLocal
from app.models.extraction_result import ExtractionResultRecord
from app.modules import page_pipeline, page_reader, type_identification
from app.modules.grounding import PageText
from scripts.gen_field_dictionary import EXAMPLES
from scripts.seed_templates import AIR_WAYBILL
from tests.test_batch import redis_conn, run_worker, status, submit  # noqa: F401
from tests.test_template_hint import SPECS


def bill(case, ids=("currency",)):
    image = Image.new("RGB", (700, 900), "white")
    draw = ImageDraw.Draw(image)
    draw.text((40, 30), "OTHER FORM" if case == "mismatch" else "HEADER", fill="black", font_size=30)
    for index, fid in enumerate(ids):
        y = 150 + 20 * index
        draw.text((40, y), fid, fill="black", font_size=14)
        if fid == "currency" and case in ("blank", "unreadable"):
            if case == "unreadable":
                draw.rectangle((255, y, 315, y + 16), fill="black")
        else:
            draw.text((255, y), EXAMPLES[fid], fill="black", font_size=14)
    if case == "crop":
        image = image.crop((0, 100, 700, 900))
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return (case + ".png", buf.getvalue(), "image/png")


@pytest.mark.parametrize("size", [1, 3, 33])
def test_selected_batch_matrix(client, redis_conn, unique_doc_type, monkeypatch, size):
    fields = {f.id: f.model_dump(mode="json") for f in AIR_WAYBILL.fields}
    ids = list(fields) if size == 33 else ["currency", "flight_date", "hs_code"][:size]
    assert len(ids) == size
    template = {
        "template_id": unique_doc_type,
        "anchors": [{"text": "HEADER", "bbox": [.04, .02, .5, .10], "match_threshold": .8}],
        "fields": [fields[k] for k in ids],
        "hints": {"is_part": True, "hint_only": True},
    }
    assert client.post("/templates", json=template).status_code == 201
    for switch in ("SELECTIVE_PAGE_READER", "LABEL_RULES", "TEXT_LAYER_FORMATTING", "SECOND_READER_FALLBACK"):
        monkeypatch.setattr(config, switch, True)
    monkeypatch.setattr(config, "READER_MODE", "page_first")
    monkeypatch.setattr(config, "READER_PAGE_HALVES", False)
    monkeypatch.setattr(config, "READER_PAGE_ENGINES", ["page_a", "page_b"])
    monkeypatch.setattr(config, "READER_CROP_ENGINE", "none")
    specs = [SPECS[0], SPECS[1].model_copy(update={"prompt_style": "skeleton"})]
    monkeypatch.setattr(page_pipeline, "configured_specs", lambda: specs)
    monkeypatch.setattr(page_pipeline, "engines_reachable", lambda specs: True)
    monkeypatch.setattr(page_pipeline, "page_text", lambda *a, **kw: PageText(layer="", ocr=""))
    monkeypatch.setattr(page_pipeline, "page_words", lambda *a: [])
    cases = ["match", "mismatch", "crop", "blank", "unreadable"]
    monkeypatch.setattr(type_identification, "_score_anchor", Mock(side_effect=[100, 0, 0, 100, 100]))
    requests = {s.name: [] for s in specs}

    def respond(spec, image, prompt, schema, *args):
        history = requests[spec.name]
        keys = re.findall(r'^\s*(?:- )?"([a-z0-9_]+)"', prompt, re.M)
        history.append((keys, schema, prompt))
        # The two final inputs have no readable currency. Exercise a surplus reply key too.
        values = {fid: EXAMPLES[fid] for fid in ids}
        if len(history) > 3:
            values["currency"] = ""
        return json.dumps({**values, "unrequested": "extra"})

    monkeypatch.setattr(page_reader, "_call", respond)
    batch = submit(client, *(bill(case, ids) for case in cases), type_hint=unique_doc_type).json()["batch_id"]
    template["fields"] = [fields["carrier"]]
    assert client.post("/templates", json=template).status_code == 201
    run_worker(redis_conn)
    for engine, history in requests.items():
        assert len(history) == len(cases)
        for keys, schema, prompt in history:
            assert keys == ids
            if engine == "page_a":
                assert list(schema["properties"]) == schema["required"] == ids
                if size > 1:
                    assert "the first leg only" in prompt

    docs = status(client, batch)["documents"]
    entries = client.get("/review", params={"batch_id": batch}).json()
    assert len(entries) == size * len(cases)
    for case, doc in zip(cases, docs, strict=True):
        page = doc["result"]["pages"][0]
        assert page["result"]["template_matched"] == (case not in ("mismatch", "crop"))
        assert set(page["result"]["fields"]) == set(ids)
        rid = page["extraction_result_id"]
        with SessionLocal() as session:
            record = session.get(ExtractionResultRecord, rid)
            assert record.template_version == 1 and set(record.fields) == set(ids)
            missing = {"currency"} if case in ("blank", "unreadable") else set()
            assert {fid for fid, f in record.fields.items() if not f["value"]} == missing
        items = [e for e in entries if e["payload"]["extraction_result_id"] == rid]
        assert {e["payload"]["field_id"] for e in items} == set(ids)
        for item in items:
            assert client.patch(f"/review/{item['id']}", json={"confirmed_value": EXAMPLES[item["payload"]["field_id"]]}).is_success
        with SessionLocal() as session:
            stored = session.get(ExtractionResultRecord, rid).fields
            assert set(stored) == set(ids) and all(f["verified_by"] == "person" for f in stored.values())
    assert client.get("/review", params={"batch_id": batch}).json() == []
    exported = client.get(f"/documents/batch/{batch}/export").json()["documents"]
    assert len(exported) == len(cases)
    for doc in exported:
        values = doc["pages"][0]["fields"]
        assert set(values) == set(ids)
        assert all(f["status"] == "confirmed" for f in values.values())


@pytest.mark.parametrize("ids", [[], ["currency", "currency"], ["unknown"]])
def test_invalid_selections_never_expand(client, redis_conn, monkeypatch, ids):
    monkeypatch.setattr(config, "INTEGRATION_API_ENABLED", True)
    for build in (page_reader.build_prompt, page_reader.build_skeleton_prompt, page_reader.build_schema):
        with pytest.raises(ValueError):
            build(only=ids)
    result = page_reader.read_page(bill("match")[1], SPECS[0], only=ids)
    assert not result.ok and result.fields == {} and result.attempts == 0
    for path, key in [("/documents/batch", "files"), ("/api/v1/awbs", "file")]:
        response = client.post(path, files={key: bill("match")}, data={"field_ids": json.dumps(ids)})
        assert response.status_code == 422
        assert response.json()["detail"]["reason_code"] == "unsupported_field_list"
    assert job_queue.get_queue().count == 0


@pytest.mark.parametrize("ids", [["currency", "currency"], [" "]])
def test_invalid_template_ids_cannot_be_saved(client, unique_doc_type, ids):
    field = next(f for f in AIR_WAYBILL.fields if f.id == "currency")
    response = client.post("/templates", json={
        "template_id": unique_doc_type,
        "anchors": [{"text": "HEADER", "bbox": [.04, .02, .5, .10], "match_threshold": .8}],
        "fields": [{**field.model_dump(mode="json"), "id": fid} for fid in ids],
    })
    assert response.status_code == 422
