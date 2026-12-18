"""Collection overlap: which institutions hold the same books as Harvard.

Built only from the WorldCat results the search already produced: every
matching WorldCat record is retrieved with all its holdings (element set FA,
one 948 per institution) and kept on its row (`WorldCatRow.records`). This
module just counts those holdings, so it sends nothing to OCLC.

Definitions
-----------
* Book: the uploaded rows grouped by ISBN. Rows that share an ISBN (an
  ISBN-10 and its ISBN-13 count as the same ISBN) are one book, so a book
  listed twice is counted once. Rows without a valid ISBN cannot be
  searched and are left out.
* Books Shared: the number of books for which the institution reports a
  holding on at least one WorldCat record that lists the book's ISBN.
  Each institution is counted once per book, however many records or 948
  fields list it.
* % of Harvard Books: Books Shared / books (as defined above).
* Institutions are told apart by OCLC symbol (948 $c) only; symbols are
  never merged because their names look alike. Harvard's symbols
  (`worldcat_z3950.HARVARD_SYMBOLS`) are left out; NLI is included.
* A book whose holdings could not be read in full (search failed, too many
  records, no matching record, an unreadable record) still counts the
  holders that were read, so the figures are confirmed overlap and may
  understate the real overlap.
"""
import io
from dataclasses import dataclass, field

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from isbn_utils import isbn13
import worldcat_z3950 as wc

REPORT_SHEET = "Worldwide Institutions"
REPORT_COLUMNS = (  # (header, width): the widths of the earlier overlap test report
    ("Rank", 6), ("Symbol", 9), ("Library", 45), ("Country", 9), ("State/Province", 14),
    ("North America", 13), ("Books Shared", 13), ("% of Harvard Books", 12),
)
TOP = 5


@dataclass
class Institution:
    symbol: str
    name: str = ""
    countries: set = field(default_factory=set)  # every 948 $a seen, as given
    states: set = field(default_factory=set)     # every 948 $b seen
    books: int = 0

    @property
    def country(self):
        """The one usable country code, or '' if missing, malformed or conflicting."""
        if len(self.countries) == 1:
            (value,) = self.countries
            if wc.COUNTRY_CODE.fullmatch(value):
                return value
        return ""

    @property
    def state(self):
        return "/".join(sorted(self.states)) if self.country else ""

    def north_america(self, region=wc.NORTH_AMERICA):
        """'Yes', 'No' or 'Unknown' (never guessed when the country is unknown)."""
        if not self.country:
            return "Unknown"
        return "Yes" if self.country in region else "No"


@dataclass
class Overlap:
    total_books: int        # distinct books with a valid ISBN: the denominator
    incomplete_books: int   # books whose holdings were not all read (counts may be low)
    rows_without_isbn: int  # rows left out: no valid ISBN
    institutions: list      # [Institution], sorted by Books Shared, then symbol

    def share(self, institution):
        return institution.books / self.total_books if self.total_books else 0.0

    def top(self, n=TOP, north_america_only=False, region=wc.NORTH_AMERICA):
        chosen = (i for i in self.institutions
                  if not north_america_only or i.north_america(region) == "Yes")
        return [i for _, i in zip(range(n), chosen)]


def book_groups(plans):
    """Group row numbers into books: rows sharing any ISBN are one book.

    `plans` is {row: RowPlan}. Returns (groups, rows_without_isbn), each
    group a list of rows, in sheet order.
    """
    parent = {}

    def find(key):
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    rows_by_key, without = {}, 0
    for row in sorted(plans):
        keys = [isbn13(i) for i in plans[row].isbns]
        if not keys:
            without += 1
            continue
        for key in keys:
            parent.setdefault(key, key)
            rows_by_key.setdefault(key, []).append(row)
        for key in keys[1:]:
            parent[find(key)] = find(keys[0])
    groups = {}
    for key, rows in rows_by_key.items():
        groups.setdefault(find(key), set()).update(rows)
    return sorted((sorted(g) for g in groups.values()), key=lambda g: g[0]), without


def analyze(plans, row_results, harvard_symbols=wc.HARVARD_SYMBOLS):
    """Count, per institution, the books it shares with the uploaded list."""
    harvard = {s.strip().upper() for s in harvard_symbols}
    groups, without = book_groups(plans)
    institutions, incomplete = {}, 0
    for rows in groups:
        results = [row_results[r] for r in rows if r in row_results]
        if not results or not all(r.holdings_complete for r in results):
            incomplete += 1
        held = set()
        for result in results:
            for record in result.records:
                for holding in record.holdings:
                    if holding.symbol in harvard:
                        continue
                    inst = institutions.get(holding.symbol)
                    if inst is None:
                        inst = institutions[holding.symbol] = Institution(holding.symbol)
                    inst.name = inst.name or holding.name
                    if holding.country:
                        inst.countries.add(holding.country)
                    if holding.state:
                        inst.states.add(holding.state)
                    held.add(holding.symbol)
        for symbol in held:
            institutions[symbol].books += 1
    ranked = sorted(institutions.values(), key=lambda i: (-i.books, i.symbol))
    return Overlap(len(groups), incomplete, without, ranked)


def report_workbook(overlap, region=wc.NORTH_AMERICA):
    """The detailed report: one worksheet listing every overlapping institution.

    Written in openpyxl's streaming (write-only) mode, so even a report with
    thousands of institutions is built quickly and with little memory.
    """
    wb = Workbook(write_only=True)
    ws = wb.create_sheet(REPORT_SHEET)
    for col, (_, width) in enumerate(REPORT_COLUMNS, 1):
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.freeze_panes = "A2"
    last_row = len(overlap.institutions) + 1
    ws.auto_filter.ref = f"A1:{get_column_letter(len(REPORT_COLUMNS))}{last_row}"
    bold = Font(bold=True)

    def cell(value, number_format=None, font=None):
        c = WriteOnlyCell(ws, value)
        if number_format:
            c.number_format = number_format
        if font:
            c.font = font
        return c

    ws.append([cell(header, font=bold) for header, _ in REPORT_COLUMNS])
    for rank, inst in enumerate(overlap.institutions, 1):
        ws.append([rank, cell(inst.symbol, "@"), inst.name or None, inst.country or None, inst.state or None,
                   inst.north_america(region), cell(inst.books, "0"), cell(overlap.share(inst), "0.0%")])
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
