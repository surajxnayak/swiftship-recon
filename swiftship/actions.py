"""Stretch: what people do with the output, and the record of it.

    act_on_exception    Approve Dispute / Mark Resolved / Escalate / Reopen
    replay_quarantine   edit a quarantined record and send it through the pipeline again
    use_this_version    for a conflicting duplicate: replace the loaded version with the quarantined one
    dismiss_quarantine  close a quarantined record that should not be loaded
    rename_and_replay   fix a renamed column across many quarantined records at once
    reset_demo          put the demo data back to the seed

Every one of these writes a row to audit_log. The audit log is append-only:
nothing in this project updates or deletes it, not even the demo reset.
"""
from __future__ import annotations

import json

from . import db, ingest, reconcile
from .normalize import map_columns

ACTIONS = {
    "approve_dispute": ("Approve Dispute", "Dispute approved"),
    "mark_resolved": ("Mark Resolved", "Resolved"),
    "escalate": ("Escalate", "Escalated"),
    "reopen": ("Reopen", "Open"),
}


def log(conn, actor: str, action: str, target_type: str, target_id, note: str | None = None, details: dict | None = None) -> None:
    conn.execute(
        "INSERT INTO audit_log (at, actor, action, target_type, target_id, note, details_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (db.now_utc(), (actor or "").strip() or "unknown user", action, target_type, str(target_id), (note or "").strip() or None,
         json.dumps(details, ensure_ascii=False) if details else None),
    )


def audit_rows(conn, limit: int = 500) -> list:
    return conn.execute("SELECT * FROM audit_log ORDER BY audit_id DESC LIMIT ?", (limit,)).fetchall()


def act_on_exception(conn, exception_id: str, action: str, actor: str, note: str = "") -> str:
    """Record a decision on an exception and return its new status."""
    if action not in ACTIONS:
        raise ValueError(f"unknown action {action}")
    exc = conn.execute("SELECT exception_id, impact_cents, type FROM exceptions WHERE exception_id = ?", (exception_id,)).fetchone()
    if exc is None:
        raise KeyError(f"no exception {exception_id}")
    previous = conn.execute("SELECT status FROM exception_status WHERE exception_id = ?", (exception_id,)).fetchone()
    old_status = previous["status"] if previous else "Open"
    new_status = ACTIONS[action][1]
    conn.execute(
        "INSERT INTO exception_status (exception_id, status, updated_at, updated_by, note) VALUES (?, ?, ?, ?, ?)"
        " ON CONFLICT (exception_id) DO UPDATE SET status = excluded.status, updated_at = excluded.updated_at,"
        " updated_by = excluded.updated_by, note = excluded.note",
        (exception_id, new_status, db.now_utc(), actor.strip() or "unknown user", note.strip() or None),
    )
    log(conn, actor, action, "exception", exception_id, note,
        {"from": old_status, "to": new_status, "impact_cents": exc["impact_cents"], "type": exc["type"]})
    return new_status


# ---- quarantine ------------------------------------------------------------------

def _open_quarantine(conn, quarantine_id: int):
    row = conn.execute("SELECT * FROM quarantine WHERE quarantine_id = ?", (quarantine_id,)).fetchone()
    if row is None:
        raise KeyError(f"no quarantine record #{quarantine_id}")
    return row


def replay_quarantine(conn, quarantine_id: int, new_text: str, actor: str, note: str = "") -> dict:
    """Send an edited quarantined record back through the same ingest path as any other record.

    If it loads, the quarantine entry is closed as 'replayed' and everything is reconciled again.
    If it still cannot be read, nothing changes and the new reason is returned.
    """
    row = _open_quarantine(conn, quarantine_id)
    if row["status"] != "open":
        return {"ok": False, "message": f"Record #{quarantine_id} is already {row['status']}."}
    record, problem = _parse_edit(new_text)
    if problem:
        return {"ok": False, "message": problem}

    origin = f"{row['source_file']} (fixed in quarantine #{quarantine_id})"
    outcome = ingest.ingest_record(conn, row["kind"], record, origin, row["source_row"], quarantine_on_reject=False)
    if outcome.result == "rejected":
        hint = ""
        if outcome.reason_code == "CONFLICTING_DUPLICATE":
            hint = (" Replay never overwrites a loaded record. If this is the correct version, use 'Use this version instead'; "
                    "if the loaded one is right, dismiss this record.")
        return {"ok": False, "message": f"Still cannot be loaded: {outcome.reason}.{hint}"}

    if outcome.result == "duplicate":
        status, resolution = "dismissed", f"Identical to {outcome.key}, which is already loaded. Nothing to add."
    else:
        status, resolution = "replayed", f"Loaded as {outcome.key}."
    conn.execute(
        "UPDATE quarantine SET status = ?, resolved_at = ?, resolved_by = ?, resolution_note = ? WHERE quarantine_id = ?",
        (status, db.now_utc(), actor.strip() or "unknown user", resolution, quarantine_id),
    )
    log(conn, actor, "quarantine_replayed", "quarantine", quarantine_id, note,
        {"result": outcome.result, "record": outcome.key, "kind": row["kind"], "reason_was": row["reason"],
         "before": row["raw_text"], "after": json.dumps(record, ensure_ascii=False)})
    summary = reconcile.reconcile(conn)
    return {"ok": True, "message": resolution, "result": outcome.result, "key": outcome.key, "reconcile": summary}


def _parse_edit(new_text: str):
    """The edited record as a dict, or (None, why not)."""
    try:
        record = json.loads(new_text)
    except json.JSONDecodeError as err:
        return None, f"The edited record is not valid JSON: it breaks at character {err.pos}."
    except (ValueError, RecursionError):
        return None, "The edited record is not usable JSON: a number in it is too long, or it is nested too deeply."
    return record, None


def is_conflict(row) -> bool:
    """True for a quarantined record whose only fault is that its key is already loaded with different values."""
    return row["reason_code"] == "CONFLICTING_DUPLICATE"


def use_this_version(conn, quarantine_id: int, new_text: str, actor: str, note: str = "") -> dict:
    """A conflicting duplicate cannot be replayed: its key is already loaded with different values, and the
    pipeline never picks a winner by itself. This is the person's decision that the quarantined version is
    the right one (a corrected invoice, an amended order). It replaces the loaded version, writes the
    version it replaced to the audit log so nothing is lost, and reconciles everything again."""
    row = _open_quarantine(conn, quarantine_id)
    if row["status"] != "open":
        return {"ok": False, "message": f"Record #{quarantine_id} is already {row['status']}."}
    record, problem = _parse_edit(new_text)
    if problem:
        return {"ok": False, "message": problem}
    origin = f"{row['source_file']} (accepted from quarantine #{quarantine_id})"
    outcome, replaced = ingest.replace_record(conn, row["kind"], record, origin, row["source_row"])
    if outcome.result == "rejected":
        return {"ok": False, "message": f"Still cannot be loaded: {outcome.reason}"}

    who = actor.strip() or "unknown user"
    if outcome.result == "duplicate":
        status, resolution = "dismissed", f"Identical to {outcome.key}, which is already loaded. Nothing to add."
    elif outcome.result == "replaced":
        status = "replayed"
        resolution = f"Replaced the loaded version of {outcome.key}. The version it replaced is kept in the audit log."
    else:
        status, resolution = "replayed", f"Loaded as {outcome.key}."
    conn.execute(
        "UPDATE quarantine SET status = ?, resolved_at = ?, resolved_by = ?, resolution_note = ? WHERE quarantine_id = ?",
        (status, db.now_utc(), who, resolution, quarantine_id),
    )
    details = {"result": outcome.result, "record": outcome.key, "kind": row["kind"], "reason_was": row["reason"],
               "accepted_version": json.dumps(record, ensure_ascii=False)}
    if outcome.result == "replaced":
        details["replaced_version"] = replaced["raw_json"]
        details["replaced_version_came_from"] = f"{replaced['source_file']} row {replaced['source_row']}"
    log(conn, actor, "quarantine_version_accepted", "quarantine", quarantine_id, note, details)
    summary = reconcile.reconcile(conn)
    return {"ok": True, "message": resolution, "result": outcome.result, "key": outcome.key, "reconcile": summary}


def dismiss_quarantine(conn, quarantine_id: int, actor: str, note: str) -> dict:
    """Close a quarantined record without loading it. A reason is required: the record stays on file."""
    row = _open_quarantine(conn, quarantine_id)
    if row["status"] != "open":
        return {"ok": False, "message": f"Record #{quarantine_id} is already {row['status']}."}
    if not note.strip():
        return {"ok": False, "message": "Say why it is being dismissed. The reason is kept in the audit log."}
    conn.execute(
        "UPDATE quarantine SET status = 'dismissed', resolved_at = ?, resolved_by = ?, resolution_note = ? WHERE quarantine_id = ?",
        (db.now_utc(), actor.strip() or "unknown user", note.strip(), quarantine_id),
    )
    log(conn, actor, "quarantine_dismissed", "quarantine", quarantine_id, note, {"kind": row["kind"], "reason_was": row["reason"]})
    return {"ok": True, "message": f"Record #{quarantine_id} dismissed."}


def rename_and_replay(conn, quarantine_ids, old_name: str, new_name: str, actor: str) -> dict:
    """A feed renamed a column. Rename it back in each chosen record and replay them all."""
    loaded, failed = [], []
    for quarantine_id in quarantine_ids:
        row = _open_quarantine(conn, quarantine_id)
        try:
            record = json.loads(row["raw_text"])
        except (ValueError, RecursionError):
            failed.append((quarantine_id, "record is not JSON"))
            continue
        if not isinstance(record, dict) or old_name not in record:
            failed.append((quarantine_id, f"no field named '{old_name}'"))
            continue
        fixed = {(new_name if key == old_name else key): value for key, value in record.items()}
        result = replay_quarantine(conn, quarantine_id, json.dumps(fixed, ensure_ascii=False), actor,
                                   note=f"Column '{old_name}' renamed to '{new_name}'")
        (loaded if result["ok"] else failed).append((quarantine_id, result["message"]))
    return {"loaded": loaded, "failed": failed}


def unrecognised_fields(conn) -> dict:
    """(kind, unrecognised field name) -> ids of the open quarantined records that carry it.

    Only records quarantined for a missing column are looked at. The dashboard uses this to
    offer a one-click "this column was renamed" fix.
    """
    found = {}
    rows = conn.execute(
        "SELECT quarantine_id, kind, raw_text FROM quarantine WHERE status = 'open' AND reason_code LIKE '%MISSING_COLUMN%'"
    ).fetchall()
    for row in rows:
        try:
            record = json.loads(row["raw_text"])
        except (ValueError, RecursionError):
            continue
        if isinstance(record, dict):
            _, unknown = map_columns(row["kind"], record)
            for name in unknown:
                found.setdefault((row["kind"], name), []).append(row["quarantine_id"])
    return found


# ---- demo control ----------------------------------------------------------------

def reset_demo(conn, actor: str) -> dict:
    """Throw away everything loaded or decided and rebuild from the seed. The audit log is kept."""
    db.wipe_data(conn)
    ingest.load_seed(conn)
    summary = reconcile.reconcile(conn)
    log(conn, actor, "demo_reset", "system", "seed", "Demo data reset to the seed batch", summary)
    return summary
