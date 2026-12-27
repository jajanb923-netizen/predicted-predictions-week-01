"""Sandbox entrypoint for predicted-predictions-week-01 (Python 3.13, stdlib).

The scored sandbox program does exactly one deterministic thing: copy the
bind receipt PREDICTED.json from the repository root (/bot) to
/output/PREDICTED.json, byte for byte. The live prediction-market bot is
strategy.py and runs on the entrant's own machine; this sandbox is offline,
holds no secrets, and nothing else it writes is scored.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys


def locate_bind_file() -> Path:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    candidate = bot_dir / "PREDICTED.json"
    if candidate.is_file():
        return candidate
    # Outside the sandbox (local check) the file sits beside this script.
    return Path(__file__).resolve().parent / "PREDICTED.json"


def warn_if_malformed(src: Path) -> None:
    """Warn (never block) if the bind file looks wrong.

    The copy stays byte-for-byte either way: the grader's bind gate is the
    authority, and rewriting the file here could only break the signed
    receipt it carries.
    """
    try:
        raw = src.read_bytes()
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        print(f"warning: PREDICTED.json is not valid UTF-8 JSON: {exc}", file=sys.stderr)
        return
    if len(raw) > 16384:
        print("warning: PREDICTED.json exceeds the 16,384-byte bind limit", file=sys.stderr)
    if not data.get("handle"):
        print("warning: PREDICTED.json has no handle", file=sys.stderr)
    if not (data.get("receipt") or {}).get("signature"):
        print("warning: PREDICTED.json receipt has no signature", file=sys.stderr)
    nonce = str((data.get("order") or {}).get("client_order_id", ""))
    if not nonce.startswith("mf1:") or len(nonce) != 44:
        print("warning: bind order client_order_id is not an mf1: nonce", file=sys.stderr)


def main() -> int:
    src = locate_bind_file()
    if not src.is_file():
        print(f"PREDICTED.json not found at {src}", file=sys.stderr)
        return 1
    warn_if_malformed(src)
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copyfile(src, output_dir / "PREDICTED.json")
    except OSError as exc:
        print(f"could not copy {src}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
