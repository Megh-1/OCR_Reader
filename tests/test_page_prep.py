"""
Phase A, no GPU and no real model: orientation (90/180/270), the colour-preserving VLM profile, page quality measurements, the raw-vs-preprocessed
switch, what is stored (the untouched original, the measurements) and that review highlights stay aligned. Page readers are mocked; the images are
synthetic and used only to test behaviour, never to report accuracy.
"""

import io
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

import app.modules.pipeline as pipeline
from app import config
from app.db import SessionLocal
from app.models.extraction_result import ExtractionResultRecord, PageOriginalRecord
from app.modules import ingestion, output_compiler, page_pipeline, page_prep, page_quality, preprocessing
from app.modules.grounding import PageText
from app.modules.page_reader import FIELD_IDS, PageRead, ReadField
from app.modules.preprocessing import OrientationEstimate
from app.modules.vlm_reader.engines import EngineSpec
from scripts.seed_templates import AIR_WAYBILL, seed
from tests.page_fixtures import A4_200DPI, blurred, darkened, photographed, skewed, text_page, to_png, turned_ccw

GOOD_AWB = "176-12345675"
SPECS = [EngineSpec(name=n, kind="openai_compatible", role="page", url="http://x.invalid/v1", model="m") for n in ("page_a", "page_b")]


def pixels(png: bytes) -> np.ndarray:
    return np.array(Image.open(io.BytesIO(png)).convert("RGB"))


def stub_osd(monkeypatch, turn: int, confidence: float = 9.0):
    monkeypatch.setattr(preprocessing, "estimate_orientation", lambda gray: OrientationEstimate(turn, confidence, "osd"))


# ----- orientation: the real detector, the real direction ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("turn", [90, 180, 270])
def test_a_turned_page_is_turned_back_exactly(turn):
    upright = text_page()
    sideways = to_png(turned_ccw(upright, turn))
    result = preprocessing.correct_orientation(sideways, config.ORIENTATION_MIN_CONFIDENCE)
    assert result.applied_cw == turn and result.estimate.method == "osd"
    # exact: no resampling, the very pixels of the upright page (so nothing but the orientation changed)
    assert np.array_equal(pixels(result.image_bytes), pixels(to_png(upright)))
    assert Image.open(io.BytesIO(result.image_bytes)).info.get("dpi") is not None  # the dpi tag survives the turn


def test_an_upright_page_comes_back_as_the_same_bytes():
    upright = to_png(text_page())
    result = preprocessing.correct_orientation(upright, config.ORIENTATION_MIN_CONFIDENCE)
    assert result.applied_cw == 0 and result.image_bytes is upright


def test_a_low_confidence_turn_is_not_applied_and_a_confident_one_is():
    sideways = to_png(turned_ccw(text_page((800, 1100)), 90))
    unsure = preprocessing.correct_orientation(sideways, 1.5, estimate=OrientationEstimate(90, 0.8, "osd"))
    assert unsure.applied_cw == 0 and unsure.image_bytes is sideways
    sure = preprocessing.correct_orientation(sideways, 1.5, estimate=OrientationEstimate(90, 1.5, "osd"))
    assert sure.applied_cw == 90 and Image.open(io.BytesIO(sure.image_bytes)).size == (800, 1100)


def test_a_page_the_detector_cannot_read_is_left_alone():
    blank = to_png(Image.new("L", (800, 1100), 255))
    result = preprocessing.correct_orientation(blank, config.ORIENTATION_MIN_CONFIDENCE)
    assert result.applied_cw == 0 and result.image_bytes is blank and result.estimate.method == "unavailable"


def test_exif_orientation_of_a_phone_photo_is_applied_at_ingestion():
    img = Image.new("RGB", (400, 300), "white")  # landscape pixels, tagged "rotate 90 clockwise to display"
    exif = Image.Exif()
    exif[0x0112] = 6
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    (page,) = ingestion.normalize_image(buf.getvalue())
    assert Image.open(io.BytesIO(page)).size == (300, 400)


# ----- the preparation step: text-native pages, switches, never raises -----------------------------------------------------------------------------------


def test_a_text_native_page_is_not_turned_nor_measured_for_skew(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("OSD must not run on a page with a text layer")

    monkeypatch.setattr(preprocessing.pytesseract, "image_to_osd", boom)
    page = to_png(turned_ccw(text_page((800, 1100)), 90))
    prep = page_prep.prepare_page(page, text_layer=SimpleNamespace(words=()))
    assert prep.image_bytes is page and prep.turned_cw == 0 and prep.text_native
    assert "sharpness" not in prep.quality and prep.quality["text_native"] is True


def test_prepare_page_turns_and_records_it(monkeypatch):
    stub_osd(monkeypatch, 90)
    page = to_png(turned_ccw(text_page((800, 1100)), 90))
    prep = page_prep.prepare_page(page, None)
    assert prep.turned_cw == 90 and prep.original_bytes is page and prep.image_bytes is not page
    assert prep.quality["orientation"]["applied_cw"] == 90 and "rotated_to_upright" in prep.quality["flags"]


def test_orientation_correction_can_be_switched_off(monkeypatch):
    stub_osd(monkeypatch, 90)
    monkeypatch.setattr(config, "ORIENTATION_CORRECTION", False)
    page = to_png(turned_ccw(text_page((800, 1100)), 90))
    prep = page_prep.prepare_page(page, None)
    assert prep.image_bytes is page and prep.turned_cw == 0


def test_preparation_never_raises(monkeypatch):
    monkeypatch.setattr(preprocessing, "correct_orientation", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(page_prep, "correct_orientation", preprocessing.correct_orientation)
    page = to_png(text_page((800, 1100)))
    prep = page_prep.prepare_page(page, None)
    assert prep.image_bytes is page and prep.quality["flags"] == [] and "error" in prep.quality


# ----- the VLM profile -----------------------------------------------------------------------------------------------------------------------------------


def test_the_vlm_profile_leaves_a_text_native_page_alone():
    page = to_png(text_page((800, 1100)))
    v = preprocessing.preprocess_for_vlm(page, text_native=True)
    assert v.image_bytes is page and v.skipped == "text_native" and v.applied == []


def test_the_vlm_profile_removes_skew_and_keeps_colour_and_size_sensible():
    page = text_page(colour_mark=True)
    skewed_png = to_png(skewed(page, 4.0))
    v = preprocessing.preprocess_for_vlm(skewed_png)
    assert "deskew" in v.applied and abs(v.skew_angle_applied) > 3
    out = Image.open(io.BytesIO(v.image_bytes))
    assert out.mode == "RGB"  # colour kept, not greyscale and not binary
    arr = np.array(out)
    red = (arr[..., 0] > 150) & (arr[..., 1] < 90) & (arr[..., 2] < 90)
    assert red.sum() > 5000  # the red stamp is still red
    assert len(np.unique(arr)) > 2  # not binarised
    gray_after = np.array(out.convert("L"))
    assert abs(preprocessing.estimate_skew_angle(gray_after).angle) < 1.0  # the skew is gone
    # no content is lost to a clipped corner: the canvas grew, it did not shrink
    assert out.width >= Image.open(io.BytesIO(skewed_png)).width * 0.99


def test_the_vlm_profile_flattens_a_photographed_page():
    photo = to_png(photographed(text_page(colour_mark=True)), dpi=None)
    v = preprocessing.preprocess_for_vlm(photo)
    assert v.document_detected and "perspective" in v.applied
    out = Image.open(io.BytesIO(v.image_bytes))
    assert out.mode == "RGB" and 0.55 < out.width / out.height < 0.85  # an upright A4-like page again (0.707), not the dark table around it
    assert np.array(out.convert("L")).mean() > 150  # the dark background is cropped away


def test_the_vlm_profile_returns_the_same_bytes_when_nothing_applies():
    page = to_png(text_page((1000, 1400)), dpi=300)  # upright, no skew, resolution already at the target
    v = preprocessing.preprocess_for_vlm(page, source_dpi=300)
    assert v.applied == [] and v.image_bytes is page


# ----- quality measurements ----------------------------------------------------------------------------------------------------------------------------------


def test_sharpness_falls_as_a_page_is_blurred():
    page = text_page()
    values = [page_quality.sharpness(np.array(blurred(page, s))) for s in (0.01, 1, 2, 4)]
    assert values == sorted(values, reverse=True) and values[0] > 10 * values[-1]


def test_advisory_flags_follow_the_measurements(monkeypatch):
    monkeypatch.setattr(preprocessing.pytesseract, "image_to_osd", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no osd")))
    clean = page_quality.assess_page(to_png(text_page()))
    assert clean["flags"] == [] and clean["est_dpi_if_a4"] == pytest.approx(200, abs=1) and clean["dpi_tag"] == 200
    soft = page_quality.assess_page(to_png(blurred(text_page(), 4)))
    assert "possibly_blurry" in soft["flags"]
    dark = page_quality.assess_page(to_png(darkened(text_page(), 0.4)))
    assert "dark" in dark["flags"]
    small = page_quality.assess_page(to_png(text_page((800, 1100)), dpi=None))
    assert "low_resolution" in small["flags"] and small["dpi_tag"] is None
    tilted = page_quality.assess_page(to_png(skewed(text_page(), 6.0)))
    assert "skewed" in tilted["flags"] and tilted["skew"]["angle"] != 0


def test_a_page_that_cannot_be_measured_reports_an_error_not_an_exception():
    report = page_quality.assess_page(b"not an image")
    assert "error" in report and report["flags"] == []


# ----- through process_page, with mocked readers -------------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module", autouse=True)
def _seeded():
    seed([AIR_WAYBILL])


@pytest.fixture()
def page_mode(monkeypatch):
    monkeypatch.setattr(config, "READER_MODE", "page_first")
    monkeypatch.setattr(config, "READER_PAGE_ENGINES", ["page_a", "page_b"])
    monkeypatch.setattr(page_pipeline, "configured_specs", lambda: SPECS)
    monkeypatch.setattr(pipeline, "identify_document_type", lambda *a, **k: SimpleNamespace(confirmed=False, reason="no_match", template_id=None, version=None, alignment=None))
    monkeypatch.setattr(page_pipeline, "page_text", lambda *a, **k: PageText(layer="", ocr=f"waybill {GOOD_AWB} emirates dangerous goods"))


@pytest.fixture()
def seen(monkeypatch):
    """Records the bytes each page engine is handed, and answers with the same reading from both."""
    calls: dict[str, bytes] = {}

    def fake(png, spec, **kw):
        calls[spec.name] = png
        fields = {fid: ReadField(value="", source_text="") for fid in FIELD_IDS}
        fields["awb_number"] = ReadField(value=GOOD_AWB, source_text=GOOD_AWB)
        fields["nature_of_goods"] = ReadField(value="dangerous goods", source_text="dangerous goods")
        return PageRead(fields=fields, ok=True, reason=None, engine=spec.name)

    monkeypatch.setattr(page_pipeline.page_reader, "read_page", fake)
    return calls


def tiers(page) -> dict:
    return {fid: (f.approval_tier, f.needs_review) for fid, f in page.result.fields.items()}


def test_raw_is_the_default_and_both_engines_get_the_upright_page_bytes(page_mode, seen, monkeypatch):
    assert config.READER_VLM_INPUT == "raw"
    stub_osd(monkeypatch, 90)
    upright = text_page((1000, 1400))
    sideways = to_png(turned_ccw(upright, 90))
    pipeline.process_page(sideways, 0, None)
    assert set(seen) == {"page_a", "page_b"} and seen["page_a"] is seen["page_b"]  # the very same bytes to both engines
    assert np.array_equal(pixels(seen["page_a"]), pixels(to_png(upright)))  # turned upright, otherwise untouched


def test_preprocessed_input_reaches_both_engines_and_differs_from_raw(page_mode, seen, monkeypatch):
    stub_osd(monkeypatch, 0, 0.0)
    page = to_png(skewed(text_page((1400, 1980), colour_mark=True), 4.0), dpi=200)
    pipeline.process_page(page, 0, None)
    raw_bytes = dict(seen)
    seen.clear()
    monkeypatch.setattr(config, "READER_VLM_INPUT", "preprocessed")
    result = pipeline.process_page(page, 0, None)
    assert seen["page_a"] is seen["page_b"] and seen["page_a"] != raw_bytes["page_a"]
    assert Image.open(io.BytesIO(seen["page_a"])).mode == "RGB"
    meta = client_meta(result.extraction_result_id)
    assert meta["vlm_input"]["mode"] == "preprocessed" and "deskew" in meta["vlm_input"]["applied"] and meta["vlm_input"]["used"] is True


def test_a_text_native_page_gets_the_same_bytes_in_either_mode(page_mode, seen, monkeypatch):
    page = to_png(skewed(text_page((1000, 1400)), 3.0))
    layer = SimpleNamespace(words=())
    pipeline.process_page(page, 0, None, text_layer=layer)
    raw_bytes = dict(seen)
    seen.clear()
    monkeypatch.setattr(config, "READER_VLM_INPUT", "preprocessed")
    pipeline.process_page(page, 0, None, text_layer=layer)
    assert seen["page_a"] == raw_bytes["page_a"] == page  # geometry is skipped for a page with a text layer


def test_an_unknown_input_mode_falls_back_to_raw(monkeypatch):
    monkeypatch.setattr(config, "READER_VLM_INPUT", "bogus")
    assert page_prep.vlm_input_mode() == "raw"


def test_the_template_path_reads_the_same_upright_page(page_mode, seen, monkeypatch):
    stub_osd(monkeypatch, 90)
    sideways = to_png(turned_ccw(text_page((1000, 1400)), 90))
    got = []
    real = pipeline.preprocess_image
    monkeypatch.setattr(pipeline, "preprocess_image", lambda b, *a, **k: (got.append(b), real(b, *a, **k))[1])
    pipeline.process_page(sideways, 0, None)
    assert got and got[0] is not sideways and Image.open(io.BytesIO(got[0])).size == (1000, 1400)  # pass 1 saw the turned page


def client_meta(result_id: int) -> dict:
    with SessionLocal() as session:
        return session.get(ExtractionResultRecord, result_id).page_meta


def test_quality_flags_never_change_a_field_tier(page_mode, seen, monkeypatch):
    stub_osd(monkeypatch, 0, 0.0)
    clean = pipeline.process_page(to_png(text_page((1400, 1980))), 0, None)
    soft = pipeline.process_page(to_png(blurred(text_page((1400, 1980)), 4)), 0, None)
    assert "possibly_blurry" in client_meta(soft.extraction_result_id)["quality"]["flags"]
    assert "possibly_blurry" not in client_meta(clean.extraction_result_id)["quality"]["flags"]
    assert tiers(clean) == tiers(soft)  # advisory only: grounding, rules and agreement decide, and they saw the same readings


# ----- what is stored; the highlight stays aligned ----------------------------------------------------------------------------------------------------------------


def test_the_untouched_original_is_stored_apart_from_the_review_image(page_mode, seen, monkeypatch, client):
    stub_osd(monkeypatch, 90)
    sideways = to_png(turned_ccw(text_page((1000, 1400)), 90))
    result = pipeline.process_page(sideways, 0, None)
    rid = result.extraction_result_id

    page = client.get(f"/results/{rid}/page").json()
    assert page["has_original"] is True and page["orientation"]["applied_cw"] == 90 and "rotated_to_upright" in page["quality"]["flags"]

    original = client.get(f"/results/{rid}/original")
    assert original.status_code == 200
    stored = Image.open(io.BytesIO(original.content))
    assert stored.size == (1400, 1000)  # still sideways, as ingested
    import hashlib

    assert original.headers["x-page-sha256"] == hashlib.sha256(sideways).hexdigest()
    review = Image.open(io.BytesIO(client.get(f"/results/{rid}/image").content))
    assert review.height > review.width  # the review image is the upright page

    summaries = {r["id"]: r for r in client.get("/results").json()}
    assert "rotated_to_upright" in summaries[rid]["quality_flags"]

    with SessionLocal() as session:  # the original is not loaded with the result row, and goes with it
        assert session.get(PageOriginalRecord, rid) is not None
        session.delete(session.get(ExtractionResultRecord, rid))
        session.commit()
        assert session.get(PageOriginalRecord, rid) is None


def test_original_storage_can_be_switched_off_or_kept_lossless(page_mode, seen, monkeypatch):
    stub_osd(monkeypatch, 0, 0.0)
    monkeypatch.setattr(config, "STORE_ORIGINAL_PAGE", False)
    result = pipeline.process_page(to_png(text_page((800, 1100))), 0, None)
    with SessionLocal() as session:
        assert session.get(PageOriginalRecord, result.extraction_result_id) is None
    png = to_png(text_page((800, 1100)))
    monkeypatch.setattr(output_compiler, "ORIGINAL_PAGE_MAX_LONG_EDGE_PX", 0)
    rec = output_compiler.make_original_record(png)
    assert rec["image"] == png and rec["media_type"] == "image/png" and (rec["width"], rec["height"]) == (800, 1100)


def test_a_large_original_is_downscaled_and_its_sha_is_of_the_source(monkeypatch):
    png = to_png(text_page(A4_200DPI))
    rec = output_compiler.make_original_record(png)
    assert max(rec["width"], rec["height"]) <= config.ORIGINAL_PAGE_MAX_LONG_EDGE_PX and rec["media_type"] == "image/jpeg"
    assert (rec["source_width"], rec["source_height"]) == A4_200DPI and len(rec["sha256"]) == 64


def test_the_review_highlight_is_in_the_same_coordinates_whether_or_not_the_scan_was_sideways(page_mode, seen, monkeypatch, client):
    upright_img = text_page((1654, 2338))
    stub_osd(monkeypatch, 0, 0.0)
    upright = pipeline.process_page(to_png(upright_img), 0, None)
    stub_osd(monkeypatch, 90)
    sideways = pipeline.process_page(to_png(turned_ccw(upright_img, 90)), 0, None)

    def places(rid):  # the synthetic page repeats its sentences, so the value may be located once or in several places
        out = client.get(f"/results/{rid}/locate", params={"field_id": "nature_of_goods"}).json()
        return out["status"], sorted(out["boxes"] or [box for place in out["candidates"] for box in place])

    (status_a, a), (status_b, b) = places(upright.extraction_result_id), places(sideways.extraction_result_id)
    assert status_a == status_b and a and len(a) == len(b)
    for box_a, box_b in zip(a, b):  # [x0, y0, x1, y1] as fractions of the page
        assert box_a == pytest.approx(box_b, abs=0.02)
