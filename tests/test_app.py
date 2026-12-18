"""The Streamlit page, run headless.

NLI stays the default. WorldCat asks for the OCLC login in a window for every
search, ignores any stored copy (secrets or environment variables), and the
login must not survive the search anywhere in the session. WorldCat is played
by a fake yaz-client (see test_worldcat.FAKE_YAZ).
"""
import json
import time
import stat
import sys

import pytest
from streamlit.testing.v1 import AppTest

from conftest import ROOT, worldcat_record
import worldcat_z3950 as wc
from test_worldcat import FAKE_YAZ

ISBN = "9780299284947"
AUTHORIZATION, PASSWORD = "100999999", "Pa55-word"


@pytest.fixture
def app(tmp_path, monkeypatch):
    exe = tmp_path / "yaz-client"
    exe.write_text(FAKE_YAZ.replace("{python}", sys.executable))
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    record = tmp_path / "unique.mrc"
    record.write_bytes(worldcat_record("111", [ISBN], [("HUL", "Harvard Univ Libr")], title="Origins"))
    monkeypatch.setenv("NLI_YAZ_CLIENT", str(exe))
    monkeypatch.setenv("FAKE_YAZ_LOG", str(tmp_path / "yaz.log"))
    monkeypatch.setenv("FAKE_YAZ_HITS", json.dumps({ISBN: [str(record)], "0299284948": [str(record)]}))
    monkeypatch.setattr(wc, "REQUEST_GAP_SECONDS", 0)
    monkeypatch.setattr(wc, "RETRY_DELAYS", ())
    for key in ("OCLC_AUTHORIZATION", "OCLC_PASSWORD"):  # stored copies must be ignored
        monkeypatch.setenv(key, "from-environment")
    monkeypatch.chdir(tmp_path)
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)
    at.secrets["OCLC_AUTHORIZATION"] = "from-secrets"
    at.secrets["OCLC_PASSWORD"] = "from-secrets"
    return at


def open_login(app):
    app.run()
    app.radio[0].set_value("OCLC WorldCat").run()
    app.file_uploader[0].upload("books.csv", f"Title,ISBN\nOrigins,{ISBN}\n".encode(), "text/csv").run()
    next(b for b in app.button if b.label == "Search WorldCat").click().run()
    assert [t.label for t in app.text_input] == ["OCLC authorization", "Password"]
    return app


def submit(app, authorization, password):
    app.text_input[0].input(authorization)
    app.text_input[1].input(password)
    app.form_submit_button[0].click().run()
    return app


def everything_in_session(app):
    """Text of every value Streamlit holds for this session, widgets included."""
    state = vars(app.session_state._state)["_state"]  # SafeSessionState -> SessionState
    return "\n".join(repr(part) for part in (
        state.filtered_state, state._old_state, state._new_session_state,
        state._new_widget_state.states))


def page_text(app):
    return "\n".join(str(getattr(e, "value", "")) for e in app.main)


def test_nli_is_the_default(app):
    app.run()
    assert not app.exception
    assert app.title[0].value == "Library Catalog ISBN Search"
    assert app.radio[0].value == "National Library of Israel (NLI)"


def test_worldcat_caption_explains_the_login(app):
    app.run()
    app.radio[0].set_value("Both").run()
    captions = " ".join(c.value for c in app.caption)
    assert "WorldCat NLI Match: green = yes, NLI reported · red = no · yellow = review" in captions
    assert "WorldCat Other Holdings (North America), excl. Harvard; US, Canada, and Mexico only" in captions
    assert "green = yes, shared · red = no, qualifying unique" in captions
    assert "asked for the OCLC authorization and password each time" in captions
    assert "other editions of the work are not checked" not in captions  # shown after a search
    assert not app.error and not app.exception


def test_login_runs_the_search_and_is_not_kept(app):
    submit(open_login(app), AUTHORIZATION, PASSWORD)
    assert not app.exception and not app.error
    completed = app.session_state["completed"]
    assert completed["counts"]["WorldCat"] == {wc.UNIQUE: 1}
    assert completed["worldcat_summary"] == (1, [(wc.UNIQUE, 1, 1.0), (wc.SHARED, 0, 0.0),
                                                 (wc.REVIEW, 0, 0.0)], (0, 0.0),
                                             [(wc.NA_UNIQUE, 1, 1.0), (wc.NA_SHARED, 0, 0.0),
                                              (wc.REVIEW, 0, 0.0)])
    preview = completed["preview"][0]
    assert preview["WorldCat NLI Match"] == "No" and preview["WorldCat Other Holdings (Worldwide)"] == "No"
    assert "Qualifying unique" in preview["WorldCat Notes"]
    assert preview["WorldCat Other Holdings (North America)"] == "No"
    assert [m.label for m in app.metric] == ["Qualifying Unique", "Shared Holdings", "Review",
                                             "North American Unique", "Shared Holdings in North America",
                                             "Review"]
    assert any("NLI reported in WorldCat:** 0 of 1 book" in m.value for m in app.markdown)
    held = everything_in_session(app) + page_text(app) + repr(completed)
    assert PASSWORD not in held and AUTHORIZATION not in held


def test_stored_logins_are_ignored(app, tmp_path):
    """Secrets and environment variables are set, yet the window still asks,
    and what is typed (not what is stored) is what reaches yaz-client."""
    submit(open_login(app), AUTHORIZATION, PASSWORD)
    sent = (tmp_path / "yaz.log").read_text()
    assert "from-secrets" not in sent and "from-environment" not in sent


def test_rejected_login_is_counted_then_paused(app, monkeypatch):
    monkeypatch.setenv("FAKE_YAZ_MODE", "reject")
    open_login(app)
    for attempt, left in ((1, "2 attempts left"), (2, "1 attempt left")):
        submit(app, AUTHORIZATION, f"wrong{attempt}")
        assert "OCLC rejected the login" in app.error[0].value and left in app.error[0].value
        assert app.session_state["oclc_failed_logins"] == attempt
        assert [t.value for t in app.text_input] == ["", ""]          # window redrawn empty
        assert f"wrong{attempt}" not in everything_in_session(app)    # and nothing kept server-side
        assert "completed" not in app.session_state
    submit(app, AUTHORIZATION, "wrong3")
    assert "searching is paused" in app.error[0].value and not app.text_input
    assert "wrong3" not in everything_in_session(app)
    # Reopening the window does not offer a fourth try.
    next(b for b in app.button if b.label == "Search WorldCat").click().run()
    assert "searching is paused" in app.error[0].value and not app.text_input


def test_login_is_forgotten_before_the_search_runs(app, monkeypatch):
    """While WorldCat is being searched (on the server, apart from the page),
    the typed login is already gone from the page's session and the
    workspace: checked from inside the search itself."""
    import search_jobs
    seen = []
    original = wc.WorldCatClient.search_isbn

    def spy(self, isbn):
        running = [w for w in search_jobs._workspaces.values() if w.searching]
        seen.append(everything_in_session(app) + repr(running) + repr([vars(w.job) for w in running]))
        return original(self, isbn)
    monkeypatch.setattr(wc.WorldCatClient, "search_isbn", spy)
    submit(open_login(app), AUTHORIZATION, PASSWORD)
    assert not app.exception and app.session_state["completed"]
    assert seen and not any(PASSWORD in text or AUTHORIZATION in text for text in seen)


def test_blank_login_is_refused_without_connecting(app, tmp_path):
    submit(open_login(app), "", "")
    assert "Enter both" in app.error[0].value
    assert not (tmp_path / "yaz.log").exists()  # WorldCat was never contacted


def test_collection_overlap_section_and_report_need_no_more_requests(app, tmp_path, monkeypatch):
    """The overlap section and report come from the finished search: no new OCLC requests."""
    import io
    from openpyxl import load_workbook
    import overlap
    from spreadsheet_processor import WORLDCAT_HEADERS
    shared = tmp_path / "shared.mrc"
    shared.write_bytes(worldcat_record("222", [ISBN], [
        ("HUL", "Harvard Univ Libr"), ("HVL", "Harvard Law"), ("YUS", "Yale Univ Libr", "US", "CT"),
        ("J9U", "National Library of Israel"), ("BLX", "British Libr", "GB", None)], title="Origins"))
    monkeypatch.setenv("FAKE_YAZ_HITS", json.dumps({ISBN: [str(shared)], "0299284948": [str(shared)]}))
    app.run()
    app.radio[0].set_value("OCLC WorldCat").run()
    app.file_uploader[0].upload("books.csv", f"Title,ISBN\nOrigins,{ISBN}\nOrigins again,{ISBN}\n".encode(),
                                "text/csv").run()
    next(b for b in app.button if b.label == "Search WorldCat").click().run()
    submit(app, AUTHORIZATION, PASSWORD)
    assert not app.exception and not app.error
    log = tmp_path / "yaz.log"
    searches = log.read_text().count("CMD find")
    assert searches == 1                                   # one ISBN, searched once

    assert "Collection Overlap Analysis" in [h.value for h in app.subheader]
    completed = app.session_state["completed"]
    result = completed["overlap"]
    assert result.total_books == 1                          # two rows, one book
    assert [(i.symbol, i.books) for i in result.institutions] == [("BLX", 1), ("J9U", 1), ("YUS", 1)]
    tables = [t.value for t in app.dataframe if "Institution" in t.value.columns]
    na_table, world_table = tables
    assert list(na_table["Institution"]) == ["Yale Univ Libr"]
    assert list(world_table["Institution"]) == ["British Libr", "National Library of Israel", "Yale Univ Libr"]
    assert list(world_table["Overlap"]) == [100.0] * 3
    assert any("**1** distinct book" in m.value for m in app.markdown)
    assert [b.label for b in app.get("download_button")] == ["Download overlap report",
                                                              "Download Excel file"]
    report = load_workbook(io.BytesIO(overlap.report_workbook(result)))   # what the button builds
    assert report.sheetnames == ["Worldwide Institutions"]
    assert [r[1] for r in report.active.iter_rows(min_row=2, values_only=True)] == ["BLX", "J9U", "YUS"]

    # The main download is unchanged: the four WorldCat columns, then the uploaded columns.
    main = load_workbook(io.BytesIO(completed["output"])).active
    assert [c.value for c in main[1]] == list(WORLDCAT_HEADERS) + ["Title", "ISBN"]

    app.run()                                              # showing the results (and the downloads) again
    assert not app.exception
    assert log.read_text().count("CMD find") == searches   # ... sends nothing to OCLC
    assert "Collection Overlap Analysis" in [h.value for h in app.subheader]


def test_overlap_section_with_no_other_holders(app):
    submit(open_login(app), AUTHORIZATION, PASSWORD)       # the fixture's book: Harvard only
    assert "Collection Overlap Analysis" in [h.value for h in app.subheader]
    assert any("no overlap to show" in i.value for i in app.info)


def search_both(app, monkeypatch):
    """Run a Both search, keeping every workbook the page builds."""
    import search_jobs
    built, original = [], search_jobs.render_groups

    def keep(*args, **kwargs):
        output = original(*args, **kwargs)
        built.append(output[0])
        return output
    monkeypatch.setattr(search_jobs, "render_groups", keep)
    app.run()
    app.radio[0].set_value("Both").run()
    app.file_uploader[0].upload("books.csv", f"Title,ISBN\nOrigins,{ISBN}\n".encode(), "text/csv").run()
    next(b for b in app.button if b.label == "Search NLI and WorldCat").click().run()
    submit(app, AUTHORIZATION, PASSWORD)
    return built


def test_nli_results_can_be_downloaded_if_worldcat_fails(app, monkeypatch):
    """In a Both search, the NLI file is offered once NLI is done, and stays if WorldCat then fails."""
    import io
    from openpyxl import load_workbook
    from spreadsheet_processor import OUTPUT_HEADERS

    def broken(self, isbn):
        raise RuntimeError("connection dropped")
    monkeypatch.setattr(wc.WorldCatClient, "search_isbn", broken)
    built = search_both(app, monkeypatch)
    assert "unexpected error" in app.error[0].value
    button = next(b for b in app.get("download_button") if b.label == "Download NLI results")
    assert button.proto.ignore_rerun                       # clicking it does not stop the search
    assert any("Its results can be downloaded here" in c.value for c in app.caption)
    (nli_file,) = built
    sheet = load_workbook(io.BytesIO(nli_file)).active
    assert [c.value for c in sheet[1]] == list(OUTPUT_HEADERS) + ["Title", "ISBN"]


def test_early_nli_download_is_removed_when_both_finish(app, monkeypatch):
    built = search_both(app, monkeypatch)
    assert not app.exception and not app.error
    assert len(built) == 2                                 # the NLI-only file, then the combined one
    labels = [b.label for b in app.get("download_button")]
    assert "Download NLI results" not in labels and labels[-1] == "Download Excel file"


def slow_nli(monkeypatch, seconds):
    """Make each NLI search take a while, and count them."""
    from nli_client import NO, NliClient, SearchResult
    searched = []

    def slow(self, isbn):
        time.sleep(seconds)
        searched.append(isbn)
        return SearchResult(NO)
    monkeypatch.setattr(NliClient, "search_isbn", slow)
    return searched


def start_nli_search(app, isbns, timeout):
    app.run()
    rows = "".join(f"Book,{isbn}\n" for isbn in isbns)
    app.file_uploader[0].upload("books.csv", f"Title,ISBN\n{rows}".encode(), "text/csv").run()
    with pytest.raises(RuntimeError, match="timed out"):    # the page stops while the search runs on
        next(b for b in app.button if b.label == "Search NLI").click().run(timeout=timeout)


def test_a_page_rerun_does_not_stop_the_search(app, monkeypatch):
    """A rerun (what Streamlit does when the browser reconnects) used to stop a long
    search; now the search goes on, and the rerun page shows its progress again."""
    import search_jobs
    searched = slow_nli(monkeypatch, 1.0)
    start_nli_search(app, [ISBN, "9780306406157"], timeout=0.5)
    workspace = search_jobs.workspace(app.session_state["workspace"])
    assert workspace.searching                            # still going after the page stopped
    app.run()                                             # the "reconnected" page
    assert not app.exception and not app.error
    assert app.session_state["completed"]["counts"]["NLI"]
    assert sorted(searched) == sorted([ISBN, "9780306406157"])  # each ISBN searched once
    assert [b.label for b in app.get("download_button")] == ["Download Excel file"]
    assert app.session_state["completed"]["counts"]["NLI"] == {"No": 2}


def test_the_search_is_named_in_the_page_address(app, monkeypatch):
    slow_nli(monkeypatch, 0)
    app.run()
    app.file_uploader[0].upload("books.csv", f"Title,ISBN\nBook,{ISBN}\n".encode(), "text/csv").run()
    next(b for b in app.button if b.label == "Search NLI").click().run()
    assert app.query_params["run"] == app.session_state["workspace"]  # what a reloaded tab finds it by


def test_a_reloaded_tab_finds_its_search_again(app, monkeypatch):
    """A reload starts a new session; the token in the address leads back to the search."""
    searched = slow_nli(monkeypatch, 1.0)
    start_nli_search(app, [ISBN], timeout=0.3)
    token = app.session_state["workspace"]

    reloaded = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)
    reloaded.query_params["run"] = token
    reloaded.run()                                        # no file uploaded in the new session
    assert not reloaded.exception
    assert reloaded.session_state["workspace"] == token
    assert reloaded.session_state["completed"]["counts"]["NLI"]
    assert [b.label for b in reloaded.get("download_button")] == ["Download Excel file"]
    assert searched == [ISBN]

    other = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60).run()  # another person's tab
    assert other.session_state["workspace"] != token and "completed" not in other.session_state
