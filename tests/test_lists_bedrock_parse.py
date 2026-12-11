"""Reply parsing: the wrappers we accept around the model's JSON.

Prompt §9 asks for a bare object and usually gets one, but a live run failed on
a reply that was not JSON at character 0.
"""

import pytest

from lists.bedrock import _parse_json


def test_bare_object():
    assert _parse_json('{"a": 1}') == {"a": 1}


def test_tagged_fence():
    assert _parse_json('```json\n{"a": 1}\n```') == {"a": 1}


def test_untagged_fence():
    assert _parse_json('```\n{"a": 1}\n```') == {"a": 1}


def test_prose_before_object():
    assert _parse_json('Here is the file pass:\n{"a": 1}') == {"a": 1}


def test_prose_either_side():
    assert _parse_json('Result:\n{"a": 1}\nLet me know if you need more.') == {"a": 1}


def test_nested_braces_survive_the_last_resort_path():
    # The fallback takes the outermost braces, so a nested object must not be
    # truncated at the first closing brace.
    text = 'Note:\n{"a": {"b": 2}, "c": 3}\ndone'
    assert _parse_json(text) == {"a": {"b": 2}, "c": 3}


def test_unrecoverable_reply_raises_with_the_text():
    with pytest.raises(RuntimeError) as excinfo:
        _parse_json("I could not complete this request.")
    # The reply has to appear in the message; without it a production failure
    # here cannot be diagnosed after the fact.
    assert "I could not complete" in str(excinfo.value)
