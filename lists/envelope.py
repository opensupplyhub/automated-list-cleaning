"""Validates the model's output against the OSDEV-3395 contract — the rules are
Cornell's (§5 code catalog, §7 record shape), the enforcement is ours.

A non-conforming response is an error rather than a silent pass, because under
self-moderation no human is downstream to catch a malformed record.
"""

import difflib
import re
from typing import Any

from . import taxonomy

# Contract §5, read from the executed prompt. Exactly 20 codes.
MUST_FIX_CODES = frozenset(
    {
        "empty_row",
        "missing_name",
        "missing_address",
        "missing_country",
        "unknown_country",
        "address_po_box",
        "pii",
        "too_long",
    }
)

INTERNAL_NOTE_CODES = frozenset(
    {
        "address_too_few",
        "address_too_many",
        "multiple_addresses",
        "country_address_mismatch",
        "name_incomplete",
        "name_too_many",
        "multiple_names",
        "repeated_names",
        "non_roman_characters",
        "sector_unrecognized",
        "column_swap",
        "spelling_uncertain",
    }
)

KNOWN_CODES = MUST_FIX_CODES | INTERNAL_NOTE_CODES

# `io-contract-2026-09-28.md` §4 still says red/yellow; that is stale. The
# executed prompt uses these, and the axis is visibility, not judgment — only
# `must_fix` reaches the supplier. Correction recorded on OSDEV-3395.
SEVERITIES = frozenset({"must_fix", "internal_note"})

STATUSES = frozenset(
    {"unchanged", "auto_corrected", "needs_your_action", "removed"}
)

# Version 02 of the prompt (OSDEV-3724) hands the mechanical half to
# `lists.rules`. The model then owns five reason codes and eleven issue codes;
# everything else is rejected if the model emits it, because a duplicate of a
# rules decision would be applied twice and a contradiction silently.
MODEL_REASONS = frozenset({"spelling", "sector_mapping", "facility_type_mapping",
                           "country_code", "duplicate_token"})

# What the model may do to each template field. `country_code` and
# `duplicate_token` are the rules layer's own codes for what string handling
# can decide; the model has them only for the residue that needs knowledge:
# which country "Bangaldesh" is, and whether "Kent Kent" is concatenation or,
# like Walla Walla, a name. Name, address and parent company are
# suggestion-only, as under 01 and in the OSDEV-3726 prototype: a one-word
# `spelling` fix, and on address also one repeated word removed. Nothing is
# the model's to change in `number_of_workers`.
MODEL_FIELD_REASONS = {
    "country": frozenset({"country_code"}),
    "name": frozenset({"spelling"}),
    "address": frozenset({"spelling", "duplicate_token"}),
    "parent_company": frozenset({"spelling"}),
    "sector_product_type": frozenset({"sector_mapping"}),
    "facility_type_processing_type": frozenset({"facility_type_mapping"}),
    "number_of_workers": frozenset(),
}

# The same table read the other way: where each reason may land.
MODEL_REASON_FIELDS = {
    reason: frozenset(f for f, allowed in MODEL_FIELD_REASONS.items() if reason in allowed)
    for reason in MODEL_REASONS
}

# The fields a `spelling` fix can reach, each under the one-word limit.
SPELLING_FIELDS = MODEL_REASON_FIELDS["spelling"]

MODEL_CODES = frozenset(
    {
        "pii",
        "address_po_box",
        "address_too_few",
        "address_too_many",
        "multiple_addresses",
        "country_address_mismatch",
        "name_incomplete",
        "name_too_many",
        "multiple_names",
        "column_swap",
        "spelling_uncertain",
    }
)

# Contract §2 and the prompt's own guardrail: coordinates are evidence, never a
# source. The model must never emit a change entry for lat/lng, so a change
# touching either is a contract violation we reject rather than apply.
COORDINATE_FIELDS = frozenset({"lat", "lng"})


class EnvelopeError(ValueError):
    """Raised when a model response does not conform to the contract."""


def _require_keys(obj: Any, keys: set[str], where: str) -> None:
    if not isinstance(obj, dict):
        raise EnvelopeError(f"{where}: expected an object, got {type(obj).__name__}")
    missing = keys - obj.keys()
    if missing:
        raise EnvelopeError(f"{where}: missing {sorted(missing)}")


def validate_issue(issue: Any, where: str, allowed_codes: frozenset[str] = KNOWN_CODES) -> None:
    _require_keys(issue, {"code", "severity"}, where)

    code = issue["code"]
    severity = issue["severity"]

    if code not in KNOWN_CODES:
        raise EnvelopeError(f"{where}: unknown issue code {code!r}")
    if code not in allowed_codes:
        raise EnvelopeError(
            f"{where}: issue code {code!r} is owned by the rules layer and must not "
            "be emitted by the model"
        )
    if severity not in SEVERITIES:
        raise EnvelopeError(f"{where}: unknown severity {severity!r}")

    # The severity of a code is fixed by the catalog. A model that reports
    # `pii` as an internal_note would silently stop the supplier from ever
    # seeing it, which is exactly the failure mode that makes PII a go-live
    # gate — so disagreement with the catalog is an error, not a preference.
    expected = "must_fix" if code in MUST_FIX_CODES else "internal_note"
    if severity != expected:
        raise EnvelopeError(
            f"{where}: code {code!r} must carry severity {expected!r}, got {severity!r}"
        )


# The prompt's own §7 shape. It deliberately does not echo the original value
# ("the code that renders the files has the input"), so `original` is ours to
# supply from the input row, not the model's to report.
CHANGE_VALUE_KEYS = ("value", "corrected")


def corrected_value(change: dict) -> Any:
    """The post-correction value, under whichever key this prompt version uses."""
    for key in CHANGE_VALUE_KEYS:
        if key in change:
            return change[key]
    return None


def validate_change(
    change: Any,
    where: str,
    allowed_reasons: frozenset[str] | None = None,
) -> None:
    """The checks that fail a batch: the entry is not a change at all, it
    carries a reason the rules layer owns, or it touches coordinates. Whether
    a well-formed change is within the model's bounds is `suggestion_problem`,
    which sets the one change aside instead."""
    _require_keys(change, {"field", "reason"}, where)

    field = change["field"]
    reasons = {r for r in str(change["reason"]).split("+") if r}
    if allowed_reasons is not None:
        disallowed = reasons - allowed_reasons
        if disallowed:
            raise EnvelopeError(
                f"{where}: reason {sorted(disallowed)} is owned by the rules layer "
                "and must not be emitted by the model"
            )

    # Two prompt generations disagree here, and the runtime has to read both:
    # `list_cleaning_01.md` §7 emits {field, value, reason}, while Cornell's own
    # delivered run records use {field, original, corrected, reason}. Requiring
    # the latter's keys meant every batch failed on its first auto-correction.
    if not any(key in change for key in CHANGE_VALUE_KEYS):
        raise EnvelopeError(
            f"{where}: change has no corrected value "
            f"(expected one of {list(CHANGE_VALUE_KEYS)}, got {sorted(change)})"
        )

    if field in COORDINATE_FIELDS:
        raise EnvelopeError(
            f"{where}: change emitted for {field!r}; coordinates are read-only "
            "evidence and must never be altered (contract §2)"
        )


_PUNCT = re.compile(r"[^\w]+")


def _word(token: str) -> str:
    return _PUNCT.sub("", token).casefold()


def suggestion_problem(change: dict, given: str | None) -> str | None:
    """Why a model change must not be used, or None when it is within bounds.

    The prompt's hard checks, as code. Independent of the input: the field is
    a template field, and every reason is one the model may use on it.
    Against the value the model was given, when the caller has it: the value
    differs; a `spelling` fix changes one word (a word wrongly split or
    joined counts as one) on every field it can reach, parent company
    included; a `duplicate_token` removes one copy of an immediately repeated
    word and nothing else. A country is a real ISO code, not two capitals.
    Without these, "spelling" licenses any field rewritten end to end.
    """
    field = change["field"]
    reasons = {r for r in str(change["reason"]).split("+") if r}
    permitted = MODEL_FIELD_REASONS.get(field)
    if permitted is None:
        return "not a template field"
    if not reasons <= permitted:
        return (f"{sorted(reasons - permitted)} may not be used on {field}"
                if permitted else f"{field} is not the model's to change")

    value = corrected_value(change)
    if not isinstance(value, str):
        return "the value is not text"
    if field == "country":
        return None if value in taxonomy.ISO2 else "country is not an ISO 3166-1 alpha-2 code"
    if given is None:
        return None
    if value == given:
        return "the value does not differ from the value given"
    if field not in SPELLING_FIELDS:
        return None

    before, after = given.split(), value.split()
    regions = [op for op in difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes()
               if op[0] != "equal"]
    if not regions:
        return "only spacing differs"
    budget = {r: 1 for r in reasons & {"spelling", "duplicate_token"}}
    for _, i1, i2, j1, j2 in regions:
        removed, added = before[i1:i2], after[j1:j2]
        if not added and budget.get("duplicate_token"):
            n = len(removed)
            gone = [_word(tok) for tok in removed]
            neighbours = ([_word(tok) for tok in before[max(0, i1 - n):i1]],
                          [_word(tok) for tok in before[i2:i2 + n]])
            if gone in neighbours:
                budget["duplicate_token"] -= 1
                continue
            return "the word removed is not an immediate repeat"
        if (len(removed), len(added)) in ((1, 1), (1, 2), (2, 1)) and budget.get("spelling"):
            budget["spelling"] -= 1
            continue
        return "more than one word differs"
    return None


def validate_row(record: Any, model_only: bool = False, given: dict | None = None) -> dict:
    """Validate one row record from a `rows` batch.

    The version-01 path returns the record unchanged. `model_only` is the
    version-02 contract: the record comes from the model after the rules layer
    has run, so it carries no removal and only the model's own codes, and what
    comes back is the usable part of it. Violations that would misattribute a
    decision or assert a fact (a rule-owned code or reason, a removal, a wrong
    severity) fail the batch. An echoed `status` is dropped, since status is
    derived after the merge whatever the model says. A change that oversteps
    its bounds (`suggestion_problem`), or a second change to a field, is moved
    to `rejected` rather than used: one bad suggestion must not cost twenty
    rows their judgment pass, and must not reach a contributor either. With
    `given` (the row as sent) the bounds are checked against the value the
    model was given.
    """
    _require_keys(record, {"row"} if model_only else {"row", "status"}, "row record")

    row = record["row"]
    if not isinstance(row, int) or isinstance(row, bool):
        raise EnvelopeError(f"row record: `row` must be an int, got {row!r}")

    if model_only:
        for key in ("removed_reason", "duplicate_of"):
            if record.get(key) is not None:
                raise EnvelopeError(
                    f"row {row}: {key!r} is not the model's to set under the "
                    "version-02 contract; removals are the rules layer's"
                )
        raw = list(record.get("changes") or [])
        for i, change in enumerate(raw):
            validate_change(change, f"row {row} changes[{i}]", allowed_reasons=MODEL_REASONS)
        # The merge keeps one entry per field and takes the model's value as
        # final. Two entries for one field leave no way to know which is, so
        # neither is used.
        seen = [c["field"] for c in raw]
        changes, rejected = [], []
        for change in raw:
            if seen.count(change["field"]) > 1:
                problem = "more than one change for this field"
            else:
                problem = suggestion_problem(
                    change, None if given is None else str(given.get(change["field"], "")))
            if problem:
                rejected.append({**change, "problem": problem})
            else:
                changes.append(change)
        issues = list(record.get("issues") or [])
        for i, issue in enumerate(issues):
            validate_issue(issue, f"row {row} issues[{i}]", allowed_codes=MODEL_CODES)
        out = {"row": row, "changes": changes, "issues": issues}
        if rejected:
            out["rejected"] = rejected
        return out

    status = record["status"]
    if status not in STATUSES:
        raise EnvelopeError(f"row {row}: unknown status {status!r}")

    for i, change in enumerate(record.get("changes") or []):
        validate_change(change, f"row {row} changes[{i}]")

    for i, issue in enumerate(record.get("issues") or []):
        validate_issue(issue, f"row {row} issues[{i}]")

    if status == "removed":
        if not record.get("removed_reason"):
            raise EnvelopeError(f"row {row}: status 'removed' requires removed_reason")
    else:
        # `removed_reason` / `duplicate_of` are removed-rows-only per §4.
        for key in ("removed_reason", "duplicate_of"):
            if record.get(key) is not None:
                raise EnvelopeError(
                    f"row {row}: {key!r} is only valid on a removed row, "
                    f"but status is {status!r}"
                )

    return record


def _unwrap_rows(payload: Any) -> Any:
    """Return the records list from a `rows` reply, envelope or bare list."""
    if not isinstance(payload, dict):
        return payload

    mode = payload.get("mode")
    if mode is not None and mode != "rows":
        raise EnvelopeError(f"rows response: mode is {mode!r}")

    if "rows" not in payload:
        raise EnvelopeError(
            "rows response: object has no 'rows' key "
            f"(keys: {sorted(payload)})"
        )

    return payload["rows"]


def validate_rows_response(
    payload: Any,
    expected_rows: list[int],
    model_only: bool = False,
    given_rows: list[dict] | None = None,
) -> list[dict]:
    """Validate a whole `rows` batch: one record per input row, in order, per
    contract §4. `given_rows` are the rows as sent, which lets the model-only
    contract check each change against the value the model was given.

    Order matters because a dropped or reordered row would attribute decisions
    to the wrong facility, which is the hardest failure to notice downstream.
    """
    records = _unwrap_rows(payload)
    if not isinstance(records, list):
        raise EnvelopeError(f"expected a list of records, got {type(records).__name__}")

    got_rows = [r.get("row") if isinstance(r, dict) else None for r in records]
    if got_rows != expected_rows:
        raise EnvelopeError(
            f"records do not match the batch one-to-one in order: "
            f"sent {expected_rows}, got {got_rows}"
        )

    given = {r["row"]: r for r in given_rows} if given_rows is not None else {}
    return [validate_row(r, model_only=model_only, given=given.get(r["row"]))
            for r in records]


def validate_file_pass_response(payload: Any) -> dict:
    """Validate the `file_pass` envelope (contract §4, second shape).

    `possible_duplicates` appears only in the older prompt generation, so it is
    accepted when present but not required.
    """
    _require_keys(payload, {"mode", "row_count"}, "file_pass response")

    if payload["mode"] != "file_pass":
        raise EnvelopeError(f"file_pass response: mode is {payload['mode']!r}")

    return payload
