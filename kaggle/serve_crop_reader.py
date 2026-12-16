"""
scripts/gpu/serve_reader.py for Kaggle. The 7B model in bf16 does not fit one 16 GB T4 next to its images, so its layers are spread over both cards; and the
adapter is optional: without one this is base Qwen2.5-VL on the same crops, the comparison that says what the adapter is worth. The endpoint, the image
preparation and the greedy decoding are serve_reader.py's own; only loading differs.
"""

import argparse
import hashlib
import sys
from pathlib import Path

import torch
import uvicorn
from transformers import AutoProcessor, Qwen2_5_VLForConditionalGeneration

sys.path.insert(0, str(Path(__file__).resolve().parent / "gpu"))
import serve_reader  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--model", default="Qwen/Qwen2.5-VL-7B-Instruct")
ap.add_argument("--adapter", type=Path)
ap.add_argument("--port", type=int, default=8700)
ap.add_argument("--batch", type=int, default=4)
args = ap.parse_args()

memory = {i: "12GiB" for i in range(torch.cuda.device_count())}  # the rest of each card is for the images
model = Qwen2_5_VLForConditionalGeneration.from_pretrained(args.model, dtype=torch.bfloat16, device_map="auto", max_memory=memory).eval()
if {"cpu", "disk"} & {str(d) for d in getattr(model, "hf_device_map", {}).values()}:
    raise SystemExit("the model does not fit the GPUs: part of it was placed outside them")
digest = None
if args.adapter:
    from peft import PeftModel

    model = PeftModel.from_pretrained(model, args.adapter).eval()
    digest = hashlib.sha256((args.adapter / "adapter_model.safetensors").read_bytes()).hexdigest()
name = str(args.adapter) if args.adapter else "none (base model)"
serve_reader.STATE.update(model=model, processor=AutoProcessor.from_pretrained(args.model), batch=args.batch, adapter=name, adapter_sha256=digest)
uvicorn.run(serve_reader.app, host="127.0.0.1", port=args.port)
