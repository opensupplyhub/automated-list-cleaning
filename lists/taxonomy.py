"""Reference data for the deterministic rules layer (OSDEV-3724).

Everything here is a table the prompt (`prompts/lists/list_cleaning_01.md`)
carries as an appendix or an inline list. It lives in code so the rules can be
unit-tested without a model and so a correction to a table is a diff, not a
prompt revision.

Appendix A here is OS Hub's live sector table (128 values, 28 September 2026),
not the 114-entry copy `list_cleaning_01.md` still carries: with that copy the
rules flagged valid sectors and accepted retired ones on real lists.
"""

import pycountry

# ISO 3166-1 alpha-2 codes. One set, read by the rules (a country cell must be
# one of these) and by the envelope (a country the model names must be too).
ISO2: frozenset[str] = frozenset(c.alpha_2 for c in pycountry.countries)

# --- Appendix A: sector values, exact spelling -------------------------------
#
# OS Hub's live sector table as of 28 September 2026, 128 values, as carried
# in Cornell's prompt of 2026-10-15. It replaces the 114-entry list from the
# September prompt, which flagged valid sectors (Textiles, Packaging, Food &
# Beverage, Home Textiles) as unrecognised and accepted ones that no longer
# exist (Accessories, Textile Mills). The list changes; it is data, and the
# next refresh should come from `api_sector` (OSDEV-3725).
SECTORS: tuple[str, ...] = (
    "Accommodation", "Aerospace", "Agriculture", "Air Transportation",
    "Allied Products", "Animal Production", "Apparel", "Apparel Accessories",
    "Appliances", "Aquaculture", "Archives", "Arts", "Arts & Entertainment",
    "Automotive", "Automotive Parts", "Banking", "Beauty Products", "Beverages",
    "Biotechnology", "Books", "Building Construction", "Building Materials",
    "Chemicals", "Civics", "Civil Engineering Construction", "Coal", "Commodities",
    "Components", "Computers", "Computing Infrastructure", "Construction",
    "Consumer Electronics", "Consumer Products", "Crop Production", "Durable Goods",
    "Educational Services", "Electrical Devices", "Electricity",
    "Electronic Product Manufacturing", "Electronics", "Energy",
    "Energy Production & Utilities", "Entertainment", "Equipment", "Farming", "Finance",
    "Financial Services", "Fishing", "Food", "Food & Beverage", "Food Industry",
    "Food Manufacturing", "Footwear", "Forestry", "Furniture", "Garden Tools", "Gas",
    "General Merchandise", "Ground Passenger Transportation", "Hard Goods", "Health",
    "Healthcare", "Hobby", "Home", "Home Accessories", "Home Furnishings",
    "Home Textiles", "Hospitals", "Hunting", "Information", "International Affairs",
    "Jewelry", "Leather", "Logging", "Machinery Manufacturing", "Maintenance",
    "Manufacturing", "Maritime Transportation", "Material Production",
    "Medical Equipment & Services", "Merchant Wholesalers", "Metal Manufacturing",
    "Mining", "Multi-Category", "Musical Instruments", "Nondurable Goods", "Nursing",
    "Oil & Gas", "Packaging", "Paper Products", "Parts Dealers",
    "Personal Care Products", "Pets", "Pharmaceuticals", "Pipeline Transportation",
    "Plastics", "Printing", "Professional Services", "Quarrying", "Rail Transportation",
    "Recreation", "Recycling", "Renewable Energy", "Renting", "Repair", "Research",
    "Rubber Products", "Solar Energy", "Specialty Trade Contractors", "Sporting Goods",
    "Sports Equipment", "Storage", "Supplies Dealers",
    "Technical and Scientific Activities", "Technical Services", "Technology",
    "Telecommunications", "Textiles", "Tobacco Products", "Toys",
    "Transportation Equipment", "Trucking", "Utilities", "Warehousing",
    "Waste Management", "Water Utilities", "Wholesale Trade", "Wood Products",
)

# Inputs with no exact entry that are unambiguous. `Cosmetics` and
# `Toiletries` are deliberately absent: they are `Personal Care Products` or
# `Beauty Products` depending on the cell, which is a judgment. The generated
# entries make "and" equal to "&" for the sectors that carry a connector
# ("Food and Beverage"), and keep the separators rule from splitting them.
SECTOR_ALIASES: dict[str, str] = {
    "garments": "Apparel",
    "garment": "Apparel",
    "clothing": "Apparel",
    "rmg": "Apparel",
    "shoes": "Footwear",
    **{s.replace("&", "and").lower(): s for s in SECTORS if "&" in s},
}

# --- Appendix B: facility and processing types -------------------------------

FACILITY_TYPES: tuple[str, ...] = (
    "Raw Material Processing or Production",
    "Textile or Material Production",
    "Printing, Product Dyeing and Laundering",
    "Final Product Assembly",
    "Warehousing / Distribution",
    "Office / HQ",
    "Data Center",
)

PROCESSING_TYPES: tuple[str, ...] = (
    # Office / HQ
    "Headquarters", "Office", "Recruitment Agency", "Sourcing Agent", "Trading",
    "Union Headquarters/Office", "No processing",
    # Warehousing / Distribution
    "Packing", "Warehousing / Distribution",
    # Final Product Assembly
    "Assembly", "Cutting", "Cut & Sew", "Embellishment", "Embroidery",
    "Finished Goods", "Ironing", "Knitwear Assembly", "Knit Composite",
    "Linking", "Manufacturing", "Making up", "Marker Making", "Molding",
    "Packaging", "Pattern Grading", "Pleating", "Product Finishing",
    "Ready Made Garment", "Sample Making", "Seam taping", "Sewing", "Steaming",
    "Stitching", "Tailoring",
    # Printing, Product Dyeing and Laundering
    "Batch Dyeing", "Coating", "Continuous dyeing", "Direct Digital Ink Printing",
    "Dyeing", "Fabric All Over Print", "Fabric Chemical Finishing", "Finishing",
    "Fiber Dye", "Flat Screen Printing", "Garment Dyeing", "Garment Place Print",
    "Garment Wash", "Garment Finishing", "Hand Dye", "Laundering", "Laundry",
    "Pre treatment", "Printing", "Product Dyeing", "Rotary Printing",
    "Screen Printing", "Spray Dye", "Sublimation", "Textile Dyeing",
    "Textile Printing", "Textile Chemical Finishing",
    "Textile Mechanical Finishing", "Tye Dye", "Washing", "Wet Processing",
    "Wet roller printing", "Yarn Dyeing",
    # Textile or Material Production
    "Blending", "Bonding", "Buffing", "Components", "Doubling", "Embossing",
    "Fabric mill", "Flat Knit", "Fusing", "Garment Accessories manufacturing",
    "Knitting", "Circular Knitting", "Lace Knitting", "Knitting Seamless",
    "Knitting V Bed", "Knitting Warp", "Laminating", "Material Creation",
    "Material Production", "Mill", "Nonwoven manufacturing",
    "Nonwoven Processing", "Painting", "Pelletizing", "Pressing", "Spraying",
    "Straight Bar Knitting", "Textile Mill", "Weaving", "Welding",
    # Raw Material Processing or Production
    "Biological Recycling", "Boiling", "Breeding", "Chemical Recycling",
    "Chemical Synthesis", "Collecting", "Concentrating", "Disassembly",
    "Down Processing", "Dry Spinning", "Extrusion", "Ginning", "Hatchery",
    "Mechanical Recycling", "Melt Spinning", "Preparation", "Preparatory",
    "Processing Site", "Pulp making", "Retting", "Scouring", "Shredding",
    "Slaughterhouse", "Slaughtering", "Sorting", "Spinning",
    "Standardization / Chemical finishing", "Synthetic Leather Production",
    "Tannery", "Tanning", "Textile Recycling", "Top making",
    "Twisting/Texturizing Facility", "Wet Spinning", "Yarn spinning",
)

FACILITY_ALIASES: dict[str, str] = {
    "cut and sew": "Cut & Sew",
    "cut & sew": "Cut & Sew",
    "cut-and-sew": "Cut & Sew",
    "cut and sewing": "Cut & Sew",
    "cutting and sewing": "Cut & Sew",
    "warehouse": "Warehousing / Distribution",
    "warehousing": "Warehousing / Distribution",
    "distribution": "Warehousing / Distribution",
    "warehousing/distribution": "Warehousing / Distribution",
    "hq": "Office / HQ",
    "head office": "Office / HQ",
    "headquarter": "Headquarters",
    "office/hq": "Office / HQ",
    "final assembly": "Final Product Assembly",
    "data centre": "Data Center",
}

# --- Template columns ----------------------------------------------------------

REQUIRED_FIELDS: tuple[str, ...] = ("country", "name", "address")
OPTIONAL_FIELDS: tuple[str, ...] = (
    "sector_product_type", "facility_type_processing_type",
    "number_of_workers", "parent_company",
)
TEMPLATE_FIELDS: tuple[str, ...] = REQUIRED_FIELDS + OPTIONAL_FIELDS

# Columns whose value is a `|`-separated list (prompt §3).
MULTI_VALUE_FIELDS: tuple[str, ...] = (
    "sector_product_type", "facility_type_processing_type",
)

# Header spellings that are a template column with the wrong case, spacing or a
# common synonym (prompt §6 "header_issues"). Lower-cased, punctuation-free key.
HEADER_ALIASES: dict[str, str] = {
    "facility name": "name", "facilityname": "name", "company name": "name",
    "supplier name": "name", "factory name": "name", "site name": "name",
    "full address": "address", "street address": "address",
    "facility address": "address", "site address": "address",
    "country code": "country", "country name": "country",
    "sector": "sector_product_type", "sectors": "sector_product_type",
    "product type": "sector_product_type", "sector product type": "sector_product_type",
    "facility type": "facility_type_processing_type",
    "processing type": "facility_type_processing_type",
    "facility type processing type": "facility_type_processing_type",
    "workers": "number_of_workers", "number of workers": "number_of_workers",
    "employees": "number_of_workers", "number of employees": "number_of_workers",
    "workforce": "number_of_workers",
    "parent": "parent_company", "parent company": "parent_company",
    "group": "parent_company",
}

# --- Values ------------------------------------------------------------------

# Prompt §4 `filler_text`, plus the Excel error tokens §3 forbids. Lower-cased.
FILLER: frozenset[str] = frozenset({
    "n/a", "na", "n.a.", "n.a", "none", "no", "nil", "-", "--", "0", "#n/a",
    "null", "tbd", "unknown", "not available", "not applicable", "#ref!",
    "#value!", "#name?", "#div/0!", "#num!", "#null!", ".", "?",
})

# Legal-entity suffixes, lower-cased without trailing periods. Used by three
# rules: `casing` (the canonical spelling is the value), `business_name_in_address`
# (a leading address segment ending in one is a business name) and the §6
# normalisation for duplicate detection (stripped before comparison).
LEGAL_SUFFIXES: dict[str, str] = {
    "ltd": "Ltd", "limited": "Limited", "llc": "LLC", "inc": "Inc",
    "plc": "PLC", "sa": "SA", "spa": "SpA", "s.p.a": "S.p.A", "srl": "Srl",
    "s.r.l": "S.r.l", "sl": "SL", "s.l": "S.L", "gmbh": "GmbH", "ag": "AG",
    "bv": "BV", "b.v": "B.V", "nv": "NV", "pvt": "Pvt", "pte": "Pte",
    "co": "Co", "corp": "Corp", "corporation": "Corporation", "company": "Company",
    "sarl": "SARL", "sas": "SAS", "kft": "Kft", "oy": "Oy", "ab": "AB",
    "jsc": "JSC", "llp": "LLP", "lp": "LP", "sdn bhd": "Sdn Bhd", "bhd": "Bhd",
    "sdn": "Sdn", "pvt ltd": "Pvt Ltd", "pty": "Pty", "pty ltd": "Pty Ltd",
    "s.a": "S.A", "s.a.s": "S.A.S", "sp. z o.o": "Sp. z o.o", "ltda": "Ltda",
    "cv": "CV", "c.v": "C.V", "tic": "TIC", "a.s": "A.S", "as": "AS",
    "d.o.o": "d.o.o", "doo": "d.o.o", "lda": "Lda", "eood": "EOOD", "ooo": "OOO",
}

# Country spellings the ISO tables do not carry (prompt §3 examples and the
# variants OS Hub sees in uploads). Lower-cased, punctuation-free key.
COUNTRY_ALIASES: dict[str, str] = {
    "uk": "GB", "u k": "GB", "great britain": "GB", "britain": "GB",
    "england": "GB", "scotland": "GB", "wales": "GB", "northern ireland": "GB",
    "united kingdom of great britain and northern ireland": "GB",
    "usa": "US", "u s a": "US", "us": "US", "u s": "US", "united states": "US",
    "united states of america": "US", "america": "US",
    "viet nam": "VN", "vietnam": "VN",
    "turkiye": "TR", "türkiye": "TR", "turkey": "TR",
    "south korea": "KR", "korea": "KR", "republic of korea": "KR",
    "korea republic of": "KR", "korea south": "KR",
    "north korea": "KP", "korea north": "KP",
    "russia": "RU", "russian federation": "RU",
    "iran": "IR", "syria": "SY", "laos": "LA", "lao pdr": "LA",
    "bolivia": "BO", "venezuela": "VE", "tanzania": "TZ", "moldova": "MD",
    "macau": "MO", "macao": "MO", "hong kong": "HK", "hong kong sar": "HK",
    "taiwan": "TW", "taiwan roc": "TW", "republic of china": "TW",
    "czech republic": "CZ", "czechia": "CZ",
    "uae": "AE", "u a e": "AE", "united arab emirates": "AE",
    "ivory coast": "CI", "cote d ivoire": "CI", "cote divoire": "CI",
    "brunei": "BN", "burma": "MM", "myanmar": "MM", "cape verde": "CV",
    "swaziland": "SZ", "eswatini": "SZ", "macedonia": "MK",
    "north macedonia": "MK", "drc": "CD", "dr congo": "CD",
    "congo kinshasa": "CD", "democratic republic of congo": "CD",
    "congo brazzaville": "CG", "republic of congo": "CG",
    "palestine": "PS", "vatican": "VA", "holland": "NL", "the netherlands": "NL",
    "prc": "CN", "people s republic of china": "CN", "mainland china": "CN",
    "china mainland": "CN",
    "republic of ireland": "IE", "ireland republic of": "IE",
    "the philippines": "PH", "philipines": "PH", "phillipines": "PH",
    "the gambia": "GM", "the bahamas": "BS",
    "slovak republic": "SK", "kyrgyz republic": "KG",
    "bosnia": "BA", "bosnia and herzegovina": "BA", "bosnia herzegovina": "BA",
    "trinidad": "TT", "saint lucia": "LC", "st lucia": "LC",
    "micronesia": "FM", "east timor": "TL", "timor leste": "TL",
    "south vietnam": "VN", "cambodge": "KH", "kampuchea": "KH",
    "sri lanka": "LK", "srilanka": "LK", "bangla desh": "BD",
    "el salvador": "SV", "costa rica": "CR", "puerto rico": "PR",
    "mexico": "MX", "méxico": "MX", "brasil": "BR", "brazil": "BR",
    "deutschland": "DE", "germany": "DE", "italia": "IT", "espana": "ES",
    "españa": "ES", "sverige": "SE", "suomi": "FI", "norge": "NO",
    "danmark": "DK", "polska": "PL", "osterreich": "AT", "österreich": "AT",
    "schweiz": "CH", "suisse": "CH", "svizzera": "CH", "belgique": "BE",
    "belgie": "BE", "nederland": "NL", "portugal": "PT", "hellas": "GR",
    "greece": "GR", "magyarorszag": "HU", "romania": "RO", "bulgaria": "BG",
}

# Aliases that mean the country only in the country column. At the end of an
# address they are locality: "Cardiff, Wales" and "Belfast, Northern Ireland"
# are what a geocoder reads, and removing them as "the country" loses it.
COUNTRY_COLUMN_ONLY_ALIASES: frozenset[str] = frozenset({
    "england", "scotland", "wales", "northern ireland", "holland", "america",
    "trinidad", "bosnia", "south vietnam",
})

# Countries and territories whose name is also the name of a city in them. A
# single trailing "Panama" may be the city, so `country_in_address` removes
# the name only when it is written twice.
CITY_NAMED_COUNTRIES: frozenset[str] = frozenset({
    "PA", "GT", "SG", "KW", "LU", "DJ", "MC", "SM", "MX", "VA", "HK", "MO", "GI",
})

# Country names that are also ordinary place names elsewhere (a US state, and
# towns in several countries). A trailing one is not a country mismatch.
PLACE_NAMES_THAT_ARE_COUNTRIES: frozenset[str] = frozenset({
    "georgia", "jordan", "chad", "lebanon", "jersey",
})
