"""Credentials for the scripts that call a running API: an integration key in IDP_API_KEY (scripts/manage_access.py create-key)."""

from __future__ import annotations

import os


def headers() -> dict[str, str]:
    key = os.environ.get("IDP_API_KEY", "").strip()
    return {"Authorization": f"Bearer {key}"} if key else {}
