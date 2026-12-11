"""Lambda handler: stage 3 of the split pipeline (OSDEV-3724).

Reads the rules result and the Distributed Map's result manifest from S3,
merges them, and writes the aggregated result the OSDEV-3726 prototype's
`StepFunctionsRunner.fetch_result` ingests, returning its `result_s3` pointer.
Always S3: a 3,000-row result is well over the 256 KB output cap.
"""

import json
import logging
import os
import time

import boto3

from lists import decisions, emit, stages
from lists import config as config_module

logging.getLogger().setLevel(logging.INFO)

CONFIG = config_module.load()
BUCKET = os.environ["RESULTS_BUCKET"]

_s3 = None


def s3():
    global _s3
    if _s3 is None:
        _s3 = boto3.client("s3")
    return _s3


def get_json(bucket: str, obj_key: str):
    return json.loads(s3().get_object(Bucket=bucket, Key=obj_key)["Body"].read())


def put_json(bucket: str, obj_key: str, obj) -> None:
    s3().put_object(Bucket=bucket, Key=obj_key, ContentType="application/json",
                    Body=json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def _loads(value):
    """ResultWriter files carry each child's Input and Output as JSON strings."""
    return json.loads(value) if isinstance(value, str) else value


def read_map_results(map_output: dict | None) -> tuple[list[dict], list[dict]]:
    """Returns `(batch_outputs, failed_items)` from the Map's ResultWriter
    manifest. The manifest lists one file per status; SUCCEEDED entries carry
    the rows handler's output, FAILED and PENDING entries carry the item that
    was sent, which is enough to know which rows the model never judged."""
    if not map_output:
        return [], []
    details = map_output["ResultWriterDetails"]
    manifest = get_json(details["Bucket"], details["Key"])
    bucket = manifest.get("DestinationBucket", details["Bucket"])
    files = manifest.get("ResultFiles") or {}

    outputs, failed = [], []
    for entry in (files.get("SUCCEEDED") or []):
        for child in get_json(bucket, entry["Key"]):
            output = _loads(child.get("Output"))
            if isinstance(output, dict) and isinstance(output.get("records"), list):
                outputs.append(output)
                continue
            # A child that "succeeded" without records gave its rows nothing;
            # counting it as a success would make `batches.failed` disagree
            # with `model_errors`.
            failed.append(_failed_item(child, "SUCCEEDED_WITHOUT_OUTPUT"))
    for status in ("FAILED", "PENDING"):
        for entry in (files.get(status) or []):
            for child in get_json(bucket, entry["Key"]):
                failed.append(_failed_item(child, status))
    return outputs, failed


def _failed_item(child: dict, status: str) -> dict:
    """The Map item behind a failed child. A child with no readable `Input`
    is still a failed batch: leaving it out of the count is how two failures
    in four read as one in three and a degraded run reads as healthy. Which
    rows it held does not matter here; a row the model never returned is
    marked `model_error` from the rules records."""
    item = _loads(child.get("Input")) or {}
    if not isinstance(item, dict):
        item = {}
    emit("aggregate.batch_failed", status=status,
         batch=(item.get("batch") or {}).get("index"), input_known=bool(item),
         error=child.get("Error"), cause=str(child.get("Cause"))[:500])
    return item


METRIC_NAMESPACE = "AutoLists"
STATE_MACHINE = "auto-lists-cleaning"


def put_metrics(**values: int) -> None:
    """CloudWatch Embedded Metric Format: one JSON line on stdout becomes
    metrics, with no extra permission and no API call. `DegradedRuns` is what
    the stack's alarm watches; a run with every batch failed otherwise ends
    SUCCEEDED and looks healthy from Step Functions."""
    print(json.dumps({
        "_aws": {"Timestamp": int(time.time() * 1000),
                 "CloudWatchMetrics": [{
                     "Namespace": METRIC_NAMESPACE,
                     "Dimensions": [["StateMachine"]],
                     "Metrics": [{"Name": name, "Unit": "Count"} for name in values]}]},
        "StateMachine": STATE_MACHINE, **values}))


def lambda_handler(event, context):
    list_id = event["list_id"]
    execution = event["execution"]
    pointer = event["rules_s3"]
    rules_payload = get_json(pointer["bucket"], pointer["key"])

    outputs, failed = read_map_results(event.get("map"))
    extra = [event["warm_usage"]] if event.get("warm_usage") else []
    result = stages.aggregate(rules_payload, outputs, failed, CONFIG.prompt_version, extra)

    result_key = f"lists/{list_id}/{execution}/result.json"
    put_json(BUCKET, result_key, result)

    # The rules' decisions for these rows were logged by stage 1 and stand in
    # the report; this says the judgment pass did not run for them.
    decisions.log_model_errors(list_id, [r["row"] for r in result["records"] if r.get("model_error")],
                               CONFIG.prompt_version)

    emit("aggregate.complete", list_id=list_id, execution=execution,
         records=len(result["records"]), batches=result["batches"],
         model_errors=result["model_errors"], degraded=result["degraded"],
         usage=result["usage"])
    put_metrics(Runs=1, DegradedRuns=int(result["degraded"]),
                FailedBatches=result["batches"]["failed"],
                TotalBatches=result["batches"]["total"],
                ModelErrorRows=result["model_errors"])

    return {"list_id": list_id, "execution": execution,
            "result_s3": {"bucket": BUCKET, "key": result_key},
            "records": len(result["records"]), "batches": result["batches"],
            "model_errors": result["model_errors"], "degraded": result["degraded"],
            "prompt_version": CONFIG.prompt_version}
