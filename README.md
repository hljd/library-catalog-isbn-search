# Library Catalog ISBN Search

Checks the books on your list against two library catalogs:

- **National Library of Israel (NLI):** is the book held by NLI?
- **OCLC WorldCat:** is Harvard the only institution reporting a holding on the book's WorldCat records?

Upload a spreadsheet, choose which catalogs to search (**NLI** is selected by default; you can also choose **OCLC WorldCat** or **Both**), and download a copy of your spreadsheet with new columns at the front. The rest of your spreadsheet is unchanged.

### NLI columns

| Column | What it shows |
|---|---|
| **NLI Match** | **Yes**, **No**, or **Manual review** |
| **NLI Notes** | **Yes:** the book's title in NLI (click it to open the NLI record). **No:** left blank. **Manual review:** the reason to check by hand. |

### WorldCat columns

| Column | What it shows |
|---|---|
| **WorldCat Status** | **Harvard only**, **Shared holdings**, or **Manual review** (see [WorldCat results](#worldcat-results)) |
| **WorldCat Notes** | **Manual review:** the reason first. Then the matched title and OCLC number (or a list, if several records match); **Holding libraries:** the number of different institutions reporting a holding (left out when unknown); whether Harvard's holding was found; and the other holding institutions. Click the cell to open the WorldCat record. |

Only the new columns are colored, each catalog's by its own result. Your original columns keep their formatting.

| Color | NLI | WorldCat |
|---|---|---|
| Green | Yes | Harvard only |
| Red | No | Shared holdings |
| Yellow | Manual review | Manual review |

## Opening the app

Go to **[librarysearch.streamlit.app](https://librarysearch.streamlit.app)** in any web browser.

If the page says the app has gone to sleep, click the button to wake it up and wait a minute for it to start.

## Using the app

1. **Choose the catalogs** to search: NLI, OCLC WorldCat, or Both.
2. **Upload** an Excel (`.xlsx`) or `.csv` file.
3. **Check the selections:** worksheet, header row (the row with column names), and ISBN column. The app usually picks these correctly. It then tells you how many book rows it found.
4. Click **Search** and keep the page open. NLI takes about 1 second per ISBN. WorldCat is slower (a few seconds per ISBN) because it is searched more cautiously.
5. Review the summary, then click **Download Excel file**.

If the search is interrupted, click **Search** again. Books already checked are not searched again.

If the app says *WorldCat searching has not been configured yet*, the OCLC login has not been set up (see [For maintainers](#configuring-oclc-credentials)). NLI searching still works.

## NLI results

- **Yes:** NLI has a catalog record with this ISBN, and the record shows that NLI holds a copy.
- **No:** NLI's catalog has no record with this ISBN.
- **Manual review:** the app could not decide. Check the NLI Notes. Common reasons:
  - the ISBN is missing or invalid
  - the connection to NLI failed (a failed search is never reported as "No")
  - NLI has a record but shows no copy on the shelf (often an e-book)
  - the record found does not list this exact ISBN (possibly a different edition)

## WorldCat results

Every book on the list is expected to be held by Harvard. The WorldCat search asks whether **Harvard is the only institution reporting a holding on the WorldCat records for the book's ISBN**. If several records list the ISBN (for example duplicate records), their holdings are combined.

| WorldCat Status | Meaning |
|---|---|
| **Harvard only** | Every institution reporting a holding is Harvard, and all holdings were read in full. |
| **Shared holdings** | Harvard and at least one other institution report a holding, on the same record or on different records for this ISBN. |
| **Manual review** | The app could not decide. The reason is the first line of the WorldCat Notes. |

Common reasons for **Manual review**:
- No WorldCat record lists this ISBN.
- No recognized Harvard symbol is among the holding institutions. Harvard may use another symbol, or its holding may be missing from WorldCat.
- The holdings could not be fully read: the record has no holdings information, a holding lacks an institution symbol, the record is too large to send, or it is deleted or unreadable.
- The records found do not list this exact ISBN (possibly a related edition).
- WorldCat returned more than 10 records for this ISBN.
- The connection failed or the login was rejected. (A failed search is never reported as "no record found"; search again later.)
- The ISBN is missing or invalid.

The summary after a WorldCat search shows how many books are Harvard only, Shared holdings, and Manual Review. Percentages are out of **all book rows processed**, so they add up to 100%.

**How to read "Harvard only":**
- It covers the WorldCat records that list this ISBN. **Other editions**, translations, or reprints of the work may be held elsewhere. It is **not** WorldCat.org's "editions in libraries" figure, which this app does not try to reproduce.
- Every symbol in `OCLC_HARVARD_SYMBOLS` counts as Harvard, so the result is only as good as that list.
- It counts **institutions**, not copies. One institution may hold several copies.
- Missing or incomplete holdings **never** produce "Harvard only". They go to Manual Review.

## Good to know

- ISBN-10 and ISBN-13 are both accepted, with or without hyphens.
- A cell may contain several ISBNs, separated by `,` `;` `/` or line breaks.
  - **NLI:** the book is **Yes** if any of them is found.
  - **WorldCat:** the holdings for all of them are combined, as for one ISBN.
- ISBNs separated only by spaces, or with extra text such as `ISBN 978…` or `978… (pbk.)`, are treated as invalid. Remove the extra text before uploading.
- The same book listed twice is searched only once.
- The app searches by ISBN only. Books without an ISBN go to Manual Review.

## Troubleshooting

| Problem | What to do |
|---|---|
| The app is asleep or will not load | Click the button to wake it up and wait a minute. If it still does not load, reload the page. |
| Many rows say "Connection timeout" or "Could not connect" | The catalog may be busy or down. Wait a few minutes, then click **Search** again. (OCLC lists routine maintenance as usually Sunday, 2–6 a.m.) |
| "WorldCat rejected the login" | The OCLC authorization or password is wrong or expired. Ask the app's maintainer to check the settings. |
| "WorldCat searching has not been configured yet" | The OCLC settings have not been added. NLI searching still works. |
| Garbled text in the preview (CSV files) | Open **CSV options** and try another encoding. For Hebrew, try Windows-1255. |

---

## For maintainers

- **Code:**
  - `app.py`: the interface.
  - `nli_client.py`: NLI connection and matching rules. It also holds the shared `yaz-client` session and MARC parser.
  - `worldcat_z3950.py`: WorldCat connection, holdings parsing, and classification.
  - `spreadsheet_processor.py`: reading and writing spreadsheets.
  - `isbn_utils.py`: ISBN checks.
- **NLI connection:** Z39.50 at `nli.alma.exlibrisgroup.com:1921/972NNL_INST`, with the public login `z39`/`z39`, driven through `yaz-client`. No API key is needed. If YAZ is not on your `PATH`, set `NLI_YAZ_CLIENT=/path/to/yaz-client`.
- **Rule for NLI "Yes":** a returned record lists the ISBN in MARC 020 $a and has an 852 $b holdings field.
- **WorldCat connection:** OCLC Z39.50 Cataloging at `zcat.oclc.org:210/OLUCWorldCat`. The app logs in with the OCLC cataloging authorization and password (sent as Z39.50 idPass user ID and password). It searches Bib-1 use attribute 7 (ISBN), with both the ISBN-13 and ISBN-10 forms, and retrieves each hit separately as USMARC with element set `FA` (all holdings). It requests UTF-8 and falls back to decoding MARC-8.
- **Rule for WorldCat:**
  - Only records that list the ISBN in their own 020 $a count as matches.
  - Holdings come from the MARC **948** fields: `$c` is the OCLC symbol and `$d` the institution name. Symbols are deduplicated, ignoring case.
  - Holdings of all matching records (and of all ISBNs in one cell) are pooled. Harvard symbols are set with `OCLC_HARVARD_SYMBOLS` (default `HUL`); all of them count as Harvard.
  - **Shared holdings:** a Harvard symbol plus any other symbol in the pooled holdings. This stands even if something else could not be read.
  - **Harvard only:** only Harvard symbols, and everything was read in full: every hit retrieved, every search completed, and every matching record readable.
  - A record's holdings count as not fully read when it has no 948 fields, has a 948 missing `$c`, is 99,000 bytes or more (OCLC caps records at 105,000 bytes), is reported by OCLC as too large, or is deleted or unreadable.
  - **Manual Review:** everything else (`evaluate()` in `worldcat_z3950.py`).
- **Read-only:** `worldcat_z3950.ALLOWED_COMMANDS` lists the only `yaz-client` commands the app may send. Any other command, such as `update`, `itemorder`, or `xmles` (Extended Services), is refused before it reaches OCLC. The app never changes WorldCat records or holdings.
- **Pacing (WorldCat):** one connection per run, 1 second between lookups, a 60-second timeout per request, and at most 3 attempts per lookup. After 5 failed searches in a row, the run stops. A rejected login stops WorldCat searching immediately. A failed search is never reported as "no record found".

### Configuring OCLC credentials

The app reads `OCLC_AUTHORIZATION`, `OCLC_PASSWORD`, and optionally `OCLC_HARVARD_SYMBOLS` from **Streamlit secrets** first, then from **environment variables**. There is deliberately no form in the app for entering them. The values are never displayed, logged, or written to the output spreadsheet. Neither value may contain spaces.

**Local development**, option A (Streamlit secrets file):
```bash
cp .streamlit/secrets.toml.example .streamlit/secrets.toml
# Edit .streamlit/secrets.toml and fill in the real values.
# .gitignore excludes it; check with: git check-ignore .streamlit/secrets.toml
```

**Local development**, option B (environment variables, for this terminal session only):
```bash
read -r OCLC_AUTHORIZATION   # type the value; it is not saved in shell history
read -rs OCLC_PASSWORD       # type the password; it is not shown
export OCLC_AUTHORIZATION OCLC_PASSWORD
.venv/bin/streamlit run app.py
```

**Streamlit Community Cloud:** open the app's dashboard, then **⋮ → Settings → Secrets**. Paste the lines from `.streamlit/secrets.toml.example` with the real values, and save. The app restarts with the new values. The official app is the only deployment that should hold the OCLC credentials; don't set up other deployments with them.

Never commit `.streamlit/secrets.toml`, put the values in code, or paste them into issues, chats, or screenshots. If they are exposed, ask OCLC to reset the password.

### Checklist: first test of the real OCLC connection

Do this right after adding the credentials to the official app, before telling staff that WorldCat searching is available. (Alternatively, run the app locally with the credentials first; see *Running locally* below.)

1. Configure the credentials as described above. Choose **OCLC WorldCat**. The "not configured" message should disappear, and the caption should show the Harvard symbols.
2. Upload a small list (5–10 rows) that includes:
   - a book you know is held only by Harvard
   - a widely held book
   - an ISBN not in WorldCat (e.g. `9780000000002`)
   - an invalid ISBN
3. Check that the login works. A "WorldCat rejected the login" message means the authorization or password is wrong. Try the authorization number without hyphens, if it had them.
4. For each row, open the linked WorldCat record and compare:
   - the OCLC number and title
   - the holding institutions in the notes, against what you see in Record Manager or Connexion
5. Confirm that **948 holdings actually arrive**. If every found book shows "WorldCat returned no holdings (MARC 948)", element set `FA` is not being honored for this account. Contact OCLC.
6. Check Harvard's symbols in the notes of your known Harvard books. Add any other Harvard symbols to `OCLC_HARVARD_SYMBOLS`.
7. Check the widely held book: expect *Shared holdings*, or *Manual review* with a "too large" note.
8. Check the diacritics in titles. Garbled titles suggest a character-set problem.
9. Search **Both** on the same list, and confirm that the NLI columns match an NLI-only run.

### Other maintenance notes

- **Tests:** `.venv/bin/pip install -r requirements-dev.txt`, then `.venv/bin/python -m pytest`. Tests run offline, and WorldCat is tested with mock MARC records and a fake `yaz-client`. Add `NLI_LIVE_TESTS=1` to also query NLI. There is no automated live WorldCat test.
- **Hosting:** Streamlit Community Cloud, with YAZ installed via `packages.txt`.
  - **Official:** [librarysearch.streamlit.app](https://librarysearch.streamlit.app), deployed from [hljd/library-catalog-isbn-search](https://github.com/hljd/library-catalog-isbn-search). This is the link to give library staff, and the only deployment with the OCLC credentials.
  - Check changes locally (see below) before pushing to `hljd`, since every push updates the official app.
- **Running locally** (for development; needs YAZ: `brew install yaz` or `sudo port install yaz`):
  ```bash
  git clone https://github.com/hljd/library-catalog-isbn-search.git
  cd library-catalog-isbn-search
  python3 -m venv .venv
  .venv/bin/pip install -r requirements.txt
  .venv/bin/streamlit run app.py
  ```
  Use `.venv/bin/streamlit` as shown; a different Python (such as Anaconda) may not have the required packages.
- **Known limits:**
  - Formulas in an uploaded sheet are not adjusted for the inserted columns.
  - More than 20 NLI records, or more than 10 WorldCat records, for one ISBN goes to review.
  - WorldCat results cover the records for the ISBN, not other editions (see [How to read "Harvard only"](#worldcat-results)).
  - Not yet verified against the live OCLC service:
    - the exact text of OCLC's login-rejection and "record too large" responses
    - whether OCLC accepts UTF-8 negotiation
    - whether OCLC indexes ISBN-10 and ISBN-13 forms together
    - whether records near the size limit lose 948 fields silently
- **References:**
  - [NLI catalog search](https://www.nli.org.il/en/search?projectName=NLI): for checking Manual Review rows by hand.
  - [NLI services for librarians](https://www.nli.org.il/en/at-your-service/librarians): NLI's Z39.50 connection details.
  - [OCLC Z39.50 Cataloging configuration guide](https://help.oclc.org/Metadata_Services/Z3950_Cataloging/Get_started_with_the_OCLC_Z3950_Cataloging_service/Configuration_guide_for_OCLC_Z39.50_Cataloging) and [search tips](https://help.oclc.org/Metadata_Services/Z3950_Cataloging/Use_Z39.50_Cataloging/Search_tips_for_OCLC_Z39.50_Cataloging): host, element sets, and the 948 holdings field.
