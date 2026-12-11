"""Deterministic rules layer (OSDEV-3724): one test class per rule code, plus
shape, determinism and the file pass. Mock-only, no credentials, no model."""

import copy

import pytest

from lists import envelope, rules
from lists import taxonomy as T


def row(n=2, **fields):
    base = {"row": n, "country": "GB", "name": "Acme Mills Ltd",
            "address": "1200 Mill Road, Greenville", "sector_product_type": "Apparel",
            "facility_type_processing_type": "Sewing", "number_of_workers": "340",
            "parent_company": "Acme Holdings"}
    base.update(fields)
    return base


def run_one(**fields):
    return rules.run([row(**fields)]).records[0]


def change(record, fld):
    for c in record["changes"]:
        if c["field"] == fld:
            return c
    return None


def codes(record):
    return {(i["code"], i["field"]) for i in record["issues"]}


# --- shape ---------------------------------------------------------------------

MIXED = [
    row(2, country="Viet Nam", name='"Thanh Cong  Textile Co., ltd"',
        address="Thanh Cong Textile Co., ltd, 36 Tay Thanh St, Ho Chi Minh City, Vietnam",
        facility_type_processing_type="Cut & Sew, Knitting", number_of_workers="1,200"),
    row(3, country="Bangladesh", name="#N/A", address="PO Box 41, Dhaka",
        sector_product_type="Garments", number_of_workers="500+", parent_company="N/A"),
    row(4, country="Narnia", name="北京工厂", address="12 Road, Town", number_of_workers="many"),
    row(5, country="", name="", address="", sector_product_type="",
        facility_type_processing_type="", number_of_workers="", parent_company=""),
    row(6, name="Acme Mills Ltd", address="1200 Mill Road, Greenville"),
    row(7, name="ACME MILLS LIMITED", address="1200 Mill Road, Greenville, UK"),
    row(8, name="Acme Mills Ltd", address="9 Other Street, Leeds"),
]


class TestShape:
    def test_every_record_passes_the_envelope_validator(self):
        result = rules.run(copy.deepcopy(MIXED))
        assert [r["row"] for r in result.records] == [r["row"] for r in MIXED]
        for record in result.records:
            envelope.validate_row(record)

    def test_only_rule_owned_codes_and_reasons_are_emitted(self):
        result = rules.run(copy.deepcopy(MIXED))
        for record in result.records:
            for c in record["changes"]:
                assert set(c["reason"].split("+")) <= rules.RULE_REASONS
                assert c["source"] == "rules"
            for i in record["issues"]:
                assert i["code"] in rules.RULE_CODES
                assert i["source"] == "rules"

    def test_severity_has_one_source(self):
        assert rules.MUST_FIX == rules.RULE_CODES & envelope.MUST_FIX_CODES
        for code in envelope.KNOWN_CODES:
            assert rules.severity_of(code) == ("must_fix" if code in envelope.MUST_FIX_CODES else "internal_note")

    def test_the_country_index_is_complete_at_import(self):
        # Not filled lazily into a module dict another thread could see half-built.
        assert rules._COUNTRY_INDEX["norway"] == "NO" and len(rules._COUNTRY_INDEX) > 500
        assert rules._build_country_index() is not rules._COUNTRY_INDEX

    def test_rule_codes_are_a_subset_of_the_contract_catalog(self):
        assert rules.RULE_CODES <= envelope.KNOWN_CODES
        for code in rules.RULE_CODES:
            expected = "must_fix" if code in envelope.MUST_FIX_CODES else "internal_note"
            assert rules.severity_of(code) == expected

    def test_is_deterministic(self):
        a = rules.run(copy.deepcopy(MIXED))
        b = rules.run(copy.deepcopy(MIXED))
        assert a == b

    def test_does_not_mutate_its_input(self):
        rows = copy.deepcopy(MIXED)
        rules.run(rows)
        assert rows == MIXED

    def test_rows_out_carry_post_rules_values(self):
        result = rules.run([row(country="Viet Nam", number_of_workers="1,200")])
        assert result.rows[0]["country"] == "VN"
        assert result.rows[0]["number_of_workers"] == "1200"

    def test_extra_columns_pass_through_untouched(self):
        result = rules.run([row(custom="  keep me  ")])
        assert result.rows[0]["custom"] == "  keep me  "
        assert change(result.records[0], "custom") is None

    def test_reasons_join_with_plus_in_rule_order(self):
        record = run_one(country="  viet nam ")
        assert change(record, "country")["reason"] == "whitespace+country_code"
        assert change(record, "country")["value"] == "VN"


# --- §4 corrections -------------------------------------------------------------

class TestWhitespace:
    def test_collapses_runs_and_trims(self):
        record = run_one(name="  Acme\t Mills Ltd ")
        assert change(record, "name") == {"field": "name", "value": "Acme Mills Ltd",
                                          "reason": "whitespace", "source": "rules"}

    def test_clean_value_is_not_a_change(self):
        assert run_one()["changes"] == []


class TestQuotes:
    def test_removes_double_quotes(self):
        assert change(run_one(name='"Acme Mills Ltd"'), "name")["reason"] == "quotes"

    def test_strips_stray_leading_punctuation(self):
        assert change(run_one(address=", 1200 Mill Road, Greenville"), "address")["value"] \
            == "1200 Mill Road, Greenville"

    def test_trailing_separator_is_stray_punctuation(self):
        # §4 order: quotes runs before separators, so "Sewing," is its fix.
        c = change(run_one(facility_type_processing_type="Sewing,"), "facility_type_processing_type")
        assert c["value"] == "Sewing" and c["reason"] == "quotes"

    @pytest.mark.parametrize("fld,given,expected", [
        ("address", "KUMKUMARI, ASHULIA, SAVAR, DHAKA.", "KUMKUMARI, ASHULIA, SAVAR, DHAKA"),
        ("address", "OSB MH. MUSTAFA KURTOGLU CAD. NO:23 . KAT:2.", "OSB MH. MUSTAFA KURTOGLU CAD. NO:23 . KAT:2"),
        ("address", "Khordo Nowpara, Rasulpur, Madhabdi, Narsingdi-1604.", "Khordo Nowpara, Rasulpur, Madhabdi, Narsingdi-1604"),
        ("name", "Ningbo Haosheng Color Printing Factory.", "Ningbo Haosheng Color Printing Factory"),
        # No spaces at all: the last word is still CHAOZHOU, and a PIN is not an abbreviation.
        ("address", "NO.4-5,BUILDING E,WEST ZONE,FENGXI CERAMICSCITY.ANJIEROAD,CHAOZHOU.",
         "NO.4-5,BUILDING E,WEST ZONE,FENGXI CERAMICSCITY.ANJIEROAD,CHAOZHOU"),
        ("address", "VAGARAI VILLAGE,PALANI TALUK,DINDIGUL DISTRICT.PIN:-624613.",
         "VAGARAI VILLAGE,PALANI TALUK,DINDIGUL DISTRICT.PIN:-624613"),
    ])
    def test_a_stray_final_period_goes(self, fld, given, expected):
        # GB country so the UK case is not also a country-in-address trim.
        record = run_one(country="TR", **{fld: given})
        c = change(record, fld)
        assert c["value"] == expected and c["reason"] == "quotes"

    @pytest.mark.parametrize("fld,given", [
        ("name", "Venture International Hongkong LTD."),     # legal suffix
        ("name", "Acme Trading Co."),
        ("address", "12 Example Rd."),                       # street abbreviation
        ("address", "5 Plaza, Miami, U.S.A."),               # initialism
        ("name", "Acme Mills S.A."),
        # Legal forms from the lists that exposed this: Turkish and Brazilian.
        ("name", "AKOZBEKLER TEKSTIL SAN VE TIC. LTD. STI."),
        ("name", "SERYILDIZ TEKSTIL INS.TUR.SAN. VE TIC. LTD. STI."),
        ("name", "GLOBAL JEANS CONFECCOES LTDA ME."),
        ("name", "Hanesbrands El Salvador Ltda. de C.V."),
        # Two letters is an abbreviation: Vietnamese "TP.", Hong Kong "NT.".
        ("address", "LOT L8-1, KCN QUANG PHU, P. QUANG PHU, TP."),
        ("address", "46/F METROPLAZA TWR 2 HING FONG RD, KWAI FONG, NT."),
        ("address", "NO. 296, SEC. 4, XINYI ROAD, DA'AN DISTR."),
    ])
    def test_a_period_that_closes_an_abbreviation_stays(self, fld, given):
        assert change(run_one(country="TR", **{fld: given}), fld) is None

    def test_a_trailing_country_abbreviation_with_a_period_is_still_the_country(self):
        c = change(run_one(country="GB", address="Unit 75, Windmill Works, Driffield YO25 9FQ UK."), "address")
        assert c["value"] == "Unit 75, Windmill Works, Driffield YO25 9FQ"
        assert c["reason"] == "country_in_address"

    def test_excels_leading_apostrophe_goes(self):
        c = change(run_one(parent_company="'VENTURE INTERNATIONAL HONGKONG LTD.,"), "parent_company")
        assert c["value"] == "VENTURE INTERNATIONAL HONGKONG LTD."
        assert c["reason"] == "quotes"

    @pytest.mark.parametrize("name", ["'t Kuipke Bakkerij", "'s-Hertogenbosch Textiel BV"])
    def test_a_dutch_leading_apostrophe_stays(self, name):
        assert change(run_one(name=name), "name") is None

    def test_a_closing_bracket_with_no_opener_goes(self):
        c = change(run_one(parent_company="M.E.S. (UK) LIMITED)"), "parent_company")
        assert c["value"] == "M.E.S. (UK) LIMITED"

    def test_balanced_brackets_stay(self):
        assert change(run_one(name="Paramount Products Private Limited (E16)"), "name") is None

    def test_an_empty_comma_segment_goes(self):
        c = change(run_one(address="26, Mirpur Road, , Dhaka"), "address")
        assert c["value"] == "26, Mirpur Road, Dhaka" and c["reason"] == "quotes"

    def test_keeps_a_trailing_period_on_a_suffix(self):
        assert run_one(name="Acme Mills Ltd.")["changes"] == []


class TestFillerText:
    def test_blanks_optional_filler(self):
        record = run_one(parent_company="N/A", number_of_workers="0")
        assert change(record, "parent_company") == {"field": "parent_company", "value": "",
                                                    "reason": "filler_text", "source": "rules"}
        assert change(record, "number_of_workers")["value"] == ""
        assert record["issues"] == []

    def test_a_lone_dash_is_filler_not_punctuation(self):
        assert change(run_one(parent_company="-"), "parent_company")["reason"] == "filler_text"

    @pytest.mark.parametrize("given,code", [("NO", "NO"), ("NA", "NA"), ("Norway", "NO"),
                                            ("Namibia", "NA"), ("Norge", "NO")])
    def test_norway_and_namibia_are_countries_not_filler(self, given, code):
        result = rules.run([row(country=given)])
        record = result.records[0]
        assert result.rows[0]["country"] == code
        assert not any(i["code"] in ("missing_country", "unknown_country") for i in record["issues"])
        assert not any("filler_text" in c["reason"] for c in record["changes"])
        assert record["status"] == ("unchanged" if given == code else "auto_corrected")

    def test_a_row_whose_only_value_is_norway_is_not_empty(self):
        record = rules.run([{"row": 2, "country": "NO", "name": "", "address": ""}]).records[0]
        assert record["status"] != "removed"
        assert ("empty_row", "row") not in codes(record)

    def test_lower_case_na_in_country_is_still_a_placeholder_and_the_note_says_so(self):
        record = run_one(country="n/a")
        issue = next(i for i in record["issues"] if i["code"] == "missing_country")
        assert "'n/a'" in issue["note"] and "placeholder" in issue["note"]
        assert ("missing_country", "country") in codes(run_one(country="na"))

    def test_na_outside_the_country_column_is_still_filler(self):
        assert change(run_one(parent_company="NA"), "parent_company")["reason"] == "filler_text"
        assert ("missing_name", "name") in codes(run_one(name="NO"))

    def test_required_filler_is_blanked_and_flagged(self):
        record = run_one(name="#N/A")
        assert change(record, "name")["value"] == ""
        assert ("missing_name", "name") in codes(record)
        assert record["status"] == "needs_your_action"


class TestEncoding:
    def test_repairs_mojibake(self):
        assert change(run_one(address="12 Rue OrlÃ©ans, Paris"), "address")["value"] \
            == "12 Rue Orléans, Paris"

    def test_leaves_accents_alone(self):
        assert run_one(address="12 Rue Orléans, Paris")["changes"] == []

    def test_repairs_a_full_width_comma(self):
        # U+FF0C arrives as "Ôºå" when UTF-8 is read as Mac Roman; ftfy decodes
        # it to the full-width comma and the width repair makes it ASCII.
        assert change(run_one(address="Ha Lung HamletÔºåTho Dan Commune"), "address")["value"] \
            == "Ha Lung Hamlet,Tho Dan Commune"

    def test_comma_spacing_alone_is_not_a_duplicate(self):
        assert [c["reason"] for c in run_one(address="1 Road,Town, Province")["changes"]] == []

    @pytest.mark.parametrize("address", [
        "東京都港区１丁目（本社）、日本",
        "广东省深圳市南山区科技园（南区）１２号",
    ])
    def test_full_width_forms_in_cjk_text_are_not_mojibake(self, address):
        # Correct as written; narrowing them was logged as a repair and moved
        # where the comma rules cut the address.
        result = rules.run([row(address=address)])
        assert result.rows[0]["address"] == address
        assert not any("encoding" in c["reason"] for c in result.records[0]["changes"])

    def test_full_width_latin_letters_are_narrowed(self):
        assert change(run_one(name="ＡＣＭＥ Mills Ltd"), "name")["value"] == "ACME Mills Ltd"

    def test_repairs_mac_roman_mojibake(self):
        assert change(run_one(address="Rua Das Escolas, 1466, Guimar√£es, Braga"), "address")["value"] \
            == "Rua Das Escolas, 1466, Guimarães, Braga"

    def test_leaves_a_genuine_root_sign_alone(self):
        assert run_one(name="√2 Studio")["changes"] == []


class TestCountryCode:
    @pytest.mark.parametrize("given,expected", [
        ("Viet Nam", "VN"), ("U.S.A.", "US"), ("UK", "GB"), ("Ireland, Republic Of", "IE"),
        ("Türkiye", "TR"), ("gb", "GB"), ("GBR", "GB"), ("Hong Kong", "HK"),
        ("Taiwan", "TW"), ("The Netherlands", "NL"), ("South Korea", "KR"),
        ("Bangladesh", "BD"), ("Côte d'Ivoire", "CI"),
    ])
    def test_converts_recognisable_values(self, given, expected):
        assert change(run_one(country=given), "country") == {
            "field": "country", "value": expected, "reason": "country_code", "source": "rules"}

    def test_iso2_is_unchanged(self):
        assert run_one(country="GB")["changes"] == []

    def test_unrecognised_value_is_left_and_flagged(self):
        record = run_one(country="Narnia")
        assert change(record, "country") is None
        assert ("unknown_country", "country") in codes(record)


class TestSeparators:
    @pytest.mark.parametrize("given,expected", [
        ("Cut & Sew, Knitting", "Cut & Sew|Knitting"),
        ("Sewing; Cutting / Knitting", "Sewing|Cutting|Knitting"),
        ("Sewing and Cutting", "Sewing|Cutting"),
        ("Sewing | Cutting", "Sewing|Cutting"),
        ("Sewing||Cutting", "Sewing|Cutting"),
    ])
    def test_normalises_separators(self, given, expected):
        c = change(run_one(facility_type_processing_type=given), "facility_type_processing_type")
        assert c["value"] == expected and "separators" in c["reason"]

    def test_protects_appendix_values_that_contain_separators(self):
        record = run_one(facility_type_processing_type="Printing, Product Dyeing and Laundering")
        assert change(record, "facility_type_processing_type") is None

    @pytest.mark.parametrize("value", ["Oil and Gas Equipment", "Arts and Entertainment Venues",
                                       "OIL AND GAS", "Warehousing / Distribution Centre"])
    def test_a_protected_phrase_inside_a_longer_value_comes_back_as_written(self, value):
        assert rules.split_multi(value) == [value]
        assert rules.map_sector(rules.split_multi(value)[0]) == rules.map_sector(value)
        assert change(run_one(sector_product_type=value), "sector_product_type") is None or \
            "separators" not in change(run_one(sector_product_type=value), "sector_product_type")["reason"]

    def test_a_phrase_is_protected_only_as_whole_words(self):
        # "cut and sew" is not inside "Recut and Sewn": the substring match was the bug.
        assert rules.split_multi("Recut and Sewn") == ["Recut", "Sewn"]
        assert change(run_one(facility_type_processing_type="Cut and Sewing"),
                      "facility_type_processing_type")["value"] == "Cut & Sew"

    @pytest.mark.parametrize("phrase", rules._APPENDIX_PROTECT)
    @pytest.mark.parametrize("template", ["{p}", "{P}", "{p} Equipment", "Heavy {p}", "Dyeing, {p}; Sewing",
                                          "x{p}", "{p}x", "{p} and {p}"])
    def test_every_part_is_a_verbatim_piece_of_the_input(self, phrase, template):
        # The property the whole-word helper exists for, over every protected
        # phrase: recognising a phrase never rewrites the text around or in it.
        value = template.format(p=phrase, P=phrase.upper())
        for part in rules.split_multi(value):
            assert part in value, (value, part)

    def test_protects_an_alias_that_contains_and(self):
        c = change(run_one(facility_type_processing_type="cut and sew"), "facility_type_processing_type")
        assert c["value"] == "Cut & Sew"


class TestWorkersFormat:
    @pytest.mark.parametrize("given,expected", [
        ("1,200", "1200"), ("200 - 500", "200-500"), ("200 to 500", "200-500"),
        ("500+", "500"), (">500", "500"), ("approx 500", "500"), ("about 1,000", "1000"),
        ("350.0", "350"),
    ])
    def test_normalises(self, given, expected):
        c = change(run_one(number_of_workers=given), "number_of_workers")
        assert c["value"] == expected and c["reason"] == "workers_format"

    def test_plain_integer_and_range_are_unchanged(self):
        assert run_one(number_of_workers="350")["changes"] == []
        assert run_one(number_of_workers="200-500")["changes"] == []

    @pytest.mark.parametrize("given,expected", [
        # A unit word after a range must not cost it its upper bound.
        ("100-200 workers", "100-200"), ("50-60 staff", "50-60"),
        ("1,200-1,500 employees", "1200-1500"),
        # Thousands written with a dot, a space or an apostrophe.
        ("1.200", "1200"), ("2.000", "2000"), ("ca. 1 200", "1200"), ("12 500", "12500"),
        ("1'200", "1200"), ("1200.0", "1200"),
        ("up to 500", "500"), ("1,200 (approx.)", "1200"), ("350 employees", "350"),
    ])
    def test_keeps_the_range_and_reads_other_thousands_separators(self, given, expected):
        c = change(run_one(number_of_workers=given), "number_of_workers")
        assert c["value"] == expected and c["reason"] == "workers_format"

    @pytest.mark.parametrize("given", [
        "10-Jan",            # a range Excel turned into a date: not ten
        "5-Mar", "Jan-10",
        "200 sqm", "12 machines",   # a number, but not a count of workers
        "3 shifts of 200",   # two numbers, no range between them
        "100 200",           # two numbers or one hundred thousand two hundred
        "1.5", "100.200",    # not a count the pattern can place
        "200 day / 150 night",
    ])
    def test_a_value_it_cannot_place_is_kept_not_guessed(self, given):
        record = run_one(number_of_workers=given)
        assert change(record, "number_of_workers") is None
        assert rules.run([row(number_of_workers=given)]).rows[0]["number_of_workers"] == given

    def test_no_digits_blanks_with_filler_text(self):
        assert change(run_one(number_of_workers="many"), "number_of_workers")["reason"] == "filler_text"


class TestCasing:
    @pytest.mark.parametrize("given,expected", [
        ("Acme spa", "Acme SpA"), ("Acme llc", "Acme LLC"), ("Acme gmbh", "Acme GmbH"),
        ("Acme ltd.", "Acme Ltd."),
    ])
    def test_fixes_lower_case_suffix(self, given, expected):
        c = change(run_one(name=given), "name")
        assert c["value"] == expected and c["reason"] == "casing"

    @pytest.mark.parametrize("given,expected", [
        ("Acme sdn bhd", "Acme Sdn Bhd"), ("Acme pvt ltd", "Acme Pvt Ltd"), ("Acme pty ltd.", "Acme Pty Ltd."),
    ])
    def test_a_multi_word_suffix_is_recased_whole(self, given, expected):
        c = change(run_one(name=given), "name")
        assert c["value"] == expected and c["reason"] == "casing"

    def test_upper_case_suffix_stays(self):
        assert run_one(name="Acme Mills LTD.")["changes"] == []

    def test_does_not_touch_the_rest_of_the_name(self):
        assert run_one(name="acme mills Ltd")["changes"] == []


class TestDuplicateToken:
    @pytest.mark.parametrize("country,address,expected", [
        ("NL", "Kade 5, Rotterdam, Netherlands Netherlands 3011", "Kade 5, Rotterdam, Netherlands 3011"),
        ("GB", "1 Road, Leeds, United Kingdom United Kingdom LS1", "1 Road, Leeds, United Kingdom LS1"),
        ("ES", "Calle 5, Madrid, Spain Spain", "Calle 5, Madrid"),
    ])
    def test_collapses_the_rows_own_country_written_twice(self, country, address, expected):
        c = change(run_one(country=country, address=address), "address")
        assert c["value"] == expected
        assert c["reason"].startswith("duplicate_token")

    @pytest.mark.parametrize("country,address,expected", [
        # A city that shares its country's name: one copy is the city.
        ("PA", "Calle 50, Panama, Panama", "Calle 50, Panama"),
        ("GT", "Zona 10, Guatemala, Guatemala", "Zona 10, Guatemala"),
        ("SG", "12 Orchard Rd, Singapore, Singapore", "12 Orchard Rd, Singapore"),
        ("KW", "Block 5, Kuwait City, Kuwait, Kuwait", "Block 5, Kuwait City, Kuwait"),
    ])
    def test_a_city_named_like_its_country_keeps_the_city(self, country, address, expected):
        c = change(run_one(country=country, address=address), "address")
        assert c["value"] == expected and c["reason"] == "country_in_address"

    @pytest.mark.parametrize("country,address", [
        ("PA", "Calle 50, Panama"), ("SG", "12 Orchard Rd, Singapore"),
        ("HK", "Flat 5, 88 Nathan Road, Hong Kong"), ("LU", "5 Rue X, Luxembourg"),
        ("SG", "12 Orchard Rd Singapore"),
    ])
    def test_a_single_trailing_name_may_be_the_only_locality(self, country, address):
        assert change(run_one(country=country, address=address), "address") is None

    @pytest.mark.parametrize("address", [
        "Tan Tan Industrial Park, Binh Duong",
        "Xin Xin Road 5, Dongguan",
        "Jalan Raya Raya 12, Bekasi",
        "Walla Walla, Washington",
        "Baden Baden, 12 Hauptstrasse",
        "12 Main St, New York New York 10001",
        # The prompt's own example. Nothing in the row says Kent is not Walla
        # Walla, so string handling leaves it for the judgment pass.
        "Ratcliffe Highway, Hoo, Rochester, Kent Kent ME3 8QE",
    ])
    def test_a_repeated_word_that_may_be_a_place_name_is_left(self, address):
        assert change(run_one(country="VN", address=address), "address") is None

    def test_another_countrys_name_twice_is_not_this_rows_concatenation(self):
        assert change(run_one(country="FR", address="5 Rue X, Spain Spain 75001"), "address") is None

    def test_repeated_country_then_trailing_country(self):
        c = change(run_one(country="ES", address="Calle 5, Madrid, Spain Spain"), "address")
        assert c["value"] == "Calle 5, Madrid"
        assert c["reason"] == "duplicate_token+country_in_address"

    @pytest.mark.parametrize("given,expected", [
        # A later segment that repeats an earlier one, anywhere in the address.
        ("2Nd Industry, Shiwan Town, Boluo, Huizhou, Shiwan Town, Guangdong",
         "2Nd Industry, Shiwan Town, Boluo, Huizhou, Guangdong"),
        # ... or repeats it minus a generic trailing word; the fuller copy stays.
        ("No.52, Qianjin Road 3, Tanzhou Town, Zhongshan City, Guangdong, Zhongshan, Guangdong",
         "No.52, Qianjin Road 3, Tanzhou Town, Zhongshan City, Guangdong"),
        ("Vuong Town, Hung Yen, VN-66, Hung Yen", "Vuong Town, Hung Yen, VN-66"),
        # A loose repeat goes when it is part of a repeated run.
        ("18 Street, Dist. 12, Ho Chi Minh City, Quarter 4, Dist. 12, Ho Chi Minh",
         "18 Street, Dist. 12, Ho Chi Minh City, Quarter 4"),
    ])
    def test_removes_a_repeated_segment(self, given, expected):
        c = change(run_one(country="CN", address=given), "address")
        assert c["value"] == expected
        assert c["reason"] == "duplicate_token"

    def test_repeated_segments_then_country_in_the_middle(self):
        # Once the repeated tail goes, the country name is trailing and the
        # next rule removes it.
        c = change(run_one(country="VN", address="18 Tan Thoi Nhat 17 Street, Dist. 12, "
                           "Ho Chi Minh City, Vietnam, Dist. 12, Ho Chi Minh"), "address")
        assert c["value"] == "18 Tan Thoi Nhat 17 Street, Dist. 12, Ho Chi Minh City"
        assert c["reason"] == "duplicate_token+country_in_address"

    @pytest.mark.parametrize("address", [
        "KM 47 Carretera Masaya a Tipitapa, Tipitapa, Managua",   # road, then its town
        "Jl Raya Km 5, Kec. Rembang Rembang-Jawa Tengah",          # district, then regency
    ])
    def test_a_word_before_a_comma_or_hyphen_is_not_a_repeat(self, address):
        assert run_one(country="NI", address=address)["changes"] == []

    @pytest.mark.parametrize("address", [
        "12 Main St, New York, New York",          # city, state
        "Via Espana 4, Panama, Panama",
        "5 Rue X, Luxembourg, Luxembourg",
        "Lot A, Tan Huong Ward, Tien Giang Province, Tien Giang",
        "Plot 12, Sector 5, Noida, 12",            # a number is not a repeat
        # A lone loose repeat is a different place: the city, then its country or state.
        "Mexico City, Benito Juarez, Mexico",
        "Quebec City, QC G1R, Quebec",
        "Kuwait City, Hawalli, Kuwait",
        "No. 61, Chang Han District, Roi Et Province, Roi Et, Roi Et",
    ])
    def test_an_adjacent_pair_is_a_place_and_its_region_and_stays(self, address):
        assert change(run_one(country="US", address=address), "address") is None

    def test_a_shorter_segment_is_not_a_prefix_match(self):
        assert run_one(country="VN", address="Tan Huong Iz, Tan, Tien Giang")["changes"] == []


class TestCountryInAddress:
    @pytest.mark.parametrize("country,address,expected", [
        ("VN", "36 Tay Thanh St, Ho Chi Minh City, Vietnam", "36 Tay Thanh St, Ho Chi Minh City"),
        ("IE", "1 Main St, Dublin, Ireland", "1 Main St, Dublin"),
        ("GB", "1 Road, London, UK", "1 Road, London"),
        ("GB", "1 Road, London, United Kingdom", "1 Road, London"),
        ("DE", "Hauptstr. 1, Berlin, Deutschland", "Hauptstr. 1, Berlin"),
    ])
    def test_removes_trailing_own_country(self, country, address, expected):
        c = change(run_one(country=country, address=address), "address")
        assert c["value"] == expected and c["reason"] == "country_in_address"

    def test_different_country_is_flagged_not_removed(self):
        record = run_one(country="ES", address="12 Rue X, 75001 Paris, France")
        assert change(record, "address") is None
        assert ("country_address_mismatch", "address") in codes(record)

    @pytest.mark.parametrize("country,address,expected", [
        ("GB", "Ratcliffe Highway, Hoo, Kent United Kingdom", "Ratcliffe Highway, Hoo, Kent"),
        ("LK", "12 Galle Road, Colombo 03 Sri Lanka", "12 Galle Road, Colombo 03"),
        ("VN", "36 Tay Thanh St, Ho Chi Minh City Viet Nam", "36 Tay Thanh St, Ho Chi Minh City"),
        ("ZA", "4 Dock Rd, Cape Town South Africa", "4 Dock Rd, Cape Town"),
    ])
    def test_removes_a_multi_word_country_with_no_comma_before_it(self, country, address, expected):
        c = change(run_one(country=country, address=address), "address")
        assert c["value"] == expected and c["reason"] == "country_in_address"

    @pytest.mark.parametrize("country,address", [
        ("IN", "12 Broadway, Gary IN"),          # Indiana, not India
        ("DE", "5 State St, Dover DE"),          # Delaware, not Germany
        ("CA", "1 Main St, Sacramento CA"),
    ])
    def test_a_bare_iso_code_after_a_town_is_not_assumed_to_be_the_country(self, country, address):
        assert change(run_one(country=country, address=address), "address") is None

    @pytest.mark.parametrize("country,address", [
        ("GB", "12 High St, Cardiff, Wales"),
        ("GB", "5 Main St, Belfast, Northern Ireland"),
        ("GB", "1 Royal Mile, Edinburgh, Scotland"),
        ("NL", "3 Kerkstraat, Amsterdam, Holland"),
    ])
    def test_a_sub_national_name_is_locality_not_the_country(self, country, address):
        record = run_one(country=country, address=address)
        assert change(record, "address") is None
        assert ("country_address_mismatch", "address") not in codes(record)

    @pytest.mark.parametrize("given,code", [("Wales", "GB"), ("Northern Ireland", "GB"), ("Holland", "NL")])
    def test_the_same_names_still_mean_the_country_in_the_country_column(self, given, code):
        assert rules.country_code(given) == code

    @pytest.mark.parametrize("country,address", [
        ("IE", "5 Main St, Belfast, Northern Ireland"),
        ("IE", "5 Main St, Belfast Northern Ireland"),
        ("SD", "Plot 4, Juba, South Sudan"),
        ("GN", "Lot 9, Port Moresby, Papua New Guinea"),
        ("GN", "Rue 3, Malabo Equatorial Guinea"),
    ])
    def test_a_country_name_is_never_taken_out_of_a_longer_place_name(self, country, address):
        # "Belfast, Northern Ireland" under IE used to become "Belfast, Northern".
        assert change(run_one(country=country, address=address), "address") is None

    def test_northern_ireland_under_ie_is_still_a_mismatch(self):
        # The prompt's own example.
        record = run_one(country="IE", address="5 Main St, Belfast, Northern Ireland")
        assert ("country_address_mismatch", "address") in codes(record)

    @pytest.mark.parametrize("address", ["1 Peachtree St, Atlanta, Georgia", "12 Main St, Lebanon",
                                         "4 Elm St, Jordan", "9 Lake Rd, Chad"])
    def test_a_place_that_shares_a_countrys_name_is_not_a_mismatch(self, address):
        assert ("country_address_mismatch", "address") not in codes(run_one(country="US", address=address))

    def test_a_country_name_inside_the_address_is_left(self):
        assert change(run_one(country="GB", address="United Kingdom House, 1 Road, Leeds"), "address") is None

    def test_two_letter_state_codes_are_not_countries(self):
        record = run_one(country="US", address="100 Main St, Los Angeles, CA")
        assert record["changes"] == [] and record["issues"] == []

    def test_address_that_is_only_the_country_is_left(self):
        assert change(run_one(country="VN", address="Vietnam"), "address") is None


class TestNameInAddress:
    def test_removes_leading_exact_name(self):
        c = change(run_one(name="Acme Mills Ltd", address="acme mills ltd, 1200 Mill Road, Greenville"), "address")
        assert c["value"] == "1200 Mill Road, Greenville" and c["reason"] == "name_in_address"

    def test_name_elsewhere_is_left(self):
        assert run_one(address="1200 Mill Road, Acme Mills Ltd Estate")["changes"] == []


class TestBusinessNameInAddress:
    def test_removes_leading_segment_ending_in_suffix(self):
        c = change(run_one(address="Nike Inc, 1 Bowerman Drive, Beaverton"), "address")
        assert c["value"] == "1 Bowerman Drive, Beaverton"
        assert c["reason"] == "business_name_in_address"

    def test_removes_leading_parent_company(self):
        c = change(run_one(parent_company="Acme Holdings",
                           address="Acme Holdings, 1 Road, Town"), "address")
        assert c["value"] == "1 Road, Town"

    def test_other_leading_segments_are_left_for_the_model(self):
        assert run_one(address="Unit 5, Acme Industrial Estate, Leeds")["changes"] == []


class TestSectorMapping:
    @pytest.mark.parametrize("given,expected", [
        ("apparel", "Apparel"), ("Apparels", "Apparel"), ("Garments", "Apparel"),
        ("T-shirts|Apparel", "Apparel|T-shirts"), ("Shoes, Leather", "Footwear|Leather"),
    ])
    def test_maps_exact_variants_and_puts_sector_first(self, given, expected):
        c = change(run_one(sector_product_type=given), "sector_product_type")
        assert c["value"] == expected and "sector_mapping" in c["reason"]

    @pytest.mark.parametrize("given,expected", [
        ("Beverage", "Beverages"), ("Plastic", "Plastics"), ("Electronic", "Electronics"),
        ("Wood Product", "Wood Products"), ("Textile", "Textiles"), ("Chemical", "Chemicals"),
        ("Computer", "Computers"), ("Toy", "Toys"), ("Pharmaceutical", "Pharmaceuticals"),
    ])
    def test_a_singular_input_reaches_its_plural_sector(self, given, expected):
        assert expected in T.SECTORS
        record = run_one(sector_product_type=given)
        assert change(record, "sector_product_type")["value"] == expected
        # RESTORE with sector_unrecognized (see rule_sector_mapping):
        # assert ("sector_unrecognized", "sector_product_type") not in codes(record)

    # RESTORE with sector_unrecognized (see rule_sector_mapping): uncomment.
    # def test_a_product_is_not_pluralised_into_a_sector(self):
    #     record = run_one(sector_product_type="Denim")
    #     assert ("sector_unrecognized", "sector_product_type") in codes(record)

    @pytest.mark.parametrize("value", ["Textiles", "Food & Beverage", "Packaging", "Beauty Products",
                                       "Home Textiles"])
    def test_sectors_in_the_live_table_are_valid_as_written(self, value):
        # The September list flagged every one of these as unrecognised.
        record = run_one(sector_product_type=value)
        assert change(record, "sector_product_type") is None
        assert record["issues"] == []

    @pytest.mark.parametrize("given,expected", [
        ("Food and Beverage", "Food & Beverage"), ("food and beverage", "Food & Beverage"),
        ("Oil and Gas", "Oil & Gas"), ("Arts and Entertainment", "Arts & Entertainment"),
    ])
    def test_and_is_the_same_connector_as_ampersand(self, given, expected):
        record = run_one(sector_product_type=given)
        assert change(record, "sector_product_type")["value"] == expected
        assert record["issues"] == []

    # RESTORE with sector_unrecognized (see rule_sector_mapping): uncomment.
    # @pytest.mark.parametrize("value", ["Accessories", "Textile Mills", "Apparel & Accessories", "Cosmetics"])
    # def test_values_not_in_the_live_table_are_flagged_not_mapped(self, value):
    #     # "Apparel & Accessories" is not the sector "Apparel Accessories", and
    #     # Cosmetics could be either of two sectors.
    #     record = run_one(sector_product_type=value)
    #     assert change(record, "sector_product_type") is None
    #     assert ("sector_unrecognized", "sector_product_type") in codes(record)

    def test_the_sector_table_is_the_live_one(self):
        assert len(T.SECTORS) == 128 and len(set(T.SECTORS)) == 128

    def test_product_after_a_sector_is_not_flagged(self):
        assert run_one(sector_product_type="Apparel|T-shirts")["issues"] == []


class TestFacilityTypeMapping:
    @pytest.mark.parametrize("given,expected", [
        ("sewing", "Sewing"), ("warehouse", "Warehousing / Distribution"),
        ("Sewing|cutting", "Sewing|Cutting"),
    ])
    def test_maps_exact_variants(self, given, expected):
        c = change(run_one(facility_type_processing_type=given), "facility_type_processing_type")
        assert c["value"] == expected and "facility_type_mapping" in c["reason"]

    def test_unknown_values_are_kept_without_a_flag(self):
        record = run_one(facility_type_processing_type="Moon Base")
        assert record["changes"] == [] and record["issues"] == []


# --- §5 issues ----------------------------------------------------------------------

class TestMissingAndEmpty:
    @pytest.mark.parametrize("fld", ["name", "address", "country"])
    def test_blank_required_field(self, fld):
        record = run_one(**{fld: ""})
        assert (f"missing_{fld}", fld) in codes(record)
        assert record["status"] == "needs_your_action"

    @pytest.mark.parametrize("country,address", [("BD", "Bangladesh, Bangladesh"), ("BD", "Bangladesh"),
                                                 ("GB", "United Kingdom"), ("VN", "Viet Nam, VN")])
    def test_an_address_that_only_names_the_country_is_missing(self, country, address):
        record = run_one(country=country, address=address)
        assert ("missing_address", "address") in codes(record)
        assert record["status"] == "needs_your_action"

    def test_an_address_in_the_country_is_not_missing(self):
        assert ("missing_address", "address") not in codes(run_one(country="BD", address="Dhaka, Bangladesh"))

    def test_empty_row_is_removed(self):
        record = run_one(country="", name="", address="", sector_product_type="",
                         facility_type_processing_type="", number_of_workers="", parent_company="")
        assert record["status"] == "removed" and record["removed_reason"] == "empty"
        assert ("empty_row", "row") in codes(record)
        assert "duplicate_of" not in record


class TestPoBox:
    @pytest.mark.parametrize("address", ["PO Box 41, Dhaka", "P.O. Box 41, Dhaka",
                                         "Post Office Box 9, Nairobi", "GPO Box 12, Sydney"])
    def test_po_box_without_street_is_must_fix(self, address):
        record = run_one(address=address)
        assert ("address_po_box", "address") in codes(record)
        assert record["status"] == "needs_your_action"

    @pytest.mark.parametrize("address", [
        "P.0. BOX 314, Mombasa",                       # a zero for the O
        "Ismailia -Cairo HighwayP.O. Box. # 66 - Ismailia",   # glued to the word before
        "AD-Dulayl 13136P.O. Box 213, Zarqa",
    ])
    def test_po_box_forms_found_on_real_lists(self, address):
        assert ("address_po_box", "address") in codes(run_one(address=address))

    def test_a_floor_is_not_a_street(self):
        # Blocking in Cornell's reference run: a box, a floor and a town are
        # still no street.
        record = run_one(country="IN", address="P.0. BOX 314, FIRST FLOOR, CONNAGHT PLACE NEW DEHLI 110001")
        assert ("address_po_box", "address") in codes(record)

    @pytest.mark.parametrize("address", [
        "Depot box 12, Main Street",
        "Village - X, Post Office - Dhulagori, Howrah",
        "NO : 4 VANIAMMANKOVIL STREET, BP AGRAHARAM, ERODE - 638005",   # a district, on a real list
        "12 Casilla Street, Lima", "PMB Tower, 4 Marina Road, Lagos",
        "Plot 9, P.O. Bongaon, North 24 Parganas",                      # P.O. is the post office
    ])
    def test_words_that_only_look_like_a_po_box(self, address):
        assert not {c for c, _ in codes(run_one(address=address))} & {"address_po_box", "address_too_many"}

    @pytest.mark.parametrize("address", [
        "BP 47, ZONE INDUSTRIELLE MOKNINE, MONASTIR", "01 B.P. 1234 Abidjan 01", "BP N° 12, Douala",
        "PMB 5021, Ikeja, Lagos", "Casilla 123, Santiago", "Casilla de Correo, Asuncion",
        "POB 77, Amman", "Boîte Postale 45, Dakar",
    ])
    def test_an_abbreviated_box_needs_its_number(self, address):
        assert ("address_po_box", "address") in codes(run_one(address=address))

    @pytest.mark.parametrize("address", ["PO Box 55, 1216 Dhaka", "P.O. Box 9, 1000 Brussels",
                                         "P.O. Box 41, Dhaka", "PO Box 80986-80100 Mombasa"])
    def test_a_po_box_with_only_a_postcode_and_town_is_blocking(self, address):
        # A postcode and a town are not a street. These uploaded as notes.
        record = run_one(country="BD", address=address)
        assert ("address_po_box", "address") in codes(record)
        assert record["status"] == "needs_your_action"

    @pytest.mark.parametrize("address,box", [
        ("P.O. Box 12, 45 Main Street, Dhaka", "P.O. Box 12"),
        ("PLOT NO. 2903, P.O. BOX 126 00621, NAIROBI, OFF THIKA RD", "P.O. BOX 126"),
        ("772 EMPIRE EXPRESSWAY // P.O BOX 305, SWAINSBORO", "P.O BOX 305"),
        ("PINO SUAREZ NO. 210, APARTADO POSTAL 40, BARRIO DE SAN ANTONIO", "APARTADO POSTAL 40"),
        ("PLOT#872(SUBPLOT #854),PBI INDUSTRIAL ESTATE LLP, POBOX#1250", "POBOX#1250"),
    ])
    def test_po_box_alongside_a_street_is_blocking_too(self, address, box):
        # Decided 2026-11-12: every PO Box blocks and is never an
        # address_too_many note. The contributor fixes it; nothing is suggested.
        record = run_one(address=address)
        assert ("address_po_box", "address") in codes(record)
        assert ("address_too_many", "address") not in codes(record)
        assert record["status"] == "needs_your_action"
        assert change(record, "address") is None
        note = next(i["note"] for i in record["issues"] if i["code"] == "address_po_box")
        assert f"('{box}')" in note and "remove it" in note

    def test_the_rules_never_raise_address_too_many(self):
        assert "address_too_many" not in rules.RULE_CODES
        assert rules.severity_of("address_po_box") == "must_fix"


class TestPii:
    def test_email_in_address(self):
        record = run_one(address="12 Road, Dhaka, email john@example.com")
        assert ("pii", "address") in codes(record)

    def test_phone_with_plus(self):
        assert ("pii", "name") in codes(run_one(name="Call +880 1711 123456"))

    def test_phone_with_keyword(self):
        assert ("pii", "address") in codes(run_one(address="12 Road, Dhaka, Tel: 02 1234 5678"))

    @pytest.mark.parametrize("address", [
        "House 12, Road 5, Dhanmondi, Dhaka 1205, Tel: 880 2 5566778",
        "1200 Mill Road, Greenville, office phone +44 113 496 0000",
        "1200 Mill Road, Greenville, sales@acmemills.example",
    ])
    def test_a_business_contact_in_an_address_blocks_the_row(self, address):
        # Decided 2026-11-10: contact details do not belong in a published
        # address, business or personal, so this is must_fix, not a note.
        record = run_one(address=address)
        issue = next(i for i in record["issues"] if i["code"] == "pii")
        assert issue["severity"] == "must_fix" and issue["field"] == "address"
        assert record["status"] == "needs_your_action"

    def test_postal_codes_and_plot_numbers_are_not_phones(self):
        assert run_one(address="Rua X 123, 01310-100 São Paulo")["issues"] == []
        assert run_one(address="Plot 1234567, Sector 10, Gurgaon 122001")["issues"] == []


class TestTooLong:
    def test_over_200_characters(self):
        assert ("too_long", "name") in codes(run_one(name="A" * 201))

    def test_length_is_measured_before_the_suggested_trim(self):
        # 202 characters with the country; the rules suggest removing ", CHINA",
        # which the contributor may reject, so the row is still too long.
        address = "1ST FLOOR, BUILDING 7, " + "X" * 172 + ", CHINA"
        assert len(address) == 202
        record = run_one(country="CN", address=address)
        assert len(change(record, "address")["value"]) == 195
        issue = next(i for i in record["issues"] if i["code"] == "too_long")
        assert "202 characters" in issue["note"] and "would bring it to 195" in issue["note"]

    def test_exactly_200_is_fine(self):
        assert run_one(name="A" * 200)["issues"] == []


class TestNonRoman:
    def test_cjk_name(self):
        assert ("non_roman_characters", "name") in codes(run_one(name="北京工厂"))

    @pytest.mark.parametrize("address", ["Av. Paulista Nº 1000, São Paulo", "Rua X, 1º andar, Lisboa",
                                         "Calle Y, 2ª planta, Madrid"])
    def test_ordinal_indicators_are_latin_text(self, address):
        assert ("non_roman_characters", "address") not in codes(run_one(country="BR", address=address))

    def test_a_cyrillic_word_beside_an_ordinal_still_flags(self):
        assert ("non_roman_characters", "address") in codes(run_one(address="Nº 5, улица Ленина"))

    def test_accented_and_vietnamese_latin_are_fine(self):
        assert run_one(name="Công ty Dệt May Orléans")["issues"] == []


# --- §6 file pass --------------------------------------------------------------------

class TestHeader:
    def test_case_and_misspelling_and_missing(self):
        issues = rules.header_issues(["Country", "Facility Name", "custom"])
        assert {"column": "Country", "expected": "country", "issue": "case"} in issues
        assert {"column": "Facility Name", "expected": "name", "issue": "misspelled"} in issues
        assert {"column": "address", "expected": "address", "issue": "missing"} in issues
        assert not any(i["column"] == "custom" for i in issues)

    def test_exact_template_header_is_clean(self):
        assert rules.header_issues(list(T.TEMPLATE_FIELDS) + ["extra"]) == []

    def test_rows_under_a_mis_cased_header_are_read_not_reported_blank(self):
        result = rules.run([{"row": 2, "Country": "United Kingdom", "Facility Name": "Acme Ltd",
                             "address": "1 Road, Leeds"}],
                           columns=["Country", "Facility Name", "address"])
        assert len(result.file_pass["header_issues"]) == 2      # reported once, list-level
        record = result.records[0]
        assert not any(i["code"].startswith("missing_") for i in record["issues"])
        assert change(record, "country")["value"] == "GB"
        assert result.rows[0]["country"] == "GB" and result.rows[0]["name"] == "Acme Ltd"

    def test_a_missing_column_is_still_reported_on_every_row(self):
        result = rules.run([{"row": 2, "name": "Acme Ltd", "address": "1 Road, Leeds"}])
        assert ("missing_country", "country") in codes(result.records[0])


class TestDuplicatesAndRepeatedNames:
    def test_exact_duplicate_removed_keeping_the_fuller_row(self):
        result = rules.run([
            row(2, name="Acme Mills Ltd", address="1200 Mill Road, Greenville", parent_company=""),
            row(3, name="ACME MILLS LIMITED", address="1200 Mill Road, Greenville, UK"),
        ])
        assert result.file_pass["exact_duplicates"] == [{"keep": 3, "remove": 2, "match": "exact"}]
        removed = result.records[0]
        assert removed["status"] == "removed"
        assert removed["removed_reason"] == "duplicate" and removed["duplicate_of"] == 3
        assert result.file_pass["repeated_names"] == []

    def test_three_identical_rows_keep_one(self):
        result = rules.run([row(2), row(3), row(4)])
        assert [d["remove"] for d in result.file_pass["exact_duplicates"]] == [3, 4]
        assert all(d["keep"] == 2 for d in result.file_pass["exact_duplicates"])

    def test_repeated_name_with_different_addresses(self):
        result = rules.run([row(2, address="1 Road, Leeds"), row(3, address="9 Street, York")])
        assert result.file_pass["repeated_names"] == [{"name": "Acme Mills Ltd", "rows": [2, 3]}]
        for record in result.records:
            assert ("repeated_names", "name") in codes(record)
        assert "row 3" in result.records[0]["issues"][0]["note"]

    def test_repeated_name_note_lands_on_the_surviving_row_of_a_duplicate_pair(self):
        result = rules.run([
            row(2, name="Mackle Petfoods", address="40 Corrigan Hill Road, Moy", parent_company=""),
            row(3, name="Mackle Petfoods", address="40 Corrigan Hill Road, Moy"),      # fuller: survives
            row(4, name="Mackle Petfoods", address="9 Other Street, Armagh"),
        ])
        assert result.file_pass["exact_duplicates"] == [{"keep": 3, "remove": 2, "match": "exact"}]
        assert result.file_pass["repeated_names"] == [{"name": "Mackle Petfoods", "rows": [3, 4]}]
        by_row = {r["row"]: r for r in result.records}
        assert by_row[2]["status"] == "removed" and by_row[2]["issues"] == []
        assert ("repeated_names", "name") in codes(by_row[3])
        assert ("repeated_names", "name") in codes(by_row[4])

    @pytest.mark.parametrize("a,b", [
        ("NFK EXPORTS (PVT.) LIMITED", "N.F.K. EXPORTS (PVT) LTD."),
        ("JAK GROUP PVT. LTD.", "JAK GROUP PRIVATE LIMITED"),
        ("CIA DO JEANS INDUSTRIA LTDA", "CIA DO JEANS INDUSTRIA S/A"),
    ])
    def test_the_same_company_under_another_legal_form_is_a_repeated_name(self, a, b):
        result = rules.run([row(2, name=a, address="Plot 704, Pace City"),
                            row(3, name=b, address="Plot 729, Sector 37")])
        assert [r["rows"] for r in result.file_pass["repeated_names"]] == [[2, 3]]

    def test_different_companies_are_not_repeated_names(self):
        result = rules.run([row(2, name="JAK GROUP PVT. LTD.", address="Plot 704"),
                            row(3, name="JAK TEXTILES PVT. LTD.", address="Plot 729")])
        assert result.file_pass["repeated_names"] == []

    def test_a_blank_address_key_hides_no_row(self):
        # Address equal to the name leaves nothing to compare by. Row 3 used to
        # come back with no note at all.
        result = rules.run([
            row(2, name="ABC Ltd", address="ABC Ltd"),
            row(3, name="ABC Ltd", address="ABC Ltd"),
            row(4, name="ABC Ltd", address="9 Other Street, Leeds"),
        ])
        assert result.file_pass["repeated_names"] == [{"name": "ABC Ltd", "rows": [2, 3, 4]}]
        assert result.file_pass["exact_duplicates"] == []
        for record in result.records:
            assert ("repeated_names", "name") in codes(record)

    def test_empty_rows_do_not_take_part(self):
        result = rules.run([row(2, name="", address="", country=""), row(3, name="", address="", country="")])
        assert result.file_pass["exact_duplicates"] == []


# --- §7 status ------------------------------------------------------------------------

class TestDeriveStatus:
    def test_order(self):
        must = {"code": "pii", "severity": "must_fix"}
        note = {"code": "name_incomplete", "severity": "internal_note"}
        ch = {"field": "country", "value": "GB", "reason": "country_code"}
        assert rules.derive_status({"removed_reason": "empty", "issues": [must], "changes": [ch]}) == "removed"
        assert rules.derive_status({"issues": [must], "changes": [ch]}) == "needs_your_action"
        assert rules.derive_status({"issues": [note], "changes": [ch]}) == "auto_corrected"
        assert rules.derive_status({"issues": [note], "changes": []}) == "unchanged"
