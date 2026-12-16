"""The approval gate: automatic decisions plus the actions `shorts review` uses."""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from shorts.core import db


def decide(checks: dict[str, dict[str, Any]], verdict: str | None, auto_approve: bool) -> str:
    """New clip status from check results and the LLM verdict."""
    if any(not c["ok"] for c in checks.values()) or verdict == "fail":
        return "rejected_auto"
    if auto_approve and verdict == "pass":
        return "approved"
    return "pending_review"


def approve(conn: sqlite3.Connection, clip_id: int, note: str | None = None) -> None:
    db.update_clip(conn, clip_id, status="approved", review_note=note, reviewed_at=db.now())


def reject(conn: sqlite3.Connection, clip_id: int, note: str) -> None:
    db.update_clip(conn, clip_id, status="rejected", review_note=note, reviewed_at=db.now())


def edit(conn: sqlite3.Connection, clip_id: int, title: str | None = None, description: str | None = None) -> None:
    values: dict[str, Any] = {}
    if title is not None:
        values["title"] = title.replace("<", "").replace(">", "").strip()[:100]
    if description is not None:
        values["description"] = description.replace("<", "").replace(">", "").strip()
    db.update_clip(conn, clip_id, **values)


def use_alternative(conn: sqlite3.Connection, clip_id: int, index: int) -> str | None:
    clip = db.get_clip(conn, clip_id)
    row = conn.execute("SELECT title_alternatives FROM clips WHERE id=?", (clip_id,)).fetchone()
    alts = json.loads(row["title_alternatives"] or "[]") if row else []
    if clip is None or not 0 <= index < len(alts):
        return None
    db.update_clip(conn, clip_id, title=alts[index])
    return alts[index]


def notify_discord(webhook: str, title: str, thumb_path: str | None, clip_id: int) -> None:
    """Post a clip to a Discord webhook (sending only; approval stays in the CLI)."""
    import urllib.request
    import uuid
    from pathlib import Path
    payload = json.dumps({"content": f"New Short ready for review (clip {clip_id}): **{title}**\nRun `shorts review` to approve."})
    boundary = uuid.uuid4().hex
    parts = [f"--{boundary}\r\nContent-Disposition: form-data; name=\"payload_json\"\r\nContent-Type: application/json\r\n\r\n{payload}\r\n".encode()]
    if thumb_path and Path(thumb_path).exists():
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"files[0]\"; filename=\"thumb.jpg\"\r\nContent-Type: image/jpeg\r\n\r\n".encode()
                     + Path(thumb_path).read_bytes() + b"\r\n")
    body = b"".join(parts) + f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(webhook, data=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    urllib.request.urlopen(req, timeout=20)  # noqa: S310 - user-configured webhook URL
