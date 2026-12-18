"""WorldCat: 948 holdings parsing, classification, configuration, read-only
session behavior, and spreadsheet output. No network is used; the live
OCLC service has NOT been exercised by these tests.
"""
import io
import json
import stat
import sys

import pytest
from openpyxl import Workbook, load_workbook

from conftest import marc_record, worldcat_record
import worldcat_z3950 as wc
from nli_client import NO, REVIEW, YES, NliRecord, SearchError, SearchResult, parse_marc
from spreadsheet_processor import (
    RowPlan, data_rows, nli_group, process_sheet, process_worldcat_sheet, render_groups, worldcat_group,
)

ISBN = "9780299284947"
HUL = ("HUL", "Harvard Univ Libr")
YALE = ("YUS", "Yale Univ Libr")
NYPL = ("NYP", "New York Pub Libr")
HARVARD = ("HUL",)
NLI = ("J9U", "National Library of Israel")
NLI_SYMBOLS = ("J9U",)


def records(data):
    found, problem = wc.records_from_bytes(data)
    assert not problem
    return found


def classify(data, symbols=HARVARD, isbn=ISBN, nli=NLI_SYMBOLS):
    return wc.classify(isbn, records(data), symbols, nli_symbols=nli)


# --- 948 parsing ------------------------------------------------------------

def test_948_symbols_names_and_dedup():
    data = worldcat_record("12345678", [ISBN], [HUL, YALE, ("hul", "Harvard dup"), NYPL])
    (record,) = records(data)
    assert record.oclc_number == "12345678"
    assert record.title == "A book"
    assert record.holdings_fields == 4
    assert record.symbols == ["HUL", "YUS", "NYP"]          # case-insensitive, deduplicated
    assert record.name_of("YUS") == "Yale Univ Libr"
    assert record.url == "https://search.worldcat.org/title/12345678"


@pytest.mark.parametrize("control, expected", [("ocm00123456", "123456"), ("ocn123456789", "123456789"),
                                               ("on1234567890", "1234567890"), ("987654", "987654")])
def test_oclc_number_prefixes(control, expected):
    (record,) = records(worldcat_record("x", [ISBN], [HUL], control=control))
    assert record.oclc_number == expected


def test_oclc_number_from_035_when_001_is_not_oclc():
    data = marc_record([("001", "abc123"), ("020", ("  ", [("a", ISBN)])),
                        ("035", ("  ", [("a", "(OCoLC)ocm55555")])),
                        ("245", ("10", [("a", "T")])), ("948", ("  ", [("c", "HUL")]))])
    assert records(data)[0].oclc_number == "55555"


def test_marc8_record_is_decoded():
    data = worldcat_record("1", [ISBN], [HUL], title="Pe#rez")
    data = data[:9] + b" " + data[10:]                       # leader/09 blank = MARC-8
    data = data.replace(b"Pe#rez", b"Pe\xe2rez")             # MARC-8 combining acute
    assert records(data)[0].title == "Peŕez"


# --- classification ---------------------------------------------------------

def test_harvard_only():
    result = classify(worldcat_record("1", [ISBN], [HUL]))
    assert result.status == wc.UNIQUE and result.holding_count == 1 and result.harvard == ["HUL"]


def test_harvard_only_with_duplicate_harvard_948():
    result = classify(worldcat_record("1", [ISBN], [HUL, ("HUL", "Harvard again")]))
    assert result.status == wc.UNIQUE and result.holding_count == 1


def test_shared_holdings():
    result = classify(worldcat_record("1", [ISBN], [YALE, HUL, NYPL]))
    assert result.status == wc.SHARED and result.holding_count == 3
    assert result.harvard == ["HUL"] and result.others == ["YUS", "NYP"]


def test_no_harvard_symbol_is_review():
    result = classify(worldcat_record("1", [ISBN], [YALE]))
    assert result.status == wc.REVIEW and "no recognized Harvard symbol among" in result.reason
    assert "not a unique holding" in result.reason
    assert result.na_status == wc.REVIEW and result.na_reason == result.reason


def test_configured_harvard_symbols_all_count_as_harvard():
    data = worldcat_record("1", [ISBN], [HUL, ("HLS", "Harvard Law")])
    assert classify(data).status == wc.SHARED   # with only HUL configured, HLS counts as outside
    result = classify(data, symbols=("HUL", "HLS"))
    assert result.status == wc.UNIQUE and result.holding_count == 2
    assert result.harvard == ["HUL", "HLS"]
    assert classify(worldcat_record("1", [ISBN], [("HLS", "Law")]), symbols=("HUL", "HLS")).status == wc.UNIQUE


def test_all_current_harvard_symbols_count_as_harvard():
    """Harvard's libraries with their own OCLC symbols (Law, Fine Arts, Dumbarton Oaks, ...) are Harvard."""
    for symbol in ("HVL", "HFL", "DDO", "BHA", "HMS", "HTV"):
        assert symbol in wc.HARVARD_SYMBOLS
    data = worldcat_record("1", [ISBN], [("DDO", "Harvard Univ Dumbarton Oaks", "US", "DC"),
                                         ("HFL", "Harvard Univ Fine Arts Libr"),
                                         ("HTV", "Biblioteca Berenson", "IT", None)])
    result = wc.classify(ISBN, records(data), wc.HARVARD_SYMBOLS)
    assert result.status == wc.UNIQUE and result.harvard == ["DDO", "HFL", "HTV"]
    assert result.na_status == wc.NA_UNIQUE and not result.na_outside   # Harvard abroad is still Harvard
    # A retired Harvard symbol is not trusted: counted as another library and flagged.
    retired = wc.classify(ISBN, records(worldcat_record("1", [ISBN], [HUL, ("HLS", "Harvard Univ Libr")])),
                          wc.HARVARD_SYMBOLS)
    assert retired.status == wc.SHARED and retired.others == ["HLS"]


# --- North America (948 $a country) ---------------------------------------------

TURKEY = ("BGZ", "Bogazici Univ Libr", "TR", None)


def na(holdings_or_data):
    data = holdings_or_data if isinstance(holdings_or_data, bytes) else worldcat_record("1", [ISBN], holdings_or_data)
    return wc.classify(ISBN, records(data), HARVARD, nli_symbols=NLI_SYMBOLS)


def test_holders_outside_north_america_leave_it_north_american_unique():
    result = na([HUL, TURKEY, NLI, ("GUM", "Univ of Guam", "GU", None)])
    assert (result.status, result.other_libraries) == (wc.SHARED, "Yes")       # worldwide: shared
    assert (result.na_status, result.north_american) == (wc.NA_UNIQUE, "No")   # North America: unique
    assert result.na_outside == {"TR": 1, "IL": 1, "GU": 1}                    # Guam is not included
    row = wc.combine_row(RowPlan([ISBN], False, ISBN), {ISBN: result}, HARVARD, NLI_SYMBOLS)
    assert (row.north_american, row.na_status) == ("No", wc.NA_UNIQUE)
    lines = row.notes.splitlines()
    assert lines[-3:] == ["Other holdings in North America: none reported",
                          "Outside North America: 3 (TR 1, IL 1, GU 1)",
                          "North American unique: no other library in the US, Canada, or Mexico; "
                          "other editions not checked"]


@pytest.mark.parametrize("holder", [
    ("YUS", "Yale Univ Libr", "US", "CT"),
    ("LGG", "McGill Univ", "CA", "QC"),
    ("EL$", "El Colegio de Mexico", "MX", None),
    ("EVIEW", "East View Info Serv", "US", "MN"),   # vendors and test accounts count too
])
def test_any_us_canada_or_mexico_holder_is_held_elsewhere(holder):
    result = na([HUL, TURKEY, holder])
    assert (result.na_status, result.north_american, result.na_others) == (wc.NA_SHARED, "Yes", [holder[0]])


def test_proof_of_a_north_american_holder_is_enough_even_with_unreadable_records():
    data = worldcat_record("1", [ISBN], [HUL, YALE]) + worldcat_record("2", [ISBN], [None])  # US, no symbol
    result = na(data)
    assert result.status == wc.SHARED and result.na_status == wc.NA_SHARED
    assert result.na_complete is False


@pytest.mark.parametrize("holder, reason", [
    (("XXX", "Somewhere", None, None), "no usable country (948 $a)"),
    (("XXX", "Somewhere", "U S", None), "no usable country (948 $a)"),
])
def test_holder_without_a_usable_country_is_review(holder, reason):
    result = na([HUL, holder])
    assert result.na_status == wc.REVIEW and result.north_american == "Review"
    assert reason in result.na_reason and result.na_unknown == ["XXX"]
    row = wc.combine_row(RowPlan([ISBN], False, ISBN), {ISBN: result}, HARVARD, NLI_SYMBOLS)
    assert any(line.startswith("North America: Review: 1 holding institution(s) have no usable country")
               for line in row.notes.splitlines())


def test_conflicting_countries_for_one_symbol_are_not_guessed():
    data = (worldcat_record("1", [ISBN], [HUL, ("XXX", "Somewhere", "TR", None)])
            + worldcat_record("2", [ISBN], [("XXX", "Somewhere", "US", "NY")]))
    result = na(data)
    assert result.na_status == wc.REVIEW and result.na_unknown == ["XXX"]


def test_record_listing_no_holders_counts_as_none_for_north_america_too():
    result = na(worldcat_record("1", [ISBN], [HUL, TURKEY]) + worldcat_record("2", [ISBN], []))
    assert (result.status, result.na_status) == (wc.SHARED, wc.NA_UNIQUE)
    alone = na(worldcat_record("1", [ISBN], [HUL]) + worldcat_record("2", [ISBN], []))
    assert (alone.status, alone.na_status) == (wc.UNIQUE, wc.NA_UNIQUE)
    row = wc.combine_row(RowPlan([ISBN], False, ISBN), {ISBN: alone}, HARVARD, NLI_SYMBOLS)
    assert not any(line.startswith("North America: Review") for line in row.notes.splitlines())


def test_holding_without_symbol_is_judged_by_its_country_for_north_america():
    abroad = worldcat_record("1", [ISBN], [HUL, (None, "Unknown", "TR", None)])
    result = na(abroad)
    assert result.status == wc.REVIEW                        # worldwide: an unidentified holder
    assert result.na_status == wc.NA_UNIQUE                  # but it is outside North America
    row = wc.combine_row(RowPlan([ISBN], False, ISBN), {ISBN: result}, HARVARD, NLI_SYMBOLS)
    assert (row.status, row.na_status) == (wc.REVIEW, wc.NA_UNIQUE)
    for country in ("US", None):
        result = na(worldcat_record("1", [ISBN], [HUL, (None, "Unknown", country, None)]))
        assert result.na_status == wc.REVIEW and "no institution symbol" in result.na_reason


def test_north_american_review_reason_is_added_when_worldwide_is_decided():
    result = na([HUL, TURKEY, ("XXX", "Somewhere", None, None)])
    assert result.status == wc.SHARED and result.na_status == wc.REVIEW
    row = wc.combine_row(RowPlan([ISBN], False, ISBN), {ISBN: result}, HARVARD, NLI_SYMBOLS)
    lines = row.notes.splitlines()
    assert "No usable country (948 $a): XXX (Somewhere)" in lines
    assert "Outside North America: 1 (TR 1)" in lines


def test_record_listing_no_holders_counts_as_having_none():
    """A record with no 948 field lists no holders: read as zero holders, not as unreadable."""
    extra = worldcat_record("2", [ISBN], [])
    result = classify(worldcat_record("1", [ISBN], [HUL, NLI]) + extra)
    assert answers(result) == ("Yes", "No", wc.UNIQUE) and result.holding_count == 2
    assert classify(worldcat_record("1", [ISBN], [HUL, YALE]) + extra).other_libraries_count == 1
    only = classify(extra)                        # the only record lists no holders
    assert answers(only) == ("No", "No", wc.REVIEW) and only.holding_count == 0
    assert only.reason.startswith("Harvard's holding is not confirmed")   # not "could not be read"


def test_948_without_symbol_blocks_uniqueness():
    result = classify(worldcat_record("1", [ISBN], [HUL, None]))
    assert result.status == wc.REVIEW and "lack an institution symbol" in result.reason


def test_948_without_symbol_still_proves_shared():
    result = classify(worldcat_record("1", [ISBN], [HUL, YALE, None]))
    assert result.status == wc.SHARED and result.holding_count is None  # count unknown


def test_oversized_record_is_flagged(monkeypatch):
    monkeypatch.setattr(wc, "OVERSIZE_BYTES", 100)
    result = classify(worldcat_record("1", [ISBN], [HUL]))
    assert result.status == wc.REVIEW and "very large" in result.reason


def test_truncated_or_malformed_data_is_a_problem():
    data = worldcat_record("1", [ISBN], [HUL])
    for broken in (data[:-20], b"garbage!!"):
        found, problem = wc.records_from_bytes(broken)
        assert not found and problem


def test_deleted_and_unnumbered_records_are_not_trusted():
    deleted = worldcat_record("1", [ISBN], [HUL])
    deleted = deleted[:5] + b"d" + deleted[6:]
    assert classify(deleted).status == wc.REVIEW
    unnumbered = marc_record([("020", ("  ", [("a", ISBN)])), ("948", ("  ", [("c", "HUL")]))])
    assert classify(unnumbered).status == wc.REVIEW


# Several records listing the ISBN: holdings are pooled.

def test_harvard_on_one_record_and_others_on_another_is_shared():
    data = worldcat_record("1", [ISBN], [HUL]) + worldcat_record("2", ["0299284948"], [YALE])
    result = classify(data)
    assert result.status == wc.SHARED and result.holding_count == 2
    assert [r.oclc_number for r in result.records] == ["1", "2"]


def test_duplicate_records_held_only_by_harvard_are_harvard_only():
    data = worldcat_record("1", [ISBN], [HUL]) + worldcat_record("2", [ISBN], [HUL])
    result = classify(data)
    assert result.status == wc.UNIQUE and result.holding_count == 1


def test_several_records_without_harvard_are_review():
    data = worldcat_record("1", [ISBN], [YALE]) + worldcat_record("2", [ISBN], [NYPL, YALE])
    result = classify(data)
    assert result.status == wc.REVIEW and result.others == ["YUS", "NYP"]


@pytest.mark.parametrize("second", [
    worldcat_record("2", [ISBN], [None]),         # a 948 with no symbol: could be anyone
    worldcat_record("2", [ISBN], [], control="xyz"),   # no OCLC number: not trusted
])
def test_unreadable_second_record_blocks_harvard_only(second):
    assert classify(worldcat_record("1", [ISBN], [HUL]) + second).status == wc.REVIEW


def test_unreadable_second_record_does_not_undo_shared():
    data = worldcat_record("1", [ISBN], [HUL, YALE]) + worldcat_record("2", [ISBN], [None])
    result = classify(data)
    assert result.status == wc.SHARED and result.holding_count is None


def test_record_not_listing_isbn_in_020a_needs_review():
    data = worldcat_record("1", ["9780306406157"], [HUL], extra=[("776", ("08", [("z", ISBN)]))])
    result = classify(data)
    assert result.status == wc.REVIEW and "020 $a" in result.reason and not result.records


def test_only_matching_record_is_used():
    """A returned record that does not list our ISBN is ignored if another does."""
    data = worldcat_record("1", [ISBN], [HUL]) + worldcat_record("2", ["9780306406157"], [YALE])
    assert classify(data).status == wc.UNIQUE


def test_no_records_and_unretrievable_records_are_review():
    result = wc.classify(ISBN, [], HARVARD)
    assert result.status == wc.REVIEW and result.reason == "No OCLC record found for this ISBN"
    result = wc.classify(ISBN, records(worldcat_record("1", [ISBN], [HUL])), HARVARD,
                         problems=["OCLC reported that the record is too large to send"])
    assert result.status == wc.REVIEW and "too large" in result.reason
    shared = wc.classify(ISBN, records(worldcat_record("1", [ISBN], [HUL, YALE])), HARVARD,
                         problems=["OCLC reported that the record is too large to send"])
    assert shared.status == wc.SHARED   # proof of sharing stands


# --- Harvard / NLI / other libraries (revised uniqueness policy) ------------

def answers(result):
    return result.nli_in_worldcat, result.other_libraries, result.status


@pytest.mark.parametrize("holdings, expected", [
    ([HUL, NLI, YALE], ("Yes", "Yes", wc.SHARED)),      # 1. Harvard + NLI + another library
    ([HUL, NLI], ("Yes", "No", wc.UNIQUE)),             # 2. Harvard + NLI only: qualifies
    ([HUL, YALE], ("No", "Yes", wc.SHARED)),            # 3. Harvard + another library
    ([HUL], ("No", "No", wc.UNIQUE)),                   # 4. Harvard only: qualifies
])
def test_main_scenarios(holdings, expected):
    result = classify(worldcat_record("1", [ISBN], holdings))
    assert answers(result) == expected
    assert result.harvard_holding_confirmed and result.holdings_complete
    assert result.nli_holding_confirmed == (NLI in holdings)
    assert result.other_libraries_count == (1 if YALE in holdings else 0)
    assert "J9U" not in result.other_holding_institutions and "HUL" not in result.other_holding_institutions


@pytest.mark.parametrize("holdings, nli, others", [
    ([NLI], "Yes", "No"),
    ([NLI, YALE], "Yes", "Yes"),
    ([YALE], "No", "Yes"),
])
def test_harvard_not_confirmed_is_never_unique(holdings, nli, others):
    """5. Columns follow the actual holdings; the category stays Review."""
    result = classify(worldcat_record("1", [ISBN], holdings))
    assert answers(result) == (nli, others, wc.REVIEW)
    assert not result.harvard_holding_confirmed
    assert result.reason.startswith("Harvard's holding is not confirmed")
    row = wc.combine_row(RowPlan([ISBN], False, ISBN), {ISBN: result}, HARVARD, NLI_SYMBOLS)
    assert "Harvard: NOT confirmed" in row.notes.splitlines()
    from spreadsheet_processor import _worldcat_fills
    fills = _worldcat_fills(row)
    assert [f.fgColor.rgb[-6:] for f in fills[1:3]] == ["FFF0BD", "FFF0BD"]  # review styling
    assert fills[3].fill_type is None                                        # notes: no color


def test_several_nli_symbols_are_all_nli():
    """6. Every configured NLI symbol counts as NLI, not as another library."""
    data = worldcat_record("1", [ISBN], [HUL, NLI, ("J9X", "NLI branch")])
    result = classify(data, nli=("J9U", "J9X"))
    assert answers(result) == ("Yes", "No", wc.UNIQUE) and result.nli == ["J9U", "J9X"]
    assert answers(classify(data)) == ("Yes", "Yes", wc.SHARED)  # J9X unlisted: another library


def test_several_harvard_symbols_are_all_harvard():
    data = worldcat_record("1", [ISBN], [HUL, ("HLS", "Harvard Law"), NLI])
    assert answers(classify(data, symbols=("HUL", "HLS"))) == ("Yes", "No", wc.UNIQUE)


def test_duplicate_symbols_counted_once():
    """7. Repeated 948s (any case) do not inflate the counts."""
    data = worldcat_record("1", [ISBN], [HUL, ("hul", "dup"), NLI, ("j9u", "dup"), YALE, YALE])
    result = classify(data)
    assert answers(result) == ("Yes", "Yes", wc.SHARED)
    assert result.holding_count == 3 and result.other_libraries_count == 1
    assert (result.harvard, result.nli, result.others) == (["HUL"], ["J9U"], ["YUS"])


def test_worldcat_columns_ignore_the_independent_nli_search():
    """8. NLI found (or failed) in the separate NLI search: WorldCat still says No."""
    wb = _sheet()
    sheet = wb["Books"]
    rows = data_rows(sheet)
    wcat = {ISBN: _result(worldcat_record("111", [ISBN], [HUL])),
            "9780000000002": wc.classify("9780000000002", [], HARVARD)}
    exported = []
    for nli_result in (SearchResult(YES, [NliRecord("990001", "Origins", {ISBN}, ["NLI"])]),
                       SearchResult(REVIEW, reason="Connection timeout", failed=True)):
        wb = _sheet()
        sheet = wb["Books"]
        nli_rows, _ = process_sheet(sheet, rows, 2, lambda isbn: nli_result)
        wc_rows, _ = process_worldcat_sheet(sheet, rows, 2, wcat.__getitem__, HARVARD)
        output, _ = render_groups(wb, "Books", [nli_group(nli_rows), worldcat_group(wc_rows)])
        ws = load_workbook(io.BytesIO(output))["Books"]
        exported.append([[ws.cell(r, c).value for c in (3, 4, 5)] for r in (2, 3)])
    assert exported[0] == exported[1]
    assert exported[0][0][:2] == ["No", "No"]


@pytest.mark.parametrize("data, expected", [
    (worldcat_record("1", [ISBN], [HUL, NLI]) + worldcat_record("2", [ISBN], [None]),
     ("Yes", "Review", wc.REVIEW)),                       # second record: a 948 without $c
    (worldcat_record("1", [ISBN], [HUL, None]), ("Review", "Review", wc.REVIEW)),  # 948 without $c
    (worldcat_record("1", [ISBN], [HUL, YALE, None]), ("Review", "Yes", wc.SHARED)),  # proof stands
    (worldcat_record("1", ["9780306406157"], [HUL]), ("Review", "Review", wc.REVIEW)),  # related edition
])
def test_incomplete_or_ambiguous_is_review_never_no(data, expected):
    """9. Unknown is never turned into No."""
    result = classify(data)
    assert answers(result) == expected
    if result.other_libraries != "No":
        assert result.other_libraries_count is None


def test_failures_and_too_many_hits_are_review():
    assert answers(wc.blocked("Connection timeout", failed=True)) == ("Review", "Review", wc.REVIEW)
    result = scripted(ScriptedSession({ISBN: wc.MAX_RECORDS + 1})).search_isbn(ISBN)
    assert answers(result) == ("Review", "Review", wc.REVIEW)
    unretrieved = wc.classify(ISBN, records(worldcat_record("1", [ISBN], [HUL, NLI])), HARVARD,
                              problems=["OCLC reported that the record is too large to send"])
    assert answers(unretrieved) == ("Yes", "Review", wc.REVIEW)


def test_nli_symbols_not_configured_is_safe():
    """10. Without NLI symbols, a non-Harvard holder might be NLI: Review, never unique."""
    for holdings in ([HUL, NLI], [HUL, YALE], [HUL, NLI, YALE]):
        result = classify(worldcat_record("1", [ISBN], holdings), nli=())
        assert answers(result) == ("Review", "Review", wc.REVIEW)
        assert "NLI's OCLC symbol is not configured" in result.reason
    # Harvard alone needs no NLI symbol to be sure: nobody else reports it.
    assert answers(classify(worldcat_record("1", [ISBN], [HUL]), nli=())) == ("No", "No", wc.UNIQUE)


def test_symbol_nli_is_not_the_national_library_of_israel():
    """OCLC symbol "NLI" is Nobles County Library (Minnesota): another library."""
    result = classify(worldcat_record("1", [ISBN], [HUL, ("NLI", "Nobles County Library")]))
    assert answers(result) == ("No", "Yes", wc.SHARED) and result.others == ["NLI"]


def test_lookalike_names_are_counted_as_other_libraries_and_flagged():
    """An unlisted symbol counts as another library even if its name looks like Harvard or NLI."""
    data = worldcat_record("1", [ISBN], [HUL, ("XYZ", "National Library of Israel annex"),
                                         ("HLS", "Harvard Law School Libr")])
    result = classify(data)
    assert answers(result) == ("No", "Yes", wc.SHARED) and result.others == ["XYZ", "HLS"]
    row = wc.combine_row(RowPlan([ISBN], False, ISBN), {ISBN: result}, HARVARD, NLI_SYMBOLS)
    assert ("Check: XYZ (National Library of Israel annex), HLS (Harvard Law School Libr) not a recognized "
            "Harvard/NLI symbol; counted as another library") in row.notes.splitlines()


def test_qualifying_unique_notes():
    result = classify(worldcat_record("111", [ISBN], [HUL, NLI], title="Origins"))
    row = wc.combine_row(RowPlan([ISBN], False, ISBN), {ISBN: result}, HARVARD, NLI_SYMBOLS)
    assert row.notes.splitlines() == [
        "Origins (OCLC 111)", "Holding libraries: 2", "Harvard: confirmed (HUL)",
        "NLI: reported in WorldCat (J9U)", "Other holdings: none reported",
        "Qualifying unique: no libraries besides Harvard and NLI; other editions not checked",
        "Other holdings in North America: none reported", "Outside North America: 1 (IL 1)",
        "North American unique: no other library in the US, Canada, or Mexico; other editions not checked"]
    assert (row.north_american, row.na_status) == ("No", wc.NA_UNIQUE)


# --- configuration and credentials -------------------------------------------

def test_login_checks_format_without_echoing():
    config = wc.login(" 100123456 ", "s3cret")
    assert (config.authorization, config.password) == ("100123456", "s3cret")
    assert config.harvard_symbols == wc.HARVARD_SYMBOLS and config.harvard_symbols[0] == "HUL"
    assert config.nli_symbols == ("J9U",)
    with pytest.raises(wc.LoginFormatError, match="Enter both"):
        wc.login("100123456", "")
    with pytest.raises(wc.LoginFormatError) as exc:
        wc.login("100123456", "bad pw")
    assert "bad pw" not in str(exc.value)


def test_no_stored_login_is_ever_read():
    """The module has no way to read a login from secrets, the environment or
    a file: only what is passed to login()."""
    from conftest import ROOT
    for path in (ROOT / "worldcat_z3950.py", ROOT / "app.py"):
        source = path.read_text()
        for stored in ("OCLC_AUTHORIZATION", "OCLC_PASSWORD", "st.secrets", "secrets.get", "getenv(\"OCLC"):
            assert stored not in source, (path.name, stored)
    assert not hasattr(wc, "load_config")


def test_credentials_never_appear_in_repr():
    config = wc.WorldCatConfig("100123456", "s3cret")
    assert "s3cret" not in repr(config) and "s3cret" not in str(config) and "100123456" not in repr(config)


# --- read-only session -------------------------------------------------------

@pytest.mark.parametrize("command", ["update insert 1 rec.xml", "itemorder ill 1", "xmles 1.2 x",
                                     "adm-commit", "set_apdufile x"])
def test_only_read_commands_can_be_sent(command):
    session = wc.WorldCatSession("/bin/true", wc.WorldCatConfig("a", "b"))
    with pytest.raises(ValueError, match="read-only"):
        session.command(command)


FAKE_YAZ = r'''#!{python}
import json, os, sys
mode = os.environ.get("FAKE_YAZ_MODE", "ok")
hits_by_term = json.loads(os.environ["FAKE_YAZ_HITS"])   # term -> [mrc path or "DIAG16"]
with open(os.environ["FAKE_YAZ_LOG"], "a") as log:
    log.write("START HOME=%s\n" % os.environ.get("HOME"))
dump, current = None, []
def out(*lines):
    for line in lines:
        sys.stdout.write(line + "\n")
    sys.stdout.flush()
for line in sys.stdin:
    cmd = line.strip()
    word = cmd.split(" ")[0]
    with open(os.environ["FAKE_YAZ_LOG"], "a") as log:
        log.write("CMD " + word + "\n")
    sys.stdout.write("Z> ")
    if word == "authentication":
        out("Authentication set to User (%s), Pass (%s)" % tuple(cmd.split(" ")[1:3]))
    elif word == "open":
        if mode == "reject":
            out("Connecting...OK.", "Sent initrequest.", "Connection rejected by v3 target.")
        else:
            out("Connecting...OK.", "Sent initrequest.", "Connection accepted by v3 target.")
    elif word in ("format", "elements", "negcharset"):
        with open(os.environ["FAKE_YAZ_LOG"], "a") as log:
            log.write("ARG " + cmd + "\n")
    elif word == "set_marcdump":
        dump = cmd.split(" ", 1)[1]
    elif word == "find":
        current = hits_by_term.get(cmd.rsplit(" ", 1)[1], [])
        out("Sent searchRequest.", "Received SearchResponse.", "Search was a success.",
            "Number of hits: %d, setno 1" % len(current), "records returned: 0")
    elif word == "show":
        item = current[int(cmd.split(" ")[1]) - 1]
        out("Sent presentRequest (1+1).")
        if item == "DIAG16":
            out("Diagnostic message(s) from database:",
                "    [16] Record too large to be returned -- v2 addinfo ''")
        else:
            with open(dump, "ab") as f, open(item, "rb") as src:
                f.write(src.read())
            out("Records: 1", "[OLUCWorldCat]Record type: USmarc")
    elif word == "quit":
        break
    else:
        out("Unknown command: %s." % word, "Type 'help' for list of commands")
'''

SECRET = "Pa55-word"


@pytest.fixture
def fake_worldcat(tmp_path, monkeypatch):
    exe = tmp_path / "yaz-client"
    exe.write_text(FAKE_YAZ.replace("{python}", sys.executable))
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "yaz.log"
    monkeypatch.setenv("FAKE_YAZ_LOG", str(log))
    monkeypatch.setattr(wc, "REQUEST_GAP_SECONDS", 0)

    def setup(hits):
        paths = {}
        for term, items in hits.items():
            paths[term] = []
            for i, item in enumerate(items):
                if isinstance(item, bytes):
                    path = tmp_path / f"{term}-{i}.mrc"
                    path.write_bytes(item)
                    item = str(path)
                paths[term].append(item)
        monkeypatch.setenv("FAKE_YAZ_HITS", json.dumps(paths))
        config = wc.WorldCatConfig("100999999", SECRET)
        client = wc.WorldCatClient(config, str(exe), sleep=lambda s: None, session_factory=lambda e: (
            wc.WorldCatSession(e, config, connect_timeout=5, command_timeout=5)))
        return client, (lambda: log.read_text() if log.exists() else "")
    return setup


def test_end_to_end_read_only_session(fake_worldcat):
    unique = worldcat_record("111", [ISBN], [HUL])
    shared = worldcat_record("222", ["9780306406157"], [HUL, YALE])
    client, log = fake_worldcat({ISBN: [unique], "0299284948": [unique], "9780306406157": [shared]})
    with client:
        first = client.search_isbn(ISBN)
        second = client.search_isbn("9780306406157")
        third = client.search_isbn("9780000000002")
    assert first.status == wc.UNIQUE and [r.oclc_number for r in first.records] == ["111"]
    assert second.status == wc.SHARED and second.others == ["YUS"]
    assert third.status == wc.REVIEW and not third.failed and "No OCLC record" in third.reason
    text = log()
    assert text.count("START") == 1                        # one connection for the batch
    assert "ARG elements FA" in text and "ARG format usmarc" in text
    commands = {line.split(" ")[1] for line in text.splitlines()
                if line.startswith("CMD ") and not line.startswith("CMD zzend")}
    assert commands <= wc.ALLOWED_COMMANDS | {"quit"}       # nothing that could modify WorldCat
    assert "HOME=" in text and "HOME=None" not in text      # private HOME for yaz-client
    for result in (first, second, third):
        assert SECRET not in repr(result)


def test_oversized_diagnostic_is_review(fake_worldcat):
    client, _ = fake_worldcat({ISBN: ["DIAG16"]})
    with client:
        result = client.search_isbn(ISBN)
    assert result.status == wc.REVIEW and not result.failed and "too large" in result.reason


def test_connect_checks_the_login_before_searching(fake_worldcat, monkeypatch):
    client, log = fake_worldcat({})
    with client:
        client.connect()                                    # accepted: no exception
    assert log().count("START") == 1 and "CMD find" not in log()
    monkeypatch.setenv("FAKE_YAZ_MODE", "reject")
    client, _ = fake_worldcat({})
    with client, pytest.raises(wc.AuthenticationError) as exc:
        client.connect()
    assert client.login_rejected and SECRET not in str(exc.value)


def test_rejected_login_fails_fast_without_leaking(fake_worldcat, monkeypatch):
    client, log = fake_worldcat({})
    monkeypatch.setenv("FAKE_YAZ_MODE", "reject")
    with client:
        first = client.search_isbn(ISBN)
        second = client.search_isbn("9780306406157")
    assert first.status == wc.REVIEW and first.failed and "rejected the login" in first.reason
    assert second.failed and log().count("START") == 1     # not retried, no new connections
    assert SECRET not in first.reason and SECRET not in second.reason


class ScriptedSession:
    """search(term) -> hits or exception; fetch_record(i) -> (bytes, problem)."""
    def __init__(self, script, records=()):
        self.script, self.records, self.searched = script, list(records), []

    def open(self):
        pass

    def close(self):
        pass

    def search(self, term):
        self.searched.append(term)
        outcome = self.script.get(term, 0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def fetch_record(self, position):
        return self.records[position - 1], ""


def scripted(session):
    return wc.WorldCatClient(wc.WorldCatConfig("a", "b"), "/bin/true",
                             session_factory=lambda exe: session, sleep=lambda s: None)


def test_isbn13_is_searched_and_isbn10_only_as_a_fallback():
    record = worldcat_record("1", [ISBN], [HUL])
    found = ScriptedSession({ISBN: 1, "0299284948": 1}, [record])
    assert scripted(found).search_isbn(ISBN).status == wc.UNIQUE
    assert found.searched == [ISBN]                           # no second search
    fallback = ScriptedSession({ISBN: 0, "0299284948": 1}, [record])
    assert scripted(fallback).search_isbn("0299284948").status == wc.UNIQUE
    assert fallback.searched == [ISBN, "0299284948"]          # nothing under the ISBN-13
    nothing = ScriptedSession({})
    result = scripted(nothing).search_isbn(ISBN)
    assert nothing.searched == [ISBN, "0299284948"] and "No OCLC record" in result.reason
    no_isbn10 = ScriptedSession({})
    scripted(no_isbn10).search_isbn("9791032305690")         # 979 ISBNs have no ISBN-10
    assert no_isbn10.searched == ["9791032305690"]


def test_failed_isbn13_search_is_not_replaced_by_the_isbn10():
    session = ScriptedSession({ISBN: SearchError("Connection timeout")})
    result = scripted(session).search_isbn(ISBN)
    assert result.failed and "0299284948" not in session.searched


def test_too_many_hits_is_review_not_failure():
    result = scripted(ScriptedSession({ISBN: wc.MAX_RECORDS + 1})).search_isbn(ISBN)
    assert result.status == wc.REVIEW and not result.failed and "too many" in result.reason


def test_failed_search_is_review_and_retried_later():
    session = ScriptedSession({"0299284948": SearchError("Connection timeout")})
    result = scripted(session).search_isbn(ISBN)
    assert result.status == wc.REVIEW and result.failed and "Connection timeout" in result.reason


# --- rows, spreadsheet and summary -------------------------------------------

def _result(data, symbols=HARVARD):
    return wc.classify(ISBN, records(data), symbols)


def test_row_notes_and_link():
    result = _result(worldcat_record("111", [ISBN], [HUL, YALE], title="Origins"))
    row = wc.combine_row(RowPlan([ISBN], False, ISBN), {ISBN: result}, HARVARD)
    assert (row.status, row.nli_in_worldcat, row.other_libraries) == (wc.SHARED, "No", "Yes")
    assert row.url == "https://search.worldcat.org/title/111"
    assert row.notes.splitlines() == ["Origins (OCLC 111)", "Holding libraries: 2",
                                      "Harvard: confirmed (HUL)",
                                      "NLI: not reported in WorldCat",
                                      "Other holdings (1): YUS (Yale Univ Libr)",
                                      "Other holdings in North America (1): YUS (Yale Univ Libr, US-MA)"]
    assert (row.north_american, row.na_status) == ("Yes", wc.NA_SHARED)


def test_row_notes_keep_every_matching_record():
    data = (worldcat_record("1", [ISBN], [YALE], title="Dup")
            + worldcat_record("2", [ISBN], [HUL], title="Print"))
    row = wc.combine_row(RowPlan([ISBN], False, ISBN), {ISBN: _result(data)}, HARVARD)
    assert row.status == wc.SHARED
    assert row.url == "https://search.worldcat.org/title/2"   # the record Harvard is on
    assert row.notes.splitlines() == [
        "2 OCLC records list this ISBN:",
        "OCLC 1: Dup (1 holding library; Harvard: no; NLI: no)",
        "OCLC 2: Print (1 holding library; Harvard: yes; NLI: no)",
        "Holding libraries: 2 (all records combined)",
        "Harvard: confirmed (HUL)",
        "NLI: not reported in WorldCat",
        "Other holdings (1): YUS (Yale Univ Libr)",
        "Other holdings in North America (1): YUS (Yale Univ Libr, US-MA)",
    ]


def test_review_notes_lead_with_the_reason():
    row = wc.combine_row(RowPlan([ISBN], False, ISBN),
                         {ISBN: _result(worldcat_record("1", [ISBN], [YALE], title="T"))}, HARVARD)
    assert row.status == wc.REVIEW
    lines = row.notes.splitlines()
    assert lines[0].startswith("Harvard's holding is not confirmed: no recognized Harvard symbol "
                               "among the 1 holding institution(s)")
    assert lines[1:] == ["T (OCLC 1)", "Holding libraries: 1", "Harvard: NOT confirmed",
                         "NLI: not reported in WorldCat", "Other holdings (1): YUS (Yale Univ Libr)",
                         "Other holdings in North America (1): YUS (Yale Univ Libr, US-MA)"]   # reason not repeated
    assert (row.nli_in_worldcat, row.other_libraries) == ("No", "Yes")


def test_row_with_two_isbns_is_pooled():
    other = "9780306406157"
    plan = RowPlan([ISBN, other], False, "x")
    unique = _result(worldcat_record("1", [ISBN, other], [HUL]))
    assert wc.combine_row(plan, {ISBN: unique, other: unique}, HARVARD).status == wc.UNIQUE
    elsewhere = wc.classify(other, records(worldcat_record("2", [other], [YALE])), HARVARD)
    assert wc.combine_row(plan, {ISBN: unique, other: elsewhere}, HARVARD).status == wc.SHARED
    failed = wc.blocked("Connection timeout", failed=True)
    partial = wc.combine_row(plan, {ISBN: unique, other: failed}, HARVARD)
    assert partial.status == wc.REVIEW and f"ISBN {other}: Connection timeout" in partial.notes
    nothing = wc.classify(other, [], HARVARD)
    assert wc.combine_row(plan, {ISBN: unique, other: nothing}, HARVARD).status == wc.UNIQUE
    none = wc.combine_row(plan, {ISBN: nothing, other: nothing}, HARVARD)
    assert none.status == wc.REVIEW and none.notes == "No OCLC record found for these ISBNs"


def test_missing_and_invalid_isbns():
    assert wc.combine_row(RowPlan([], False, None), {}, HARVARD).notes == "Missing ISBN"
    assert wc.combine_row(RowPlan([], True, "123"), {}, HARVARD).status == wc.REVIEW


def test_summary_categories_are_exclusive_and_nli_is_separate():
    def row(status, nli, na=wc.REVIEW):
        return wc.WorldCatRow(status, nli, "No", "", na_status=na)
    rows = ([row(wc.UNIQUE, "Yes", wc.NA_UNIQUE)] + [row(wc.UNIQUE, "No", wc.NA_UNIQUE)]
            + [row(wc.SHARED, "Yes", wc.NA_UNIQUE)] * 3
            + [row(wc.REVIEW, "Review")] * 4 + [row(wc.REVIEW, "Yes", wc.NA_SHARED)])
    total, categories, nli, na = wc.summary(rows)
    assert total == 10
    assert categories == [("Qualifying unique", 2, 0.2), ("Shared holdings", 3, 0.3),
                          ("Review", 5, 0.5)]
    assert sum(n for _, n, _ in categories) == total
    assert nli == (5, 0.5)                                  # overlaps the categories
    assert na == [("North American unique", 5, 0.5), ("Shared holdings in North America", 1, 0.1),
                  ("Review", 4, 0.4)]
    assert wc.summary([]) == (0, [("Qualifying unique", 0, 0.0), ("Shared holdings", 0, 0.0),
                                  ("Review", 0, 0.0)], (0, 0.0),
                              [("North American unique", 0, 0.0),
                               ("Shared holdings in North America", 0, 0.0), ("Review", 0, 0.0)])


def _sheet():
    wb = Workbook()
    ws = wb.active
    ws.title = "Books"
    ws.append(["Title", "ISBN"])
    ws.append(["Unique", ISBN])
    ws.append(["Absent", "9780000000002"])
    return wb


def test_combined_export_keeps_both_catalogs():
    wb = _sheet()
    sheet = wb["Books"]
    rows = data_rows(sheet)
    nli = {ISBN: SearchResult(YES, [NliRecord("990001", "Origins", {ISBN}, ["NLI"])]),
           "9780000000002": SearchResult(NO)}
    unique = _result(worldcat_record("111", [ISBN], [HUL], title="Origins"))
    wcat = {ISBN: unique, "9780000000002": wc.classify("9780000000002", [], HARVARD)}
    nli_rows, _ = process_sheet(sheet, rows, 2, nli.__getitem__)
    wc_rows, stopped = process_worldcat_sheet(sheet, rows, 2, wcat.__getitem__, HARVARD)
    assert stopped is None
    output, (nli_counts, wc_counts) = render_groups(wb, "Books", [nli_group(nli_rows), worldcat_group(wc_rows)])
    ws = load_workbook(io.BytesIO(output))["Books"]
    assert [ws.cell(1, c).value for c in range(1, 9)] == [
        "NLI Match", "NLI Notes", "WorldCat NLI Match", "WorldCat Other Holdings (Worldwide)",
        "WorldCat Other Holdings (North America)", "WorldCat Notes", "Title", "ISBN"]
    # The independent NLI search found the book; WorldCat does not report NLI: still "No".
    assert [ws.cell(2, c).value for c in (1, 3, 4, 5, 7, 8)] == [YES, "No", "No", "No", "Unique", ISBN]
    assert "Holding libraries: 1" in ws.cell(2, 6).value
    assert [ws.cell(3, c).value for c in (1, 2, 3, 4, 5, 6)] == [NO, None, "Review", "Review", "Review",
                                                                "No OCLC record found for this ISBN"]
    assert ws.cell(2, 6).hyperlink.target == "https://search.worldcat.org/title/111"
    assert ws.cell(2, 2).hyperlink.target.endswith("NNL_ALEPH990001/NLI")
    assert ws.cell(1, 4).alignment.wrap_text and not ws.cell(1, 1).alignment.wrap_text
    # Each catalog colors only its own columns; WorldCat Notes and the input columns keep no fill.
    assert ws.cell(3, 1).fill.fgColor.rgb.endswith("F7D9D9")        # NLI No: red (unchanged)
    assert [ws.cell(2, c).fill.fgColor.rgb[-6:] for c in (3, 4, 5)] == ["F7D9D9"] * 3
    assert [ws.cell(3, c).fill.fgColor.rgb[-6:] for c in (3, 4, 5)] == ["FFF0BD"] * 3
    assert all(ws.cell(r, c).fill.fill_type is None for r in (2, 3) for c in (6, 7))
    assert nli_counts == {YES: 1, NO: 1} and wc_counts == {wc.UNIQUE: 1, wc.REVIEW: 1}


def test_worldcat_only_export_colors_only_new_columns():
    wb = _sheet()
    sheet = wb["Books"]
    rows = data_rows(sheet)
    wcat = {ISBN: _result(worldcat_record("111", [ISBN], [HUL, YALE])),
            "9780000000002": wc.blocked("Connection timeout", failed=True)}
    wc_rows, _ = process_worldcat_sheet(sheet, rows, 2, wcat.__getitem__, HARVARD)
    output, _ = render_groups(wb, "Books", [worldcat_group(wc_rows)])
    ws = load_workbook(io.BytesIO(output))["Books"]
    assert ws.max_column == 6 and ws.cell(1, 5).value == "Title"
    assert [ws.cell(2, c).value for c in (1, 2, 3)] == ["No", "Yes", "Yes"]
    assert [ws.cell(2, c).fill.fgColor.rgb[-6:] for c in (1, 2, 3)] == ["F7D9D9", "DDF1D8", "DDF1D8"]
    assert [ws.cell(3, c).fill.fgColor.rgb[-6:] for c in (1, 2, 3)] == ["FFF0BD"] * 3
    assert all(ws.cell(r, c).fill.fill_type is None for r in (2, 3) for c in (4, 5, 6))
    assert ws.cell(3, 4).value.startswith("Connection timeout")


def test_record_lines_name_the_holdings_problem():
    data = (worldcat_record("1", [ISBN], [HUL, YALE], title="Held")
            + worldcat_record("2", [ISBN], [], title="Empty")
            + worldcat_record("3", [ISBN], [YALE, None], title="Partial"))
    row = wc.combine_row(RowPlan([ISBN], False, ISBN), {ISBN: _result(data)}, HARVARD, NLI_SYMBOLS)
    lines = row.notes.splitlines()
    assert "OCLC 2: Empty (no holding libraries listed; Harvard: no; NLI: no)" in lines
    assert "OCLC 3: Partial (a holding has no institution symbol (948 $c))" in lines
    assert not any("not fully read" in line for line in lines)


def test_existing_links_move_with_their_cells():
    """Re-uploading an output (or any sheet with links): links follow their text."""
    wb = _sheet()
    sheet = wb["Books"]
    sheet["A2"].hyperlink = "https://example.org/unique"
    wb = load_workbook(io.BytesIO(_save(wb)))            # as if uploaded
    sheet = wb["Books"]
    rows = data_rows(sheet)
    wcat = {ISBN: _result(worldcat_record("111", [ISBN], [HUL])),
            "9780000000002": wc.classify("9780000000002", [], HARVARD)}
    wc_rows, _ = process_worldcat_sheet(sheet, rows, 2, wcat.__getitem__, HARVARD)
    first, _ = render_groups(wb, "Books", [worldcat_group(wc_rows)])
    wb = load_workbook(io.BytesIO(first))                 # the WorldCat output, uploaded again
    sheet = wb["Books"]
    nli = {ISBN: SearchResult(NO), "9780000000002": SearchResult(NO)}
    nli_rows, _ = process_sheet(sheet, data_rows(sheet), 6, nli.__getitem__)
    second, _ = render_groups(wb, "Books", [nli_group(nli_rows)])
    ws = load_workbook(io.BytesIO(second))["Books"]
    links = {c.coordinate: c.hyperlink.target for r in ws.iter_rows() for c in r if c.hyperlink}
    assert ws["F1"].value == "WorldCat Notes" and ws["G2"].value == "Unique"
    assert links == {"F2": "https://search.worldcat.org/title/111", "G2": "https://example.org/unique"}


def _save(wb):
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
