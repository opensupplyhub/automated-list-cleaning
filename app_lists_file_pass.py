"""Lambda handler: file pass over a whole list (contract §3, stage 1)."""

import logging

from lists import config as config_module
from lists import emit, pipeline

logging.getLogger().setLevel(logging.INFO)

CONFIG = config_module.load()


def lambda_handler(event, context):
    list_id = event["list_id"]
    rows = event["rows"]

    emit("file_pass.start", list_id=list_id, row_count=len(rows),
         prompt_version=CONFIG.prompt_version, model_id=CONFIG.model_id,
         effort=CONFIG.effort)

    result, usage = pipeline.run_file_pass(CONFIG, rows)

    # Usage is logged as well as returned, so cost stays recoverable from
    # CloudWatch when a caller discards the response.
    emit("file_pass.complete", list_id=list_id,
         row_count=result.get("row_count"),
         exact_duplicates=len(result.get("exact_duplicates") or []),
         repeated_names=len(result.get("repeated_names") or []),
         header_issues=len(result.get("header_issues") or []),
         usage=usage)

    # Batching happens here so the fan-out downstream is a plain map over a
    # list, with no knowledge of the contract's size constraints.
    return {"list_id": list_id, "prompt_version": CONFIG.prompt_version,
            "file_pass": result, "usage": usage,
            "batches": [{"index": i, "rows": b} for i, b
                        in enumerate(pipeline.batches(rows, CONFIG.batch_size))]}
