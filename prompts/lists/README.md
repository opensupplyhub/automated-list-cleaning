# List-moderation prompts

The prompt for the `auto-lists-*` stack is **versioned config, not code**
(OSDEV-3397 AC2). Files here are selected at deploy time by the `PromptFile`
template parameter, and `PromptVersion` is carried into every emitted record so
any decision can be traced back to the exact prompt text that produced it.

## Adding a revision

1. Add a new file — do not edit an existing one. Past versions stay so a record
   logged under an old `PromptVersion` can still be explained.
2. Run it through the evaluation gate (OSDEV-3396).
3. Deploy with the new `PromptFile` / `PromptVersion`:

   ```sh
   sam deploy --config-env lists \
     --parameter-overrides PromptFile=<file> PromptVersion=<n>
   ```

No code change is involved at any step. That is the point of the mechanism.

## Naming

`list_cleaning_<nn>.md`, zero-padded, incrementing. This follows the convention
the repo already uses for its other prompt families (`match_email_prompt_01` …,
`match_locations_prompt_01` …), which keeps independent families on independent
version sequences.

## The prompt of record

`list_cleaning_01.md` is the baseline prompt. It is the text extracted from
`01_Prompt_OSHub_List_Cleaning.docx`, which was confirmed on 2026-09-28 to be
the real operational prompt rather than a write-up: it carries the input spec,
the principles, the target format, the §4 auto-correction table, the §5 issue
table, the file pass, the row pass, the hard checks and both appendices.

It is **byte-identical to the text we ran on Bedrock on 2026-09-17** (the
September re-run), so the numbers in that re-run
describe this exact file. Both are 22,585 characters.

The shared Drive folder was re-checked on 2026-10-14:
the docx is unchanged since 2026-09-11 and Cornell has added no newer prompt.

## Two caveats that 01 deliberately keeps

Both were reasons to hesitate before committing anything here. Neither is a
reason to alter `01`, because `01`'s job is to be the comparable baseline the
OSDEV-3396 gate scores against. Fixes belong in a `02`.

* **Cornell ran at least two prompt versions.** Their cached system block is
  8,727 tokens on the Sainsbury run and 8,816 on River Island, so the prompt
  changed between them. `01` is the docx, which need not match either run
  exactly. Any agreement number computed against a Cornell run therefore
  carries that uncertainty, and the raw `.md` for both executed versions is
  still an open ask on Cornell.
* **Appendix A is stale and corrupts valid data.** It lists 114 sectors where
  the live `api_sector` table holds 128: 31 real sectors are missing, 17
  entries are not sectors, and three mapping notes point the wrong way
  ("Food & Beverage maps to Food|Beverages", "Textiles maps to Textile Mills",
  "Packaging is not a sector" — all three are backwards). This is a known
  defect, kept in `01` on purpose. Correcting it is the main content of a
  future `02`, alongside the PII instruction and the OS Hub positions on
  `country_in_address` and open-ended worker counts.

## Version 02: the judgment pass (OSDEV-3724)

`list_cleaning_02.md` is the first revision, written on 2026-11-09 for the
deterministic / LLM split. It is a restructure of `01`, not an edit of it:
everything `lists/rules.py` now does in code has left the prompt, and the model
is asked only for what needs judgment.

What moved out (now `lists/rules.py`, `source: "rules"`): the eleven mechanical
§4 corrections, the exact-variant halves of sector and facility-type mapping,
the legal-suffix half of `business_name_in_address`, the ten §5 codes that are
string checks, and the whole §6 file pass (header, exact duplicates, repeated
names). Status derivation (§7) also moved to code, so a 02 record carries no
`status`, `removed_reason` or `duplicate_of`.

What the model keeps: five reason codes and eleven issue codes.

* `spelling`, and `sector_mapping` / `facility_type_mapping` for wordings the
  rules could not match mechanically.
* `country_code`, only on a row the rules flagged `unknown_country`, when the
  value is an obviously misspelled country name. The merge then withdraws the
  flag, so the contributor is not told a corrected cell is wrong.
* `duplicate_token`, only in `address`, for an immediately repeated word. The
  rules collapse a repeat only when it is the row's own country; whether
  "Kent Kent" is concatenation or, like Walla Walla, a place name needs to
  know the place.
* The issue codes `pii`, `address_po_box` (a backstop for forms the rules
  regex misses; every PO Box is this code and blocks, with or without a
  street beside it, which is a decision of 2026-11-12 and differs from `01`,
  where that case is an `address_too_many` note), `address_too_few`,
  `address_too_many`, `multiple_addresses`,
  `country_address_mismatch`, `name_incomplete`, `name_too_many`,
  `multiple_names`, `column_swap`, `spelling_uncertain`.

`lists/envelope.py` carries the contract (`MODEL_REASONS`, `MODEL_CODES`,
`MODEL_REASON_FIELDS`, `MODEL_FIELD_REASONS`) and
`validate_rows_response(..., model_only=True)` enforces it at two strengths:

* **Fails the batch:** a rule-owned code or reason, a removal, a severity that
  disagrees with the catalog. These would misattribute a decision or assert a
  fact.
* **Sets the one change aside** (`rejected`, never used, never fatal):
  a reason on a field it does not belong to (`MODEL_FIELD_REASONS` says what
  the model may do to each template field, and nothing to
  `number_of_workers` or a custom column); a second change to the same field,
  in which case neither is used; a value that does not differ from the value
  given; a `spelling` fix on name, address or parent company that changes
  more than one word; a `duplicate_token` that removes anything but one copy
  of a repeated word; a country that is not an ISO 3166-1 alpha-2 code. Name,
  address and parent company are suggestion-only, as in `01` and the
  OSDEV-3726 prototype, and this is the guard on them: checked against the
  value the model was sent, not taken on the reason's word.

An echoed `status` is dropped, since status is derived after the merge.

`lists.pipeline.merge` joins the two records: one change entry per field with
the final value (`rules_value` keeps the mechanical half when both layers
touched it), a flag both layers raise appears once, and a rules flag the model
resolved is listed under `withdrawn`.

Other changes from `01`:

* §1 framing corrected. The model is told it is not the last reviewer: its
  output goes to the supplier as suggestions, then to a moderator.
* The PII instruction is more precise: a person's name in place of a business,
  a contact written in words, a residential address; a business name that
  contains a person's name is not PII.
* Appendix A is OS Hub's live sector table (128 values, 28 September 2026), as
  carried in Cornell's prompt of 2026-10-15, with that prompt's mapping notes:
  a listed value is valid as written (`Food & Beverage`, `Textiles`,
  `Packaging`), `Cosmetics` and `Toiletries` map only when the cell says which
  sector, and the model does not map a value it is not confident about. The
  three notes the section above flags as backwards are gone with the old list.
  `lists/taxonomy.py` holds the same table and a test keeps the two equal.
* Each row may carry a `rules` object (what the rules layer changed and
  flagged) so the model neither repeats nor undoes it. `lists.pipeline`
  builds it (`model_input`) and merges the two records back (`merge`);
  `run_list_cleaning.py --rules-first` runs the whole split locally;
  `lists.stages` and the `auto-lists-cleaning` state machine run it deployed.

Still carried over from `01` on purpose, for OSDEV-3725 to fix:

* The sector table is a snapshot. The next refresh should come from
  `api_sector` directly, into `lists/taxonomy.py` and this prompt together.
* The OS Hub positions on open-ended worker counts (`500+` to `500`) and on
  trailing country names in addresses are now rules-layer behaviour inherited
  from `01` §4, and are confirmed or changed there, not in the prompt.

Size: 18,981 characters against 22,585 for `01`, most of the remainder being
the two appendices. Not yet deployed; the state machine's functions take
`PromptFile`, which must name a judgment-pass prompt such as `02`, and the
OSDEV-3396 gate comes first.

## Version 03: country-specific address completeness (OSDEV-3725)

`list_cleaning_03.md` is a copy of `02` with the address rule rewritten and a
few definitions loosened where the reference answers showed false flags. `02`
is untouched. The contract is unchanged: no new issue or reason codes, so
`lists/envelope.py` needs no change and neither does the OS Hub review screen.

What changed:

* `address_too_few` is no longer "fewer than two of street, city, state,
  postcode". An address is complete when it has a local identifier, a city or
  county-level place, and, in countries whose addresses normally carry one, a
  state or province. The rule lists the exceptions (Sri Lanka, India and
  Bangladesh needing three elements, Hong Kong, Macau, Singapore, small
  nations), says a postcode, a bare city name or a PO Box never counts, and
  has the model use its general knowledge for countries it does not name. A
  region is not required when the city is recognisable without it. The model
  names the missing part in its note.
* `name_incomplete`: the "under 4 characters" rule is gone; an abbreviation of
  three or more letters (UAW, DNV) is an acceptable name.
* `name_too_many`: a brief, partial address or facility-type detail, or a
  plot, unit or building number at the end of a name, is acceptable.
* `address_too_many`: a referential part of an address ("near Dapper
  Exports") is acceptable even when it names a business.
* `multiple_addresses`: several units, rooms, floors or plots within one
  building or site are one location.

Evidence (803-row hand-reviewed test list, Opus 5, batch size 20, rules first;
method and numbers on OSDEV-3725 and the OSDEV-3727 cost page): flag recall
rose from 42.8% to 77.9% at medium effort (74.8% at low) and precision from
80.0% to 91.5% (90.8% at low), with field accuracy unchanged at 99.3%. Cost is
about 25% higher than `02` at the same effort, almost all of it extra
reasoning, not the longer prompt.

`03` is 22,251 characters, about 1.5% shorter than `01`'s 22,585 and 17% longer
than `02`. `tests/test_lists_prompt03.py` is the `02` test file pointed at
`03`, with the length guard made relative to `02` (no more than 25% longer)
because `03` is not meant to be held below `01`.

`03` was the prompt of record from OSDEV-3725 until `03b` (below) replaced it
in `samconfig.toml` (the `lists` env), which names the prompt of record with
`Effort=low BatchSize=20`, the settings `03` was measured with, so a plain
`sam deploy --config-env lists` ships that configuration. The template's
`Effort` default is `low` too, but on an existing stack `sam deploy` keeps the
previous value of any parameter it is not given, which is why the config names
it rather than relying on the default. `PromptFile` and `PromptVersion`
still have no defaults in `template-lists.yaml`, and merging does not deploy
anything: production changes only when someone runs the deploy, which should
wait for the OSDEV-3396 gate. The explicit form is:

```sh
sam deploy --config-env lists \
  --parameter-overrides PromptFile=list_cleaning_03.md PromptVersion=03
```

## Version 03b: 03 excluding the errors the review screen cannot support (OSDEV-4002)

`list_cleaning_03_excluding_unsupported_errors.md` is `03` with
`multiple_addresses`, `multiple_names` and `column_swap` taken out of the issue
table and named in a "never emit" line instead. Those three need an action the
contributor's review screen cannot offer yet: adding a row, or changing another
field of the same row. The only other difference is two sentences that said the
rules layer flags a sector cell with no recognisable sector, which it no longer
does (see below). No code or reason codes change.

The prompt is the whole switch: there is no setting or output filter, so a flag
is turned back on by deploying a prompt that asks for it. The model may still
emit one of the three, and `lists/envelope.py` still accepts them.

**Version label.** Unlike `list_cleaning_<nn>.md`, the file name does not end in
the version, so the runner cannot read it from the name: pass it explicitly,
`--prompt-version 03b` locally and `PromptVersion=03b` on the stack.

`03b` is the prompt of record: `samconfig.toml` names it, so a plain
`sam deploy --config-env lists` ships it. It went live on the `auto-lists`
stack on 2026-12-03. The explicit form is:

```sh
sam deploy --config-env lists \
  --parameter-overrides \
    PromptFile=list_cleaning_03_excluding_unsupported_errors.md PromptVersion=03b
```

**Rules layer.** The same change also stops `lists/rules.py` raising
`sector_unrecognized`. A cell with no exact sector is usually a product
("Hardware", "Denim", "Yarn"), which the reviewed answers leave unflagged, and
string matching cannot tell that from a value that is plainly wrong ("Mixing",
"Tier 1"): of 51 cells flagged on the 803-row test list, 2 were wrong. The code
stays in the catalog, and the mapping of sector words is unchanged. A narrower
model-owned flag for a cell that is neither a sector nor a product needs an
explanation on the OS Hub review screen, so it waits for the next OS Hub release.
