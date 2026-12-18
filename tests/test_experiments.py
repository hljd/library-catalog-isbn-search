"""The WorldCat scope experiments (experiments/): Option A (040 $b English
records) and Option B (948 $a country). Offline: mock MARC records and the
fake yaz-client from test_worldcat; no live OCLC service is used.
"""
import io
import json
import stat
import sys

import pytest
from openpyxl import Workbook, load_workbook

from conftest import ROOT, worldcat_record
import worldcat_z3950 as wc
from isbn_utils import isbn13
from spreadsheet_processor import WORLDCAT_HEADERS, RowPlan
from test_worldcat import FAKE_YAZ

sys.path.insert(0, str(ROOT / "experiments"))
import worldcat_experiment as ex  # noqa: E402
import benchmark_worldcat_english as english  # noqa: E402
import benchmark_worldcat_north_america as na  # noqa: E402

ISBN = "9780299284947"
HUL = ("HUL", "Harvard Univ Libr", "US", "MA")
NLI = ("J9U", "National Library of Israel", "IL", None)
BL = ("BLX", "British Libr", "GB", None)
YALE = ("YUS", "Yale Univ Libr", "US", "CT")
TORONTO = ("UTO", "Univ of Toronto", "CA", "ON")
UNAM = ("MXU", "UNAM", "MX", None)
NO_COUNTRY = ("ZZZ", "Some library", None, None)


def eng(code="eng"):
    return [("040", ("  ", [("a", "DLC")] + ([("b", code)] if code else [])))]


def row_for(*raws, isbns=(ISBN,), blocker="", problems=()):
    retrieved = {isbn13(i): ex.Retrieved(i, list(raws), list(problems), blocker, bool(blocker)) for i in isbns}
    plan = RowPlan(list(isbns), False, ";".join(isbns))
    return ex.pool_row(plan, retrieved, {}), retrieved


def north_america(*raws, countries=None, **kw):
    row, retrieved = row_for(*raws, **kw)
    return na.classify_row(row, {"countries": countries, "retrieved": retrieved})


def baseline(*raws, **kw):
    row, retrieved = row_for(*raws, **kw)
    return ex.baseline_row(row, {"retrieved": retrieved})


# --- Option B: 948 $a country ----------------------------------------------

@pytest.mark.parametrize("holdings, value, category", [
    ([HUL], "No", na.UNIQUE),                         # Harvard only
    ([HUL, NLI], "No", na.UNIQUE),                    # + National Library of Israel
    ([HUL, BL], "No", na.UNIQUE),                     # + British Library
    ([HUL, YALE], "Yes", na.ELSEWHERE),               # + Yale
    ([HUL, TORONTO], "Yes", na.ELSEWHERE),            # + University of Toronto
    ([HUL, UNAM], "Yes", na.ELSEWHERE),               # + Mexico
    ([HUL, NLI, YALE], "Yes", na.ELSEWHERE),
    ([HUL, NLI, BL], "No", na.UNIQUE),
    ([HUL, NO_COUNTRY], "Review", na.REVIEW),         # unknown location: never assumed outside
    ([HUL, NO_COUNTRY, YALE], "Yes", na.ELSEWHERE),   # a confirmed NA holder is enough
])
def test_north_america_examples(holdings, value, category):
    result = north_america(worldcat_record("1", [ISBN], holdings))
    assert (result.value, result.category) == (value, category)


@pytest.mark.parametrize("holdings, value", [([YALE], "Yes"), ([BL], "No"), ([NLI, BL], "No")])
def test_north_america_harvard_not_confirmed_is_review(holdings, value):
    result = north_america(worldcat_record("1", [ISBN], holdings))
    assert (result.value, result.category) == (value, na.REVIEW)
    assert result.notes.startswith("Harvard's holding is not confirmed")


@pytest.mark.parametrize("bad", ["xxu", "United States", "U", "", "1A"])
def test_malformed_country_is_unknown_not_outside(bad):
    result = north_america(worldcat_record("1", [ISBN], [HUL, ("ZZZ", "Lib", bad, None)]))
    assert (result.value, result.category) == ("Review", na.REVIEW)
    assert "no usable country" in result.notes


def test_conflicting_countries_for_one_symbol_are_unknown():
    data = (worldcat_record("1", [ISBN], [HUL, ("ZZZ", "Lib", "GB", None)])
            + worldcat_record("2", [ISBN], [("ZZZ", "Lib", "US", "NY")]))
    assert north_america(data).value == "Review"


def test_duplicate_symbols_counted_once_and_lowercase_codes_accepted():
    data = worldcat_record("1", [ISBN], [HUL, YALE, ("yus", "Yale again", "us", "CT"), BL])
    result = north_america(data)
    assert result.value == "Yes" and "Other CA/MX/US libraries (1): YUS (Yale Univ Libr, US-CT)" in result.notes


def test_holdings_pooled_across_records():
    data = worldcat_record("1", [ISBN], [HUL]) + worldcat_record("2", [ISBN], [TORONTO])
    assert north_america(data).category == na.ELSEWHERE


@pytest.mark.parametrize("second", [
    worldcat_record("2", [ISBN], []),                                  # no 948 at all
    worldcat_record("2", [ISBN], [(None, "No symbol", "US", "NY")]),   # unsymboled, in region
    worldcat_record("2", [ISBN], [(None, "No symbol", None, None)]),   # unsymboled, no country
])
def test_incomplete_holdings_block_unique(second):
    result = north_america(worldcat_record("1", [ISBN], [HUL]) + second)
    assert (result.value, result.category) == ("Review", na.REVIEW)


def test_unsymboled_holding_outside_region_does_not_block():
    result = north_america(worldcat_record("1", [ISBN], [HUL, (None, "Somewhere", "DE", None)]))
    assert result.category == na.UNIQUE and "all outside the region" in result.notes


def test_problems_and_blockers_are_review_unless_na_proven(monkeypatch):
    assert north_america(worldcat_record("1", [ISBN], [HUL]),
                         problems=["OCLC reported that the record is too large to send"]).value == "Review"
    assert north_america(worldcat_record("1", [ISBN], [HUL, YALE]),
                         problems=["too large"]).category == na.ELSEWHERE
    blocked = north_america(blocker="WorldCat returned 11 records for this ISBN, too many to verify")
    assert blocked.category == na.REVIEW and "too many" in blocked.notes
    monkeypatch.setattr(wc, "OVERSIZE_BYTES", 100)   # an oversized record: holdings may be cut off
    assert north_america(worldcat_record("1", [ISBN], [HUL])).value == "Review"


def test_no_match_and_related_edition_are_review():
    assert "No OCLC record found" in north_america().notes
    other = north_america(worldcat_record("1", ["9780306406157"], [HUL]))
    assert other.category == na.REVIEW and "020 $a" in other.notes


def test_countries_are_configurable():
    data = worldcat_record("1", [ISBN], [HUL, TORONTO])
    assert north_america(data, countries=("US",)).category == na.UNIQUE
    assert north_america(data, countries=("US", "CA")).category == na.ELSEWHERE


# --- Option A: 040 $b English-cataloged records ------------------------------

def english_row(*raws, strict=False):
    row, retrieved = row_for(*raws)
    return english.classify_row(row, {"strict_040b": strict, "retrieved": retrieved})


def test_english_record_rule_matches_production_on_one_english_record():
    data = worldcat_record("1", [ISBN], [HUL, NLI, YALE], extra=eng())
    a, base = english_row(data), baseline(data)
    assert (a.value, base.value) == ("Yes", "Yes") and a.category == english.SHARED


def test_parallel_french_record_is_left_out_and_flagged():
    """The danger: a Québec library's holding on a French-cataloged parallel
    record is ignored, producing a uniqueness result the baseline does not."""
    data = (worldcat_record("1", [ISBN], [HUL], extra=eng())
            + worldcat_record("2", [ISBN], [("QLA", "Univ Laval", "CA", "QC")], extra=eng("fre")))
    a, base = english_row(data), baseline(data)
    assert (a.value, a.category) == ("No", english.UNIQUE)
    assert base.value == "Yes"
    assert "Left out: OCLC 2 [fre], 1 holders, 1 other libraries: QLA" in a.notes
    assert "WARNING: left-out records list 1 other libraries" in a.notes


def test_missing_040b_is_assumed_english_unless_strict():
    data = worldcat_record("1", [ISBN], [HUL], extra=eng(None))
    assumed = english_row(data)
    assert assumed.category == english.UNIQUE and "assumed English: OCLC 1" in assumed.notes
    strict = english_row(data, strict=True)
    assert strict.category == english.REVIEW and "No English-cataloged record" in strict.notes


def test_english_cataloging_does_not_mean_north_american():
    """NLI catalogs in English: an English record can be held anywhere."""
    data = worldcat_record("1", [ISBN], [HUL, BL], extra=eng())
    assert english_row(data).value == "Yes"                 # BL is "another library"...
    assert north_america(data).category == na.UNIQUE        # ...but not North American


# --- end to end with the fake yaz-client --------------------------------------

@pytest.fixture
def fake_oclc(tmp_path, monkeypatch):
    exe = tmp_path / "yaz-client"
    exe.write_text(FAKE_YAZ.replace("{python}", sys.executable))
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("NLI_YAZ_CLIENT", str(exe))
    monkeypatch.setenv("FAKE_YAZ_LOG", str(tmp_path / "yaz.log"))
    monkeypatch.setattr(wc, "REQUEST_GAP_SECONDS", 0)
    answers = iter(["100999999", "Pa55-word"])
    monkeypatch.setattr(ex.getpass, "getpass", lambda prompt: next(answers))
    unique = tmp_path / "unique.mrc"
    unique.write_bytes(worldcat_record("111", [ISBN], [HUL, BL], extra=eng()))
    shared = tmp_path / "shared.mrc"
    shared.write_bytes(worldcat_record("222", ["9780306406157"], [HUL, YALE], extra=eng()))
    monkeypatch.setenv("FAKE_YAZ_HITS", json.dumps({
        ISBN: [str(unique)], "0299284948": [str(unique)], "9780306406157": [str(shared)]}))
    wb = Workbook()
    ws = wb.active
    ws.append(["Title", "ISBN"])
    ws.append(["Unique", ISBN])
    ws.append(["Shared", "9780306406157"])
    ws.append(["Absent", "9780000000002"])
    ws.append(["None", ""])
    books = tmp_path / "books.xlsx"
    wb.save(books)
    return books, tmp_path


def test_end_to_end_counts_requests_and_reuses_records(fake_oclc, monkeypatch):
    books, tmp = fake_oclc
    records = tmp / "records.json"
    summary = ex.run(na.METHOD, [str(books), "--output-dir", str(tmp / "out"), "--save-records", str(records)],
                     extra_args=na.add_arguments)
    searches = summary["searches"]
    # The production client: each ISBN-13 once, plus the ISBN-10 for the one found nowhere.
    assert searches["Z39.50 search requests"] == 4
    assert searches["Z39.50 record retrievals"] == 2
    assert searches["connections (each = connect + login)"] == 1
    assert searches["distinct records retrieved (by OCLC number)"] == 2
    assert searches["repeat downloads (same record found by more than one search)"] == 0
    assert summary["classification"]["north-america"] == {
        na.UNIQUE: "1 (25.0%)", na.ELSEWHERE: "1 (25.0%)", na.REVIEW: "2 (50.0%)"}
    assert summary["compared with baseline"]["Baseline Yes → No"] == "1 (25.0%)"   # Harvard + BL
    (xlsx,) = (tmp / "out").glob("*.xlsx")
    wb = load_workbook(xlsx)
    ws = wb["Sheet"]
    assert [ws.cell(1, c).value for c in range(1, 8)] == [
        "WorldCat North American Libraries", "WorldCat North America Notes", "Compared with Baseline",
        "Baseline WorldCat NLI Match", "Baseline WorldCat Other Libraries",
        "Baseline WorldCat North American Libraries", "Baseline WorldCat Notes"]
    assert [ws.cell(2, c).value for c in (1, 3, 5)] == ["No", "Baseline Yes → No", "Yes"]
    assert "Benchmark summary" in wb.sheetnames
    everything = xlsx.read_bytes() + records.read_bytes() + b"".join(
        p.read_bytes() for p in (tmp / "out").glob("*.json"))
    assert b"Pa55-word" not in everything and b"100999999" not in everything

    # The other methods can reuse the saved records: no login, no OCLC requests.
    monkeypatch.setattr(ex.getpass, "getpass", lambda prompt: pytest.fail("asked for a login"))
    again = ex.run(english.METHOD, [str(books), "--output-dir", str(tmp / "out2"), "--load-records", str(records)],
                   extra_args=english.add_arguments)
    assert again["searches"]["Z39.50 search requests"] == 0
    assert again["classification"]["english"][english.SHARED] == "2 (50.0%)"
    base = ex.run(ex.BASELINE, [str(books), "--output-dir", str(tmp / "out3"), "--load-records", str(records)])
    ws = load_workbook(next((tmp / "out3").glob("*.xlsx")))["Sheet"]
    assert [ws.cell(1, c).value for c in range(1, 5)] == list(WORLDCAT_HEADERS)   # exactly production
    assert base["classification"]["baseline"][wc.SHARED] == "2 (50.0%)"


def test_rejected_login_stops_before_searching(fake_oclc, monkeypatch):
    books, tmp = fake_oclc
    monkeypatch.setenv("FAKE_YAZ_MODE", "reject")
    with pytest.raises(SystemExit, match="rejected the login"):
        ex.run(na.METHOD, [str(books), "--output-dir", str(tmp / "out")], extra_args=na.add_arguments)
    assert "CMD find" not in (tmp / "yaz.log").read_text()


def test_experiments_never_read_a_stored_login():
    for path in (ROOT / "experiments").glob("*.py"):
        source = path.read_text()
        for stored in ("OCLC_AUTHORIZATION", "OCLC_PASSWORD", "secrets", "getenv(", "os.environ"):
            assert stored not in source, (path.name, stored)
