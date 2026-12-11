"""Configuration for the list-moderation runtime (OSDEV-3397).

The prompt is config rather than code: `PROMPT_FILE` and `PROMPT_VERSION` select
it, and the version rides into every record for traceability.
"""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    # Keep this id bare. On the Mantle endpoint a regional inference-profile
    # prefix (`us.`, `eu.`) returns 404 — those belong to the legacy
    # bedrock-runtime path the older functions here use — so the same id works
    # in every region and moving this stack to prod needs no model change.
    model_id: str
    aws_region: str

    prompt_file: str
    prompt_version: str

    # Cornell ran at "high"; matching it keeps our output comparable to theirs.
    effort: str

    batch_size: int
    max_tokens: int

    # The SDK's default read timeout is 600 s, longer than the rows function
    # lives, so a hung request used to end as a Lambda timeout the state
    # machine did not recognise. Inside the function's own timeout it surfaces
    # as a timeout error the handler names `ModelUnavailable`.
    request_timeout: float = 200.0
    # The SDK retries twice by default. Under Step Functions the state machine
    # owns retries, with backoff and a budget, so the stack sets this to 0.
    sdk_max_retries: int = 2


def _require(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"required environment variable {name} is unset")
    return value


def load() -> Config:
    batch_size = int(os.getenv("BATCH_SIZE", "40"))
    if not 20 <= batch_size <= 40:  # contract §3
        raise RuntimeError(f"BATCH_SIZE must be between 20 and 40, got {batch_size}")

    return Config(
        model_id=os.getenv("MODEL_ID", "anthropic.claude-opus-5"),
        aws_region=os.getenv("AWS_REGION", "us-east-1"),
        prompt_file=_require("PROMPT_FILE"),
        prompt_version=_require("PROMPT_VERSION"),
        effort=os.getenv("EFFORT", "high"),
        batch_size=batch_size,
        max_tokens=int(os.getenv("MAX_TOKENS", "64000")),
        request_timeout=float(os.getenv("REQUEST_TIMEOUT_SECONDS", "200")),
        sdk_max_retries=int(os.getenv("SDK_MAX_RETRIES", "2")),
    )
