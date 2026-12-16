# The Kaggle notebook, one "# %%" block per cell; build_notebook.py turns it into phase_b_kaggle.ipynb. Edit here, then rebuild.
# %% [markdown]
# # AWB reader: Phase B on Kaggle
#
# Runs the GPU evaluation of the OCR_Reader pipeline: both page engines on raw and preprocessed pages, the four input experiments, the ablation, the template
# baseline, the whole application, an optimisation sweep and the failure analysis. The step-by-step guide is the `README.md` that came with this notebook.
#
# **Right-hand panel first:** Accelerator `GPU T4 x2`, Internet `On`, and keep the notebook and its dataset **Private**: the waybills and every output hold real names, addresses and amounts.
#
# 1. Run once as it is (`MODE = "smoke"`): two made-up pages through every stage. It proves the set-up and measures nothing.
# 2. Attach the private dataset, set `MODE = "full"`, then **Save Version > Save & Run All (Commit)**, which keeps running with the browser closed.
#
# Development data only. The held-out test set is never read here, and no application default is changed.
# %%
# SETTINGS: the only cell to edit.
MODE = "smoke"          # "smoke" = made-up pages, no dataset needed; "full" = the real development set
REPEATS = 2             # reads of every document per engine and input. Keep it even: raw and preprocessed then go first equally often
HOURS = 10.5            # stop starting work after this long, so that the results are saved before Kaggle ends the session
DATASET_DIR = ""        # empty = look for manifest.json + labels.csv under /kaggle/input
STAGES = {
    "probe": True,         # load time, GPU placement, one read per engine, behaviour when a server fails
    "page_engines": True,  # the main benchmark: each engine, raw and preprocessed
    "template": True,      # the older Tesseract template reader: the baseline, and the third opinion
    "app": True,           # the complete application, raw and preprocessed
    "sweep": True,         # one setting changed at a time: image size, output limit, quantisation, concurrency
    "robustness": True,    # synthetic damage to two documents; never accuracy
    "crop_reader": False,  # base Qwen2.5-VL and, if attached, the custom LoRA adapter. Needs the reader profiles; slow on T4s
}
# %%
# HELPERS
import csv, getpass, hashlib, json, os, shutil, signal, subprocess, sys, threading, time, traceback, urllib.request, zipfile
from pathlib import Path

if MODE not in ("smoke", "full"):
    raise ValueError('MODE must be "smoke" or "full"')
START = time.time()
INPUT = Path(os.environ.get("PHASE_B_INPUT", "/kaggle/input"))
WORK = Path(os.environ.get("PHASE_B_WORK", "/tmp/phase_b"))  # big and disposable: programs, models, the clone
OUT = Path(os.environ.get("PHASE_B_OUT", "/kaggle/working")) / f"phase_b_{MODE}"  # kept by Kaggle
REPO, ENV, LOGS = WORK / "OCR_Reader", WORK / "env", OUT / "logs"
READS, APP, SWEEPS, REPORT = OUT / "page_engines", OUT / "app", OUT / "sweeps", OUT / "report"
for d in (WORK, LOGS, READS, APP, SWEEPS, REPORT):
    d.mkdir(parents=True, exist_ok=True)
PY = str(ENV / "bin" / "python")
QWEN, GLM = "qwen3-vl:8b-instruct", "glm-ocr"  # NOT qwen3-vl:8b: that is the thinking variant and returns nothing here
BACKGROUND: dict[str, subprocess.Popen] = {}
STATUS: dict[str, str] = {}
CURRENT = {"stage": "setup"}


def left() -> float:
    return START + HOURS * 3600 - time.time()


def app_env(**more: str) -> dict[str, str]:
    """The environment of every program from the clone: our own Python and Tesseract, nothing from Kaggle's Python."""
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "LD_LIBRARY_PATH")}
    nvidia = [p for p in os.environ.get("LD_LIBRARY_PATH", "").split(":") if "nvidia" in p]
    if nvidia:
        env["LD_LIBRARY_PATH"] = ":".join(nvidia)  # nvidia-smi needs it
    env |= {
        "PATH": f"{ENV / 'bin'}{os.pathsep}{env['PATH']}", "TESSERACT_CMD": str(ENV / "bin" / "tesseract"), "TESSDATA_PREFIX": str(WORK / "tessdata"),
        "PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1", "LC_ALL": "C.UTF-8", "READER_ENGINES_FILE": str(OUT / "reader_engines.json"),
        "DATABASE_URL": "postgresql+psycopg://idp@127.0.0.1:5432/idp_pipeline", "REDIS_URL": "redis://127.0.0.1:6379/0",
    }
    return env | more


def run(*cmd, ok=(0,), cwd=None, env=None, limit=None, log=None) -> int:
    """Run a program, show its output and keep it in logs/. It is stopped, with everything it started, when the time is up."""
    cmd = [str(c) for c in cmd]
    print("$", " ".join(cmd)[:300], flush=True)
    limit = max(1.0, left()) if limit is None else limit
    timed_out = threading.Event()
    with (LOGS / f"{log or CURRENT['stage']}.log").open("a", encoding="utf-8") as fh:
        p = subprocess.Popen(cmd, cwd=cwd or (REPO if REPO.exists() else WORK), env=env or app_env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                             encoding="utf-8", errors="replace", start_new_session=True)

        def stop() -> None:
            timed_out.set()
            os.killpg(p.pid, signal.SIGTERM)

        timer = threading.Timer(limit, stop)
        timer.start()
        try:
            for line in p.stdout:
                fh.write(line)
                print(line, end="")
            code = p.wait()
        except KeyboardInterrupt:
            os.killpg(p.pid, signal.SIGTERM)
            raise
        finally:
            timer.cancel()
    if timed_out.is_set():
        raise TimeoutError(f"stopped after {limit / 60:.0f} minutes: {' '.join(cmd)[:120]}")
    if code not in ok:
        raise RuntimeError(f"exit code {code}: {' '.join(cmd)[:200]}")
    return code


def background(name: str, cmd: list, env: dict[str, str], **kw) -> None:
    stop_background(name)
    with (LOGS / f"{name}.log").open("a", encoding="utf-8") as fh:
        BACKGROUND[name] = subprocess.Popen([str(c) for c in cmd], env=env, stdout=fh, stderr=subprocess.STDOUT, start_new_session=True, **kw)


def stop_background(name: str) -> None:
    p = BACKGROUND.pop(name, None)
    if p and p.poll() is None:
        p.terminate()
        try:
            p.wait(30)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()


def wait_for(url: str, name: str, seconds: float) -> None:
    end = time.time() + seconds
    while time.time() < end:
        if name in BACKGROUND and BACKGROUND[name].poll() is not None:
            break
        try:
            urllib.request.urlopen(url, timeout=5).read()
            return
        except OSError:
            time.sleep(2)
    raise RuntimeError(f"{name} did not come up; the end of its log:\n" + (LOGS / f"{name}.log").read_text(encoding="utf-8", errors="replace")[-3000:])


def download(url: str, target: Path, sha256: str) -> Path:
    if not target.exists():
        part = target.with_name(target.name + ".part")
        urllib.request.urlretrieve(url, part)
        part.rename(target)
    h = hashlib.sha256()
    with target.open("rb") as fh:
        while block := fh.read(1 << 22):
            h.update(block)
    if h.hexdigest() != sha256:
        raise RuntimeError(f"{target.name} is not the file this notebook was written for (its checksum differs)")
    return target


def stage(name: str, work, needs_minutes: float = 5) -> None:
    """One stage: skipped when switched off or out of time, and its failure is reported without stopping the stages after it."""
    CURRENT["stage"] = name
    t0 = time.time()
    if not STAGES.get(name, True):
        STATUS[name] = "switched off"
    elif left() < needs_minutes * 60:
        STATUS[name] = "NOT RUN: out of time. Run again with this output attached to continue"
    else:
        try:
            note = work()
            STATUS[name] = f"done in {(time.time() - t0) / 60:.0f} min" + (f"; {note}" if note else "")
        except Exception as exc:  # noqa: BLE001 - the next stage must still run; the failure stays visible in SUMMARY.md
            traceback.print_exc()
            STATUS[name] = f"FAILED after {(time.time() - t0) / 60:.0f} min: {type(exc).__name__}: {str(exc)[:300]}"
    (OUT / "status.json").write_text(json.dumps(STATUS, indent=1), encoding="utf-8")
    print(f"\n[{name}] {STATUS[name]}; {left() / 3600:.1f} h left")


def tool(*args, **kw) -> int:
    return run(PY, "scripts/phase_b_tools.py", *args, **kw)


SMI = shutil.which("nvidia-smi")
if not SMI:
    raise RuntimeError("no GPU: in the right-hand panel set Accelerator to GPU T4 x2, then run from the top")
GPU_QUERY = [SMI, "--query-gpu=index,name,memory.total,driver_version", "--format=csv,noheader"]
GPUS = [line.split(", ") for line in subprocess.run(GPU_QUERY, capture_output=True, text=True, check=True).stdout.splitlines()]
print("GPUs:", GPUS, "\nCPUs:", os.cpu_count(), "\nfree disk, GB:", round(shutil.disk_usage(WORK).free / 1e9), "\nuser:", getpass.getuser())


def watch_gpu() -> None:
    """Memory and load of every card through the whole run, with the stage it belongs to."""
    with (OUT / "gpu.csv").open("a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        while True:
            try:
                out = subprocess.run([SMI, "--query-gpu=index,memory.used,utilization.gpu", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=20, check=True).stdout
                w.writerows([round(time.time() - START), CURRENT["stage"], *line.split(", ")] for line in out.splitlines())
                fh.flush()
            except (OSError, subprocess.SubprocessError):
                pass  # one lost sample
            time.sleep(5)


threading.Thread(target=watch_gpu, daemon=True).start()
# %%
# PROGRAMS: Python 3.13, Tesseract 5.5.0, Postgres 17 and Redis 7, the versions the project was tested with.
CURRENT["stage"] = "setup"
CONSTRAINTS = """\
@@CONSTRAINTS@@"""
mamba = download("https://github.com/mamba-org/micromamba-releases/releases/download/2.10.0-0/micromamba-linux-64", WORK / "micromamba",
                 "701f39c06f8e6a670a0e186c8479b9e5c0502a2f0cda6cef65d83bdd2875e8bd")
mamba.chmod(0o755)
if not (ENV / "bin" / "tesseract").exists():
    run(mamba, "create", "-y", "-q", "--no-rc", "-r", WORK / "mamba", "-p", ENV, "-c", "conda-forge", "--override-channels",
        "python=3.13", "pip", "tesseract=5.5.0", "postgresql=17", "redis-server=7", "libmagic", "zstd", env=dict(os.environ))
(WORK / "tessdata").mkdir(exist_ok=True)  # the "fast" language data, as in the production image; conda may ship another set
for lang, digest in (("eng", "7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2"), ("osd", "9cf5d576fcc47564f11265841e5ca839001e7e6f38ff7f7aacf46d15a96b00ff")):
    download(f"https://github.com/tesseract-ocr/tessdata_fast/raw/4.1.0/{lang}.traineddata", WORK / "tessdata" / f"{lang}.traineddata", digest)

COMMIT = "1b390aa41e461e846a3fe080bcf5b99436be532f"
if not (REPO / ".git").exists():
    run("git", "clone", "-q", "--branch", "phase-a-preprocessing", "https://github.com/Megh-1/OCR_Reader.git", REPO, cwd=WORK, env=dict(os.environ))
    run("git", "checkout", "-q", COMMIT, env=dict(os.environ))
for name, source in (("bench_page_engines.py", BENCH_SOURCE), ("phase_b_tools.py", TOOLS_SOURCE), ("serve_crop_reader.py", CROP_SOURCE)):
    (REPO / "scripts" / name).write_text(source, encoding="utf-8")
config_file = REPO / "app" / "config.py"  # DEVIATION, in this clone only: the app stops a document after 600 s, which a long PDF on a T4 can exceed
config_text = config_file.read_text(encoding="utf-8")
if "BATCH_JOB_TIMEOUT: int = 3600" not in config_text:
    if "BATCH_JOB_TIMEOUT: int = 600" not in config_text:
        raise RuntimeError("app/config.py is not as expected")
    config_file.write_text(config_text.replace("BATCH_JOB_TIMEOUT: int = 600", "BATCH_JOB_TIMEOUT: int = 3600"), encoding="utf-8")

(WORK / "constraints.txt").write_text(CONSTRAINTS, encoding="utf-8")
run(PY, "-m", "pip", "install", "-q", "--disable-pip-version-check", "-r", "requirements.txt", "-c", WORK / "constraints.txt")
(OUT / "pip_freeze.txt").write_text(subprocess.run([PY, "-m", "pip", "freeze"], env=app_env(), capture_output=True, text=True, check=True).stdout, encoding="utf-8")
run(ENV / "bin" / "tesseract", "--version")
run(ENV / "bin" / "tesseract", "--list-langs")
# %%
# DATA: the development set, or two made-up pages in smoke mode. Also picks up earlier results, so an interrupted run continues.
CURRENT["stage"] = "setup"
dev = REPO / "data" / "eval_real" / "dev"
if dev.exists():
    shutil.rmtree(dev)  # this clone's copy only
found = {"dev": [], "earlier": [], "adapter": [], "profiles": []}
for folder, _dirs, files in os.walk(INPUT):
    here = Path(folder)
    if f"phase_b_{MODE}" in here.parts:
        if here.name == f"phase_b_{MODE}" and "run_config.json" in files:
            found["earlier"].append(here)
        continue
    if {"manifest.json", "labels.csv"} <= set(files) and "test" not in here.parts:
        found["dev"].append(here)
    if "adapter_config.json" in files:
        found["adapter"].append(here)
    if any(f.startswith("waybill_") and f.endswith(".json") for f in files):
        found["profiles"].append(here)
print({k: [str(p) for p in v] for k, v in found.items()})

if MODE == "smoke":
    tool("make-smoke")
else:
    sources = [Path(DATASET_DIR)] if DATASET_DIR else found["dev"]
    if len(sources) != 1:
        raise RuntimeError(f"expected one folder with manifest.json and labels.csv under {INPUT}, found {[str(s) for s in sources]}. Attach the dataset, or set DATASET_DIR")
    tool("prepare-data", "--src", sources[0])
if len(found["profiles"]) == 1:
    profiles = REPO / "data" / "reader_profiles"
    profiles.mkdir(parents=True, exist_ok=True)
    for f in found["profiles"][0].glob("waybill_*.json"):
        shutil.copy(f, profiles / f.name)

digest = hashlib.sha256()
for f in sorted(dev.iterdir()):
    if f.is_file():
        digest.update(f.name.encode() + f.read_bytes())
for source in (BENCH_SOURCE, TOOLS_SOURCE):
    digest.update(source.encode())
RUN_CONFIG = {"mode": MODE, "commit": COMMIT, "data_and_scripts_sha256": digest.hexdigest(), "gpus": [g[1] for g in GPUS]}
if found["earlier"] and not (OUT / "run_config.json").exists():
    if len(found["earlier"]) > 1:
        raise RuntimeError("more than one earlier output is attached; keep only the latest")
    shutil.copytree(found["earlier"][0], OUT, dirs_exist_ok=True)
    print("continuing from", found["earlier"][0])
if (OUT / "run_config.json").exists():
    earlier = json.loads((OUT / "run_config.json").read_text(encoding="utf-8"))
    if earlier != RUN_CONFIG:  # results of different data, labels, code or cards must not end up in one table
        changed = [k for k in RUN_CONFIG if earlier.get(k) != RUN_CONFIG[k]]
        raise RuntimeError(f"the results in {OUT} come from another set-up: {changed} differ. Detach the earlier output, or rename that folder")
(OUT / "run_config.json").write_text(json.dumps(RUN_CONFIG, indent=1), encoding="utf-8")
DOCS = json.loads((dev / "manifest.json").read_text(encoding="utf-8"))


def page_counts(docs: list) -> dict:
    """Pages per document. PyMuPDF is installed in the run's own environment (PY), not in this notebook's Python, so it is asked there."""
    pdfs = [str(dev / m["file"]) for m in docs if m["file"].lower().endswith(".pdf")]
    code = "import sys, json, fitz; print(json.dumps([fitz.open(f).page_count for f in sys.argv[1:]]))"
    out = subprocess.run([PY, "-W", "ignore", "-c", code, *pdfs], capture_output=True, text=True, check=True).stdout
    counts = dict(zip(pdfs, json.loads(out.strip().splitlines()[-1]), strict=True))
    return {m["doc_id"]: counts.get(str(dev / m["file"]), 1) for m in docs}


PAGES = page_counts(DOCS)
# Seconds measured in the smoke run on these T4s (2026-12-15), one page each: Qwen 163 s a scan / 92 s a digital page, GLM 57 / 9, full app ~140 s a page
# in one worker. The benchmark and the sweep read page 1; the full application reads EVERY page, both inputs, two workers.
_QWEN, _GLM = {"scan": 163, "photo": 163, "digital": 92}, {"scan": 57, "photo": 57, "digital": 9}
_Q, _G = sum(_QWEN[m["kind"]] for m in DOCS), sum(_GLM[m["kind"]] for m in DOCS)  # one pass over page 1 of every document, one input
_bench = (_Q + _G) * 2  # both inputs. The full sweep: 6 Qwen variants, q8, 2 GLM, the parallel pair = about 8 Qwen + 3 GLM passes
APP_MINUTES = sum(PAGES.values()) * 140 * 2 / 2 / 60 * 1.3  # both inputs, two workers, 30% margin
ESTIMATE = {"page_engines": _bench * (REPEATS if MODE == "full" else 1) / 3600, "app": APP_MINUTES / 60,
            "sweep": (8 * _Q + 3 * _G) / 3600 if MODE == "full" else 2 * _Q / 3600,
            "robustness": 1.0 if MODE == "full" else 0.3}
print(f"pages per document: {PAGES}  ({sum(PAGES.values())} in all; the app reads every one, the benchmark page 1)")
print("ESTIMATE from the smoke run's timings, hours:", {k: round(v, 1) for k, v in ESTIMATE.items()}, f"total {sum(ESTIMATE.values()):.1f} of {HOURS} allowed")
if sum(ESTIMATE.values()) > HOURS:
    print("-> probably MORE than one session: when this one stops, attach its output and run again; finished work is kept and it continues")
# %%
# SERVERS: Ollama (one per card, so that the two readers do not wait for each other), Postgres and Redis. The models are about 9 GB to download.
CURRENT["stage"] = "setup"
OLLAMA = WORK / "ollama"
if not (OLLAMA / "bin" / "ollama").exists():
    archive = download("https://github.com/ollama/ollama/releases/download/v0.40.16/ollama-linux-amd64.tar.zst", WORK / "ollama.tar.zst",
                       "87bfafb2acbc89b2e6a1be0a9043de6aa75fb450696f86bc426e65fc448f788d")
    OLLAMA.mkdir(exist_ok=True)
    run("tar", f"--use-compress-program={ENV / 'bin' / 'zstd'}", "-xf", archive, "-C", OLLAMA)
QWEN_PORT = 11434
GLM_PORT = 11435 if len(GPUS) > 1 else QWEN_PORT


def start_ollama(name: str, port: int, gpu: int, parallel: int = 1) -> None:
    env = dict(os.environ) | {
        "OLLAMA_HOST": f"127.0.0.1:{port}", "OLLAMA_MODELS": str(WORK / "models"), "CUDA_VISIBLE_DEVICES": str(gpu), "OLLAMA_CONTEXT_LENGTH": "12288",
        "OLLAMA_KEEP_ALIVE": "-1", "OLLAMA_NUM_PARALLEL": str(parallel), "OLLAMA_NOPRUNE": "1", "HOME": str(WORK),
    }
    background(name, [OLLAMA / "bin" / "ollama", "serve"], env)
    wait_for(f"http://127.0.0.1:{port}/api/version", name, 120)


def pull(model: str) -> None:
    run(OLLAMA / "bin" / "ollama", "pull", model, env=dict(os.environ) | {"OLLAMA_HOST": f"127.0.0.1:{QWEN_PORT}", "HOME": str(WORK)}, log="pull")


def start_engines(parallel: int = 1) -> None:
    start_ollama("ollama_qwen", QWEN_PORT, 0, parallel)
    if GLM_PORT != QWEN_PORT:
        start_ollama("ollama_glm", GLM_PORT, 1, parallel)


start_engines()
pull(QWEN)
pull(GLM)
engines = json.loads((REPO / "config" / "reader_engines.json").read_text(encoding="utf-8"))
for e in engines["engines"]:  # the project's own engine settings; only the address and the patience differ
    if e["name"] in ("page_qwen3vl", "page_glmocr"):
        e["url"] = f"http://127.0.0.1:{QWEN_PORT if e['name'] == 'page_qwen3vl' else GLM_PORT}/v1"
        e["timeout_s"] = 600
(OUT / "reader_engines.json").write_text(json.dumps(engines, indent=1), encoding="utf-8")

as_nobody = {"user": "nobody", "group": "nogroup", "extra_groups": []} if os.geteuid() == 0 else {}  # Postgres refuses to run as root
PGDATA = WORK / "pg" / "data"
if not (PGDATA / "PG_VERSION").exists():
    (WORK / "pg").mkdir(exist_ok=True)
    if as_nobody:
        shutil.chown(WORK / "pg", "nobody", "nogroup")
    initdb = [str(ENV / "bin" / "initdb"), "-D", str(PGDATA), "-U", "idp", "--auth=trust", "--encoding=UTF8", "--locale=C"]
    made = subprocess.run(initdb, env=app_env(), cwd="/", capture_output=True, text=True, **as_nobody)
    if made.returncode:
        raise RuntimeError("initdb failed:\n" + made.stdout + made.stderr)
background("postgres", [ENV / "bin" / "postgres", "-D", PGDATA, "-h", "127.0.0.1", "-p", "5432", "-k", WORK / "pg"], app_env(), cwd="/", **as_nobody)
background("redis", [ENV / "bin" / "redis-server", "--port", "6379", "--bind", "127.0.0.1", "--save", "", "--databases", "32"], app_env(), cwd=WORK)
for _ in range(60):
    if subprocess.run([str(ENV / "bin" / "pg_isready"), "-q", "-h", "127.0.0.1"], env=app_env()).returncode == 0:
        break
    time.sleep(1)
else:
    raise RuntimeError("Postgres did not start:\n" + (LOGS / "postgres.log").read_text(encoding="utf-8", errors="replace")[-3000:])
if not (WORK / "database_ready").exists():
    has_database = subprocess.run([str(ENV / "bin" / "psql"), "-h", "127.0.0.1", "-U", "idp", "-d", "postgres", "-tAc", "select 1 from pg_database where datname='idp_pipeline'"],
                                  env=app_env(), capture_output=True, text=True, check=True).stdout.strip()
    if not has_database:
        run(ENV / "bin" / "createdb", "-h", "127.0.0.1", "-U", "idp", "idp_pipeline")
    run(PY, "-m", "alembic", "upgrade", "head")
    run(PY, "scripts/seed_templates.py", env=app_env(PYTHONPATH=str(REPO)))
    (WORK / "database_ready").touch()
run(PY, "scripts/bench_vlm_input.py", "--check")

with urllib.request.urlopen(f"http://127.0.0.1:{QWEN_PORT}/api/tags", timeout=30) as r:
    models = {m["name"]: m["digest"] for m in json.loads(r.read())["models"]}
(OUT / "environment.json").write_text(json.dumps({
    **RUN_CONFIG, "gpu_details": GPUS, "cpus": os.cpu_count(), "ollama": "0.40.16", "models": models,
    "ollama_settings": {"OLLAMA_CONTEXT_LENGTH": 12288, "OLLAMA_NUM_PARALLEL": 1, "OLLAMA_KEEP_ALIVE": -1},
    "deviations_from_the_repository": ["BATCH_JOB_TIMEOUT 600 -> 3600 in the clone", "engine timeout_s 120 -> 600",
                                       "one Ollama server per GPU" if len(GPUS) > 1 else "one Ollama server for both models"],
}, indent=1), encoding="utf-8")
# %%
# STAGE 1: is every engine healthy on this GPU?
stage("probe", lambda: tool("probe", "--out", OUT / "probe.json"))
# %%
# STAGE 2: the main benchmark. One engine at a time, both inputs, every document. Finished files are kept, so running it again continues.
def page_engines():
    repeats = REPEATS if MODE == "full" else 1
    code = run(PY, "scripts/bench_page_engines.py", "read", "--repeats", repeats, "--workers", 1, "--out-dir", READS, "--vram-cmd", SMI, ok=(0, 1))
    files = len(list(READS.glob("page_*__r*.json")))
    if files < 4 * repeats:
        raise RuntimeError(f"{files} of {4 * repeats} result files were written; see the output above")
    return f"{files} result files" + ("; SOME DOCUMENTS COULD NOT BE READ, they count as wrong" if code else "")


stage("page_engines", page_engines)
# %%
# STAGE 3: the template reader alone, then the complete application.
def app_runs():
    if (APP / "summary_dev.md").exists():
        return "already there, kept"
    minutes = max(5, min(150, left() / 120 - 5))  # for each of the two inputs
    run(PY, "scripts/bench_vlm_input.py", "--set", "dev", "--repeats", 1, "--warmup", "--workers", 2, "--timeout-min", minutes, "--out-dir", APP)


stage("template", lambda: tool("template-run", "--name", "template", "--out", APP / "template.json"))
stage("app", app_runs, needs_minutes=APP_MINUTES + 10)  # it cannot resume half-way, so it is not started without time to finish
# %%
# STAGE 4: one setting at a time. The settings of the benchmark above are the "default" row.
def sweep():
    q, g = "page_qwen3vl", "page_glmocr"
    variants = [
        (q, "qwen_no_halves", ["--halves", 0]), (q, "qwen_long_edge_1600", ["--long-edge", 1600]), (q, "qwen_long_edge_1280", ["--long-edge", 1280]),
        (q, "qwen_max_tokens_2048", ["--max-tokens", 2048]), (q, "qwen_no_sharper_retry", ["--sharper", 0]), (q, "qwen_no_text_layer", ["--layer", 0]),
        (g, "glm_long_edge_1600", ["--long-edge", 1600]), (g, "glm_max_tokens_2048", ["--max-tokens", 2048]),
    ]
    if MODE == "smoke":
        variants = variants[:2]
    missing = []

    def one(engine, name, options):
        if (SWEEPS / f"{name}.json").exists():
            return
        if left() < 1200:
            missing.append(f"{name} (no time)")
            return
        try:
            tool("sweep", "--engine", engine, "--name", name, "--out-dir", SWEEPS, "--vram-cmd", SMI, *options)
        except (RuntimeError, TimeoutError) as exc:  # one bad variant must not cost the others
            print(exc)
            missing.append(name)

    for v in variants:
        one(*v)
    if MODE == "full":
        if not all((SWEEPS / f"{n}.json").exists() for n in ("qwen_2_parallel", "glm_2_parallel")):
            try:
                start_engines(parallel=2)  # two requests inside one server at the same time
                one(q, "qwen_2_parallel", ["--workers", 2])
                one(g, "glm_2_parallel", ["--workers", 2])
            finally:
                start_engines()
        if not (SWEEPS / "qwen_q8.json").exists():
            if left() < 3600:
                missing.append("qwen_q8 (no time)")
            else:
                pull(f"{QWEN}-q8_0")
                start_engines()  # an empty card: the 4-bit model would otherwise still be loaded
                one(q, "qwen_q8", ["--model", f"{QWEN}-q8_0"])
                start_engines()
    return f"NOT MEASURED: {', '.join(missing)}" if missing else None


stage("sweep", sweep, needs_minutes=30 if MODE == "full" else 5)
# %%
# STAGE 5: synthetic damage (turned, skewed, blurred, dark) to two documents, raw against preprocessed. It is never accuracy.
def robustness():
    if (APP / "summary_robustness.md").exists():
        return "already there, kept"
    ids = [d["doc_id"] for d in DOCS]
    chosen = [d for d in ("08", "12") if d in ids] or list({d["kind"]: d["doc_id"] for d in DOCS}.values())[:2]
    only = ["--docs", f"{chosen[0]}__rot90,{chosen[0]}__skew3"] if MODE == "smoke" else []
    run(PY, "scripts/make_robustness_set.py", "--docs", ",".join(chosen), env=app_env(PYTHONPATH=str(REPO)))
    run(PY, "scripts/bench_vlm_input.py", "--set", "robustness", "--workers", 2, "--timeout-min", max(5, min(120, left() / 120 - 5)), "--out-dir", APP, *only)
    return f"made from documents {chosen}"


stage("robustness", robustness, needs_minutes=60 if MODE == "full" else 15)
# %%
# STAGE 6 (off by default): the crop reader, base Qwen2.5-VL and the custom LoRA adapter on the same crops. Needs both GPUs, so Ollama is stopped meanwhile.
def crop_reader():
    if len(found["profiles"]) != 1:
        raise RuntimeError("attach one folder with the reader profiles (waybill_B.json, waybill_M.json): without them no crop is cut")
    for name in ("ollama_qwen", "ollama_glm"):
        stop_background(name)
    jobs = [("qwen25vl_base", [])] + ([("qwen25vl_lora", ["--adapter", found["adapter"][0]])] if len(found["adapter"]) == 1 else [])
    try:
        spec = {"name": "crop_reader", "kind": "service", "url": "http://127.0.0.1:8700", "timeout_s": 1800}
        (WORK / "crop_engines.json").write_text(json.dumps({"default": "crop_reader", "engines": [spec]}), encoding="utf-8")
        run(sys.executable, "-m", "pip", "install", "-q", "transformers>=4.56,<5", "peft", "accelerate", "fastapi", "uvicorn", env=dict(os.environ))
        for name, options in jobs:
            if (APP / f"{name}.json").exists():
                continue
            background(name, [sys.executable, REPO / "scripts" / "serve_crop_reader.py", *options], dict(os.environ) | {"HF_HOME": str(WORK / "hf")})
            wait_for("http://127.0.0.1:8700/health", name, 1800)
            tool("template-run", "--name", name, "--out", APP / f"{name}.json", "--workers", 1, "--timeout-min", max(5, left() / 60 - 15), "--expect-reader", "vlm",
                 env=app_env(READER_ENGINES_FILE=str(WORK / "crop_engines.json"), READER_ENGINE="crop_reader", VLM_READER_TIMEOUT_S="1800"))
            stop_background(name)
    finally:
        for name, _ in jobs:
            stop_background(name)
        start_engines()
    return None if len(jobs) == 2 else "base model only: attach one adapter folder (adapter_config.json, adapter_model.safetensors) to measure the LoRA"


stage("crop_reader", crop_reader, needs_minutes=90)
# %%
# REPORT: needs no model, so it also runs when the time is up.
HOURS += 1  # the hour kept back for this


def report():
    names = [f"{e}__{m}" for e in ("page_qwen3vl", "page_glmocr") for m in ("raw", "preprocessed")]
    complete = [r for r in range(1, 21) if all((READS / f"{n}__r{r}.json").exists() for n in names)]
    reads = WORK / "complete_reads"  # an interrupted run leaves a half-finished repeat; it must not enter the tables
    if reads.exists():
        shutil.rmtree(reads)
    reads.mkdir()
    for r in complete:
        for n in names:
            shutil.copy(READS / f"{n}__r{r}.json", reads)
    template = [f"template={APP / 'template.json'}"] if (APP / "template.json").exists() else []
    crop = [f"{n}={APP / f'{n}.json'}" for n in ("qwen25vl_base", "qwen25vl_lora") if (APP / f"{n}.json").exists()]
    problems = [] if complete else ["the page-engine benchmark has no repeat complete for both engines and both inputs, so its tables are missing"]

    def part(*args):
        try:
            run(PY, *args)
            return True
        except (RuntimeError, TimeoutError) as exc:
            problems.append(str(exc)[:200])
            return False

    def tables(name, extras, *options):
        if part("scripts/bench_page_engines.py", "report", "--reads", reads, *(x for e in extras for x in ("--extra", e)), *options):
            for suffix in ("md", "json"):
                shutil.copy(reads / f"report.{suffix}", REPORT / f"{name}.{suffix}")

    if complete:
        for ablate in ("raw", "preprocessed"):
            tables(f"page_engines_ablation_{ablate}", template, "--ablate", ablate)
        for c in crop:  # each crop reader as one more reader next to the two page engines
            tables(f"page_engines_with_{c.split('=')[0]}", [*template, c])
        part("scripts/phase_b_tools.py", "failures", "--reads", reads, "--out", REPORT, *(x for e in template for x in ("--extra", e)))
    if list(APP.glob("*.json")):
        part("scripts/phase_b_tools.py", "app-report", "--app", APP, "--out", REPORT)
    if list(SWEEPS.glob("*.json")):
        part("scripts/phase_b_tools.py", "sweep-report", "--sweeps", SWEEPS, "--reads", reads)
    if problems:
        raise RuntimeError("; ".join(problems))
    return f"{len(complete)} complete repeat(s)"


stage("report", report, needs_minutes=1)
# %%
# SUMMARY: everything in one file, and one zip to download.
peaks: dict[tuple[str, str], int] = {}
with (OUT / "gpu.csv").open(newline="", encoding="utf-8") as fh:
    for row in csv.reader(fh):
        if len(row) == 5 and row[3].isdigit():
            peaks[row[1], row[2]] = max(peaks.get((row[1], row[2]), 0), int(row[3]))
if MODE == "smoke":
    title = "SMOKE RUN ON MADE-UP PAGES: it shows whether the set-up works. NO NUMBER BELOW IS A RESULT."
else:
    title = "Development set. Choose a configuration from this; the held-out test comes after that, once."
parts = [
    f"# Phase B on Kaggle\n\n**{title}**\n\n| stage | outcome |\n|---|---|", *(f"| {k} | {v} |" for k, v in STATUS.items()),
    "\nPeak GPU memory, MiB, per stage and card: " + "; ".join(f"{s} card {g}: {m}" for (s, g), m in sorted(peaks.items())),
    "\nEnvironment and deviations from the repository: `environment.json`. Every wrong or held-back field: `report/failures.csv`.",
]
for path in (REPORT / "page_engines_ablation_raw.md", REPORT / "app.md", SWEEPS / "report" / "sweep.md", REPORT / "failures.md", APP / "summary_robustness.md",
             REPORT / "page_engines_with_qwen25vl_base.md", REPORT / "page_engines_with_qwen25vl_lora.md"):
    parts.append(f"\n---\n\n{path.read_text(encoding='utf-8')}" if path.exists() else f"\n---\n\n`{path.name}`: not produced in this run.")
(OUT / "SUMMARY.md").write_text("\n".join(parts) + "\n", encoding="utf-8")
zip_path = OUT.parent / f"{OUT.name}.zip"
with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
    for f in sorted(OUT.rglob("*")):
        if f.is_file():
            z.write(f, f.relative_to(OUT.parent))
for name in list(BACKGROUND):
    stop_background(name)
print(json.dumps(STATUS, indent=1))
bad = [k for k, v in STATUS.items() if v.startswith(("FAILED", "NOT RUN"))]
print("\nEVERY STAGE RAN" if not bad else f"\nNOT COMPLETE: {bad}. Read logs/<stage>.log" + (" and fix this before spending GPU hours on the full run" if MODE == "smoke" else ""))
print(f"Download {zip_path} from the Output panel and start with SUMMARY.md." + ("" if MODE == "smoke" else " Keep it PRIVATE: it holds values read from real waybills."))
