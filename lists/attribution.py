"""Rules-versus-model attribution (OSDEV-3724 AC #7).

Given the rules' records and a model run's records for the same list, say per
code how much of the model's output the rules reproduce, and where the two
disagree on a value. This is the number the deterministic / LLM split is
judged on before any prompt or infrastructure work.
"""

from collections import defaultdict

from . import envelope


def well_formed(records) -> tuple[list[dict], int]:
    """The records this module can read, and how many it had to leave out.

    The model side is a saved run that never went through `envelope`, so a
    record without a row number, or an issue without a code, is possible. One
    of those must not end a comparison with a KeyError after the rules have
    already run; it is counted and reported instead.
    """
    good, skipped = [], 0
    for record in records if isinstance(records, list) else []:
        if not isinstance(record, dict) or not isinstance(record.get("row"), int):
            skipped += 1
            continue
        issues = [i for i in record.get("issues") or [] if isinstance(i, dict) and i.get("code")]
        changes = [c for c in record.get("changes") or [] if isinstance(c, dict)]
        skipped += (len(record.get("issues") or []) - len(issues)
                    + len(record.get("changes") or []) - len(changes))
        good.append({**record, "issues": issues, "changes": changes})
    return good, skipped


def _changes(records: list[dict]) -> dict[tuple[int, str, str], str]:
    """(row, field, reason) -> final value. A joined reason "a+b" counts as
    one entry per code so a model that fixed whitespace and country in one
    change entry is credited for both."""
    out = {}
    for record in records:
        for change in record.get("changes") or []:
            value = envelope.corrected_value(change)
            for code in (change.get("reason") or "").split("+"):
                if code:
                    out[(record["row"], change.get("field", ""), code)] = "" if value is None else str(value)
    return out


def _issues(records: list[dict]) -> set[tuple[int, str, str]]:
    return {(record["row"], issue.get("field", "") or "", issue["code"])
            for record in records for issue in (record.get("issues") or [])}


def _removals(records: list[dict]) -> set[int]:
    return {record["row"] for record in records if record.get("status") == "removed"}


def compare(rules_records: list[dict], model_records: list[dict]) -> dict:
    """Per-code counts: how many the model produced, how many the rules did,
    how many both did (same row and field), and value agreement where both
    changed the same field."""
    rules_records, r_skipped = well_formed(rules_records)
    model_records, m_skipped = well_formed(model_records)
    r_changes, m_changes = _changes(rules_records), _changes(model_records)
    r_issues, m_issues = _issues(rules_records), _issues(model_records)

    per_code: dict[str, dict] = defaultdict(lambda: {
        "kind": "", "model": 0, "rules": 0, "both": 0, "same_value": 0,
        "rules_only": 0, "model_only": 0})

    for key, value in m_changes.items():
        code = key[2]
        entry = per_code[code]
        entry["kind"] = "change"
        entry["model"] += 1
        if key in r_changes:
            entry["both"] += 1
            if r_changes[key] == value:
                entry["same_value"] += 1
        else:
            entry["model_only"] += 1
    for key in r_changes:
        entry = per_code[key[2]]
        entry["kind"] = "change"
        entry["rules"] += 1
        if key not in m_changes:
            entry["rules_only"] += 1

    for key in m_issues:
        entry = per_code[key[2]]
        entry["kind"] = "issue"
        entry["model"] += 1
        if key in r_issues:
            entry["both"] += 1
        else:
            entry["model_only"] += 1
    for key in r_issues:
        entry = per_code[key[2]]
        entry["kind"] = "issue"
        entry["rules"] += 1
        if key not in m_issues:
            entry["rules_only"] += 1

    r_removed, m_removed = _removals(rules_records), _removals(model_records)
    per_code["removed"] = {
        "kind": "status", "model": len(m_removed), "rules": len(r_removed),
        "both": len(r_removed & m_removed), "same_value": len(r_removed & m_removed),
        "rules_only": len(r_removed - m_removed), "model_only": len(m_removed - r_removed)}

    model_total = sum(e["model"] for e in per_code.values())
    both_total = sum(e["both"] for e in per_code.values())
    return {
        "codes": dict(sorted(per_code.items(), key=lambda kv: (kv[1]["kind"], -kv[1]["model"], kv[0]))),
        "model_total": model_total,
        "reproduced_by_rules": both_total,
        "share_reproduced": round(both_total / model_total, 3) if model_total else None,
        "malformed": {"rules": r_skipped, "model": m_skipped},
    }


def format_table(report: dict) -> str:
    lines = [f"{'code':<28}{'kind':<8}{'model':>6}{'rules':>6}{'both':>6}"
             f"{'=val':>6}{'r-only':>8}{'m-only':>8}"]
    for code, e in report["codes"].items():
        # An issue has no value to agree on; "0" there would read as "none agreed".
        same = "-" if e["kind"] == "issue" else e["same_value"]
        lines.append(f"{code:<28}{e['kind']:<8}{e['model']:>6}{e['rules']:>6}{e['both']:>6}"
                     f"{same:>6}{e['rules_only']:>8}{e['model_only']:>8}")
    share = report["share_reproduced"]
    lines.append("")
    lines.append(f"model decisions: {report['model_total']}   reproduced by rules: "
                 f"{report['reproduced_by_rules']}   share: "
                 f"{'-' if share is None else f'{share:.1%}'}")
    malformed = report.get("malformed") or {}
    if any(malformed.values()):
        lines.append(f"left out as malformed: {malformed.get('model', 0)} model entries, "
                     f"{malformed.get('rules', 0)} rules entries")
    return "\n".join(lines)
