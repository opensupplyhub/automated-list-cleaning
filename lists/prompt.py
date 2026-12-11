"""Prompt loading; the prompt is versioned config, not code (OSDEV-3397 AC2).

`PROMPT_FILE` names a file under `prompts/lists/`, so shipping a revision is a
file add plus a template change with no code edit.
"""

import os
from functools import lru_cache

# Prompts live beside the package inside the Lambda image. Resolving relative to
# this file rather than the working directory keeps local test runs and the
# deployed image on the same path.
_PROMPT_ROOT = os.path.join(os.path.dirname(os.path.dirname(__file__)), "prompts", "lists")


# The two contracts a prompt can be written for. "full" is the whole job in
# one prompt (01): raw rows in, status out. "rules_first" is the judgment pass
# (02): post-rules rows in, model-only records out. Sending one the other's
# input fails every batch, so the pairing is checked wherever a prompt is
# configured rather than discovered from the failures.
FULL = "full"
RULES_FIRST = "rules_first"
_RULES_FIRST_MARK = "the judgment pass"


def contract_of(prompt_file: str) -> str:
    """Which contract `prompt_file` is written for, from its first line: a
    judgment-pass prompt says so in its title. `PROMPT_CONTRACT` overrides."""
    declared = os.getenv("PROMPT_CONTRACT")
    if declared:
        if declared not in (FULL, RULES_FIRST):
            raise RuntimeError(f"PROMPT_CONTRACT must be {FULL!r} or {RULES_FIRST!r}, got {declared!r}")
        return declared
    first_line = load(prompt_file).splitlines()[0]
    return RULES_FIRST if _RULES_FIRST_MARK in first_line.lower() else FULL


class PromptContractMismatch(RuntimeError):
    """The deployed prompt is not written for the input it was sent. A
    configuration error: never retried, since it fails the same way each time."""


@lru_cache(maxsize=None)
def load(prompt_file: str) -> str:
    """Read a prompt file. Cached, so warm invocations do not re-read it."""
    # The prompt file name comes from our own template, not from user input, but
    # confining it to the prompt directory costs nothing and keeps a future
    # config mistake from reading an arbitrary file into the system prompt.
    resolved = os.path.realpath(os.path.join(_PROMPT_ROOT, prompt_file))
    if not resolved.startswith(os.path.realpath(_PROMPT_ROOT) + os.sep):
        raise RuntimeError(f"PROMPT_FILE {prompt_file!r} resolves outside the prompt directory")

    if not os.path.isfile(resolved):
        raise RuntimeError(f"prompt file not found: {resolved}")

    with open(resolved, encoding="utf-8") as handle:
        text = handle.read()

    if not text.strip():
        raise RuntimeError(f"prompt file is empty: {resolved}")

    return text
