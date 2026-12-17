"""The moderation hand-off: what OS Hub ingests from a finished run.

The aggregate stage's output is the full record of what the pipeline did to
every row - changes, reasons, usage, prompt version, the lot. OS Hub's guided
moderation page needs much less: for each row, which error tags it carries, so
it can decide whether the row is flagged and put it in the right section. This
module is the narrowing, kept apart from `stages.aggregate` so the thing OS Hub
depends on is a named contract with its own tests rather than a shape that
moves whenever the report changes.

Three decisions are worth stating, because each is a way the hand-off could be
silently wrong rather than loudly broken:

* **A row whose batch never came back is marked, not treated as clean.** The
  rules layer's verdict still stands for such a row, but the judgment pass did
  not run, so "no must_fix issues" does not mean "nothing a model would have
  caught". `needs_review` carries that distinction. A consumer that ignores it
  and auto-approves is approving rows nothing judged - which is exactly what
  phase 2 must not do.

* **Only codes in the contract's catalog are emitted.** An unknown code means
  the pipeline and OS Hub's tag catalog have drifted apart. Dropping it would
  silently lose an error; passing it through would land a tag OS Hub cannot
  resolve. Both are worse than refusing the row set, so `build` raises.

* **Severity is carried, criticality is not.** Whether an error is serious
  enough to hold a row back is OS Hub's call, recorded against its own tag
  catalog, and the two lists are expected to diverge - v1 widens the critical
  set without changing what the pipeline emits. Sending a `critical` flag from
  here would create a second source of truth.
"""

from . import envelope

# Bumped when the shape below changes in a way a consumer must notice. OS Hub
# refuses a payload whose version it does not know rather than guessing.
CONTRACT_VERSION = 1

# A row the rules layer removed outright (an exact duplicate of another row, or
# a blank row). It is not a flagged row - there is nothing for a contributor to
# fix - so it is carried with its reason and no tags.
REMOVED = "removed"


class HandoffError(Exception):
    """The records cannot be expressed in the hand-off contract."""


def _tags_of(record: dict) -> list[dict]:
    tags = []
    for issue in record.get("issues") or []:
        code = issue.get("code")
        if code not in envelope.KNOWN_CODES:
            raise HandoffError(
                f"row {record.get('row')}: unknown issue code {code!r}; the "
                f"pipeline and the tag catalog have drifted apart"
            )
        severity = issue.get("severity")
        if severity not in envelope.SEVERITIES:
            raise HandoffError(
                f"row {record.get('row')}: unknown severity {severity!r} on "
                f"code {code!r}"
            )
        tags.append(
            {
                "code": code,
                "severity": severity,
                # Normalised to "" rather than None: the consumer stores a
                # row-level tag under an empty field, and a nullable column there
                # would not collapse duplicates.
                "field": issue.get("field") or "",
                "note": issue.get("note") or "",
            }
        )
    return tags


def _row_of(record: dict) -> dict:
    status = record.get("status")
    if status is not None and status not in envelope.STATUSES:
        raise HandoffError(f"row {record.get('row')}: unknown status {status!r}")

    removed_reason = record.get("removed_reason")
    out = {
        "row": record["row"],
        "status": status,
        "tags": [] if removed_reason else _tags_of(record),
        # True when this row's batch never came back, so only the
        # deterministic half of the pipeline judged it.
        "needs_review": bool(record.get("model_error")),
    }
    if removed_reason:
        out["removed_reason"] = removed_reason
        if record.get("duplicate_of") is not None:
            out["duplicate_of"] = record["duplicate_of"]
    return out


def build(result: dict) -> dict:
    """Narrow one `stages.aggregate` result to the hand-off contract.

    Raises `HandoffError` rather than emitting a row set a consumer would have
    to second-guess.
    """
    records = result.get("records")
    if records is None:
        raise HandoffError("result has no records")

    rows = [_row_of(record) for record in records]

    seen = set()
    for row in rows:
        if row["row"] in seen:
            raise HandoffError(f"row {row['row']} appears more than once")
        seen.add(row["row"])

    return {
        "contract_version": CONTRACT_VERSION,
        "list_id": result.get("list_id"),
        "execution": result.get("execution"),
        "prompt_version": result.get("prompt_version"),
        # A degraded run is one where at least half the batches failed. It is
        # repeated here, rather than left for a consumer to work out from the
        # per-row flags, because the decision it informs - whether to trust
        # this run at all - is about the list, not any one row.
        "degraded": bool(result.get("degraded")),
        "rows": rows,
    }


def summary(payload: dict) -> dict:
    """Counts a moderator sees before opening the list."""
    rows = payload["rows"]
    flagged = [r for r in rows if any(t["severity"] == "must_fix" for t in r["tags"])]
    return {
        "total": len(rows),
        "flagged": len(flagged),
        "removed": len([r for r in rows if r.get("removed_reason")]),
        "needs_review": len([r for r in rows if r["needs_review"]]),
    }
