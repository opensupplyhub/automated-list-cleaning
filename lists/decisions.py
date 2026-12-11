"""The decision log OSDEV-3398 and OSDEV-3399 read: one structured event per
correction, issue and removal.

Under the split three stages decide things, so three stages log, each with
what only it knows. Stage 1 logs the rules' decisions and every removal,
against the uploaded values. Stage 2 logs the model's, against the post-rules
values it was sent. Stage 3 logs each row whose batch never came back, so a
degraded run's log still says what the report says: the rules' decisions
stand and the judgment pass did not run for that row.
"""

from . import emit, envelope


def log(list_id, records, originals, prompt_version, source, batch=None) -> int:
    """Emit `decision.*` for `records`. `originals` maps a row number to the
    row as this stage received it, which supplies the before-value: the
    records do not echo it. Returns how many events were written."""
    count = 0
    for record in records:
        row = record["row"]
        before = originals.get(row) or {}
        base = {"list_id": list_id, "row": row, "prompt_version": prompt_version, "source": source}
        if batch is not None:
            base["batch"] = batch

        for change in record.get("changes") or []:
            field = change.get("field")
            emit("decision.auto_correction", **base, field=field, original=before.get(field),
                 corrected=envelope.corrected_value(change), reason=change.get("reason"))
            count += 1
        for issue in record.get("issues") or []:
            emit("decision.issue", **base, code=issue.get("code"), severity=issue.get("severity"),
                 field=issue.get("field"), note=issue.get("note"))
            count += 1
        for change in record.get("rejected") or []:
            emit("decision.rejected", **base, field=change.get("field"),
                 reason=change.get("reason"), problem=change.get("problem"))
            count += 1
        if record.get("removed_reason") or record.get("status") == "removed":
            emit("decision.removal", **base, removed_reason=record.get("removed_reason"),
                 duplicate_of=record.get("duplicate_of"))
            count += 1
    return count


def log_model_errors(list_id, rows, prompt_version) -> int:
    """One event per row the model never judged."""
    for row in rows:
        emit("decision.model_error", list_id=list_id, row=row, prompt_version=prompt_version,
             source="model")
    return len(rows)
