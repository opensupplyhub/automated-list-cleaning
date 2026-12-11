"""The two invocation modes from contract §3, implementing Cornell's two-stage
protocol; the structure follows their `run_api.py` but none of their code is
reused.

They are separate Lambdas because a list has no bounded size while Lambda caps
execution at 15 minutes, so the fan-out has to be external.
"""

import json
from typing import Any, Iterator

from . import envelope, prompt, rules
# RESTORE with sector_unrecognized (see rule_sector_mapping in lists/rules.py): uncomment.
# Only the commented-out branch in `_resolves` uses it.
# from . import taxonomy
from .config import Config

# `bedrock` is imported lazily inside the functions that call it. Importing it
# here would pull the Anthropic SDK into every import of this module, which
# would make the pure logic below (batching, narrowing findings) untestable
# without the SDK installed — and those are exactly the parts worth unit
# testing without credentials.

# The columns the file pass is allowed to see (contract §3). Deliberately
# narrow: the file pass is looking for duplicates and repeated names, and
# handing it the whole record invites it to start judging rows, which is the
# row pass's job.
FILE_PASS_FIELDS = ("name", "address", "country")


def batches(rows: list[dict], size: int) -> Iterator[list[dict]]:
    for start in range(0, len(rows), size):
        yield rows[start : start + size]


def run_file_pass(cfg: Config, rows: list[dict]) -> tuple[dict, dict]:
    """Returns `(findings, usage)`. Usage is returned rather than dropped so a
    caller can report what the run cost without re-instrumenting the client."""
    from . import bedrock

    system_prompt = prompt.load(cfg.prompt_file)

    trimmed = [
        {"row": row["row"], **{f: row.get(f) for f in FILE_PASS_FIELDS}}
        for row in rows
    ]

    user_message = (
        "MODE: file_pass\n"
        f"ROW_COUNT: {len(trimmed)}\n\n"
        f"{json.dumps(trimmed, ensure_ascii=False)}"
    )

    reply = bedrock.invoke(cfg, system_prompt, user_message)
    return envelope.validate_file_pass_response(reply.payload), reply.usage


def findings_for_batch(file_pass: dict, batch: list[dict]) -> dict:
    """Narrow the file pass to the findings that touch rows in this batch.

    Sending the whole file pass with every batch would both inflate the prompt
    and invite the model to act on rows it cannot see.
    """
    rows_in_batch = {row["row"] for row in batch}

    def touches(entry: Any) -> bool:
        """Every row number an entry names, under whichever key: the model's
        file pass uses `rows` / `row_numbers` / `row`, the rules' exact
        duplicates use `keep` / `remove`. The removed row never reaches the
        model, but the kept one does, and the prompt says it sees that."""
        if not isinstance(entry, dict):
            return False
        named: list = []
        for key in ("rows", "row_numbers"):
            if isinstance(entry.get(key), list):
                named += entry[key]
        named += [entry.get(key) for key in ("row", "keep", "remove")]
        return any(r in rows_in_batch for r in named if r is not None)

    narrowed: dict = {}
    for key in ("exact_duplicates", "repeated_names", "possible_duplicates"):
        entries = file_pass.get(key)
        if isinstance(entries, list):
            kept = [e for e in entries if touches(e)]
            if kept:
                narrowed[key] = kept

    # Header issues are list-level, not row-level, so every batch gets them.
    if file_pass.get("header_issues"):
        narrowed["header_issues"] = file_pass["header_issues"]

    return narrowed


# --- Version 02: the rules layer runs first (OSDEV-3724) ---------------------

MODEL_SOURCE = "model"


def model_input(row: dict, rules_record: dict) -> dict:
    """The post-rules row as the 02 prompt expects it: normalised values plus a
    `rules` object saying what was already changed and flagged, so the model
    neither repeats nor undoes it. `source` and `status` are ours, not the
    model's, and are left out to keep the batch small."""
    out = dict(row)
    changes = [{k: c[k] for k in ("field", "value", "reason")}
               for c in rules_record.get("changes") or []]
    issues = [{k: i[k] for k in ("code", "field", "note") if k in i}
              for i in rules_record.get("issues") or []]
    if changes or issues:
        out["rules"] = {"changes": changes, "issues": issues}
    return out


def _resolves(code: str, change: dict) -> bool:
    """Whether a model change settles the rules flag `code` on its field."""
    value = envelope.corrected_value(change)
    reasons = set(str(change.get("reason", "")).split("+"))
    if code == "unknown_country":
        return (change["field"] == "country" and "country_code" in reasons
                and rules.country_code(value) == value)
    # RESTORE with sector_unrecognized (see rule_sector_mapping in lists/rules.py):
    # uncomment. Only matters while the flag is raised.
    # if code == "sector_unrecognized":
    #     return (change["field"] == "sector_product_type" and "sector_mapping" in reasons
    #             and any(part in taxonomy.SECTORS for part in str(value).split("|")))
    return False


def merge(rules_record: dict, model_record: dict | None) -> dict:
    """One record per row from the two halves, in the prompt's §7 shape.

    * **One change entry per field**, carrying the final value. When both
      layers changed a field the model's value (built on the rules' value)
      wins, the reasons are joined by "+", `source` is "rules+model" and
      `rules_value` keeps the mechanical half on its own. Two entries for one
      field would be applied and reverted independently downstream, each
      against the uploaded original.
    * **A rules flag the model resolved is withdrawn**: `unknown_country`
      when the model names the country's code, and `sector_unrecognized` when
      it maps the cell to a sector (that branch is commented out while the flag
      is off; see `rule_sector_mapping`). Otherwise the file carries the fix
      while the contributor is still told the cell is wrong. Withdrawals are listed
      under `withdrawn`, never silently dropped.
    * **A flag both layers raise appears once.** `pii`, `address_po_box` and
      `country_address_mismatch` are shared by design; the rules' copy is
      kept. (`address_too_many` is the model's alone since 2026-11-12, when
      every PO Box became `address_po_box`.)

    Status is derived here (prompt 02 §5), not by the model.
    """
    model_changes = list((model_record or {}).get("changes") or [])
    model_issues = list((model_record or {}).get("issues") or [])

    changes: list[dict] = [dict(c) for c in rules_record.get("changes") or []]
    by_field = {c["field"]: c for c in changes}
    for change in model_changes:
        value = envelope.corrected_value(change)
        mine = by_field.get(change["field"])
        if mine is None:
            entry = {**change, "source": MODEL_SOURCE}
            changes.append(entry)
            by_field[change["field"]] = entry
        elif mine.get("source") != rules.SOURCE:
            # A second model change to a field the rules never touched. The
            # envelope sets these aside before they get here; if one arrives
            # anyway the first stands, and nothing is stamped "rules+model"
            # or given a `rules_value` the rules never produced.
            continue
        else:
            mine["rules_value"] = mine.get("rules_value", envelope.corrected_value(mine))
            mine["value"] = value
            mine["reason"] = f"{mine['reason']}+{change['reason']}"
            mine["source"] = f"{rules.SOURCE}+{MODEL_SOURCE}"

    issues, withdrawn = [], []
    for issue in rules_record.get("issues") or []:
        resolver = next((c for c in model_changes if _resolves(issue["code"], c)), None)
        if resolver is not None:
            withdrawn.append({"code": issue["code"], "field": issue.get("field"),
                              "resolved_by": resolver["reason"]})
        else:
            issues.append(issue)
    seen = {(i["code"], i.get("field")) for i in issues}
    for issue in model_issues:
        key = (issue["code"], issue.get("field"))
        if key in seen:
            continue
        seen.add(key)
        issues.append({**issue, "source": MODEL_SOURCE})

    merged = {"row": rules_record["row"], "changes": changes, "issues": issues}
    for key in ("removed_reason", "duplicate_of"):
        if rules_record.get(key) is not None:
            merged[key] = rules_record[key]
    if withdrawn:
        merged["withdrawn"] = withdrawn
    if (model_record or {}).get("rejected"):
        merged["rejected"] = model_record["rejected"]
    merged["status"] = rules.derive_status(merged)
    return merged


def run_rows_batch(
    cfg: Config,
    batch: list[dict],
    file_pass: dict,
    rules_records: dict[int, dict] | None = None,
    model_only: bool = False,
) -> tuple[list[dict], dict]:
    """Returns `(records, usage)` — see `run_file_pass` on why usage comes back.

    With `rules_records` (row number to rules record) the batch is built into
    the version-02 shape here. With `model_only` alone the batch already is
    that shape (a Map item from `stages.run_rules`). Either way the reply is
    validated under the model-only contract and the caller merges it with
    the rules records. With neither, the version-01 path is unchanged.
    """
    from . import bedrock

    system_prompt = prompt.load(cfg.prompt_file)
    # A Map item from `stages.run_rules` already carries the findings narrowed
    # to its batch; only a caller holding the whole file pass needs it done.
    prepared = model_only and rules_records is None
    findings = file_pass if prepared else findings_for_batch(file_pass, batch)

    model_only = model_only or rules_records is not None
    sent = ([model_input(row, rules_records[row["row"]]) for row in batch]
            if rules_records is not None else batch)

    user_message = (
        "MODE: rows\n"
        f"FILE_PASS_FINDINGS: {json.dumps(findings, ensure_ascii=False)}\n\n"
        f"{json.dumps(sent, ensure_ascii=False)}"
    )

    reply = bedrock.invoke(cfg, system_prompt, user_message)

    expected = [row["row"] for row in batch]
    records = envelope.validate_rows_response(
        reply.payload, expected, model_only=model_only,
        given_rows=sent if model_only else None)
    return records, reply.usage
