import pytest

from lists import handoff


def record(row, issues=(), status="unchanged", **extra):
    out = {"row": row, "status": status, "issues": list(issues)}
    out.update(extra)
    return out


def issue(code, severity, field="address", note="because"):
    return {"code": code, "severity": severity, "field": field, "note": note}


def result(records, **extra):
    out = {
        "list_id": "list-1",
        "execution": "exec-1",
        "prompt_version": "03b",
        "records": records,
        "degraded": False,
    }
    out.update(extra)
    return out


class TestBuild:
    def test_carries_the_contract_version_and_run_metadata(self):
        payload = handoff.build(result([record(2)]))

        assert payload["contract_version"] == handoff.CONTRACT_VERSION
        assert payload["list_id"] == "list-1"
        assert payload["execution"] == "exec-1"
        assert payload["prompt_version"] == "03b"
        assert payload["degraded"] is False

    def test_a_clean_row_carries_no_tags(self):
        payload = handoff.build(result([record(2)]))

        assert payload["rows"] == [
            {"row": 2, "status": "unchanged", "tags": [], "needs_review": False}
        ]

    def test_an_issue_becomes_a_tag_with_its_severity(self):
        payload = handoff.build(
            result(
                [
                    record(
                        2,
                        [issue("address_po_box", "must_fix")],
                        status="needs_your_action",
                    ),
                ]
            )
        )

        assert payload["rows"][0]["tags"] == [
            {
                "code": "address_po_box",
                "severity": "must_fix",
                "field": "address",
                "note": "because",
            }
        ]

    def test_criticality_is_not_sent(self):
        # Whether an error holds a row back is OS Hub's call against its own
        # catalog. A `critical` key here would be a second source of truth.
        payload = handoff.build(
            result(
                [
                    record(2, [issue("address_po_box", "must_fix")]),
                ]
            )
        )

        assert "critical" not in payload["rows"][0]["tags"][0]
        assert "is_critical" not in payload["rows"][0]["tags"][0]

    def test_a_row_level_issue_normalises_its_field_to_empty_string(self):
        payload = handoff.build(
            result(
                [
                    record(2, [issue("empty_row", "must_fix", field=None)]),
                ]
            )
        )

        assert payload["rows"][0]["tags"][0]["field"] == ""

    def test_a_missing_note_normalises_to_empty_string(self):
        payload = handoff.build(
            result(
                [
                    record(
                        2, [{"code": "pii", "severity": "must_fix", "field": "name"}]
                    ),
                ]
            )
        )

        assert payload["rows"][0]["tags"][0]["note"] == ""

    def test_several_issues_on_one_row_all_come_through(self):
        payload = handoff.build(
            result(
                [
                    record(
                        2,
                        [
                            issue("address_po_box", "must_fix"),
                            issue("pii", "must_fix", field="name"),
                            issue("spelling_uncertain", "internal_note", field="name"),
                        ],
                    ),
                ]
            )
        )

        assert [t["code"] for t in payload["rows"][0]["tags"]] == [
            "address_po_box",
            "pii",
            "spelling_uncertain",
        ]

    def test_rows_keep_their_order(self):
        payload = handoff.build(result([record(4), record(2), record(3)]))

        assert [r["row"] for r in payload["rows"]] == [4, 2, 3]


class TestNeedsReview:
    def test_a_row_whose_batch_failed_is_marked(self):
        # The rules verdict stands, but nothing judged the row, so "no
        # must_fix tags" does not mean the row is clean.
        payload = handoff.build(result([record(2, model_error=True)]))

        assert payload["rows"][0]["needs_review"] is True
        assert payload["rows"][0]["tags"] == []

    def test_a_judged_row_is_not_marked(self):
        payload = handoff.build(result([record(2)]))

        assert payload["rows"][0]["needs_review"] is False

    def test_a_failed_batch_row_still_carries_its_rules_tags(self):
        payload = handoff.build(
            result(
                [
                    record(2, [issue("address_po_box", "must_fix")], model_error=True),
                ]
            )
        )

        assert payload["rows"][0]["needs_review"] is True
        assert [t["code"] for t in payload["rows"][0]["tags"]] == ["address_po_box"]


class TestRemovedRows:
    def test_a_removed_row_carries_its_reason_and_no_tags(self):
        payload = handoff.build(
            result(
                [
                    record(
                        3,
                        [issue("address_po_box", "must_fix")],
                        status="removed",
                        removed_reason="duplicate",
                        duplicate_of=2,
                    ),
                ]
            )
        )

        row = payload["rows"][0]
        assert row["removed_reason"] == "duplicate"
        assert row["duplicate_of"] == 2
        # Nothing for a contributor to fix on a row that is not a row.
        assert row["tags"] == []

    def test_a_removed_row_without_a_duplicate_omits_the_key(self):
        payload = handoff.build(
            result(
                [
                    record(3, status="removed", removed_reason="blank"),
                ]
            )
        )

        assert "duplicate_of" not in payload["rows"][0]

    def test_a_kept_row_has_no_removed_keys(self):
        payload = handoff.build(result([record(2)]))

        assert "removed_reason" not in payload["rows"][0]
        assert "duplicate_of" not in payload["rows"][0]


class TestRefusals:
    def test_an_unknown_code_is_refused(self):
        with pytest.raises(handoff.HandoffError, match="unknown issue code"):
            handoff.build(
                result(
                    [
                        record(2, [issue("invented_code", "must_fix")]),
                    ]
                )
            )

    def test_an_unknown_severity_is_refused(self):
        with pytest.raises(handoff.HandoffError, match="unknown severity"):
            handoff.build(
                result(
                    [
                        record(2, [issue("address_po_box", "red")]),
                    ]
                )
            )

    def test_an_unknown_status_is_refused(self):
        with pytest.raises(handoff.HandoffError, match="unknown status"):
            handoff.build(result([record(2, status="invented")]))

    def test_a_duplicated_row_number_is_refused(self):
        with pytest.raises(handoff.HandoffError, match="more than once"):
            handoff.build(result([record(2), record(2)]))

    def test_a_result_with_no_records_is_refused(self):
        with pytest.raises(handoff.HandoffError, match="no records"):
            handoff.build({"list_id": "list-1"})

    def test_an_empty_list_is_allowed(self):
        payload = handoff.build(result([]))

        assert payload["rows"] == []


class TestDegraded:
    def test_a_degraded_run_is_flagged_on_the_payload(self):
        payload = handoff.build(result([record(2)], degraded=True))

        assert payload["degraded"] is True

    def test_degraded_defaults_to_false_when_absent(self):
        payload = handoff.build({"records": [], "list_id": "x"})

        assert payload["degraded"] is False


class TestSummary:
    def test_counts_every_category(self):
        payload = handoff.build(
            result(
                [
                    record(2),
                    record(3, [issue("address_po_box", "must_fix")]),
                    record(4, [issue("spelling_uncertain", "internal_note")]),
                    record(5, status="removed", removed_reason="duplicate"),
                    record(6, model_error=True),
                ]
            )
        )

        assert handoff.summary(payload) == {
            "total": 5,
            "flagged": 1,
            "removed": 1,
            "needs_review": 1,
        }

    def test_a_suggestion_only_row_is_not_flagged(self):
        payload = handoff.build(
            result(
                [
                    record(2, [issue("spelling_uncertain", "internal_note")]),
                ]
            )
        )

        assert handoff.summary(payload)["flagged"] == 0

    def test_a_row_with_both_severities_counts_once(self):
        payload = handoff.build(
            result(
                [
                    record(
                        2,
                        [
                            issue("address_po_box", "must_fix"),
                            issue("spelling_uncertain", "internal_note"),
                        ],
                    ),
                ]
            )
        )

        assert handoff.summary(payload)["flagged"] == 1


class TestAgainstTheRealPipeline:
    def test_the_sample_list_round_trips(self):
        # Guards against the hand-off drifting from what the pipeline
        # actually emits, which hand-written records cannot catch.
        import csv

        from lists import rules, stages

        with open("data/sample-list.csv", newline="") as handle:
            rows = [
                {"row": i, **r} for i, r in enumerate(csv.DictReader(handle), start=2)
            ]
        rules_payload, _ = stages.run_rules("list-1", rows, "exec-1", 10)
        # No model pass: every row reports as never judged, which is the
        # degraded path the contract has to express.
        merged = stages.aggregate(rules_payload, [], [], "03b")

        payload = handoff.build(merged)
        counts = handoff.summary(payload)

        assert counts["total"] == len(rules_payload["records"])
        assert counts["flagged"] >= 1
        for row in payload["rows"]:
            for tag in row["tags"]:
                assert tag["severity"] in {"must_fix", "internal_note"}
        assert all(isinstance(r["row"], int) for r in payload["rows"])

    def test_rules_only_rows_are_marked_as_never_judged(self):
        import csv

        from lists import stages

        with open("data/sample-list.csv", newline="") as handle:
            rows = [
                {"row": i, **r} for i, r in enumerate(csv.DictReader(handle), start=2)
            ]
        rules_payload, _ = stages.run_rules("list-1", rows, "exec-1", 10)
        merged = stages.aggregate(rules_payload, [], [], "03b")

        payload = handoff.build(merged)

        kept = [r for r in payload["rows"] if not r.get("removed_reason")]
        assert kept, "sample list should keep at least one row"
        assert all(r["needs_review"] for r in kept)
