"""Contract conformance tests for the list-moderation envelope (OSDEV-3397).

Mock-only, so this runs without credentials; live-model behaviour belongs in a
`*_live.py` file, per this repo's convention.
"""

import pytest

from lists import envelope
from lists.envelope import EnvelopeError


def row(**overrides):
    base = {"row": 2, "status": "unchanged", "changes": [], "issues": []}
    base.update(overrides)
    return base


class TestCatalog:
    def test_catalog_is_exactly_twenty_codes(self):
        # The executed prompt defines 20 codes. If this count moves, either the
        # prompt changed or we mis-transcribed it — both need a human look.
        assert len(envelope.KNOWN_CODES) == 20
        assert len(envelope.MUST_FIX_CODES) == 8
        assert len(envelope.INTERNAL_NOTE_CODES) == 12

    def test_must_fix_and_internal_note_do_not_overlap(self):
        assert not (envelope.MUST_FIX_CODES & envelope.INTERNAL_NOTE_CODES)

    def test_pii_is_must_fix(self):
        # PII is the go-live gate. If it ever lands in internal_note the
        # supplier never sees it, which is a privacy incident rather than a
        # data-quality defect.
        assert "pii" in envelope.MUST_FIX_CODES


class TestIssues:
    def test_accepts_a_valid_must_fix_issue(self):
        envelope.validate_row(
            row(issues=[{"code": "pii", "severity": "must_fix", "field": "name"}])
        )

    def test_rejects_unknown_code(self):
        with pytest.raises(EnvelopeError, match="unknown issue code"):
            envelope.validate_row(
                row(issues=[{"code": "invented_code", "severity": "must_fix"}])
            )

    def test_rejects_red_yellow_severities(self):
        # The contract document still says red/yellow in §4; the executed prompt
        # says must_fix/internal_note. This test pins the corrected values.
        with pytest.raises(EnvelopeError, match="unknown severity"):
            envelope.validate_row(row(issues=[{"code": "pii", "severity": "red"}]))

    def test_rejects_a_code_carrying_the_wrong_severity(self):
        with pytest.raises(EnvelopeError, match="must carry severity 'must_fix'"):
            envelope.validate_row(
                row(issues=[{"code": "pii", "severity": "internal_note"}])
            )



class TestRowRecord:
    def test_rejects_unknown_status(self):
        with pytest.raises(EnvelopeError, match="unknown status"):
            envelope.validate_row(row(status="probably_fine"))

    def test_removed_requires_a_reason(self):
        with pytest.raises(EnvelopeError, match="requires removed_reason"):
            envelope.validate_row(row(status="removed"))

    def test_removed_row_with_reason_is_accepted(self):
        envelope.validate_row(
            row(status="removed", removed_reason="duplicate", duplicate_of=282)
        )

    def test_rejects_removed_reason_on_a_kept_row(self):
        with pytest.raises(EnvelopeError, match="only valid on a removed row"):
            envelope.validate_row(row(status="unchanged", removed_reason="duplicate"))

    def test_rejects_bool_as_row_number(self):
        # bool is a subclass of int in Python; without the explicit guard,
        # `True` would pass as a row number.
        with pytest.raises(EnvelopeError, match="`row` must be an int"):
            envelope.validate_row(row(row=True))


class TestBatchOrdering:
    def test_accepts_a_matching_batch(self):
        records = [row(row=2), row(row=3), row(row=4)]
        assert envelope.validate_rows_response(records, [2, 3, 4]) == records

    def test_rejects_a_dropped_row(self):
        # The quiet failure that matters most: a missing record would otherwise
        # shift every later row and attribute decisions to the wrong facility.
        with pytest.raises(EnvelopeError, match="one-to-one in order"):
            envelope.validate_rows_response([row(row=2), row(row=4)], [2, 3, 4])

    def test_rejects_reordered_rows(self):
        with pytest.raises(EnvelopeError, match="one-to-one in order"):
            envelope.validate_rows_response(
                [row(row=3), row(row=2)], [2, 3]
            )


class TestFilePass:
    def test_accepts_the_newer_generation_shape(self):
        payload = {
            "mode": "file_pass",
            "row_count": 530,
            "header_issues": [],
            "exact_duplicates": [],
            "repeated_names": [{"rows": [112, 113]}],
        }
        assert envelope.validate_file_pass_response(payload) == payload

    def test_accepts_the_older_generation_with_possible_duplicates(self):
        payload = {
            "mode": "file_pass",
            "row_count": 1083,
            "possible_duplicates": [{"rows": [386, 968]}],
        }
        envelope.validate_file_pass_response(payload)

    def test_rejects_wrong_mode(self):
        with pytest.raises(EnvelopeError, match="mode is"):
            envelope.validate_file_pass_response({"mode": "rows", "row_count": 1})


class TestBatching:
    def test_batches_cover_every_row_exactly_once(self):
        from lists import pipeline

        rows = [{"row": i} for i in range(2, 100)]
        batched = list(pipeline.batches(rows, 40))

        assert sum(len(b) for b in batched) == len(rows)
        assert [r for b in batched for r in b] == rows

    def test_findings_are_narrowed_to_the_batch(self):
        from lists import pipeline

        file_pass = {
            "repeated_names": [{"rows": [2, 3]}, {"rows": [900, 901]}],
            "header_issues": ["columns 4 and 5 appear swapped"],
        }
        batch = [{"row": 2}, {"row": 3}]

        narrowed = pipeline.findings_for_batch(file_pass, batch)

        assert narrowed["repeated_names"] == [{"rows": [2, 3]}]
        # Header issues are list-level, so they ride along with every batch.
        assert narrowed["header_issues"] == file_pass["header_issues"]


class TestRowsEnvelope:
    """Prompt §7 wraps the records: {"mode": "rows", "row_count": N, "rows": []}.

    The first live run of this runtime failed on exactly this — the records were
    taken to be the whole payload, so a conforming reply was rejected.
    """

    def test_accepts_the_prompt_envelope(self):
        records = [row(row=2), row(row=3)]
        payload = {"mode": "rows", "row_count": 2, "rows": records}
        assert envelope.validate_rows_response(payload, [2, 3]) == records

    def test_still_accepts_a_bare_list(self):
        records = [row(row=2)]
        assert envelope.validate_rows_response(records, [2]) == records

    def test_rejects_a_wrong_mode(self):
        payload = {"mode": "file_pass", "rows": [row(row=2)]}
        with pytest.raises(EnvelopeError, match="mode is"):
            envelope.validate_rows_response(payload, [2])

    def test_rejects_an_object_without_rows(self):
        with pytest.raises(EnvelopeError, match="no 'rows' key"):
            envelope.validate_rows_response({"mode": "rows", "row_count": 1}, [2])

    def test_missing_row_count_is_tolerated(self):
        records = [row(row=2)]
        payload = {"mode": "rows", "rows": records}
        assert envelope.validate_rows_response(payload, [2]) == records


class TestChangeShapes:
    """Two prompt generations disagree on the change entry's keys: §7 emits
    {field, value, reason}, Cornell's delivered records {field, original,
    corrected, reason}.

    Requiring only the latter meant every batch failed on its first
    auto-correction.
    """

    def test_accepts_the_prompt_value_shape(self):
        change = {"field": "country", "value": "GB", "reason": "country_code"}
        envelope.validate_change(change, "where")
        assert envelope.corrected_value(change) == "GB"

    def test_accepts_the_delivered_corrected_shape(self):
        change = {
            "field": "country",
            "original": "United Kingdom",
            "corrected": "GB",
            "reason": "country_code",
        }
        envelope.validate_change(change, "where")
        assert envelope.corrected_value(change) == "GB"

    def test_rejects_a_change_with_no_corrected_value(self):
        with pytest.raises(EnvelopeError, match="no corrected value"):
            envelope.validate_change({"field": "country", "reason": "x"}, "where")

    def test_rejects_a_change_missing_reason(self):
        with pytest.raises(EnvelopeError, match="missing"):
            envelope.validate_change({"field": "name", "value": "b"}, "where")

    @pytest.mark.parametrize("field", ["lat", "lng"])
    def test_still_rejects_coordinate_changes(self, field):
        # Contract §2: coordinates are evidence, never a source — whichever
        # shape the change arrives in.
        with pytest.raises(EnvelopeError, match="coordinates are read-only"):
            envelope.validate_change(
                {"field": field, "value": "1.0", "reason": "x"}, "where"
            )

    def test_an_empty_corrected_value_is_not_treated_as_missing(self):
        # Blanking a filler field is a real correction; `value: ""` must pass.
        change = {"field": "name", "value": "", "reason": "filler_text"}
        envelope.validate_change(change, "where")
        assert envelope.corrected_value(change) == ""
