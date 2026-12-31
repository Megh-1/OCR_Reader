"""The whole-page reader (app/modules/page_reader.py) against a mocked OpenAI-compatible engine: valid, invalid, partial and failing replies."""

import io
import json

import httpx
from PIL import Image

from app.modules import page_reader as pr
from app.modules.vlm_reader.engines import EngineSpec
from scripts.seed_templates import AIR_WAYBILL

SPEC = EngineSpec(name="page_test", kind="openai_compatible", role="page", url="http://engine.invalid/v1", model="m", timeout_s=5)


def _png(size=(800, 1100)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, "white").save(buf, "PNG")
    return buf.getvalue()


def _reply(content: str, status: int = 200):
    def handler(request: httpx.Request) -> httpx.Response:
        handler.calls.append(json.loads(request.content))
        return httpx.Response(status, json={"choices": [{"message": {"content": content}}]})
    handler.calls = []
    return handler


def _read(handler, **kw):
    return pr.read_page(_png(), SPEC, transport=httpx.MockTransport(handler), **kw)


def _full(values: dict[str, str]) -> str:
    return json.dumps({fid: {"value": values.get(fid, ""), "source_text": values.get(fid, "")} for fid in pr.FIELD_IDS})


def test_field_definitions_cover_exactly_the_template_fields():
    assert pr.FIELD_IDS == [f.id for f in AIR_WAYBILL.fields]
    assert len(pr.FIELD_IDS) == 33


def test_a_valid_reply_is_parsed_per_field_with_its_source_text():
    h = _reply(_full({"awb_number": "176-06480751", "carrier": "EMIRATES"}))
    r = _read(h)
    assert r.ok and r.reason is None and r.attempts == 1
    assert r.fields["awb_number"].value == "176-06480751" and r.fields["awb_number"].source_text == "176-06480751"
    assert r.fields["shipper_name"].value == ""
    body = h.calls[0]
    assert body["temperature"] == 0 and body["response_format"]["type"] == "json_schema"
    assert body["messages"][0]["content"][0]["image_url"]["url"].startswith("data:image/png;base64,")


def test_the_prompt_names_every_field_and_carries_no_document_value():
    prompt = pr.build_prompt()
    assert all(f'"{fid}"' in prompt for fid in pr.FIELD_IDS)
    assert "<embedded_text>" not in prompt
    assert "<embedded_text>" in pr.build_prompt(layer_text="ANY WORDS")


def test_a_partial_reply_fills_the_missing_fields_with_blanks():
    r = _read(_reply(json.dumps({"awb_number": {"value": "123-55255869", "source_text": "x"}})))
    assert r.ok and r.fields["awb_number"].value == "123-55255869" and r.fields["total_prepaid"].value == ""
    assert set(r.fields) == set(pr.FIELD_IDS)


def test_a_reply_in_a_code_fence_or_with_plain_string_cells_still_parses():
    fenced = "```json\n" + json.dumps({"carrier": "SOME AIRLINE"}) + "\n```"
    assert _read(_reply(fenced)).fields["carrier"].value == "SOME AIRLINE"



def test_a_reply_with_unescaped_printed_quotes_keeps_every_field_and_every_character():
    # GLM-OCR's reply on a page whose accounting box prints quotation marks (DEV document 11 failed in every run).
    reply = '{\n  "carrier": "SOME AIR",\n  "accounting_information": ""SAMPLE NOTE" ABC",\n  "pieces_rcp": "2"\n}'
    r = _read(_reply(reply))
    assert r.ok and r.attempts == 1
    assert r.fields["accounting_information"].value == '"SAMPLE NOTE" ABC'
    assert r.fields["carrier"].value == "SOME AIR" and r.fields["pieces_rcp"].value == "2"


def test_the_line_fallback_refuses_a_reply_it_cannot_read_line_by_line():
    for reply in ('{\n  "carrier": "A "B" C", "awb_number": "1"\n}',     # two entries on one line
                  '{\n  "carrier": "A "B" C",\n  some prose\n}',        # a line that is not an entry
                  '{\n  "carrier": "A "B"",\n  "carrier": "X"\n}'):     # a repeated key
        r = _read(_reply(reply))
        assert not r.ok and r.reason == "reader_failed"


_IDS = ["carrier", "pieces_rcp"]


def _values(body: str):
    out = pr.parse_reply(body, _IDS)
    return None if out is None else {k: v.value for k, v in out.items()}


def test_the_line_fallback_keeps_printed_quotes_exactly_as_read():
    assert _values('{\n "carrier": "A "B" C",\n "pieces_rcp": "2"\n}') == {"carrier": 'A "B" C', "pieces_rcp": "2"}
    assert _values('{\n "carrier": ""X"",\n "pieces_rcp": "2"\n}') == {"carrier": '"X"', "pieces_rcp": "2"}
    assert _values('{\n "carrier": "A "B", C",\n "pieces_rcp": "2"\n}') == {"carrier": 'A "B", C', "pieces_rcp": "2"}
    assert _values('{\n "carrier": "A \\"B\\" "C"",\n "pieces_rcp": "2"\n}') == {"carrier": 'A "B" "C"', "pieces_rcp": "2"}
    assert _values('{\n "carrier": "A "B"",\n "pieces_rcp": 2\n}') == {"carrier": 'A "B"', "pieces_rcp": "2"}
    assert _values('```json\n{\n "carrier": "A "B"",\n "pieces_rcp": "2"\n}\n```') == {"carrier": 'A "B"', "pieces_rcp": "2"}


def test_the_line_fallback_accepts_a_trailing_comma_without_changing_any_value():
    assert _values('{\n "carrier": "A",\n "pieces_rcp": "2",\n}') == {"carrier": "A", "pieces_rcp": "2"}
    assert _values('{\n "carrier": "A "B"",\n "pieces_rcp": "2",\n}') == {"carrier": 'A "B"', "pieces_rcp": "2"}


def test_the_line_fallback_keeps_valid_backslash_escapes_and_refuses_doubtful_ones():
    assert _values('{\n "carrier": "A\\\\B "C"",\n "pieces_rcp": "2"\n}') == {"carrier": 'A\\B "C"', "pieces_rcp": "2"}
    for body in ('{\n "carrier": "A\\B "C"",\n "pieces_rcp": "2"\n}',      # not a JSON escape
                 '{\n "carrier": "ABC\\",\n "pieces_rcp": "2"\n}',         # the closing quote is escaped
                 '{\n "carrier": "A\\\\"B",\n "pieces_rcp": "2"\n}'):      # an escaped backslash, then a bare quote
        assert _values(body) is None


def test_the_line_fallback_refuses_malformed_and_truncated_replies():
    for body in ('{\n "carrier": "A "B"",\n "carrier": "X"\n}',               # a repeated key
                 '{\n "carrier" "A "B"",\n "pieces_rcp": "2"\n}',             # no colon
                 '{\n "carrier": "A "B,\n "pieces_rcp": "2"\n}',              # an unterminated value
                 '{"carrier": "A "B"", "pieces_rcp": "2"}',                   # not one field per line
                 '{\n "carrier": "A "B"\n C",\n "pieces_rcp": "2"\n}',        # a value broken over two lines
                 '{\n "carrier": {"value": "A "B"", "source_text": "x"},\n "pieces_rcp": "2"\n}',  # a nested cell
                 '{\n "carrier": "A "B"",\n "pieces_rcp": "2',               # truncated: no closing brace
                 '{\n "carrier": {\n  "value": "A "B"",\n  "source_text": "x"\n }'):  # truncated after an inner brace
        assert _values(body) is None


def test_invalid_json_is_retried_once_then_every_field_is_blank_with_reader_failed():
    h = _reply("I cannot read this page")
    r = _read(h)
    assert not r.ok and r.reason == "reader_failed" and r.attempts == 2 and len(h.calls) == 2
    assert all(f.value == "" for f in r.fields.values())


def test_the_second_attempt_can_rescue_an_invalid_first_reply():
    replies = iter(["not json", _full({"carrier": "X AIR"})])

    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": next(replies)}}]})

    r = _read(handler)
    assert r.ok and r.attempts == 2 and r.fields["carrier"].value == "X AIR"


def test_a_timeout_or_server_error_never_raises():
    def boom(request):
        raise httpx.ReadTimeout("slow", request=request)

    r = _read(boom)
    assert not r.ok and r.reason == "reader_failed" and r.attempts == 2
    assert not _read(_reply("{}", status=500)).ok


def test_an_undecodable_image_is_a_failed_page_not_a_crash():
    r = pr.read_page(b"not an image", SPEC, transport=httpx.MockTransport(_reply(_full({}))))
    assert not r.ok and r.reason == "reader_failed"


def test_the_page_is_scaled_down_never_up():
    _b64, size = pr.encode_image(_png((1000, 4000)), 2000)
    assert max(size) == 2000
    _b64, size = pr.encode_image(_png((500, 700)), 2000)
    assert size == (500, 700)


def test_normaliser_repairs_by_type_and_leaves_the_rest():
    assert pr.normalise_value("awb_number", "205-8434 0115") == "205-84340115"
    assert pr.normalise_value("awb_number", "20584340115") == "205-84340115"
    assert pr.normalise_value("total_prepaid", "237.390.00") == "237,390.00"
    assert pr.normalise_value("gross_weight", "AS 500.00") == "500.00"
    assert pr.normalise_value("total_charge", "1,234.00") == "1,234.00"
    assert pr.normalise_value("shipper_name", "AS 500.00") == "AS 500.00"
    assert pr.normalise_value("awb_number", "garbage") == "garbage"


def test_halves_reads_each_part_and_a_part_value_replaces_the_whole_page_one():
    top, bottom = pr.TOP_FIELDS, pr.BOTTOM_FIELDS
    replies = iter([_full({"carrier": "WHOLE", "total_prepaid": "1.00"}), _full({"carrier": "UPPER"}), _full({"total_prepaid": ""})])

    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": next(replies)}}]})

    r = _read(handler, halves=True)
    assert r.fields["carrier"].value == "UPPER"  # the part's own non-empty value wins
    assert r.fields["total_prepaid"].value == "1.00"  # an empty part value leaves the whole-page one
    assert top and bottom and set(top) | set(bottom) == set(pr.FIELD_IDS)


def test_max_attempts_reaches_every_call_of_a_halves_read():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(503)

    _read(handler, halves=True, max_attempts=1)
    assert len(calls) == 3  # the whole page, the upper part, the lower part
