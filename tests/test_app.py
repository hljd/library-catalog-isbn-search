"""The Streamlit page, run headless: NLI stays the default, and WorldCat
without credentials is reported calmly instead of breaking the app."""
import pytest
from streamlit.testing.v1 import AppTest

from conftest import ROOT


@pytest.fixture
def app(tmp_path, monkeypatch):
    fake = tmp_path / "yaz-client"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    monkeypatch.setenv("NLI_YAZ_CLIENT", str(fake))  # no real YAZ needed
    for key in ("OCLC_AUTHORIZATION", "OCLC_PASSWORD", "OCLC_HARVARD_SYMBOLS"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)                       # no .streamlit/secrets.toml here
    return AppTest.from_file(str(ROOT / "app.py"), default_timeout=30)


def test_nli_is_the_default(app):
    app.run()
    assert not app.exception
    assert app.title[0].value == "Library Catalog ISBN Search"
    assert app.radio[0].value == "National Library of Israel (NLI)"
    assert not app.info  # no WorldCat message for the NLI workflow


def test_worldcat_without_credentials_is_explained(app):
    app.run()
    app.radio[0].set_value("OCLC WorldCat").run()
    assert not app.exception and not app.error
    assert "not been configured" in app.info[0].value
    assert "NLI searching is still available" in app.info[0].value


def test_worldcat_with_credentials_shows_symbols_not_secrets(app):
    app.secrets["OCLC_AUTHORIZATION"] = "100999999"
    app.secrets["OCLC_PASSWORD"] = "Pa55-word"
    app.secrets["OCLC_HARVARD_SYMBOLS"] = "HUL, HLS"
    app.run()
    app.radio[0].set_value("Both").run()
    assert not app.exception and not app.info
    page = " ".join(str(e.value) for e in app.caption)
    assert "HUL, HLS" in page and "Pa55-word" not in page and "100999999" not in page


def test_statuses_are_title_case_on_screen(app):
    app.run()
    app.radio[0].set_value("OCLC WorldCat").run()
    legend = " ".join(str(e.value) for e in app.caption)
    assert "Harvard Only" in legend and "Shared Holdings" in legend and "Manual Review" in legend
