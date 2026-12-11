"""The three Lambda handlers of the split pipeline, against an in-memory S3
and a stubbed model (OSDEV-3724). Config is read at import, so the
environment is set before the handlers are imported."""

import io
import json
import os

import pytest

# Assigned, not defaulted: the assertions below name these values, so the
# suite must not depend on what the shell that runs it happens to export.
os.environ["PROMPT_FILE"] = "list_cleaning_03.md"
os.environ["PROMPT_VERSION"] = "03"
os.environ["RESULTS_BUCKET"] = "results-bucket"
os.environ["WARM_CACHE"] = "false"
os.environ.pop("PROMPT_CONTRACT", None)     # an override here would decide the contract tests
os.environ.pop("ROWS_CONCURRENCY", None)

import dataclasses  # noqa: E402

import app_lists_aggregate  # noqa: E402
import app_lists_rows  # noqa: E402
import app_lists_rules  # noqa: E402
from lists import pipeline, prompt, stages  # noqa: E402


def events(caplog):
    """The structured events a handler emitted, as dicts."""
    out = []
    for record in caplog.records:
        try:
            out.append(json.loads(record.getMessage()))
        except ValueError:
            pass
    return out


class FakeS3:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, **_):
        self.objects[(Bucket, Key)] = Body

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}

    def json(self, bucket, key):
        return json.loads(self.objects[(bucket, key)])


@pytest.fixture
def s3(monkeypatch):
    fake = FakeS3()
    monkeypatch.setattr(app_lists_rules, "s3", lambda: fake)
    monkeypatch.setattr(app_lists_aggregate, "s3", lambda: fake)
    return fake


ROWS = [{"row": 2, "country": "Viet Nam", "name": "Acme", "address": "1 Road, Hanoi"},
        {"row": 3, "country": "Bangladesh", "name": "ABC", "address": "PO Box 41, Dhaka"}]


class TestRulesHandler:
    def test_writes_rules_and_items_and_returns_pointers(self, s3):
        out = app_lists_rules.lambda_handler(
            {"input": {"list_id": 1234, "rows": ROWS}, "execution": "exec-1"}, None)
        assert out["rules_s3"] == {"bucket": "results-bucket", "key": "lists/1234/exec-1/rules.json"}
        assert out["batches_s3"]["key"] == "lists/1234/exec-1/batches.json"
        assert out["batch_count"] == 1 and out["row_count"] == 2 and out["removed"] == 0
        rules = s3.json("results-bucket", out["rules_s3"]["key"])
        assert rules["prompt_version"] == "03"
        items = s3.json("results-bucket", out["batches_s3"]["key"])
        assert items[0]["contract"] == stages.CONTRACT
        assert items[0]["batch"]["rows"][0]["country"] == "VN"

    def test_reads_rows_from_the_inbox_when_pointed_there(self, s3):
        s3.put_object(Bucket="results-bucket", Key="inbox/1234/rows.json", Body=json.dumps(ROWS).encode())
        out = app_lists_rules.lambda_handler(
            {"input": {"list_id": "1", "rows_s3": {"key": "inbox/1234/rows.json"}}, "execution": "e"}, None)
        assert out["row_count"] == 2

    @pytest.mark.parametrize("pointer", [
        {"key": "lists/1/e/result.json"},                        # not the inbox
        {"bucket": "someone-elses-bucket", "key": "inbox/rows.json"},
    ])
    def test_a_pointer_outside_the_inbox_is_refused(self, s3, pointer):
        with pytest.raises(ValueError, match="rows_s3 must point under 'inbox/'"):
            app_lists_rules.lambda_handler(
                {"input": {"list_id": "1", "rows_s3": pointer}, "execution": "e"}, None)


class TestRowsHandler:
    def test_rules_first_item_runs_model_only(self, monkeypatch):
        seen = {}

        def fake_run(cfg, batch, file_pass, rules_records=None, model_only=False):
            seen.update(batch=batch, model_only=model_only)
            return [{"row": r["row"], "changes": [], "issues": []} for r in batch], {"output_tokens": 1}

        monkeypatch.setattr(pipeline, "run_rows_batch", fake_run)
        _, items = stages.run_rules("1", ROWS, "e", 20)
        out = app_lists_rows.lambda_handler(items[0], None)
        assert seen["model_only"] is True
        assert "rules" in seen["batch"][1]
        assert [r["row"] for r in out["records"]] == [2, 3]
        assert out["batch"] == 0 and out["usage"] == {"output_tokens": 1}

    def test_a_contract_violation_is_raised_under_its_own_name(self, monkeypatch):
        from lists.envelope import EnvelopeError

        def fake_run(*a, **k):
            raise EnvelopeError("row 2: reason ['whitespace'] is owned by the rules layer")

        monkeypatch.setattr(pipeline, "run_rows_batch", fake_run)
        _, items = stages.run_rules("1", ROWS, "e", 20)
        with pytest.raises(app_lists_rows.ContractViolation, match="EnvelopeError"):
            app_lists_rows.lambda_handler(items[0], None)

    def test_a_truncated_reply_is_a_contract_violation(self):
        from lists import bedrock
        named = app_lists_rows.classify(bedrock.ModelOutputError("hit max_tokens"))
        assert isinstance(named, app_lists_rows.ContractViolation)

    @pytest.mark.parametrize("status,unavailable", [(429, True), (503, True), (529, True),
                                                    (400, False), (403, False), (404, False)])
    def test_throttles_and_server_errors_are_model_unavailable(self, status, unavailable):
        import anthropic
        # Built without a transport response: only the class and the status
        # code decide the classification.
        exc = anthropic.APIStatusError.__new__(anthropic.APIStatusError)
        exc.status_code = status
        named = app_lists_rows.classify(exc)
        assert isinstance(named, app_lists_rows.ModelUnavailable) is unavailable
        if not unavailable:
            assert named is exc          # a config error keeps its name and is not retried

    def test_a_bug_keeps_its_own_name(self, monkeypatch):
        def fake_run(*a, **k):
            raise KeyError("rules")

        monkeypatch.setattr(pipeline, "run_rows_batch", fake_run)
        _, items = stages.run_rules("1", ROWS, "e", 20)
        with pytest.raises(KeyError):
            app_lists_rows.lambda_handler(items[0], None)

    def test_version_01_event_runs_on_a_function_deployed_with_the_full_prompt(self, monkeypatch):
        seen = {}

        def fake_run(cfg, batch, file_pass, rules_records=None, model_only=False):
            seen["model_only"] = model_only
            return [{"row": 2, "status": "unchanged", "changes": [], "issues": []}], {}

        monkeypatch.setattr(pipeline, "run_rows_batch", fake_run)
        monkeypatch.setattr(app_lists_rows, "CONFIG",
                            dataclasses.replace(app_lists_rows.CONFIG, prompt_file="list_cleaning_01.md"))
        app_lists_rows.lambda_handler(
            {"list_id": "1", "batch": {"index": 0, "rows": ROWS[:1]}, "file_pass": {}}, None)
        assert seen["model_only"] is False

    def test_a_rules_first_batch_is_refused_by_a_function_deployed_with_01(self, monkeypatch):
        # With 01 deployed every batch would fail validation, retry, and the
        # run would degrade to rules-only. The handler says what is wrong.
        called = []
        monkeypatch.setattr(pipeline, "run_rows_batch", lambda *a, **k: called.append(1))
        monkeypatch.setattr(app_lists_rows, "CONFIG",
                            dataclasses.replace(app_lists_rows.CONFIG, prompt_file="list_cleaning_01.md"))
        _, items = stages.run_rules("1", ROWS, "e", 20)
        with pytest.raises(prompt.PromptContractMismatch, match="list_cleaning_01.md"):
            app_lists_rows.lambda_handler(items[0], None)
        assert called == []                                  # no model call was made

    def test_a_01_event_is_refused_by_a_function_deployed_with_03(self, monkeypatch):
        monkeypatch.setattr(pipeline, "run_rows_batch", lambda *a, **k: pytest.fail("called"))
        with pytest.raises(prompt.PromptContractMismatch):
            app_lists_rows.lambda_handler(
                {"list_id": "1", "batch": {"index": 0, "rows": ROWS[:1]}, "file_pass": {}}, None)

    def test_the_mismatch_is_not_one_of_the_retried_names(self):
        assert not issubclass(prompt.PromptContractMismatch,
                              (app_lists_rows.ModelUnavailable, app_lists_rows.ContractViolation))

    def test_model_decisions_are_logged_with_their_source(self, monkeypatch, caplog):
        def fake_run(cfg, batch, file_pass, rules_records=None, model_only=False):
            return [{"row": 2, "changes": [{"field": "name", "value": "Acme Ltd", "reason": "spelling"}],
                     "issues": [], "rejected": [{"field": "address", "reason": "spelling", "problem": "x"}]},
                    {"row": 3, "changes": [], "issues": [
                        {"code": "address_too_few", "severity": "internal_note", "field": "address", "note": "n"}]}], {}

        monkeypatch.setattr(pipeline, "run_rows_batch", fake_run)
        _, items = stages.run_rules("1", ROWS, "e", 20)
        with caplog.at_level("INFO", logger="lists"):
            app_lists_rows.lambda_handler(items[0], None)
        logged = [e for e in events(caplog) if e["event"].startswith("decision.")]
        assert {e["event"] for e in logged} == {"decision.auto_correction", "decision.issue", "decision.rejected"}
        assert all(e["source"] == "model" and e["batch"] == 0 for e in logged)
        fix = next(e for e in logged if e["event"] == "decision.auto_correction")
        assert fix["original"] == "Acme" and fix["corrected"] == "Acme Ltd"


class TestRulesHandlerGuardsAndLog:
    def test_stage_1_refuses_to_start_with_the_full_prompt(self, s3, monkeypatch):
        # Loud: this fails the execution, where letting it through would fail
        # every batch and end as a quiet rules-only run.
        monkeypatch.setattr(app_lists_rules, "CONFIG",
                            dataclasses.replace(app_lists_rules.CONFIG, prompt_file="list_cleaning_01.md"))
        with pytest.raises(prompt.PromptContractMismatch, match="judgment-pass prompt"):
            app_lists_rules.lambda_handler({"input": {"list_id": "1", "rows": ROWS}, "execution": "e"}, None)
        assert s3.objects == {}

    def test_stage_1_logs_the_rules_decisions_and_every_removal(self, s3, caplog):
        rows = ROWS + [{"row": 4, "country": "Bangladesh", "name": "ABC", "address": "PO Box 41, Dhaka"},   # dupe of 3
                       {"row": 5, "country": "", "name": "", "address": ""}]                                 # blank
        with caplog.at_level("INFO", logger="lists"):
            app_lists_rules.lambda_handler({"input": {"list_id": "1234", "rows": rows}, "execution": "e"}, None)
        logged = [e for e in events(caplog) if e["event"].startswith("decision.")]
        removals = {e["row"]: e for e in logged if e["event"] == "decision.removal"}
        assert set(removals) == {4, 5}
        assert removals[4]["removed_reason"] == "duplicate" and removals[4]["duplicate_of"] == 3
        assert removals[5]["removed_reason"] == "empty"
        assert all(e["source"] == "rules" for e in logged)
        country = next(e for e in logged if e["event"] == "decision.auto_correction" and e["row"] == 2)
        assert country["original"] == "Viet Nam" and country["corrected"] == "VN"   # the uploaded value
        assert any(e["event"] == "decision.issue" and e["code"] == "address_po_box" for e in logged)

    def test_stage_1_reports_the_concurrency_the_map_reads(self, s3):
        out = app_lists_rules.lambda_handler({"input": {"list_id": "1", "rows": ROWS}, "execution": "e"}, None)
        assert out["rows_concurrency"] == app_lists_rules.ROWS_CONCURRENCY == 200


def write_manifest(s3, bucket, prefix, succeeded, failed=()):
    files = {"SUCCEEDED": [], "FAILED": [], "PENDING": []}
    if succeeded:
        key = f"{prefix}/SUCCEEDED_0.json"
        s3.put_object(Bucket=bucket, Key=key, Body=json.dumps(
            [{"Status": "SUCCEEDED", "Input": json.dumps(i), "Output": json.dumps(o)}
             for i, o in succeeded]).encode())
        files["SUCCEEDED"].append({"Key": key, "Size": 1})
    if failed:
        key = f"{prefix}/FAILED_0.json"
        s3.put_object(Bucket=bucket, Key=key, Body=json.dumps(
            [{"Status": "FAILED", "Input": json.dumps(i), "Error": "States.TaskFailed",
              "Cause": "boom"} for i in failed]).encode())
        files["FAILED"].append({"Key": key, "Size": 1})
    manifest_key = f"{prefix}/manifest.json"
    s3.put_object(Bucket=bucket, Key=manifest_key, Body=json.dumps(
        {"DestinationBucket": bucket, "MapRunArn": "arn", "ResultFiles": files}).encode())
    return {"MapRunArn": "arn", "ResultWriterDetails": {"Bucket": bucket, "Key": manifest_key}}


class TestAggregateHandler:
    def test_end_to_end_through_s3(self, s3):
        stage1 = app_lists_rules.lambda_handler(
            {"input": {"list_id": "1234", "rows": ROWS}, "execution": "exec-1"}, None)
        items = s3.json("results-bucket", stage1["batches_s3"]["key"])
        output = {"list_id": "1234", "batch": 0, "prompt_version": "03",
                  "records": [{"row": 2, "changes": [], "issues": []},
                              {"row": 3, "changes": [], "issues": [
                                  {"code": "address_too_few", "severity": "internal_note",
                                   "field": "address", "note": "x"}]}],
                  "usage": {"input_tokens": 1, "output_tokens": 2,
                            "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "seconds": 1}}
        stage1["map"] = write_manifest(s3, "results-bucket", "lists/1234/exec-1/map/run",
                                       [(items[0], output)])
        out = app_lists_aggregate.lambda_handler(stage1, None)
        assert out["result_s3"] == {"bucket": "results-bucket", "key": "lists/1234/exec-1/result.json"}
        assert out["batches"] == {"total": 1, "failed": 0} and out["model_errors"] == 0
        result = s3.json("results-bucket", out["result_s3"]["key"])
        rec3 = next(r for r in result["records"] if r["row"] == 3)
        assert {i["code"] for i in rec3["issues"]} == {"address_po_box", "address_too_few"}
        assert rec3["status"] == "needs_your_action"
        assert result["usage"]["output_tokens"] == 2

    def test_failed_batches_are_marked_not_fatal(self, s3):
        stage1 = app_lists_rules.lambda_handler(
            {"input": {"list_id": "1234", "rows": ROWS}, "execution": "exec-2"}, None)
        items = s3.json("results-bucket", stage1["batches_s3"]["key"])
        stage1["map"] = write_manifest(s3, "results-bucket", "lists/1234/exec-2/map/run",
                                       [], failed=[items[0]])
        out = app_lists_aggregate.lambda_handler(stage1, None)
        assert out["batches"] == {"total": 1, "failed": 1} and out["model_errors"] == 2
        assert out["degraded"] is True
        result = s3.json("results-bucket", out["result_s3"]["key"])
        assert all(r["model_error"] for r in result["records"])
        assert all(r["status"] in {"auto_corrected", "needs_your_action"} for r in result["records"])

    def test_a_succeeded_child_without_records_counts_as_failed(self, s3):
        stage1 = app_lists_rules.lambda_handler(
            {"input": {"list_id": "1234", "rows": ROWS}, "execution": "exec-3"}, None)
        items = s3.json("results-bucket", stage1["batches_s3"]["key"])
        stage1["map"] = write_manifest(s3, "results-bucket", "lists/1234/exec-3/map/run",
                                       [(items[0], None)])
        out = app_lists_aggregate.lambda_handler(stage1, None)
        # The two numbers the OS Hub side is told to surface must agree.
        assert out["batches"] == {"total": 1, "failed": 1}
        assert out["model_errors"] == 2

    def test_publishes_the_metrics_the_alarm_watches(self, s3, capsys):
        stage1 = app_lists_rules.lambda_handler(
            {"input": {"list_id": "1234", "rows": ROWS}, "execution": "exec-4"}, None)
        items = s3.json("results-bucket", stage1["batches_s3"]["key"])
        stage1["map"] = write_manifest(s3, "results-bucket", "lists/1234/exec-4/map/run",
                                       [], failed=[items[0]])
        app_lists_aggregate.lambda_handler(stage1, None)
        line = next(l for l in capsys.readouterr().out.splitlines() if '"_aws"' in l)
        metrics = json.loads(line)
        assert metrics["DegradedRuns"] == 1 and metrics["FailedBatches"] == 1
        assert metrics["StateMachine"] == "auto-lists-cleaning"
        declared = {m["Name"] for m in metrics["_aws"]["CloudWatchMetrics"][0]["Metrics"]}
        assert {"Runs", "DegradedRuns", "FailedBatches", "TotalBatches", "ModelErrorRows"} == declared
        assert metrics["_aws"]["CloudWatchMetrics"][0]["Namespace"] == "AutoLists"

    def test_a_failed_child_with_no_input_is_still_a_failed_batch(self, s3, monkeypatch):
        # Four batches, two failed, one of those with no Input: that is 2 of 4
        # and a degraded run, not 1 of 3 and a healthy one.
        monkeypatch.setattr(app_lists_rules, "CONFIG",
                            dataclasses.replace(app_lists_rules.CONFIG, batch_size=2))
        rows = [{"row": n, "country": "GB", "name": f"Mill {n}", "address": f"{n} Road, Leeds"} for n in range(2, 10)]
        stage1 = app_lists_rules.lambda_handler({"input": {"list_id": "7", "rows": rows}, "execution": "x"}, None)
        items = s3.json("results-bucket", stage1["batches_s3"]["key"])
        ok = lambda item: (item, {"records": [{"row": r["row"], "changes": [], "issues": []}
                                              for r in item["batch"]["rows"]], "usage": {}})
        prefix = "lists/7/x/map/run"
        s3.put_object(Bucket="results-bucket", Key=f"{prefix}/SUCCEEDED_0.json", Body=json.dumps(
            [{"Input": json.dumps(i), "Output": json.dumps(o)} for i, o in (ok(items[0]), ok(items[1]))]).encode())
        s3.put_object(Bucket="results-bucket", Key=f"{prefix}/FAILED_0.json", Body=json.dumps(
            [{"Input": json.dumps(items[2]), "Error": "ModelUnavailable"}, {"Error": "States.Runtime"}]).encode())
        s3.put_object(Bucket="results-bucket", Key=f"{prefix}/manifest.json", Body=json.dumps(
            {"DestinationBucket": "results-bucket", "ResultFiles": {
                "SUCCEEDED": [{"Key": f"{prefix}/SUCCEEDED_0.json"}],
                "FAILED": [{"Key": f"{prefix}/FAILED_0.json"}], "PENDING": []}}).encode())
        stage1["map"] = {"ResultWriterDetails": {"Bucket": "results-bucket", "Key": f"{prefix}/manifest.json"}}
        out = app_lists_aggregate.lambda_handler(stage1, None)
        assert out["batches"] == {"total": 4, "failed": 2}
        assert out["degraded"] is True
        assert out["model_errors"] == 4                      # the rows of the two failed batches

    def test_rows_the_model_never_judged_are_logged(self, s3, caplog):
        stage1 = app_lists_rules.lambda_handler(
            {"input": {"list_id": "1234", "rows": ROWS}, "execution": "exec-5"}, None)
        items = s3.json("results-bucket", stage1["batches_s3"]["key"])
        stage1["map"] = write_manifest(s3, "results-bucket", "lists/1234/exec-5/map/run", [], failed=[items[0]])
        with caplog.at_level("INFO", logger="lists"):
            app_lists_aggregate.lambda_handler(stage1, None)
        errors = [e for e in events(caplog) if e["event"] == "decision.model_error"]
        assert {e["row"] for e in errors} == {2, 3}

    def test_no_map_output_means_rules_only(self, s3):
        stage1 = app_lists_rules.lambda_handler(
            {"input": {"list_id": "1", "rows": [{"row": 2, "country": "", "name": "", "address": ""}]},
             "execution": "e"}, None)
        assert stage1["batch_count"] == 0
        out = app_lists_aggregate.lambda_handler(stage1, None)
        result = s3.json("results-bucket", out["result_s3"]["key"])
        assert result["records"][0]["status"] == "removed"
        assert out["batches"] == {"total": 0, "failed": 0}
