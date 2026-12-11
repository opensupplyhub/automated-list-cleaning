"""Rules-versus-model attribution and the runner flags around it (OSDEV-3724)."""

import subprocess
import sys

from lists import attribution, rules


def rules_records():
    return rules.run([{"row": 2, "country": "United Kingdom", "name": "Acme Ltd",
                       "address": "PO Box 41, Dhaka"}]).records


class TestMalformedModelRecords:
    def test_a_record_without_a_row_is_counted_not_fatal(self):
        model = [{"status": "unchanged"}, "not a record",
                 {"row": 2, "changes": [{"field": "country", "value": "GB", "reason": "country_code"}],
                  "issues": [{"severity": "must_fix"}, {"code": "address_po_box", "field": "address"}]}]
        report = attribution.compare(rules_records(), model)
        assert report["malformed"]["model"] == 3            # two records and one issue
        assert report["codes"]["country_code"]["both"] == 1
        assert report["codes"]["address_po_box"]["both"] == 1
        assert "left out as malformed: 3 model entries" in attribution.format_table(report)

    def test_something_that_is_not_a_list_compares_as_empty(self):
        report = attribution.compare(rules_records(), {"oops": True})
        assert report["model_total"] == 0


class TestTable:
    def test_issue_rows_show_no_value_agreement(self):
        model = [{"row": 2, "changes": [], "issues": [{"code": "address_po_box", "field": "address"}]}]
        table = attribution.format_table(attribution.compare(rules_records(), model))
        line = next(l for l in table.splitlines() if l.startswith("address_po_box"))
        assert line.split()[5] == "-"                       # the =val column
        change_line = next(l for l in table.splitlines() if l.startswith("country_code"))
        assert change_line.split()[5].isdigit()


class TestRunnerFlags:
    def test_compare_without_rules_only_is_an_error(self):
        done = subprocess.run([sys.executable, "run_list_cleaning.py", "data/sample-list.csv",
                               "--compare", "records.json"], capture_output=True, text=True)
        assert done.returncode == 2
        assert "--compare is only read with --rules-only" in done.stderr

    def test_a_prompt_version_that_contradicts_the_prompt_file_is_an_error(self):
        # The version in the output is what attribution and metrics read.
        done = subprocess.run([sys.executable, "run_list_cleaning.py", "data/sample-list.csv",
                               "--prompt-file", "list_cleaning_02.md", "--prompt-version", "01",
                               "--rules-first"], capture_output=True, text=True)
        assert done.returncode == 2
        assert "does not match list_cleaning_02.md" in done.stderr
