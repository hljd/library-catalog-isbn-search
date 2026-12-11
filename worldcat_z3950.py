"""ISBN lookups in OCLC WorldCat over Z39.50, with institutional holdings.

Purpose
-------
Every book on the uploaded list is expected to be held by Harvard. For each
ISBN we ask, from the holdings WorldCat reports on the matching
bibliographic record(s):

* WorldCat NLI Match: does the National Library of Israel report a holding?
* Other libraries: does any institution other than Harvard and NLI?

A book is a *qualifying unique holding* (our project's operational
definition, not a claim about copies worldwide) when Harvard's holding is
confirmed and the complete holdings show no institution other than Harvard
and/or NLI.

How it works
------------
* Connection: OCLC's Z39.50 Cataloging service (zcat.oclc.org:210, database
  OLUCWorldCat), logged in with an OCLC cataloging authorization and password
  that staff type in for each search (see `login`). They are never read from
  secrets, environment variables or files, and never stored.
* The yaz-client driving code (one long-lived process per batch, command
  markers, timeouts) is reused from `nli_client.YazSession`.
* Records are requested as USMARC with element set ``FA`` ("all holdings").
  OCLC then lists one MARC 948 field per holding institution:
  $a country, $b state/province, $c OCLC symbol, $d institution name.
  Institutions are told apart by symbol ($c) only, never by name.
* Each hit is retrieved separately (``show N``), so one oversized or broken
  record cannot hide the others, and is flagged instead of being guessed at.

Strictly read-only
------------------
Only the commands in `ALLOWED_COMMANDS` can be sent. Extended Services
(record or holdings updates, item orders) are never used; any attempt to send
another command raises an error before anything reaches OCLC.

What a result means
-------------------
Holdings are pooled across every WorldCat record that lists the ISBN (and,
for a cell with several ISBNs, across all of them). Each of the two questions
is answered Yes, No or Review: "Yes" needs only proof (the symbol is
reported); "No" needs complete, reliable holdings; anything else is Review.
Unknown is never turned into No.

The summary category (`status`) is Qualifying unique, Shared holdings or
Review (see `evaluate`). This is about the records for this ISBN, not
every edition of the work, and one holding institution does not mean one
physical copy. Missing or incomplete holdings are never read as zero holdings.
NLI's absence from WorldCat says nothing about NLI's own catalog, which the
separate NLI search checks.
"""
import logging
import os
import re
import time
from dataclasses import dataclass, field

from isbn_utils import equivalent, isbn10, isbn13
from nli_client import SearchError, YazSession, _isbns_in, find_yaz_client, parse_marc

LOG = logging.getLogger(__name__)

# Connection settings published by OCLC (not secrets).
HOST = "zcat.oclc.org"
PORT = 210
DATABASE = "OLUCWorldCat"
ISBN_ATTRIBUTE = "1=7"   # Bib-1 "ISBN" use attribute.
ELEMENT_SET = "FA"       # full record with ALL holdings (948 fields)

# Tuning defaults: deliberately conservative (OCLC documents no rate limits).
CONNECT_TIMEOUT = 30
COMMAND_TIMEOUT = 60        # FA records of widely held books can be large
REQUEST_GAP_SECONDS = 1.0   # pause between lookups on one connection
RETRY_DELAYS = (5, 15)      # => up to 3 attempts per lookup
MAX_RECORDS = 10            # more hits than this => Review

# ISO 2709 cannot describe a record longer than 99,999 bytes, and OCLC caps
# records at 105,000 bytes. A record this close to the limit may have been
# cut short (holdings dropped), so its holdings are not trusted.
OVERSIZE_BYTES = 99_000

RECORD_URL = "https://search.worldcat.org/title/{}"

# OCLC institution symbols that count as Harvard (not secret). Add Harvard's
# other symbols here once the list is confirmed, e.g. ("HUL", "HLS").
HARVARD_SYMBOLS = ("HUL",)

# OCLC institution symbols that count as the National Library of Israel.
# J9U is listed for "National Library of Israel, Jerusalem" in OCLC's
# directory of members (oclc.org/en/contacts/libraries.html), and is also
# NLI's code in VIAF. Note that the symbol "NLI" belongs to a different
# library (Nobles County Library, Minnesota), so it must NOT be added here.
# Add any other verified NLI symbols. If this is left empty, NLI cannot be
# told apart from other libraries, and affected books go to Review.
NLI_SYMBOLS = ("J9U",)

# Answers in the two Yes/No/Review columns.
YES, NO, UNSURE = "Yes", "No", "Review"

# Summary categories (mutually exclusive; not exported as a column).
UNIQUE = "Qualifying unique"   # Harvard confirmed; only Harvard and/or NLI
SHARED = "Shared holdings"     # Harvard confirmed; another library too
REVIEW = "Review"              # anything else; the reason is in the notes
CATEGORIES = (UNIQUE, SHARED, REVIEW)

# Names that suggest Harvard or NLI. Used only to add a "check this symbol"
# note: an unlisted symbol is always counted as another library.
LOOKALIKE_NAMES = re.compile(r"harvard|national\s+library\s+of\s+israel|jewish\s+national", re.I)

# The only yaz-client commands this module may send. Nothing here can
# modify WorldCat: no "update", "itemorder", "xmles" or "adm-*" commands.
ALLOWED_COMMANDS = frozenset({
    "authentication", "negcharset", "open", "format", "elements", "set_marcdump", "find", "show",
})
OVERSIZE_DIAGNOSTICS = {"16", "17"}  # Bib-1: record too large / exceeds message size

MAX_LISTED_OTHERS = 25        # institution symbols listed in one notes cell
MAX_NAMED_OTHERS = 5          # of those, how many also show the institution name
MAX_LISTED_CANDIDATES = 5
MAX_TITLE_LENGTH = 150


# --------------------------------------------------------------------------
# Login (credentials are never stored, logged, displayed or exported)
# --------------------------------------------------------------------------

class LoginFormatError(ValueError):
    """What was typed cannot be a valid login. Messages never include it."""


@dataclass(frozen=True)
class WorldCatConfig:
    authorization: str = field(repr=False)
    password: str = field(repr=False)
    harvard_symbols: tuple = HARVARD_SYMBOLS
    nli_symbols: tuple = NLI_SYMBOLS

    def __str__(self):  # never reveal credentials, even by accident
        return f"WorldCatConfig(harvard_symbols={self.harvard_symbols}, nli_symbols={self.nli_symbols})"

    __repr__ = __str__


def login(authorization, password, harvard_symbols=HARVARD_SYMBOLS, nli_symbols=NLI_SYMBOLS):
    """Build the settings for one search from what staff typed.

    Only the format is checked here; OCLC checks the login itself when
    WorldCatClient.connect() runs.
    """
    authorization, password = (authorization or "").strip(), (password or "").strip()
    if not authorization or not password:
        raise LoginFormatError("Enter both the OCLC authorization and the password.")
    if any(ch.isspace() for ch in authorization + password):
        # yaz-client separates the login fields with spaces.
        raise LoginFormatError("The authorization and password cannot contain spaces.")
    return WorldCatConfig(authorization, password, tuple(harvard_symbols), tuple(nli_symbols))


# --------------------------------------------------------------------------
# MARC interpretation
# --------------------------------------------------------------------------

def decode_marc(raw, leader):
    """Leader/09 'a' means UTF-8; anything else is MARC-8 (OCLC's default)."""
    if len(leader) > 9 and leader[9] == "a":
        return raw.decode("utf-8", "replace")
    try:
        from pymarc.marc8 import marc8_to_unicode
        return marc8_to_unicode(raw, hide_utf8_warnings=True)
    except Exception:
        return raw.decode("latin-1")


@dataclass
class Holding:
    symbol: str   # 948 $c, upper-cased
    name: str     # 948 $d (may be empty)


@dataclass
class WorldCatRecord:
    oclc_number: str
    title: str
    isbns: set
    holdings: list = field(default_factory=list)  # one Holding per 948 with $c
    holdings_fields: int = 0     # number of 948 fields
    incomplete: bool = False     # some 948 has no $c (an unidentified holder)
    problem: str = ""            # set when the holdings cannot be trusted
    issue: str = ""              # the same, in a few words (for record lines)
    size: int = 0                # record length in bytes

    @property
    def url(self):
        return RECORD_URL.format(self.oclc_number)

    @property
    def symbols(self):
        """Distinct holding symbols, in record order."""
        return list(dict.fromkeys(h.symbol for h in self.holdings))

    def name_of(self, symbol):
        return next((h.name for h in self.holdings if h.symbol == symbol and h.name), "")


def _clean_title(marc):
    title = " ".join(marc.subfields("245", "a") + marc.subfields("245", "b"))
    title = re.sub(r"\s+", " ", title).strip().rstrip(" /:;,=.").strip()
    return re.sub(r"\s+([:;])", r"\1", title) or "(no title)"


def oclc_number(marc):
    """OCLC number from 001 (e.g. 'ocm12345678', 'ocn…', 'on…', or digits),
    falling back to 035 $a '(OCoLC)12345678'."""
    match = re.fullmatch(r"(?:ocm|ocn|on)?0*(\d+)", (marc.control("001") or "").strip())
    if match:
        return match.group(1)
    for value in marc.subfields("035", "a"):
        match = re.fullmatch(r"\(OCoLC\)(?:ocm|ocn|on)?0*(\d+)", value.strip())
        if match:
            return match.group(1)
    return ""


def summarize_record(marc, size=0):
    """Interpret one parsed MARC record (see WorldCatRecord)."""
    record = WorldCatRecord(oclc_number(marc), _clean_title(marc),
                            _isbns_in(marc.subfields("020", "a")), size=size)
    for subs in marc.data_fields("948"):
        record.holdings_fields += 1
        symbol = next((v.strip().upper() for c, v in subs if c == "c" and v.strip()), "")
        if not symbol:
            record.incomplete = True
            continue
        name = next((v.strip() for c, v in subs if c == "d" and v.strip()), "")
        record.holdings.append(Holding(symbol, name))
    if not record.oclc_number:
        record.problem = "the record has no OCLC number (MARC 001/035)"
        record.issue = "no OCLC number"
    elif marc.leader[5:6] == "d":
        record.problem = "the record is marked as deleted"
        record.issue = "deleted record"
    elif size >= OVERSIZE_BYTES:
        record.problem = (f"the record is very large ({size:,} bytes, near OCLC's size limit), "
                          "so its holdings may be truncated")
        record.issue = "record too large; holdings may be cut off"
    elif not record.holdings_fields:
        record.issue = "no holdings field (948)"
    elif record.incomplete:
        record.issue = "a holding has no institution symbol (948 $c)"
    return record


def records_from_bytes(data):
    """Parse one `show` response. Returns (records, problem_or_empty)."""
    try:
        parsed = parse_marc(data, decode=decode_marc)
    except (ValueError, IndexError) as exc:
        if len(data) >= OVERSIZE_BYTES:
            return [], "the record was too large to read reliably"
        return [], f"the MARC record could not be read ({str(exc).rstrip('.')})"
    if not parsed:
        return [], "no MARC data was received"
    lengths, pos = [], 0
    for _ in parsed:  # record lengths, to detect oversized records
        while data[pos:pos + 1] in (b"\n", b"\r", b" "):
            pos += 1
        length = int(data[pos:pos + 5])
        lengths.append(length)
        pos += length
    return [summarize_record(m, n) for m, n in zip(parsed, lengths)], ""


# --------------------------------------------------------------------------
# Classification
# --------------------------------------------------------------------------

@dataclass
class WorldCatResult:
    status: str                                    # UNIQUE / SHARED / REVIEW
    records: list = field(default_factory=list)    # records listing the ISBN (020 $a)
    unmatched: list = field(default_factory=list)  # records returned that do not list it
    problems: list = field(default_factory=list)   # hits that could not be retrieved or read
    harvard: list = field(default_factory=list)    # Harvard symbols reported (pooled)
    nli: list = field(default_factory=list)        # NLI symbols reported (pooled)
    others: list = field(default_factory=list)     # all other symbols reported (pooled)
    holding_count: int | None = None               # distinct symbols; None if unknown
    nli_in_worldcat: str = UNSURE                  # column "WorldCat NLI Match"
    other_libraries: str = UNSURE                  # column "WorldCat Other Libraries"
    holdings_complete: bool = False                # every holding read, nothing failed
    reason: str = ""                               # why Review
    blocker: str = ""      # the search itself was not completed (failure, too many hits)
    failed: bool = False   # the search failed: retry later, never cache

    @property
    def harvard_holding_confirmed(self):
        return bool(self.harvard)

    @property
    def nli_holding_confirmed(self):
        return bool(self.nli)

    @property
    def other_holding_institutions(self):
        return list(self.others)

    @property
    def other_libraries_count(self):
        """Distinct other libraries, or None if that number is not reliable."""
        return len(self.others) if self.holdings_complete and self.other_libraries != UNSURE else None


def _unreadable(record):
    """Why this record's holdings cannot be fully trusted ('' if they can)."""
    if record.problem:
        return f"OCLC {record.oclc_number or '?'}: {record.problem}"
    if not record.holdings_fields:
        return (f"OCLC {record.oclc_number}: no holdings field (MARC 948); "
                "not treated as zero holdings")
    if record.incomplete:
        return f"OCLC {record.oclc_number}: some holdings (MARC 948) lack an institution symbol ($c)"
    return ""


def _symbols(values):
    return {str(v).strip().upper() for v in values if str(v).strip()}


def evaluate(records, harvard_symbols, nli_symbols=NLI_SYMBOLS, unmatched=(), problems=(),
             blockers=(), isbn_count=1):
    """Pool the holdings of `records` and answer the two columns.

    Each holding symbol is Harvard (`harvard_symbols`), else NLI
    (`nli_symbols`), else another library. For each column, "Yes" needs only
    proof (such a symbol is reported, even if other holdings could not be
    read); "No" needs completeness (every record's holdings read in full, no
    unretrievable hits, no failed searches) and, for a non-Harvard holder,
    knowing which symbols are NLI's. Anything else is "Review".

    Category (`status`):
    * Qualifying unique -- Harvard confirmed and Other libraries is "No".
    * Shared holdings   -- Harvard confirmed and Other libraries is "Yes".
    * Review            -- everything else (including Harvard not
      confirmed), with the reason.
    """
    harvard_set, nli_set = _symbols(harvard_symbols), _symbols(nli_symbols)
    nli_set -= harvard_set
    pooled = list(dict.fromkeys(s for r in records for s in r.symbols))
    harvard = [s for s in pooled if s in harvard_set]
    nli = [s for s in pooled if s in nli_set]
    others = [s for s in pooled if s not in harvard_set and s not in nli_set]
    unreadable = [why for why in map(_unreadable, records) if why]
    complete = bool(records) and not unreadable and not problems and not blockers
    # Without NLI symbols, any non-Harvard holder might be NLI.
    sortable = bool(nli_set) or not others

    if nli:
        nli_answer = YES
    elif complete and sortable:
        nli_answer = NO
    else:
        nli_answer = UNSURE
    if others and nli_set:
        other_answer = YES
    elif complete and not others:
        other_answer = NO
    else:
        other_answer = UNSURE

    result = WorldCatResult(REVIEW, list(records), list(unmatched), list(dict.fromkeys(problems)),
                            harvard, nli, others, len(pooled) if complete else None,
                            nli_answer, other_answer, complete)
    these = "this ISBN" if isbn_count == 1 else "these ISBNs"
    if harvard and other_answer == YES:
        result.status = SHARED
    elif harvard and other_answer == NO:
        result.status = UNIQUE
    elif blockers:
        result.reason = "; ".join(blockers)
    elif problems:
        result.reason = "A WorldCat record could not be retrieved: " + "; ".join(result.problems)
    elif not records and unmatched:
        result.reason = (f"WorldCat returned {len(unmatched)} record(s), but none lists {these} in its own "
                         "ISBN field (MARC 020 $a); possibly a related edition")
    elif not records:
        result.reason = f"No WorldCat record found for {these}"
    elif unreadable:
        result.reason = "Holdings could not be fully read: " + "; ".join(unreadable)
    elif not harvard:
        result.reason = (f"Harvard's holding is not confirmed: no recognized Harvard symbol "
                         f"({', '.join(harvard_symbols)}) among the {len(pooled)} holding institution(s), "
                         "so this is not a qualifying unique holding")
    else:  # Harvard confirmed, complete, but NLI's symbols are unknown
        result.reason = (f"NLI's OCLC symbol is not configured (NLI_SYMBOLS), so the {len(others)} "
                         "non-Harvard holding institution(s) cannot be sorted into NLI and other libraries")
    return result


def classify(isbn, records, harvard_symbols, problems=(), nli_symbols=NLI_SYMBOLS):
    """Classify one ISBN from the records retrieved for it.

    Only records listing the ISBN (or its ISBN-10/13 form) in their own ISBN
    field (020 $a) count; others are kept for the notes. `problems` describes
    hits that could not be retrieved or read.
    """
    matching = [r for r in records if any(equivalent(isbn, x) for x in r.isbns)]
    unmatched = [r for r in records if r not in matching]
    return evaluate(matching, harvard_symbols, nli_symbols, unmatched, problems)


def blocked(reason, failed=False):
    """A result for a search that could not be completed."""
    return WorldCatResult(REVIEW, reason=reason, blocker=reason, failed=failed)


# --------------------------------------------------------------------------
# yaz-client session (read-only)
# --------------------------------------------------------------------------

class AuthenticationError(SearchError):
    def __init__(self):
        super().__init__("WorldCat rejected the login. Check the OCLC authorization and "
                         "password settings", retryable=False)


class WorldCatSession(YazSession):
    LABEL = "WorldCat"

    def __init__(self, executable, config, connect_timeout=CONNECT_TIMEOUT, command_timeout=COMMAND_TIMEOUT):
        super().__init__(executable, connect_timeout, command_timeout)
        self.config = config

    def _environment(self):
        # Private HOME: yaz-client reads no personal rc file and writes no history.
        return {**os.environ, "HOME": self.workdir}

    def command(self, text, timeout=None):
        verb = text.split(" ", 1)[0]
        if verb not in ALLOWED_COMMANDS:
            raise ValueError(f"Refusing to send {verb!r}: WorldCat access is read-only.")
        return super().command(text, timeout)

    def _redact(self, text):
        for secret in (self.config.password, self.config.authorization):
            if secret:
                text = text.replace(secret, "[redacted]")
        return text

    def _configure(self):
        # yaz-client echoes the credentials back: that output is discarded.
        # Two arguments = idPass (userId + password), as OCLC requires.
        self.command(f"authentication {self.config.authorization} {self.config.password}", 5)
        self.command("negcharset UTF-8", 5)  # ask for UTF-8 instead of MARC-8
        lines = self.command(f"open tcp:{HOST}:{PORT}/{DATABASE}", self.connect_timeout)
        if any("rejected" in line.lower() for line in lines):
            raise AuthenticationError()
        if not any("Connection accepted" in line for line in lines):
            detail = next((line for line in lines if line and not line.startswith("Connecting")), "no response")
            raise SearchError(f"Could not connect to WorldCat ({self._redact(detail)}).")
        self.command("format usmarc", 5)
        self.command(f"elements {ELEMENT_SET}", 5)
        self.command("set_marcdump records.mrc", 5)

    def fetch_record(self, position):
        """Retrieve hit number `position` of the last search.

        Returns (raw_bytes, problem): a diagnostic from OCLC (e.g. record too
        large) is returned as a problem rather than raised, since it concerns
        this record only.
        """
        start = os.path.getsize(self.dump_path) if os.path.exists(self.dump_path) else 0
        lines = self.command(f"show {position}")
        if any("Not connected" in line for line in lines):
            raise SearchError("The connection to the WorldCat catalog was lost.")
        diagnostics = [line.strip() for line in lines if re.match(r"\s*\[\d+\]", line)]
        if diagnostics or any("Diagnostic message" in line for line in lines):
            codes = {m.group(1) for d in diagnostics for m in [re.match(r"\[(\d+)\]", d)] if m}
            if codes & OVERSIZE_DIAGNOSTICS:
                return b"", "OCLC reported that the record is too large to send"
            detail = self._redact(diagnostics[0]) if diagnostics else "no details"
            return b"", f"OCLC returned a diagnostic instead of the record ({detail})"
        if not any(re.match(r"Records: 1\b", line) for line in lines):
            raise SearchError("WorldCat did not return the expected record.")
        data = b""
        for _ in range(10):  # yaz-client writes the dump as it prints
            with open(self.dump_path, "rb") as handle:
                handle.seek(start)
                data = handle.read()
            if data and records_from_bytes(data)[0]:
                return data, ""
            time.sleep(0.1)
        if not data:
            raise SearchError("The WorldCat record data could not be read.")
        return data, ""


# --------------------------------------------------------------------------
# High-level client
# --------------------------------------------------------------------------

class WorldCatClient:
    """Search ISBNs over one reusable, read-only WorldCat connection.

    Use as a context manager (or call close()) so yaz-client always exits.
    """

    def __init__(self, config, executable=None, session_factory=None, sleep=time.sleep,
                 status_callback=None):
        self.config = config
        self.executable = executable or find_yaz_client()
        self.session_factory = session_factory or (lambda exe: WorldCatSession(exe, config))
        self.sleep = sleep
        self.status_callback = status_callback
        self.session = None
        self.last_request = 0.0
        self.login_rejected = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if self.session is not None:
            session, self.session = self.session, None
            session.close()

    def _status(self, message):
        if self.status_callback:
            self.status_callback(message)

    def _attempt(self, action):
        attempts = len(RETRY_DELAYS) + 1
        for attempt in range(attempts):
            try:
                if self.session is None:
                    session = self.session_factory(self.executable)
                    session.open()
                    self.session = session
                wait = self.last_request + REQUEST_GAP_SECONDS - time.monotonic()
                if wait > 0:
                    self.sleep(wait)
                try:
                    return action(self.session)
                finally:
                    self.last_request = time.monotonic()
            except SearchError as exc:
                self.close()  # never reuse a connection in an unknown state
                LOG.warning("WorldCat search attempt %s failed: %s", attempt + 1, exc)
                if not exc.retryable or attempt == attempts - 1:
                    raise
                delay = RETRY_DELAYS[attempt]
                self._status(f"{exc} Reconnecting in {delay} seconds (attempt {attempt + 2} of {attempts})…")
                self.sleep(delay)

    def _lookup(self, term):
        """Search one ISBN form. Returns (hits, records, problems)."""
        def action(session):
            hits = session.search(term)
            if hits == 0 or hits > MAX_RECORDS:
                return hits, [], []
            records, problems = [], []
            for position in range(1, hits + 1):
                data, problem = session.fetch_record(position)
                if not problem:
                    found, problem = records_from_bytes(data)
                    records.extend(found)
                if problem:
                    problems.append(problem)
            return hits, records, problems
        return self._attempt(action)

    def connect(self):
        """Log in now, before any searching, so a wrong login is caught at once.

        Raises AuthenticationError if OCLC rejects the login, or SearchError
        if WorldCat cannot be reached (after the usual retries).
        """
        try:
            self._attempt(lambda session: None)
        except AuthenticationError:
            self.login_rejected = True
            raise

    def search_isbn(self, isbn):
        """Search one validated ISBN. Never raises SearchError: failures
        become Review results with failed=True."""
        if self.login_rejected:
            return blocked(str(AuthenticationError()), failed=True)
        forms = [isbn13(isbn)]
        alternate = isbn10(isbn)
        if alternate and alternate not in forms:
            forms.append(alternate)  # in case a record is indexed only under the ISBN-10
        records, problems = {}, []
        try:
            for form in forms:
                hits, found, form_problems = self._lookup(form)
                if hits > MAX_RECORDS:
                    return blocked(f"WorldCat returned {hits} records for this ISBN, "
                                   "too many to verify automatically")
                for record in found:
                    records.setdefault(record.oclc_number or f"?{len(records)}", record)
                problems.extend(form_problems)
        except AuthenticationError as exc:
            self.login_rejected = True
            return blocked(str(exc), failed=True)
        except SearchError as exc:
            return blocked(str(exc).rstrip("."), failed=True)
        return classify(isbn, list(records.values()), self.config.harvard_symbols, problems,
                        self.config.nli_symbols)


# --------------------------------------------------------------------------
# Spreadsheet rows
# --------------------------------------------------------------------------

@dataclass
class WorldCatRow:
    status: str            # category: UNIQUE / SHARED / REVIEW (summary and coloring)
    nli_in_worldcat: str   # YES / NO / UNSURE
    other_libraries: str   # YES / NO / UNSURE
    notes: str
    url: str | None = None


def _short(title):
    return title if len(title) <= MAX_TITLE_LENGTH else title[:MAX_TITLE_LENGTH - 1].rstrip() + "…"


def _names(records):
    names = {}
    for record in records:
        for holding in record.holdings:
            if holding.name:
                names.setdefault(holding.symbol, holding.name)
    return names


def _institutions(records, symbols, named=MAX_NAMED_OTHERS):
    names = _names(records)
    parts = []
    for i, symbol in enumerate(symbols[:MAX_LISTED_OTHERS]):
        name = names.get(symbol) if i < named else ""
        parts.append(f"{symbol} ({name})" if name else symbol)
    if len(symbols) > MAX_LISTED_OTHERS:
        parts.append(f"+{len(symbols) - MAX_LISTED_OTHERS} more")
    return ", ".join(parts)


def _record_line(record, harvard_symbols, nli_symbols):
    if _unreadable(record):
        holdings = record.issue or "holdings not fully read"
    else:
        count, held = len(record.symbols), set(record.symbols)
        harvard = "yes" if _symbols(harvard_symbols) & held else "no"
        holdings = f"{count} holding {'library' if count == 1 else 'libraries'}; Harvard: {harvard}"
        if nli_symbols:
            holdings += f"; NLI: {'yes' if _symbols(nli_symbols) & held else 'no'}"
    return f"OCLC {record.oclc_number or '?'}: {_short(record.title)} ({holdings})"


def _record_lines(records, harvard_symbols, nli_symbols):
    lines = [_record_line(r, harvard_symbols, nli_symbols) for r in records[:MAX_LISTED_CANDIDATES]]
    if len(records) > MAX_LISTED_CANDIDATES:
        lines.append(f"(+{len(records) - MAX_LISTED_CANDIDATES} more WorldCat records)")
    return lines


def result_notes(result, harvard_symbols, nli_symbols=NLI_SYMBOLS):
    """A concise, staff-readable explanation of a (pooled) result."""
    lines = []
    if result.status == REVIEW:
        lines.append(result.reason or "Review required")
    records = result.records
    if len(records) == 1:
        lines.append(f"{_short(records[0].title)} (OCLC {records[0].oclc_number})")
    elif records:
        lines.append(f"{len(records)} WorldCat records list this ISBN:")
        lines += _record_lines(records, harvard_symbols, nli_symbols)
    elif result.unmatched:
        lines += _record_lines(result.unmatched, harvard_symbols, nli_symbols)
    if not records:
        return lines  # nothing was matched: no holdings to report
    if result.holding_count is not None:
        lines.append(f"Holding libraries: {result.holding_count}"
                     + (" (all records combined)" if len(records) > 1 else ""))
    lines.append(f"Harvard: confirmed ({', '.join(result.harvard)})" if result.harvard
                 else "Harvard: NOT confirmed")
    if result.nli_in_worldcat == YES:
        lines.append(f"NLI: reported in WorldCat ({', '.join(result.nli)})")
    elif result.nli_in_worldcat == NO:
        lines.append("NLI: not reported in WorldCat")
    if result.other_libraries == YES:
        count = f"{len(result.others)}" + ("" if result.holdings_complete else " or more")
        lines.append(f"Other libraries ({count}): {_institutions(records, result.others)}")
    elif result.other_libraries == NO:
        lines.append("Other libraries: none reported")
    elif result.others:  # reported, but cannot be sorted (NLI symbols unknown)
        lines.append(f"Non-Harvard holders: {_institutions(records, result.others)}")
    names = _names(records)
    lookalikes = [s for s in result.others if LOOKALIKE_NAMES.search(names.get(s, ""))]
    if lookalikes:
        lines.append(f"Check: {_institutions(records, lookalikes, named=len(lookalikes))} "
                     "not a recognized Harvard/NLI symbol; counted as another library")
    if result.status == UNIQUE:
        lines.append("Qualifying unique: no libraries besides Harvard"
                     + (" and NLI" if result.nli else "") + "; other editions not checked")
    return lines


def _url(result):
    """Link to the record Harvard is on, else the first record found."""
    harvard = set(result.harvard)
    candidates = result.records or result.unmatched
    best = next((r for r in candidates if harvard & set(r.symbols)), candidates[0] if candidates else None)
    return best.url if best is not None and best.oclc_number else None


def combine_row(plan, results, harvard_symbols, nli_symbols=NLI_SYMBOLS):
    """Turn one row's per-ISBN results into its WorldCat columns.

    Several ISBNs in one cell are treated as one book: their records,
    problems and failures are pooled and decided by the same rule
    (`evaluate`) as a single ISBN.
    """
    if not plan.isbns:
        missing = plan.raw is None or str(plan.raw).strip() == ""
        return WorldCatRow(REVIEW, UNSURE, UNSURE,
                           "Missing ISBN" if missing else "Invalid ISBN (format, length, or check digit)")
    per_isbn = [(isbn, results[isbn13(isbn)]) for isbn in plan.isbns]
    labelled = len(per_isbn) > 1
    records, unmatched, problems, blockers = {}, {}, [], []
    for isbn, result in per_isbn:
        for record in result.records:
            records.setdefault(record.oclc_number or id(record), record)
        for record in result.unmatched:
            unmatched.setdefault(record.oclc_number or id(record), record)
        problems += result.problems
        if result.blocker:
            blockers.append(f"ISBN {isbn}: {result.blocker}" if labelled else result.blocker)
    pooled = evaluate(list(records.values()), harvard_symbols, nli_symbols,
                      [r for key, r in unmatched.items() if key not in records],
                      problems, blockers, isbn_count=len(per_isbn))
    lines = result_notes(pooled, harvard_symbols, nli_symbols)
    if plan.invalid:
        lines.append("The ISBN cell also contains an invalid ISBN")
    return WorldCatRow(pooled.status, pooled.nli_in_worldcat, pooled.other_libraries,
                       "\n".join(lines), _url(pooled))


def summary(rows):
    """Summary of WorldCat row results (one per book row).

    Returns (total, categories, nli_reported): `categories` is
    [(category, count, share)] for the mutually exclusive categories, which
    add up to `total`; `nli_reported` is (count, share) of books whose
    "WorldCat NLI Match" is Yes, which overlaps the categories. All shares use
    `total` (book rows processed) as the denominator.
    """
    rows = list(rows)
    total = len(rows)
    share = (lambda n: n / total) if total else (lambda n: 0.0)
    counts = {c: sum(1 for r in rows if r.status == c) for c in CATEGORIES}
    nli = sum(1 for r in rows if r.nli_in_worldcat == YES)
    return total, [(c, counts[c], share(counts[c])) for c in CATEGORIES], (nli, share(nli))
