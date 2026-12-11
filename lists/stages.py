"""The split pipeline's three stages as pure functions (OSDEV-3724).

The Lambda handlers (`app_lists_rules.py`, `app_lists_rows.py`,
`app_lists_aggregate.py`) are S3 and Step Functions plumbing around these, so
everything that decides what a contributor sees is testable without either.

Stage 1 `run_rules`:  rules over the whole list, batches of post-rules rows.
Stage 2 (rows):       `pipeline.run_rows_batch(..., model_only=True)`, one
                      batch per Distributed Map child execution.
Stage 3 `aggregate`:  merge the rules records with whatever the model returned,
                      derive status, mark rows whose batch failed.
"""

from . import bedrock, pipeline, rules

# Carried in every Map item so the rows handler knows which contract the
# batch is under without looking at the prompt file name.
CONTRACT = "rules_first"


def run_rules(list_id: str, rows: list[dict], execution: str, batch_size: int) -> tuple[dict, list[dict]]:
    """Returns `(rules_payload, map_items)`.

    `rules_payload` is what stage 3 needs back: the file pass, every rules
    record, the normalised rows and the header. `map_items` is one Distributed
    Map item per batch, self-contained, with the post-rules rows carrying
    their `rules` object and the file-pass findings narrowed to the batch.
    Removed rows (exact duplicates, blank rows) never reach the model.
    """
    columns = [k for k in rows[0] if k != "row"] if rows else []
    result = rules.run(rows, columns)
    by_row = {r["row"]: r for r in result.records}
    to_model = [r for r in result.rows if not by_row[r["row"]].get("removed_reason")]

    items = []
    for index, batch in enumerate(pipeline.batches(to_model, batch_size)):
        items.append({
            "list_id": list_id,
            "execution": execution,
            "contract": CONTRACT,
            "batch": {"index": index,
                      "rows": [pipeline.model_input(r, by_row[r["row"]]) for r in batch]},
            "file_pass": pipeline.findings_for_batch(result.file_pass, batch),
        })

    payload = {"list_id": list_id, "execution": execution, "columns": columns,
               "file_pass": result.file_pass, "records": result.records,
               "rows": result.rows}
    return payload, items


def aggregate(rules_payload: dict, batch_outputs: list[dict], failed_items: list[dict],
              prompt_version: str, extra_usage: list[dict] = ()) -> dict:
    """Stage 3. `batch_outputs` are the rows handler's return values for the
    batches that succeeded; `failed_items` are the Map items that did not,
    after retries. A row the model never judged keeps its rules record and is
    marked `model_error`, so the report degrades to the deterministic half
    rather than disappearing.
    """
    model_by_row = {}
    for out in batch_outputs:
        for rec in out.get("records") or []:
            model_by_row[rec["row"]] = rec

    records, model_errors = [], 0
    for rules_record in rules_payload["records"]:
        row = rules_record["row"]
        merged = pipeline.merge(rules_record, model_by_row.get(row))
        if row not in model_by_row and not rules_record.get("removed_reason"):
            merged["model_error"] = True
            model_errors += 1
        records.append(merged)

    usage = bedrock.total_usage([o.get("usage") or {} for o in batch_outputs]
                                + [u for u in extra_usage if u])
    total = len(batch_outputs) + len(failed_items)
    return {
        "list_id": rules_payload["list_id"],
        "execution": rules_payload.get("execution"),
        "file_pass": rules_payload["file_pass"],
        "records": records,
        "usage": usage,
        "prompt_version": prompt_version,
        "batches": {"total": total, "failed": len(failed_items)},
        "model_errors": model_errors,
        # At least half the batches never came back: not one bad batch but the
        # model being unavailable. The run still completes with the rules
        # half, and this is what the alarm watches.
        "degraded": total > 0 and len(failed_items) * 2 >= total,
    }
