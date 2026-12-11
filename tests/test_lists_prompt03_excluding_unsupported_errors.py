"""Prompt 03b: 03 without the flags the review screen cannot act on (OSDEV-4002).
Mock-only, no credentials. The checks that apply to every prompt in this family
live in test_lists_prompt02.py and test_lists_prompt03.py."""

import pytest

from lists import prompt

FILE = "list_cleaning_03_excluding_unsupported_errors.md"
OFF = ("multiple_addresses", "multiple_names", "column_swap")


@pytest.fixture(scope="module")
def text():
    return prompt.load(FILE)


def test_it_is_a_judgment_pass_prompt(text):
    # The stack refuses to start on a prompt that is not one.
    assert prompt.contract_of(FILE) == prompt.RULES_FIRST


@pytest.mark.parametrize("code", OFF)
def test_the_flag_is_not_in_the_issue_table(text, code):
    assert not any(l.startswith(f"{code} |") for l in text.splitlines())


def test_each_flag_is_named_as_never_to_emit(text):
    line = next((l for l in text.splitlines() if l.startswith("Also never emit")), "")
    assert line, "the 'Also never emit' line is missing"
    for code in OFF:
        assert code in line, code
