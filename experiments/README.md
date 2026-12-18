# WorldCat scope experiments

Testing scripts for narrowing the WorldCat uniqueness check to North America. **They do not change the app.** The NLI search and the production WorldCat search are untouched.

| Script | What it decides |
|---|---|
| `benchmark_worldcat_baseline.py` | The production rule: any library other than Harvard and NLI (the app's **WorldCat Other Libraries**). |
| `benchmark_worldcat_north_america.py` | **Option B:** any *North American* library other than Harvard, using each holding's country (`948 $a`). |
| `benchmark_worldcat_english.py` | **Option A (exploratory):** the production rule, using only English-cataloged records (`040 $b eng`). |

All three use the production WorldCat client: the same login, searches, element set `FA`, pacing, retries, and limits. (Since the ISBN-10 change, that means one search per ISBN, plus an ISBN-10 search only when the ISBN-13 finds nothing.) They read the same records and differ only in how they classify them. None of them makes extra OCLC requests. `worldcat_experiment.py` holds the shared code.

## Running them

From the repository folder (needs YAZ, like the app):

```bash
.venv/bin/python experiments/benchmark_worldcat_north_america.py "path/to/books.xlsx"
.venv/bin/python experiments/benchmark_worldcat_english.py "path/to/books.xlsx"
.venv/bin/python experiments/benchmark_worldcat_baseline.py "path/to/books.xlsx"
```

- **Login:** each run asks for the OCLC authorization and password at a hidden prompt. They are never saved, never printed, and never read from files or environment variables, the same as in the app.
- **Spreadsheet settings:** the ISBN column and header row are picked as the app picks them. Override them with `--isbn-column F` (a letter or the header text), `--header-row 1`, or `--sheet NAME`.
- **Benchmark size:** `--limit 100` processes only the first 100 book rows. Use it for the 100/500/1,000 comparisons.
- **Baseline columns:** by default, each experiment also writes the baseline's columns and a **Compared with Baseline** column. Rows that differ from the baseline are highlighted in yellow. `--no-baseline` leaves them out.
- **Option B regions:** `--countries US,CA,MX` (the default). For example, `--countries US,CA` drops Mexico.
- **Option A, missing `040 $b`:** `--strict-040b` leaves out records with no `040 $b`. By default they are treated as English, as OCLC historically did.

### Searching once, comparing three times (recommended)

Each live run searches OCLC again. To compare the methods on *identical* data, and to avoid tripling the load on OCLC, search once and reuse the records:

```bash
.venv/bin/python experiments/benchmark_worldcat_north_america.py books.xlsx --save-records experiments/output/records.json
.venv/bin/python experiments/benchmark_worldcat_english.py books.xlsx --load-records experiments/output/records.json
.venv/bin/python experiments/benchmark_worldcat_baseline.py books.xlsx --load-records experiments/output/records.json
```

With `--load-records`, a script asks for no login and sends no requests. The records file contains bibliographic and holdings data only, never the login. Keep it in `experiments/output/`, which git ignores.

## Output

Results go to `experiments/output/` (not committed):

- `<file>_<method>_<date-time>.xlsx`: a copy of your spreadsheet with the method's columns at the left, the baseline's columns, and a **Benchmark summary** sheet.
- `<file>_<method>_<date-time>_summary.json`: the same summary, which is also printed at the end of the run.

**What the summary reports:**
- **Run:** rows processed and unique ISBNs.
- **Searches:** successful and failed searches; Z39.50 search and record-retrieval requests; connections (each one is a connect plus login); retries; and records with incomplete holdings.
- **Timing:**
  - connection and login
  - searches
  - record retrievals
  - deliberate pauses (the 1-second pacing between lookups, plus retry back-off)
  - parsing and classification, separately for each method
  - Excel export
  - total time, and averages per ISBN
- **Classification:** each method's categories, with percentages of all rows.
- **Comparison with the baseline:** how many rows changed, and in which direction (for example, `Baseline Yes → No`).
- **Option B:** the `948 $a` values seen, and a warning if no US/CA/MX codes appear. In that case, don't trust any "No".
- **Option A:** records by `040 $b`, records without it, and rows where a left-out record lists other libraries.

To compare methods, open the experiment's spreadsheet and filter **Compared with Baseline** for anything other than *Same*. For timing, compare the summaries: the network part is shared, so the per-method "parse + classify" lines show the real difference.

**Comparing timings fairly:**
- **Network time varies** with OCLC load and time of day. Compare runs made close together, or better, compare methods on one saved records file.
- **One connection per run.** The login is part of "connection + login", not the per-ISBN figures.
- **No caching between runs.** Each live run searches every ISBN again (the app's session cache doesn't apply). Order doesn't matter, apart from network variability.
- **Python start-up** is included in total elapsed (about a second).

## Classification rules

**Option B: `WorldCat North American Libraries`**

Holdings are pooled across all records that list the ISBN, as in production. Harvard symbols are set aside, and every other institution is counted once.

| Value | Meaning |
|---|---|
| **Yes** | At least one other institution's `948 $a` is US, CA, or MX. This alone is enough, even if other holdings are unclear. |
| **No** | Every holding was read, every institution has a usable country, and none of them is in North America. |
| **Review** | Anything else. |

- **Category:** *North American unique* means Harvard is confirmed and the value is No. *Held elsewhere in North America* means Harvard is confirmed and the value is Yes. Everything else is *Review*, including Harvard not confirmed.
- **Country codes:** `948 $a` holds OCLC's own two-letter codes. They are mostly ISO, but not all: `JA` = Japan, `CC` = China, `CH` = Taiwan, `SI` = Singapore, `MH` = Macau, `GU` = Guam. `US`, `CA` and `MX` mean what you'd expect. Guam and other territories are outside the default region.
- **Unknown location:** a missing, malformed (not two letters), or conflicting `948 $a` counts as unknown, never as "outside North America". Location is never guessed from the symbol or the name.
- **Holding without a symbol (`$c`):** it blocks "No" only if it could be in North America.

**Option A: `WorldCat Other Libraries (English Records)`**

This is the production rule applied only to records whose `040 $b` is `eng` (or absent). The notes list the records left out and any other libraries on them.

## Tests

`tests/test_experiments.py` (offline) covers:
- the example table in the request
- unknown, malformed, and conflicting countries
- incomplete holdings
- parallel French records
- request counting
- the records file
- that no login is ever stored
