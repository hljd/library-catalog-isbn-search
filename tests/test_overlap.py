"""Collection overlap analysis (overlap.py): counting, rankings and the report."""
import io

import pytest
from openpyxl import Workbook, load_workbook

from conftest import worldcat_record
import overlap
import spreadsheet_processor as sp
import worldcat_z3950 as wc
from isbn_utils import isbn10
from test_worldcat import records

HUL = ("HUL", "Harvard Univ Libr")
YALE = ("YUS", "Yale Univ Libr", "US", "CT")
NYPL = ("NYP", "New York Pub Libr", "US", "NY")
MCGILL = ("LGG", "McGill Univ", "CA", "QC")
COLMEX = ("EL$", "El Colegio de Mexico", "MX", None)
BL = ("BLX", "British Libr", "GB", None)
NLI = ("J9U", "National Library of Israel")   # the fixture gives J9U country IL


def isbn(n):
    """A valid ISBN-13 (978 + n)."""
    body = f"978{n:09d}"
    check = (10 - sum((1 if i % 2 == 0 else 3) * int(d) for i, d in enumerate(body)) % 10) % 10
    return body + str(check)


A, B, C, D, E, F = (isbn(n) for n in range(1, 7))


def run(rows, data, results=None, harvard=wc.HARVARD_SYMBOLS):
    """rows: ISBN cells as typed; data: {isbn13: MARC bytes}; results: ready-made {isbn13: result}."""
    wb = Workbook()
    ws = wb.active
    ws.append(["Title", "ISBN"])
    for i, cell in enumerate(rows):
        ws.append([f"Book {i}", cell])
    plans, keys = sp.plan_rows(ws, sp.data_rows(ws), 2)
    results = dict(results or {})
    for key in keys:
        if key not in results:
            results[key] = wc.classify(key, records(data[key]) if key in data else [], harvard)
    row_results = {row: wc.combine_row(plan, results, harvard) for row, plan in plans.items()}
    return overlap.analyze(plans, row_results, harvard), row_results


def books(result):
    return {i.symbol: i.books for i in result.institutions}


def test_one_institution_holding_several_books():                       # 1
    result, _ = run([A, B, C], {k: worldcat_record(k[-3:], [k], [HUL, YALE]) for k in (A, B, C)})
    assert result.total_books == 3 and books(result) == {"YUS": 3}
    assert result.share(result.institutions[0]) == 1.0


def test_several_institutions_holding_the_same_book():                  # 2
    result, _ = run([A], {A: worldcat_record("1", [A], [HUL, YALE, NYPL, BL])})
    assert books(result) == {"YUS": 1, "NYP": 1, "BLX": 1}


def test_a_symbol_repeated_in_a_record_or_across_records_counts_once():  # 3
    data = (worldcat_record("1", [A], [HUL, YALE, ("YUS", "Yale again", "US", "CT")])
            + worldcat_record("2", [A], [YALE]))                        # a second record of the same book
    result, _ = run([A], {A: data})
    assert books(result) == {"YUS": 1}
    assert result.institutions[0].name == "Yale Univ Libr"              # first name seen


def test_duplicate_isbns_in_the_list_count_as_one_book():               # 4
    data = {A: worldcat_record("1", [A], [HUL, YALE]), B: worldcat_record("2", [B], [HUL, YALE])}
    # A twice, A as an ISBN-10, and a cell listing A and B: all one book. Plus a row without an ISBN.
    result, _ = run([A, A, isbn10(A), f"{A}; {B}", "", "not an isbn"], data)
    assert result.total_books == 1 and result.rows_without_isbn == 2
    assert books(result) == {"YUS": 1}
    groups, _ = overlap.book_groups(sp.plan_rows(*_sheet_and_col([A, B, f"{A}; {B}", C]))[0])
    assert [len(g) for g in groups] == [3, 1]                            # the shared cell links A and B


def _sheet_and_col(cells):
    wb = Workbook()
    ws = wb.active
    ws.append(["ISBN"])
    for cell in cells:
        ws.append([cell])
    return ws, sp.data_rows(ws), 1


def test_an_institution_can_be_in_both_rankings():                      # 5
    result, _ = run([A, B], {A: worldcat_record("1", [A], [HUL, YALE, BL]),
                             B: worldcat_record("2", [B], [HUL, YALE])})
    assert result.top(north_america_only=True)[0].symbol == "YUS"
    assert [i.symbol for i in result.top()] == ["YUS", "BLX"]


def test_nli_is_ranked_worldwide_but_not_in_north_america():            # 6
    result, rows = run([A], {A: worldcat_record("1", [A], [HUL, NLI])})
    assert books(result) == {"J9U": 1}
    assert result.institutions[0].country == "IL" and result.institutions[0].north_america() == "No"
    assert result.top(north_america_only=True) == []
    assert next(iter(rows.values())).status == wc.UNIQUE                # uniqueness still ignores NLI


def test_all_harvard_symbols_are_left_out():                            # 7
    harvard = [HUL, ("HVL", "Harvard Law"), ("DDO", "Dumbarton Oaks", "US", "DC"), ("HTV", "Berenson", "IT", None)]
    result, _ = run([A], {A: worldcat_record("1", [A], harvard + [YALE])})
    assert books(result) == {"YUS": 1}


def test_missing_or_conflicting_names_and_countries():                  # 8
    data = {A: worldcat_record("1", [A], [HUL, ("NON", "", None, None), ("TWO", "Two", "TR", None)]),
            B: worldcat_record("2", [B], [HUL, ("TWO", "Two", "US", "NY")])}
    result, _ = run([A, B], data)
    by = {i.symbol: i for i in result.institutions}
    assert by["NON"].name == "" and by["NON"].country == "" and by["NON"].north_america() == "Unknown"
    assert by["TWO"].country == "" and by["TWO"].north_america() == "Unknown"   # conflicting: not guessed
    assert result.top(north_america_only=True) == []
    ws = load_workbook(io.BytesIO(overlap.report_workbook(result))).active
    rows = {ws.cell(r, 2).value: [ws.cell(r, c).value for c in range(3, 7)] for r in range(2, ws.max_row + 1)}
    assert rows["NON"] == [None, None, None, "Unknown"]


def test_ambiguous_and_incomplete_books():                              # 9
    data = {
        # B: the readable record's holders count; a holder without a symbol leaves the book incomplete.
        B: worldcat_record("2", [B], [HUL, YALE, None]),
        # C: a returned record that does not list the ISBN (possibly another edition): ignored.
        C: worldcat_record("3", [isbn(99)], [HUL, BL]),
    }
    too_many = wc.blocked("WorldCat returned 12 records for this ISBN, too many to verify automatically")
    failed = wc.blocked("Connection timeout", failed=True)
    result, rows = run([A, B, C, D], data, results={A: too_many, D: failed})
    assert result.total_books == 4 and result.incomplete_books == 4
    assert books(result) == {"YUS": 1}
    complete, _ = run([E], {E: worldcat_record("5", [E], [HUL, YALE])})
    assert complete.incomplete_books == 0
    nothing, _ = run([F], {})                                           # no record found
    assert nothing.total_books == 1 and nothing.incomplete_books == 1 and nothing.institutions == []


def test_fewer_than_five_institutions():                                # 10
    result, _ = run([A], {A: worldcat_record("1", [A], [HUL, YALE, MCGILL, BL])})
    assert len(result.top()) == 3 and len(result.top(north_america_only=True)) == 2
    empty, _ = run([A], {A: worldcat_record("1", [A], [HUL])})
    assert empty.institutions == [] and empty.top() == []


def _report(result):
    wb = load_workbook(io.BytesIO(overlap.report_workbook(result)))
    return wb, wb.active


def test_report_agrees_with_the_rankings():                             # 11
    holders = [YALE, NYPL, MCGILL, COLMEX, BL, NLI, ("ZZA", "Zeta", "US", "MA")]
    data = {k: worldcat_record(str(n), [k], [HUL] + holders[:n + 3]) for n, k in enumerate((A, B, C, D, E))}
    result, _ = run([A, B, C, D, E], data)
    _, ws = _report(result)
    rows = [[c.value for c in r] for r in ws.iter_rows(min_row=2)]
    assert len(rows) == len(result.institutions) == 7
    assert [r[1] for r in rows[:5]] == [i.symbol for i in result.top()]
    na_rows = [r for r in rows if r[5] == "Yes"]                        # the report's North America filter
    assert [r[1] for r in na_rows[:5]] == [i.symbol for i in result.top(north_america_only=True)]
    assert [r[0] for r in rows] == list(range(1, 8))                    # rank
    for r, inst in zip(rows, result.institutions):
        assert (r[6], r[7]) == (inst.books, pytest.approx(inst.books / 5))
    assert [r[1] for r in rows] == ["LGG", "NYP", "YUS", "EL$", "BLX", "J9U", "ZZA"]   # ties: by symbol


@pytest.mark.parametrize("country, expected", [
    ("US", "Yes"), ("CA", "Yes"), ("MX", "Yes"), ("GB", "No"), ("GU", "No"), ("IL", "No"),
    (None, "Unknown"), ("U S", "Unknown"),
])
def test_north_america_column(country, expected):                       # 12
    result, _ = run([A], {A: worldcat_record("1", [A], [HUL, ("XXX", "X", country, None)])})
    _, ws = _report(result)
    assert ws.cell(2, 6).value == expected


def test_report_has_one_sheet_and_the_eight_columns():                  # 13
    result, _ = run([A, B], {A: worldcat_record("1", [A], [HUL, YALE, ("0123", "Numeric symbol", "US", "MA")]),
                             B: worldcat_record("2", [B], [HUL, YALE])})
    wb, ws = _report(result)
    assert wb.sheetnames == ["Worldwide Institutions"]
    assert [c.value for c in ws[1]] == ["Rank", "Symbol", "Library", "Country", "State/Province",
                                        "North America", "Books Shared", "% of Harvard Books"]
    assert all(c.font.b for c in ws[1])
    assert ws.freeze_panes == "A2" and ws.auto_filter.ref == "A1:H3"
    assert [ws.cell(2, c).value for c in range(1, 9)] == [1, "YUS", "Yale Univ Libr", "US", "CT", "Yes", 2, 1.0]
    assert ws.cell(3, 2).value == "0123" and ws.cell(3, 2).data_type == "s"   # symbols stay text
    assert ws.cell(2, 8).number_format == "0.0%"
    empty_wb, empty = _report(run([A], {A: worldcat_record("1", [A], [HUL])})[0])
    assert empty_wb.sheetnames == ["Worldwide Institutions"] and empty.max_row == 1


def test_overlap_uses_only_the_results_given():                         # 14 (see also test_app)
    """analyze() and report_workbook() take results, not a client: nothing can reach OCLC."""
    import inspect
    source = inspect.getsource(overlap)
    for name in ("WorldCatClient", "WorldCatSession", "search_isbn", "yaz", "socket", "requests"):
        assert name not in source
