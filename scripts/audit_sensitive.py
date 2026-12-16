"""
Looks for client data and credentials in what git holds. It prints paths, categories and counts, NEVER a matched value.

    python scripts/audit_sensitive.py                                  # tracked (and new, not ignored) files as they are on disk
    python scripts/audit_sensitive.py --history                        # every blob reachable from any ref
    python scripts/audit_sensitive.py --values data/eval_real/dev/labels.csv      # also look for these known real values

--values takes label sheets (CSV with field_id,value columns, or label JSON). Give it only sheets you are allowed to read: the frozen test
split (data/eval_real/test/) is refused. Exit status 1 when anything is found.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DOCUMENT_SUFFIXES = (".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp", ".heic", ".zip", ".7z", ".docx", ".xlsx")
DUMP_SUFFIXES = (".sql", ".dump", ".bak", ".sqlite", ".sqlite3", ".db", ".rdb")
SECRET_FILE_NAMES = re.compile(r"(^|/)(\.env(\..+)?|id_rsa|id_ed25519|.*\.(pem|key|p12|pfx|keystore))$", re.I)

PATTERNS = {
    "private_key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "cloud_or_service_token": re.compile(r"\b(AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{30,}|hf_[A-Za-z0-9]{30,}|sk-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{10,})\b"),
    "literal_password_or_token": re.compile(r"""(?i)\b(password|passwd|secret|api[_-]?key|token)["']?\s*[:=]\s*["'][^"'\s{}$<>]{6,}["']"""),
    "email_address": re.compile(r"\b[A-Za-z0-9._%+-]+@(?!example\.|test\.|localhost)[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    "phone_number": re.compile(r"(?<![\w.])\+\d{2,3}[ -]?\d{3,5}[ -]?\d{5,8}(?![\w.])"),
    "awb_number_in_a_file_name": re.compile(r"(?<!\d)\d{11}(?=20\d\d-\d\d-\d\d)"),
    "student_or_id_card_number": re.compile(r"\b20\d{2}[A-Z]\d[A-Z]{2}\d{4}[A-Z]\b"),
    "private_network_address": re.compile(r"\b(10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b"),
}
# Made-up identifiers used by the tests and examples; anything else of these shapes is reported.
_LISTED = Path(__file__).with_name("audit_synthetic_awb.txt")
SYNTHETIC = frozenset({"12345675", "12345676", "2000A1PS1234G"} | ({line.strip() for line in _LISTED.read_text().splitlines() if line.strip() and not line.startswith("#")} if _LISTED.exists() else set()))
AWB = re.compile(r"(?<![\d-])(\d{3})[- ]?(\d{4})[ ]?(\d{4})(?![\d-])")

# Label fields whose value identifies a party or a shipment. The others (carrier, airports, currency, codes) are public vocabulary.
CONFIDENTIAL_FIELDS = frozenset({
    "awb_number", "shipper_name", "shipper_address", "shipper_account", "consignee_name", "consignee_address", "consignee_account", "agent_name", "agent_iata_code", "agent_account",
    "accounting_information", "invoice_reference", "nature_of_goods", "hs_code", "handling_information", "total_prepaid", "total_collect", "total_charge",
    "declared_value_carriage", "declared_value_customs", "total_other_charges_agent", "total_other_charges_carrier", "rate_charge", "weight_charge",
})


def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True).stdout


def awb_like(text: str) -> int:
    """AWB numbers with a correct check digit (made-up ones count too: the point is to have them looked at)."""
    return sum(1 for m in AWB.finditer(text) if int((m.group(2) + m.group(3))[:7]) % 7 == int(m.group(3)[-1]) and m.group(2) + m.group(3) not in SYNTHETIC)


def squash(text: str) -> str:
    return " ".join(text.split()).lower()


def load_values(paths: list[str]) -> list[tuple[str, str]]:
    """(field id, normalised value) pairs from the label sheets given."""
    out: set[tuple[str, str]] = set()
    for raw in paths:
        path = Path(raw).resolve()
        if "eval_real" in path.parts and "test" in path.parts:
            raise SystemExit("refusing to read the frozen test split")
        if path.suffix.lower() == ".csv":
            with path.open(encoding="utf-8-sig", newline="") as fh:
                pairs = [(row.get("field_id", ""), row.get("value", "")) for row in csv.DictReader(fh)]
        else:
            data = json.loads(path.read_text(encoding="utf-8"))
            fields = data.get("fields", data) if isinstance(data, dict) else {}
            pairs = [(k, v.get("value", "") if isinstance(v, dict) else v) for k, v in fields.items()]
        out.update((f, squash(str(v))) for f, v in pairs if v and len(squash(str(v))) >= 5)
    return sorted(out)


def inspect(path: str, data: bytes, values: list[tuple[str, str]]) -> dict[str, int]:
    found: dict[str, int] = defaultdict(int)
    low_path = path.lower()
    if SECRET_FILE_NAMES.search(low_path) and not low_path.endswith(".example"):
        found["secret_file"] += 1
    if low_path.endswith(DUMP_SUFFIXES):
        found["database_dump_or_sql"] += 1
    if low_path.endswith(DOCUMENT_SUFFIXES):
        found["document_or_image_binary"] += 1
        return found
    if b"\0" in data[:4096]:
        return found
    text = data.decode("utf-8", "ignore")
    if "PostgreSQL database dump" in text[:400]:
        found["database_dump_or_sql"] += 1
    for name, pattern in PATTERNS.items():
        n = sum(1 for m in pattern.finditer(text) if m.group(0) not in SYNTHETIC)
        if n:
            found[name] += n
    n = awb_like(text)
    if n:
        found["awb_number_with_valid_check_digit"] += n
    if values:
        low = squash(text)
        for field, value in values:
            if value in low:
                found["known_confidential_value" if field in CONFIDENTIAL_FIELDS else "known_public_vocabulary"] += 1
    return found


def working_files() -> list[tuple[str, bytes]]:
    """(path, content) of what a commit of everything would hold."""
    names = git("ls-files", "-z", "--cached", "--others", "--exclude-standard").decode("utf-8", "replace").split("\0")
    return [(n, (ROOT / n).read_bytes()) for n in dict.fromkeys(names) if n and (ROOT / n).is_file()]


def history_files() -> list[tuple[str, bytes]]:
    """(path, content) of every version of every file reachable from any ref."""
    seen: dict[tuple[str, str], None] = {}
    for line in git("rev-list", "--objects", "--all").decode("utf-8", "replace").splitlines():
        oid, _, path = line.partition(" ")
        if path:
            seen[(oid, path)] = None
    wanted = list(seen)
    proc = subprocess.run(["git", "cat-file", "--batch"], cwd=ROOT, input="".join(f"{oid}\n" for oid, _ in wanted).encode(), capture_output=True, check=True)
    out, offset, files = proc.stdout, 0, []
    for _, path in wanted:
        end = out.index(b"\n", offset)
        _, kind, size = out[offset:end].decode().split()
        if kind == "blob":
            files.append((path, out[end + 1 : end + 1 + int(size)]))
        offset = end + 1 + int(size) + 1
    return files


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--history", action="store_true")
    ap.add_argument("--values", nargs="*", default=[])
    ap.add_argument("--only", default="", help="comma-separated categories to report")
    args = ap.parse_args()
    values = load_values(args.values)
    only = {c for c in args.only.split(",") if c}

    files = history_files() if args.history else working_files()
    report: dict[str, dict[str, int]] = defaultdict(dict)  # path -> category -> highest count seen in any version
    versions: dict[str, int] = defaultdict(int)
    for path, data in files:
        found = {k: v for k, v in inspect(path, data, values).items() if not only or k in only}
        if found:
            versions[path] += 1
            for category, n in found.items():
                report[path][category] = max(n, report[path].get(category, 0))

    totals: dict[str, int] = defaultdict(int)
    for path in sorted(report):
        for category in report[path]:
            totals[category] += 1
        extra = f"  ({versions[path]} versions)" if args.history else ""
        print(f"{path}: " + ", ".join(f"{c}={n}" for c, n in sorted(report[path].items())) + extra)
    print(f"\nfiles with findings: {len(report)} of {len({p for p, _ in files})} ({'all history' if args.history else 'working copy'})")
    for category, n in sorted(totals.items()):
        print(f"  {category}: {n} file(s)")
    return 1 if report else 0


if __name__ == "__main__":
    sys.exit(main())
