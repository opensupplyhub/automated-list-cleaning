"""Lambda handler: one batch of rows (contract §3, stage 2).

Its per-decision logging is what OSDEV-3398 and OSDEV-3399 consume, including
the auto-corrections the prompt marks internal.
"""

import logging

from lists import config as config_module
from lists import decisions, emit, envelope, pipeline, prompt, stages

logging.getLogger().setLevel(logging.INFO)

CONFIG = config_module.load()


class ModelUnavailable(Exception):
    """Bedrock throttled, timed out or failed: worth retrying with backoff."""


class ContractViolation(Exception):
    """The model answered outside the contract (malformed, truncated, or a
    record the envelope rejects). The model is not deterministic, so one more
    attempt is worth its cost; more than one is not."""


def classify(exc: Exception) -> Exception:
    """Map a failure to the error name the state machine retries on. Anything
    else (a config error, a bug) keeps its own name and is not retried: it
    would fail identically at full model cost."""
    from lists import bedrock

    if isinstance(exc, (envelope.EnvelopeError, bedrock.ModelOutputError)):
        return ContractViolation(f"{type(exc).__name__}: {exc}")
    try:
        import anthropic
    except ImportError:  # pragma: no cover - the image always has the SDK
        return exc
    if isinstance(exc, anthropic.APIConnectionError):   # includes timeouts
        return ModelUnavailable(f"{type(exc).__name__}: {exc}")
    if isinstance(exc, anthropic.APIStatusError) and (
            exc.status_code in (408, 409, 429) or exc.status_code >= 500):
        return ModelUnavailable(f"{type(exc).__name__} {exc.status_code}: {exc}")
    return exc


def lambda_handler(event, context):
    list_id = event["list_id"]
    batch_index = event["batch"]["index"]
    batch_rows = event["batch"]["rows"]

    # A Map item from `stages.run_rules` carries post-rules rows with their
    # `rules` object and is validated under the model-only contract (prompt
    # 02). Without the marker this is the version-01 path, unchanged.
    model_only = event.get("contract") == stages.CONTRACT

    # The event says which contract its rows are in; the function was deployed
    # with one prompt. If they disagree every batch would fail validation and
    # the run would quietly degrade to rules-only, so say so instead. Not one
    # of the names the state machine retries.
    wanted = prompt.RULES_FIRST if model_only else prompt.FULL
    deployed = prompt.contract_of(CONFIG.prompt_file)
    if wanted != deployed:
        emit("rows.failed", list_id=list_id, batch=batch_index, error="PromptContractMismatch",
             detail=f"event is {wanted}, {CONFIG.prompt_file} is {deployed}")
        raise prompt.PromptContractMismatch(
            f"this batch is in the {wanted!r} contract but the function is deployed with "
            f"{CONFIG.prompt_file}, a {deployed!r} prompt")

    emit("rows.start", list_id=list_id, batch=batch_index,
         row_count=len(batch_rows), prompt_version=CONFIG.prompt_version,
         contract=wanted)

    try:
        records, usage = pipeline.run_rows_batch(CONFIG, batch_rows, event["file_pass"],
                                                 model_only=model_only)
    except Exception as exc:  # noqa: BLE001 - re-raised under a name the ASL knows
        named = classify(exc)
        emit("rows.failed", list_id=list_id, batch=batch_index,
             error=type(named).__name__, detail=str(named)[:500])
        if named is exc:
            raise
        raise named from exc
    decisions.log(list_id, records, {row["row"]: row for row in batch_rows},
                  CONFIG.prompt_version, source="model", batch=batch_index)

    emit("rows.complete", list_id=list_id, batch=batch_index,
         records=len(records), usage=usage)

    # Per-batch usage; a fan-out sums these with `bedrock.total_usage`.
    return {"list_id": list_id, "batch": batch_index,
            "prompt_version": CONFIG.prompt_version,
            "records": records, "usage": usage}
