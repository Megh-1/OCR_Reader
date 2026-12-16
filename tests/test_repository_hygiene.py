"""Nothing that looks like client data or a credential may be committed. scripts/audit_sensitive.py does the looking and never prints a value."""

import shutil
import subprocess

import pytest

from scripts import audit_sensitive as audit

pytestmark = pytest.mark.skipif(shutil.which("git") is None or subprocess.run(["git", "rev-parse"], cwd=audit.ROOT, capture_output=True).returncode != 0,
                                reason="needs the git working copy")

# Committed on purpose, each looked at: made-up cards and a design document. A new binary document has to be added here by someone who looked at it.
REVIEWED_BINARIES = {"frontend/public/sample-document.png", "idp-phase1-master-reference.pdf", "scripts/demo_data/sample_01.jpg", "scripts/demo_data/sample_02.jpg"}
REVIEWED_OTHER = {
    ("docker/postgres-init/01-create-test-db.sql", "database_dump_or_sql"),  # creates the test database
    ("tests/test_reader_engines.py", "literal_password_or_token"),  # a dummy token for a mock server
    ("tests/test_vlm_reader.py", "literal_password_or_token"),
}
NEVER = ("secret_file", "private_key", "cloud_or_service_token", "literal_password_or_token", "email_address", "phone_number", "private_network_address",
         "database_dump_or_sql", "awb_number_with_valid_check_digit", "awb_number_in_a_file_name", "student_or_id_card_number")


@pytest.fixture(scope="module")
def findings():
    return {path: audit.inspect(path, data, []) for path, data in audit.working_files()}


def test_no_new_document_or_image_is_committed(findings):
    assert {p for p, f in findings.items() if "document_or_image_binary" in f} <= REVIEWED_BINARIES


def test_no_secret_dump_or_unknown_identifier_is_committed(findings):
    bad = sorted((p, c) for p, f in findings.items() for c in f if c in NEVER and (p, c) not in REVIEWED_OTHER)
    assert bad == [], "look at these with scripts/audit_sensitive.py"


def test_the_detectors_fire():
    # assembled here so that this file does not itself trip them
    fake = " ".join(["owner@" + "somecompany.com", "176-" + "1234568" + "6", "-----BEGIN " + "PRIVATE KEY-----", "10." + "0.0.7"])
    found = audit.inspect("x.txt", fake.encode(), [])
    assert {"email_address", "private_key", "private_network_address", "awb_number_with_valid_check_digit"} <= set(found)
    assert "document_or_image_binary" in audit.inspect("scan.pdf", b"%PDF", [])
