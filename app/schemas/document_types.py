"""
Document types: what the pipeline needs to know about a KIND of document (an air waybill, an invoice) beyond one template's boxes.

Every template names its base schema in `hints.base_schema` (default "air_waybill"): the template that defines its document type's fields.
Two kinds of setting come from here:

* Per-field settings, stored on each TemplateField (app/schemas/template.py) and read from there at runtime: `aliases` (the printed
  headings field association looks for), `risk` ("critical" | "standard" | "free_text", app/modules/eligibility.py), `free_text` (a format
  regex does not validate it), `reader` (how the page reader's prompt names and describes it) and `compare_as` (how two readings of it
  are compared: amount, date, code or text). A field saved without one of them gets it
  from its document type's table below when the type has one for that field id (templates stored before these settings existed load
  unchanged that way), else the plain default: aliases = its own label, risk "standard", not free text, no reader wording.
* Per-type settings, looked up by the base schema's name: the page reader's instructions, and the checks that only make sense for that type,
  attached by name (`checks`). A type with no entry here gets GENERIC settings (reader wording from its name, no named checks), so a new
  document type needs only its templates.

This module is pure data: it imports nothing from the app.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Mapping, Optional

Risk = Literal["critical", "standard", "free_text"]
CompareAs = Literal["amount", "date", "code", "text"]

# Checks that belong to one document type, switched on by name in DocumentType.checks.
#   awb_number_at_top   field association: the AWB number may be confirmed where the IATA form prints it without a heading (top left and top
#                       right, with a valid mod-7 check digit), app/modules/field_grounding.py
#   awb_number_compact  page reader: spaces inside a read AWB number are dropped and the hyphen put back (205-8434 0115 -> 205-84340115)
#   iata_captions       field association: the IATA form's other printed captions end a neighbour's cell (CaptionLayout below)
NamedCheck = Literal["awb_number_at_top", "awb_number_compact", "iata_captions"]


@dataclass(frozen=True)
class FieldReader:
    """How the page reader's prompt names a field and what it says the field holds. `sharper` is the narrower wording of the measured
    "sharper" prompt variant (READER_PAGE_SHARPER), for fields a reader confused with a neighbour."""

    label: str
    description: str
    sharper: Optional[str] = None


@dataclass(frozen=True)
class FieldSettings:
    aliases: Optional[tuple[str, ...]] = None  # None: the field's own label
    risk: Risk = "standard"
    free_text: bool = False
    reader: Optional[FieldReader] = None
    compare_as: CompareAs = "text"


@dataclass(frozen=True)
class CaptionLayout:
    """Printed-caption knowledge field association uses for one form layout (app/modules/field_grounding.py)."""

    two_line_captions: frozenset[str] = frozenset()  # captions printed over two lines, the second set to the right
    anchored: Mapping[str, tuple[str, str, str]] = field(default_factory=dict)  # field -> (short heading, heading on its row, side)
    other_labels: tuple[str, ...] = ()  # headings of cells that are not extracted: they end a neighbour's cell
    footer_captions: frozenset[str] = frozenset()  # captions printed UNDER what they name
    wide_fields: frozenset[str] = frozenset()  # cells of several lines of running text (a multiline field is always wide too)


@dataclass(frozen=True)
class OutputRule:
    """What a field holds when the form prints more than one thing that could be meant (docs/label-rules.md), used when LABEL_RULES is on.
    `reader` replaces the field's description in the page reader's prompt."""

    name: Literal["all_text", "hs_codes", "first_flight", "airline_code"]  # app/modules/label_rules.py
    reader: str
    expanded_cell: bool = False


@dataclass(frozen=True)
class DocumentType:
    id: str
    reader_rules: str  # the page reader's instructions, before the field list
    skeleton_noun: str  # "this IATA air waybill": the skeleton prompt's name for the page
    schema_name: str  # the JSON-schema name sent with a page read
    halves_split: Optional[str] = None  # the first field of the page's lower half, for the measured "halves" read
    checks: frozenset[str] = frozenset()  # NamedCheck names
    layout: CaptionLayout = CaptionLayout()
    fields: Mapping[str, FieldSettings] = field(default_factory=dict)  # in the order the reader asks for them
    output_rules: Mapping[str, OutputRule] = field(default_factory=dict)


def _reader_rules(page: str) -> str:
    return (
        f"You read one {page} page and return what is printed or typed on it, as JSON only. "
        "Copy each value exactly as it appears on the page: do not correct, translate, reformat or complete it, and do not use outside knowledge. "
        "A field you cannot find, or cannot read with confidence, gets an empty string for both its value and its source_text. "
        "Never guess a value, and never fill a field with the value of another field. "
        "For every field give 'value' (the text of that field) and 'source_text' (the exact words on the page the value was taken from; "
        "for a long value, the first line of it)."
    )


# --- air waybill ------------------------------------------------------------------------------------------------------------------------
# Risk: "critical" - a wrong value moves cargo or money (the number, airports, weights, pieces, charges), always needs a deterministic
# validator. "free_text" - names, addresses and descriptions no format can check: may be approved without a validator, but only on the
# strongest evidence a page-first read has (eligibility.blockers). `free_text=True` also on the airports, carrier and place: a
# character-class regex (letters and spaces) does not validate them, only a check digit or a passed cross-field check does.
# Aliases: the standard IATA air waybill captions and the variants airlines commonly print. "Total" alone is printed in many places, so
# total_charge has none and is found next to its anchor (CaptionLayout.anchored).
# compare_as "amount": the goods row's pieces, weights, rate and total and the charges summary are compared as numbers (1,234.00 = 1234).
# Every other field compares as text unless its validator type names a comparison (date, amount_or_nvd, iata_airport), as before.
_AWB_FIELDS: dict[str, FieldSettings] = {
    'awb_number': FieldSettings(risk='critical', aliases=('air waybill number', 'air waybill no', 'awb number', 'awb no', 'master air waybill no'), reader=FieldReader('Air Waybill number', 'the 11-digit number printed at the top of the form (and again at the bottom): a 3-digit airline prefix, a hyphen, an 8-digit serial; written NNN-NNNNNNNN')),
    'carrier': FieldSettings(risk='standard', free_text=True, aliases=('issued by',), reader=FieldReader('Carrier', 'the name of the airline that issued the waybill (letters and spaces), as printed in the header')),
    'shipper_name': FieldSettings(risk='free_text', free_text=True, aliases=("shipper's name and address", 'shipper name and address', "shipper's name", "consignor's name and address", 'consignor'), reader=FieldReader("Shipper's Name", "the name line of the 'Shipper's Name and Address' box, the first line only")),
    'shipper_address': FieldSettings(risk='free_text', free_text=True, aliases=("shipper's name and address", 'shipper name and address', "shipper's address", "consignor's name and address", 'consignor'), reader=FieldReader("Shipper's Address", "the rest of the 'Shipper's Name and Address' box after the name: street, city, country, phone; lines joined by one space")),
    'consignee_name': FieldSettings(risk='free_text', free_text=True, aliases=("consignee's name and address", 'consignee name and address', "consignee's name"), reader=FieldReader("Consignee's Name", "the name line of the 'Consignee's Name and Address' box, the first line only")),
    'consignee_address': FieldSettings(risk='free_text', free_text=True, aliases=("consignee's name and address", 'consignee name and address', "consignee's address"), reader=FieldReader("Consignee's Address", "the rest of the 'Consignee's Name and Address' box after the name; lines joined by one space")),
    'agent_name': FieldSettings(risk='free_text', free_text=True, aliases=("issuing carrier's agent name and city", "issuing carrier's agent", 'issuing agent'), reader=FieldReader("Issuing Carrier's Agent", "the 'Issuing Carrier's Agent Name and City' box: the agent's name and city")),
    'agent_iata_code': FieldSettings(risk='standard', aliases=("agent's iata code", 'agent iata code', 'iata code'), reader=FieldReader("Agent's IATA Code", "the 'Agent's IATA Code' cell: digits, possibly with a slash or hyphen (6 to 20 characters)")),
    'airport_of_departure': FieldSettings(risk='critical', free_text=True, aliases=('airport of departure (addr. of first carrier) and requested routing', 'airport of departure'), reader=FieldReader('Airport of Departure', "the 'Airport of Departure (Addr. of first Carrier) and requested Routing' cell: the departure airport / city as written")),
    'airport_of_destination': FieldSettings(risk='critical', free_text=True, aliases=('airport of destination',), reader=FieldReader('Airport of Destination', "the 'Airport of Destination' cell: the destination airport / city as written (letters, spaces, dots)")),
    'destination_code': FieldSettings(risk='critical', aliases=('destination code',), reader=FieldReader('Destination Code', "the 3-letter IATA airport code of the destination, in the routing row 'To' column", sharper="the 3-letter IATA airport code in the FIRST 'To' cell of the routing row (first leg of the requested routing); it can differ from the airport of final destination, so do not copy the final destination's code")),
    'first_carrier_code': FieldSettings(risk='critical', aliases=('by first carrier', 'first carrier'), reader=FieldReader('By First Carrier', "the 2-character airline code in the routing row's 'By first carrier' column")),
    'flight_date': FieldSettings(risk='standard', aliases=('flight/date', 'requested flight/date', 'flight and date'), reader=FieldReader('Flight / Date', "the 'Flight/Date' cell: the flight designator (2 letters + 4 digits) a slash and the day and month, written CC9999/DDMMM with the month as 3 capital letters", sharper="the first flight in the 'Flight/Date' cell only: the flight designator (2 letters + 3 or 4 digits), a slash and the day (and month when printed); when several flights are listed, give only the first")),
    'currency': FieldSettings(risk='critical', aliases=('currency',), reader=FieldReader('Currency', "the 'Currency' cell: a 3-letter ISO 4217 currency code")),
    'charges_code': FieldSettings(risk='critical', aliases=('chgs code', 'charges code', 'chgs'), reader=FieldReader('CHGS Code', "the 'CHGS Code' cell: a 2-letter charges code such as the prepaid / collect pair")),
    'declared_value_carriage': FieldSettings(risk='critical', aliases=('declared value for carriage',), reader=FieldReader('Declared Value for Carriage', "the 'Declared Value for Carriage' cell: an amount, or the printed 'no value declared' abbreviation")),
    'declared_value_customs': FieldSettings(risk='critical', aliases=('declared value for customs',), reader=FieldReader('Declared Value for Customs', "the 'Declared Value for Customs' cell: an amount, or the printed 'no customs value' abbreviation")),
    'accounting_information': FieldSettings(risk='free_text', free_text=True, aliases=('accounting information',), reader=FieldReader('Accounting Information', "the free-text 'Accounting Information' box, lines joined by one space")),
    'pieces_rcp': FieldSettings(compare_as='amount', risk='critical', aliases=('no. of pieces rcp', 'no. of pieces', 'number of pieces', 'pieces rcp'), reader=FieldReader('No. of Pieces RCP', 'the number of pieces in the first goods row: a whole number of 1 to 4 digits')),
    'gross_weight': FieldSettings(compare_as='amount', risk='critical', aliases=('gross weight', 'actual gross weight'), reader=FieldReader('Gross Weight', 'the gross weight in the first goods row: digits with a decimal point')),
    'rate_class': FieldSettings(risk='standard', aliases=('rate class',), reader=FieldReader('Rate Class', "the single capital letter in the 'Rate Class' column of the first goods row")),
    'chargeable_weight': FieldSettings(compare_as='amount', risk='critical', aliases=('chargeable weight', 'chargeable wt'), reader=FieldReader('Chargeable Weight', 'the chargeable weight in the first goods row: digits with a decimal point')),
    'rate_charge': FieldSettings(compare_as='amount', risk='critical', aliases=('rate / charge', 'rate charge'), reader=FieldReader('Rate / Charge', 'the rate per kilo (or minimum charge) in the first goods row: digits with a decimal point')),
    'total_charge': FieldSettings(compare_as='amount', risk='critical', aliases=(), reader=FieldReader('Total', "the 'Total' of the first goods row: digits with a decimal point and optional thousands commas")),
    'nature_of_goods': FieldSettings(risk='free_text', free_text=True, aliases=('nature and quantity of goods (incl. dimensions or volume)', 'nature and quantity of goods', 'description of goods'), reader=FieldReader('Nature and Quantity of Goods', "the goods description in the 'Nature and Quantity of Goods (incl. Dimensions or Volume)' column, without a tariff code or invoice reference that is printed inside it; lines joined by one space")),
    'hs_code': FieldSettings(risk='standard', aliases=('nature and quantity of goods', 'hs code', 'hs-code', 'hsn code', 'h.s. code'), reader=FieldReader('HS Code', 'a harmonised-system tariff code written inside the goods description, usually after the words HS CODE; empty when none is written')),
    'invoice_reference': FieldSettings(risk='standard', aliases=('nature and quantity of goods', 'invoice no', 'inv no', 'invoice number'), reader=FieldReader('Invoice Reference', 'an invoice number written inside the goods description, usually after INV; empty when none is written')),
    'prepaid_weight_charge': FieldSettings(compare_as='amount', risk='critical', aliases=('weight charge',), reader=FieldReader('Weight Charge Prepaid', "the 'Prepaid' column of the 'Weight Charge' line in the charges summary: digits with a decimal point")),
    'total_other_charges_agent': FieldSettings(compare_as='amount', risk='critical', aliases=('total other charges due agent',), reader=FieldReader('Total Other Charges Due Agent', "the amount on the 'Total Other Charges Due Agent' line of the charges summary: digits with a decimal point")),
    'total_other_charges_carrier': FieldSettings(compare_as='amount', risk='critical', aliases=('total other charges due carrier',), reader=FieldReader('Total Other Charges Due Carrier', "the amount on the 'Total Other Charges Due Carrier' line of the charges summary: digits with a decimal point")),
    'total_prepaid': FieldSettings(compare_as='amount', risk='critical', aliases=('total prepaid',), reader=FieldReader('Total Prepaid', "the amount in the 'Total Prepaid' cell of the charges summary: digits with a decimal point")),
    'executed_date': FieldSettings(risk='standard', aliases=('executed on (date)', 'executed on'), reader=FieldReader('Executed on (date)', "the date in the 'Executed on (date)' cell at the bottom, as written")),
    'executed_place': FieldSettings(risk='standard', free_text=True, aliases=('at (place)',), reader=FieldReader('at (place)', "the place in the 'at (place)' cell at the bottom, as written")),
}

AIR_WAYBILL = DocumentType(
    id="air_waybill",
    reader_rules=_reader_rules("IATA air waybill"),
    skeleton_noun="this IATA air waybill",
    schema_name="awb_fields",
    halves_split="pieces_rcp",  # header, parties, routing, accounting above; goods rows, charges, execution below
    checks=frozenset({"awb_number_at_top", "awb_number_compact", "iata_captions"}),
    layout=CaptionLayout(
        two_line_captions=frozenset({"rate / charge"}),
        anchored={
            "destination_code": ("to", "by first carrier", "left"),
            "total_charge": ("total", "rate / charge", "right"),
        },
        other_labels=(
            "shipper's account number", "consignee's account number", "account number", "account no", "reference number", "optional shipping information",
            "handling information", "amount of insurance", "insurance", "sci", "commodity item no", "kg lb", "signature of shipper or his agent",
            "signature of issuing carrier or its agent", "total collect", "total collect charges", "valuation charge", "tax", "other charges",
            "charges at destination", "total charges", "currency conversion rates", "cc charges in dest. currency", "for carrier's use only",
            "not negotiable", "air waybill", "by first carrier", "rate / charge", "collect",
        ),
        footer_captions=frozenset({
            "executed on (date)", "executed on", "at (place)", "signature of shipper or his agent", "signature of issuing carrier or its agent",
        }),
        wide_fields=frozenset({
            "shipper_name", "shipper_address", "consignee_name", "consignee_address", "agent_name", "accounting_information", "nature_of_goods",
            "hs_code", "invoice_reference", "airport_of_departure",
        }),
    ),
    fields=_AWB_FIELDS,
    output_rules={
        "nature_of_goods": OutputRule("all_text", "all the text printed in the 'Nature and Quantity of Goods (incl. Dimensions or Volume)' column below its heading, every "
                                      "line in order: the description, tariff codes, invoice or job references, dimensions; lines joined by one space", expanded_cell=True),
        "hs_code": OutputRule("hs_codes", "every harmonised-system tariff code printed in the goods column, in printed order, separated by a comma and a space; digits and "
                              "dots only, without the words HS CODE; empty when none is written", expanded_cell=True),
        "flight_date": OutputRule("first_flight", "the first leg only: the first flight in the 'Flight/Date' cell with its date, as printed; when several flights are listed, "
                                  "give only the first"),
        "first_carrier_code": OutputRule("airline_code", "the first carrier in the routing row's 'By first carrier' column, as printed: its 2-character airline code, or the "
                                         "airline's name when the cell prints the name"),
    },
)

DEFAULT_BASE_SCHEMA = "air_waybill"  # a template that names none, and a page no template matched
_KNOWN: dict[str, DocumentType] = {AIR_WAYBILL.id: AIR_WAYBILL}


def generic(base_schema: str) -> DocumentType:
    """Settings for a document type with no entry here: reader wording from its name, no named checks, no caption knowledge."""
    page = base_schema.replace("_", " ")
    return DocumentType(id=base_schema, reader_rules=_reader_rules(page), skeleton_noun=f"this {page}", schema_name=f"{base_schema}_fields")


def get(base_schema: Optional[str]) -> DocumentType:
    name = base_schema or DEFAULT_BASE_SCHEMA
    return _KNOWN.get(name) or generic(name)


def field_settings(base_schema: Optional[str], field_id: str) -> FieldSettings:
    return get(base_schema).fields.get(field_id, FieldSettings())
