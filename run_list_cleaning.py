"""Run the list-cleaning pipeline over a CSV locally, outside Lambda.

Same code path the deployed functions use, so a prompt or parameter change can
be evaluated here before it is deployed.
"""

import argparse
import collections
import csv
import json
import logging
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor

TEMPLATE_FIELDS = ("country", "name", "address", "sector_product_type",
                   "facility_type_processing_type", "number_of_workers",
                   "parent_company")


def read_rows(path, limit=None):
    """Read a contributor CSV into pipeline rows, numbered as in the spreadsheet."""
    out = []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for i, row in enumerate(csv.DictReader(fh), start=2):  # header is row 1
            rec = {"row": i}
            rec.update({k: (v or "") for k, v in row.items() if k})
            out.append(rec)
            if limit and len(out) >= limit:
                break
    return out


def summarise(records, usage, batch_usages=()):
    statuses = collections.Counter(r.get("status") for r in records)
    reasons = collections.Counter(c.get("reason") for r in records
                                  for c in (r.get("changes") or []))
    codes = collections.Counter(i.get("code") for r in records
                                for i in (r.get("issues") or []))
    sources = collections.Counter(x.get("source", "model") for r in records
                                  for x in (r.get("changes") or []) + (r.get("issues") or []))
    print(f"\nrecords        {len(records)}")
    print(f"statuses       {dict(statuses)}")
    print(f"corrections    {sum(reasons.values())}  {dict(reasons.most_common(8))}")
    print(f"issues         {sum(codes.values())}  {dict(codes.most_common(8))}")
    print(f"by source      {dict(sources)}")
    print(f"usage          {json.dumps(usage)}")
    if batch_usages:
        secs = sorted(u["seconds"] for u in batch_usages)
        print(f"batch seconds  min {secs[0]} / median {secs[len(secs) // 2]} / max {secs[-1]}  "
              f"over {len(secs)} batches; output tokens per batch "
              f"{sorted(u['output_tokens'] for u in batch_usages)}")
    if usage.get("cache_read_input_tokens", 0) == 0:  # None on a rules-only run
        print("WARNING: no cache reads — the system block is not being cached, "
              "so this run costs several times what it should.")


def run_rules_only(a):
    """The deterministic half on its own. Same record shape as a model run, so
    `--out` can be scored by the same tools, and `--compare` says how much of a
    saved model run the rules reproduce."""
    from lists import attribution, rules

    rows = read_rows(a.input_csv, a.limit)
    columns = [k for k in rows[0] if k != "row"] if rows else []
    started = time.time()
    result = rules.run(rows, columns)
    elapsed = time.time() - started

    print(f"{len(rows)} rows | rules only | no model call")
    fp = result.file_pass
    print(f"file pass -> {len(fp['header_issues'])} header issues, "
          f"{len(fp['exact_duplicates'])} exact dupes, "
          f"{len(fp['repeated_names'])} repeated names")
    print(f"\nwall clock {elapsed:.2f}s")
    summarise(result.records, {"seconds": round(elapsed, 2), "cache_read_input_tokens": None})

    json.dump({"file_pass": fp, "records": result.records, "rows": result.rows,
               "usage": {"seconds": round(elapsed, 2)}, "prompt_version": "rules"},
              open(a.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"\nrecords written to {a.out}")

    if a.compare:
        with open(a.compare, encoding="utf-8") as fh:
            model = json.load(fh)
        model_records = model["records"] if isinstance(model, dict) else model
        print(f"\ncompared with {a.compare} ({len(model_records)} model records)\n")
        print(attribution.format_table(attribution.compare(result.records, model_records)))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("input_csv")
    ap.add_argument("--out", default="records.json")
    ap.add_argument("--prompt-file", default="list_cleaning_01.md")
    ap.add_argument("--prompt-version",
                    help="recorded in the output; defaults to the number in the prompt "
                         "file's name and must agree with it")
    ap.add_argument("--model")
    ap.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"])
    ap.add_argument("--batch-size", type=int)
    ap.add_argument("--region")
    ap.add_argument("--limit", type=int, help="only the first N rows, for a cheap smoke test")
    ap.add_argument("--workers", type=int, default=4,
                    help="batches in flight at once; 1 to run serially")
    ap.add_argument("--verbose", action="store_true", help="log every decision")
    ap.add_argument("--rules-only", action="store_true",
                    help="run the deterministic rules layer only: no Bedrock call, "
                         "no credentials (OSDEV-3724)")
    ap.add_argument("--rules-first", action="store_true",
                    help="the split pipeline: lists.rules as stage 1 (no model file "
                         "pass), then the model sees post-rules rows with their "
                         "`rules` object under the prompt-02 contract, and the two "
                         "records are merged in code (OSDEV-3724)")
    ap.add_argument("--compare", metavar="RECORDS_JSON",
                    help="with --rules-only: a model run's records for the same "
                         "list, to report per code what share the rules reproduce")
    a = ap.parse_args()

    if a.compare and not a.rules_only:
        ap.error("--compare is only read with --rules-only; without it the comparison "
                 "would be silently skipped")

    if a.rules_only:
        run_rules_only(a)
        return

    # config.load() reads these, so they must be set before it is called.
    # The version written into the output is what attribution and metrics
    # read, so it comes from the prompt file that was actually sent unless the
    # caller says otherwise, and the two may not disagree.
    in_name = re.search(r"_(\d+)\.md$", a.prompt_file)
    if a.prompt_version is None:
        if not in_name:
            ap.error(f"cannot tell a version from {a.prompt_file!r}; pass --prompt-version")
        a.prompt_version = in_name.group(1)
    elif in_name and int(in_name.group(1)) != int(re.sub(r"\D", "", a.prompt_version) or -1):
        ap.error(f"--prompt-version {a.prompt_version} does not match {a.prompt_file}")

    os.environ["PROMPT_FILE"] = a.prompt_file
    os.environ["PROMPT_VERSION"] = a.prompt_version
    for flag, var in ((a.model, "MODEL_ID"), (a.effort, "EFFORT"),
                      (a.region, "AWS_REGION"),
                      (str(a.batch_size) if a.batch_size else None, "BATCH_SIZE")):
        if flag:
            os.environ[var] = flag

    logging.basicConfig(level=logging.INFO if a.verbose else logging.WARNING,
                        format="%(message)s", stream=sys.stdout)

    from lists import bedrock, config, pipeline

    cfg = config.load()
    rows = read_rows(a.input_csv, a.limit)
    print(f"{len(rows)} rows | {cfg.model_id} | effort={cfg.effort} | "
          f"batch={cfg.batch_size} | prompt={cfg.prompt_file} | "
          f"{'rules first' if a.rules_first else 'model file pass'}")
    from lists import prompt as prompt_module
    if a.rules_first != (prompt_module.contract_of(cfg.prompt_file) == prompt_module.RULES_FIRST):
        sys.exit("a judgment-pass prompt (02 onwards) expects --rules-first and the "
                 "full prompt 01 does not: 01 would repeat the rules' corrections, "
                 "a judgment-pass prompt would miss them")

    started = time.time()
    rules_records = None
    if a.rules_first:
        from lists import rules
        columns = [k for k in rows[0] if k != "row"] if rows else []
        result = rules.run(rows, columns)
        rules_seconds = time.time() - started
        findings = result.file_pass
        rules_records = {r["row"]: r for r in result.records}
        # Removed rows (exact duplicates) never reach the model.
        to_model = [r for r in result.rows if not rules_records[r["row"]].get("removed_reason")]
        print(f"rules {rules_seconds:.2f}s -> "
              f"{len(findings['exact_duplicates'])} exact dupes removed, "
              f"{len(findings['repeated_names'])} repeated names, "
              f"{len(to_model)} rows to the model")
        usages = []
    else:
        findings, file_pass_usage = pipeline.run_file_pass(cfg, rows)
        print(f"file pass {file_pass_usage['seconds']}s -> "
              f"{len(findings.get('exact_duplicates') or [])} exact dupes, "
              f"{len(findings.get('repeated_names') or [])} repeated names")
        to_model = rows
        usages = [file_pass_usage]

    batches = list(pipeline.batches(to_model, cfg.batch_size))
    model_started = time.time()
    model_records = []
    batch_usages = []
    failures = []

    def one(batch):
        # A failed batch (throttle, timeout, malformed reply) must not take
        # the other batches with it; its rows fall back to the rules record.
        try:
            return pipeline.run_rows_batch(cfg, batch, findings, rules_records), None
        except Exception as exc:  # noqa: BLE001 - reported, not hidden
            # Only the split has a rules record to fall back to. On the 01
            # path a swallowed failure would drop the batch's rows from the
            # output with nothing in their place, so it ends the run.
            if not a.rules_first:
                raise
            return ([], {}), f"rows {batch[0]['row']}-{batch[-1]['row']}: {type(exc).__name__}: {exc}"

    with ThreadPoolExecutor(max_workers=a.workers) as pool:
        for (batch_records, usage), error in pool.map(one, batches):
            if error:
                failures.append(error)
                continue
            model_records.extend(batch_records)
            batch_usages.append(usage)
    model_seconds = time.time() - model_started
    usages += batch_usages
    if failures:
        print(f"\n{len(failures)} of {len(batches)} batches FAILED; their rows carry the rules "
              f"record only:")
        for f in failures[:10]:
            print("  " + f[:300])

    if a.rules_first:
        by_row = {r["row"]: r for r in model_records}
        records = [pipeline.merge(rules_records[r["row"]], by_row.get(r["row"])) for r in rows]
        if failures:
            seen_by_model = set(by_row)
            for r in records:
                if r["row"] in rules_records and r["row"] not in seen_by_model \
                        and not rules_records[r["row"]].get("removed_reason"):
                    r["model_error"] = True
        payload = {"file_pass": findings, "records": records,
                   "usage": bedrock.total_usage(usages), "prompt_version": cfg.prompt_version}
    else:
        records = sorted(model_records, key=lambda r: r["row"])
        payload = records

    json.dump(payload, open(a.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    total = bedrock.total_usage(usages)
    print(f"\nwall clock {time.time() - started:.1f}s (model stage {model_seconds:.1f}s) "
          f"over {len(batches)} batches at {a.workers} worker(s)")
    summarise(records, total, batch_usages)
    print(f"\nrecords written to {a.out}")


if __name__ == "__main__":
    main()
