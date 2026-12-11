"""Version 03 of the prompt and the model-only contract it runs under
(OSDEV-3724). Mock-only, no credentials."""

import re

import pytest

from lists import envelope, prompt, rules
from lists import taxonomy as T
from lists.envelope import EnvelopeError

RULE_OWNED_REASONS = rules.RULE_REASONS - envelope.MODEL_REASONS


@pytest.fixture(scope="module")
def text():
    return prompt.load("list_cleaning_03.md")


class TestPromptFile:
    def test_loads_and_stays_within_a_budget_of_02(self, text):
        # 02 was held below 01 so the split would save input tokens. 03 adds the
        # country-specific address rule and sits close to 01's length, so the
        # guard is relative to 02: no more than 25% longer.
        assert len(text) < 1.25 * len(prompt.load("list_cleaning_02.md"))

    def test_names_every_model_code_and_reason(self, text):
        for code in envelope.MODEL_CODES | envelope.MODEL_REASONS:
            assert re.search(rf"\b{code}\b", text), code

    def test_lists_rule_owned_codes_only_as_forbidden(self, text):
        # Each rule-owned reason appears exactly once: in the "never emit" line.
        forbidden_line = next(l for l in text.splitlines() if l.startswith("Codes you must never emit"))
        for reason in RULE_OWNED_REASONS:
            assert reason in forbidden_line, reason
        for code in rules.RULE_CODES - envelope.MODEL_CODES:
            assert code in forbidden_line, code

    def test_every_po_box_is_address_po_box_and_blocks(self, text):
        # Decided 2026-11-12. 01 makes a PO Box beside a street a note.
        row = next(l for l in text.splitlines() if l.startswith("address_po_box |"))
        assert "| must_fix |" in row and "whether or not a street address is also present" in row
        too_many = next(l for l in text.splitlines() if l.startswith("address_too_many |"))
        assert "A PO Box is never this code" in too_many
        assert "PO Box alongside a street address" not in text
        assert "address_po_box" in envelope.MUST_FIX_CODES

    def test_does_not_claim_to_replace_the_moderator(self, text):
        assert "replace the human moderator" not in text
        assert "not the last reviewer" in text

    def test_drops_the_backwards_mapping_notes(self, text):
        for wrong in ("Food & Beverage maps to", "Textiles maps to Textile Mills",
                      "Packaging is a product type, not a sector"):
            assert wrong not in text

    def test_appendix_a_is_the_table_the_rules_use(self, text):
        # One list in two places; if they drift, the model maps to sectors the
        # rules then flag, or the reverse.
        line = next(l for l in text.splitlines() if l.startswith("Accommodation | Aerospace"))
        assert tuple(s.strip() for s in line.split("|")) == T.SECTORS

    def test_keeps_appendix_b(self, text):
        assert "Appendix B: OS Hub facility and processing type spellings" in text
        assert "Twisting/Texturizing Facility" in text

    def test_asks_for_no_status(self, text):
        assert "Do not derive a status" in text


class TestContractSets:
    def test_model_codes_are_known_codes(self):
        assert envelope.MODEL_CODES <= envelope.KNOWN_CODES

    def test_rules_and_model_cover_the_catalog(self):
        assert rules.RULE_CODES | envelope.MODEL_CODES == envelope.KNOWN_CODES

    def test_nothing_purely_mechanical_is_in_the_models_set(self):
        for mechanical in ("whitespace", "quotes", "filler_text", "encoding", "separators",
                           "workers_format", "casing", "country_in_address", "name_in_address"):
            assert mechanical not in envelope.MODEL_REASONS

    def test_shared_reasons_are_pinned_to_one_field(self):
        # The model has `country_code` and `duplicate_token` only for the
        # residue string handling cannot decide, and only where it applies.
        assert envelope.MODEL_REASON_FIELDS["country_code"] == {"country"}
        assert envelope.MODEL_REASON_FIELDS["duplicate_token"] == {"address"}
        assert envelope.MODEL_FIELD_REASONS["name"] == {"spelling"}
        assert envelope.MODEL_FIELD_REASONS["country"] == {"country_code"}


def rec(**overrides):
    base = {"row": 2, "changes": [], "issues": []}
    base.update(overrides)
    return base


class TestModelOnlyValidation:
    def test_accepts_a_model_record(self):
        envelope.validate_row(rec(
            changes=[{"field": "sector_product_type", "value": "Apparel", "reason": "sector_mapping"}],
            issues=[{"code": "pii", "severity": "must_fix", "field": "name", "note": "x"},
                    {"code": "address_too_few", "severity": "internal_note", "field": "address", "note": "y"}],
        ), model_only=True)

    @pytest.mark.parametrize("reason", sorted(RULE_OWNED_REASONS))
    def test_rejects_rule_owned_reasons(self, reason):
        with pytest.raises(EnvelopeError, match="owned by the rules layer"):
            envelope.validate_row(rec(changes=[
                {"field": "country", "value": "GB", "reason": reason}]), model_only=True)

    def test_rejects_a_rule_owned_reason_inside_a_joined_reason(self):
        with pytest.raises(EnvelopeError, match="whitespace"):
            envelope.validate_row(rec(changes=[
                {"field": "name", "value": "Acme", "reason": "spelling+whitespace"}]), model_only=True)

    @pytest.mark.parametrize("code", sorted(rules.RULE_CODES - envelope.MODEL_CODES))
    def test_rejects_rule_owned_issue_codes(self, code):
        with pytest.raises(EnvelopeError, match="owned by the rules layer"):
            envelope.validate_row(rec(issues=[
                {"code": code, "severity": rules.severity_of(code), "field": "name"}]), model_only=True)

    @pytest.mark.parametrize("field", ["name", "address"])
    def test_accepts_a_spelling_fix_on_name_and_address(self, field):
        # Suggestion-only fields, as in 01 and the OSDEV-3726 prototype: the
        # contributor accepts or rejects the fix at upload.
        envelope.validate_row(rec(changes=[
            {"field": field, "value": "Carretera 1", "reason": "spelling"}]), model_only=True)

    @pytest.mark.parametrize("field", ["name", "address", "parent_company"])
    @pytest.mark.parametrize("reason", ["sector_mapping", "spelling+sector_mapping", "country_code"])
    def test_a_reason_on_the_wrong_field_is_set_aside(self, field, reason):
        # Not fatal to the batch: the one change is unusable, the other rows are fine.
        out = envelope.validate_row(rec(changes=[{"field": field, "value": "x", "reason": reason}]),
                                    model_only=True)
        assert out["changes"] == []
        assert "may not be used on" in out["rejected"][0]["problem"]

    def test_duplicate_token_is_for_address_only(self):
        ok = envelope.validate_row(rec(changes=[
            {"field": "address", "value": "Rochester, Kent ME3", "reason": "duplicate_token"}]),
            model_only=True)
        assert len(ok["changes"]) == 1
        for field in ("name", "parent_company"):
            out = envelope.validate_row(rec(changes=[
                {"field": field, "value": "Acme", "reason": "duplicate_token"}]), model_only=True)
            assert out["changes"] == [] and out["rejected"]

    def test_country_is_changed_only_by_country_code(self):
        ok = envelope.validate_row(rec(changes=[
            {"field": "country", "value": "BD", "reason": "country_code"}]), model_only=True)
        assert len(ok["changes"]) == 1
        out = envelope.validate_row(rec(changes=[
            {"field": "country", "value": "BD", "reason": "spelling"}]), model_only=True)
        assert out["changes"] == [] and out["rejected"]

    @pytest.mark.parametrize("change", [
        {"field": "number_of_workers", "value": "999", "reason": "spelling"},
        {"field": "tier", "value": "2", "reason": "spelling"},                       # not in the template
        {"field": "sector_product_type", "value": "Apparel", "reason": "spelling"},  # that is sector_mapping's
    ])
    def test_fields_the_model_may_not_change_by_spelling(self, change):
        out = envelope.validate_row(rec(changes=[change]), model_only=True)
        assert out["changes"] == [] and out["rejected"]

    def test_two_changes_to_one_field_are_both_set_aside(self):
        # The merge takes the model's entry as final; with two there is no
        # knowing which is, and the first used to be lost silently.
        out = envelope.validate_row(rec(changes=[
            {"field": "name", "value": "Acme Textiles", "reason": "spelling"},
            {"field": "name", "value": "Acme Garments", "reason": "spelling"},
            {"field": "sector_product_type", "value": "Apparel", "reason": "sector_mapping"}]),
            model_only=True)
        assert [c["field"] for c in out["changes"]] == ["sector_product_type"]
        assert [r["problem"] for r in out["rejected"]] == ["more than one change for this field"] * 2

    def test_the_two_tables_are_one_table(self):
        for reason, fields in envelope.MODEL_REASON_FIELDS.items():
            for field in fields:
                assert reason in envelope.MODEL_FIELD_REASONS[field]
        assert envelope.SPELLING_FIELDS == {"name", "address", "parent_company"}
        assert envelope.MODEL_FIELD_REASONS["number_of_workers"] == frozenset()

    def test_prompt_says_name_and_address_are_suggestion_only(self, text):
        assert "Name and address are suggestion-only" in text
        assert "You never change address" not in text

    @pytest.mark.parametrize("key,value", [("removed_reason", "duplicate"), ("duplicate_of", 3)])
    def test_rejects_a_removal(self, key, value):
        with pytest.raises(EnvelopeError, match="not the model's to set"):
            envelope.validate_row(rec(**{key: value}), model_only=True)

    def test_an_echoed_status_is_dropped_not_fatal(self):
        # Status is derived after the merge whatever the model says, so an
        # echo is ignorable; failing on it would cost the whole batch.
        out = envelope.validate_row(rec(status="unchanged"), model_only=True)
        assert out == {"row": 2, "changes": [], "issues": []}

    def test_status_is_not_required(self):
        envelope.validate_row({"row": 2}, model_only=True)

    def test_batch_order_is_still_enforced(self):
        with pytest.raises(EnvelopeError, match="one-to-one"):
            envelope.validate_rows_response({"mode": "rows", "rows": [rec(row=3), rec(row=2)]},
                                            [2, 3], model_only=True)

    def test_version_01_mode_is_unchanged(self):
        # The default path still requires status and accepts rule-owned codes,
        # because 01 is the gate baseline and must validate as before.
        envelope.validate_row({"row": 2, "status": "auto_corrected",
                               "changes": [{"field": "country", "value": "GB", "reason": "country_code"}],
                               "issues": [{"code": "missing_name", "severity": "must_fix"}]})


GIVEN = {"row": 2, "country": "Bangaldesh", "name": "Acme Manufactoring Ltd",
         "address": "12 High Streat, Rochester, Kent Kent ME3 8QE",
         "sector_product_type": "Appareal"}


def checked(*changes):
    return envelope.validate_row(rec(changes=list(changes)), model_only=True, given=GIVEN)


class TestSuggestionBounds:
    """The prompt's hard checks, verified against the value the model was
    given. A change that oversteps is set aside, not used and not fatal."""

    def test_a_one_word_spelling_fix_is_used(self):
        out = checked({"field": "address", "value": "12 High Street, Rochester, Kent Kent ME3 8QE",
                       "reason": "spelling"})
        assert len(out["changes"]) == 1 and "rejected" not in out

    def test_an_address_rewritten_end_to_end_is_not_a_spelling_fix(self):
        out = checked({"field": "address", "reason": "spelling",
                       "value": "A completely different address, rewritten end to end"})
        assert out["changes"] == []
        assert out["rejected"][0]["problem"] == "more than one word differs"

    def test_two_respelled_words_are_one_too_many(self):
        out = checked({"field": "name", "value": "Acne Manufacturing Ltd", "reason": "spelling"})
        assert out["changes"] == [] and out["rejected"]

    @pytest.mark.parametrize("given,value", [
        ("56 Xinganquan Road, AutomobileIndustry Park", "56 Xinganquan Road, Automobile Industry Park"),
        ("3 North Road, Shen zhen, Guangdong", "3 North Road, Shenzhen, Guangdong"),
    ])
    def test_a_word_wrongly_joined_or_split_counts_as_one(self, given, value):
        out = envelope.validate_row(rec(changes=[{"field": "address", "value": value, "reason": "spelling"}]),
                                    model_only=True, given={"row": 2, "address": given})
        assert len(out["changes"]) == 1

    def test_removing_one_copy_of_a_repeated_word(self):
        out = checked({"field": "address", "value": "12 High Streat, Rochester, Kent ME3 8QE",
                       "reason": "duplicate_token"})
        assert len(out["changes"]) == 1

    def test_duplicate_token_cannot_remove_a_word_that_is_not_repeated(self):
        out = checked({"field": "address", "value": "12 High Streat, Kent Kent ME3 8QE",
                       "reason": "duplicate_token"})
        assert out["rejected"][0]["problem"] == "the word removed is not an immediate repeat"

    def test_spelling_and_duplicate_token_together_get_one_region_each(self):
        out = checked({"field": "address", "value": "12 High Street, Rochester, Kent ME3 8QE",
                       "reason": "spelling+duplicate_token"})
        assert len(out["changes"]) == 1

    def test_a_change_that_changes_nothing_is_set_aside(self):
        out = checked({"field": "sector_product_type", "value": "Appareal", "reason": "sector_mapping"})
        assert out["changes"] == [] and "does not differ" in out["rejected"][0]["problem"]

    def test_a_country_change_must_be_a_real_iso_code(self):
        assert len(checked({"field": "country", "value": "BD", "reason": "country_code"})["changes"]) == 1
        for value in ("Bangladesh", "ZZ", "bd"):
            out = checked({"field": "country", "value": value, "reason": "country_code"})
            assert out["rejected"][0]["problem"] == "country is not an ISO 3166-1 alpha-2 code"

    @pytest.mark.parametrize("given,value,used", [
        ("Acme Holdngs Ltd", "Acme Holdings Ltd", True),              # one word
        ("X", "Anything At All Rewritten", False),                    # the review's example
        ("Acme Holdngs Ltd", "Zenith Holdings Group", False),
    ])
    def test_the_one_word_limit_covers_parent_company(self, given, value, used):
        out = envelope.validate_row(rec(changes=[{"field": "parent_company", "value": value, "reason": "spelling"}]),
                                    model_only=True, given={"row": 2, "parent_company": given})
        assert bool(out["changes"]) is used

    def test_the_batch_validator_passes_the_given_rows_through(self):
        payload = {"mode": "rows", "rows": [rec(changes=[
            {"field": "address", "reason": "spelling", "value": "Somewhere else entirely, Leeds"}])]}
        out = envelope.validate_rows_response(payload, [2], model_only=True, given_rows=[GIVEN])
        assert out[0]["changes"] == [] and out[0]["rejected"]
