"""Joining the rules record and the model record for one row (OSDEV-3724).
The cases are the review's reproductions: each was a real wrong output."""

from lists import pipeline, rules


def rules_record(**fields):
    base = {"row": 2, "country": "GB", "name": "Acme Mills Ltd", "address": "1 Mill Road, Leeds"}
    base.update(fields)
    return rules.run([base]).records[0]


def model(changes=(), issues=()):
    return {"row": 2, "changes": list(changes), "issues": list(issues)}


def codes(record):
    return [(i["code"], i["source"]) for i in record["issues"]]


class TestRetraction:
    def test_a_country_the_model_identified_is_no_longer_flagged_unknown(self):
        rec = rules_record(country="Bangaldesh")
        assert ("unknown_country", "rules") in codes(rec)
        merged = pipeline.merge(rec, model([{"field": "country", "value": "BD", "reason": "country_code"}]))
        assert merged["status"] == "auto_corrected"
        assert codes(merged) == []
        assert merged["changes"] == [{"field": "country", "value": "BD", "reason": "country_code",
                                      "source": "model"}]
        assert merged["withdrawn"] == [{"code": "unknown_country", "field": "country",
                                        "resolved_by": "country_code"}]

    def test_the_flag_stands_when_the_model_did_not_resolve_it(self):
        merged = pipeline.merge(rules_record(country="Bangaldesh"), model())
        assert merged["status"] == "needs_your_action"
        assert "withdrawn" not in merged

    def test_a_value_that_is_not_a_country_code_does_not_withdraw_the_flag(self):
        merged = pipeline.merge(rules_record(country="Bangaldesh"),
                                model([{"field": "country", "value": "ZZ", "reason": "country_code"}]))
        assert ("unknown_country", "rules") in codes(merged)

    # RESTORE with sector_unrecognized (see rule_sector_mapping): uncomment.
    # def test_a_sector_the_model_mapped_is_no_longer_unrecognised(self):
    #     rec = rules_record(sector_product_type="Appareal")
    #     assert ("sector_unrecognized", "rules") in codes(rec)
    #     merged = pipeline.merge(rec, model([{"field": "sector_product_type", "value": "Apparel",
    #                                          "reason": "sector_mapping"}]))
    #     assert codes(merged) == []

    def test_other_must_fix_flags_are_never_withdrawn_by_a_change(self):
        rec = rules_record(address="PO Box 41, Dhaka")
        merged = pipeline.merge(rec, model([{"field": "address", "value": "PO Box 41, Dakha",
                                             "reason": "spelling"}]))
        assert ("address_po_box", "rules") in codes(merged)
        assert merged["status"] == "needs_your_action"


class TestSharedCodes:
    def test_a_flag_both_layers_raise_appears_once(self):
        rec = rules_record(address="PO Box 41, Dhaka")
        merged = pipeline.merge(rec, model(issues=[
            {"code": "address_po_box", "severity": "must_fix", "field": "address", "note": "again"}]))
        assert codes(merged) == [("address_po_box", "rules")]

    def test_a_po_box_beside_a_street_blocks_whatever_the_model_adds(self):
        # Every PO Box is the rules' address_po_box. A model note on the same
        # address (here a c/o) is a separate finding and does not soften it.
        rec = rules_record(address="P.O. Box 12, 45 Main Street, c/o Smith Audit, Dhaka")
        assert codes(rec) == [("address_po_box", "rules")]
        merged = pipeline.merge(rec, model(issues=[
            {"code": "address_too_many", "severity": "internal_note", "field": "address",
             "note": "The address is care of an auditor."}]))
        assert codes(merged) == [("address_po_box", "rules"), ("address_too_many", "model")]
        assert merged["status"] == "needs_your_action"
        assert not [c for c in merged["changes"] if c["field"] == "address"]

    def test_the_same_code_on_another_field_is_a_different_flag(self):
        rec = rules_record(address="1 Mill Road, Leeds, tel +44 113 496 0000")
        merged = pipeline.merge(rec, model(issues=[
            {"code": "pii", "severity": "must_fix", "field": "name", "note": "a person"}]))
        assert codes(merged) == [("pii", "rules"), ("pii", "model")]


class TestOneEntryPerField:
    def test_a_model_fix_on_a_rules_touched_field_is_one_entry_with_the_final_value(self):
        rec = rules_record(name="Acme Mills Ltd", country="GB",
                           address="Acme Mills Ltd, 12 High Streat, Kent, United Kingdom")
        rules_value = rec["changes"][0]["value"]
        assert rules_value == "12 High Streat, Kent"
        merged = pipeline.merge(rec, model([{"field": "address", "value": "12 High Street, Kent",
                                             "reason": "spelling"}]))
        address = [c for c in merged["changes"] if c["field"] == "address"]
        assert len(address) == 1
        assert address[0]["value"] == "12 High Street, Kent"
        assert address[0]["rules_value"] == "12 High Streat, Kent"
        assert address[0]["reason"].endswith("+spelling")
        assert address[0]["source"] == "rules+model"

    def test_fields_only_one_layer_touched_keep_their_source(self):
        rec = rules_record(country="United Kingdom")
        merged = pipeline.merge(rec, model([{"field": "name", "value": "Acme Mill Ltd", "reason": "spelling"}]))
        assert {c["field"]: c["source"] for c in merged["changes"]} == {"country": "rules", "name": "model"}

    def test_merge_does_not_mutate_the_rules_record(self):
        rec = rules_record(country="United Kingdom", address="1 Road, Leeds, UK")
        before = [dict(c) for c in rec["changes"]]
        pipeline.merge(rec, model([{"field": "address", "value": "1 Raod, Leeds", "reason": "spelling"}]))
        assert rec["changes"] == before


class TestPassThrough:
    def test_rejected_suggestions_are_kept_for_audit_not_applied(self):
        merged = pipeline.merge(rules_record(), {"row": 2, "changes": [], "issues": [],
                                                 "rejected": [{"field": "address", "problem": "x"}]})
        assert merged["rejected"] == [{"field": "address", "problem": "x"}]
        assert merged["changes"] == [] and merged["status"] == "unchanged"

    def test_no_model_record_is_the_rules_record_with_a_status(self):
        merged = pipeline.merge(rules_record(country="United Kingdom"), None)
        assert merged["status"] == "auto_corrected"
        assert all(c["source"] == "rules" for c in merged["changes"])


class TestTwoModelChangesOnOneField:
    def test_the_first_stands_and_nothing_is_attributed_to_the_rules(self):
        # The envelope sets these aside first; this is the merge not making it
        # worse if one arrives anyway.
        merged = pipeline.merge(rules_record(), model([
            {"field": "name", "value": "Acme Textiles", "reason": "spelling"},
            {"field": "name", "value": "Acme Garments", "reason": "spelling"}]))
        assert merged["changes"] == [{"field": "name", "value": "Acme Textiles", "reason": "spelling",
                                      "source": "model"}]


class TestFindingsForBatch:
    def test_an_exact_duplicate_reaches_the_batch_that_holds_the_kept_row(self):
        file_pass = {"exact_duplicates": [{"keep": 3, "remove": 2, "match": "exact"},
                                          {"keep": 40, "remove": 41, "match": "exact"}],
                     "repeated_names": [{"name": "Acme", "rows": [3, 90]}], "header_issues": []}
        narrowed = pipeline.findings_for_batch(file_pass, [{"row": 3}, {"row": 4}])
        assert narrowed["exact_duplicates"] == [{"keep": 3, "remove": 2, "match": "exact"}]
        assert narrowed["repeated_names"] == [{"name": "Acme", "rows": [3, 90]}]

    def test_the_older_file_pass_shapes_are_still_read(self):
        file_pass = {"exact_duplicates": [{"rows": [5, 6]}, {"row": 7}, {"row_numbers": [8, 9]}]}
        assert len(pipeline.findings_for_batch(file_pass, [{"row": 6}, {"row": 7}, {"row": 9}])["exact_duplicates"]) == 3
        assert pipeline.findings_for_batch(file_pass, [{"row": 50}]) == {}
