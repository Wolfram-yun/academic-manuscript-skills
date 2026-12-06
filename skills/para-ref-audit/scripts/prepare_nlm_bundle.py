#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Backward-compatible wrapper delegating to para-nlm-sync/scripts/pdf_nlm_sync.py.
Keeps all PDF->MD, >5MB aggressive compression, account locking, and NotebookLM upload
logic in a single source of truth without code duplication.
"""
from __future__ import annotations

import sys
from pathlib import Path

_SHARED_SCRIPTS = Path(__file__).resolve().parents[2] / "para-nlm-sync" / "scripts"
if _SHARED_SCRIPTS.is_dir() and str(_SHARED_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SHARED_SCRIPTS))

import pdf_nlm_sync as _core  # noqa: E402


def __getattr__(name: str):
    return getattr(_core, name)


if __name__ == "__main__":
    raise SystemExit(_core.main())
