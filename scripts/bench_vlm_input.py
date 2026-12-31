#!/usr/bin/env python
"""
Benchmark: do the page engines read better from the RAW page or from the PREPROCESSED page? (READER_VLM_INPUT = raw | preprocessed)

For the teammate who has the GPU. Instructions, dataset format and what to report: docs/vlm-input-benchmark.md. In short:

    python scripts/bench_vlm_input.py --check                       # CPU only: dataset, labels, engines reachable?  (run this first)
    python scripts/bench_vlm_input.py --set dev --repeats 3         # the real DEV documents: the accuracy comparison
    python scripts/bench_vlm_input.py --set robustness              # degraded copies: how each mode copes; NEVER accuracy (see below)

For every mode (and repeat) it starts its own API and N workers (own port, own Redis database) with READER_VLM_INPUT set, sends the whole set through
POST /documents/batch, and records each document's reading, tiers, seconds in a worker, and what was done to the image
(GET /results/{id}/page). The modes alternate in order from one repeat to the next, so a slow first run or a warming GPU does not always land on the same mode.
Then it prints, per mode: fields right (the honest scorer of scripts/score_real.py: every document x every field, failures count wrong), % auto,
auto precision, wrong at auto, hallucinations, and latency, plus the paired difference. Nothing is claimed here: with 8 documents, three repeats
show how much the numbers move by themselves, and a difference smaller than that is not a result.

The dev set is the only real-document set this script reads; data/eval_real/test is refused. The robustness set is synthetic (scripts/make_robustness_set.py):
its table is headed "SYNTHETIC - NOT ACCURACY" and is never mixed with the dev table.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

MODES = ("raw", "preprocessed")
EVAL = ROOT / "data" / "eval_real"
SETS = {"dev": EVAL / "dev", "robustness": ROOT / "data" / "eval_robustness"}
RESULTS = ROOT / "data" / "eval_real" / "results"
SETTING_DEFAULTS = {"READER_MODE": "page_first", "READER_PAGE_ENGINES": "page_qwen3vl,page_glmocr", "READER_CROP_ENGINE": "template_path", "READER_PAGE_HALVES": "1"}


# ----- dataset and environment checks (CPU only) ---------------------------------------------------------------------------------------------------------------


def check_dataset(set_name: str, root: Path | None = None) -> list[str]:
    """What is wrong with the dataset for this set, as a list of sentences (empty = fine)."""
    d = root or SETS[set_name]
    problems: list[str] = []
    if "eval_real" in d.resolve().parts and "test" in d.resolve().parts:
        return ["data/eval_real/test is never opened here; it belongs to scripts/run_final_test.py"]
    manifest_path = d / "manifest.json"
    if not manifest_path.exists():
        return [f"{manifest_path} is missing" + (" (run scripts/make_robustness_set.py)" if set_name == "robustness" else "")]
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not manifest:
        problems.append("the manifest is empty")
    need = {"doc_id", "file", "kind"} if set_name == "dev" else {"doc_id", "file", "source_doc", "transform"}
    for i, m in enumerate(manifest):
        if need - set(m):
            problems.append(f"manifest entry {i} lacks {sorted(need - set(m))}")
        elif not (d / m["file"]).exists():
            problems.append(f"{m['file']} is listed in the manifest but missing")
    labels_dir = d if set_name == "dev" else SETS["dev"]
    if not (labels_dir / "labels.csv").exists():
        problems.append(f"{labels_dir / 'labels.csv'} is missing (columns doc_id, field_id, value, verified_by)")
    elif set_name == "robustness":
        sources = {m.get("source_doc") for m in manifest}
        have = {row["doc_id"] for row in csv.DictReader((labels_dir / "labels.csv").open(newline="", encoding="utf-8"))}
        if sources - have:
            problems.append(f"no dev labels for source documents {sorted(sources - have)}")
    return problems


def check_engines() -> list[str]:
    """Each configured page engine must answer on its /models URL (an OpenAI-compatible server); a sentence per one that does not."""
    from app.modules.vlm_reader.engines import load_registry

    problems = []
    names = [n.strip() for n in os.environ.get("READER_PAGE_ENGINES", SETTING_DEFAULTS["READER_PAGE_ENGINES"]).split(",") if n.strip()]
    try:
        registry = load_registry()
    except Exception as exc:  # noqa: BLE001
        return [f"the engines file cannot be read: {exc} (READER_ENGINES_FILE={os.environ.get('READER_ENGINES_FILE', 'config/reader_engines.json')})"]
    by_name = {e.name: e for e in registry.engines}
    for name in names:
        spec = by_name.get(name)
        if spec is None:
            problems.append(f"engine {name!r} is not in the engines file")
            continue
        try:
            urllib.request.urlopen(spec.url.rstrip("/") + "/models", timeout=8).read()
        except Exception as exc:  # noqa: BLE001
            problems.append(f"engine {name} does not answer at {spec.url} ({type(exc).__name__})")
    return problems


# ----- running one mode ------------------------------------------------------------------------------------------------------------------------------------


def _seconds(doc: dict) -> float | None:
    try:
        a, b = (datetime.fromisoformat(doc[k].replace("Z", "+00:00")) for k in ("started_at", "finished_at"))
        return (b - a).total_seconds()
    except Exception:  # noqa: BLE001
        return None


def collect(api: str, status: dict) -> dict:
    """The per-document record of one finished batch: the reading (as run_eval_real.normalise gives it), plus seconds, pages and the page meta."""
    from run_eval_real import normalise

    docs = normalise(status)
    for d in status["documents"]:
        rec = docs.setdefault(Path(d["filename"]).stem, {})
        rec["seconds"] = _seconds(d)
        rec["pages"] = d.get("page_count") or d.get("pages_done") or 1
        if d["status"] == "completed":
            body = d["result"]
            rec["routing_pages"] = [
                {
                    "index": p["page_index"], "routing": p.get("routing"),
                    "template_matched": bool((p.get("result") or {}).get("template_matched")),
                    "waybill_evidence": bool(
                        (f := ((p.get("result") or {}).get("fields") or {}).get("awb_number") or {}).get("value")
                        and f.get("grounded") and f.get("agreed") and f.get("field_associated")
                    ),
                    "engines_down": p.get("engines_down", []),
                }
                for p in body["pages"]
            ]
            rec["batch_timing"] = body.get("batch_timing")
            rec["queue_s"] = (datetime.fromisoformat(d["started_at"]) - datetime.fromisoformat(status["created_at"])).total_seconds()
            page = body["pages"][0]
            rid = page.get("extraction_result_id")
            rec["engines_down"] = page.get("engines_down", [])
            if rid:
                try:
                    meta = json.loads(urllib.request.urlopen(f"{api}/results/{rid}/page", timeout=30).read())
                    rec["vlm_input"] = meta.get("vlm_input")
                    rec["quality_flags"] = (meta.get("quality") or {}).get("flags", [])
                    rec["turned_cw"] = (meta.get("orientation") or {}).get("applied_cw", 0)
                except Exception:  # noqa: BLE001
                    pass
    return docs


def check_database(url: str) -> tuple[list[str], str]:
    """(problems, note) for the database the benchmark will write to: it must be at the current schema, and its templates take part in every reading."""
    import sqlalchemy as sa

    try:
        engine = sa.create_engine(url)
        with engine.connect() as c:
            schema = sa.inspect(c)
            tables = set(schema.get_table_names())
            current = "page_originals" in tables and "page_words" in {col["name"] for col in schema.get_columns("extraction_results")}
            if not current:
                return ["the database is not at the current schema: run  alembic upgrade head  with this DATABASE_URL"], ""
            n = c.execute(sa.text("select count(*) from templates")).scalar()
            awb = c.execute(sa.text("select count(*) from templates where doc_type = 'air_waybill'")).scalar()
            if not awb:  # page mode takes its field list and rules from this template: without it every document is refused
                return ["the database has no air_waybill template: run  python scripts/seed_templates.py  with this DATABASE_URL"], ""
    except Exception as exc:  # noqa: BLE001
        return [f"the database at DATABASE_URL does not answer: {type(exc).__name__}: {str(exc).splitlines()[0]}"], ""
    return [], (f"the database holds {n} templates; every scanned page is tried against each of them. Use a fresh database, or one holding only the templates you mean to measure with.")


def check_redis(url: str) -> list[str]:
    import redis

    try:
        redis.Redis.from_url(url, socket_connect_timeout=3, socket_timeout=3).ping()
    except Exception as exc:  # noqa: BLE001
        return [f"Redis at REDIS_URL does not answer: {type(exc).__name__}: {str(exc).splitlines()[0]}"]
    return []


def port_in_use(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def check_mode(docs: dict, mode: str) -> None:
    """Every completed document must say it was processed in `mode`. A worker or API left over from another run would mix the modes without any other sign."""
    wrong = {d: (rec.get("vlm_input") or {}).get("mode") for d, rec in docs.items() if rec.get("status") == "ok" and (rec.get("vlm_input") or {}).get("mode") != mode}
    if wrong:
        raise RuntimeError(f"run asked for {mode!r} but these documents record another input mode (None = not recorded): {wrong}. Stop any other workers and APIs, then rerun.")


def run_mode(mode: str, files: list[Path], slot: int, workers: int, warmup: bool, timeout_s: float = 3600, trace: tuple | None = None) -> dict:
    """`trace`: (kinds, labels) of the verified DEV set to also run the read trace (app/modules/read_trace.py). Its page records live in a
    temporary directory removed when this returns; only trace_report's counts are kept."""
    from run_eval_real import batch_status, post_batch

    trace_dir = tempfile.TemporaryDirectory(prefix="idp-trace-") if trace else None

    port = 8200 + slot
    if port_in_use(port):  # otherwise this run would talk to whatever is already there, in whatever mode it was started
        raise RuntimeError(f"port {port} is already in use: stop what is listening there, then rerun")
    redis_base = os.environ.get("REDIS_URL", "redis://localhost:6379/0").rsplit("/", 1)[0]
    env = {**os.environ, **{k: os.environ.get(k, v) for k, v in SETTING_DEFAULTS.items()}, "READER_VLM_INPUT": mode, "REDIS_URL": f"{redis_base}/{slot + 1}", "PYTHONUNBUFFERED": "1",
           "BATCH_QUEUE_NAME": f"idp-bench-{uuid.uuid4().hex[:8]}",  # jobs and workers left from an earlier run cannot reach this one
           "AUTH_DISABLED": "1"}  # a private API on 127.0.0.1, started and stopped by this script
    env["READ_TRACE_DIR"] = trace_dir.name if trace_dir else ""  # never inherited: only --trace turns the observer on
    procs = [subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)], cwd=ROOT, env=env)]
    procs += [subprocess.Popen([sys.executable, "-m", "app.worker"], cwd=ROOT, env=env) for _ in range(workers)]
    api = f"http://127.0.0.1:{port}"
    try:
        end = time.time() + 180
        last = "no answer"
        while time.time() < end:
            if procs[0].poll() is not None:
                raise RuntimeError(f"the API process exited with code {procs[0].returncode} (its output is above)")
            try:
                urllib.request.urlopen(f"{api}/results?limit=1", timeout=30).read()
                break
            except Exception as exc:  # noqa: BLE001
                last = f"{type(exc).__name__}: {exc}"
                time.sleep(1.5)
        else:
            raise RuntimeError(f"the API on {api} did not come up in 3 minutes; last attempt: {last}")

        def run(batch_files: list[Path]) -> dict:
            batch_id = post_batch(api, batch_files)
            give_up = time.time() + timeout_s
            while True:
                st = batch_status(api, batch_id)
                if all(d["status"] in ("completed", "failed") for d in st["documents"]):
                    return st
                if time.time() > give_up:  # a stuck retry or a dead worker must not hang the benchmark for ever
                    left = [f"{d['filename']}: {d['status']} {d.get('error') or ''}".strip()[:200] for d in st["documents"] if d["status"] not in ("completed", "failed")]
                    raise RuntimeError(f"batch not finished after {timeout_s / 60:.0f} min; unfinished: {left}")
                time.sleep(2)

        if warmup:  # the model server loads its weights on the first request: keep that out of the timed run
            run(files[:1])
        t0 = time.time()
        status = run(files)
        batch_seconds = round(time.time() - t0, 1)
        docs = collect(api, status)
        check_mode(docs, mode)
        out = {"mode": mode, "batch_seconds": batch_seconds, "docs": docs}
        if trace_dir:
            import trace_report

            for p in procs:  # every page record is written before its page is saved; stop the workers before reading
                p.terminate()
            for p in procs:
                p.wait(timeout=60)
            try:
                out["trace"] = trace_report.report(trace_report.load(Path(trace_dir.name)), status, *trace)
                out["trace"]["health"] = trace_report.healthy(out["trace"])
            except Exception as exc:  # noqa: BLE001 - a broken trace must not discard the run's reads; the type name only, never a value
                out["trace"] = {"error": type(exc).__name__, "health": ["trace report failed"]}
        return out
    finally:
        for p in procs:
            p.terminate()
        if trace_dir:
            trace_dir.cleanup()


# ----- summaries (pure functions, tested) -----------------------------------------------------------------------------------------------------------------


def latency(docs: dict) -> dict:
    per_doc = [d["seconds"] for d in docs.values() if d.get("seconds") is not None]
    pages = sum(d.get("pages", 1) for d in docs.values() if d.get("seconds") is not None)
    return {
        "median_s_per_doc": round(statistics.median(per_doc), 1) if per_doc else None,
        "p90_s_per_doc": round(sorted(per_doc)[math.ceil(0.9 * len(per_doc)) - 1], 1) if per_doc else None,  # nearest rank
        "s_per_page": round(sum(per_doc) / pages, 1) if per_doc and pages else None,
    }


def totals(score: dict) -> dict:
    """Collapse score_real.score's by-kind counts into one row: fields, right, auto, wrong_auto, hallucinations, and the derived rates."""
    t: dict[str, int] = defaultdict(int)
    for v in score["by_kind"].values():
        for k, n in v.items():
            t[k] += n
    fields = t["fields"] or 1
    return {
        "fields": t["fields"], "right": t["right"], "pct_right": round(100 * t["right"] / fields, 1),
        "auto": t["auto"], "pct_auto_coverage": round(100 * t["auto"] / fields, 1), "wrong_auto": t["wrong_auto"],
        "auto_precision": round(100 * (t["auto"] - t["wrong_auto"]) / t["auto"], 1) if t["auto"] else None,
        "hallucinations": t["hallucinations"], "unsupported_right": t["unsupported_right"],
    }


def robustness_scores(results: dict, manifest: list[dict], labels: dict[str, dict[str, str]]) -> dict[str, dict]:
    """Per transform: fields (every degraded page x every field of its source document), right, auto, wrong at auto, against the SOURCE document's draft
    labels. Failed or refused pages count wrong. SYNTHETIC: this says how a step copes with a transform, never how accurate the app is."""
    from app.utils.compare import values_agree

    out: dict[str, dict] = defaultdict(lambda: defaultdict(int))
    for m in manifest:
        t = out[m["transform"]]
        res = results["docs"].get(m["doc_id"]) or {}
        for fid, want in labels[m["source_doc"]].items():
            t["fields"] += 1
            f = (res.get("fields") or {}).get(fid) if res.get("status") == "ok" else None
            if f is None:
                continue
            right = values_agree(fid, f.get("value") or "", want)
            t["right"] += right
            if f.get("tier") == "auto":
                t["auto"] += 1
                t["wrong_auto"] += not right
    return {k: dict(v) for k, v in out.items()}


def order_for(modes: list[str], repeat: int) -> list[str]:
    """The modes alternate in order from one repeat to the next, so a warming GPU does not always favour the same one."""
    return list(modes) if repeat % 2 == 0 else list(reversed(modes))


def render_latency(runs: list[dict]) -> str:
    lines = ["SUBSET RUN (--docs): a check that the pipeline runs, not scored and not a result.", "", "| mode | run | documents completed | median s/doc | p90 s/doc | s/page |", "|---|---|---|---|---|---|"]
    for i, run in enumerate(runs):
        lat = latency(run["docs"])
        done = sum(d.get("status") == "ok" for d in run["docs"].values())
        lines.append(f"| {run['mode']} | {run.get('repeat', i)} | {done}/{len(run['docs'])} | {lat['median_s_per_doc']} | {lat['p90_s_per_doc']} | {lat['s_per_page']} |")
    return "\n".join(lines)


def render_dev(runs: list[dict], scores: list[dict]) -> str:
    lines = ["| mode | run | fields | right | % right | auto | % auto | auto precision | wrong@auto | hallucinations (of which right) | median s/doc | p90 s/doc | s/page |", "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for i, (run, sc) in enumerate(zip(runs, scores)):
        t, lat = totals(sc), latency(run["docs"])
        prec = "-" if t["auto_precision"] is None else f"{t['auto_precision']}%"
        lines.append(f"| {run['mode']} | {run.get('repeat', i)} | {t['fields']} | {t['right']} | {t['pct_right']} | {t['auto']} | {t['pct_auto_coverage']} | {prec} | {t['wrong_auto']} | "
                     f"{t['hallucinations']} ({t['unsupported_right']}) | {lat['median_s_per_doc']} | {lat['p90_s_per_doc']} | {lat['s_per_page']} |")
    by_mode: dict[str, list[dict]] = defaultdict(list)
    for run, sc in zip(runs, scores):
        by_mode[run["mode"]].append(totals(sc))
    if all(by_mode.get(m) for m in MODES):
        lines += ["", "Spread of the same mode across repeats (fields right): " + "; ".join(
            f"{m} {min(t['right'] for t in by_mode[m])}-{max(t['right'] for t in by_mode[m])}" for m in MODES)]
        lines.append("A difference between the modes smaller than that spread is noise, not a result.")
    return "\n".join(lines)


def render_robustness(runs: list[dict], per_run: list[dict[str, dict]]) -> str:
    transforms = sorted({t for r in per_run for t in r})
    lines = ["SYNTHETIC - NOT ACCURACY: degraded copies of DEV pages, scored against their source documents' draft labels. It shows how each mode copes with a "
             "transform. It says nothing about real scans or photos.", "",
             "| transform | " + " | ".join(f"{r['mode']} right/auto/wrong@auto" for r in runs) + " |", "|---|" + "---|" * len(runs)]
    for t in transforms:
        cells = []
        for r in per_run:
            v = r.get(t, {})
            cells.append(f"{v.get('right', 0)}/{v.get('auto', 0)}/{v.get('wrong_auto', 0)} of {v.get('fields', 0)}")
        lines.append(f"| {t} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


# ----- main -------------------------------------------------------------------------------------------------------------------------------------------------


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--set", choices=sorted(SETS), default="dev")
    ap.add_argument("--check", action="store_true", help="CPU only: check the dataset and that the engines answer, then stop")
    ap.add_argument("--repeats", type=int, default=1, help="runs per mode; modes alternate in order between repeats")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--warmup", action="store_true", help="send the first document once per mode before the timed run (keeps model loading out of the timing)")
    ap.add_argument("--modes", default=",".join(MODES))
    ap.add_argument("--timeout-min", type=float, default=60, help="give up on one mode's run after this long")
    ap.add_argument("--docs", default="", help="comma-separated doc ids: only these (a quick smoke run before the real one; its numbers are not a result)")
    ap.add_argument("--out-dir", type=Path, default=RESULTS / "vlm_input")
    ap.add_argument("--trace", action="store_true",
                    help="DEV only: also run the read trace (app/modules/read_trace.py) and keep its counts in each run's JSON")
    from scripts import template_switches

    template_switches.add_option(ap)
    args = ap.parse_args()
    switches = template_switches.apply(args.template_config)  # set explicitly, never the app's default

    from app.config import DATABASE_URL, REDIS_URL

    db_problems, db_note = check_database(DATABASE_URL)
    problems = check_dataset(args.set) + db_problems + check_redis(REDIS_URL) + check_engines()
    for p in problems:
        print("PROBLEM:", p)
    if db_note:
        print("note:", db_note)
    if args.check:
        print("ok: dataset, database, Redis and engines are ready" if not problems else f"{len(problems)} problem(s)")
    if problems or args.check:
        return 1 if problems else 0

    modes = [m for m in args.modes.split(",") if m in MODES]
    root = SETS[args.set]
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    wanted = [d for d in args.docs.split(",") if d]
    if wanted:
        manifest = [m for m in manifest if m["doc_id"] in wanted]
        if not manifest:
            print(f"PROBLEM: none of {wanted} is in {root / 'manifest.json'}")
            return 1
    files = [root / m["file"] for m in manifest]
    args.out_dir.mkdir(parents=True, exist_ok=True)
    trace = None
    if args.trace:
        if args.set != "dev" or wanted:
            print("PROBLEM: --trace counts every verified DEV target, so it needs --set dev and no --docs")
            return 1
        from score_real import load_split

        _m, trace_labels, verified = load_split("dev")
        if not verified:
            print("PROBLEM: --trace scores only verified DEV labels")
            return 1
        trace = ({m["doc_id"]: m["kind"] for m in manifest}, trace_labels)

    runs: list[dict] = []
    slot = 0
    for rep in range(args.repeats):
        for mode in order_for(modes, rep):
            print(f"repeat {rep + 1}/{args.repeats}: {mode} ...", flush=True)
            run = run_mode(mode, files, slot, args.workers, args.warmup, args.timeout_min * 60, trace)
            run["repeat"] = rep + 1
            run["template_switches"] = switches  # the API and workers above were started with these (template_switches.apply)
            runs.append(run)
            (args.out_dir / f"{args.set}_{mode}_{rep + 1}.json").write_text(json.dumps(run, indent=1), encoding="utf-8")
            slot += 1

    if args.set == "dev":
        from score_real import score

        if wanted:  # the scorer counts every dev document: a subset run would show the others as failures, so it is not scored
            report = render_latency(runs)
        else:
            report = render_dev(runs, [score(r, "dev") for r in runs])
        heading = "## VLM input: raw vs preprocessed, real DEV documents (labels unverified unless the scorer says otherwise)\n\n"
    else:
        from score_real import load_split

        _manifest, labels, _verified = load_split("dev")
        report = render_robustness(runs, [robustness_scores(r, manifest, labels) for r in runs])
        heading = "## VLM input: raw vs preprocessed, SYNTHETIC robustness set\n\n"
    (args.out_dir / f"summary_{args.set}.md").write_text(heading + report + "\n", encoding="utf-8")
    print("\n" + heading + report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
