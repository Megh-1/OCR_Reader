"""
A stand-in for the model server, for CPU-only end-to-end checks: it answers every request with the same JSON and runs no model. It can show
that the pipeline, the benchmark script and the screens work; nothing it produces says anything about accuracy.

    python scripts/fake_page_engine.py --port 11999 --reply reply.json --log sent.log

Point both page engines at it with an engines file (READER_ENGINES_FILE) whose "url" is http://127.0.0.1:11999/v1. `--reply` is a JSON object
{field id: {"value": ..., "source_text": ...}}; fields it leaves out are read as empty. `--log` records the model name, size and mode of every
image received, to check what each engine was shown.
"""

import argparse
import base64
import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image

DEFAULT_REPLY = {"awb_number": {"value": "176-12345675", "source_text": "176-12345675"}}


def make_handler(reply: str, log: Path | None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, body: dict) -> None:
            raw = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):  # the model list bench_vlm_input.py --check asks for
            self._send({"data": []})

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if log is not None:
                url = request["messages"][0]["content"][0]["image_url"]["url"]
                image = Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1])))
                with log.open("a", encoding="utf-8") as fh:
                    fh.write(f"{request['model']} {image.width}x{image.height} {image.mode}\n")
            self._send({"choices": [{"message": {"content": reply}}]})

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=11999)
    ap.add_argument("--reply", type=Path, help="JSON file with the fields to answer with")
    ap.add_argument("--log", type=Path, help="append one line per image received")
    args = ap.parse_args()
    reply = args.reply.read_text(encoding="utf-8") if args.reply else json.dumps(DEFAULT_REPLY)
    print(f"fake page engine on http://127.0.0.1:{args.port}/v1 (no model: a fixed reply)", flush=True)
    ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(reply, args.log)).serve_forever()


if __name__ == "__main__":
    main()
