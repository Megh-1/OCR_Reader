#!/usr/bin/env python
"""Check the dev labels against the pages, on this computer only, and record who checked them.

    .venv\\Scripts\\python.exe kaggle\\check_labels.py --dev data\\eval_real\\dev        then open http://127.0.0.1:8765

One document at a time: page 1 on the left (click to zoom), its 33 fields on the right. Compare each value with the page, correct it if it is
wrong (a field that is empty on the page stays empty), tick it, and Save. Saving writes labels.csv in place, after copying the old one to
labels.csv.bak-<time>; a ticked row gets your initials in verified_by, an unticked row an empty one, and changing a value unticks it.
Photos added with `phase_b_tools.py add-photos` (08p1, ...) are the same document, so they are not shown: their rows are rewritten from the source's.

Nothing leaves the machine: the server listens on 127.0.0.1 only, loads nothing from the internet, and serves only the page images in the manifest.
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import shutil
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PHOTO_TAG = "p"  # as in phase_b_tools.py


def source_of(doc_id: str) -> str:
    head, tag, n = doc_id.rpartition(PHOTO_TAG)
    return head if tag and head and n.isdigit() else doc_id


class Labels:
    def __init__(self, dev: Path) -> None:
        self.dev = dev
        self.manifest = json.loads((dev / "manifest.json").read_text(encoding="utf-8"))
        with (dev / "labels.csv").open(newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            self.columns = list(reader.fieldnames or [])
            self.rows = list(reader)
        if not {"doc_id", "field_id", "value", "verified_by"} <= set(self.columns):
            raise SystemExit("labels.csv needs the columns doc_id, field_id, value, verified_by")
        self.docs = [m["doc_id"] for m in self.manifest if source_of(m["doc_id"]) == m["doc_id"]]

    def page(self) -> str:
        data = {d: [r for r in self.rows if r["doc_id"] == d] for d in self.docs}
        # json.dumps does not escape "</", which would end the script element early if a value contained it
        payload = json.dumps(data).replace("</", "<\\/")
        return PAGE.replace("__DATA__", payload).replace("__TITLE__", html.escape(str(self.dev)))

    def save(self, initials: str, changes: list[dict]) -> str:
        initials = initials.strip()
        if not initials:
            raise ValueError("type your initials first")
        index = {(r["doc_id"], r["field_id"]): r for r in self.rows}
        for c in changes:
            row = index.get((c["doc_id"], c["field_id"]))
            if row is None or c["doc_id"] not in self.docs:
                raise ValueError(f"unknown row {c['doc_id']} / {c['field_id']}")
            if c["value"] != row["value"]:
                row["value"] = c["value"]
            if not c["checked"]:
                row["verified_by"] = ""
            elif not row["verified_by"].strip() or c.get("touched"):
                row["verified_by"] = initials  # an existing tick keeps its checker; a new or re-made one is yours
        for r in self.rows:  # a photo's rows follow its source document
            src = source_of(r["doc_id"])
            if src != r["doc_id"] and (src, r["field_id"]) in index:
                r["value"], r["verified_by"] = index[src, r["field_id"]]["value"], index[src, r["field_id"]]["verified_by"]
        target = self.dev / "labels.csv"
        shutil.copy2(target, self.dev / f"labels.csv.bak-{time.strftime('%Y%m%d-%H%M%S')}")
        tmp = target.with_suffix(".tmp")
        with tmp.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=self.columns)
            w.writeheader()
            w.writerows(self.rows)
        tmp.replace(target)
        done = sum(bool(r["verified_by"].strip()) for r in self.rows)
        return f"saved: {done} of {len(self.rows)} rows checked"


def serve(labels: Labels, port: int) -> None:
    images = {f"/img/{d}.png": labels.dev / f"{d}.png" for d in labels.docs}

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: bytes, kind: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # the name http.server calls
            if self.path == "/":
                self._send(200, labels.page().encode("utf-8"), "text/html; charset=utf-8")
            elif self.path in images:
                self._send(200, images[self.path].read_bytes(), "image/png")
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self) -> None:
            if self.path != "/save":
                self._send(404, b"not found", "text/plain")
                return
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                self._send(200, labels.save(body["initials"], body["rows"]).encode("utf-8"), "text/plain; charset=utf-8")
            except (ValueError, KeyError, TypeError) as exc:
                self._send(400, str(exc).encode("utf-8"), "text/plain; charset=utf-8")

        def log_message(self, *_args: object) -> None:  # keep label values out of the console
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}"
    print(f"{len(labels.docs)} documents, {len(labels.rows)} label rows. Running at {url} - it opens in your browser; leave this window open "
          "while you check, press Save there, then Ctrl+C here to stop.")
    webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:  # Ctrl+C is the normal way to stop; only what was Saved is in labels.csv
        print("stopped. Only what you saved is in labels.csv.")
    finally:
        server.server_close()


PAGE = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Check labels</title><style>
body{margin:0;font:14px/1.5 system-ui,sans-serif;color:#1f2328}header{display:flex;gap:12px;align-items:center;padding:8px 16px;border-bottom:1px solid #d0d7de;position:sticky;top:0;background:#fff;z-index:2}
main{display:flex;height:calc(100vh - 53px)}#img{flex:1;overflow:auto;background:#f6f8fa}#img img{width:100%;cursor:zoom-in}#img img.zoom{width:250%;cursor:zoom-out}
#fields{width:520px;overflow:auto;padding:8px 16px;border-left:1px solid #d0d7de}table{width:100%;border-collapse:collapse}td{padding:4px;border-bottom:1px solid #eaeef2;vertical-align:top}
td.id{font-family:monospace;font-size:12px;width:170px;word-break:break-all}input[type=text]{width:100%;font-family:monospace;box-sizing:border-box}tr.ok{background:#e6f4ea}
button{padding:4px 12px}#msg{font-weight:600}</style></head><body>
<header><b>Check labels</b><span>__TITLE__</span><select id="doc"></select><label>Initials <input id="who" size="6"></label><button id="save">Save</button><span id="msg"></span></header>
<main><div id="img"><img id="page" alt="page 1"></div><div id="fields"><p>Page 1 is shown; the labels are page 1's. Correct a wrong value, leave a field
that is empty on the page empty, tick what matches the page.</p><table id="rows"></table></div></main>
<script>
const DATA = __DATA__;
const state = {};
for (const [d, rows] of Object.entries(DATA)) state[d] = rows.map(r => ({doc_id: d, field_id: r.field_id, value: r.value, orig: r.value,
  checked: !!r.verified_by.trim(), touched: false}));
const sel = document.getElementById("doc"), table = document.getElementById("rows"), msg = document.getElementById("msg");
function progress(d) { return state[d].filter(r => r.checked).length + "/" + state[d].length; }
function options() { const cur = sel.value; sel.innerHTML = ""; for (const d of Object.keys(state)) { const o = document.createElement("option");
  o.value = d; o.textContent = d + "  (" + progress(d) + ")"; sel.appendChild(o); } if (cur) sel.value = cur; }
function show() { const d = sel.value; document.getElementById("page").src = "/img/" + d + ".png"; table.innerHTML = "";
  for (const r of state[d]) { const tr = table.insertRow(); tr.className = r.checked ? "ok" : "";
    const id = tr.insertCell(); id.className = "id"; id.textContent = r.field_id;
    const v = tr.insertCell(); const inp = document.createElement("input"); inp.type = "text"; inp.value = r.value; inp.placeholder = "(empty on the page)"; v.appendChild(inp);
    const c = tr.insertCell(); const box = document.createElement("input"); box.type = "checkbox"; box.checked = r.checked; c.appendChild(box);
    inp.oninput = () => { r.value = inp.value; r.checked = false; r.touched = true; box.checked = false; tr.className = ""; options(); };
    box.onchange = () => { r.checked = box.checked; r.touched = true; tr.className = r.checked ? "ok" : ""; options(); }; } }
document.getElementById("page").onclick = e => e.target.classList.toggle("zoom");
document.getElementById("save").onclick = async () => { const rows = Object.values(state).flat();
  const res = await fetch("/save", {method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({initials: document.getElementById("who").value, rows})});
  msg.textContent = await res.text(); if (res.ok) for (const r of rows) r.touched = false; };
sel.onchange = show; options(); show();
</script></body></html>"""


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dev", type=Path, required=True, help="the folder with manifest.json, labels.csv and <doc_id>.png")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    serve(Labels(args.dev), args.port)


if __name__ == "__main__":
    main()
