"""Library Catalog ISBN Search: is a book held by the National Library of
Israel, and does any library besides Harvard and NLI report it in WorldCat?
"""

import hashlib
import logging
import os
import time
from pathlib import Path

import streamlit as st
from openpyxl.utils import get_column_letter

import overlap
import worldcat_z3950 as wc
from nli_client import NO, REVIEW, YES, NliClient, SearchError, YazNotFoundError, find_yaz_client
from spreadsheet_processor import (
    OUTPUT_HEADERS, WORLDCAT_HEADERS, ImportErrorMessage, column_options, data_rows, has_formulas, nli_group, plan_rows,
    process_sheet, process_worldcat_sheet, read_input, render_groups, worldcat_group,
)

logging.basicConfig(
    level=getattr(logging, os.getenv("NLI_LOG_LEVEL", "WARNING").upper(), logging.WARNING),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)


def format_duration(seconds):
    total = max(0, round(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes:02d}m {secs:02d}s"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


CATALOGS = {
    "National Library of Israel (NLI)": ("NLI",),
    "OCLC WorldCat": ("WorldCat",),
    "Both": ("NLI", "WorldCat"),
}
BUTTON_LABELS = {("NLI",): "Search NLI", ("WorldCat",): "Search WorldCat",
                 ("NLI", "WorldCat"): "Search NLI and WorldCat"}
FILE_PREFIXES = {("NLI",): "NLI_Checked", ("WorldCat",): "WorldCat_Checked",
                 ("NLI", "WorldCat"): "Catalogs_Checked"}
# Rejected OCLC logins allowed per browser session, so repeated wrong guesses
# do not get the account locked. (A page reload starts a new session.)
MAX_LOGIN_ATTEMPTS = 3


SMALL_WORDS = {"in", "of", "and", "the"}


def title_case(status):
    """On screen, statuses read as titles ("Shared Holdings in North America");
    the spreadsheet keeps the stored wording ("Shared holdings in North America")."""
    words = status.split()
    return " ".join(w if i and w in SMALL_WORDS else w[:1].upper() + w[1:] for i, w in enumerate(words))


st.set_page_config(page_title="Library Catalog ISBN Search", layout="centered")
MIN_STREAMLIT = (1, 52)  # st.dialog, and download buttons that build their file only when clicked


def _version(text):
    return tuple(int(part) for part in text.split(".")[:2] if part.isdigit())


if _version(st.__version__) < MIN_STREAMLIT:  # e.g. an older Streamlit from Anaconda instead of .venv
    st.error(f"This app needs Streamlit 1.52 or newer, but Streamlit {st.__version__} is running it. "
             "Start the app with `.venv/bin/streamlit run app.py` (see the README).")
    st.stop()
st.title("Library Catalog ISBN Search")
st.write("Upload a book list, select its ISBN column, and download a copy showing which books are "
         "held by the National Library of Israel and/or whether any library besides Harvard and NLI "
         "reports a holding on the matching OCLC WorldCat record.")

choice = st.radio("Catalogs to search", list(CATALOGS), index=0, horizontal=True)
catalogs = CATALOGS[choice]
if "NLI" in catalogs:
    st.caption("NLI: green = yes, NLI has it · red = no match found · yellow = review")
if "WorldCat" in catalogs:
    st.caption("WorldCat NLI Match: green = yes, NLI reported · red = no · yellow = review")
    st.caption("WorldCat Other Holdings (Worldwide), excl. Harvard & NLI: green = yes, shared · "
               "red = no, qualifying unique · yellow = review (including Harvard not confirmed)")
    st.caption("WorldCat Other Holdings (North America), excl. Harvard; US, Canada, and Mexico only: "
               "green = yes, shared in North America · red = no, North American unique · yellow = review")

try:
    yaz_path = find_yaz_client()
except YazNotFoundError as exc:
    st.error(f"This computer is missing a required tool. {exc}")
    st.stop()

if "WorldCat" in catalogs:
    st.caption("🔒 You will be asked for the OCLC authorization and password each time you search WorldCat.")

# Completed searches are remembered for this browser session, so re-running
# after an interruption does not search the same ISBNs again. (Results only:
# no login details are ever kept here.)
cache = st.session_state.setdefault("isbn_cache", {})
worldcat_cache = st.session_state.setdefault("worldcat_cache", {}).setdefault(
    (wc.HARVARD_SYMBOLS, wc.NLI_SYMBOLS, wc.NORTH_AMERICA), {})

# ---------------------------------------------------------------------------
uploaded = st.file_uploader("Book spreadsheet (.xlsx or .csv)", type=["xlsx", "csv"])
if uploaded is None:
    st.stop()
contents = uploaded.getvalue()
file_hash = hashlib.sha256(contents).hexdigest()

encoding, delimiter = "Auto", "Auto"
if Path(uploaded.name).suffix.lower() == ".csv":
    with st.expander("CSV options (change these if the preview looks wrong)"):
        encodings = {
            "Auto": "Auto", "UTF-8": "utf-8-sig", "UTF-16 (with BOM)": "utf-16",
            "Windows-1252 (Western European)": "cp1252", "Windows-1255 (Hebrew)": "cp1255",
            "Latin-1": "latin-1", "Mac Roman": "mac_roman",
        }
        separators = {"Auto": "Auto", "Comma": ",", "Semicolon": ";", "Tab": "\t", "Pipe": "|"}
        encoding = encodings[st.selectbox("Text encoding", list(encodings), key=f"enc:{file_hash}")]
        delimiter = separators[st.selectbox("Column separator", list(separators), key=f"sep:{file_hash}")]

import_info = {}
try:
    workbook = read_input(uploaded.name, contents, encoding, delimiter, import_info)
except ImportErrorMessage as exc:
    st.error(str(exc))
    st.stop()
except Exception:
    st.error("Could not read this file. Please upload an Excel (.xlsx) file or a CSV file.")
    st.stop()
for warning in import_info.get("warnings", []):
    st.warning(warning)

sheet_name = st.selectbox("Worksheet", workbook.sheetnames, key=f"sheet:{file_hash}")
sheet = workbook[sheet_name]
header_choices = list(range(1, min(5, max(sheet.max_row, 1)) + 1))
# Default to the first row that mentions "ISBN" (skips title rows above the headers).
header_default = next((i for i, r in enumerate(header_choices)
                       if any("isbn" in str(c.value or "").lower() for c in sheet[r])), 0)
header_row = st.selectbox("Header row (column names)", header_choices,
                          index=header_default, key=f"header:{file_hash}:{sheet_name}",
                          help="Only rows below this row are searched.")

with st.expander("Preview the first rows", expanded=True):
    shown_cols = min(sheet.max_column, 12)
    st.dataframe([
        {"Row": r, **{get_column_letter(c): str(sheet.cell(r, c).value or "") for c in range(1, shown_cols + 1)}}
        for r in range(1, min(sheet.max_row, 8) + 1)
    ], hide_index=True)
    if sheet.max_column > 12:
        st.caption("The preview shows columns A–L. All columns are available below.")

options = column_options(sheet, header_row)
if not options:
    st.error("This worksheet has no columns below the chosen header row.")
    st.stop()
labels = list(options)
default = next((i for i, label in enumerate(labels) if "isbn" in label.lower()), 0)
isbn_label = st.selectbox("ISBN column", labels, index=default,
                          key=f"isbn:{file_hash}:{sheet_name}:{header_row}")
isbn_col = options[isbn_label]

rows = data_rows(sheet, header_row)
plans, unique_isbns = plan_rows(sheet, rows, isbn_col)
st.write(f"{len(rows)} nonempty book {'row' if len(rows) == 1 else 'rows'} found.")
caches = {"NLI": cache, "WorldCat": worldcat_cache}
for name in catalogs:
    already = sum(1 for key in unique_isbns if key in caches[name])
    if already:
        st.caption(f"{already} of these ISBNs were already searched in {name} in this session and "
                   "will not be searched again.")
inserted = sum(len(OUTPUT_HEADERS if name == "NLI" else WORLDCAT_HEADERS) for name in catalogs)
if has_formulas(sheet):
    st.warning(f"This worksheet contains Excel formulas. {inserted} columns are inserted at the left, and "
               "formulas are not rewritten, so cell references in them may point to the wrong column "
               "in the downloaded copy. Consider uploading a copy with values only.")

signature = (file_hash, encoding, delimiter, sheet_name, header_row, isbn_col, catalogs, wc.HARVARD_SYMBOLS,
             wc.NLI_SYMBOLS)
if st.session_state.get("result_signature") != signature:
    st.session_state.pop("completed", None)

# ---------------------------------------------------------------------------
button = BUTTON_LABELS[catalogs]


def run_search(worldcat_client=None):
    """Search the chosen catalogs, showing progress where this is called.

    `worldcat_client` is an already logged-in WorldCatClient (needed only
    when WorldCat is among the catalogs). Stores the results in
    st.session_state["completed"] and returns True if it finished.
    """
    st.session_state.pop("completed", None)
    bar = st.progress(0.0)
    phase_text, count_text, timer_text, status_text = st.empty(), st.empty(), st.empty(), st.empty()
    started = time.perf_counter()

    def make_progress(to_search):
        durations, last = [], [time.perf_counter()]

        def on_progress(done, total, cached):
            now = time.perf_counter()
            if not cached:
                durations.append(now - last[0])
            last[0] = now
            bar.progress(done / total if total else 1.0)
            count_text.write(f"Completed {done} of {total} ISBN searches.")
            remaining_new = max(0, to_search - len(durations))
            estimate = ""
            if remaining_new and len(durations) >= 3:
                average = sum(durations) / len(durations)
                estimate = f" · About {format_duration(average * remaining_new)} remaining"
            timer_text.caption(f"Elapsed: {format_duration(now - started)}{estimate}")
            status_text.empty()
        return on_progress

    def on_status(message):
        status_text.info(message)

    groups, stopped, preview_columns, worldcat_summary = [], [], {}, None
    worldcat_overlap = None
    try:
        for step, name in enumerate(catalogs, 1):
            if len(catalogs) > 1:
                phase_text.write(f"**Step {step} of {len(catalogs)}: {name}**")
            bar.progress(0.0)
            to_search = sum(1 for key in unique_isbns if key not in caches[name])
            if name == "NLI":
                timer_text.caption("Connecting to the NLI catalog…")
                with NliClient(yaz_path, status_callback=on_status) as client:
                    row_results, halted = process_sheet(sheet, rows, isbn_col, client.search_isbn,
                                                        cache=cache, progress=make_progress(to_search))
                groups.append(nli_group(row_results))
                preview_columns["NLI"] = {row: {"NLI Match": title_case(r.status), "NLI Notes": r.notes}
                                          for row, r in row_results.items()}
            else:
                timer_text.caption("Searching WorldCat…")
                worldcat_client.status_callback = on_status
                row_results, halted = process_worldcat_sheet(
                    sheet, rows, isbn_col, worldcat_client.search_isbn, wc.HARVARD_SYMBOLS,
                    cache=worldcat_cache, progress=make_progress(to_search), nli_symbols=wc.NLI_SYMBOLS)
                groups.append(worldcat_group(row_results))
                worldcat_summary = wc.summary(row_results.values())
                # Collection overlap: counted from the records already retrieved (no OCLC requests).
                worldcat_overlap = overlap.analyze(plans, row_results, wc.HARVARD_SYMBOLS)
                preview_columns["WorldCat"] = {
                    row: dict(zip(WORLDCAT_HEADERS, (r.nli_in_worldcat, r.other_libraries, r.north_american,
                                                     r.notes)))
                    for row, r in row_results.items()}
            if halted:
                stopped.append(halted)
    except Exception:
        logging.exception("Search run failed")
        st.error(f"The search stopped because of an unexpected error. ISBNs already searched are "
                 f"remembered; click {button} to continue.")
        return False
    elapsed = time.perf_counter() - started
    for placeholder in (phase_text, count_text, timer_text, status_text):
        placeholder.empty()
    bar.empty()
    try:
        output, all_counts = render_groups(workbook, sheet_name, groups, header_row)
    except Exception:
        logging.exception("Export failed")
        st.error("The searches finished, but the Excel file could not be created.")
        return False
    counts = dict(zip(catalogs, all_counts))
    preview = [{"Excel row": row, "ISBN (original)": "" if plans[row].raw is None else str(plans[row].raw),
                **{k: v for name in catalogs for k, v in preview_columns[name][row].items()}}
               for row in sorted(plans)]
    st.session_state["result_signature"] = signature
    st.session_state["completed"] = dict(output=output, counts=counts, preview=preview, stopped=stopped,
                                         elapsed=elapsed, catalogs=catalogs, total=len(plans),
                                         worldcat_summary=worldcat_summary, overlap=worldcat_overlap)
    return True


def overlap_table(container, ranked, result):
    """One Top 5 ranking as a compact table (or a note if there is none)."""
    if not ranked:
        container.caption("No institution in this group reported a holding.")
        return
    container.dataframe(
        [{"Rank": rank, "Institution": inst.name or inst.symbol,
          "Country": inst.country + (f"-{inst.state}" if inst.state else "") or "Unknown",
          "Books": inst.books, "Overlap": 100 * result.share(inst)}
         for rank, inst in enumerate(ranked, 1)],
        hide_index=True,
        column_config={
            "Rank": st.column_config.NumberColumn(width="small"),
            "Books": st.column_config.NumberColumn(width="small", help="Books Shared"),
            "Overlap": st.column_config.ProgressColumn(
                format="%.1f%%", min_value=0, max_value=100, help="% of Harvard books"),
        })


def show_overlap(result):
    """The Collection Overlap Analysis section and its report download."""
    st.subheader("Collection Overlap Analysis")
    if result is None or not result.total_books:
        st.info("No book in the list has a valid ISBN, so overlap cannot be calculated.")
        return
    books = "book" if result.total_books == 1 else "books"
    if not result.institutions:
        st.info(f"No institution other than Harvard reported a holding for the {result.total_books} {books} "
                "on the WorldCat records found, so there is no overlap to show.")
        return
    left = f"; {result.rows_without_isbn} rows without a valid ISBN are not included" \
        if result.rows_without_isbn else ""
    st.write(f"Institutions that hold the most of the **{result.total_books}** distinct {books} in the list "
             f"(the denominator for every percentage below; rows with the same ISBN count once{left}).")
    na_column, world_column = st.columns(2)
    na_column.markdown("**Top 5 North American institutions**")
    overlap_table(na_column, result.top(north_america_only=True), result)
    world_column.markdown("**Top 5 worldwide institutions**")
    overlap_table(world_column, result.top(), result)
    unresolved = (f" {result.incomplete_books} of the {result.total_books} {books} could not be fully checked "
                  "(for example: no matching record, too many records, a failed search, or unreadable "
                  "holdings), so the real overlap may be higher.") if result.incomplete_books else ""
    st.caption("Overlap counts each book once per institution (OCLC symbol), across every WorldCat record "
               "that lists the book's ISBN; other editions are not counted. Percentages are confirmed "
               f"overlap from the records retrieved.{unresolved} Harvard's own libraries are left out; NLI, "
               "vendors, and other holders are included. North America is the US, Canada, and Mexico, by "
               "the country code WorldCat gives for each holder.")
    # The workbook is built only when the button is clicked, from the counts above (no OCLC requests).
    st.download_button("Download overlap report", data=lambda: overlap.report_workbook(result),
                       file_name=f"WorldCat_Overlap_Report_{Path(uploaded.name).stem}.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                       key="overlap_report")
    st.caption("The report lists every institution worldwide that holds at least one of the books. Filter its "
               "“North America” column to Yes to see only North American institutions.")


def close_login():
    st.session_state.pop("oclc_login_open", None)


LOGIN_FIELDS = ("oclc_authorization", "oclc_password")


def ask_again(message):
    """Redraw the login window, with empty fields, showing `message`."""
    st.session_state["oclc_login_message"] = message  # the message only, never the login
    st.rerun()


@st.dialog("OCLC WorldCat login", on_dismiss=close_login)
def worldcat_login():
    """Ask for the OCLC login, check it, and run the search in this window.

    The login exists only as local variables of this one call. The moment
    it is read, the two fields' values are deleted from Streamlit's
    server-side session (the form's clear_on_submit only clears the
    browser), so it is never kept in st.session_state, and it never goes to
    a file, a log or the spreadsheet. yaz-client receives it on its
    standard input (not its command line) and exits when the search ends.
    """
    failures = st.session_state.get("oclc_failed_logins", 0)
    if failures >= MAX_LOGIN_ATTEMPTS:
        st.error(f"OCLC rejected the login {failures} times. To avoid locking the account, WorldCat "
                 "searching is paused. Check the authorization and password, then reload the page "
                 "to try again.")
        return
    message = st.session_state.pop("oclc_login_message", None)
    if message:
        st.error(message)
    st.write("Enter the OCLC cataloging authorization and password. They are used for this search "
             "only and are not saved.")
    with st.form("oclc_login", clear_on_submit=True, border=False):
        authorization = st.text_input("OCLC authorization", type="password", autocomplete="off",
                                      key=LOGIN_FIELDS[0])
        password = st.text_input("Password", type="password", autocomplete="new-password",
                                 key=LOGIN_FIELDS[1])
        submitted = st.form_submit_button(f"Log in and search", type="primary")
    if not submitted:
        return
    for key in LOGIN_FIELDS:  # forget the typed values on the server right away
        if key in st.session_state:
            del st.session_state[key]
    try:
        config = wc.login(authorization, password)
    except wc.LoginFormatError as exc:
        ask_again(str(exc))
    finally:
        del authorization, password
    with wc.WorldCatClient(config, yaz_path) as client:
        del config
        with st.spinner("Logging in to WorldCat…"):
            try:
                client.connect()
            except wc.AuthenticationError:
                failures += 1
                st.session_state["oclc_failed_logins"] = failures
                left = MAX_LOGIN_ATTEMPTS - failures
                if not left:
                    st.rerun()  # shows the "paused" message
                ask_again("OCLC rejected the login. Check the authorization and password "
                          f"({left} attempt{'s' if left != 1 else ''} left).")
            except SearchError as exc:
                ask_again(f"Could not connect to WorldCat ({str(exc).rstrip('.')}). Try again later.")
        st.session_state["oclc_failed_logins"] = 0
        finished = run_search(worldcat_client=client)
    if finished:
        close_login()
        st.rerun()  # close this window and show the results


if st.button(button, type="primary", disabled=not rows):
    if "WorldCat" in catalogs:
        st.session_state["oclc_login_open"] = True  # a flag only; never the login itself
    else:
        run_search()
# The window stays open across reruns until it is closed or the search finishes.
if st.session_state.get("oclc_login_open"):
    if "WorldCat" in catalogs and rows:
        worldcat_login()
    else:
        close_login()

# ---------------------------------------------------------------------------
completed = st.session_state.get("completed")
if completed:
    for reason in completed["stopped"]:
        st.warning(f"The search was stopped early because {reason}. The rows that were not searched "
                   "are marked for review. Check your internet connection and click "
                   f"{BUTTON_LABELS[completed['catalogs']]} again; completed searches will not be repeated.")
    st.info(f"Search finished in {format_duration(completed['elapsed'])}.")
    if "NLI" in completed["counts"]:
        if len(completed["catalogs"]) > 1:
            st.subheader("NLI results")
        counts = completed["counts"]["NLI"]
        total = sum(counts.values())
        for column, (label, key) in zip(st.columns(3), [("Yes", YES), ("No", NO), ("Review", REVIEW)]):
            column.metric(label, counts.get(key, 0))
            if total:
                column.caption(f"{counts.get(key, 0) / total:.0%}")
    if "WorldCat" in completed["counts"]:
        st.subheader("WorldCat holdings summary")
        total, groups, (nli_count, nli_share), na_groups = completed["worldcat_summary"]
        st.write(f"**{total}** {'book' if total == 1 else 'books'} searched in WorldCat (every book row in "
                 "the list; all percentages below use this number as the denominator).")
        for heading, categories in (("Worldwide (besides Harvard and NLI)", groups),
                                    ("North America (US, Canada, and Mexico; besides Harvard)", na_groups)):
            st.write(f"**{heading}**")
            for column, (label, n, share) in zip(st.columns(len(categories)), categories):
                column.metric(title_case(label), n)
                column.caption(f"{share:.0%}")
        st.write(f"**NLI reported in WorldCat:** {nli_count} of {total} "
                 f"{'book' if total == 1 else 'books'} ({nli_share:.0%}). Counted separately: these books "
                 "are also in the groups above.")
        st.caption("WorldCat results combine the holdings of every record that lists the book's ISBN; "
                   "other editions of the work are not checked.")
        st.caption("“Qualifying Unique” means Harvard's holding is confirmed and no institution other than "
                   "Harvard and NLI reports a holding on any WorldCat record that lists the book's ISBN. "
                   "Other editions of the work may be held elsewhere, and one holding does not mean only "
                   "one physical copy exists. “North American Unique” means the same, counting only "
                   "institutions in the US, Canada, and Mexico (NLI is outside North America). “Review” "
                   "includes books whose Harvard holding is not confirmed.")
        show_overlap(completed["overlap"])
    st.dataframe(completed["preview"], hide_index=True)
    st.download_button("Download Excel file", data=completed["output"],
                       file_name=f"{FILE_PREFIXES[completed['catalogs']]}_{Path(uploaded.name).stem}.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                       type="primary")
