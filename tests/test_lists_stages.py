"""The split pipeline's stages as pure functions (OSDEV-3724). No S3, no
Step Functions, no model."""

from lists import stages

ROWS = [
    {"row": 2, "country": "Viet Nam", "name": "Acme Co., Ltd", "address": "1 Road, Hanoi, Vietnam"},
    {"row": 3, "country": "Bangladesh", "name": "ABC Garments Ltd. ", "address": "PO Box 41, Dhaka"},
    {"row": 4, "country": "Bangladesh", "name": "ABC Garments Ltd", "address": "PO Box 41, Dhaka"},  # exact dupe of 3
    {"row": 5, "country": "", "name": "", "address": ""},                                           # blank
    {"row": 6, "country": "India", "name": "Delta Mills", "address": "2 Street, Tirupur"},
]


def run():
    return stages.run_rules("1234", ROWS, "exec-1", batch_size=2)


class TestRunRules:
    def test_payload_carries_everything_stage_3_needs(self):
        payload, _ = run()
        assert payload["list_id"] == "1234" and payload["execution"] == "exec-1"
        assert payload["columns"] == ["country", "name", "address"]
        assert {r["row"] for r in payload["records"]} == {2, 3, 4, 5, 6}
        assert payload["file_pass"]["mode"] == "file_pass"
        assert len(payload["rows"]) == 5

    def test_removed_rows_never_reach_the_model(self):
        payload, items = run()
        removed = {r["row"] for r in payload["records"] if r.get("removed_reason")}
        assert removed == {4, 5}
        sent = {r["row"] for item in items for r in item["batch"]["rows"]}
        assert sent == {2, 3, 6}

    def test_items_are_batched_and_self_contained(self):
        _, items = run()
        assert [item["batch"]["index"] for item in items] == [0, 1]
        assert [len(item["batch"]["rows"]) for item in items] == [2, 1]
        for item in items:
            assert item["list_id"] == "1234" and item["execution"] == "exec-1"
            assert item["contract"] == stages.CONTRACT
            assert "file_pass" in item

    def test_rows_carry_their_rules_object_with_normalised_values(self):
        _, items = run()
        row2 = items[0]["batch"]["rows"][0]
        assert row2["country"] == "VN"                      # normalised by the rules
        reasons = {c["reason"] for c in row2["rules"]["changes"]}
        assert "country_code" in reasons
        assert all("source" not in c for c in row2["rules"]["changes"])

    def test_empty_list_gives_no_items(self):
        payload, items = stages.run_rules("1", [], "e", 20)
        assert items == [] and payload["records"] == []


def model_output(rows, per_row=None):
    per_row = per_row or {}
    return {"records": [{"row": r, "changes": per_row.get(r, {}).get("changes", []),
                         "issues": per_row.get(r, {}).get("issues", [])} for r in rows],
            "usage": {"input_tokens": 10, "output_tokens": 20,
                      "cache_creation_input_tokens": 0, "cache_read_input_tokens": 5, "seconds": 1.5}}


class TestAggregate:
    def test_merges_model_decisions_onto_rules_records(self):
        payload, _ = run()
        out = model_output([2, 3], {3: {"issues": [
            {"code": "name_incomplete", "severity": "internal_note", "field": "name", "note": "x"}]}})
        result = stages.aggregate(payload, [out, model_output([6])], [], "02")
        rec3 = next(r for r in result["records"] if r["row"] == 3)
        sources = {i["source"] for i in rec3["issues"]}
        assert sources == {"rules", "model"}
        assert rec3["status"] == "needs_your_action"       # rules flagged address_po_box
        assert not any(r.get("model_error") for r in result["records"])
        assert result["model_errors"] == 0
        assert result["batches"] == {"total": 2, "failed": 0}

    def test_a_failed_batch_degrades_to_rules_only_and_is_marked(self):
        payload, items = run()
        failed = [items[1]]                                   # the batch holding row 6
        result = stages.aggregate(payload, [model_output([2, 3])], failed, "02")
        rec6 = next(r for r in result["records"] if r["row"] == 6)
        assert rec6["model_error"] is True
        assert rec6["status"] == "auto_corrected"             # country_code from the rules
        assert result["model_errors"] == 1
        assert result["batches"] == {"total": 2, "failed": 1}
        removed = [r for r in result["records"] if r.get("removed_reason")]
        assert all("model_error" not in r for r in removed)

    def test_one_bad_batch_is_not_a_degraded_run_but_half_is(self):
        payload, items = stages.run_rules("1", [
            {"row": n, "country": "GB", "name": f"Mill {n}", "address": f"{n} Road, Leeds"}
            for n in range(2, 10)], "e", batch_size=2)                    # four batches
        outputs = [model_output([r["row"] for r in i["batch"]["rows"]]) for i in items]
        assert stages.aggregate(payload, outputs, [], "02")["degraded"] is False
        assert stages.aggregate(payload, outputs[:3], items[3:], "02")["degraded"] is False
        assert stages.aggregate(payload, outputs[:2], items[2:], "02")["degraded"] is True
        assert stages.aggregate(payload, [], items, "02")["degraded"] is True

    def test_a_list_with_no_batches_is_not_degraded(self):
        payload, items = stages.run_rules("1", [], "e", 20)
        assert stages.aggregate(payload, [], [], "02")["degraded"] is False

    def test_sums_usage_including_the_warm_up_call(self):
        payload, _ = run()
        warm = {"input_tokens": 1, "output_tokens": 1, "cache_creation_input_tokens": 5000,
                "cache_read_input_tokens": 0, "seconds": 2.0}
        result = stages.aggregate(payload, [model_output([2, 3]), model_output([6])], [], "02", [warm])
        assert result["usage"]["output_tokens"] == 41
        assert result["usage"]["cache_creation_input_tokens"] == 5000
        assert result["usage"]["seconds"] == 5.0

    def test_result_shape_is_what_the_prototype_ingests(self):
        payload, _ = run()
        result = stages.aggregate(payload, [], [], "02")
        assert set(result) >= {"file_pass", "records", "usage", "prompt_version"}
        assert result["prompt_version"] == "02"
        for r in result["records"]:
            assert r["status"] in {"unchanged", "auto_corrected", "needs_your_action", "removed"}
