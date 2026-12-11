"""Deterministic rules: the half of the list-cleaning prompt that is string
handling rather than judgment (OSDEV-3724).

`run(rows)` takes the same row payload the pipeline takes ({row, country,
name, ...}) and returns, in the prompt's own record shape (§7), every change
and issue that can be produced from the row's content plus a table. Each entry
carries `source: "rules"` so a downstream reader can tell it from a model
decision. The model then sees the post-rules rows (`RulesResult.rows`) and is
asked only for the codes this module does not emit.

Pure Python: no AWS, no SDK, no network. Deterministic: the same input gives
byte-identical output, which the model never did for the file pass.

Rule order follows prompt §4 so a field touched by several rules carries one
change entry with the reason codes joined by "+", exactly as the prompt asks.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

import ftfy
import pycountry

from . import envelope
from . import taxonomy as T

SOURCE = "rules"
MAX_TEXT = 200

# --- Codes this module owns ----------------------------------------------------

# §4 corrections produced here. `spelling`, `sector_mapping` beyond exact
# variants and `facility_type_mapping` beyond exact variants stay with the model.
RULE_REASONS: frozenset[str] = frozenset({
    "whitespace", "quotes", "filler_text", "encoding", "country_code",
    "separators", "workers_format", "casing", "duplicate_token",
    "country_in_address", "name_in_address", "business_name_in_address",
    "sector_mapping", "facility_type_mapping",
})

# §5 issues produced here. `pii` is emitted only for phones and emails; person
# names stay with the model. `country_address_mismatch` is emitted only in the
# sub-case §4 defines mechanically. `address_too_many` is not emitted here: a
# PO Box beside a street is `address_po_box` (decision of 2026-11-12).
# `sector_unrecognized` stays in the catalog as the rules layer's code but is
# not raised for now; see `rule_sector_mapping`.
RULE_CODES: frozenset[str] = frozenset({
    "empty_row", "missing_name", "missing_address", "missing_country",
    "unknown_country", "address_po_box", "pii", "too_long",
    "non_roman_characters", "repeated_names", "sector_unrecognized",
    "country_address_mismatch",
})

# Severity is the contract's, not this module's: `envelope.validate_issue`
# rejects any disagreement, so a second copy here could only ever be wrong.
assert RULE_CODES <= envelope.KNOWN_CODES, RULE_CODES - envelope.KNOWN_CODES
MUST_FIX: frozenset[str] = RULE_CODES & envelope.MUST_FIX_CODES


def severity_of(code: str) -> str:
    return "must_fix" if code in envelope.MUST_FIX_CODES else "internal_note"


# --- Result shape ----------------------------------------------------------------

@dataclass
class RowWork:
    """Mutable scratch space for one row while the rules run."""

    row: int
    values: dict[str, str]            # current value per field (template + extras)
    reasons: dict[str, list[str]] = field(default_factory=dict)   # field -> codes
    issues: list[dict] = field(default_factory=list)
    removed_reason: str | None = None
    duplicate_of: int | None = None
    blanked: dict[str, str] = field(default_factory=dict)   # field -> filler text removed
    pre_trim: dict[str, str] = field(default_factory=dict)  # name / address before suggested trims

    def set(self, fld: str, value: str, reason: str) -> None:
        """Apply a correction, recording the reason. No-op when nothing changes."""
        if value == self.values.get(fld, ""):
            return
        self.values[fld] = value
        self.reasons.setdefault(fld, [])
        if reason not in self.reasons[fld]:
            self.reasons[fld].append(reason)

    def flag(self, code: str, fld: str, note: str) -> None:
        if any(i["code"] == code and i["field"] == fld for i in self.issues):
            return
        self.issues.append({"code": code, "severity": severity_of(code),
                            "field": fld, "note": note, "source": SOURCE})


@dataclass
class RulesResult:
    file_pass: dict
    records: list[dict]
    rows: list[dict]      # post-rules rows, the model's input


# --- Small helpers ----------------------------------------------------------------

_WS = re.compile(r"[\s  -​ 　]+")
_LEAD_PUNCT = re.compile(r"^[\s,;:\-_/\\|*]+")
_TRAIL_PUNCT = re.compile(r"[\s,;:\-_/\\|*]+$")


def _s(value) -> str:
    return "" if value is None else str(value)


def _norm_key(value: str) -> str:
    """Lower-case, punctuation-free, single-spaced key for table lookups."""
    value = unicodedata.normalize("NFKD", _s(value))
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = re.sub(r"[^\w\s]+", " ", value.lower())
    return _WS.sub(" ", value).strip()


def whole_words(phrase: str) -> re.Pattern:
    """`phrase` as a whole run of words, in any case and spacing.

    Several rules look for a known phrase inside a longer value. Matching a
    bare substring ("cut and sew" inside "Cut and Sewing") and then writing
    back the table's spelling instead of the text found is how a rule ends up
    rewriting a value it was only meant to recognise. Callers use the match
    object's own text, never the phrase.
    """
    body = r"\s+".join(re.escape(tok) for tok in phrase.split())
    return re.compile(rf"(?<![^\W_]){body}(?![^\W_])", re.IGNORECASE)


def _is_filler(value: str, fld: str | None = None) -> bool:
    raw = _s(value).strip()
    # "NA" and "NO" are Namibia and Norway. In the country column an upper-case
    # ISO code is a country, whatever the filler table says; without this a
    # correctly converted "Norway" is reported back as a blank cell. Lower-case
    # "na" / "no" there still read as placeholders, which is how they are typed.
    if fld == "country" and raw in _ISO2:
        return False
    return raw.lower() in T.FILLER


def _is_blank(value: str, fld: str | None = None) -> bool:
    return not _s(value).strip() or _is_filler(value, fld)


# --- Country ----------------------------------------------------------------------

_ISO2 = T.ISO2
def _build_country_index() -> dict[str, str]:
    index: dict[str, str] = {}
    for c in pycountry.countries:
        for attr in ("name", "official_name", "common_name"):
            value = getattr(c, attr, None)
            if value:
                index[_norm_key(value)] = c.alpha_2
                # "Korea, Republic of" -> "republic of korea"
                if "," in value:
                    head, _, tail = value.partition(",")
                    index[_norm_key(f"{tail} {head}")] = c.alpha_2
                    index[_norm_key(head)] = index.get(_norm_key(head), c.alpha_2)
        index[c.alpha_3.lower()] = c.alpha_2
    # Aliases win over anything the ISO tables derived (e.g. a bare "korea").
    for key, code in T.COUNTRY_ALIASES.items():
        index[_norm_key(key)] = code
    return index


# Built at import, complete before anything can read it. A lazily filled
# module dict was visible half-built to a second thread, which would have
# turned "Norway" into `unknown_country` the day the rules ran in a pool.
_COUNTRY_INDEX: dict[str, str] = _build_country_index()


def country_code(value: str) -> str | None:
    """ISO2 for a recognisable country value, else None."""
    raw = _s(value).strip()
    if not raw:
        return None
    upper = raw.upper()
    if len(upper) == 2 and upper in _ISO2:
        return upper
    index = _COUNTRY_INDEX
    key = _norm_key(raw)
    if key in index:
        return index[key]
    # "The Netherlands", "Republic of X", trailing parentheticals.
    for pattern in (r"^the\s+", r"^republic\s+of\s+", r"^kingdom\s+of\s+",
                    r"^state\s+of\s+", r"\s*\(.*\)$"):
        stripped = re.sub(pattern, "", key).strip()
        if stripped and stripped in index:
            return index[stripped]
    return None


def _country_names(code: str) -> set[str]:
    """Every spelling of `code` the rules will recognise at the end of an address."""
    names: set[str] = set()
    c = pycountry.countries.get(alpha_2=code)
    if c is None:
        return names
    for attr in ("name", "official_name", "common_name"):
        value = getattr(c, attr, None)
        if value:
            names.add(_norm_key(value))
            if "," in value:
                head, _, tail = value.partition(",")
                names.add(_norm_key(f"{tail} {head}"))
                names.add(_norm_key(head))
    names.add(c.alpha_3.lower())
    for key, alias_code in T.COUNTRY_ALIASES.items():
        # "Wales" in the country column means GB; at the end of an address it
        # is the locality the geocoder needs, not a repeat of the country.
        if alias_code == code and key not in T.COUNTRY_COLUMN_ONLY_ALIASES:
            names.add(_norm_key(key))
    return names


# --- Text rules (prompt §4, in order) ---------------------------------------------

def rule_whitespace(w: RowWork) -> None:
    for fld in T.TEMPLATE_FIELDS:
        value = _s(w.values.get(fld))
        fixed = _WS.sub(" ", value).strip()
        w.set(fld, fixed, "whitespace")


# A final period is stray unless it closes an abbreviation: a legal form
# ("Ltd.", "Co.", "Sti.", "LTDA ME."), a street or title abbreviation, an
# initialism ("U.S.A."), or the last of a run of abbreviations ("TIC. LTD.
# STI."). "DHAKA.", "…Printing Factory." and "PIN:-624613." lose it. The word
# is the last run of letters or digits, so an address with no spaces
# ("…ANJIEROAD,CHAOZHOU.") is read the same way.
_KEEP_FINAL_PERIOD = frozenset(T.LEGAL_SUFFIXES) | frozenset(
    "st rd ave av blvd dr ln no nr opp dist distt apt bldg fl flr est ind indl mfg bros jr sr "
    "ext extn po tel sec ph km mr mrs ms prof etc cad cd sok sk mah mh jl kec kab col "
    "sti tic san me epp eireli distr twr".split())
_TEXT_FIELDS = ("name", "address", "parent_company")
_FINAL_WORD = re.compile(r"([^\W_]+)\.$")


def _strip_final_period(value: str) -> str:
    m = _FINAL_WORD.search(value)
    if not m:
        return value
    word, before = m.group(1).lower(), value[:m.start()].rstrip()
    # One or two letters is an abbreviation more often than a word: "TP.", "NT.".
    if (len(word) <= 2 and word.isalpha()) or word in _KEEP_FINAL_PERIOD or before.endswith("."):
        return value
    # A legal form before it makes this one too: "LTDA ME.", "S.A. DE C.V."
    previous = before.split()[-1].strip("(),;:").lower() if before.split() else ""
    if previous in T.LEGAL_SUFFIXES and len(word) <= 3:
        return value
    return value[:-1].rstrip()


def _strip_stray(value: str, fld: str) -> str:
    fixed = value.replace('"', "").replace("“", "").replace("”", "")
    fixed = _LEAD_PUNCT.sub("", fixed)
    # Excel's text marker, a leading apostrophe or backtick, is not part of
    # the value. Dutch "'t" and "'s" are.
    if fixed[:1] in "'’‘`" and not re.match(r"^['’][ts](?![A-Za-z])", fixed, re.IGNORECASE):
        fixed = _LEAD_PUNCT.sub("", fixed[1:])
    fixed = _TRAIL_PUNCT.sub("", fixed)
    if fld in _TEXT_FIELDS:
        # A closing bracket with no opener: "M.E.S. (UK) LIMITED)".
        while fixed.endswith(")") and fixed.count(")") > fixed.count("("):
            fixed = _TRAIL_PUNCT.sub("", fixed[:-1])
        fixed = _TRAIL_PUNCT.sub("", _strip_final_period(fixed))
    if fld == "address":
        # An empty comma segment: "26, Mirpur Road, , Dhaka".
        fixed = re.sub(r",(?:\s*,)+", ",", fixed)
    return _WS.sub(" ", fixed).strip()


def rule_quotes(w: RowWork) -> None:
    for fld in T.TEMPLATE_FIELDS:
        value = w.values.get(fld, "")
        if _is_filler(value, fld):
            continue  # `rule_filler` owns these (§4 order: whitespace, quotes, filler)
        w.set(fld, _strip_stray(value, fld), "quotes")


def rule_filler(w: RowWork) -> None:
    # Required fields: blanked and flagged later by `rule_missing`. Optional
    # fields: blanked, no flag (§4).
    for fld in T.TEMPLATE_FIELDS:
        if w.values.get(fld) and _is_filler(w.values[fld], fld):
            w.blanked[fld] = w.values[fld]
            w.set(fld, "", "filler_text")


def _narrow_if_latin(text: str) -> str:
    """Full-width punctuation and letters become ASCII only in text that is
    otherwise Latin: there a "，" is what U+002C turned into on the way in.
    In Japanese or Chinese text the same characters are correct, and
    narrowing them both rewrites a valid value as a "mojibake repair" and
    moves where the comma rules cut the address."""
    if not any("\uff01" <= ch <= "\uff5e" or ch == "\u3000" for ch in text):
        return text
    if _has_non_latin(text):
        return text
    return ftfy.fixes.fix_character_width(text)


def rule_encoding(w: RowWork) -> None:
    for fld in T.TEMPLATE_FIELDS:
        value = w.values.get(fld, "")
        if not value or value.isascii():
            continue
        # Only mojibake repair. Quotes were handled above, ligatures are not
        # errors, and normalisation would make an NFD input look edited.
        fixed = ftfy.fix_text(value, normalization=None, uncurl_quotes=False,
                              fix_latin_ligatures=False, fix_character_width=False)
        fixed = _narrow_if_latin(_fix_mac_roman(fixed))
        w.set(fld, fixed, "encoding")


# UTF-8 read as Mac Roman ("Guimar√£es", "S√£o Paulo"): every two-byte UTF-8
# sequence for a Latin accent starts with 0xC3, which Mac Roman shows as "√".
# ftfy does not detect this encoding, so it is tried directly, and the result
# is used only when the round trip succeeds and removes the tell-tale.
_MAC_ROMAN_TELL = "\u221a"  # √


def _fix_mac_roman(value: str) -> str:
    if _MAC_ROMAN_TELL not in value:
        return value
    try:
        fixed = value.encode("mac_roman").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return value
    return fixed if _MAC_ROMAN_TELL not in fixed else value


def rule_country_code(w: RowWork) -> None:
    value = w.values.get("country", "")
    if not value:
        return
    code = country_code(value)
    if code is not None:
        w.set("country", code, "country_code")
    # Unrecognised values are flagged by `rule_missing`.


_APPENDIX_PROTECT = sorted(
    {v for v in T.FACILITY_TYPES + T.PROCESSING_TYPES + T.SECTORS
     + tuple(T.FACILITY_ALIASES) + tuple(T.SECTOR_ALIASES)
     if re.search(r"[,/]|\band\b", v, re.IGNORECASE)},
    key=len, reverse=True,
)
_PROTECT_PATTERNS = tuple(whole_words(phrase) for phrase in _APPENDIX_PROTECT)


def split_multi(value: str) -> list[str]:
    """Split a multi-value cell on the separators §4 names, protecting
    appendix values that themselves contain a comma, slash or "and".

    A phrase is protected only as whole words, and what goes back is the text
    that was there: every part returned is a verbatim piece of the input.
    """
    protected: dict[str, str] = {}

    def stash(match: re.Match) -> str:
        token = f"\x00{len(protected)}\x00"
        protected[token] = match.group(0)
        return token

    work = value
    for pattern in _PROTECT_PATTERNS:
        work = pattern.sub(stash, work)
    parts = re.split(r"\s*(?:\||,|;|/|\band\b)\s*", work)
    out = []
    for part in parts:
        part = part.strip()
        # Longest token first: token 1 is a prefix of token 10.
        for token in sorted(protected, key=len, reverse=True):
            part = part.replace(token, protected[token])
        if part:
            out.append(part)
    return out


def rule_separators(w: RowWork) -> None:
    for fld in T.MULTI_VALUE_FIELDS:
        value = w.values.get(fld, "")
        if not value:
            continue
        w.set(fld, "|".join(split_multi(value)), "separators")


# One number as contributors write it: comma thousands ("1,200", the prompt's
# own example), dot / space / apostrophe thousands when the leading group is
# one or two digits ("1.200", "12 500": with three it could as easily be two
# numbers), or a plain integer, optionally an Excel float ("1200.0").
_NUM = r"\d{1,3}(?:,\d{3})+|\d{1,2}(?:[.  '’]\d{3})+|\d+(?:\.0+)?(?![\d.,])"
_WORKERS_RANGE = re.compile(rf"({_NUM})\s*(?:-|–|—|to|~|/)\s*({_NUM})", re.IGNORECASE)
_WORKERS_SINGLE = re.compile(_NUM)


_GROUPED = re.compile(r"\d{1,3}(?:,\d{3})+|\d{1,2}(?:[.  '’]\d{3})+")


def _to_int(text: str) -> int:
    # "2.000" is two thousand (grouped), "350.0" is an Excel float.
    if not _GROUPED.fullmatch(text):
        text = re.sub(r"\.0+$", "", text)
    return int(re.sub(r"\D", "", text))


# The words a count is written with. Anything else beside the number means the
# cell is not a count the rule understands: "10-Jan" is a range Excel turned
# into a date, and reading it as 10 stores a guess as a fact.
_WORKERS_WORDS = frozenset(
    "approx approximately about around ca circa c over under above below more less than up to "
    "nearly almost workers worker employees employee staff people persons person pax nos "
    "total full time".split())


def _only_count_words(rest: str) -> bool:
    if re.search(r"\d|[-–—/]", rest):          # digits left over, or a dangling range mark
        return False
    return all(word.lower() in _WORKERS_WORDS for word in re.findall(r"[^\W\d_]+", rest))


def parse_workers(value: str) -> str | None:
    """`N` or `lo-hi` when the value holds exactly one number or one range and
    nothing else but the words counts are written with ("approx 500",
    "100-200 workers", "500+"). None otherwise: the value is then kept as
    given, because a guess here is stored as a fact."""
    m = _WORKERS_RANGE.search(value)
    if m:
        if _only_count_words(value[:m.start()] + " " + value[m.end():]):
            lo, hi = _to_int(m.group(1)), _to_int(m.group(2))
            return f"{lo}-{hi}" if lo <= hi else f"{hi}-{lo}"
        return None
    m = _WORKERS_SINGLE.search(value)
    if m and _only_count_words(value[:m.start()] + " " + value[m.end():]):
        return str(_to_int(m.group(0)))
    return None


def rule_workers(w: RowWork) -> None:
    value = w.values.get("number_of_workers", "")
    if not value:
        return
    if not re.search(r"\d", value):
        w.set("number_of_workers", "", "filler_text")
        return
    fixed = parse_workers(value)
    if fixed is not None:
        w.set("number_of_workers", fixed, "workers_format")


# Longest first, so "sdn bhd" is found whole before "bhd" is found alone.
_SUFFIX_AT_END = tuple(
    (re.compile(r"(?<=[\s,])(" + r"\s+".join(re.escape(tok) for tok in key.split()) + r")(\.?)$",
                re.IGNORECASE), canonical)
    for key, canonical in sorted(T.LEGAL_SUFFIXES.items(), key=lambda kv: len(kv[0]), reverse=True))


def rule_casing(w: RowWork) -> None:
    for fld in ("name", "parent_company"):
        value = w.values.get(fld, "")
        for pattern, canonical in _SUFFIX_AT_END:
            m = pattern.search(value)
            if not m:
                continue
            raw = m.group(1)
            # Only a lower-case suffix is a casing error; "LTD." stays (§4).
            if raw == raw.lower() and raw != canonical:
                w.set(fld, value[:m.start(1)] + canonical + m.group(2), "casing")
            break


def _country_pattern(code: str) -> str | None:
    """Alternation matching any multi-letter name of `code`, longest first."""
    names = sorted((n for n in _country_names(code) if len(n) >= 4), key=len, reverse=True)
    if not names:
        return None
    return "(?:" + "|".join(r"[\W_]+".join(re.escape(tok) for tok in n.split()) for n in names) + ")"


# A comma segment that repeats an earlier, non-adjacent one is the other
# shape of template concatenation: "Shiwan Town, Boluo, Huizhou, Shiwan Town".
# The first copy stays.
#
# * An exact repeat (after case folding) goes.
# * A loose repeat, equal to an earlier segment once a generic trailing word
#   is dropped ("Zhongshan" against "Zhongshan City"), goes only as part of a
#   repeated run: "Zhongshan City, Guangdong, Zhongshan, Guangdong". On its
#   own it is a different place: "Mexico City, Benito Juarez, Mexico" names a
#   city and then its country, and the country is not a repeat of the city.
# * Adjacent repeats are never touched: "12 Main St, New York, New York" is a
#   city and its state.
# * Numbers and very short segments are never repeats.
_GENERIC_SEGMENT_TAIL = re.compile(
    r"\s+(?:city|province|district|dist\.?|town|ward|county|state|region)$", re.I)


def _dedupe_segments(address: str) -> str:
    segments = [s.strip() for s in address.split(",")]
    exact = [_norm_key(s) for s in segments]
    loose = [_norm_key(_GENERIC_SEGMENT_TAIL.sub("", s)) for s in segments]
    kind: list[str | None] = [None] * len(segments)
    for i, key in enumerate(exact):
        if len(key) < 3 or not any(ch.isalpha() for ch in key):
            continue
        earlier = range(i - 1)                      # non-adjacent only
        if any(key == exact[j] for j in earlier):
            kind[i] = "exact"
        elif any(key == loose[j] for j in earlier):
            kind[i] = "loose"
    kept = []
    for i, segment in enumerate(segments):
        in_a_run = (i > 0 and kind[i - 1]) or (i + 1 < len(segments) and kind[i + 1])
        if kind[i] == "exact" or (kind[i] == "loose" and in_a_run):
            continue
        kept.append(segment)
    # Untouched unless a segment went: rejoining "a,b" as "a, b" is not a
    # duplicate removal and must not be recorded as one.
    return ", ".join(kept) if len(kept) < len(segments) else address


def rule_snapshot(w: RowWork) -> None:
    """Name and address as they stand before the rules that suggest removing
    part of them. Those suggestions are the contributor's to accept or reject,
    so a length check must hold for the value they have if they reject."""
    w.pre_trim = {fld: w.values.get(fld, "") for fld in ("name", "address")}


def rule_duplicate_token(w: RowWork) -> None:
    """§4 scopes this to repeats "produced by template concatenation". String
    handling can attribute two shapes to concatenation: the row's own country
    written twice ("Madrid, Spain Spain"), and a comma segment repeating an
    earlier non-adjacent one (`_dedupe_segments`). Any other immediately
    repeated word may be a real place name (Walla Walla, Baden Baden, Tan Tan
    Industrial Park, Jalan Raya Raya, New York New York), and collapsing it
    destroys the address while reporting a fix. Telling those apart needs to
    know the place, so prompt 02 gives that case to the model."""
    value = w.values.get("address", "")
    if not value:
        return
    fixed = value
    code = w.values.get("country", "")
    name = _country_pattern(code) if code in _ISO2 else None
    if name is not None:
        # Space-separated only. "Panama, Panama" and "Singapore, Singapore" are a
        # city and its country, not one name typed twice.
        pattern = re.compile(rf"(?<![\w])({name})\s+{name}(?![\w])", re.IGNORECASE)
        fixed, n = pattern.subn(r"\1", fixed)
        while n:
            fixed, n = pattern.subn(r"\1", fixed)
    w.set("address", _dedupe_segments(fixed), "duplicate_token")


def _trailing_segment(address: str) -> tuple[str, str]:
    """Split an address into (head, last segment) on the final comma."""
    if "," in address:
        head, _, tail = address.rpartition(",")
        return head.strip(), tail.strip()
    parts = address.rsplit(" ", 1)
    return (parts[0].strip(), parts[1].strip()) if len(parts) == 2 else ("", address)


def _part_of_a_longer_place(before: str, name: str) -> bool:
    """Whether `name`, found at the end of an address, is the tail of a longer
    place name: "Ireland" in "Northern Ireland", "Sudan" in "South Sudan",
    "Guinea" in "Papua New Guinea". Taking the country out of one of those
    leaves "Belfast, Northern". `before` is the text ahead of the name."""
    words = before.rsplit(",", 1)[-1].split()
    for n in range(1, min(3, len(words)) + 1):
        if country_code(" ".join(words[-n:] + [name])) is not None:
            return True
    return False


def rule_country_in_address(w: RowWork) -> None:
    address = w.values.get("address", "")
    code = w.values.get("country", "")
    if not address or code not in _ISO2:
        return
    head, tail = _trailing_segment(address)
    tail_key = _norm_key(tail.rstrip("."))
    if not tail_key or not head:
        return
    own = _country_names(code)
    if tail_key in own or tail_key == code.lower():
        # Where the country shares its name with a city (Panama, Singapore,
        # Hong Kong), a single trailing name may be the only locality in the
        # address. It is removed only when the name is there twice.
        if code in T.CITY_NAMED_COUNTRIES:
            previous = _norm_key(head.rsplit(",", 1)[-1])
            if previous not in own:
                return
        w.set("address", head.rstrip(" ,"), "country_in_address")
        return
    if code in T.CITY_NAMED_COUNTRIES:
        return      # the no-comma forms below cannot tell the city from the country
    # "…, Hoo, Kent United Kingdom": a multi-word name with no comma before it.
    # `_trailing_segment` only sees the last word there, so match the name itself.
    name = _country_pattern(code)
    if name:
        m = re.search(rf"[\s,]+({name})\.?$", address, re.IGNORECASE)
        if (m and address[:m.start()].strip(" ,")
                and not _part_of_a_longer_place(address[:m.start()], m.group(1))):
            w.set("address", address[:m.start()].rstrip(" ,"), "country_in_address")
            return
    # "…Driffield YO25 9FQ UK.": a short alias as the last word, no comma. The
    # ISO code itself is excluded here: a bare "IN", "CA" or "DE" after a town
    # is a state far more often than the country.
    last = address.rsplit(" ", 1)
    if len(last) == 2:
        word = _norm_key(last[1].rstrip("."))
        if (len(word) >= 2 and word in own and word != code.lower() and last[0].strip(" ,")
                and not _part_of_a_longer_place(last[0], last[1].rstrip("."))):
            w.set("address", last[0].rstrip(" ,"), "country_in_address")
            return
    # A different country, only when the segment is unambiguously a country
    # name: two-letter tails are state and province codes far more often.
    # A name that is also an ordinary place (Georgia the US state; Jordan,
    # Chad and Lebanon the towns) is not evidence of another country.
    if len(tail_key) >= 4 and tail_key not in T.PLACE_NAMES_THAT_ARE_COUNTRIES:
        other = country_code(tail)
        if other and other != code:
            w.flag("country_address_mismatch", "address",
                   f"The address ends in '{tail}', which is not in {code}. "
                   "Please check the country column against the address.")


def rule_name_in_address(w: RowWork) -> None:
    name, address = w.values.get("name", ""), w.values.get("address", "")
    if not name or not address:
        return
    pattern = re.compile(r"^" + re.escape(name) + r"\s*(?:,|-|–|;|:)\s*", re.IGNORECASE)
    fixed = pattern.sub("", address, count=1)
    if fixed and fixed != address:
        w.set("address", fixed, "name_in_address")


_SUFFIX_WORDS = sorted(T.LEGAL_SUFFIXES, key=len, reverse=True)
_SEGMENT_SUFFIX = re.compile(
    r"(?:^|\s)(?:" + "|".join(re.escape(s) for s in _SUFFIX_WORDS) + r")\.?$",
    re.IGNORECASE)


def rule_business_name_in_address(w: RowWork) -> None:
    """The mechanical half of §4 `business_name_in_address`: a leading segment
    that ends in a legal suffix, or equals the row's parent company, is a
    business name and is removed. Deciding whether some other leading segment
    is a business name is the model's."""
    address = w.values.get("address", "")
    if "," not in address:
        return
    segment, _, rest = address.partition(",")
    segment, rest = segment.strip(), rest.strip()
    if not rest:
        return
    parent = _norm_key(w.values.get("parent_company", ""))
    if _SEGMENT_SUFFIX.search(segment) or (parent and _norm_key(segment) == parent):
        w.set("address", rest, "business_name_in_address")


def _plural_forms(key: str) -> list[str]:
    """The key itself, then its singular and plural variants: Appendix A mixes
    both ("Apparel", "Beverages", "Textile Mills"), so an input may differ from
    its sector in either direction."""
    forms = [key]
    if key.endswith("ies"):
        forms.append(key[:-3] + "y")
    if key.endswith("es"):
        forms.append(key[:-2])
    if key.endswith("s"):
        forms.append(key[:-1])
    if key.endswith("y"):
        forms.append(key[:-1] + "ies")
    forms += [key + "s", key + "es"]
    return forms


def _sector_key(value: str) -> str:
    """Like `_norm_key`, but "&" and "and" are the same connector and are kept:
    "Food and Beverage" is "Food & Beverage", while "Apparel & Accessories" is
    not the sector "Apparel Accessories"."""
    return _norm_key(re.sub(r"\s*&\s*", " and ", _s(value)))


_SECTOR_INDEX = {_sector_key(s): s for s in T.SECTORS}
_FACILITY_INDEX = {_norm_key(v): v for v in T.FACILITY_TYPES + T.PROCESSING_TYPES}


def map_sector(value: str) -> str | None:
    key = _sector_key(value)
    for form in _plural_forms(key):
        if form in _SECTOR_INDEX:
            return _SECTOR_INDEX[form]
    return T.SECTOR_ALIASES.get(key) or T.SECTOR_ALIASES.get(_norm_key(value))


def map_facility(value: str) -> str | None:
    key = _norm_key(value)
    if key in _FACILITY_INDEX:
        return _FACILITY_INDEX[key]
    return T.FACILITY_ALIASES.get(key) or T.FACILITY_ALIASES.get(_s(value).strip().lower())


def rule_sector_mapping(w: RowWork) -> None:
    value = w.values.get("sector_product_type", "")
    if not value:
        return
    parts = value.split("|")
    mapped = [map_sector(p) or p for p in parts]
    # Sector first (§3), products after, original order otherwise.
    sectors = [p for p in mapped if p in T.SECTORS]
    products = [p for p in mapped if p not in T.SECTORS]
    fixed = "|".join(dict.fromkeys(sectors + products))
    w.set("sector_product_type", fixed, "sector_mapping")
    # TURNED OFF (OSDEV-4002): `sector_unrecognized` is not raised for now.
    #
    # Why: a cell with no exact sector is usually a product ("Hardware", "Denim",
    # "Yarn"), which the reviewed answers leave unflagged, and string matching
    # cannot tell that from a value that is plainly wrong ("Mixing", "Tier 1").
    # Of 51 cells flagged on the 803-row test list only 2 were wrong.
    #
    # TO PUT IT BACK once sectors / product types are handled better (this is
    # waiting on the next OS Hub release, which needs review-screen wording for
    # a narrower flag):
    #   1. Uncomment the three lines below (and narrow the condition if the new
    #      definition is "neither a sector nor a product").
    #   2. lists/pipeline.py: uncomment the `taxonomy` import and the
    #      `sector_unrecognized` branch in `_resolves` (both marked RESTORE with
    #      sector_unrecognized).
    #   3. Tests: uncomment everything marked "RESTORE with sector_unrecognized"
    #      in tests/test_lists_rules.py (three places: one assertion and two
    #      tests) and tests/test_lists_merge.py (one test).
    #   4. Prompts: list_cleaning_03_excluding_unsupported_errors.md no longer
    #      mentions the flag in section 1 ("What the rules layer has already
    #      flagged": "a sector cell with no recognisable sector" was removed)
    #      or at the end of the sector_mapping rule ("; the rules layer has
    #      already flagged it" was removed), and still lists the code under
    #      "Codes you must never emit".
    #        - If it comes back as a rules flag: put those two pieces of text
    #          back (they are in prompt 03 on main).
    #        - If it becomes model-owned instead, do ALL of these, or the flag
    #          will silently never fire: move it from RULE_CODES to MODEL_CODES
    #          (lists/envelope.py and lists/rules.py); add it to the prompt's
    #          issue table; remove it from the "Codes you must never emit"
    #          line (that line overrides the table).
    #   5. Docs: update the "Rules layer" paragraph in prompts/lists/README.md.
    #   6. output/score_runs.py (untracked scorer): remove sector_unrecognized
    #      from REMOVED_BY_VERSION["03b"].
    # if not sectors:
    #     w.flag("sector_unrecognized", "sector_product_type",
    #            f"None of '{value}' matches an OS Hub sector.")


def rule_facility_mapping(w: RowWork) -> None:
    value = w.values.get("facility_type_processing_type", "")
    if not value:
        return
    mapped = [map_facility(p) or p for p in value.split("|")]
    w.set("facility_type_processing_type", "|".join(dict.fromkeys(mapped)),
          "facility_type_mapping")


# --- Issue rules (prompt §5, the deterministic ones) ------------------------------

def rule_missing(w: RowWork) -> None:
    if all(_is_blank(w.values.get(f, ""), f) for f in w.values if f != "row"):
        w.removed_reason = "empty"
        w.flag("empty_row", "row", "Every cell in this row is blank, so it was removed.")
        return
    for fld in T.REQUIRED_FIELDS:
        if _is_blank(w.values.get(fld, ""), fld):
            was = w.blanked.get(fld)
            what = (f"The {fld} cell holds '{was}', which is a placeholder." if was
                    else f"The {fld} cell is blank.")
            w.flag(f"missing_{fld}", fld, f"{what} Please add the facility's {fld}.")
    country = w.values.get("country", "")
    address = w.values.get("address", "")
    if address and country in _ISO2:
        own = _country_names(country) | {country.lower()}
        segments = [_norm_key(s) for s in address.split(",") if s.strip()]
        if segments and all(s in own for s in segments):
            w.flag("missing_address", "address",
                   f"The address only says '{address}', which is the country. Please "
                   "give the facility's street address, town and postal code.")
    if country and country not in _ISO2:
        w.flag("unknown_country", "country",
               f"'{country}' was not recognised as a country. Please use the "
               "country's name or its two-letter ISO code.")


# Written out, a post box needs no number to be one.
_PO_BOX_WORDS = (
    r"p\.?\s*[o0]\.?\s*box|post\s*office\s*box|postal\s*bag|gpo\s*box|private\s*bag|"
    r"bo[iî]te\s*postale|caixa\s*postal|apartado\s*postal|casilla\s*de\s*correos?")
# An abbreviation is also an ordinary word or a place name ("BP Agraharam" is
# a district of Erode), so it is a post box only with its number. Every match
# blocks the row, which is why these are held to the stricter form.
_PO_BOX_ABBREVIATIONS = r"p\.?\s*o\.?\s*b\.?|b\.?\s?p\.?|pmb|casilla"
_PO_BOX_NUMBER = r"[\s.:#-]*(?:n[o°º]\.?\s*)?\d+"
_PO_BOX = re.compile(
    rf"\b(?:{_PO_BOX_WORDS})\b[\s.:#-]*\d*|"
    rf"\b(?:{_PO_BOX_ABBREVIATIONS})(?:{_PO_BOX_NUMBER})",
    re.IGNORECASE)
# "HighwayP.O. Box. # 66": no word boundary before the P. Case-sensitive on
# the P and requiring "Box", so "Depot box" is not one.
_PO_BOX_GLUED = re.compile(r"(?<=[a-z0-9])P\.?\s?[O0]\.?\s?[Bb][Oo][Xx]\b[\s.:#-]*\d*")
# A house or plot number is one to three digits before a word. Four or more
# is a postcode: "PO Box 55, 1216 Dhaka" has no street in it.
_STREET_DETAIL = re.compile(
    r"(?<!\d)\d{1,3}[A-Za-z]?\s*[,/-]?\s*[A-Za-zÀ-ɏ]{2,}|"
    r"\b(?:road|rd|street|st|avenue|ave|lane|ln|blvd|boulevard|plot|highway|hwy|"
    r"drive|dr|way|industrial|estate|zone|building|bldg|block|sector|"
    r"village|mouza|km|jalan|jl|calle|rue|strasse|straße|via|no\.?)\b",
    re.IGNORECASE)


def rule_po_box(w: RowWork) -> None:
    """Every PO Box blocks, whatever else the address holds.

    OS Hub's decision of 2026-11-12, which departs from §5 of the prompt of
    record (there a PO Box beside a street is an `address_too_many` note). The
    text is left alone: the contributor removes the box or supplies the street.
    """
    address = w.values.get("address", "")
    m = _PO_BOX.search(address) or _PO_BOX_GLUED.search(address)
    if not m:
        return
    remainder = (address[:m.start()] + " " + address[m.end():]).strip(" ,")
    if _STREET_DETAIL.search(remainder):
        box = m.group(0).strip(" .:#-,")
        w.flag("address_po_box", "address",
               f"The address includes a PO Box ('{box}'). Please remove it and "
               "give only the street address of the facility.")
        return
    w.flag("address_po_box", "address",
           f"The address '{address}' has no street. Please give the street "
           "address of the facility.")


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(
    r"(?:(?:\b(?:tel|telephone|phone|mob|mobile|cell|ph|fax|whatsapp)\b[\s.:#-]*)|\+)"
    r"[\d(][\d\s().-]{6,}\d", re.IGNORECASE)


def rule_pii(w: RowWork) -> None:
    """Any phone number or email in a name, address or parent company is
    `pii` at must_fix, whoever it belongs to. Prompt 01 §5 words `pii` as a
    personal detail "in place of a business", which would let a labelled
    office phone through; OS Hub's position (decided 2026-11-10, OSDEV-3724)
    is that contact details do not belong in a published address at all, so
    the row is blocked until they are removed. Telling a person's name from
    a business name is the model's half."""
    for fld in ("name", "address", "parent_company"):
        value = w.values.get(fld, "")
        if not value:
            continue
        if _EMAIL.search(value):
            w.flag("pii", fld, f"The {fld} contains an email address. Please "
                                 "remove personal contact details.")
        elif _PHONE.search(value):
            w.flag("pii", fld, f"The {fld} contains a phone number. Please "
                                 "remove personal contact details.")


def rule_too_long(w: RowWork) -> None:
    for fld in ("name", "address"):
        value = w.values.get(fld, "")
        longest = max(len(value), len(w.pre_trim.get(fld, value)))
        if longest > MAX_TEXT:
            hint = (f" The suggested change to this {fld} would bring it to {len(value)}."
                    if len(value) <= MAX_TEXT else "")
            w.flag("too_long", fld, f"The {fld} is {longest} characters; OS Hub "
                                    f"accepts up to {MAX_TEXT}. Please shorten it.{hint}")


# Letters by Unicode category whose names do not say LATIN but which belong to
# Latin-script text: "Nº 1000", "1ª planta", "µ".
_LATIN_CONTEXT = frozenset("ºªµ")


def _has_non_latin(value: str) -> bool:
    for ch in value:
        if not ch.isalpha() or ch in _LATIN_CONTEXT:
            continue
        try:
            name = unicodedata.name(ch)
        except ValueError:
            return True
        if "LATIN" not in name:
            return True
    return False


def rule_non_roman(w: RowWork) -> None:
    for fld in T.TEMPLATE_FIELDS:
        if _has_non_latin(w.values.get(fld, "")):
            w.flag("non_roman_characters", fld,
                   f"The {fld} contains characters outside the Latin alphabet.")


# --- File pass (prompt §6) ----------------------------------------------------------

_SUFFIX_STRIP = re.compile(
    r"\b(?:" + "|".join(re.escape(s) for s in _SUFFIX_WORDS) + r")\b\.?", re.IGNORECASE)


# Legal forms that only matter when comparing names: "PVT. LTD." and "PRIVATE
# LIMITED" are one company, as are "LTDA" and "S/A", and "N.F.K." and "NFK".
_COMPARE_ONLY_FORMS = re.compile(r"\b(?:private|public|s\s*/\s*a|incorporated)\b\.?", re.IGNORECASE)
_DOTTED_INITIALS = re.compile(r"\b(?:[A-Za-z]\.){2,}")


def compare_key(value: str) -> str:
    """§6 normalisation for comparison: lower, no punctuation, no legal suffix,
    no repeated tokens, single spaces."""
    text = _DOTTED_INITIALS.sub(lambda m: m.group(0).replace(".", "") + " ", _s(value))
    text = _COMPARE_ONLY_FORMS.sub(" ", text)
    key = _norm_key(_SUFFIX_STRIP.sub(" ", text))
    key = re.sub(r"\b(\w+)(?:\s+\1\b)+", r"\1", key)
    return key.strip()


def address_key(w: RowWork) -> str:
    address = w.values.get("address", "")
    name = w.values.get("name", "")
    if name:
        address = re.sub(r"^" + re.escape(name) + r"\s*[,;:-]?\s*", "", address,
                         flags=re.IGNORECASE)
    key = compare_key(address)
    code = w.values.get("country", "")
    if code in _ISO2:
        for country_name in sorted(_country_names(code), key=len, reverse=True):
            if key.endswith(" " + country_name):
                key = key[: -len(country_name)].strip()
                break
    return key


def header_issues(columns: list[str]) -> list[dict]:
    """§6 header check: required columns present and spelled exactly; template
    names present with wrong case or spacing are reported, extras are not."""
    issues = []
    seen = {c for c in columns}
    for col in columns:
        if col in T.TEMPLATE_FIELDS or col == "row":
            continue
        key = _norm_key(col.replace("_", " "))
        expected = key.replace(" ", "_") if key.replace(" ", "_") in T.TEMPLATE_FIELDS \
            else T.HEADER_ALIASES.get(key)
        if expected and expected not in seen:
            issues.append({"column": col, "expected": expected,
                           "issue": "case" if col.lower() == expected else "misspelled"})
            seen.add(expected)
    for req in T.REQUIRED_FIELDS:
        if req not in seen:
            issues.append({"column": req, "expected": req, "issue": "missing"})
    return issues


def header_renames(columns: list[str]) -> dict[str, str]:
    """Uploaded column name -> template name, for the columns the header check
    recognised under another spelling ("Country", "Facility Name")."""
    return {i["column"]: i["expected"] for i in header_issues(columns)
            if i["issue"] in ("case", "misspelled")}


def _non_blank_count(w: RowWork) -> int:
    return sum(1 for f in T.TEMPLATE_FIELDS if w.values.get(f))


def find_duplicates(works: list[RowWork]) -> tuple[list[dict], list[dict]]:
    """Exact duplicates (same name key and address key) and repeated names
    (same name key, different address key). Near duplicates are left to the
    model for now (OSDEV-3724 open question)."""
    by_name: dict[str, list[RowWork]] = {}
    for w in works:
        if w.values.get("name"):
            by_name.setdefault(compare_key(w.values["name"]), []).append(w)

    duplicates, repeated = [], []
    for name_key, group in by_name.items():
        if len(group) < 2:
            continue
        by_address: dict[str, list[RowWork]] = {}
        for w in group:
            by_address.setdefault(address_key(w), []).append(w)
        # One representative per address: the row that survives, so a
        # repeated-name note never lands on a row that is about to be removed.
        distinct = []
        for addr_key, same in by_address.items():
            if not addr_key:
                # Nothing to compare addresses by, so these are neither
                # duplicates of each other nor one row: every one stays.
                distinct.extend(same)
                continue
            if len(same) < 2:
                distinct.append(same[0])
                continue
            keep = sorted(same, key=lambda w: (-_non_blank_count(w),
                                               -len(w.values.get("address", "")),
                                               w.row))[0]
            distinct.append(keep)
            for w in same:
                if w is not keep:
                    duplicates.append({"keep": keep.row, "remove": w.row, "match": "exact"})
        if len(by_address) > 1:
            repeated.append({"name": group[0].values["name"],
                             "rows": sorted(w.row for w in distinct)})
    duplicates.sort(key=lambda d: d["remove"])
    repeated.sort(key=lambda r: r["rows"][0])
    return duplicates, repeated


# --- Status (prompt §7, derived in code) ------------------------------------------

def derive_status(record: dict) -> str:
    if record.get("removed_reason"):
        return "removed"
    if any(i.get("severity") == "must_fix" for i in record.get("issues") or []):
        return "needs_your_action"
    if record.get("changes"):
        return "auto_corrected"
    return "unchanged"


# --- Entry point -------------------------------------------------------------------

ROW_RULES = (
    rule_whitespace, rule_quotes, rule_filler, rule_encoding, rule_country_code,
    rule_separators, rule_workers, rule_casing, rule_snapshot, rule_duplicate_token,
    rule_country_in_address, rule_name_in_address, rule_business_name_in_address,
    rule_sector_mapping, rule_facility_mapping,
    rule_missing, rule_po_box, rule_pii, rule_too_long, rule_non_roman,
)


def run(rows: list[dict], columns: list[str] | None = None) -> RulesResult:
    """Run every rule over `rows` (pipeline payload shape). `columns` is the
    header as uploaded, when the caller has it; otherwise the first row's keys."""
    cols = columns if columns is not None else (
        [k for k in rows[0] if k != "row"] if rows else [])
    # A mis-cased or misspelled header is reported once, in the file pass. The
    # rows are then read under the template names, or every row would report
    # its required fields as blank while they sit under "Country".
    renames = header_renames(cols)

    def values_of(r: dict) -> dict[str, str]:
        return {renames.get(k, k): _s(v) for k, v in r.items() if k != "row"}

    works = [RowWork(row=r["row"], values=values_of(r)) for r in rows]
    originals = {r["row"]: values_of(r) for r in rows}

    for w in works:
        for rule in ROW_RULES:
            if w.removed_reason:
                break
            rule(w)

    duplicates, repeated = find_duplicates([w for w in works if not w.removed_reason])
    kept_by_removed = {d["remove"]: d["keep"] for d in duplicates}
    repeated_by_row = {r: entry for entry in repeated for r in entry["rows"]}

    file_pass = {
        "mode": "file_pass",
        "row_count": len(rows),
        "header_issues": header_issues(cols),
        "exact_duplicates": duplicates,
        "repeated_names": repeated,
        "source": SOURCE,
    }

    records, out_rows = [], []
    for w in works:
        if w.row in kept_by_removed:
            w.removed_reason, w.duplicate_of = "duplicate", kept_by_removed[w.row]
        if w.row in repeated_by_row and not w.removed_reason:
            others = [r for r in repeated_by_row[w.row]["rows"] if r != w.row]
            w.flag("repeated_names", "name",
                   f"The same name appears on row{'s' if len(others) > 1 else ''} "
                   f"{', '.join(str(r) for r in others)} with a different address.")

        changes = [{"field": fld, "value": w.values[fld], "reason": "+".join(reasons),
                    "source": SOURCE}
                   for fld, reasons in w.reasons.items()
                   if w.values[fld] != originals[w.row].get(fld, "")]
        record = {"row": w.row, "changes": changes, "issues": w.issues}
        if w.removed_reason:
            record["removed_reason"] = w.removed_reason
            if w.duplicate_of is not None:
                record["duplicate_of"] = w.duplicate_of
        record["status"] = derive_status(record)
        records.append(record)
        out_rows.append({"row": w.row, **w.values})

    return RulesResult(file_pass=file_pass, records=records, rows=out_rows)
