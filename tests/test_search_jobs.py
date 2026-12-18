"""Searches that run on the server, apart from the page (search_jobs)."""
import io
import time

import pytest
from openpyxl import Workbook, load_workbook

import search_jobs
from nli_client import NO, REVIEW, YES, SearchError, SearchResult
from spreadsheet_processor import OUTPUT_HEADERS, data_rows, plan_rows

ISBNS = ["9780299284947", "9780306406157", "9780131103627"]


class FakeJob:
    """Records what a search reports; pauses take no time."""

    def __init__(self):
        self.messages, self.pauses = [], []

    def notify(self, message):
        self.messages.append(message)

    def pause(self, seconds):
        self.pauses.append(seconds)


def test_a_stopped_step_resumes_by_itself():
    job, outcomes = FakeJob(), [({}, "the NLI catalog could not be reached"), ({}, "still down"), ({"a": 1}, None)]
    results, stopped = search_jobs.resume(job, lambda: outcomes.pop(0), delays=(30, 120, 300))
    assert (results, stopped) == ({"a": 1}, None)
    assert job.pauses == [30, 120]
    assert "resumes automatically in 30 seconds (try 2 of 4)" in job.messages[0]
    assert "ISBNs already searched are kept" in job.messages[0]


def test_resuming_gives_up_after_the_last_try():
    job = FakeJob()
    results, stopped = search_jobs.resume(job, lambda: ({"a": 1}, "down"), delays=(1, 2))
    assert stopped == "down" and job.pauses == [1, 2]


def test_a_rejected_login_is_not_retried():
    job = FakeJob()
    _, stopped = search_jobs.resume(job, lambda: ({}, "rejected"), can_resume=lambda: False, delays=(1, 2))
    assert stopped == "rejected" and job.pauses == []


def test_a_connection_error_is_retried_then_raised():
    job, calls = FakeJob(), []

    def search():
        calls.append(1)
        raise SearchError("Could not connect to the NLI catalog.")
    with pytest.raises(SearchError):
        search_jobs.resume(job, search, delays=(1,))
    assert len(calls) == 2 and job.pauses == [1]


def finished(job, timeout=5):
    assert job.start().wait(timeout)
    return job


def test_a_job_runs_apart_from_its_caller_and_reports_progress():
    def work(job):
        job.begin("Step 1 of 1", 2)
        job.progress(1, 2, False)
        job.notify("Reconnecting…")
        return "done"
    job = finished(search_jobs.SearchJob(work))
    assert job.result == "done" and not job.error and not job.cancelled
    progress = job.snapshot()
    assert (progress.step, progress.done, progress.total, progress.message) == ("Step 1 of 1", 1, 2, "Reconnecting…")


def test_stopping_ends_the_search_at_the_next_isbn_or_pause():
    def work(job):
        for done in range(1, 1000):
            job.progress(done, 1000, False)
            time.sleep(0.01)
    job = search_jobs.SearchJob(work).start()
    time.sleep(0.05)
    job.cancel()
    assert job.wait(2) and job.cancelled and job.result is None and job.snapshot().stopping

    job = search_jobs.SearchJob(lambda job: job.pause(60)).start()
    job.cancel()
    assert job.wait(2) and job.cancelled                  # a pause before resuming is cut short too


def test_failures_are_reported_and_the_work_is_dropped():
    def broken(job):
        raise RuntimeError("bug")
    job = finished(search_jobs.SearchJob(broken))
    assert "unexpected error" in job.error and not job.export_failed
    assert job._work is None                               # nothing (e.g. a WorldCat client) is kept

    def export(job):
        raise search_jobs.ExportError()
    job = finished(search_jobs.SearchJob(export))
    assert job.export_failed and "Excel file could not be created" in job.error


def test_workspaces_are_found_again_and_expire(monkeypatch):
    ws = search_jobs.workspace()
    assert search_jobs.workspace(ws.token) is ws
    assert search_jobs.workspace("unknown-token") is not ws
    assert len(ws.token) >= 20                             # random, not guessable

    ws.job = search_jobs.SearchJob(lambda job: job.pause(60)).start()
    monkeypatch.setattr(search_jobs, "WORKSPACE_TTL", -1)
    search_jobs.workspace()
    assert search_jobs.workspace(ws.token) is ws           # never forgotten while it is searching
    ws.job.cancel()
    ws.job.wait(2)
    search_jobs.workspace()
    assert ws.token not in search_jobs._workspaces         # forgotten once idle past the limit


class FakeClient:
    def __init__(self, answers, closed=None):
        self.answers, self.closed, self.searched = answers, closed, []
        self.status_callback, self.login_rejected = None, False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if self.closed is not None:
            self.closed.append(True)

    def search_isbn(self, isbn):
        self.searched.append(isbn)
        return self.answers(isbn)


def request_for(isbns, **kwargs):
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Title", "ISBN"])
    for n, isbn in enumerate(isbns):
        sheet.append([f"Book {n}", isbn])
    rows = data_rows(sheet, 1)
    plans, keys = plan_rows(sheet, rows, 2)
    return search_jobs.SearchRequest(workbook=workbook, sheet_name=sheet.title, header_row=1, rows=rows,
                                     isbn_col=2, plans=plans, keys=list(keys), **kwargs)


def isbn13(n):
    body = f"978{n:09d}"
    check = (10 - sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(body)) % 10) % 10
    return body + str(check)


def test_an_unreachable_catalog_is_resumed_without_repeating_finished_isbns(monkeypatch):
    """The catalog drops out after the first ISBN, long enough for the batch to
    stop; the step resumes by itself and only the unfinished ISBNs are searched."""
    monkeypatch.setattr(search_jobs, "RESUME_DELAYS", (0,))
    isbns = [isbn13(n) for n in range(8)]
    failures = [5]  # 5 failures in a row stop the batch (MAX_CONSECUTIVE_FAILURES)

    def answers(isbn):
        if isbn != isbns[0] and failures[0]:
            failures[0] -= 1
            return SearchResult(REVIEW, reason="timeout", failed=True)
        return SearchResult(NO)
    client = FakeClient(answers)
    request = request_for(isbns, catalogs=("NLI",), open_nli=lambda status: client)
    job = finished(search_jobs.SearchJob(lambda job: search_jobs.run_catalogs(job, request)))
    assert job.result["stopped"] == []
    assert {r.status for r in job.result["row_results"]["NLI"].values()} == {"No"}
    assert client.searched == isbns[:6] + isbns[1:]        # the first ISBN was not searched again


def test_both_catalogs_offer_the_nli_file_and_close_the_worldcat_client():
    import worldcat_z3950 as wc
    closed = []
    nli = FakeClient(lambda isbn: SearchResult(NO))
    worldcat = FakeClient(lambda isbn: wc.classify(isbn, [], wc.HARVARD_SYMBOLS), closed)
    request = request_for(ISBNS[:1], catalogs=("NLI", "WorldCat"), open_nli=lambda status: nli,
                          worldcat_client=worldcat, fresh_workbook=lambda: request_for(ISBNS[:1], catalogs=()).workbook)
    job = finished(search_jobs.SearchJob(lambda job: search_jobs.run_catalogs(job, request)))
    assert not job.error and closed == [True] and request.worldcat_client is None
    sheet = load_workbook(io.BytesIO(job.early_file)).active
    assert [c.value for c in sheet[1]] == list(OUTPUT_HEADERS) + ["Title", "ISBN"]
    assert set(job.result["counts"]) == {"NLI", "WorldCat"}


def test_the_worldcat_client_is_closed_when_the_search_fails():
    closed = []

    def broken(isbn):
        raise RuntimeError("bug")
    request = request_for(ISBNS[:1], catalogs=("WorldCat",), worldcat_client=FakeClient(broken, closed))
    job = finished(search_jobs.SearchJob(lambda job: search_jobs.run_catalogs(job, request)))
    assert job.error and closed == [True] and request.worldcat_client is None
