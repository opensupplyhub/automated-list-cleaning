"""Bedrock invocation via Mantle, the Messages-API endpoint for Claude on
Bedrock, chosen over the legacy `bedrock-runtime` path that the older functions
here reach through `langchain_aws.ChatBedrock` because it exposes
`output_config.effort` and prompt caching directly.

Request parameters mirror Cornell's run defaults so output stays comparable for
the OSDEV-3396 gate.
"""

import json
import re
import time
from dataclasses import dataclass
from typing import Any

from anthropic import AnthropicBedrockMantle

from . import config as config_module


def _client(cfg: config_module.Config) -> AnthropicBedrockMantle:
    return AnthropicBedrockMantle(aws_region=cfg.aws_region, timeout=cfg.request_timeout,
                                  max_retries=cfg.sdk_max_retries)


class ModelOutputError(RuntimeError):
    """The model answered, but not with something usable: truncated, empty or
    not JSON. Distinct from a transport failure, and from a bug in our code,
    so the orchestration can decide which is worth another attempt."""


@dataclass(frozen=True)
class Reply:
    """A model reply together with what producing it cost."""

    payload: Any
    usage: dict


def invoke(cfg: config_module.Config, system_prompt: str, user_message: str) -> Reply:
    """Send one request and return the parsed reply plus its usage.

    Streams because a non-streaming request at this `max_tokens` risks an HTTP
    timeout.
    """
    client = _client(cfg)

    started = time.monotonic()
    with client.messages.stream(
        model=cfg.model_id,
        max_tokens=cfg.max_tokens,
        # The large stable prefix, reused across every batch of a list:
        # caching it is the largest cost lever this runtime has.
        system=[
            {
                "type": "text",
                "text": system_prompt,
                "cache_control": {"type": "ephemeral"},
            }
        ],
        output_config={"effort": cfg.effort},
        messages=[{"role": "user", "content": user_message}],
    ) as stream:
        message = stream.get_final_message()
    elapsed = time.monotonic() - started

    if message.stop_reason == "max_tokens":
        raise ModelOutputError(
            "model response hit max_tokens; the batch is truncated and must not "
            "be treated as complete"
        )

    text = "".join(block.text for block in message.content if block.type == "text")
    if not text.strip():
        raise ModelOutputError(f"model returned no text (stop_reason={message.stop_reason})")

    return Reply(payload=_parse_json(text), usage=usage_of(message, elapsed))


def warm_cache(cfg: config_module.Config, system_prompt: str) -> dict:
    """One tiny request that writes the system block to the prompt cache.

    A fan-out that starts every batch at once would otherwise have each batch
    pay cache creation (measured: 101 of 158 batches on a 3,176-row list).
    The request must match `invoke` in model, system block and
    `output_config`: measured against Bedrock, a warm-up sent without the
    effort setting writes an entry the rows request does not read, and one
    sent with it is read in full. The reply itself is discarded.
    """
    client = _client(cfg)
    started = time.monotonic()
    message = client.messages.create(
        model=cfg.model_id,
        max_tokens=1,
        system=[{"type": "text", "text": system_prompt,
                 "cache_control": {"type": "ephemeral"}}],
        output_config={"effort": cfg.effort},
        messages=[{"role": "user", "content": "MODE: warm\nReply with the word ok."}],
    )
    return usage_of(message, time.monotonic() - started)


# A fenced block, optionally tagged, wrapping the whole object.
_FENCED = re.compile(r"```(?:json)?\s*(\{.*\})\s*```", re.S)


def _parse_json(text: str) -> Any:
    """Parse the reply, tolerating the wrappers the model sometimes adds.

    Prompt §9 asks for a bare object and usually gets one, but not reliably, and
    being strict here turns a cosmetic wrapper into a failed list.
    """
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    fenced = _FENCED.search(text)
    if fenced:
        try:
            return json.loads(fenced.group(1))
        except json.JSONDecodeError:
            pass

    # Last resort: the outermost braces, which recovers a reply that carries a
    # sentence before or after the object.
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            pass

    # Include the start of the reply. Without it a failure here is undebuggable
    # after the fact, which is what made the first live failure hard to read.
    raise ModelOutputError(
        f"model response was not valid JSON and no JSON object could be "
        f"recovered from it; reply began: {text[:200]!r}"
    )


def usage_of(message: Any, seconds: float | None = None) -> dict:
    """Usage worth logging for cost tracking; tokens rather than dollars, since
    AWS sets the rates and they differ by model and region.

    Watch `cache_read_input_tokens`: zero across batches of one list means the
    system-block cache is missing and the run costs several times what it should.
    """
    usage = message.usage
    out = {
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cache_creation_input_tokens": getattr(usage, "cache_creation_input_tokens", 0),
        "cache_read_input_tokens": getattr(usage, "cache_read_input_tokens", 0),
    }
    if seconds is not None:
        out["seconds"] = round(seconds, 1)
    return out


def total_usage(parts: list) -> dict:
    """Sum usage dicts. `seconds` is model time, not wall clock: batches may run
    concurrently, and model time stays comparable between serial and fanned-out
    runs."""
    keys = ("input_tokens", "output_tokens", "cache_creation_input_tokens",
            "cache_read_input_tokens", "seconds")
    return {k: round(sum(p.get(k, 0) for p in parts), 1) if k == "seconds"
            else sum(p.get(k, 0) for p in parts) for k in keys}
