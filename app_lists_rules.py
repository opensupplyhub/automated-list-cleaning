"""Lambda handler: stage 1 of the split pipeline (OSDEV-3724).

Runs the deterministic rules over the whole list, writes the rules result and
the Distributed Map items to S3 (the state payload cap is 256 KB and a
3,000-row list is twice that), and warms the prompt cache so the batches
that start together read it rather than each paying cache creation.
"""

import json
import logging
import os

import boto3

from lists import bedrock, decisions, emit, prompt, stages
from lists import config as config_module

logging.getLogger().setLevel(logging.INFO)

CONFIG = config_module.load()
BUCKET = os.environ["RESULTS_BUCKET"]
WARM_CACHE = os.getenv("WARM_CACHE", "true").lower() == "true"
# The most batches in flight. It is the rows function's reserved concurrency,
# and the state machine reads it from this stage's output (`MaxConcurrencyPath`),
# so the two cannot drift when the stack parameter changes.
ROWS_CONCURRENCY = int(os.getenv("ROWS_CONCURRENCY", "200"))

_s3 = None


def s3():
    global _s3
    if _s3 is None:
        _s3 = boto3.client("s3")
    return _s3


def key(list_id: str, execution: str, name: str) -> str:
    return f"lists/{list_id}/{execution}/{name}"


def put_json(bucket: str, obj_key: str, obj) -> None:
    s3().put_object(Bucket=bucket, Key=obj_key, ContentType="application/json",
                    Body=json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def get_json(bucket: str, obj_key: str):
    return json.loads(s3().get_object(Bucket=bucket, Key=obj_key)["Body"].read())


INBOX_PREFIX = "inbox/"


def load_rows(inp: dict) -> list[dict]:
    """`rows` inline (the OSDEV-3726 prototype's payload), or `rows_s3`
    {key} for a list too large for the 256 KB execution input.

    The key must sit under `inbox/` in the results bucket. That is the one
    place the caller is granted `s3:PutObject` (`ResultsReaderPrincipal` in
    the template) and the one place this function is granted `s3:GetObject`
    on input, so the large-list path has a route that works across accounts
    and no pointer can make this function read anything else.
    """
    if "rows" in inp:
        return inp["rows"]
    pointer = inp["rows_s3"]
    bucket, obj_key = pointer.get("bucket", BUCKET), pointer["key"]
    if bucket != BUCKET or not obj_key.startswith(INBOX_PREFIX):
        raise ValueError(
            f"rows_s3 must point under {INBOX_PREFIX!r} in the results bucket "
            f"{BUCKET!r}; got bucket {bucket!r}, key {obj_key!r}")
    return get_json(BUCKET, obj_key)


def lambda_handler(event, context):
    inp = event["input"]
    execution = event["execution"]
    list_id = str(inp["list_id"])
    # The state machine only makes sense with a judgment-pass prompt. Stopping
    # here fails the execution outright, which is loud; letting it through
    # would fail every batch and end as a quiet rules-only run.
    deployed = prompt.contract_of(CONFIG.prompt_file)
    if deployed != prompt.RULES_FIRST:
        raise prompt.PromptContractMismatch(
            f"the state machine needs a judgment-pass prompt; {CONFIG.prompt_file} is a "
            f"{deployed!r} prompt")

    rows = load_rows(inp)

    emit("rules.start", list_id=list_id, execution=execution, row_count=len(rows),
         prompt_version=CONFIG.prompt_version, batch_size=CONFIG.batch_size)

    payload, items = stages.run_rules(list_id, rows, execution, CONFIG.batch_size)
    payload["prompt_version"] = CONFIG.prompt_version

    rules_key = key(list_id, execution, "rules.json")
    batches_key = key(list_id, execution, "batches.json")
    put_json(BUCKET, rules_key, payload)
    put_json(BUCKET, batches_key, items)

    warm_usage = None
    if WARM_CACHE and len(items) > 1:
        try:
            warm_usage = bedrock.warm_cache(CONFIG, prompt.load(CONFIG.prompt_file))
        except Exception as exc:  # noqa: BLE001 - a cold cache costs money, not correctness
            emit("rules.warm_failed", list_id=list_id, error=f"{type(exc).__name__}: {exc}")

    # The rules' decisions, removals included, against the uploaded values.
    # Removed rows never reach the rows function, so this is the only stage
    # that can log them.
    logged = decisions.log(list_id, payload["records"], {r["row"]: r for r in rows},
                           CONFIG.prompt_version, source="rules")

    fp = payload["file_pass"]
    removed = sum(1 for r in payload["records"] if r.get("removed_reason"))
    emit("rules.complete", list_id=list_id, execution=execution, row_count=len(rows),
         removed=removed, exact_duplicates=len(fp["exact_duplicates"]),
         repeated_names=len(fp["repeated_names"]), header_issues=len(fp["header_issues"]),
         batches=len(items), decisions_logged=logged, warm_usage=warm_usage)

    return {"list_id": list_id, "execution": execution,
            "rules_s3": {"bucket": BUCKET, "key": rules_key},
            "batches_s3": {"bucket": BUCKET, "key": batches_key},
            "batch_count": len(items), "row_count": len(rows), "removed": removed,
            "rows_concurrency": ROWS_CONCURRENCY, "warm_usage": warm_usage}
