# Library Catalog ISBN Search

Checks the books on your list against two library catalogs:

- **National Library of Israel (NLI):** does NLI hold the book?
- **OCLC WorldCat:** which institutions report a holding on the book's WorldCat records? The app checks for NLI, for any other institution worldwide, and for any other institution in North America.

Upload a spreadsheet, choose which catalogs to search (**NLI** is selected by default; you can also choose **OCLC WorldCat** or **Both**), and download a copy of your spreadsheet with new columns at the front. The rest of your spreadsheet is unchanged.

### NLI columns

| Column | What it shows |
|---|---|
| **NLI Match** | **Yes**, **No**, or **Review** |
| **NLI Notes** | **Yes:** the book's title in NLI (click it to open the NLI record). **No:** left blank. **Review:** the reason to check by hand. |

### WorldCat columns

| Column | The question it answers |
|---|---|
| **WorldCat NLI Match** | Does WorldCat list NLI as a holder? |
| **WorldCat Other Holdings (Worldwide)** | Does any institution other than Harvard and NLI hold the book? |
| **WorldCat Other Holdings (North America)** | Does any institution in the US, Canada, or Mexico, other than Harvard, hold the book? |
| **WorldCat Notes** | The details behind the answers (see below). Click the cell to open the WorldCat record. |

The first three columns answer **Yes** (at least one such holder is listed), **No** (the holdings were read in full and none is listed), or **Review** (the app could not tell).

**WorldCat Notes** lists, in this order:
1. for Review, the reason;
2. the matched title and OCLC number (or a list, if several records match);
3. the number of holding institutions, whether Harvard and NLI were found, the other holders, and, for qualifying unique books, a line saying so;
4. the North America part: the other holders in North America (with state or province), the number of holders outside North America by country, and, for North American unique books, a line saying so.

"WorldCat NLI Match" comes **only from WorldCat**. It can differ from the NLI search: NLI's own catalog and its WorldCat holdings are not always in step.

### Colors

Only the new columns are colored. Your original columns keep their formatting.

| Column | Yes | No | Review |
|---|---|---|---|
| NLI Match | Green | Red | Yellow |
| WorldCat NLI Match | Green | Red | Yellow |
| WorldCat Other Holdings (Worldwide) | Green (shared) | Red (qualifying unique) | Yellow |
| WorldCat Other Holdings (North America) | Green (shared in North America) | Red (North American unique) | Yellow |
| WorldCat Notes | not colored | | |

If Harvard's holding is **not confirmed**, both "Other Holdings" columns are yellow, whatever they say, and the notes say "Harvard: NOT confirmed".

## Opening the app

Go to **[librarysearch.streamlit.app](https://librarysearch.streamlit.app)** in any web browser.

If the page says the app has gone to sleep, click the button to wake it up and wait a minute for it to start.

## Using the app

1. **Choose the catalogs** to search: NLI, OCLC WorldCat, or Both.
2. **Upload** an Excel (`.xlsx`) or `.csv` file.
3. **Check the selections:** worksheet, header row (the row with column names), and ISBN column. The app usually picks these correctly. It then tells you how many book rows it found.
4. Click **Search**. For WorldCat (or Both), a login window opens: enter the OCLC cataloging authorization and password, then click **Log in and search**. The window closes and the progress is shown on the page. NLI takes about 1 second per ISBN. WorldCat is slower (roughly 1–2 seconds per ISBN) because it is searched more cautiously.
5. Review the summary, then click **Download Excel file**. After a WorldCat search you can also click **Download overlap report** (see [Collection overlap analysis](#collection-overlap-analysis)).

**Interruptions:** the search runs on the server, so it continues if the connection drops or the page is reloaded. Reopening the page address (ending in `?run=…`) shows its progress or results for up to 6 hours; don't share that address. If a catalog stops responding, the search resumes by itself. **Stop search** stops it; click **Search** again to continue. Books already checked are never searched again. Only an app restart loses the search.

**About the OCLC login:** the app asks for it every time you search WorldCat and never saves it. See [OCLC login and security](#oclc-login-and-security).

## NLI results

- **Yes:** NLI has a catalog record with this ISBN, and the record shows that NLI holds a copy.
- **No:** NLI's catalog has no record with this ISBN. NLI may still own the book under a record without an ISBN (common for older imprints) or with a mistyped one. **WorldCat NLI Match** often catches these.
- **Review:** the app could not decide. Check the NLI Notes. Common reasons:
  - the ISBN is missing or invalid
  - the connection to NLI failed (a failed search is never reported as "No")
  - NLI has a record but shows no copy on the shelf (often an e-book)
  - the record found does not list this exact ISBN (possibly a different edition)

## WorldCat results

### How holders are counted

Every book on the list is expected to be held by Harvard, but the app still checks that WorldCat lists Harvard. It reads the holding institutions on every WorldCat record that lists the book's ISBN. If several records list it (for example, duplicate records), their holdings are combined. Each institution is counted once, as one of:

- **Harvard:** any Harvard OCLC symbol: `HUL` (most Harvard libraries) or a Harvard library with its own symbol, such as `HVL` (Law), `HFL` (Fine Arts), `DDO` (Dumbarton Oaks), `BHA` (Divinity), and `HMS` (Countway). See *For maintainers* for the full list.
- **NLI:** OCLC symbol `J9U`.
- **Other holders:** every other symbol, including vendors (such as East View or Ingram), museums, and OCLC test accounts.

For North America, WorldCat also gives each holder's country, as OCLC's two-letter code. The app uses only that code, never the institution's name. North America means the **US, Canada, and Mexico**. US territories such as Guam have their own codes and are not included.

### Unique: worldwide and in North America

These are this project's definitions, not a claim that Harvard has the only copy:

- **Qualifying unique:** Harvard holds the book, no institution other than Harvard and/or NLI does, and the holdings were read in full.
- **North American unique:** Harvard holds the book, no other institution in the US, Canada, or Mexico does, and the holdings and every holder's country were read in full. NLI is outside North America.

| Holders listed in WorldCat | NLI Match | Other Holdings (Worldwide) | Other Holdings (North America) | Worldwide group | North America group |
|---|---|---|---|---|---|
| Harvard only | No | No | No | **Qualifying unique** | **North American unique** |
| Harvard + NLI | Yes | No | No | **Qualifying unique** | **North American unique** |
| Harvard + a library in Turkey | No | Yes | No | Shared holdings | **North American unique** |
| Harvard + a US, Canadian, or Mexican library | No | Yes | Yes | Shared holdings | Shared holdings in North America |
| Harvard not listed | From the holdings | From the holdings | From the holdings | Review | Review |
| Anything uncertain | Review where uncertain | Review where uncertain | Review where uncertain | Review (unless sharing is proven) | Review (unless sharing is proven) |

**Yes** needs only proof, so if another holder is listed, the book is shared even if some other holdings could not be read. **No** requires the full holdings. Anything uncertain is **Review**.

A WorldCat record that lists **no holders at all** (often a duplicate record that nobody has attached holdings to) counts as having none. It does not make the result Review.

### Review

Common reasons:
- Harvard's holding is not confirmed: no Harvard symbol among the holders. Harvard's holding may be missing from WorldCat.
- No OCLC record lists this ISBN.
- The holdings could not be fully read: a holding lacks an institution symbol, the record is too large to send, or it is deleted or unreadable.
- The records found do not list this exact ISBN (possibly a related edition).
- WorldCat returned more than 10 records for this ISBN.
- The connection failed or the login was rejected. (A failed search is never reported as "no record found"; search again later.)
- The ISBN is missing or invalid.
- North America only: a holder has no usable country code, so it could be in North America.
- NLI's symbol is not configured (see *For maintainers*), so non-Harvard holders cannot be sorted.

When only the North America result is Review, the notes explain why in a line starting "North America: Review:".

### The summary

After a WorldCat search, the app shows:
- **Worldwide:** **Qualifying Unique**, **Shared Holdings**, and **Review**. Every book is in exactly one of these, so they add up to 100%.
- **North America:** **North American Unique**, **Shared Holdings in North America**, and **Review**, which also add up to 100%.
- **NLI reported in WorldCat**, counted separately. These books also appear in the groups above.

All percentages are out of **all book rows processed**.

### How to read "unique"

- It covers the WorldCat records that list this ISBN. **Other editions**, translations, or reprints of the work may be held elsewhere. It is **not** WorldCat.org's "editions in libraries" figure, which this app does not try to reproduce.
- Institutions are told apart by their OCLC symbol, not their name. The result is only as good as the lists of Harvard and NLI symbols. A symbol not on those lists counts as another holder, even if its name looks like Harvard or NLI; the notes flag such names with "Check:".
- It counts **institutions**, not copies.
- NLI **not** being reported in WorldCat does not mean NLI lacks the book. Use the NLI search for that.
- Holdings that could not be read **never** produce a unique result. (A record that lists no holders is not a reading problem: it counts as having none.)

## Collection overlap analysis

After a WorldCat search, the app shows the **Top 5 North American** (US, Canada, and Mexico) and **Top 5 worldwide** institutions holding the most of the same books as Harvard. Harvard's own libraries are left out; NLI, vendors, and other holders are included.

- **Books:** rows with the same ISBN count as one book; rows without a valid ISBN are left out.
- **Books Shared:** how many of those books the institution holds on a WorldCat record that lists the book's ISBN (once per book; other editions are not counted).
- **Overlap:** Books Shared ÷ the number of books. Only confirmed holdings count, so books that could not be fully checked may make the figures a little low.
- Institutions are told apart by OCLC symbol. A holder without one clear country code is "Unknown" and left out of the North American ranking.

**Download overlap report** gives an Excel file with one worksheet listing every institution that holds at least one of the books: Rank, Symbol, Library, Country, State/Province, North America, Books Shared, and % of Harvard Books. To see only North American institutions, filter the **North America** column to **Yes**.

Both come from the records the search already retrieved, so neither sends anything to OCLC.

## Good to know

- ISBN-10 and ISBN-13 are both accepted, with or without hyphens.
- A cell may contain several ISBNs, separated by `,`, `;`, `/`, or line breaks.
  - **NLI:** the book is **Yes** if any of them is found.
  - **WorldCat:** the holdings for all of them are combined, as for one ISBN.
- ISBNs separated only by spaces, or with extra text such as `ISBN 978…` or `978… (pbk.)`, are treated as invalid. Remove the extra text before uploading.
- The same book listed twice is searched only once.
- The app searches by ISBN only. Books without an ISBN go to Review.

## Troubleshooting

| Problem | What to do |
|---|---|
| The app is asleep or will not load | Click the button to wake it up and wait a minute. If it still does not load, reload the page. |
| Many rows say "Connection timeout" or "Could not connect" | The catalog may be busy or down. Wait a few minutes, then click **Search** again. (OCLC lists routine maintenance as usually Sunday, 2–6 a.m.) |
| "OCLC rejected the login" | The authorization or password is wrong or expired. Check it and try again. |
| "WorldCat searching is paused" | OCLC rejected the login 3 times in this browser session. The app stops trying, so the account is not locked by repeated guesses. Check the login, then reload the page. |
| Garbled text in the preview (CSV files) | Open **CSV options** and try another encoding. For Hebrew, try Windows-1255. |

---

## For maintainers

- **Code:**
  - `app.py`: the interface.
  - `search_jobs.py`: background searches, automatic resume, and per-tab results kept on the server (found again by the `?run=` token).
  - `nli_client.py`: NLI connection and matching rules. It also holds the shared `yaz-client` session and MARC parser.
  - `worldcat_z3950.py`: WorldCat connection, holdings parsing, and classification.
  - `spreadsheet_processor.py`: reading and writing spreadsheets.
  - `overlap.py`: the collection overlap analysis and its report, built from the WorldCat results (`WorldCatRow.records`).
  - `isbn_utils.py`: ISBN checks.
- **NLI connection:** Z39.50 at `nli.alma.exlibrisgroup.com:1921/972NNL_INST`, with the public login `z39`/`z39`, driven through `yaz-client`. No API key is needed. If YAZ is not on your `PATH`, set `NLI_YAZ_CLIENT=/path/to/yaz-client`.
- **Rule for NLI "Yes":** a returned record lists the ISBN in MARC 020 $a and has an 852 $b holdings field.
- **WorldCat connection:** OCLC Z39.50 Cataloging at `zcat.oclc.org:210/OLUCWorldCat`. The app logs in with the OCLC cataloging authorization and password (sent as Z39.50 idPass user ID and password). It searches Bib-1 use attribute 7 (ISBN) with the ISBN-13; the ISBN-10 is searched only if the ISBN-13 finds nothing. (In a live test of 205 ISBNs, both forms always returned the same records, so searching both only downloaded every record twice.) It retrieves each hit separately as USMARC with element set `FA` (all holdings). It requests UTF-8 and falls back to decoding MARC-8.
- **Rule for WorldCat** (`evaluate()` in `worldcat_z3950.py`):
  - Only records that list the ISBN in their own 020 $a count as matches.
  - Holdings come from the MARC **948** fields: `$a` is the country, `$b` the state or province, `$c` the OCLC symbol, and `$d` the institution name. Symbols are deduplicated, ignoring case. Institutions are identified by `$c` only.
  - Holdings of all matching records (and of all ISBNs in one cell) are pooled. Each symbol is Harvard if it is in `HARVARD_SYMBOLS`, else NLI if it is in `NLI_SYMBOLS` (currently `J9U`), else another library.
  - "Complete" means everything was read in full: every hit retrieved, every search completed, and every matching record readable. A record with no 948 fields lists no holders and counts as complete, with zero holders. A record's holdings count as not fully read when it has a 948 missing `$c`, is 99,000 bytes or more (OCLC caps records at 105,000 bytes), is reported by OCLC as too large, or is deleted or unreadable.
  - **WorldCat NLI Match:** Yes if an NLI symbol is listed. No if complete and none is listed (and `NLI_SYMBOLS` is set, or there are no non-Harvard holders). Otherwise Review.
  - **WorldCat Other Holdings (Worldwide):** Yes if another symbol is listed (and `NLI_SYMBOLS` is set). No if complete and none is listed. Otherwise Review.
  - **Qualifying unique:** a Harvard symbol and Other Holdings (Worldwide) = No. **Shared holdings:** a Harvard symbol and Other Holdings (Worldwide) = Yes. **Review:** everything else.
  - **WorldCat Other Holdings (North America)** (`_north_america()`): each non-Harvard symbol's country is its 948 `$a`, if it is one two-letter code across all records (missing, malformed, or conflicting = unknown). Yes if any symbol is in `NORTH_AMERICA` (`US`, `CA`, `MX`). No if every record's holdings were read, no country is unknown, and no 948 without a symbol (`$c`) could be in North America. Otherwise Review. **North American unique** and **Shared holdings in North America** need a Harvard symbol, as above.
  - The result object also exposes `harvard_holding_confirmed`, `nli_holding_confirmed`, `other_holding_institutions`, `other_libraries_count` (None when not reliable), and `holdings_complete`.
- **Institution symbols** (`worldcat_z3950.py`; not secrets):
  - `HARVARD_SYMBOLS`: `HUL`, `BHA`, `DDO`, `HCH`, `HFL`, `HMS`, `HMZ`, `HTV`, `HVL`, `MHUAM`, and `SQD`: every current symbol in Harvard Library's "Alma to OCLC Symbol Mapping" (staff wiki, current as of 2021), except the administrative `SYS`. Symbols retired into `HUL` (such as `HLS`, `HHG`, and `HMY`) are left out on purpose: if one still appears, it counts as another holder and the notes flag it with "Check:".
  - `NLI_SYMBOLS = ("J9U",)`. `J9U` is listed for the National Library of Israel, Jerusalem, in OCLC's [directory of members](https://www.oclc.org/en/contacts/libraries.html), and is also NLI's code in VIAF. Live searches confirmed it: NLI catalog records carry the OCLC numbers of WorldCat records that list `J9U`. **Do not add `NLI`:** that OCLC symbol belongs to Nobles County Library in Minnesota. If `NLI_SYMBOLS` is left empty, any book with a non-Harvard holder goes to Review instead of risking a wrong answer.
- **Read-only:** `worldcat_z3950.ALLOWED_COMMANDS` lists the only `yaz-client` commands the app may send. Any other command, such as `update`, `itemorder`, or `xmles` (Extended Services), is refused before it reaches OCLC. The app never changes WorldCat records or holdings.
- **Pacing (WorldCat):** one connection per run, 1 second between lookups, a 60-second timeout per request, and at most 3 attempts per lookup. After 5 failed searches in a row, the run stops. A rejected login stops WorldCat searching immediately. A failed search is never reported as "no record found".

### OCLC login and security

The app **never stores the OCLC login**. It does not read it from Streamlit secrets, environment variables, or files, and there is nothing to configure. Instead:

- **Each WorldCat search asks for the login** in a pop-up window. Both fields are masked, and browsers are asked not to save them.
- **The login is checked with OCLC first**, before any searching. A wrong login is reported at once. After 3 rejected logins in one browser session, WorldCat searching pauses (reload the page to try again), so repeated guesses do not get the account locked.
- **The login is held only during that one search.** It exists only inside the search's WorldCat connection, which closes when the search ends. The typed values are deleted from Streamlit's server-side session as soon as they are read. `yaz-client` receives them on its standard input (not its command line) and exits when the search ends. The login is never written to session state, logs, files, or the spreadsheet. Python cannot overwrite memory in place, so the values may linger in the server's memory until it is reused.
- **Results, not logins, are remembered** for up to 6 hours, so a repeated search skips ISBNs already checked. Continuing a stopped WorldCat search needs the login again.

**Limits to know about:**
- **The connection to OCLC is not encrypted.** OCLC's Z39.50 service on port 210 is a plain connection, and OCLC's documentation does not mention an encrypted option. The login therefore crosses the internet unencrypted each time the app logs in, as with any Z39.50 cataloging client. The connection from your browser to the app is encrypted (HTTPS).
- **The app is public.** Anyone with the link can open the login window, but no one can search WorldCat without the login. Consider restricting who can view the app in Streamlit's sharing settings, if your plan allows.

Never commit the login, put it in code, or paste it into issues, chats, or screenshots. If it is exposed, ask OCLC to reset the password.

### Other maintenance notes

- **Tests:** `.venv/bin/pip install -r requirements-dev.txt`, then `.venv/bin/python -m pytest`. Tests run offline, and WorldCat is tested with mock MARC records and a fake `yaz-client`. Add `NLI_LIVE_TESTS=1` to also query NLI. There is no automated live WorldCat test.
- **Hosting:** Streamlit Community Cloud, with YAZ installed via `packages.txt`.
  - **Official:** [librarysearch.streamlit.app](https://librarysearch.streamlit.app), deployed from [hljd/library-catalog-isbn-search](https://github.com/hljd/library-catalog-isbn-search). This is the link to give library staff.
  - Check changes locally (see below) before pushing to `hljd`, since every push updates the official app.
- **Running locally** (for development; needs YAZ: `brew install yaz` or `sudo port install yaz`):
  ```bash
  git clone https://github.com/hljd/library-catalog-isbn-search.git
  cd library-catalog-isbn-search
  python3 -m venv .venv
  .venv/bin/pip install -r requirements.txt
  .venv/bin/streamlit run app.py
  ```
  Use `.venv/bin/streamlit` as shown; a different Python (such as Anaconda) may have an older Streamlit or be missing packages. If you move or rename the folder, rebuild the environment (`.venv` records its own location): `python3 -m venv --clear .venv`, then run the `pip install` line again.
- **Known limits:**
  - Formulas in an uploaded sheet are not adjusted for the inserted columns.
  - More than 20 NLI records, or more than 10 WorldCat records, for one ISBN goes to review.
  - WorldCat results cover the records for the ISBN, not other editions (see [How to read "unique"](#how-to-read-unique)).
  - Not yet verified against the live OCLC service:
    - the exact text of OCLC's login-rejection and "record too large" responses
    - whether OCLC accepts UTF-8 negotiation
    - whether records near the size limit lose 948 fields silently
- **References:**
  - [NLI catalog search](https://www.nli.org.il/en/search?projectName=NLI): for checking Review rows by hand.
  - [NLI services for librarians](https://www.nli.org.il/en/at-your-service/librarians): NLI's Z39.50 connection details.
  - [OCLC Z39.50 Cataloging configuration guide](https://help.oclc.org/Metadata_Services/Z3950_Cataloging/Get_started_with_the_OCLC_Z3950_Cataloging_service/Configuration_guide_for_OCLC_Z39.50_Cataloging) and [search tips](https://help.oclc.org/Metadata_Services/Z3950_Cataloging/Use_Z39.50_Cataloging/Search_tips_for_OCLC_Z39.50_Cataloging): host, element sets, and the 948 holdings field.
