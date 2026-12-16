"""
Is the inference endpoint up? Lists each configured page engine with its resolved URL (OLLAMA_URL, via url_env) and whether it answers.

    docker compose -f deploy/docker-compose.prod.yml exec app python scripts/check_inference.py

Exit 0 if at least one page engine answers (documents are read normally), 1 if none does (documents wait and retry, then are read
without them and all need review), 2 if page mode is off or no page engine is configured.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config  # noqa: E402
from app.modules import page_pipeline  # noqa: E402


def main() -> int:
    if not page_pipeline.enabled():
        print(f"page mode is off (READER_MODE={config.READER_MODE!r}, READER_PAGE_ENGINES={config.READER_PAGE_ENGINES})")
        return 2
    specs = page_pipeline.configured_specs()
    if not specs:
        print(f"no page engine configured: READER_ENGINES_FILE={config.READER_ENGINES_FILE!r} names none of {config.READER_PAGE_ENGINES}")
        return 2
    up = [page_pipeline.engines_reachable([s]) for s in specs]
    for spec, ok in zip(specs, up):
        print(f"{spec.name:16} {spec.model:28} {spec.url:40} {'up' if ok else 'DOWN'}")
    return 0 if any(up) else 1


if __name__ == "__main__":
    sys.exit(main())
