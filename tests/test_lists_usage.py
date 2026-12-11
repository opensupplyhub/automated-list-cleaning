"""Usage capture. Previously `invoke` dropped it and `usage_of` was dead code,
so the runtime could not report what a list cost."""

import types

import pytest

from lists import bedrock, pipeline, prompt
from lists.config import Config

CFG = Config(model_id="anthropic.claude-opus-5", aws_region="us-east-1",
             prompt_file="x.md", prompt_version="01", effort="high",
             batch_size=40, max_tokens=64000)


def fake_message(**kw):
    usage = types.SimpleNamespace(
        input_tokens=kw.get("input", 100),
        output_tokens=kw.get("output", 200),
        cache_creation_input_tokens=kw.get("cw", 0),
        cache_read_input_tokens=kw.get("cr", 50),
    )
    return types.SimpleNamespace(usage=usage)


class TestUsageOf:
    def test_reports_the_four_token_fields(self):
        u = bedrock.usage_of(fake_message())
        assert u == {"input_tokens": 100, "output_tokens": 200,
                     "cache_creation_input_tokens": 0, "cache_read_input_tokens": 50}

    def test_seconds_included_only_when_measured(self):
        assert "seconds" not in bedrock.usage_of(fake_message())
        assert bedrock.usage_of(fake_message(), 12.34)["seconds"] == 12.3

    def test_missing_cache_fields_default_to_zero(self):
        # Older SDK responses may not carry the cache attributes at all.
        msg = types.SimpleNamespace(usage=types.SimpleNamespace(
            input_tokens=1, output_tokens=2))
        u = bedrock.usage_of(msg)
        assert u["cache_creation_input_tokens"] == 0
        assert u["cache_read_input_tokens"] == 0


class TestTotalUsage:
    def test_sums_tokens_and_model_time(self):
        a = {"input_tokens": 10, "output_tokens": 20, "cache_read_input_tokens": 5,
             "cache_creation_input_tokens": 1, "seconds": 1.5}
        b = {"input_tokens": 3, "output_tokens": 4, "cache_read_input_tokens": 2,
             "cache_creation_input_tokens": 0, "seconds": 2.0}
        assert bedrock.total_usage([a, b]) == {
            "input_tokens": 13, "output_tokens": 24, "cache_creation_input_tokens": 1,
            "cache_read_input_tokens": 7, "seconds": 3.5}

    def test_empty_is_all_zero(self):
        assert bedrock.total_usage([])["output_tokens"] == 0


class TestUsageReachesTheCaller:
    """The actual regression: usage must survive the pipeline, not be dropped."""

    def _patch(self, monkeypatch, payload):
        # The prompt text is irrelevant here; what is under test is whether
        # usage survives the trip back through the pipeline.
        monkeypatch.setattr(prompt, "load", lambda *a, **k: "SYSTEM PROMPT")
        reply = bedrock.Reply(payload=payload,
                              usage={"input_tokens": 7, "output_tokens": 9,
                                     "cache_read_input_tokens": 3,
                                     "cache_creation_input_tokens": 0, "seconds": 1.1})
        monkeypatch.setattr(bedrock, "invoke", lambda *a, **k: reply)

    def test_file_pass_returns_usage(self, monkeypatch):
        self._patch(monkeypatch, {"mode": "file_pass", "row_count": 1})
        findings, usage = pipeline.run_file_pass(CFG, [{"row": 2, "name": "a",
                                                        "address": "b", "country": "GB"}])
        assert findings["mode"] == "file_pass"
        assert usage["output_tokens"] == 9 and usage["seconds"] == 1.1

    def test_rows_batch_returns_usage(self, monkeypatch):
        payload = {"mode": "rows", "row_count": 1,
                   "rows": [{"row": 2, "status": "unchanged", "changes": [], "issues": []}]}
        self._patch(monkeypatch, payload)
        records, usage = pipeline.run_rows_batch(CFG, [{"row": 2}], {})
        assert [r["row"] for r in records] == [2]
        assert usage["input_tokens"] == 7


class TestWarmCache:
    """The warm-up only helps if the rows request reads what it wrote. Measured
    against Bedrock: a warm-up without the request's `output_config` writes an
    entry the rows request does not read. So the two must send the same
    model, system block and effort."""

    def _capture(self, monkeypatch):
        calls = {}

        class Stream:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def get_final_message(self):
                msg = fake_message()
                msg.stop_reason = "end_turn"
                msg.content = [types.SimpleNamespace(type="text", text='{"mode": "rows", "rows": []}')]
                return msg

        class Messages:
            def create(self, **kw):
                calls["warm"] = kw
                return fake_message(cw=6000, cr=0)

            def stream(self, **kw):
                calls["invoke"] = kw
                return Stream()

        monkeypatch.setattr(bedrock, "_client", lambda cfg: types.SimpleNamespace(messages=Messages()))
        return calls

    def test_warm_up_matches_the_rows_request_on_everything_the_cache_keys_on(self, monkeypatch):
        calls = self._capture(monkeypatch)
        usage = bedrock.warm_cache(CFG, "SYSTEM PROMPT")
        bedrock.invoke(CFG, "SYSTEM PROMPT", "MODE: rows")
        for key in ("model", "system", "output_config"):
            assert calls["warm"][key] == calls["invoke"][key], key
        assert calls["warm"]["max_tokens"] == 1
        assert usage["cache_creation_input_tokens"] == 6000


class TestClientTimeout:
    def test_the_client_is_built_with_the_configured_timeout_and_retries(self, monkeypatch):
        # The SDK default read timeout is 600 s, longer than the rows function
        # lives; a hung request used to end as a killed Lambda.
        seen = {}
        monkeypatch.setattr(bedrock, "AnthropicBedrockMantle", lambda **kw: seen.update(kw) or object())
        import dataclasses
        bedrock._client(dataclasses.replace(CFG, request_timeout=200.0, sdk_max_retries=0))
        assert seen["timeout"] == 200.0 and seen["max_retries"] == 0

    def test_the_default_timeout_is_inside_the_rows_functions(self):
        assert CFG.request_timeout < 240
