"""
SYNTHETIC ROBUSTNESS CHECKS of the page-preparation steps (orientation, skew removal, page flattening, quality measurements) against known degradations.
Pass/fail on what a step does; never an accuracy figure. See conftest.py.
"""

import io

import numpy as np
import pytest
from PIL import Image

from app import config
from app.modules import page_quality, preprocessing
from tests.page_fixtures import blurred, darkened, photographed, skewed, text_page, to_png, turned_ccw

PAGE = text_page()
DEGRADATIONS = {
    "clean": lambda im: im,
    "blur": lambda im: blurred(im, 1.5),
    "dim": lambda im: darkened(im, 0.65),
    "noise": lambda im: Image.fromarray(np.clip(np.array(im).astype(np.int16) + np.random.default_rng(3).normal(0, 12, np.array(im).shape), 0, 255).astype(np.uint8)),
}


@pytest.mark.parametrize("degradation", sorted(DEGRADATIONS))
@pytest.mark.parametrize("turn", [90, 180, 270])
def test_orientation_is_recovered_under_degradation(turn, degradation):
    page = to_png(turned_ccw(DEGRADATIONS[degradation](PAGE), turn))
    result = preprocessing.correct_orientation(page, config.ORIENTATION_MIN_CONFIDENCE)
    if degradation == "blur":
        # Measured: a 1.5 px blur drops OSD's confidence on this page to about 1.0-1.1, under the 1.5 gate, so a blurred sideways page is LEFT ALONE
        # (never turned the wrong way). That is the gate working as designed and a known limit; the assertion is "right turn or no turn".
        assert result.applied_cw in (0, turn)
    else:
        assert result.applied_cw == turn


@pytest.mark.parametrize("degradation", sorted(DEGRADATIONS))
def test_an_upright_degraded_page_is_never_turned(degradation):
    page = to_png(DEGRADATIONS[degradation](PAGE))
    assert preprocessing.correct_orientation(page, config.ORIENTATION_MIN_CONFIDENCE).applied_cw == 0


@pytest.mark.parametrize("angle", [-7.0, -4.0, -2.0, -1.0, 1.0, 2.0, 4.0, 7.0])
def test_skew_up_to_the_cap_is_removed_by_the_vlm_profile(angle):
    v = preprocessing.preprocess_for_vlm(to_png(skewed(PAGE, angle)))
    assert "deskew" in v.applied
    after = np.array(Image.open(io.BytesIO(v.image_bytes)).convert("L"))
    assert abs(preprocessing.estimate_skew_angle(after).angle) < 1.0


@pytest.mark.parametrize("tilt", [0.02, 0.05, 0.08])
def test_a_photographed_page_is_found_and_flattened(tilt):
    v = preprocessing.preprocess_for_vlm(to_png(photographed(text_page(colour_mark=True), tilt=tilt), dpi=None))
    assert v.document_detected and "perspective" in v.applied
    out = np.array(Image.open(io.BytesIO(v.image_bytes)).convert("L"))
    assert out.mean() > 150  # the table around the page is cropped away


def test_the_measurements_move_the_right_way_as_a_page_degrades():
    sharp = [page_quality.sharpness(np.array(blurred(PAGE, s))) for s in (0.01, 0.7, 1.4, 2.8)]
    assert sharp == sorted(sharp, reverse=True)
    means = [page_quality.brightness(np.array(darkened(PAGE, f)))["mean"] for f in (1.0, 0.8, 0.6, 0.4)]
    assert means == sorted(means, reverse=True)
    dpis = [page_quality.assess_page(to_png(PAGE.resize((int(PAGE.width * f), int(PAGE.height * f))), dpi=None))["est_dpi_if_a4"] for f in (1.0, 0.75, 0.5)]
    assert dpis == sorted(dpis, reverse=True)
