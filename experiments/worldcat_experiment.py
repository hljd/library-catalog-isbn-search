"""Shared harness for the WorldCat scope experiments (not used by the app).

The experiments compare three ways of reading the SAME WorldCat records:

* baseline       -- the production rule (`worldcat_z3950.combine_row`)
* english        -- Option A: only English-cataloged records (040 $b)
* north-america  -- Option B: holding institutions filtered by country (948 $a)

Retrieval is identical for all three: the production `WorldCatClient`
(same login, searches, element set FA, pacing, retries and record limits).
Only the local reading of the records differs. This module therefore:

1. reads the spreadsheet and ISBN column exactly as the app does;
2. retrieves each unique ISBN once, keeping each record's raw MARC bytes
   and counting/timing every Z39.50 request;
3. lets a method classify each row from those raw records, timing the
   local work (MARC parsing + classification) separately from the network;
4. writes an Excel copy with the method's columns (plus the baseline's, for
   comparison), a "Benchmark summary" sheet, and a JSON summary.

The OCLC login is typed in at a masked prompt for each run and is never
read from files or the environment, never stored and never printed --
the same policy as the app. `--save-records` / `--load-records` keep the
retrieved MARC (bibliographic and holdings data only, never the login) so
another method can be run on identical data without querying OCLC again.
"""
import argparse
import base64
import getpass
import io
import json
import re
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from openpyxl import load_workbook  # noqa: E402

import worldcat_z3950 as wc  # noqa: E402
from isbn_utils import equivalent, isbn13  # noqa: E402
from nli_client import SearchError, find_yaz_client, parse_marc  # noqa: E402
from spreadsheet_processor import (  # noqa: E402
    CATEGORY_FILLS, FILLS, ColumnGroup, column_options, data_rows, plan_rows, read_input,
    render_groups, run_searches, worldcat_group,
)

OUTPUT_DIR = Path(__file__).resolve().parent / "output"
RECORDS_FILE_VERSION = 1


# --------------------------------------------------------------------------
# Retrieval (production client, instrumented)
# --------------------------------------------------------------------------

@dataclass
class Retrieved:
    """What WorldCat returned for one ISBN (the input to every method)."""
    isbn: str
    raw: list = field(default_factory=list)       # raw MARC bytes, one record each
    problems: list = field(default_factory=list)  # hits that could not be retrieved/read
    blocker: str = ""                             # the search was not completed
    failed: bool = False                          # the search failed (connection etc.)

    def to_json(self):
        return {"isbn": self.isbn, "raw": [base64.b64encode(r).decode("ascii") for r in self.raw],
                "problems": self.problems, "blocker": self.blocker, "failed": self.failed}

    @classmethod
    def from_json(cls, data):
        return cls(data["isbn"], [base64.b64decode(r) for r in data["raw"]], list(data["problems"]),
                   data["blocker"], data["failed"])


@dataclass
class Metrics:
    searches: int = 0             # Z39.50 searchRequests ("find")
    retrievals: int = 0           # Z39.50 presentRequests ("show N", one record each)
    connections: int = 0          # yaz-client sessions opened (connect + login)
    connect_seconds: float = 0.0
    search_seconds: float = 0.0
    retrieval_seconds: float = 0.0
    waiting_seconds: float = 0.0  # deliberate pauses: 1 s pacing + retry back-off
    retry_messages: list = field(default_factory=list)

    @property
    def network_seconds(self):
        return self.connect_seconds + self.search_seconds + self.retrieval_seconds


class InstrumentedSession(wc.WorldCatSession):
    """The production read-only session, with request counts and timings."""

    def __init__(self, executable, config, metrics, captured):
        super().__init__(executable, config)
        self.metrics, self.captured = metrics, captured

    def open(self):
        started = time.perf_counter()
        try:
            return super().open()
        finally:
            self.metrics.connections += 1
            self.metrics.connect_seconds += time.perf_counter() - started

    def search(self, isbn):
        started = time.perf_counter()
        try:
            return super().search(isbn)
        finally:
            self.metrics.searches += 1
            self.metrics.search_seconds += time.perf_counter() - started

    def fetch_record(self, position):
        started = time.perf_counter()
        try:
            data, problem = super().fetch_record(position)
        finally:
            self.metrics.retrievals += 1
            self.metrics.retrieval_seconds += time.perf_counter() - started
        if data and not problem:
            self.captured.append(data)
        return data, problem


def make_client(config, executable, metrics):
    captured = []

    def pause(seconds):
        metrics.waiting_seconds += seconds
        time.sleep(seconds)

    client = wc.WorldCatClient(
        config, executable, sleep=pause,
        session_factory=lambda exe: InstrumentedSession(exe, config, metrics, captured),
        status_callback=lambda message: (metrics.retry_messages.append(message),
                                         print(f"  {message}", file=sys.stderr)))
    return client, captured


def retrieve(client, captured, isbn):
    """Search one ISBN with the production client; keep the raw records."""
    captured.clear()
    result = client.search_isbn(isbn)  # never raises SearchError
    raw = list(captured)
    if result.blocker:
        raw = []  # the production rule ignores records of an incomplete search
    return Retrieved(isbn, raw, list(result.problems), result.blocker, result.failed)


def not_searched(reason):
    return Retrieved("", blocker=reason, failed=True)


# --------------------------------------------------------------------------
# Parsing shared by the methods
# --------------------------------------------------------------------------

@dataclass
class Parsed:
    marc: object                  # nli_client.MarcRecord
    record: object                # worldcat_z3950.WorldCatRecord


def parse_raw(raw):
    """Raw bytes -> [Parsed], plus a problem string ('' if fine)."""
    try:
        marcs = parse_marc(raw, decode=wc.decode_marc)
    except (ValueError, IndexError) as exc:
        if len(raw) >= wc.OVERSIZE_BYTES:
            return [], "the record was too large to read reliably"
        return [], f"the MARC record could not be read ({str(exc).rstrip('.')})"
    if not marcs:
        return [], "no MARC data was received"
    # One parse; the same per-record summary as production (records_from_bytes).
    return [Parsed(m, wc.summarize_record(m, int(m.leader[:5]))) for m in marcs], ""


@dataclass
class RowInput:
    """Everything one spreadsheet row's ISBN cell retrieved, pooled."""
    plan: object
    matching: list   # [Parsed] records listing one of the cell's ISBNs in 020 $a
    unmatched: list  # [Parsed] other records returned
    problems: list
    blockers: list
    isbn_count: int


def pool_row(plan, retrieved, parse_cache):
    """Pool a row's ISBNs the way production does (dedupe by OCLC number)."""
    labelled = len(plan.isbns) > 1
    records, problems, blockers = {}, [], []
    for isbn in plan.isbns:
        got = retrieved[isbn13(isbn)]
        if got.blocker:
            blockers.append(f"ISBN {isbn}: {got.blocker}" if labelled else got.blocker)
        problems += got.problems
        for raw in got.raw:
            if raw not in parse_cache:
                parse_cache[raw] = parse_raw(raw)
            parsed, problem = parse_cache[raw]
            if problem:
                problems.append(problem)
            for item in parsed:
                records.setdefault(item.record.oclc_number or id(item), item)
    matching = [p for p in records.values()
                if any(equivalent(i, x) for i in plan.isbns for x in p.record.isbns)]
    unmatched = [p for p in records.values() if p not in matching]
    return RowInput(plan, matching, unmatched, list(dict.fromkeys(problems)), blockers, len(plan.isbns))


# --------------------------------------------------------------------------
# Methods
# --------------------------------------------------------------------------

@dataclass
class MethodRow:
    value: str            # Yes / No / Review
    category: str         # unique / held elsewhere / review (method-specific labels)
    notes: str
    url: str | None = None
    comparison: str = ""  # vs baseline

    @property
    def status(self):     # what the export counts and colors by
        return self.category


@dataclass
class Method:
    key: str                      # "baseline", "english", "north-america"
    headers: tuple                # (value column, notes column)
    categories: tuple             # (unique, held elsewhere, review) labels
    classify_row: object          # (RowInput, options) -> MethodRow
    stats: object = None          # (rows: {row: MethodRow}, pooled: {row: RowInput}) -> dict


def baseline_row(row_input, options):
    """The production rule, run on the same records (exact production code)."""
    plan = row_input.plan
    if not plan.isbns:
        r = wc.combine_row(plan, {}, wc.HARVARD_SYMBOLS, wc.NLI_SYMBOLS)
        row = MethodRow(r.other_libraries, r.status, r.notes, r.url)
        row.production = r
        return row
    retrieved = options["retrieved"]
    results = {}
    for isbn in plan.isbns:
        got = retrieved[isbn13(isbn)]
        if got.blocker:
            results[isbn13(isbn)] = wc.blocked(got.blocker, failed=got.failed)
            continue
        records, problems = [], list(got.problems)
        for raw in got.raw:
            found, problem = wc.records_from_bytes(raw)
            records += found
            if problem:
                problems.append(problem)
        unique = {}
        for record in records:
            unique.setdefault(record.oclc_number or f"?{len(unique)}", record)
        results[isbn13(isbn)] = wc.classify(isbn, list(unique.values()), wc.HARVARD_SYMBOLS,
                                            problems, wc.NLI_SYMBOLS)
    r = wc.combine_row(plan, results, wc.HARVARD_SYMBOLS, wc.NLI_SYMBOLS)
    row = MethodRow(r.other_libraries, r.status, r.notes, r.url)
    row.production = r  # kept for the baseline columns
    return row


BASELINE = Method("baseline", ("WorldCat Other Libraries", "WorldCat Notes"),
                  (wc.UNIQUE, wc.SHARED, wc.REVIEW), baseline_row)


def harvard_url(parsed_records, harvard_symbols):
    harvard = {s.upper() for s in harvard_symbols}
    best = next((p.record for p in parsed_records if harvard & set(p.record.symbols)),
                parsed_records[0].record if parsed_records else None)
    return best.url if best is not None and best.oclc_number else None


def missing_isbn_row(plan):
    missing = plan.raw is None or str(plan.raw).strip() == ""
    return "Missing ISBN" if missing else "Invalid ISBN (format, length, or check digit)"


# --------------------------------------------------------------------------
# Spreadsheet input
# --------------------------------------------------------------------------

def open_input(path, sheet_name=None, header_row=None, isbn_column=None):
    path = Path(path)
    workbook = read_input(path.name, path.read_bytes())
    sheet = workbook[sheet_name] if sheet_name else workbook[workbook.sheetnames[0]]
    if header_row is None:  # as the app: the first of rows 1-5 that mentions "ISBN"
        header_row = next((r for r in range(1, min(5, max(sheet.max_row, 1)) + 1)
                           if any("isbn" in str(c.value or "").lower() for c in sheet[r])), 1)
    options = column_options(sheet, header_row)
    if isbn_column is None:
        label = next((label for label in options if "isbn" in label.lower()), None)
        if label is None:
            raise SystemExit("No column header mentions ISBN; pass --isbn-column (e.g. F).")
        col = options[label]
    elif re.fullmatch(r"[A-Za-z]{1,3}", isbn_column):
        from openpyxl.utils import column_index_from_string
        col = column_index_from_string(isbn_column.upper())
    else:
        col = next((c for label, c in options.items() if label.split(" — ", 1)[-1] == isbn_column), None)
        if col is None:
            raise SystemExit(f"No column is headed {isbn_column!r}.")
    return workbook, sheet, header_row, col


# --------------------------------------------------------------------------
# Running a method
# --------------------------------------------------------------------------

def parse_args(method_name, argv=None):
    parser = argparse.ArgumentParser(description=f"WorldCat experiment: {method_name}.")
    parser.add_argument("input", help="Excel (.xlsx) or CSV file with an ISBN column")
    parser.add_argument("--sheet", help="worksheet name (default: the first)")
    parser.add_argument("--header-row", type=int, help="row with column names (default: as the app)")
    parser.add_argument("--isbn-column", help="column letter (e.g. F) or header text (default: as the app)")
    parser.add_argument("--limit", type=int, help="process only the first N book rows")
    parser.add_argument("--output-dir", default=str(OUTPUT_DIR), help="where results are written")
    parser.add_argument("--no-baseline", action="store_true",
                        help="do not add the production (baseline) columns for comparison")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--save-records", metavar="FILE",
                       help="also save the retrieved MARC records, so other methods can reuse them")
    group.add_argument("--load-records", metavar="FILE",
                       help="classify records saved by an earlier run instead of searching OCLC")
    return parser


def ask_login():
    """Masked prompts, like the app's login window. Never echoed or stored."""
    print("OCLC login (typing is hidden; nothing is saved).", file=sys.stderr)
    authorization = getpass.getpass("OCLC authorization: ")
    password = getpass.getpass("Password: ")
    try:
        return wc.login(authorization, password)
    finally:
        del authorization, password


def run(method, argv=None, extra_args=None):
    """Command-line entry point shared by the experiment scripts."""
    parser = parse_args(method.key, argv)
    if extra_args:
        extra_args(parser)
    args = parser.parse_args(argv)
    options = vars(args)
    started = time.perf_counter()
    workbook, sheet, header_row, isbn_col = open_input(args.input, args.sheet, args.header_row, args.isbn_column)
    rows = data_rows(sheet, header_row)
    if args.limit:
        rows = rows[:args.limit]
    plans, keys = plan_rows(sheet, rows, isbn_col)
    print(f"{len(plans)} book rows, {len(keys)} unique ISBNs (column {isbn_col}, header row {header_row}).",
          file=sys.stderr)

    metrics = Metrics()
    stopped = None
    login_seconds = 0.0  # time spent typing the login: not part of any measurement
    search_started = time.perf_counter()
    if args.load_records:
        saved = json.loads(Path(args.load_records).read_text())
        if saved.get("version") != RECORDS_FILE_VERSION:
            raise SystemExit("Unsupported records file.")
        retrieved = {k: Retrieved.from_json(v) for k, v in saved["isbns"].items()}
        missing = [k for k in keys if k not in retrieved]
        if missing:
            raise SystemExit(f"{len(missing)} ISBNs are not in the records file; search them first.")
        source = f"records file {args.load_records} (no OCLC requests)"
    else:
        typing = time.perf_counter()
        config = ask_login()
        login_seconds = time.perf_counter() - typing
        client, captured = make_client(config, find_yaz_client(), metrics)
        del config
        with client:
            try:
                client.connect()
            except wc.AuthenticationError:
                raise SystemExit("OCLC rejected the login. Nothing was searched.") from None
            except SearchError as exc:
                raise SystemExit(f"Could not connect to WorldCat: {exc}") from None

            def progress(done, total, cached):
                print(f"\r  searched {done}/{total} ISBNs", end="", file=sys.stderr, flush=True)

            retrieved, stopped = run_searches(
                keys, lambda isbn: retrieve(client, captured, isbn), progress=progress,
                catalog="WorldCat", unsearched=not_searched)
        print(file=sys.stderr)
        source = "OCLC WorldCat (live)"
    search_elapsed = time.perf_counter() - search_started - login_seconds
    options["retrieved"] = retrieved

    methods = [method] + ([] if args.no_baseline or method is BASELINE else [BASELINE])
    results, local_seconds, pooled = {}, {}, {}
    for m in methods:
        t0 = time.perf_counter()
        parse_cache = {}  # each method parses the raw MARC itself, so its time includes parsing
        rows_out = {}
        for row, plan in plans.items():
            row_input = (pool_row(plan, retrieved, parse_cache) if m is not BASELINE
                         else RowInput(plan, [], [], [], [], len(plan.isbns)))  # baseline reads raw itself
            if m is method:
                pooled[row] = row_input
            rows_out[row] = m.classify_row(row_input, options)
        local_seconds[m.key] = time.perf_counter() - t0
        results[m.key] = rows_out
    if method is not BASELINE and BASELINE in methods:
        for row, r in results[method.key].items():
            base = results["baseline"][row].value
            r.comparison = "Same" if base == r.value else f"Baseline {base} → {r.value}"

    t0 = time.perf_counter()
    output = write_output(workbook, sheet.title, header_row, method, results, methods)
    export_seconds = time.perf_counter() - t0
    elapsed = time.perf_counter() - started - login_seconds

    summary = build_summary(method, methods, results, pooled, plans, keys, retrieved, metrics, stopped,
                            source, search_elapsed, local_seconds, export_seconds, elapsed, options)
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    stem = f"{Path(args.input).stem}_{method.key}_{stamp}"
    xlsx = out_dir / f"{stem}.xlsx"
    xlsx.write_bytes(add_summary_sheet(output, summary))
    (out_dir / f"{stem}_summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    if args.save_records:
        Path(args.save_records).parent.mkdir(parents=True, exist_ok=True)
        Path(args.save_records).write_text(json.dumps(
            {"version": RECORDS_FILE_VERSION, "created": stamp, "source": args.input,
             "isbns": {k: v.to_json() for k, v in retrieved.items()}}))
    print_summary(summary)
    print(f"\nResults: {xlsx}\nSummary: {out_dir / (stem + '_summary.json')}", file=sys.stderr)
    if args.save_records:
        print(f"Records: {args.save_records}", file=sys.stderr)
    return summary


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def _fills_for(method):
    unique, elsewhere, review = method.categories
    return {elsewhere: CATEGORY_FILLS[wc.SHARED], unique: CATEGORY_FILLS[wc.UNIQUE],
            review: CATEGORY_FILLS[wc.REVIEW]}


def write_output(workbook, sheet_name, header_row, method, results, methods):
    if method is BASELINE:  # exactly the production columns
        production = {row: r.production for row, r in results["baseline"].items()}
        return render_groups(workbook, sheet_name, [worldcat_group(production)], header_row)[0]
    groups = []
    fills = _fills_for(method)
    with_comparison = len(methods) > 1
    headers = method.headers + (("Compared with Baseline",) if with_comparison else ())
    groups.append(ColumnGroup(
        headers, (14, 45) + ((18,) if with_comparison else ()), results[method.key],
        lambda r: [r.value, r.notes] + ([r.comparison] if with_comparison else []),
        lambda r: [fills[r.category]] * 2 + ([FILLS["Review"] if r.comparison not in ("", "Same")
                                               else fills[r.category]] if with_comparison else []),
        link_column=1, wrap_columns=(1,)))
    if "baseline" in results and method is not BASELINE:
        production = {row: r.production for row, r in results["baseline"].items()}
        base = worldcat_group(production)
        base.headers = tuple(f"Baseline {h}" for h in base.headers)
        groups.append(base)
    output, _ = render_groups(workbook, sheet_name, groups, header_row)
    return output


def add_summary_sheet(output, summary):
    wb = load_workbook(io.BytesIO(output))
    ws = wb.create_sheet("Benchmark summary")
    ws.column_dimensions["A"].width, ws.column_dimensions["B"].width = 48, 60
    for section, values in summary.items():
        ws.append([section.upper()])
        if isinstance(values, dict):
            for key, value in values.items():
                ws.append([key, json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value])
        else:
            ws.append(["", values])
        ws.append([])
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _share(n, total):
    return f"{n} ({n / total:.1%})" if total else str(n)


def build_summary(method, methods, results, pooled, plans, keys, retrieved, metrics, stopped, source,
                  search_elapsed, local_seconds, export_seconds, elapsed, options):
    total = len(plans)
    searched = [retrieved[k] for k in keys]
    raws = [raw for got in searched for raw in got.raw]
    distinct, incomplete_records = {}, 0
    for raw in raws:  # count records by OCLC number (repeat copies differ only in 005)
        parsed, problem = parse_raw(raw)
        incomplete_records += bool(problem)
        for p in parsed:
            if p.record.oclc_number not in distinct:
                distinct[p.record.oclc_number] = p
                incomplete_records += bool(wc._unreadable(p.record))
    classification = {}
    for m in methods:
        counts = Counter(r.category for r in results[m.key].values())
        classification[m.key] = {label: _share(counts.get(label, 0), total) for label in m.categories}
    network = metrics.network_seconds
    per_isbn = len(keys) or 1
    summary = {
        "run": {
            "method": method.key,
            "input": options["input"],
            "records from": source,
            "book rows processed": total,
            "unique ISBNs": len(keys),
            "date": datetime.now().isoformat(timespec="seconds"),
            "Harvard symbols": list(wc.HARVARD_SYMBOLS),
            "NLI symbols": list(wc.NLI_SYMBOLS),
        },
        "searches": {
            "successful ISBN searches": sum(1 for g in searched if not g.failed),
            "failed ISBN searches": sum(1 for g in searched if g.failed),
            "not completed (e.g. >10 records)": sum(1 for g in searched if g.blocker and not g.failed),
            "stopped early": stopped or "no",
            "Z39.50 search requests": metrics.searches,
            "Z39.50 record retrievals": metrics.retrievals,
            "connections (each = connect + login)": metrics.connections,
            "reconnects/retries": len(metrics.retry_messages),
            "distinct records retrieved (by OCLC number)": len(distinct),
            "repeat downloads (same record found by more than one search)": len(raws) - len(distinct),
            "records with incomplete holdings or problems": incomplete_records,
            "hits not retrievable/readable": sum(len(g.problems) for g in searched),
        },
        "timing (seconds)": {
            "connection + login": round(metrics.connect_seconds, 3),
            "search requests": round(metrics.search_seconds, 3),
            "record retrievals": round(metrics.retrieval_seconds, 3),
            "network total": round(network, 3),
            "deliberate pauses (1 s pacing, retry back-off)": round(metrics.waiting_seconds, 3),
            "searching phase (wall clock)": round(search_elapsed, 3),
            **{f"parse + classify: {k}": round(v, 4) for k, v in local_seconds.items()},
            "Excel export": round(export_seconds, 3),
            "total elapsed": round(elapsed, 3),
            "average per unique ISBN (total)": round(elapsed / per_isbn, 3),
            "average per unique ISBN (network)": round(network / per_isbn, 3),
            **{f"average per row: {k}": f"{v / (total or 1) * 1000:.3f} ms" for k, v in local_seconds.items()},
        },
        "classification": classification,
    }
    if method is not BASELINE and "baseline" in results:
        changes = Counter(r.comparison for r in results[method.key].values() if r.comparison != "Same")
        summary["compared with baseline"] = {"same value": _share(
            sum(1 for r in results[method.key].values() if r.comparison == "Same"), total),
            **{k: _share(v, total) for k, v in changes.most_common()}}
    if method.stats:
        summary[f"{method.key} details"] = method.stats(results[method.key], pooled)
    return summary


def print_summary(summary):
    for section, values in summary.items():
        print(f"\n== {section} ==", file=sys.stderr)
        for key, value in values.items():
            print(f"  {key}: {value}", file=sys.stderr)
