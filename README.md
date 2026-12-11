# automated-list-cleaning

A read-only extract of the list-cleaning ("ListBot") runtime from Open Supply
Hub's internal automation repository, published so collaborators can see how
the pipeline is built and structured. It is the subset of that repository that
the `auto-lists` stack is built from: the `lists/` package, the four Lambda
handlers, the Step Functions definition, the SAM template, the prompt
revisions and their tests. Nothing else from the internal repository (other
stacks, deployment configuration, test data) is included, so a few references
in the notes below point at things that are not here, such as `slc-app`, the
root README, or Jira keys of the form `OSDEV-nnnn`.

The unit tests run without AWS access:

```
python3 -m venv .venv
.venv/bin/pip install -r requirements-lists.txt pytest pyyaml
.venv/bin/python -m pytest tests
```

`run_list_cleaning.py` runs the same code path over a CSV locally; it needs
Bedrock credentials and the environment variables `lists/config.py` reads.

---

# auto-lists — list-cleaning runtime

The `auto-lists` stack (OSDEV-3397). Separate from `slc-app`: its own template,
its own config env, its own image. Deploying one cannot affect the other.

## What it is

One state machine, `auto-lists-cleaning`, and the Lambdas it orchestrates.
Since OSDEV-3724 the pipeline is split: a deterministic rules layer does
everything string handling can do, and the model is asked only for the
judgment half (prompt `02`).

| function | stage | input | output |
|---|---|---|---|
| `auto-lists-rules` | 1 | whole list | rules records, file pass, the batches of post-rules rows (to S3), prompt cache warmed |
| `auto-lists-rows` | 2, once per batch | one batch with each row's `rules` object and the file-pass findings that touch it | one model record per row |
| `auto-lists-aggregate` | 3 | the rules result and the Map's results | one merged record per row with status, `result_s3` |

Stage 2 runs as a Distributed Map with every batch in flight at once, so wall
clock is the slowest batch rather than the length of the list: a 3,176-row
list measured 40 s.

Two more functions are the version-01 baseline for the OSDEV-3396 gate,
outside the state machine: `auto-lists-file-pass` and
`auto-lists-rows-baseline`. They take their own prompt (`BaselinePromptFile`,
default `list_cleaning_01.md`), so the baseline and the state machine run on
one stack at the same time.

## Run a list locally

Same code path as the deployed functions, so this is how to evaluate a prompt
or parameter change before deploying. Python 3.10 or newer (the image uses
3.13); AWS credentials with `bedrock:InvokeModel`.

```sh
python -m venv .venv-lists && . .venv-lists/bin/activate
pip install -r requirements-lists.txt
python run_list_cleaning.py data/sample-list.csv
```

If that fails before reaching Bedrock, check credentials first —
`aws sts get-caller-identity` is the quickest test.

`data/sample-list.csv` is three synthetic rows that exercise both severities.
It takes about 20 seconds and should print roughly:

```
3 rows | anthropic.claude-opus-5 | effort=high | batch=40 | prompt=list_cleaning_01.md
file pass 3.3s -> 0 exact dupes, 0 repeated names

wall clock 20.1s over 1 batches at 4 worker(s)

records        3
statuses       {'auto_corrected': 2, 'needs_your_action': 1}
corrections    11  {'country_code': 3, 'whitespace': 2, 'workers_format': 2, ...}
issues         2  {'address_po_box': 1, 'address_too_few': 1}
usage          {"input_tokens": 625, "output_tokens": 1802, ..., "seconds": 20.1}
```

The one `needs_your_action` is the PO Box row: `address_po_box` is `must_fix`,
so that row blocks until the supplier fixes it. The other two were corrected
silently — `Viet Nam` to `VN`, `1,200` to `1200`, and so on.

Then a real list:

```sh
python run_list_cleaning.py path/to/list.csv --workers 4 --out records.json
```

Input is a contributor CSV with the template columns (`country`, `name`,
`address`, `sector_product_type`, `facility_type_processing_type`,
`number_of_workers`, `parent_company`); extra columns pass through untouched.
Rows are numbered as in the spreadsheet, so the first data row is 2.

Flags worth knowing for tuning: `--effort`, `--model`, `--batch-size`,
`--region`, `--limit` (first N rows, for a cheap test), `--workers` (batches in
flight), and `--verbose`, which logs every decision as JSON — the same events
the Lambdas write to CloudWatch, and what OSDEV-3398 consumes.

**If `cache_read_input_tokens` is 0 the run warns.** That means the ~8k-token
system block is not being cached and the run costs several times what it
should; it is the easiest thing to get wrong while tuning.

## The rules layer (OSDEV-3724)

`lists/rules.py` is the deterministic half of the prompt: the eleven mechanical
§4 corrections, the ten §5 codes that are string checks, and the §6 header,
exact-duplicate and repeated-name passes. It runs with no model, no AWS and no
credentials, and the same input always gives the same output, which the model
never did for the file pass. Every change and issue it emits carries
`source: "rules"` and uses the prompt's own record shape and codes, so Django
ingest, the scorer and the moderator report read it exactly as they read a
model record. Its reference tables (Appendix A and B, country aliases, legal
suffixes, filler) are in `lists/taxonomy.py`.

Run it on its own:

```sh
python run_list_cleaning.py path/to/list.csv --rules-only --out rules.json
```

To measure what share of a model run the rules reproduce, point `--compare` at
that run's `records.json`; the table is per code (model, rules, both, same
value, rules-only, model-only) with a total share at the bottom:

```sh
python run_list_cleaning.py path/to/list.csv --rules-only --compare records.json
```

What it deliberately leaves to the model: `spelling`, sector and facility-type
mapping beyond exact / case / plural variants, the judgment half of
`business_name_in_address`, person names under `pii`, the address- and
name-quality notes, `column_swap`, `spelling_uncertain`, and "near" duplicates.
The sector table in `lists/taxonomy.py` is OS Hub's live one (128 values, 28
September 2026), so `Textiles`, `Packaging` and `Food & Beverage` are valid as
written; `list_cleaning_01.md` still carries the older 114.

Where a transform could destroy data, the rules do less rather than guess:

* `duplicate_token` collapses the row's own country written twice ("Madrid,
  Spain Spain") and a comma segment that repeats an earlier, non-adjacent one
  ("Zhongshan City, Guangdong, Zhongshan, Guangdong"). An adjacent pair is a
  city and its region ("New York, New York") and stays. Any other repeated
  word may be a place name (Walla Walla, Baden Baden, Tan Tan Industrial
  Park), so prompt 02 gives that case to the model, which knows the place.
* `workers_format` keeps a range whatever words follow it and reads dot,
  space and apostrophe thousands; a value it cannot place ("3 shifts of 200")
  is kept as given.
* In the country column an upper-case ISO code is a country even when it is
  also a filler word (`NA`, `NO`).
* A mis-cased or misspelled header is reported once in the file pass, and the
  rows are then read under the template names.
* `workers_format` accepts only the words a count is written with beside the
  number. `10-Jan`, a range Excel turned into a date, is kept as given.
* `too_long` is measured before the rules' own suggested trims to a name or
  address, since the contributor may reject them.
* Every PO Box is `address_po_box` and blocks, including one written beside a
  street address (decided 2026-11-12; the prompt of record makes that case an
  `address_too_many` note, which the rules no longer raise). No edit is
  suggested: the contributor removes the box or gives the street. A short form
  such as `BP`, `PMB` or `POB` counts only with its number, so "BP Agraharam",
  a district, is left alone.
* "Apparel & Accessories" is not the sector "Apparel Accessories", and
  `Cosmetics` could be either of two sectors; both are flagged, not mapped.

Found by running real lists against Cornell's reference output and
ContriBot's findings (2026-11-10), and now covered by tests: a stray final
period, Excel's leading apostrophe, a closing bracket with no opener, empty
comma segments, a PO box written with a zero or glued to the word before it,
an address that only names the country, and the same company under another
legal form (`PVT. LTD.` and `PRIVATE LIMITED`) in the repeated-name check.

**Running the split locally.** `--rules-first` is the split pipeline end to
end: the rules run as stage 1 (no model file pass), the model sees post-rules
rows with their `rules` object under the `list_cleaning_02.md` contract, and
the two records are merged in code with `status` derived there. The output is
the `{file_pass, records, usage, prompt_version}` object the OSDEV-3726
prototype's runner ingests. The runner refuses the mismatched pairings
(`01` with `--rules-first`, `02` or `03` without), because the first repeats the
rules' corrections and the second misses them.

```sh
python run_list_cleaning.py list.csv --prompt-file list_cleaning_03.md \
    --prompt-version 03 --rules-first --batch-size 20 --effort low \
    --workers 8 --out records.json
```

### Benchmarks (2026-11-09, `anthropic.claude-opus-5` via Mantle, us-east-1)

Two real contributor lists in the three-column template, run from a laptop
with batches in flight concurrently (`--workers`), which is what the
state-machine fan-out will do. Wall clock is what the contributor waits for;
with every batch in flight at once it is the slowest batch plus stage 1.

| List | Pipeline | Batch | Stage 1 | Slowest batch | Wall clock | Output tokens |
|---|---|---|---|---|---|---|
| 148 rows | `01` | 40 | file pass 19 s | 128 s | 147 s | 37k |
| 148 rows | rules + `02` | 40 | rules 0.04 s | 77 s | 77 s | 18k |
| 148 rows | `01` | 20 | file pass 29 s | 103 s | 132 s | 46k |
| 148 rows | rules + `02` | 20 | rules 0.04 s | 50 s | 50 s | 21k |
| 148 rows | rules + `02`, effort medium | 20 | rules 0.04 s | 28 s | 29 s | 11k |
| 571 rows | `01` | 40 | file pass 111 s | 170 s | 281 s | 158k |
| 571 rows | rules + `02` | 40 | rules 0.13 s | 108 s | 108 s | 82k |
| 571 rows | rules + `02` | 20 | rules 0.14 s | 56 s | 91 s (29 batches, 16 at a time) | 95k |

Models and efforts, same 148-row list, rules + `02`, batch 20, 8 workers.
"Agrees with reference" counts the model's issue flags that the Opus 5 high
batch-20 run above also raised (14 flags); a second Opus 5 high run agreed on 9
of them, so the column is a rough proxy, not an accuracy score (OSDEV-3725).

| Model | Effort | Slowest batch | Wall clock | Output tokens | Issues flagged | Agrees with reference |
|---|---|---|---|---|---|---|
| Opus 5 | high | 50 s | 50 s | 21k | 14 | 14 (reference) |
| Opus 5 | medium | 28 s | 29 s | 11k | 13 | 7 |
| Opus 5 | low | 20 s | 20 s | 7k | 6 | 4 |
| Sonnet 5 | high | 60 s | 60 s | 29k | 11 | 3 |
| Sonnet 5 | medium | 26 s | 26 s | 14k | 5 | 3 |
| Sonnet 5 | low | 19 s | 19 s | 5k | 5 (one batch returned invalid JSON) | 1 |

Opus 5.5, Sonnet 5.5 and Haiku 5.5 are listed on the endpoint but not callable
from this account yet: Opus 5.5 returns 403 (the IAM user cannot create the
marketplace subscription) and the other two 404, which is how Mantle reports a
model the account has not subscribed to. Enabling them is a console action.

The large-list run, 3,176 rows (a Planet Tracker export), Opus 5 high, batch
20, every one of the 158 batches in flight at once from a laptop:

| Stage | Time |
|---|---|
| Rules (27 exact duplicates removed, 154 repeated names) | 0.8 s |
| Model, mean batch | 24 s |
| Model, slowest batch | 39 s |
| Wall clock | 39.8 s |

No throttling, no retries, no failed batch. Tokens: 338k input, 591k cache
creation (101 batches missed the cache because they all started together),
334k cache reads, 371k output.

What the numbers say:

* The model file pass is the only stage that grows with the list (19 s at 148
  rows, 111 s at 571). The rules replace it in a tenth of a second, so under
  the split wall clock no longer depends on list length, only on batch size
  and on how much the model has to say about the worst batch.
* Halving the batch halves the slowest batch. At 20 rows the judgment pass
  comes in under a minute on both lists; effort `medium` halves it again, at
  a quality cost OSDEV-3725 has to measure.
* Output tokens, the cost driver, roughly halve because the mechanical
  corrections are no longer emitted by the model.
* With no file pass ahead of them, the first wave of batches all miss the
  prompt cache (`cache_creation_input_tokens` = batches × prompt size). That
  is cost, not latency, about one extra prompt's worth per batch; the wiring
  PR decides whether to warm the cache with one small call first.
* Under a minute at 3,000 rows held on this list at high effort because its
  rows are light. On heavier real lists it did not (next section), which is
  why the stack defaults to effort `medium`. Dropping to Sonnet 5 does not
  buy time at high effort and changes what gets flagged.
* The cache-miss cost at full fan-out is real: on the 3,176-row run most
  batches paid cache creation. One small warm-up call with the system prompt
  before the Map (a few seconds) would turn that into cache reads.
* The rules reproduce 85% of `01`'s decisions on the 148-row list
  (`--rules-only --compare`). It was 87% before review: the rules no longer
  collapse a repeated word unless it is the row's own country, or a repeated
  comma segment unless the copies are non-adjacent, because those transforms
  halve real place names (Walla Walla; New York, New York). The difference is
  now the model's `duplicate_token`. Three rule gaps found by the comparison
  were closed (full-width punctuation, Mac Roman mojibake, repeated comma
  segments).

### Real lists (2026-11-10): why the stack ran at effort medium under prompt 02

Seven lists from Cornell's working folder, six of which Cornell had already
run with the full prompt (their wall times are from their own logs). Opus 5 on
Bedrock, batch 20, every batch of a list in flight at once.

| List | Rows | Cornell, full prompt | Split, high | Split, medium |
|---|---|---|---|---|
| A | 28 | under 1 min | 39 s | 18 s |
| B | 42 | about 2 min | 53 s | 29 s |
| C | 119 | about 4 min | 64 s | 42 s |
| D | 209 | about 5 min | 58 s | 33 s |
| E | 568 | about 6 min | 76 s | 39 s |
| F | 920 | about 8 min | 83 s | 54 s |
| G | 3,292 | not run | 65 s | not run |

* High effort is four to six times faster than the full prompt but does not
  reliably meet a minute: the slowest batch on these lists runs 51 to 80 s.
  Medium met it on every list, with no failed batch.
* Agreement with Cornell's reference output is nearly the same at both
  efforts (PII 10 of 14 rows at each; addresses too thin 82% against 88%;
  likely misspellings 72% against 78%).
* Medium costs about a third less: roughly $4.00 against $5.40 for the
  920-row list, where Cornell's full-prompt run cost $13.31.
* 165 batches at once (3,292 rows) ran without throttling; two returned
  malformed JSON, which the state machine retries once.

Those measurements are for prompt 02. With prompt 03 (OSDEV-3725), on the
803-row reviewed list at batch 20, effort `low` flagged within about 3 points
of `medium` at the same precision (74.8% against 77.9% of the reviewed flags,
about 91% correct for both), finished in 141 s against 247 s and cost about a
third less. `medium` catches about 12 more flags in 552, makes about 5 fewer
missed edits and varies less between runs; use it for a quality-first run.
`Effort` in `template-lists.yaml` therefore defaults to `low`, and
`samconfig.toml` (the `lists` env) names `Effort=low BatchSize=20` alongside
the prompt, because on an existing stack `sam deploy` keeps the previous value
of any parameter it is not given: the template default alone would apply only
to a stack created from scratch. Do not pair `low` with prompt 02, where it
flagged about half of what `medium` did. The local runner still defaults to
`high`, the effort Cornell ran at; pass `--effort low` to reproduce what a
stack deployed from `samconfig.toml` does, and `high` for the OSDEV-3396 gate.

**Wired into the state machine.** See "Run the deployed stack": the rules
are stage 1 of `auto-lists-cleaning`, every batch fans out at once, and the
result is merged in code. `PromptFile` must name a judgment-pass prompt
(`02`). Stage 1 refuses to start with anything else, which fails the
execution outright, and the rows function refuses a batch whose contract is
not the one its prompt is written for. Without those checks a stack deployed
with `01` would fail every batch and end as a quiet rules-only run.

## Tests

```sh
python -m pytest tests/test_lists_envelope.py tests/test_lists_bedrock_parse.py \
                 tests/test_lists_usage.py tests/test_lists_rules.py \
                 tests/test_lists_attribution.py tests/test_lists_prompt02.py \
                 tests/test_lists_merge.py tests/test_lists_stages.py \
                 tests/test_lists_handlers.py tests/test_lists_statemachine.py -q
                                                                   # no credentials
```

`test_lists_handlers.py` runs the three Lambda handlers against an in-memory
S3 and a stubbed model; `test_lists_statemachine.py` checks the definition
and its wiring in the template (every `${...}` substituted, Distributed mode,
failures tolerated, the new handlers copied into the image).

Mock-only by design. The other `tests/*.py` in this repo belong to the SLC
functions and need the full `requirements.txt`.

## Changing the prompt

The prompt is config, not code. Add a file under `prompts/lists/` — do not edit
an existing one, so a record logged under an old version can still be explained
— then deploy with the new values:

```sh
sam deploy --config-env lists \
  --parameter-overrides PromptFile=list_cleaning_03.md PromptVersion=03
```

`PromptFile` and `PromptVersion` have no defaults in the template, so a deploy
cannot silently ship an unevaluated prompt. `samconfig.toml` (the `lists` env)
names the prompt of record, currently
`list_cleaning_03_excluding_unsupported_errors.md` / `03b`, with the
`Effort` and `BatchSize` it was measured at, so a plain
`sam deploy --config-env lists` ships that configuration; `--parameter-overrides`
still wins. Name every parameter you mean to change: on an existing stack,
`sam deploy` keeps the previous value of each one it is not given, whatever the
template's default says. They configure the state machine's three
functions; the two baseline functions have `BaselinePromptFile` and
`BaselinePromptVersion`. See `prompts/lists/README.md` for the provenance of
`list_cleaning_01.md` and the two defects it keeps deliberately.

## Deploy

Every function is container-packaged, so `sam build` needs Docker running and
the deploy needs ECR (`resolve_image_repos = true` in `samconfig.toml` creates
the repositories on first deploy).

```sh
sam build --template template-lists.yaml
sam deploy --config-env lists \
  --parameter-overrides PromptFile=list_cleaning_03.md PromptVersion=03
```

Build the lists template explicitly; `sam deploy` then picks up the build
output. All five functions share a single image, with `ImageConfig.Command`
selecting the handler, so only one image is built and pushed.

**The deploy role must allow resource creation under this stack's name.**
`oshub-lambda-cfn-exec` scopes its permissions to an enumeration of stack-name
prefixes; a stack whose generated resource names fall outside them fails at
create and rolls back. It was widened to the `auto-*` convention on 2026-10-28
so this stack deploys, but the enumeration pattern is document-wide and is
tracked in OSDEV-3697. Per the root README, permission errors are fixed in that
role rather than by using broader credentials.

Targets the tooling account. **There is no prod deploy path in this repo yet**
— see Known gaps.

## Run the deployed stack

The stack is `auto-lists` in the tooling account (us-east-1). Since the
OSDEV-3724 wiring it is one state machine, `auto-lists-cleaning`, which the
OS Hub application starts (`StepFunctionsRunner` on the OSDEV-3726 prototype
branch) and polls:

```
Rules  ──►  Batches (Distributed Map, every batch at once)  ──►  Aggregate
auto-lists-rules        auto-lists-rows × N                      auto-lists-aggregate
```

* **Rules** runs `lists.rules` over the whole list, writes `rules.json` and
  `batches.json` to the results bucket under `lists/<list_id>/<execution>/`,
  and makes one tiny model call to warm the prompt cache (`WarmCache`). The
  warm-up sends the same model, system block and effort as the rows request;
  measured against Bedrock, one sent without the effort setting is not read.
  About a second for 3,000 rows, six for 20,000.
* **Batches** is a Distributed Map reading `batches.json` from S3, one child
  execution per batch of `BatchSize` rows. Its concurrency is the rows
  function's reserved concurrency (`RowsConcurrency`, 200), read from stage
  1's output so the two cannot drift when the parameter changes, so a list of
  up to about 4,000 rows runs in one wave, a longer one in several, and no
  list can take the account's whole Lambda capacity from the other stacks.
  Each child invokes the rows function with the batch's post-rules rows,
  their `rules` objects and the file-pass findings that touch them, under the
  prompt-02 contract. A batch that still fails after its retries is tolerated
  (`ToleratedFailurePercentage` 100) so the list is never lost to one bad
  batch. Results are written by the Map's `ResultWriter`.
* **Aggregate** reads the rules result and the Map's manifest, merges them
  (`lists.stages.aggregate`), derives each row's status, marks rows whose
  batch never came back with `model_error: true`, writes `result.json`, and
  returns `{"result_s3": {"bucket", "key"}, "batches", "model_errors",
  "degraded", ...}`. Always S3: a 3,000-row result is well over the 256 KB
  output cap.

Rows that the rules removed (exact duplicates, blank rows) never go to the
model. An empty list of batches skips the Map and still produces a result.

**What is retried.** The rows handler raises under names the state machine
knows: `ModelUnavailable` (Bedrock throttled, timed out or returned a server
error; three more attempts with backoff) and `ContractViolation` (the model
answered outside the contract; one more attempt, since it is not
deterministic). The model request times out at 200 s, inside the function's
240 s, so a hung request is a `ModelUnavailable` and not a killed Lambda; the
SDK's own retries are off, since the state machine owns them. A Lambda that is
throttled or does die at its timeout (`Lambda.Unknown`, `Sandbox.Timedout`)
waits and retries, which is also how a second list queues behind the first.
Anything else, a config error (`PromptContractMismatch`) or a bug, is not
retried: it would fail the same way at full model cost.

**When the model is unavailable.** A run in which half or more of the batches
never came back still ends SUCCEEDED, because a rules-only report serves the
contributor better than none, and carries `degraded: true`. So that an outage
is not invisible, the aggregate step publishes `DegradedRuns`,
`FailedBatches`, `TotalBatches` and `ModelErrorRows` (namespace `AutoLists`)
and the stack has an alarm, `auto-lists-degraded-runs`, on the first; give it
an SNS topic with `AlarmTopicArn`.

**Start a run by hand** (execution input is the prototype's payload):

```sh
ARN=$(aws cloudformation describe-stacks --stack-name auto-lists \
        --query 'Stacks[0].Outputs[?OutputKey==`StateMachineArn`].OutputValue' --output text)
aws stepfunctions start-execution --state-machine-arn "$ARN" \
  --name "list-1234-manual-$(date +%s)" \
  --input '{"list_id": "1234", "rows": [{"row": 2, "country": "...", "name": "...", "address": "..."}]}'
aws stepfunctions describe-execution --execution-arn <executionArn> \
  --query '{status: status, output: output}'
```

`output.result_s3` is the result to fetch. `run_list_cleaning.py --rules-first`
produces the same `{file_pass, records, usage, prompt_version}` shape locally
without S3 or Step Functions, which is the faster way to look at a list.

**A list over 256 KB of JSON** (about 1,500 rows of the three-column
template) does not fit in the execution input. Upload the rows array to
`inbox/` in the results bucket and start the execution with a pointer:

```sh
aws s3 cp rows.json "s3://$BUCKET/inbox/1234/rows.json"
aws stepfunctions start-execution --state-machine-arn "$ARN" \
  --input '{"list_id": "1234", "rows_s3": {"key": "inbox/1234/rows.json"}}'
```

`inbox/` is the only prefix stage 1 reads input from, and the only one the
caller's principal (`ResultsReaderPrincipal`) may write to. The OS Hub side
sends rows inline today and does not do this yet.

**The decision log** (CloudWatch, JSON, what OSDEV-3398 and OSDEV-3399
consume) is written by all three stages, each with what only it knows
(`lists/decisions.py`). Every event carries `source`.

| Stage | Events | Before-value |
|---|---|---|
| 1, rules | `decision.auto_correction`, `decision.issue`, `decision.removal` for every rules decision, `source: rules` | the uploaded value |
| 2, rows | the same for the model's decisions, plus `decision.rejected` for a suggestion that was set aside, `source: model` | the post-rules value the model was sent |
| 3, aggregate | `decision.model_error` for each row whose batch never came back | |

Removed rows never reach stage 2, so stage 1 is the only place a removal is
logged. A degraded run keeps its log: the rules' decisions were logged before
any batch ran, and stage 3 says which rows the judgment pass did not reach.
`rules.*`, `rows.*` and `aggregate.*` are the stages' own progress events.

**The result record.** One change entry per field with the final value; where
both layers touched the field, `source` is `rules+model` and `rules_value`
holds the mechanical half. A rules flag the model resolved is listed under
`withdrawn` rather than in `issues`. A model suggestion that overstepped its
bounds is under `rejected`, never in `changes`.

**What the OS Hub side needs** (OSDEV-3726 and OSDEV-3872 in the
open-supply-hub repo, `deployment/environments/terraform-<env>.tfvars`):
`LIST_CLEANING_STATE_MACHINE_ARN`, `LIST_CLEANING_RESULTS_BUCKET` and
`LIST_CLEANING_RESULTS_BUCKET_OWNER` (this account's id) from the stack
outputs. An environment whose app task role is in this account
(development, test, pre-prod) calls the state machine directly. One in
another account (staging and production) cannot be granted
`states:StartExecution` across accounts, so it sets
`LIST_CLEANING_ROLE_ARN` to this stack's `auto-lists-caller` role
(`CallerRoleArn` output) and assumes it for its Step Functions and S3
calls. The role exists only when `ResultsReaderPrincipal` lists, comma-separated,
each such environment's app task role (which polls runs) and its EC2
container-instance role (the Batch parse job that starts a run has no job
role of its own); the same principals get read on `lists/*` and write on
`inbox/*` on the bucket. Every environment shares the one state machine,
so the OS Hub side names executions `<environment>-list-<id>-run-<id>` and
uploads large lists to `inbox/<environment>/...`: Step Functions refuses a
repeated execution name for 90 days, and test is an anonymised copy of
production with the same ids.

```sh
sam deploy --config-env lists \
  --parameter-overrides PromptFile=list_cleaning_02.md PromptVersion=02 \
    'ResultsReaderPrincipal=arn:aws:iam::<prod account>:role/ecsOpenSupplyHubStagingTaskRole,arn:aws:iam::<prod account>:role/ecsOpenSupplyHubStagingContainerInstanceProfile,arn:aws:iam::<prod account>:role/ecsOpenSupplyHubProductionTaskRole,arn:aws:iam::<prod account>:role/ecsOpenSupplyHubProductionContainerInstanceProfile'
```

The result fields `batches.failed`, `degraded` and per-record `model_error`
say when a report is rules-only for some or all rows.

The version-01 baseline (`auto-lists-file-pass` and
`auto-lists-rows-baseline`) is deployed alongside for the OSDEV-3396 gate,
outside the state machine. Chain the two by hand as before: the file pass
returns `{file_pass, batches}`, and each batch goes to the baseline rows
function as `{list_id, file_pass, batch}`.

## What has been measured

Against one contributor list (123 rows), on Bedrock, with rates confirmed from
billing. Full working in `~/cornell-chatbot/cost-analysis-2026-10-14.md`.

- **~$9.69 per 1,000 rows** at effort `high`, **~$5.63** at `low`.
- **Output tokens are ~84% of the bill**, so effort is the only lever that
  materially moves cost.
- `high` vs `low` agree on **100% of row statuses** with no `must_fix`
  differences, but `low` finds **10 internal notes against 22** — so `high` is
  right while the supervised phase still needs those notes.
- Of the models Mantle serves, **only Opus 5 does the judgment half**: Opus 4.8
  and Sonnet 5 found 4 notes each, and Haiku 4.5's higher count was noise
  (an invented `repeated_names` group plus 10 missed separator fixes).

Agreement there is measured against Opus 5's own output, not ground truth. For
real correctness there is a 30-pair rejected→approved benchmark with gold labels
and a scorer in `~/cornell-bundles/holdout-v1/` and `~/cornell-bundles/scoring/`;
achievable edits are concentrated in about 10 of the 30 pairs, so pick by the
`achievable` count rather than at random.

## Known gaps

- **The state machine's first deployed run (2026-11-16, started
  by the OS Hub prototype) went through end to end:** Rules, the Distributed
  Map, the ResultWriter manifest, Aggregate and the `result_s3` read by the
  application all worked as designed. The one batch failed with a 403 from
  the Mantle endpoint because the functions' roles had only
  `bedrock:InvokeModel`; the run completed rules-only and `degraded`, as
  intended. `bedrock-mantle:CreateInference` is now in the template and
  needs a deploy. The cross-account start is still unconfirmed.
- **No prod deploy path anywhere in this repo** — every stack targets the
  tooling account. Prod needs an execution role there, Bedrock model access
  confirmed in that account (it is per-account), and an ECR repository. The
  model id needs no change: bare `anthropic.claude-opus-5` works in every
  region on Mantle, while `us.`/`eu.`-prefixed ids 404.
- **A validation failure aborts a whole batch**, discarding the other rows in
  it. Per-row quarantine would be better.
- **Mantle serves only four models** — `anthropic.claude-opus-5`,
  `claude-sonnet-5`, `claude-haiku-4-5`, `claude-opus-4-8`, with no date or
  version suffix. Others 404 even when `bedrock list-foundation-models` lists
  them; the claims/SLC functions reach those over the legacy InvokeModel path.
