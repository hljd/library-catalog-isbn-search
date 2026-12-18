"""Option B: is Harvard the only NORTH AMERICAN holder of the WorldCat record?

Same retrieval as production (element set FA: one 948 per holding
institution). Each 948 gives $a country code, $b US state / Canadian
province, $c OCLC symbol, $d name. OCLC's documentation calls $a an "ISO
country code", but live data shows OCLC's own two-letter codes: mostly ISO
(US, CA, MX, GB, DE, IL ...) but e.g. JA = Japan, CC = China, CH = Taiwan,
SI = Singapore, MH = Macau, GU = Guam. US, CA and MX are as expected. Production keeps only $c and $d; this
reads $a too, so no extra OCLC requests are needed.

Rule (holdings pooled across the records that list the ISBN, as production):
* Harvard symbols are set aside (verified, as production).
* Every other institution, deduplicated by symbol, is North American if its
  948 $a is one of `--countries` (default US, CA, MX), outside North America
  if $a is another valid two-letter code, and UNKNOWN if $a is missing,
  malformed, or conflicting between records. Location is never guessed from
  the symbol or the name.
* WorldCat North American Libraries:
    Yes    -- at least one other North American institution is reported
              (enough on its own, even if other holdings are unclear);
    No     -- holdings complete, no unknown locations, none in North America;
    Review -- anything else.
* Category: North American unique (Harvard confirmed + No), Held elsewhere
  in North America (Harvard confirmed + Yes), or Review (everything else,
  including Harvard not confirmed).
A 948 without a symbol ($c) only blocks "No" if it could be in North America
(its $a is a North American or unusable code).

Run:  .venv/bin/python experiments/benchmark_worldcat_north_america.py BOOKS.xlsx
"""
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import worldcat_experiment as ex  # noqa: E402
from worldcat_experiment import MethodRow, Method, wc  # noqa: E402

NORTH_AMERICA = ("US", "CA", "MX")
UNIQUE = "North American unique"
ELSEWHERE = "Held elsewhere in North America"
REVIEW = "Review"
COUNTRY_CODE = re.compile(r"[A-Z]{2}")
MAX_NAMED = 10


def country_code(value):
    """A usable two-letter OCLC country code from 948 $a, or '' (never guessed)."""
    value = (value or "").strip().upper()
    return value if COUNTRY_CODE.fullmatch(value) else ""


@dataclass
class Institution:
    symbol: str
    name: str = ""
    countries: set = field(default_factory=set)   # usable codes seen
    raw_countries: set = field(default_factory=set)  # anything else seen in $a
    states: set = field(default_factory=set)

    @property
    def country(self):
        """The one usable country, or '' when missing, malformed or conflicting."""
        return next(iter(self.countries)) if len(self.countries) == 1 and not self.raw_countries else ""


def holdings(parsed_records):
    """Pool 948s: ({symbol: Institution}, [unsymboled (country, name)], {oclc: count})."""
    institutions, unsymboled = {}, []
    for p in parsed_records:
        for subs in p.marc.data_fields("948"):
            get = lambda code: next((v.strip() for c, v in subs if c == code and v.strip()), "")
            symbol, raw_country = get("c").upper(), get("a")
            code = country_code(raw_country)
            if not symbol:
                unsymboled.append((code, get("d")))
                continue
            inst = institutions.setdefault(symbol, Institution(symbol))
            inst.name = inst.name or get("d")
            if code:
                inst.countries.add(code)
            else:
                inst.raw_countries.add(raw_country or "(missing)")
            if get("b"):
                inst.states.add(get("b").upper())
    return institutions, unsymboled


def _unreadable(record):
    """Production's test, except a 948 without $c is judged by its country here."""
    if record.problem:
        return f"OCLC {record.oclc_number or '?'}: {record.problem}"
    if not record.holdings_fields:
        return f"OCLC {record.oclc_number}: no holdings field (MARC 948); not treated as zero holdings"
    return ""


def _label(inst):
    place = inst.country + (f"-{'/'.join(sorted(inst.states))}" if inst.states else "")
    details = ", ".join(x for x in (inst.name, place) if x)
    return f"{inst.symbol} ({details})" if details else inst.symbol


def _list(insts):
    parts = [_label(i) for i in insts[:MAX_NAMED]]
    if len(insts) > MAX_NAMED:
        parts.append(f"+{len(insts) - MAX_NAMED} more")
    return ", ".join(parts)


def classify_row(row, options):
    """One spreadsheet row (its ISBNs pooled) -> MethodRow."""
    plan = row.plan
    if not plan.isbns:
        return MethodRow(REVIEW, REVIEW, ex.missing_isbn_row(plan))
    region = {c.upper() for c in options.get("countries") or NORTH_AMERICA}
    harvard_set = {s.upper() for s in wc.HARVARD_SYMBOLS}
    records = [p.record for p in row.matching]
    institutions, unsymboled = holdings(row.matching)
    harvard = [s for s in institutions if s in harvard_set]
    others = [i for s, i in institutions.items() if s not in harvard_set]
    in_region = [i for i in others if i.country in region]
    outside = [i for i in others if i.country and i.country not in region]
    unknown = [i for i in others if not i.country]
    unsymboled_risky = [(c, n) for c, n in unsymboled if not c or c in region]
    unreadable = [why for why in map(_unreadable, records) if why]
    complete = (bool(records) and not unreadable and not row.problems and not row.blockers
                and not unknown and not unsymboled_risky)

    value = "Yes" if in_region else ("No" if complete else "Review")
    these = "this ISBN" if row.isbn_count == 1 else "these ISBNs"
    reason = ""
    if harvard and value == "Yes":
        category = ELSEWHERE
    elif harvard and value == "No":
        category = UNIQUE
    else:
        category = REVIEW
        if row.blockers:
            reason = "; ".join(row.blockers)
        elif row.problems:
            reason = "An OCLC record could not be retrieved: " + "; ".join(row.problems)
        elif not records and row.unmatched:
            reason = (f"WorldCat returned {len(row.unmatched)} record(s), but none lists {these} in its own "
                      "ISBN field (MARC 020 $a); possibly a related edition")
        elif not records:
            reason = f"No OCLC record found for {these}"
        elif unreadable:
            reason = "Holdings could not be fully read: " + "; ".join(unreadable)
        elif not harvard:
            reason = (f"Harvard's holding is not confirmed: no recognized Harvard symbol "
                      f"({', '.join(wc.HARVARD_SYMBOLS)}), so this is not a North American unique holding")
        elif unknown:
            reason = (f"{len(unknown)} holding institution(s) have no usable country (948 $a): "
                      + _list(unknown) + "; they could be in North America")
        else:
            reason = (f"{len(unsymboled_risky)} holding(s) have no institution symbol (948 $c) and no "
                      "location outside North America")

    lines = [reason] if reason else []
    if len(records) == 1:
        lines.append(f"{wc._short(records[0].title)} (OCLC {records[0].oclc_number})")
    elif records:
        lines.append(f"{len(records)} OCLC records list this ISBN: "
                     + ", ".join(r.oclc_number or "?" for r in records))
    elif row.unmatched:
        lines.append("Records returned: " + ", ".join(p.record.oclc_number or "?" for p in row.unmatched))
    if records:
        lines.append(f"Harvard: confirmed ({', '.join(harvard)})" if harvard else "Harvard: NOT confirmed")
        region_name = "/".join(sorted(region))
        if in_region:
            more = "" if complete else " or more"
            lines.append(f"Other {region_name} libraries ({len(in_region)}{more}): {_list(in_region)}")
        elif value == "No":
            lines.append(f"Other {region_name} libraries: none reported")
        if outside:
            by_country = Counter(i.country for i in outside)
            nli = [i.symbol for i in outside if i.symbol in {s.upper() for s in wc.NLI_SYMBOLS}]
            lines.append(f"Outside {region_name}: {len(outside)} ("
                         + ", ".join(f"{c} {n}" for c, n in by_country.most_common(8))
                         + (", …" if len(by_country) > 8 else "") + ")"
                         + (f"; includes NLI ({', '.join(nli)})" if nli else ""))
        if unknown and not reason.startswith(f"{len(unknown)} holding"):
            lines.append(f"No usable country (948 $a): {_list(unknown)}")
        if unsymboled:
            lines.append(f"Holdings without a symbol (948 $c): {len(unsymboled)}"
                         + (f", {len(unsymboled_risky)} possibly in {region_name}" if unsymboled_risky else
                            ", all outside the region"))
        if category == UNIQUE:
            lines.append(f"North American unique: no other library in {region_name}; other editions not checked")
    if plan.invalid:
        lines.append("The ISBN cell also contains an invalid ISBN")
    result = MethodRow(value, category, "\n".join(lines), ex.harvard_url(row.matching, wc.HARVARD_SYMBOLS))
    result.country_values = Counter(c for i in others for c in (i.countries or i.raw_countries))
    result.unknown_count = len(unknown)
    return result


def stats(rows, pooled):
    countries = Counter()
    for r in rows.values():
        countries.update(getattr(r, "country_values", {}))
    return {
        "948 $a values seen (institutions, top 25)": dict(countries.most_common(25)),
        "distinct 948 $a values": len(countries),
        "rows with institutions lacking a usable country": sum(1 for r in rows.values()
                                                               if getattr(r, "unknown_count", 0)),
        "check": ("OK: North American codes present" if any(c in NORTH_AMERICA for c in countries)
                  else "WARNING: no US/CA/MX codes seen; check the 948 $a format before trusting 'No'"),
    }


METHOD = Method("north-america", ("WorldCat North American Libraries", "WorldCat North America Notes"),
                (UNIQUE, ELSEWHERE, REVIEW), classify_row, stats)


def add_arguments(parser):
    parser.add_argument("--countries", type=lambda v: tuple(c.strip().upper() for c in v.split(",") if c.strip()),
                        default=NORTH_AMERICA,
                        help="comma-separated OCLC country codes (948 $a) that count as the region (default: US,CA,MX)")


if __name__ == "__main__":
    ex.run(METHOD, extra_args=add_arguments)
