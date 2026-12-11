# automated-list-cleaning

The list-cleaning runtime ("ListBot") from Open Supply Hub, extracted from our
internal automation repository so collaborators can see how it is built. It
takes a contributor's facility list, fixes what string handling can fix,
asks a model only for the judgment calls, and returns one record per row
saying what changed and what the contributor still has to fix.

This is a read-only extract: the code is what runs in production, but the
deployment configuration, other stacks and test data of the internal
repository are not included. Comments and notes refer to internal Jira keys
of the form `OSDEV-nnnn`; those are context, not links.

## How it works

The pipeline has three stages. Stage 1 is deterministic Python; stage 2 is
the only place a model is called.

| Stage | Where | What it does |
|---|---|---|
| 1. Rules | `lists/rules.py` | Normalises every row with no model: whitespace, quotes, encoding repair, country names to ISO codes, worker-count formats, sector and facility-type variants, PO box and incomplete-address checks. Same input always gives the same output. |
| 2. Rows | `lists/pipeline.py`, `lists/bedrock.py` | Sends batches of post-rules rows to Claude on Amazon Bedrock with the prompt in `prompts/lists/`, and asks only for the codes the rules cannot produce (spelling, mapping beyond exact variants, judgment about completeness). |
| 3. Aggregate | `lists/stages.py` | Merges the rules record and the model record for each row, derives a status (`auto_corrected`, `needs_your_action`, and so on) and marks rows whose batch failed. |

In production each stage is a Lambda, orchestrated by one AWS Step Functions
state machine. Stage 2 runs as a Distributed Map with every batch in flight
at once, so wall-clock time is the slowest batch rather than the length of
the list.

The prompt is versioned configuration rather than code. Each file in
`prompts/lists/` is a revision; the deployment names which one to use, and
the version is written into every record so any decision can be traced back
to the exact prompt text. `prompts/lists/README.md` describes what changed
between revisions.

## What is in the repo

| Path | Contents |
|---|---|
| `lists/` | The pipeline as a Python package. `rules.py` (the deterministic layer), `taxonomy.py` (the lookup tables the rules and prompt share), `envelope.py` (parsing and validating model output), `pipeline.py` and `stages.py` (the stages as pure functions), `bedrock.py` (the model client), `prompt.py` and `config.py`. |
| `prompts/lists/` | The prompt revisions and a README on how they evolved. |
| `app_lists_rules.py`, `app_lists_rows.py`, `app_lists_aggregate.py` | The three Lambda handlers: S3 and Step Functions plumbing around the functions in `lists/stages.py`. |
| `app_lists_file_pass.py` | The version-01 handler kept as a baseline for evaluating later prompts. |
| `statemachine/lists_cleaning.asl.json` | The Step Functions definition that wires the three stages together. |
| `template-lists.yaml`, `samconfig.toml`, `Dockerfile.lists` | The AWS SAM template, deploy parameters and Lambda container image. |
| `run_list_cleaning.py` | Runs the same code path over a CSV on your machine. |
| `tests/` | Unit tests for the rules, parsing, merging, handlers and the state machine definition. None need AWS access. |
| `data/sample-list.csv` | Three synthetic rows that exercise both an automatic correction and a blocking issue. |

## Running it

Python 3.10 or newer.

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements-lists.txt pytest pyyaml
```

### Tests

```sh
.venv/bin/python -m pytest tests
```

### The rules layer alone, with no AWS account

```sh
.venv/bin/python run_list_cleaning.py data/sample-list.csv --rules-only
```

This prints a summary and writes `records.json`, one record per row. On the
sample list two rows are corrected silently (`Viet Nam` to `VN`, `1,200` to
`1200`, a trailing space, a sector variant) and the PO box row is marked
`needs_your_action`.

### The full pipeline against Bedrock

You need AWS credentials with `bedrock:InvokeModel` for a Claude model in
your region. Then:

```sh
.venv/bin/python run_list_cleaning.py data/sample-list.csv \
  --rules-first --prompt-file list_cleaning_03_excluding_unsupported_errors.md --prompt-version 03b
```

Input is a CSV with the Open Supply Hub template columns (`country`, `name`,
`address`, `sector_product_type`, `facility_type_processing_type`,
`number_of_workers`, `parent_company`). Extra columns pass through untouched,
and rows are numbered as in a spreadsheet, so the first data row is 2.

Useful flags: `--limit N` to run only the first N rows, `--effort`,
`--model`, `--batch-size`, `--region`, `--workers` for batches in flight at
once, `--out` for the records file, and `--verbose` to log every decision as
JSON (the same events the Lambdas write to CloudWatch).

`--rules-first` selects the split pipeline described above and is required
with prompt `02` or later; without it the runner uses the version-01 contract
in which the model also does the file pass.

### Deploying

`template-lists.yaml` and `samconfig.toml` deploy the stack with AWS SAM
(`sam build --template template-lists.yaml`, then
`sam deploy --config-env lists`). You will need to supply your own account,
region, deploy role and results bucket. The template and `Dockerfile.lists`
are included to show how the pieces are wired rather than as a turnkey
deployment.
