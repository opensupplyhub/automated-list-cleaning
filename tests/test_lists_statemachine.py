"""The state machine definition and its wiring in the template (OSDEV-3724).
Structural checks: what a deploy would get wrong silently."""

import json
import os
import re

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope="module")
def asl():
    with open(os.path.join(ROOT, "statemachine", "lists_cleaning.asl.json"), encoding="utf-8") as fh:
        return json.load(fh)


@pytest.fixture(scope="module")
def template():
    with open(os.path.join(ROOT, "template-lists.yaml"), encoding="utf-8") as fh:
        return fh.read()


class TestDefinition:
    def test_rules_then_batches_then_aggregate(self, asl):
        assert asl["StartAt"] == "Rules"
        assert asl["States"]["Rules"]["Next"] == "AnyBatches"
        assert asl["States"]["AnyBatches"]["Choices"][0]["Next"] == "Batches"
        assert asl["States"]["AnyBatches"]["Default"] == "Aggregate"
        assert asl["States"]["Batches"]["Next"] == "Aggregate"
        assert asl["States"]["Aggregate"]["End"] is True

    def test_rules_gets_the_execution_name_for_the_s3_prefix(self, asl):
        payload = asl["States"]["Rules"]["Parameters"]["Payload"]
        assert payload["execution.$"] == "$$.Execution.Name"
        assert payload["input.$"] == "$"

    def test_map_is_distributed_with_every_batch_in_flight(self, asl):
        batches = asl["States"]["Batches"]
        assert batches["Type"] == "Map"
        assert batches["ItemProcessor"]["ProcessorConfig"]["Mode"] == "DISTRIBUTED"
        # 3,176 rows at batch 20 is 159 batches; the number comes from stage 1.
        assert batches["MaxConcurrencyPath"] == "$.rows_concurrency"
        assert "MaxConcurrency" not in batches
        assert batches["ItemReader"]["Resource"] == "arn:aws:states:::s3:getObject"
        assert batches["ItemReader"]["Parameters"]["Key.$"] == "$.batches_s3.key"

    def test_a_failed_batch_does_not_fail_the_list(self, asl):
        batches = asl["States"]["Batches"]
        assert batches["ToleratedFailurePercentage"] == 100
        assert batches["ResultWriter"]["Resource"] == "arn:aws:states:::s3:putObject"
        assert batches["ResultPath"] == "$.map"

    def test_rows_task_retries_what_can_succeed_on_a_second_attempt(self, asl):
        rows = asl["States"]["Batches"]["ItemProcessor"]["States"]["Rows"]
        attempts = {e: rule["MaxAttempts"] for rule in rows["Retry"] for e in rule["ErrorEquals"]}
        assert attempts["Lambda.TooManyRequestsException"] >= 4
        assert attempts["ModelUnavailable"] >= 2
        assert attempts["ContractViolation"] == 1         # the model is not deterministic: once
        assert rows["OutputPath"] == "$.Payload"

    def test_a_lambda_killed_at_its_timeout_is_retried(self, asl):
        rows = asl["States"]["Batches"]["ItemProcessor"]["States"]["Rows"]
        errors = {e for rule in rows["Retry"] for e in rule["ErrorEquals"]}
        assert {"Lambda.Unknown", "Sandbox.Timedout"} <= errors

    def test_deterministic_failures_are_not_retried_at_model_cost(self, asl):
        rows = asl["States"]["Batches"]["ItemProcessor"]["States"]["Rows"]
        errors = {e for rule in rows["Retry"] for e in rule["ErrorEquals"]}
        # The wildcards would also catch a config error or a bug.
        assert not errors & {"States.TaskFailed", "States.ALL", "PromptContractMismatch"}

    def test_the_retried_names_are_the_ones_the_handler_raises(self, asl):
        import os as _os
        _os.environ.setdefault("PROMPT_FILE", "list_cleaning_03.md")
        _os.environ.setdefault("PROMPT_VERSION", "03")
        _os.environ.setdefault("RESULTS_BUCKET", "results-bucket")
        import app_lists_rows
        rows = asl["States"]["Batches"]["ItemProcessor"]["States"]["Rows"]
        errors = {e for rule in rows["Retry"] for e in rule["ErrorEquals"]}
        assert {app_lists_rows.ModelUnavailable.__name__,
                app_lists_rows.ContractViolation.__name__} <= errors


class TestTemplateWiring:
    def test_every_substitution_in_the_definition_is_supplied(self, asl, template):
        text = json.dumps(asl)
        needed = set(re.findall(r"\$\{(\w+)\}", text))
        block = template.split("DefinitionSubstitutions:")[1].split("Policies:")[0]
        supplied = set(re.findall(r"^\s+(\w+):", block, re.M))
        assert needed <= supplied, needed - supplied

    def test_template_points_at_the_definition_and_new_handlers(self, template):
        assert "DefinitionUri: statemachine/lists_cleaning.asl.json" in template
        for handler in ("app_lists_rules.lambda_handler", "app_lists_rows.lambda_handler",
                        "app_lists_aggregate.lambda_handler"):
            assert handler in template

    def test_image_copies_the_new_handlers(self):
        with open(os.path.join(ROOT, "Dockerfile.lists"), encoding="utf-8") as fh:
            dockerfile = fh.read()
        assert "COPY app_lists_rules.py" in dockerfile
        assert "COPY app_lists_aggregate.py" in dockerfile

    def test_map_concurrency_is_the_rows_functions_reserved_concurrency(self, asl, template):
        # One number, not two that happen to match at the default: the stack
        # parameter reserves it on the rows function and hands it to stage 1,
        # whose output the Map reads.
        assert asl["States"]["Batches"]["MaxConcurrencyPath"] == "$.rows_concurrency"
        assert "ReservedConcurrentExecutions: !Ref RowsConcurrency" in template
        rules_fn = template.split("ListsRulesFunction:")[1].split("ListsAggregateFunction:")[0]
        assert "ROWS_CONCURRENCY: !Ref RowsConcurrency" in rules_fn
        default = int(re.search(r"RowsConcurrency:\n    Type: Number\n    Default: (\d+)", template).group(1))
        assert default >= 160

    def test_each_function_names_its_own_prompt(self, template):
        # In Globals, one prompt served every function, so the version-01 gate
        # functions and the state machine could not be deployed together.
        globals_block = template.split("Globals:")[1].split("Resources:")[0]
        assert "PROMPT_FILE:" not in globals_block and "PROMPT_VERSION:" not in globals_block
        blocks = {name: template.split(f"  {name}:\n")[1].split("\n  # ----")[0]
                  for name in ("ListsRulesFunction", "ListsRowsFunction", "ListsAggregateFunction",
                               "ListsFilePassFunction", "ListsRowsBaselineFunction")}
        for name in ("ListsRulesFunction", "ListsRowsFunction", "ListsAggregateFunction"):
            assert "PROMPT_FILE: !Ref PromptFile" in blocks[name], name
        for name in ("ListsFilePassFunction", "ListsRowsBaselineFunction"):
            assert "PROMPT_FILE: !Ref BaselinePromptFile" in blocks[name], name
        assert "ReservedConcurrentExecutions" not in blocks["ListsRowsBaselineFunction"]

    def test_the_request_times_out_inside_the_function(self, template):
        seconds = int(re.search(r"REQUEST_TIMEOUT_SECONDS: '(\d+)'", template.split("Resources:")[0]).group(1))
        rows = template.split("  ListsRowsFunction:\n")[1].split("\n  # ----")[0]
        assert seconds < int(re.search(r"Timeout: (\d+)", rows).group(1))
        assert "SDK_MAX_RETRIES: '0'" in template.split("Resources:")[0]

    def test_no_role_can_delete_from_the_results_bucket(self, template):
        assert "S3CrudPolicy" not in template
        assert "s3:DeleteObject" not in template and "s3:*" not in template

    def test_the_caller_can_upload_rows_and_stage_1_can_read_them(self, template):
        policy = template.split("ListsResultsBucketPolicy:")[1].split("ListsDegradedRunAlarm:")[0]
        assert "s3:PutObject" in policy and "/inbox/*" in policy
        rules_fn = template.split("ListsRulesFunction:")[1].split("ListsAggregateFunction:")[0]
        assert "/inbox/*" in rules_fn and "s3:GetObject" in rules_fn

    def test_a_degraded_run_has_an_alarm_on_the_metric_the_handler_publishes(self, template):
        import os as _os
        _os.environ.setdefault("PROMPT_FILE", "list_cleaning_03.md")
        _os.environ.setdefault("PROMPT_VERSION", "03")
        _os.environ.setdefault("RESULTS_BUCKET", "results-bucket")
        import app_lists_aggregate
        alarm = template.split("ListsDegradedRunAlarm:")[1].split("\n  # ----")[0]
        assert f"Namespace: {app_lists_aggregate.METRIC_NAMESPACE}" in alarm
        assert "MetricName: DegradedRuns" in alarm
        assert f"Value: {app_lists_aggregate.STATE_MACHINE}" in alarm
        assert "TreatMissingData: notBreaching" in alarm

    def test_the_stack_runs_at_the_effort_that_meets_a_minute(self, template):
        # Under prompt 03 on the 803-row reviewed list (OSDEV-3725): low ran in
        # 141 s, medium in 247 s, with the flag recall within about 3 points.
        # Under prompt 02, medium was the setting that met a minute.
        block = template.split("  Effort:")[1].split("  BatchSize:")[0]
        assert "Default: low" in block

    def test_samconfig_ships_the_measured_configuration(self, template):
        # A plain `sam deploy --config-env lists` must name the prompt of
        # record and the effort and batch size it was measured with. On an
        # existing stack SAM keeps the previous value of any parameter it is
        # not given, so the template defaults alone would not reach a stack
        # that was last deployed at another setting.
        import tomllib
        with open(os.path.join(ROOT, "samconfig.toml"), "rb") as fh:
            overrides = tomllib.load(fh)["lists"]["deploy"]["parameters"]["parameter_overrides"]
        named = dict(item.split("=", 1) for item in overrides.split())
        assert os.path.isfile(os.path.join(ROOT, "prompts", "lists", named["PromptFile"]))
        # The prompt of record (OSDEV-4002). Its file name does not end in the
        # version, so the version cannot be read from the name and the config
        # must spell it out.
        assert named["PromptFile"] == "list_cleaning_03_excluding_unsupported_errors.md"
        assert named["PromptVersion"] == "03b"
        effort = template.split("  Effort:")[1].split("  BatchSize:")[0]
        assert f"Default: {named['Effort']}" in effort
        batch = template.split("  BatchSize:")[1].split("\n  WarmCache:")[0]
        assert f"Default: '{named['BatchSize']}'" in batch

    def test_state_machine_may_start_its_own_child_executions(self, template):
        assert "states:StartExecution" in template
        assert "stateMachine:auto-lists-cleaning" in template
        assert "Name: auto-lists-cleaning" in template
