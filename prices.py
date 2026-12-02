#!/usr/bin/env python3
"""Checks and summarises ChargeAhead's per-operator price tables.

Each country has one file, `<cc>.json` (`tr.json`, `bg.json`): the
operators' published per-kWh prices, the page each came from and when it
was checked. The ChargeAhead backend reads these files from this repo's
main branch every 10 minutes, so a merged change shows in the app without
a release.

    python3 prices.py validate [files...]   check every table (CI runs this)
    python3 prices.py summary [BASE]        what changed against BASE (default origin/main), as Markdown
    python3 prices.py due [--days N]        rows not checked for N days (default 7); --priced --fail: the daily alert
    python3 prices.py by-hand               rows whose price is only in the operator's app
    python3 prices.py key NAME              the backend's operator key for a brand name

Standard library only.
"""

import argparse
import datetime as dt
import json
import math
import re
import subprocess
import sys
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
CHECKS = ("page", "app")
KINDS = ("list", "adhoc", "registered")
VATS = ("stated", "assumed", "added-20")

# What a kWh can cost, by currency: the backend drops a price outside as a
# typo (16490 for 16.49, 39 for 0.39), so the table must not carry one.
BOUNDS = {"TRY": (3.0, 40.0), "EUR": (0.10, 1.50), "GBP": (0.10, 1.50), "CHF": (0.10, 1.50)}
ANY_BOUNDS = (0.0, 1000.0)

# Turkey's rows predate these fields and its law makes one list price true;
# every other country must say what its numbers are and show the evidence.
GRANDFATHERED = {"TR"}

# Station data in these countries may write a brand in a non-Latin script;
# a row needs a key in it too, or the backend never matches the station.
SCRIPTS = {"BG": ("Cyrillic", re.compile(r"[Ѐ-ӿ]")),
           "GR": ("Greek", re.compile(r"[Ͱ-Ͽ]"))}

# Not an operator's own page: compiled tables are their authors' work, and
# a price copied from them cannot be traced to the operator.
AGGREGATOR_HOSTS = ("plugshare.", "chargemap.", "electromaps.", "chargeprice.", "abetterrouteplanner.",
                    "iternio.", "openchargemap.", "google.", "facebook.", "instagram.", "wikipedia.",
                    "eleport.", "evwire.", "araclo.", "karekod.", "tamindir.")

# Keys that name no operator: a generic phrase, a roaming platform or a
# hardware maker that station data sometimes shows as the "operator".
GENERIC_KEYS = {"evcharging", "charging", "chargingstation", "chargingstations", "electricvehiclecharging",
                "evchargingstation", "evstation", "sarjistasyonu", "заряднастанция", "зарядна",
                "plugsurfing", "hubject", "intercharge", "abb", "alpitronic", "kempower", "wallbox", "autel",
                "efacec", "tritium", "etrel", "circontrol", "ocpp"}

# Every field a table and a row may have. A misspelled one ("excludes",
# "Dc") would otherwise be read as not there.
TABLE_FIELDS = {"country", "currency", "maxAgeDays", "note", "operators"}
ROW_FIELDS = {"name", "keys", "prefixes", "exclude", "kind", "vat", "ac", "dc", "acTiers", "dcTiers",
              "source", "check", "checked", "changed", "quote", "note", "withdrawn", "watch"}
WITHDRAWN_FIELDS = {"since", "why", "ac", "dc", "acTiers", "dcTiers"}
WATCH_FIELDS = {"url", "words", "days"}

MIN_PREFIX = 3   # OperatorKeys.minPrefixLength in the backend


def tables(paths=None):
    files = [Path(p) for p in paths] if paths else sorted(ROOT.glob("[a-z][a-z].json"))
    return [(f, json.loads(f.read_text())) for f in files]


def fold(name):
    """The backend's operatorKeyFor: trailing bracketed qualifiers dropped
    (unless nothing would be left), lower case, accented letters folded by
    the same table as the backend, letters of other scripts kept, everything
    but letters and digits dropped. "Eşarj (TR)" → "esarj", "Елдрайв" →
    "елдрайв", "Ανανεώσιμες" → "ανανεωσιμεσ"."""
    base = name.strip()
    key = _folded(base)
    while True:
        stripped = re.sub(r"\s*[\(\[][^\(\)\[\]]*[\)\]]\s*$", "", base).strip()
        if stripped == base:
            break
        stripped_key = _folded(stripped)
        if not stripped_key:
            break
        base, key = stripped, stripped_key
    return key


# backend/lib/src/core/station.dart `_folded`, code point for code point.
# Change both together, or a key written here never matches a station.
FOLDED = {
    0xe0: "a", 0xe1: "a", 0xe2: "a", 0xe3: "a", 0xe4: "a", 0xe5: "a", 0xe6: "ae", 0xe7: "c",
    0x107: "c", 0x10d: "c", 0xe8: "e", 0xe9: "e", 0xea: "e", 0xeb: "e", 0x119: "e", 0x11b: "e",
    0xec: "i", 0xed: "i", 0xee: "i", 0xef: "i", 0x131: "i", 0xf0: "d", 0x111: "d", 0xf1: "n",
    0x144: "n", 0x148: "n", 0xf2: "o", 0xf3: "o", 0xf4: "o", 0xf5: "o", 0xf6: "o", 0xf8: "o",
    0x151: "o", 0xf9: "u", 0xfa: "u", 0xfb: "u", 0xfc: "u", 0x171: "u", 0x16f: "u", 0xfd: "y",
    0xff: "y", 0xdf: "ss", 0x11f: "g", 0x142: "l", 0x159: "r", 0x15b: "s", 0x15f: "s", 0x161: "s",
    0x163: "t", 0x165: "t",
    # Greek accents and the final sigma.
    0x3ac: "α", 0x3ad: "ε", 0x3ae: "η", 0x3af: "ι", 0x3cc: "ο", 0x3cd: "υ", 0x3ce: "ω",
    0x3ca: "ι", 0x3cb: "υ", 0x390: "ι", 0x3b0: "υ", 0x3c2: "σ",
    # Cyrillic ё as е.
    0x451: "е",
    0x117: "e", 0x12f: "i", 0x173: "u", 0x13e: "l", 0x13a: "l", 0x155: "r", 0x10f: "d", 0x127: "h",
    0x121: "g", 0x10b: "c", 0x153: "oe", 0xfe: "th", 0x101: "a", 0x103: "a", 0x105: "a", 0x113: "e",
    0x123: "g", 0x12b: "i", 0x137: "k", 0x13c: "l", 0x146: "n", 0x16b: "u", 0x219: "s", 0x21b: "t",
    0x17a: "z", 0x17c: "z", 0x17e: "z",
}


def _folded(name):
    out = []
    # Lower-cased letter by letter, as Dart does (a final sigma folds to σ
    # by the table either way; İ becomes i plus a combining dot, dropped).
    for ch in (low for c in name for low in c.lower()):
        cp = ord(ch)
        if cp in FOLDED:
            out.append(FOLDED[cp])
        elif 0x30 <= cp <= 0x39 or 0x61 <= cp <= 0x7a:
            out.append(ch)
        elif cp > 0x7f and unicodedata.category(ch)[0] in "LN":
            out.append(ch)   # Greek, Cyrillic: kept as they are
    return "".join(out)


def price_range(v, bounds=ANY_BOUNDS):
    """A price or [min, max] as (min, max) within bounds; None for null; raises for junk."""
    if v is None:
        return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        lo = hi = float(v)
    elif isinstance(v, list) and len(v) == 2 and all(
        isinstance(x, (int, float)) and not isinstance(x, bool) for x in v
    ):
        lo, hi = float(v[0]), float(v[1])
    else:
        raise ValueError(f"{v!r} is not a price or [min, max]")
    if not (bounds[0] < lo <= hi <= bounds[1]):
        raise ValueError(f"{v!r} is out of range ({bounds[0]:g} < min <= max <= {bounds[1]:g} per kWh)")
    return lo, hi


def tiers(v, bounds):
    """[{"minKw": 50, "maxKw": 60, "perKwh": 0.35}, …] as a list of (minKw, maxKw, lo, hi)."""
    if v is None:
        return []
    if not isinstance(v, list) or not v:
        raise ValueError("tiers must be a non-empty list")
    out = []
    for t in v:
        if not isinstance(t, dict):
            raise ValueError(f"tier {t!r} is not an object")
        unknown = sorted(set(t) - {"minKw", "maxKw", "perKwh"})
        if unknown:   # "minKW" would be read as no limit; the backend drops the whole list
            raise ValueError(f"tier has an unknown {unknown[0]!r} (minKw, maxKw, perKwh)")
        kw = []
        for k in ("minKw", "maxKw"):
            x = t.get(k)
            if x is not None and not (isinstance(x, (int, float)) and not isinstance(x, bool)
                                      and math.isfinite(x) and x >= 0):
                raise ValueError(f"tier {k} must be a power in kW")
            kw.append(None if x is None else float(x))
        if kw[0] is not None and kw[1] is not None and kw[0] > kw[1]:
            raise ValueError(f"tier {t!r} has minKw above maxKw")
        r = price_range(t.get("perKwh"), bounds)
        if r is None:
            raise ValueError(f"tier {t!r} has no perKwh")
        out.append((kw[0], kw[1], *r))
    return out


def day(v, what):
    if not isinstance(v, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d", v):
        raise ValueError(f"{what} must be YYYY-MM-DD")
    return dt.date.fromisoformat(v)


def numbers_in(text):
    """Every number in a quote, with a dot or a comma as the decimal mark."""
    return {float(n.replace(",", ".")) for n in re.findall(r"\d+(?:[.,]\d+)?", text or "")}


def problems(path, table, today=None):
    today = today or dt.date.today()
    out = []
    where = path.name
    country = str(table.get("country", "")).upper()
    if path.stem.upper() != country:
        out.append(f"{where}: country must be {path.stem.upper()}")
    currency = str(table.get("currency", ""))
    if not re.fullmatch(r"[A-Z]{3}", currency):
        out.append(f"{where}: currency must be ISO 4217 in capitals")
    elif currency not in BOUNDS:
        out.append(f"{where}: currency {currency} has no price bounds: add them here and in the backend")
    bounds = BOUNDS.get(currency, ANY_BOUNDS)
    for field in sorted(set(table) - TABLE_FIELDS):
        out.append(f"{where}: unknown field {field!r}")
    max_age = table.get("maxAgeDays")
    if max_age is not None and not (isinstance(max_age, int) and 4 <= max_age <= 90):
        out.append(f"{where}: maxAgeDays must be a whole number of days from 4 to 90")
    strict = country not in GRANDFATHERED
    rows = table.get("operators")
    # An empty list is the way to withdraw every price of a country.
    if not isinstance(rows, list):
        return out + [f"{where}: operators must be a list"]
    if not rows and not strict:
        return out + [f"{where}: no operators"]
    if strict and (max_age is None or (isinstance(max_age, int) and max_age > 45)):
        out.append(f"{where}: maxAgeDays is required here, 45 at most (without it a row lives 60 days unchecked)")
    seen, prefixes = {}, {}
    script = SCRIPTS.get(country)
    for i, row in enumerate(rows, 1):
        name = row.get("name") if isinstance(row, dict) else None
        at = f"{where} row {i} ({name or '?'})"
        if not isinstance(name, str) or not name.strip():
            out.append(f"{at}: needs a name")
            continue
        for field in sorted(set(row) - ROW_FIELDS):
            out.append(f"{at}: unknown field {field!r}")
        keys = _names(row, "keys", at, out)
        own = {fold(name), *(fold(k) for k in keys)} - {""}
        for key in sorted(own):
            if key in seen and seen[key] != name:
                out.append(f"{at}: key {key!r} is also {seen[key]}'s")
            seen[key] = name
            if key in GENERIC_KEYS:
                out.append(f"{at}: key {key!r} names no operator (a generic phrase, roaming platform or hardware maker)")
        for p in {fold(k) for k in _names(row, "prefixes", at, out)} - {""}:
            if len(p) < MIN_PREFIX:
                out.append(f"{at}: prefix {p!r} is shorter than {MIN_PREFIX} letters")
            if p in GENERIC_KEYS or p in ("ev", "e", "el", "elektr", "electr", "charge"):
                out.append(f"{at}: prefix {p!r} would match half the country")
            if prefixes.setdefault(p, name) != name:
                out.append(f"{at}: prefix {p!r} is also {prefixes[p]}'s")
        own_prefixes = {fold(k) for k in _names(row, "prefixes", [], [])} - {""}
        for x in {fold(k) for k in _names(row, "exclude", at, out)} - {""}:
            if any(k.startswith(x) for k in own):
                out.append(f"{at}: exclude {x!r} would switch the row's own key off")
            elif not any(x.startswith(p) for p in own_prefixes):
                out.append(f"{at}: exclude {x!r} excludes nothing: it starts with none of the row's prefixes")
        if script and not any(script[1].search(k) for k in own):
            out.append(f"{at}: needs a key in {script[0]} letters too (how station data may write the brand)")
        # Prices: as shown, or as they were when check.py withdrew them.
        withdrawn = row.get("withdrawn")
        if withdrawn is not None:
            _withdrawn(withdrawn, row, at, out, today)
        held = withdrawn if isinstance(withdrawn, dict) else row
        ac = dc = None
        ac_tiers = dc_tiers = []
        try:
            ac, dc = price_range(held.get("ac"), bounds), price_range(held.get("dc"), bounds)
            ac_tiers, dc_tiers = tiers(held.get("acTiers"), bounds), tiers(held.get("dcTiers"), bounds)
            for label, rng, tier in (("ac", ac, ac_tiers), ("dc", dc, dc_tiers)):
                if tier and rng != (min(t[2] for t in tier), max(t[3] for t in tier)):
                    out.append(f"{at}: {label} must be the tiers' [min, max] (summary and the weekly diff read it)")
                if len(tier) == 1:
                    out.append(f"{at}: one {label} tier says nothing about other plugs: list every band, or just {label}")
                bands = sorted(tier, key=lambda t: (t[0] if t[0] is not None else 0))
                for a, b in zip(bands, bands[1:]):
                    if a[1] is None or b[0] is None or a[1] >= b[0]:
                        out.append(f"{at}: {label} tiers must not overlap and must each end before the next starts")
                        break
                for t in tier:
                    if t[0] is None and t[1] is None:
                        out.append(f"{at}: a {label} tier needs minKw or maxKw")
                        break
            if strict and ac and dc and ac[1] > dc[1]:
                out.append(f"{at}: AC dearer than DC: are they swapped? (if the page really says so, ask Sami)")
            if ac is None and dc is None and not ac_tiers and not dc_tiers and row.get("check") != "app":
                out.append(f"{at}: no AC or DC price (set check: app if it's only in the app)"
                           if withdrawn is None else f"{at}: withdrawn keeps no price")
        except ValueError as e:
            out.append(f"{at}: {e}")
        if row.get("check") not in CHECKS:
            out.append(f"{at}: check must be page or app")
        kind = row.get("kind")
        if kind is not None and kind not in KINDS:
            out.append(f"{at}: kind must be list, adhoc or registered")
        src = row.get("source")
        if not isinstance(src, str) or not src.startswith("https://"):
            out.append(f"{at}: source must be the operator's https page")
        elif any(h in (urlsplit(src).hostname or "") for h in AGGREGATOR_HOSTS):
            out.append(f"{at}: source must be the operator's own page, not a comparison site or news")
        try:
            checked = day(row.get("checked"), "checked")
            if checked > today:
                out.append(f"{at}: checked is in the future")
            if row.get("changed") is not None:
                changed = day(row.get("changed"), "changed")
                if changed > checked:
                    out.append(f"{at}: changed is after checked")
        except ValueError as e:
            out.append(f"{at}: {e}")
        if "watch" in row:
            _watch(row["watch"], row, at, out)
        # check.py confirms a page price by finding its quote: without one,
        # it would withdraw the price after three days.
        if row.get("check") == "page":
            quote = row.get("quote")
            if not isinstance(quote, str) or not quote.strip():
                out.append(f"{at}: quote the page's price text verbatim (quote-or-nothing)")
            else:
                found = numbers_in(quote)
                priced = {x for r in (ac, dc) if r for x in r} | {
                    x for t in (*ac_tiers, *dc_tiers) for x in t[2:]}
                missing = sorted(x for x in priced if x not in found)
                if missing:
                    out.append(f"{at}: {', '.join(f'{m:g}' for m in missing)} not in the quote")
        if strict:
            if kind is None:
                out.append(f"{at}: kind is required (adhoc: paying at the charger without an account; registered: the operator's app, without a subscription; list: a legally single list price)")
            if row.get("vat") not in VATS:
                out.append(f"{at}: vat must be stated, assumed or added-20")
    for p, name in prefixes.items():
        for key, other in seen.items():
            if other != name and key == p:
                out.append(f"{where}: {name}'s prefix {p!r} is {other}'s key")
    return out


def _withdrawn(w, row, at, out, today):
    """A price check.py withdrew: the row shows none, and keeps the numbers
    so the price can come back when its page confirms it."""
    if not isinstance(w, dict):
        out.append(f"{at}: withdrawn must be an object")
        return
    for field in sorted(set(w) - WITHDRAWN_FIELDS):
        out.append(f"{at}: withdrawn has an unknown field {field!r}")
    if row.get("check") != "page":
        out.append(f"{at}: withdrawn is check.py's, for a page price (by hand: null prices and check: app)")
    if any(row.get(k) is not None for k in ("ac", "dc", "acTiers", "dcTiers")):
        out.append(f"{at}: a withdrawn row shows no price: ac and dc null, no tiers")
    if not any(w.get(k) is not None for k in ("ac", "dc", "acTiers", "dcTiers")):
        out.append(f"{at}: withdrawn keeps no price")
    if not isinstance(w.get("why"), str) or not w["why"].strip():
        out.append(f"{at}: withdrawn needs a why")
    try:
        if day(w.get("since"), "withdrawn since") > today:
            out.append(f"{at}: withdrawn since is in the future")
    except ValueError as e:
        out.append(f"{at}: {e}")


def _watch(w, row, at, out):
    """A news page check.py reads: a dated post speaking of prices withdraws
    the row's price while it is recent."""
    if not isinstance(w, dict) or set(w) != WATCH_FIELDS:
        out.append(f"{at}: watch must be {{url, words, days}}")
        return
    if not isinstance(w["url"], str) or not w["url"].startswith("https://"):
        out.append(f"{at}: watch url must be the operator's https page")
    if not (isinstance(w["words"], list) and w["words"]
            and all(isinstance(x, str) and x.strip() for x in w["words"])):
        out.append(f"{at}: watch words must be a list of words")
    if not (isinstance(w["days"], int) and not isinstance(w["days"], bool) and 7 <= w["days"] <= 365):
        out.append(f"{at}: watch days must be a whole number from 7 to 365")
    if row.get("check") != "page":
        out.append(f"{at}: watch is for a page price")


def _names(row, field, at, out):
    v = row.get(field, [])
    if not isinstance(v, list) or not all(isinstance(k, str) for k in v):
        out.append(f"{at}: {field} must be a list of names")
        return []
    return v


def show(v):
    r = price_range(v)
    if r is None:
        return "–"
    lo, hi = r
    return f"{lo:g}" if lo == hi else f"{lo:g}–{hi:g}"


def summary(base="origin/main", paths=None):
    """What changed in the tables against `base`, as Markdown lines. A move
    of more than 30% is marked: Sami opens the source page before merging."""
    lines = []
    if paths is None:
        gone = subprocess.run(["git", "diff", "--name-only", "--diff-filter=D", base, "--", "[a-z][a-z].json"],
                              cwd=ROOT, capture_output=True, text=True).stdout.split()
        lines += [f"- {Path(f).stem.upper()} **table deleted**: every price of the country is withdrawn ⚠ needs eyes"
                  for f in gone]
    for path, now in tables(paths):
        try:
            old = json.loads(subprocess.run(
                ["git", "show", f"{base}:{path.name}"], cwd=ROOT,
                capture_output=True, text=True, check=True).stdout)
        except (subprocess.CalledProcessError, json.JSONDecodeError):
            old = {"operators": []}
        before = {r["name"]: r for r in old.get("operators", []) if isinstance(r, dict) and "name" in r}
        after = {r["name"]: r for r in now.get("operators", []) if isinstance(r, dict) and "name" in r}
        cc, cur = path.stem.upper(), now.get("currency", "")
        rechecked = []
        for name, r in after.items():
            b = before.get(name)
            if b is None:
                lines.append(f"- {cc} **{name}** added: AC {show(r.get('ac'))}, DC {show(r.get('dc'))} {cur}/kWh ({r.get('source')}) ⚠ needs eyes")
                continue
            moves, flag = [], ""
            for k in ("ac", "dc"):
                if show(b.get(k)) != show(r.get(k)):
                    moves.append(f"{k.upper()} {show(b.get(k))} → {show(r.get(k))}")
                    if _jump(b.get(k), r.get(k)) > 0.3:
                        flag = " ⚠ needs eyes"
            if moves:
                lines.append(f"- {cc} **{name}**: {', '.join(moves)} {cur}/kWh ({r.get('source')}){flag}")
            elif r.get("checked") != b.get("checked"):
                rechecked.append(name)
        for name in before.keys() - after.keys():
            lines.append(f"- {cc} **{name}** removed")
        if rechecked:
            lines.append(f"- {cc} unchanged, checked again: {', '.join(sorted(rechecked))}")
    return lines


def _jump(old, new):
    try:
        a, b = price_range(old), price_range(new)
    except ValueError:
        return 0.0
    if not a or not b:
        return 1.0
    return max(abs(b[0] - a[0]) / a[0], abs(b[1] - a[1]) / a[1])


def due(days, paths=None, today=None, priced=False):
    """Rows not checked for `days` days; with `priced`, only those whose
    price the app shows (an app-only row has none, and nothing checks it)."""
    today = today or dt.date.today()
    out = []
    for path, t in tables(paths):
        for r in t.get("operators", []):
            if priced and all(r.get(k) is None for k in ("ac", "dc", "acTiers", "dcTiers")):
                continue
            checked = dt.date.fromisoformat(r["checked"])
            if (today - checked).days >= days:
                out.append(f"{path.stem.upper()} {r['name']}: checked {r['checked']}")
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("validate")
    v.add_argument("files", nargs="*")
    s = sub.add_parser("summary")
    s.add_argument("base", nargs="?", default="origin/main")
    d = sub.add_parser("due")
    d.add_argument("--days", type=int, default=7)
    d.add_argument("--priced", action="store_true", help="only rows with a price")
    d.add_argument("--fail", action="store_true", help="exit 1 when any row is due (the daily alert)")
    sub.add_parser("by-hand")
    k = sub.add_parser("key")
    k.add_argument("name")
    args = p.parse_args(argv)
    if args.cmd == "validate":
        errors = [e for path, t in tables(args.files) for e in problems(path, t)]
        for e in errors:
            print(f"✗ {e}")
        n = sum(len(t.get("operators", [])) for _, t in tables(args.files))
        print(f"{'ok' if not errors else f'{len(errors)} problem(s)'} · {n} operator rows")
        return 1 if errors else 0
    if args.cmd == "summary":
        print("\n".join(summary(args.base)) or "No changes.")
    elif args.cmd == "due":
        rows = due(args.days, priced=args.priced)
        print("\n".join(rows) or "Nothing due.")
        return 1 if rows and args.fail else 0
    elif args.cmd == "key":
        print(fold(args.name))
    else:
        for path, t in tables():
            for r in t.get("operators", []):
                if r.get("check") == "app":
                    print(f"{path.stem.upper()} {r['name']}: {r.get('source')} ({r.get('note', '')})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
