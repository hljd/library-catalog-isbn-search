"""Catalog searches that run on the server, apart from the page.

Streamlit reruns the page script from the top whenever the browser
reconnects (a network blip, a laptop waking up, a tab the browser put to
sleep). A search that ran inside the page script stopped at that moment.
Here a search runs in its own thread instead, and the page only shows its
progress, so a rerun just redraws the progress while the search goes on.

Each browser tab gets a Workspace on the server: the ISBNs already
searched, the running search, and the last results. Once a search starts,
the workspace's random token is put in the page address, so a reloaded tab
finds the same workspace (and its search) again.

A search step that stops because a catalog cannot be reached resumes by
itself after a pause; ISBNs already searched are not searched again.

No login is ever stored here. A WorldCat search holds the logged-in client
(as the page did before) only until the search ends, then closes it.
"""

import logging
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

import overlap
import worldcat_z3950 as wc
from nli_client import SearchError
from spreadsheet_processor import nli_group, process_sheet, process_worldcat_sheet, render_groups, worldcat_group

LOG = logging.getLogger(__name__)

WORKSPACE_TTL = 6 * 60 * 60     # seconds a workspace is kept after its last use (never while searching)
RESUME_DELAYS = (30, 120, 300)  # pauses before resuming a step that stopped because a catalog was unreachable
STEP_NAMES = {"NLI": "National Library of Israel", "WorldCat": "OCLC WorldCat"}


# --------------------------------------------------------------------------
# Workspaces: one per browser tab, found again by the token in the address
# --------------------------------------------------------------------------

@dataclass(eq=False)
class Workspace:
    token: str
    nli_cache: dict = field(default_factory=dict, repr=False)
    worldcat_caches: dict = field(default_factory=dict, repr=False)  # one per (Harvard, NLI, North America) setting
    job: "SearchJob | None" = field(default=None, repr=False)
    completed: dict | None = field(default=None, repr=False)        # the last finished search, for display
    result_signature: tuple | None = field(default=None, repr=False)
    nli_file: tuple | None = field(default=None, repr=False)  # (xlsx, file name) of a search that ended early
    last_used: float = field(default_factory=time.monotonic, repr=False)

    @property
    def searching(self):
        return self.job is not None and not self.job.finished

    def idle_since(self):
        return max(self.last_used, self.job.ended if self.job and self.job.finished else 0)


_workspaces = {}
_lock = threading.Lock()


def workspace(token=None):
    """The workspace for `token`, or a new one if the token is unknown or expired."""
    now = time.monotonic()
    with _lock:
        for key, ws in list(_workspaces.items()):
            if not ws.searching and now - ws.idle_since() > WORKSPACE_TTL:
                del _workspaces[key]
        ws = _workspaces.get(token) if token else None
        if ws is None:
            ws = Workspace(secrets.token_urlsafe(16))
            _workspaces[ws.token] = ws
        ws.last_used = now
        return ws


# --------------------------------------------------------------------------
# A search running in its own thread
# --------------------------------------------------------------------------

class Cancelled(Exception):
    """The person stopped the search."""


class ExportError(Exception):
    """The searches finished, but the Excel file could not be created."""


@dataclass(frozen=True)
class Progress:
    step: str          # "Step 1 of 2: National Library of Israel" (empty for a single catalog)
    done: int
    total: int
    elapsed: float
    remaining: float | None  # estimated seconds left in this step, once there is enough to go on
    message: str       # e.g. "Connecting…" or a reconnect/resume notice
    stopping: bool


class SearchJob:
    """Runs `work(job)` in a background thread; the page reads its progress.

    `work` reports through begin(), progress() and notify(), and returns the
    result. The page calls snapshot() to draw the progress and cancel() to
    stop. Nothing here touches Streamlit.
    """

    def __init__(self, work, signature=None, file_name="", catalogs=()):
        self.signature, self.file_name, self.catalogs = signature, file_name, catalogs
        self._work = work
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self.started = time.monotonic()
        self.ended = None
        self.result = None          # what work() returned
        self.error = None           # a message for the page, if the search failed
        self.export_failed = False  # the searches finished, but not the spreadsheet
        self.cancelled = False
        self.early_file = None      # NLI-only spreadsheet, offered while WorldCat is still searched
        self._step, self._message = "", ""
        self._done = self._total = self._to_search = 0
        self._durations, self._last = [], self.started
        self._thread = threading.Thread(target=self._run, name="catalog-search", daemon=True)

    def start(self):
        self._thread.start()
        return self

    @property
    def finished(self):
        return self.ended is not None

    def wait(self, timeout=None):
        self._thread.join(timeout)
        return self.finished

    def cancel(self):
        self._cancel.set()

    # -- called by the search, in its thread --------------------------------

    def begin(self, step, to_search):
        with self._lock:
            self._step, self._message = step, ""
            self._done = self._total = 0
            self._to_search, self._durations, self._last = to_search, [], time.monotonic()

    def progress(self, done, total, cached):
        """After each ISBN (see spreadsheet_processor.run_searches)."""
        now = time.monotonic()
        with self._lock:
            if not cached:
                self._durations.append(now - self._last)
            self._last = now
            self._done, self._total, self._message = done, total, ""
        self.check()

    def notify(self, message):
        with self._lock:
            self._message = message

    def check(self):
        if self._cancel.is_set():
            raise Cancelled()

    def pause(self, seconds):
        if self._cancel.wait(seconds):
            raise Cancelled()
        with self._lock:
            self._last = time.monotonic()  # the pause is not a search duration

    # -- read by the page -----------------------------------------------------

    def snapshot(self):
        now = time.monotonic()
        with self._lock:
            remaining = None
            left = max(0, self._to_search - len(self._durations))
            if left and len(self._durations) >= 3:
                remaining = sum(self._durations) / len(self._durations) * left
            return Progress(self._step, self._done, self._total, (self.ended or now) - self.started,
                            remaining, self._message, self._cancel.is_set())

    def _run(self):
        try:
            self.result = self._work(self)
        except Cancelled:
            self.cancelled = True
        except ExportError:
            LOG.exception("Export failed")
            self.error, self.export_failed = "The searches finished, but the Excel file could not be created.", True
        except Exception:
            LOG.exception("Search run failed")
            self.error = "The search stopped because of an unexpected error."
        finally:
            self._work = None  # drop the request (and any WorldCat client) as soon as the search ends
            self.ended = time.monotonic()


# --------------------------------------------------------------------------
# The catalog search itself
# --------------------------------------------------------------------------

@dataclass(eq=False)
class SearchRequest:
    catalogs: tuple
    workbook: object = field(repr=False)        # this search's own copy of the upload (changed by the export)
    sheet_name: str = ""
    header_row: int = 1
    rows: list = field(default_factory=list, repr=False)
    isbn_col: int = 1
    plans: dict = field(default_factory=dict, repr=False)
    keys: list = field(default_factory=list, repr=False)  # the unique ISBNs
    nli_cache: dict = field(default_factory=dict, repr=False)
    worldcat_cache: dict = field(default_factory=dict, repr=False)
    open_nli: Callable = field(default=None, repr=False)          # status callback -> NliClient
    worldcat_client: object = field(default=None, repr=False)     # already logged in; closed when done
    fresh_workbook: Callable = field(default=None, repr=False)    # a new copy of the upload
    harvard_symbols: tuple = wc.HARVARD_SYMBOLS
    nli_symbols: tuple = wc.NLI_SYMBOLS


def resume(job, search, can_resume=lambda: True, delays=None):
    """Run `search()` -> (results, stopped). If it stopped because the catalog
    could not be reached, wait and run it again: the cache skips the ISBNs
    already searched, so only the rest are searched."""
    delays = RESUME_DELAYS if delays is None else delays
    for attempt in range(len(delays) + 1):
        last = attempt == len(delays)
        try:
            results, stopped = search()
        except SearchError as exc:
            if last:
                raise
            stopped = str(exc).rstrip(".")
        else:
            if not stopped or last or not can_resume():
                return results, stopped
        delay = delays[attempt]
        LOG.warning("Search paused (%s); resuming in %s s", stopped, delay)
        job.notify(f"The search paused because {stopped}. It resumes automatically in {delay} seconds "
                   f"(try {attempt + 2} of {len(delays) + 1}); ISBNs already searched are kept.")
        job.pause(delay)


def run_catalogs(job, request):
    """Search each chosen catalog in turn and build the spreadsheet."""
    sheet = request.workbook[request.sheet_name]
    groups, stopped, row_results = [], [], {}
    count = len(request.catalogs)
    try:
        for step, name in enumerate(request.catalogs, 1):
            label = f"Step {step} of {count}: {STEP_NAMES[name]}" if count > 1 else ""
            cache = request.nli_cache if name == "NLI" else request.worldcat_cache
            job.begin(label, sum(1 for key in request.keys if key not in cache))
            if name == "NLI":
                results, halted = resume(job, lambda: _search_nli(job, request, sheet))
                groups.append(nli_group(results))
                if count > 1 and request.fresh_workbook is not None:
                    job.early_file = _nli_file(request, results)
            else:
                client = request.worldcat_client
                client.status_callback = job.notify
                job.notify("Searching WorldCat…")
                results, halted = resume(job, lambda: process_worldcat_sheet(
                    sheet, request.rows, request.isbn_col, client.search_isbn, request.harvard_symbols,
                    cache=request.worldcat_cache, progress=job.progress, nli_symbols=request.nli_symbols),
                    can_resume=lambda: not client.login_rejected)
                groups.append(worldcat_group(results))
            row_results[name] = results
            if halted:
                stopped.append(halted)
    finally:
        if request.worldcat_client is not None:
            request.worldcat_client.close()
            request.worldcat_client = None
    job.check()
    try:
        output, all_counts = render_groups(request.workbook, request.sheet_name, groups, request.header_row)
    except Exception as exc:
        raise ExportError() from exc
    worldcat_rows = row_results.get("WorldCat")
    return dict(
        output=output, counts=dict(zip(request.catalogs, all_counts)), row_results=row_results,
        stopped=stopped, catalogs=request.catalogs, plans=request.plans,
        worldcat_summary=None if worldcat_rows is None else wc.summary(worldcat_rows.values()),
        # Collection overlap: counted from the records already retrieved (no OCLC requests).
        overlap=None if worldcat_rows is None else overlap.analyze(request.plans, worldcat_rows,
                                                                   request.harvard_symbols))


def _search_nli(job, request, sheet):
    job.notify("Connecting to the NLI catalog…")
    with request.open_nli(job.notify) as client:
        return process_sheet(sheet, request.rows, request.isbn_col, client.search_isbn,
                             cache=request.nli_cache, progress=job.progress)


def _nli_file(request, results):
    """The NLI-only spreadsheet, from a fresh copy of the upload (the export changes its workbook)."""
    try:
        output, _ = render_groups(request.fresh_workbook(), request.sheet_name, [nli_group(results)],
                                  request.header_row)
        return output
    except Exception:
        LOG.exception("NLI-only export failed")
        return None
