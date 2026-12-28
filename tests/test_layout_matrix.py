# ruff: noqa: F811  (pytest fixtures imported from tests/test_crop_layouts.py are 'redefined' as test parameters)
"""Day 3 acceptance matrix: every saved layout against every synthetic page variant.

A false match (a page accepted under a layout it is not) and a false rejection (a page refused under its own layout)
are counted separately, as the guide asks. False matches must be zero; false rejections are pinned so that any change
in them is a visible decision. Synthetic pages only; logs must carry no page text."""

import logging

import pytest
from PIL import Image, ImageDraw, ImageFilter

from app import config
from app.modules import pipeline
from app.modules import type_identification as identify
from tests.page_fixtures import _font
from tests.test_crop_layouts import layouts, png, sample  # noqa: F401

LAYOUTS = ("full", "upper", "lower")


def other_form() -> Image.Image:
    """Same frame as the full sample, different printed headings: same shape, wrong form."""
    page = Image.new("RGB", (1000, 1600), "white")
    draw = ImageDraw.Draw(page)
    for y, text in [
        (60, "PACKING LIST"),
        (350, "EUR"),
        (650, "ITEM COUNT"),
        (1150, "GBP"),
        (1450, "SIGNATURE"),
    ]:
        draw.text((95, y), text, font=_font(40), fill="black")
    return page


def tilt(image: Image.Image, degrees: float) -> Image.Image:
    return image.rotate(
        degrees, expand=False, fillcolor="white", resample=Image.Resampling.BICUBIC
    )


def blank_lower_half(image: Image.Image) -> Image.Image:
    page = image.copy()
    page.paste("white", (0, 800, 1000, 1600))
    return page


# name -> (how to make it from the full sample, the layout it truly is; None = no saved layout should accept it)
VARIANTS = {
    "full": (lambda p: p, "full"),
    "full_clipped_rescaled": (
        lambda p: p.crop((0, 12, 1000, 1590)).resize((800, 1262)),
        "full",
    ),
    "full_tilted": (lambda p: tilt(p, 1.5), "full"),
    "full_mild_blur": (lambda p: p.filter(ImageFilter.GaussianBlur(1.5)), "full"),
    "full_heavy_blur": (lambda p: p.filter(ImageFilter.GaussianBlur(22)), None),
    "full_lower_half_blank": (blank_lower_half, None),
    # A whole page squashed into a half-page frame: the labels sit where the full layout expects them, so only the
    # frame check can refuse it. Never stretch or squash a page onto a layout.
    "full_squashed_to_half": (lambda p: p.resize((1000, 800)), None),
    "full_stretched_wide": (lambda p: p.resize((1600, 1600)), None),
    "upper": (lambda p: p.crop((0, 0, 1000, 800)), "upper"),
    "upper_clipped": (lambda p: p.crop((0, 10, 1000, 795)), "upper"),
    "lower": (lambda p: p.crop((0, 800, 1000, 1600)), "lower"),
    "lower_tilted": (lambda p: tilt(p.crop((0, 800, 1000, 1600)), 1.5), "lower"),
    "other_form": (lambda p: other_form(), None),
    "other_form_upper": (lambda p: other_form().crop((0, 0, 1000, 800)), None),
}

# Refused under their own layout today. Pinned, not hidden: shrinking this set is an improvement, growing it is not.
KNOWN_FALSE_REJECTIONS: set[tuple[str, str]] = set()


def decisions(layouts) -> dict[tuple[str, str], bool]:
    base = sample()
    return {
        (kind, name): identify.identify_document_type(
            png(make(base)), layouts[kind].template_id
        ).confirmed
        for name, (make, _) in VARIANTS.items()
        for kind in LAYOUTS
    }


def test_false_matches_and_false_rejections_are_counted_separately(layouts):
    seen = decisions(layouts)
    false_matches = sorted(
        k for k, ok in seen.items() if ok and VARIANTS[k[1]][1] != k[0]
    )
    false_rejections = {
        k for k, ok in seen.items() if not ok and VARIANTS[k[1]][1] == k[0]
    }
    true_matches = sum(ok for k, ok in seen.items() if VARIANTS[k[1]][1] == k[0])
    print(  # the aggregate the acceptance check records; run with -s to see it
        f"\nlayout matrix: {len(seen)} cells, {true_matches} right matches, "
        f"{len(false_matches)} false matches, {len(false_rejections)} false rejections {sorted(false_rejections)}"
    )
    assert false_matches == []
    assert false_rejections == KNOWN_FALSE_REJECTIONS


@pytest.mark.parametrize(
    "name", ["upper", "lower", "full_lower_half_blank", "full_squashed_to_half", "other_form"]
)
def test_a_mismatch_is_logged_with_its_reason_and_no_page_text(
    layouts, monkeypatch, caplog, name
):
    monkeypatch.setattr(config, "READER_MODE", "template")
    make, _ = VARIANTS[name]
    with caplog.at_level(logging.DEBUG):
        result = pipeline.process_page(
            png(make(sample())), 0, layouts["full"].template_id, template_version=1
        )
    assert not result.result.template_matched
    layout_lines = [
        r.getMessage() for r in caplog.records if "layout=" in r.getMessage()
    ]
    assert layout_lines and all(
        "layout=full" in m and "status=no_match" in m for m in layout_lines
    )
    assert any("reason=page_shape" in m or "reason=anchors" in m for m in layout_lines)
    text = " ".join(r.getMessage() for r in caplog.records)
    for printed in (
        "AIR WAYBILL",
        "EUR",
        "GBP",
        "CARGO DETAILS",
        "ROUTING DETAILS",
        "DELIVERY NOTE",
        "PACKING LIST",
    ):
        assert printed not in text
