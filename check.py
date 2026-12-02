#!/usr/bin/env python3
"""The daily price check, unattended: reads every operator's own page and
keeps the tables true with nobody's help. GitHub runs it each morning
(`.github/workflows/check.yml`) and publishes what it changes to `main`.

For every row with `check: page`, it looks for the row's `quote` on the
page, word for word, numbers aside:

- found with the same numbers: the price is current, `checked` is today;
- found with other numbers: the price changed. It is updated when every
  number it prices with can be told apart and moved by 30% at most, and
  the row is not priced by power band; else the price is withdrawn at once;
- not found (page down, redesigned, unreadable): nothing changes that day.
  A price not confirmed for 3 days is withdrawn.

A row's `watch` names a page of the operator's news: while a post dated
within `days` speaks of prices (`words`), the price is withdrawn, as the
operator may be charging another one somewhere.

A price this check withdraws keeps its row and its numbers, under
`withdrawn`, and comes back by itself once its page confirms it again and
no watched post stands in the way. One withdrawn by hand (`check: app`)
is never touched. Nothing here adds an operator, changes a quote's words
or a row's kind: those go through a pull request.

    python3 check.py run [--today YYYY-MM-DD] [--report FILE] [--message FILE]

Standard library only.
"""

import argparse
import copy
import datetime as dt
import json
import re
import sys
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

import prices

GRACE_DAYS = 3      # a price unconfirmed this long is withdrawn
MAX_MOVE = 0.30     # a larger change is withdrawn: a person reads the page
POST_CHARS = 400    # a news post's date, title and teaser; not the footer
TIMEOUT = 30
AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 "
         "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

# A number on its own: not the tail of a longer one ("112,99" holds no
# "12,99") and not the head of one ("12,995").
NUMBER = r"(?<![\d.,])\d+(?:[.,]\d+)?(?![\d]|[.,]\d)"
_NUMBER = re.compile(NUMBER)
_INVISIBLE = re.compile("[­​-‍⁠﻿]")
_MONTHS = ("january february march april may june july august september "
           "october november december").split()
_DATE = re.compile(r"\b(" + "|".join(_MONTHS) + r")\s+(\d{1,2}),\s+(\d{4})\b", re.IGNORECASE)


# --- Reading pages -----------------------------------------------------------

class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "template", "svg", "head"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.skipping = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skipping += 1
        self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skipping:
            self.skipping -= 1
        self.parts.append(" ")

    def handle_data(self, data):
        if not self.skipping:
            self.parts.append(data)


def plain(text):
    """Spaces as one, invisible characters gone: how quotes are compared."""
    return re.sub(r"\s+", " ", _INVISIBLE.sub("", text).replace("\xa0", " ")).strip()


def page_text(html):
    """A page's visible text, as `plain` writes it."""
    parser = _Text()
    parser.feed(html)
    parser.close()
    return plain("".join(parser.parts))


class WebPages:
    """Pages from the web, each read once a run. `text` is None when a page
    can't be read: the check then treats it as unconfirmed."""

    def __init__(self, fetch=None):
        self._fetch = fetch or _download
        self._seen = {}
        self.errors = {}

    def text(self, url):
        if url not in self._seen:
            try:
                self._seen[url] = page_text(self._fetch(url))
            except Exception as e:   # noqa: BLE001: any failure is "unreadable"
                self.errors[url] = f"{type(e).__name__}: {e}"
                self._seen[url] = None
        return self._seen[url]


def _download(url):
    request = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept-Language": "*"})
    last = None
    for _ in range(2):
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                charset = response.headers.get_content_charset() or "utf-8"
                return response.read().decode(charset, errors="replace")
        except Exception as e:   # noqa: BLE001: tried once more, then reported
            last = e
    raise last


# --- A quote on a page -------------------------------------------------------

def value(token):
    return float(token.replace(",", "."))


def find_quote(quote, text):
    """The quote on the page, its numbers free to differ: (the page's words,
    its numbers as written), or None when it is not there or is there more
    than once with different numbers."""
    q = plain(quote)
    words = re.split(NUMBER, q)
    pattern = f"({NUMBER})".join(re.escape(w) for w in words)
    found = {}
    for m in re.finditer(pattern, text):
        found.setdefault(tuple(value(t) for t in m.groups()), (m.group(0), list(m.groups())))
    if len(found) != 1:
        return None
    return next(iter(found.values()))


# --- A watched news page -----------------------------------------------------

def posts(text):
    """(date, text) for each dated post on a news page, newest or not; a
    post's text is what follows its date, up to the next date, at most
    POST_CHARS. Empty when the page shows no date it can read."""
    dates = list(_DATE.finditer(text))
    out = []
    for i, m in enumerate(dates):
        end = dates[i + 1].start() if i + 1 < len(dates) else len(text)
        try:
            day = dt.date(int(m.group(3)), _MONTHS.index(m.group(1).lower()) + 1, int(m.group(2)))
        except ValueError:
            continue
        out.append((day, text[m.end():min(end, m.end() + POST_CHARS)].strip()))
    return out


def watched(watch, pages, today):
    """("clear", None), ("price post", the post) or ("unreadable", why)."""
    text = pages.text(watch["url"])
    if text is None:
        return "unreadable", f"news page {watch['url']} unreadable"
    found = posts(text)
    if not found:
        return "unreadable", f"no dated post on {watch['url']}"
    words = [re.compile(r"(?<!\w)" + re.escape(w), re.IGNORECASE) for w in watch["words"]]
    since = today - dt.timedelta(days=watch["days"])
    for day, post in found:
        if since <= day <= today and any(w.search(post) for w in words):
            return "price post", f"{day.isoformat()}: {post[:120]}"
    return "clear", None


# --- One row -----------------------------------------------------------------

PRICES = ("ac", "dc", "acTiers", "dcTiers")


def _numbers(v):
    """The per-kWh numbers of a price, [min, max] or tiers."""
    if v is None:
        return []
    if isinstance(v, list) and v and isinstance(v[0], dict):
        return [x for t in v for x in _numbers(t.get("perKwh"))]
    return [float(x) for x in (v if isinstance(v, list) else [v])]


def _held(row):
    """The row's price: as shown, or as it was when this check withdrew it."""
    source = row.get("withdrawn") or row
    return {k: copy.deepcopy(source[k]) for k in PRICES if source.get(k) is not None}


def _moved(price, old, new):
    """`price` with each number at an old quote position replaced by the
    number now at that position; None when a number can't be told apart
    (two positions now disagree) or is not in the quote."""
    def move(x):
        at = [i for i, v in enumerate(old) if v == float(x)]
        now = {new[i] for i in at}
        if len(now) != 1:
            raise LookupError
        n = now.pop()
        return int(n) if n == int(n) and isinstance(x, int) else n

    def walk(v):
        return [walk(x) for x in v] if isinstance(v, list) else move(v)

    try:
        return {k: walk(v) for k, v in price.items()}
    except LookupError:
        return None


def _jump(before, after):
    pairs = [(a, b) for k in before for a, b in zip(_numbers(before[k]), _numbers(after.get(k)))]
    return max((abs(b - a) / a for a, b in pairs), default=0.0)


def _withdraw(row, today, why):
    if "withdrawn" not in row:
        row["withdrawn"] = {"since": today.isoformat(), "why": why, **_held(row)}
    else:
        row["withdrawn"]["why"] = why
    for k in PRICES:
        if k in ("ac", "dc"):
            row[k] = None
        else:
            row.pop(k, None)


def _publish(row, price, today, changed):
    row.pop("withdrawn", None)
    for k in PRICES:
        if k in ("ac", "dc"):
            row[k] = price.get(k)
        elif k in price:
            row[k] = price[k]
        else:
            row.pop(k, None)
    row["checked"] = today.isoformat()
    if changed:
        row["changed"] = today.isoformat()


def check_row(row, pages, today, valid):
    """Checks one row in place. Returns what happened, as a short line, or
    None when nothing did. `valid(row)` is the validator's verdict on a
    changed row: a list of problems."""
    if row.get("check") != "page":
        return None
    name, was_withdrawn = row["name"], "withdrawn" in row
    price = _held(row)
    if not price:
        return None

    def still(why):
        if row["withdrawn"]["why"] == why:
            return None
        row["withdrawn"]["why"] = why
        return f"{name}: still withdrawn ({why})"

    def unconfirmed(why):
        """Nothing to read: a page down for a day keeps its price."""
        if was_withdrawn:
            return still(why)
        age = (today - dt.date.fromisoformat(row["checked"])).days
        if age >= GRACE_DAYS:
            _withdraw(row, today, why)
            return f"{name}: withdrawn, not confirmed for {GRACE_DAYS} days ({why})"
        return f"{name}: not confirmed today ({why})"

    def contradicted(why):
        """The operator says something else: the price goes at once."""
        if was_withdrawn:
            return still(why)
        _withdraw(row, today, why)
        return f"{name}: withdrawn ({why})"

    # The news first: a campaign withdraws the price even while its page
    # can't be read.
    watch_unreadable = None
    if "watch" in row:
        state, detail = watched(row["watch"], pages, today)
        if state == "price post":
            return contradicted(f"news: {detail}")
        if state == "unreadable":
            watch_unreadable = detail

    text = pages.text(row["source"])
    found = find_quote(row["quote"], text) if text is not None and row.get("quote") else None
    if found is None:
        why = ("page unreadable" if text is None else
               "no quote" if not row.get("quote") else "quote not on the page")
        return unconfirmed(why)
    if watch_unreadable:
        return unconfirmed(watch_unreadable)

    words, tokens = found
    old = [value(t) for t in _NUMBER.findall(plain(row["quote"]))]
    new = [value(t) for t in tokens]
    if old == new:
        _publish(row, price, today, changed=False)
        row["quote"] = words
        return f"{name}: back, confirmed on its page" if was_withdrawn else None

    # A power band's kW is a number of the quote too, and no field says
    # which: any change to a tiered price's quote needs a person.
    if any(k.endswith("Tiers") for k in price):
        return contradicted("the page of a tiered price changed")
    after = _moved(price, old, new)
    if after is None:
        return contradicted("the page's numbers can't be told apart")
    jump = _jump(price, after)
    if jump > MAX_MOVE:
        return contradicted(f"the price moved {jump:.0%}")
    trial = copy.deepcopy(row)
    _publish(trial, after, today, changed=True)
    trial["quote"] = words
    problems = valid(trial)
    if problems:
        return contradicted(f"the new price fails a check: {problems[0]}")
    row.clear()
    row.update(trial)
    shown = ", ".join(f"{k.upper()} {prices.show(after[k])}" for k in ("ac", "dc") if k in after)
    return f"{name}: changed to {shown}"


# --- Every table ---------------------------------------------------------------

def run(paths=None, pages=None, today=None):
    """Checks every table, writes the ones that changed, and returns
    (lines saying what happened, rows confirmed, files written)."""
    pages = pages or WebPages()
    today = today or dt.datetime.now(dt.timezone.utc).date()
    lines, confirmed, written = [], 0, []
    for path, table in prices.tables(paths):
        before = json.dumps(table, ensure_ascii=False)
        cc = path.stem.upper()
        for i, row in enumerate(table.get("operators", [])):
            def valid(trial, i=i):
                t = copy.deepcopy(table)
                t["operators"][i] = trial
                at = f"row {i + 1} ("
                return [p for p in prices.problems(path, t, today) if at in p]
            said = check_row(row, pages, today, valid)
            if said:
                lines.append(f"{cc} {said}")
            if row.get("check") == "page" and "withdrawn" not in row and row.get("checked") == today.isoformat():
                confirmed += 1
        if json.dumps(table, ensure_ascii=False) != before:
            path.write_text(json.dumps(table, indent=2, ensure_ascii=False) + "\n")
            written.append(path)
    for url, error in sorted(pages.errors.items()):
        lines.append(f"unreadable: {url} ({error})")
    return lines, confirmed, written


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("files", nargs="*")
    r.add_argument("--today", type=dt.date.fromisoformat)
    r.add_argument("--report", help="append a Markdown report here (GitHub's step summary)")
    r.add_argument("--message", help="write a commit message here")
    args = p.parse_args(argv)
    lines, confirmed, written = run(args.files or None, today=args.today)
    today = (args.today or dt.datetime.now(dt.timezone.utc).date()).isoformat()
    title = f"Prices {today}: {confirmed} confirmed" + (f", {len(lines)} to note" if lines else "")
    print(title)
    for line in lines:
        print(f"- {line}")
    if args.report:
        with open(args.report, "a") as f:
            f.write(f"## {title}\n\n" + "".join(f"- {x}\n" for x in lines))
    if args.message and written:
        Path(args.message).write_text(title + "\n\n" + "".join(f"- {x}\n" for x in lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
