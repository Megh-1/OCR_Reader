"""Hand-made stored results for review tests. A result needs evidence on its page before any of its values may be handled in bulk."""

CELL = [0.1, 0.1, 0.4, 0.2]


def with_evidence(fields) -> dict:
    """ExtractionResultRecord columns giving every field a recorded template box (the template path read it there), so a test of the tier rules
    is not also a test of the evidence rules (those are in test_review_evidence.py)."""
    return {"page_image": b"page", "page_meta": {"field_boxes": {f: CELL for f in fields}}}
