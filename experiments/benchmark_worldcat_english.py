"""Option A (exploratory): the production rule, using only English-cataloged records.

A record's language of cataloging is MARC 040 $b (e.g. "eng", "fre", "tur").
This is the language the RECORD is written in -- not the language of the book
(008/35-37, 041) and not where the holding libraries are. NLI, for example,
catalogs in English; many Québec libraries catalog in French ("fre") and
Mexican libraries in Spanish ("spa"). An English-cataloged record is therefore
NOT evidence that its holders are in North America.

OCLC: "Historically in WorldCat the absence of subfield ǂb in field 040 has
indicated that English is the language of cataloging." So a record with no
040 $b is treated as English (and flagged in the notes); `--strict-040b`
excludes such records instead.

Rule: exactly production's `evaluate` (Harvard / NLI / other libraries,
holdings pooled across records listing the ISBN), but given only the
English-cataloged records. Records in other cataloging languages are left
out of the decision, and the notes say what they would have added, so a
"No" that exists only because records were left out is easy to spot.

Run:  .venv/bin/python experiments/benchmark_worldcat_english.py BOOKS.xlsx
"""
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import worldcat_experiment as ex  # noqa: E402
from worldcat_experiment import MethodRow, Method, wc  # noqa: E402

UNIQUE = "Unique among English-cataloged records"
SHARED = "Shared on English-cataloged records"
REVIEW = "Review"
CATEGORY = {wc.UNIQUE: UNIQUE, wc.SHARED: SHARED, wc.REVIEW: REVIEW}


def cataloging_language(marc):
    """040 $b, lower-cased; '' when absent."""
    return next((v.strip().lower() for v in marc.subfields("040", "b") if v.strip()), "")


def is_english(language, strict=False):
    return language == "eng" or (language == "" and not strict)


def _others(record):
    skip = {s.upper() for s in wc.HARVARD_SYMBOLS + wc.NLI_SYMBOLS}
    return [s for s in record.symbols if s not in skip]


def classify_row(row, options):
    plan = row.plan
    if not plan.isbns:
        return MethodRow("Review", REVIEW, ex.missing_isbn_row(plan))
    strict = options.get("strict_040b", False)
    english, excluded, assumed = [], [], []
    for p in row.matching:
        language = cataloging_language(p.marc)
        (english if is_english(language, strict) else excluded).append((p, language or "none"))
        if language == "" and not strict:
            assumed.append(p.record.oclc_number or "?")
    records = [p.record for p, _ in english]
    result = wc.evaluate(records, wc.HARVARD_SYMBOLS, wc.NLI_SYMBOLS, [p.record for p in row.unmatched],
                         row.problems, row.blockers, row.isbn_count)
    if not records and excluded and not row.blockers and not row.problems:
        result.status = wc.REVIEW
        result.reason = ("No English-cataloged record lists this ISBN (only: "
                         + ", ".join(f"OCLC {p.record.oclc_number} [{lang}]" for p, lang in excluded) + ")")
    lines = wc.result_notes(result, wc.HARVARD_SYMBOLS, wc.NLI_SYMBOLS)
    if row.matching:
        lines.append(f"English-cataloged records: {len(english)} of {len(row.matching)}"
                     + (f" (no 040 $b, assumed English: OCLC {', '.join(assumed)})" if assumed else ""))
    hidden = []
    for p, language in excluded:
        others = _others(p.record)
        holders = "holdings not fully read" if wc._unreadable(p.record) else f"{len(p.record.symbols)} holders"
        lines.append(f"Left out: OCLC {p.record.oclc_number} [{language}], {holders}"
                     + (f", {len(others)} other libraries: {', '.join(others[:8])}" if others else ""))
        hidden += [s for s in others if s not in result.others]
    if hidden and result.other_libraries != "Yes":
        lines.append(f"WARNING: left-out records list {len(set(hidden))} other libraries not on English records")
    if plan.invalid:
        lines.append("The ISBN cell also contains an invalid ISBN")
    out = MethodRow(result.other_libraries, CATEGORY[result.status], "\n".join(lines),
                    ex.harvard_url([p for p, _ in english] or row.matching, wc.HARVARD_SYMBOLS))
    out.languages = Counter(lang for _, lang in english + excluded) if row.matching else Counter()
    out.assumed = len(assumed)
    out.hidden = bool(hidden) and result.other_libraries != "Yes"
    return out


def stats(rows, pooled):
    languages = Counter()
    for r in rows.values():
        languages.update(getattr(r, "languages", {}))
    return {
        "matching records by 040 $b (none = absent)": dict(languages.most_common()),
        "records with no 040 $b (treated as English)": sum(getattr(r, "assumed", 0) for r in rows.values()),
        "rows with more than one matching record": sum(1 for p in pooled.values() if len(p.matching) > 1),
        "rows whose 'No'/'Review' ignores other libraries on left-out records": sum(
            1 for r in rows.values() if getattr(r, "hidden", False)),
    }


METHOD = Method("english", ("WorldCat Other Libraries (English Records)", "WorldCat English Records Notes"),
                (UNIQUE, SHARED, REVIEW), classify_row, stats)


def add_arguments(parser):
    parser.add_argument("--strict-040b", action="store_true",
                        help="leave out records with no 040 $b instead of treating them as English")


if __name__ == "__main__":
    ex.run(METHOD, extra_args=add_arguments)
