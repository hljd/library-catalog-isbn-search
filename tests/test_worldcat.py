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


def records(data):
    found, problem = wc.records_from_bytes(data)
    assert not problem
    return found


def classify(data, symbols=HARVARD, isbn=ISBN):
    return wc.classify(isbn, records(data), symbols)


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
    assert result.status == wc.HARVARD_ONLY and result.holding_count == 1 and result.harvard == ["HUL"]


def test_harvard_only_with_duplicate_harvard_948():
    result = classify(worldcat_record("1", [ISBN], [HUL, ("HUL", "Harvard again")]))
    assert result.status == wc.HARVARD_ONLY and result.holding_count == 1


def test_shared_holdings():
    result = classify(worldcat_record("1", [ISBN], [YALE, HUL, NYPL]))
    assert result.status == wc.SHARED and result.holding_count == 3
    assert result.harvard == ["HUL"] and result.others == ["YUS", "NYP"]


def test_no_harvard_symbol_is_review():
    result = classify(worldcat_record("1", [ISBN], [YALE]))
    assert result.status == wc.REVIEW and "No recognized Harvard symbol (HUL)" in result.reason


def test_configured_harvard_symbols_all_count_as_harvard():
    data = worldcat_record("1", [ISBN], [HUL, ("HLS", "Harvard Law")])
    assert classify(data).status == wc.SHARED   # with only HUL configured, HLS counts as outside
    result = classify(data, symbols=("HUL", "HLS"))
    assert result.status == wc.HARVARD_ONLY and result.holding_count == 2
    assert result.harvard == ["HUL", "HLS"]
    assert classify(worldcat_record("1", [ISBN], [("HLS", "Law")]), symbols=("HUL", "HLS")).status == wc.HARVARD_ONLY


def test_no_948_is_review_not_unique():
    result = classify(worldcat_record("1", [ISBN], []))
    assert result.status == wc.REVIEW and result.holding_count is None
    assert "not treated as zero" in result.reason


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
    assert result.status == wc.HARVARD_ONLY and result.holding_count == 1


def test_several_records_without_harvard_are_review():
    data = worldcat_record("1", [ISBN], [YALE]) + worldcat_record("2", [ISBN], [NYPL, YALE])
    result = classify(data)
    assert result.status == wc.REVIEW and result.others == ["YUS", "NYP"]


@pytest.mark.parametrize("second", [
    worldcat_record("2", [ISBN], []),             # no 948 at all
    worldcat_record("2", [ISBN], [None]),         # a 948 with no symbol: could be anyone
])
def test_unreadable_second_record_blocks_harvard_only(second):
    assert classify(worldcat_record("1", [ISBN], [HUL]) + second).status == wc.REVIEW


def test_unreadable_second_record_does_not_undo_shared():
    data = worldcat_record("1", [ISBN], [HUL, YALE]) + worldcat_record("2", [ISBN], [])
    result = classify(data)
    assert result.status == wc.SHARED and result.holding_count is None


def test_record_not_listing_isbn_in_020a_needs_review():
    data = worldcat_record("1", ["9780306406157"], [HUL], extra=[("776", ("08", [("z", ISBN)]))])
    result = classify(data)
    assert result.status == wc.REVIEW and "020 $a" in result.reason and not result.records


def test_only_matching_record_is_used():
    """A returned record that does not list our ISBN is ignored if another does."""
    data = worldcat_record("1", [ISBN], [HUL]) + worldcat_record("2", ["9780306406157"], [YALE])
    assert classify(data).status == wc.HARVARD_ONLY


def test_no_records_and_unretrievable_records_are_review():
    result = wc.classify(ISBN, [], HARVARD)
    assert result.status == wc.REVIEW and result.reason == "No WorldCat record found for this ISBN"
    result = wc.classify(ISBN, records(worldcat_record("1", [ISBN], [HUL])), HARVARD,
                         problems=["OCLC reported that the record is too large to send"])
    assert result.status == wc.REVIEW and "too large" in result.reason
    shared = wc.classify(ISBN, records(worldcat_record("1", [ISBN], [HUL, YALE])), HARVARD,
                         problems=["OCLC reported that the record is too large to send"])
    assert shared.status == wc.SHARED   # proof of sharing stands


# --- configuration and credentials -------------------------------------------

def test_login_checks_format_without_echoing():
    config = wc.login(" 100123456 ", "s3cret")
    assert (config.authorization, config.password, config.harvard_symbols) == ("100123456", "s3cret", ("HUL",))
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
    assert first.status == wc.HARVARD_ONLY and [r.oclc_number for r in first.records] == ["111"]
    assert second.status == wc.SHARED and second.others == ["YUS"]
    assert third.status == wc.REVIEW and not third.failed and "No WorldCat record" in third.reason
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


def test_both_isbn_forms_searched_and_deduplicated():
    record = worldcat_record("1", [ISBN], [HUL])
    session = ScriptedSession({ISBN: 1, "0299284948": 1}, [record])
    result = scripted(session).search_isbn(ISBN)
    assert session.searched == [ISBN, "0299284948"]
    assert result.status == wc.HARVARD_ONLY                 # same OCLC number counted once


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
    assert row.status == wc.SHARED
    assert row.url == "https://search.worldcat.org/title/111"
    assert row.notes.splitlines() == ["Origins (OCLC 111)", "Holding libraries: 2",
                                      "Harvard holding verified (HUL)",
                                      "Also held by 1: YUS (Yale Univ Libr)"]


def test_row_notes_keep_every_matching_record():
    data = (worldcat_record("1", [ISBN], [YALE], title="Dup")
            + worldcat_record("2", [ISBN], [HUL], title="Print"))
    row = wc.combine_row(RowPlan([ISBN], False, ISBN), {ISBN: _result(data)}, HARVARD)
    assert row.status == wc.SHARED
    assert row.url == "https://search.worldcat.org/title/2"   # the record Harvard is on
    assert row.notes.splitlines() == [
        "2 WorldCat records list this ISBN:",
        "OCLC 1: Dup (1 holding library; Harvard: no)",
        "OCLC 2: Print (1 holding library; Harvard: yes)",
        "Holding libraries: 2 (all records combined)",
        "Harvard holding verified (HUL)",
        "Also held by 1: YUS (Yale Univ Libr)",
    ]


def test_review_notes_lead_with_the_reason():
    row = wc.combine_row(RowPlan([ISBN], False, ISBN),
                         {ISBN: _result(worldcat_record("1", [ISBN], [YALE], title="T"))}, HARVARD)
    assert row.status == wc.REVIEW
    assert row.notes.splitlines()[:2] == ["No recognized Harvard symbol (HUL) among the 1 holding institution(s)",
                                          "T (OCLC 1)"]


def test_row_with_two_isbns_is_pooled():
    other = "9780306406157"
    plan = RowPlan([ISBN, other], False, "x")
    unique = _result(worldcat_record("1", [ISBN, other], [HUL]))
    assert wc.combine_row(plan, {ISBN: unique, other: unique}, HARVARD).status == wc.HARVARD_ONLY
    elsewhere = wc.classify(other, records(worldcat_record("2", [other], [YALE])), HARVARD)
    assert wc.combine_row(plan, {ISBN: unique, other: elsewhere}, HARVARD).status == wc.SHARED
    failed = wc.blocked("Connection timeout", failed=True)
    partial = wc.combine_row(plan, {ISBN: unique, other: failed}, HARVARD)
    assert partial.status == wc.REVIEW and f"ISBN {other}: Connection timeout" in partial.notes
    nothing = wc.classify(other, [], HARVARD)
    assert wc.combine_row(plan, {ISBN: unique, other: nothing}, HARVARD).status == wc.HARVARD_ONLY
    none = wc.combine_row(plan, {ISBN: nothing, other: nothing}, HARVARD)
    assert none.status == wc.REVIEW and none.notes == "No WorldCat record found for these ISBNs"


def test_missing_and_invalid_isbns():
    assert wc.combine_row(RowPlan([], False, None), {}, HARVARD).notes == "Missing ISBN"
    assert wc.combine_row(RowPlan([], True, "123"), {}, HARVARD).status == wc.REVIEW


def test_summary_uses_explicit_denominator():
    counts = {wc.HARVARD_ONLY: 2, wc.SHARED: 3, wc.REVIEW: 5}
    assert wc.summary_rows(counts, 10) == [("Harvard only", 2, 0.2), ("Shared holdings", 3, 0.3),
                                           ("Manual review", 5, 0.5)]
    assert wc.summary_rows({}, 0)[0] == ("Harvard only", 0, 0.0)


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
    assert [ws.cell(1, c).value for c in range(1, 7)] == [
        "NLI Match", "NLI Notes", "WorldCat Status", "WorldCat Notes", "Title", "ISBN"]
    assert [ws.cell(2, c).value for c in (1, 3, 5, 6)] == [YES, wc.HARVARD_ONLY, "Unique", ISBN]
    assert "Holding libraries: 1" in ws.cell(2, 4).value
    assert [ws.cell(3, c).value for c in (1, 2, 3, 4)] == [NO, None, wc.REVIEW,
                                                          "No WorldCat record found for this ISBN"]
    assert ws.cell(2, 4).hyperlink.target == "https://search.worldcat.org/title/111"
    assert ws.cell(2, 2).hyperlink.target.endswith("NNL_ALEPH990001/NLI")
    # Each catalog colors only its own columns; the input columns keep no fill.
    assert ws.cell(3, 1).fill.fgColor.rgb.endswith("F7D9D9")        # NLI No: red
    assert ws.cell(3, 3).fill.fgColor.rgb.endswith("FFF0BD")        # WorldCat review: yellow
    assert ws.cell(2, 3).fill.fgColor.rgb.endswith("DDF1D8")        # Harvard only: green
    assert ws.cell(2, 5).fill.fill_type is None
    assert nli_counts == {YES: 1, NO: 1} and wc_counts == {wc.HARVARD_ONLY: 1, wc.REVIEW: 1}


def test_worldcat_only_export_colors_only_new_columns():
    wb = _sheet()
    sheet = wb["Books"]
    rows = data_rows(sheet)
    wcat = {ISBN: _result(worldcat_record("111", [ISBN], [HUL, YALE])),
            "9780000000002": wc.blocked("Connection timeout", failed=True)}
    wc_rows, _ = process_worldcat_sheet(sheet, rows, 2, wcat.__getitem__, HARVARD)
    output, _ = render_groups(wb, "Books", [worldcat_group(wc_rows)])
    ws = load_workbook(io.BytesIO(output))["Books"]
    assert ws.max_column == 4 and ws.cell(1, 3).value == "Title"
    assert ws.cell(2, 1).fill.fgColor.rgb.endswith("F7D9D9")        # shared: red
    assert ws.cell(3, 2).fill.fgColor.rgb.endswith("FFF0BD")        # review: yellow
    assert all(ws.cell(r, c).fill.fill_type is None for r in (2, 3) for c in (3, 4))
    assert ws.cell(3, 2).value.startswith("Connection timeout")
