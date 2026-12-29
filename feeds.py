#!/usr/bin/env python3
"""Builds per-area price files from open OCPI feeds, for the ChargeAhead
backend to match to its stations.

    python3 feeds.py build OUT_DIR [--only nl|de|bg|fr|ie|lt|fi] [--from-files NDW_DIR]
                           [--previous LAST_DIR/ocpi/index.json]
    python3 feeds.py age OUT_DIR/ocpi/index.json --days 3

Sources (checked 2026-11-21):

- Netherlands: NDW open data, CC0 (attribution not required):
  https://opendata.ndw.nu/charging_point_{locations,tariffs}_ocpi.json.gz
- Germany: MobiData BW OCPDB, which merges the Mobilithek AFIR feeds:
  https://api.mobidata-bw.de/ocpdb/api/public/ocpi/2.2/{locations,tariffs}
  Dataset licence Datenlizenz Deutschland BY 2.0; each source has its own
  (`/v1/sources`): CC BY 4.0 sources are credited by name, a source with no
  licence is left out.

Checked 2026-12-29 (`OPEN`), none needs a key:

- Bulgaria: Fines Charging's own public list of its stations.
- France: QualiCharge, the national register, Licence Ouverte 2.0.
- Ireland: Transport Infrastructure Ireland's Data Exchange Platform, CC BY 4.0.
- Lithuania: Via Lietuva, CC BY 4.0.
- Finland: Fintraffic / digitraffic.fi, CC BY 4.0.

Output, one file per 0.2° x 0.2° area (`ocpi/<row>_<col>.json`, row =
floor(lat / 0.2), col = floor(lon / 0.2)) plus `ocpi/index.json`:

    {"cell": "261_24", "importedAt": "...",
     "sources": ["NDW"],                     # credit shown with a price
     "operators": ["EFL"],
     "rates": [[dc, minKw, maxKw, kwhMin, kwhMax, perMin, perSession]],
     "rateSets": [[0, 1]],
     "sites": [[lat, lon, operator, rateSet, source, "2026-11-09", "EUR"]]}

`dc` is 1, 0 or null (any plug); prices include VAT; perMin and perSession
are null when nothing is charged for them. Only prices for paying at the
charger count: OCPI tariffs typed AD_HOC_PAYMENT, or untyped (OCPI: for
every payment). A price whose VAT the feed doesn't give is left out, unless the
operator's own page proves it is without (`NET_PRICES`). Blocking fees (time charged only after a duration) and
parking are left out. Standard library only.

When the German source can't be read, the German sites of the last publish
(beside `--previous`) are published again beside today's Dutch ones, with the
date they were imported. So is a country of `OPEN` that can't be read, or came
back with under half its sites: none of these stops the others. (The
Dutch source failing, or a German answer that is broken, still stops the
publish: yesterday's files stay.)
`importedAt` is the date the app shows ("as of"), so an
area with both has the older one. `index.json` says when each country was
imported (`countriesBuiltAt`), and `age` fails when one is too old. The backend
shows no price from an area older than 30 days.
"""

import argparse
import csv
import datetime as dt
import gzip
import http.client
import io
import json
import math
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CELL = 0.2
NDW = "https://opendata.ndw.nu/"
OCPDB = "https://api.mobidata-bw.de/ocpdb/api/public/"
FINES = "https://public.finescharging.com/v1/locations.geojson"
QUALICHARGE = "https://proxy.transport.data.gouv.fr/resource/qualicharge-irve-"
IRELAND = "https://dxp.tii.ie/ocpi/"
LITHUANIA = "https://ev.vialietuva.lt/ocpi/2.3.0/"
FINLAND = "https://afir.digitraffic.fi/api/charging-network/v1/"
UA = {"User-Agent": "chargeahead-prices/1.0 (+https://github.com/sami79031/chargeahead-prices)"}
MAX_PER_KWH = 5.0   # euros: above this a feed has a unit error, not a price


def get(url, tries=4, headers=None, within=None):
    """[within]: seconds one try may take in all, however slowly it trickles in."""
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={**UA, **(headers or {})}), timeout=120) as r:
                if within is None:
                    data = r.read()
                else:
                    until, parts = time.monotonic() + within, []
                    while part := r.read1(1 << 16):
                        parts.append(part)
                        if time.monotonic() > until:
                            raise TimeoutError(f"not read within {within} s")
                    data = b"".join(parts)
            return gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data
        except Exception:
            if attempt == tries - 1:
                raise
            time.sleep(5 * (attempt + 1))


class SourceDown(Exception):
    """The German source didn't answer, however patiently it was asked."""


class Ocpdb:
    """Asks OCPDB one page at a time, slowly.

    Its rule, as its 429 says it (2026-12-28): "Requests with offset or limit
    >= 500 are limited per client, both in parallelism and per minute. Please
    fetch pages sequentially and retry later." The numbers aren't published.
    Measured that evening, asking once every 20 s: 9 of 16 requests were
    refused, at once, and a page got through after 0 to 4 refusals. Waiting 5
    minutes was refused as often. So a refusal is asked again after a short
    wait, as long as our patience lasts. After a timeout or an error the wait is
    longer: it may still be busy with the page we gave up on.
    """

    PAUSE = 5
    REFUSED = 15
    FAILED = 60
    PATIENCE = 45 * 60          # for the whole import

    def __init__(self, fetch=None, sleep=time.sleep, clock=time.monotonic):
        self._fetch = fetch or (lambda url: get(url, tries=1))
        self._sleep, self._clock = sleep, clock
        self._until = clock() + self.PATIENCE

    def page(self, path):
        while True:
            if self._clock() >= self._until:
                raise SourceDown(f"{path}: not read within {self.PATIENCE // 60} minutes")
            try:
                page = json.loads(self._fetch(OCPDB + path))
                if not isinstance(page, dict) or not isinstance(page.get("items"), list):
                    raise ValueError("an answer without a list")
                self._sleep(self.PAUSE)
                return page
            except (OSError, http.client.HTTPException, ValueError) as error:
                # A request that is wrong stays wrong: only a refusal for
                # now (429), a timeout (408) or a server error is asked again.
                status = getattr(error, "code", None)
                if status and 400 <= status < 500 and status not in (408, 429):
                    raise SourceDown(f"{path}: {error}") from error
                said = str(error) or type(error).__name__
                wait = self.REFUSED if status == 429 else self.FAILED
                if self._clock() + wait > self._until:
                    raise SourceDown(f"{path}: {said}") from error
                print(f"DE: {said}, asking again in {wait} s", file=sys.stderr)
                self._sleep(wait)


def ocpdb_all(source, path):
    items, offset = [], 0
    while True:
        # Sorted, so that no site is missed or read twice between pages.
        page = source.page(f"{path}{'&' if '?' in path else '?'}sorted_by=id&limit=1000&offset={offset}")
        items += page.get("items", [])
        nxt = page.get("next_offset")
        if not nxt or nxt <= offset or not page.get("items"):
            return items
        offset = nxt


# ---------------------------------------------------------------- tariffs

def with_vat(component):
    """A price component's price with VAT, or None when the feed doesn't say
    what VAT applies: OCPI 2.2 says a missing `vat` means none, but most of
    NDW's components leave it out on prices that look like they exclude
    it, and a price 21% too low is worse than none. Reads OCPI 2.2 `vat`
    (percent; 0.21 read as 21%) and OCPDB's `taxes` with `tax_included`."""
    price = float(component.get("price") or 0)
    if price == 0:
        return 0.0
    if "taxes" in component:
        if component.get("tax_included"):
            return price
        taxes = [t for t in component.get("taxes") or []
                 if str(t.get("name", "VAT")).upper() in ("VAT", "BTW", "MWST", "UST", "USTR", "TVA")]
        if not taxes:
            return None
        return price * (1 + sum(float(t.get("percentage") or 0) for t in taxes) / 100)
    vat = component.get("vat")
    if not isinstance(vat, (int, float)) or isinstance(vat, bool):
        return None
    pct = vat * 100 if 0 < vat < 1 else vat
    return price * (1 + pct / 100)


def conditional(restrictions):
    """Whether an element only applies after a duration, or to parking,
    reservations: blocking fees and the like, not the price of charging."""
    r = restrictions or {}
    return any(r.get(k) for k in ("min_duration", "reservation", "min_kwh"))


def any_real_session(restrictions):
    """Whether an element with a condition applies to every charge worth the
    name: a session fee from the first 0.5 kWh or after 5 minutes only spares
    a start that failed."""
    r = restrictions or {}
    return (not r.get("reservation") and float(r.get("min_kwh") or 0) <= 3
            and float(r.get("min_duration") or 0) <= 300)


def tariff_rate(tariff):
    """(kwh_min, kwh_max, per_min, per_session, min_kw, max_kw) for a
    tariff, or None when it isn't a pay-at-the-charger energy price."""
    if tariff.get("type") not in (None, "AD_HOC_PAYMENT"):
        return None
    energy, minutes, flats, bands = [], [], [], set()
    settled = set()   # OCPI: the first element that applies counts, for each type
    for el in tariff.get("elements") or []:
        r = el.get("restrictions") or {}
        always = not any(r.values())
        for c in el.get("price_components") or []:
            kind = c.get("type")
            if kind not in ("ENERGY", "TIME", "FLAT") or kind in settled:
                continue
            if conditional(r) and not (kind == "FLAT" and any_real_session(r)):
                continue
            price = with_vat(c)
            if price is None:
                return None   # VAT unknown: no price rather than a wrong one
            if kind == "ENERGY":
                energy.append(price)
                bands.add(power_band(r))
            elif kind == "TIME":
                minutes.append(price / 60)   # OCPI TIME is per hour
            else:
                flats.append(price)
        if always:
            settled |= {c.get("type") for c in el.get("price_components") or []}
    energy = [e for e in energy if 0 < e < MAX_PER_KWH]
    if not energy:
        return None
    # One band only when every energy price has the same one; prices for
    # several bands become one range over all plugs.
    lo_kw, hi_kw = bands.pop() if len(bands) == 1 else (None, None)
    per_min = max(minutes) if minutes and max(minutes) > 0 else None
    per_session = max(flats) if flats and round(max(flats), 2) > 0 else None
    return (round(min(energy), 4), round(max(energy), 4),
            None if per_min is None else round(per_min, 4),
            None if per_session is None else round(per_session, 2), lo_kw, hi_kw)


def power_band(restrictions):
    """(min_kw, max_kw) from an element's restrictions; a 0 or a band that
    is upside down counts as none."""
    def kw(v):
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None
    lo, hi = kw(restrictions.get("min_power")), kw(restrictions.get("max_power"))
    if lo is not None and hi is not None and lo > hi:
        return (None, None)
    return (lo, hi)


def is_dc(connector):
    pt = str(connector.get("power_type") or "")
    return None if not pt else pt == "DC"


def day(stamp):
    try:
        return dt.datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return None


# ---------------------------------------------------------------- sites

# Each feed's country, roughly: a site outside it is a bad coordinate (or
# a foreign site the feed lists) and is left out.
BOXES = {"NL": (50.7, 53.7, 3.2, 7.3), "DE": (47.2, 55.1, 5.8, 15.1),
         "BG": (41.2, 44.3, 22.3, 28.7), "FR": (41.3, 51.2, -5.3, 9.7), "IE": (51.3, 55.5, -10.8, -5.9),
         "LT": (53.8, 56.5, 20.9, 26.9), "FI": (59.4, 70.2, 19.0, 31.7)}

# The credit shown with a price. Germany's is per source (`ocpdb`).
CREDITS = {"NL": "NDW",
           "BG": "Fines Charging",
           "FR": "QualiCharge (Licence Ouverte 2.0)",
           "IE": "Transport Infrastructure Ireland (CC BY 4.0)",
           "LT": "Via Lietuva (CC BY 4.0)",
           "FI": "Fintraffic / digitraffic.fi (CC BY 4.0)"}


def in_box(lat, lon, box):
    s, n, w, e = box
    return s <= lat <= n and w <= lon <= e


def sites_of(locations, tariffs, source_of, skip_sources=(), evse_tariffs=None, box=None):
    """One site per location with at least one priced connector:
    (lat, lon, operator, rates, source, checked, currency). A connector's
    tariff is found through [evse_tariffs] (EVSE uid -> tariff, OCPI 3.0
    tariff associations, or a list of tariffs when any of them may apply)
    when given, else through its `tariff_ids`."""
    out = []
    for loc in locations:
        src = source_of(loc)
        if src is None or loc.get("source") in skip_sources:
            continue
        coords = loc.get("coordinates") or {}
        try:
            lat, lon = float(coords["latitude"]), float(coords["longitude"])
        except (KeyError, TypeError, ValueError):
            continue
        if box and not in_box(lat, lon, box):
            continue
        groups = set()   # (dc, rate)
        checked, currency = None, None
        for evse in loc.get("evses") or []:
            by_evse = (evse_tariffs or {}).get(evse.get("uid"))
            for con in evse.get("connectors") or []:
                every = isinstance(by_evse, list)
                for t in (by_evse if every else [by_evse] if by_evse
                          else [tariffs.get(tid) for tid in con.get("tariff_ids") or []]):
                    rate = t and tariff_rate(t)
                    if not rate:
                        continue
                    currency = currency or t.get("currency")
                    d = day(t.get("last_updated"))
                    checked = max(filter(None, [checked, d]), default=None)
                    groups.add((is_dc(con), rate))
                    if not every:
                        break
        if not groups or not checked or not currency:
            continue
        # The band is the tariff's own power restriction only: a plug's
        # rating differs between feeds and TomTom (11 vs 22 kW). So two prices
        # for one kind of plug can't be told apart, and are one range: the app
        # would show the first alone.
        merged = {}
        for dc, (lo, hi, per_min, per_session, min_kw, max_kw) in groups:
            merged.setdefault((None if dc is None else int(dc), min_kw, max_kw), []).append(
                (lo, hi, per_min, per_session))
        rates = [[*plug, min(r[0] for r in same), max(r[1] for r in same),
                  *(max((r[i] for r in same if r[i] is not None), default=None) for i in (2, 3))]
                 for plug, same in merged.items()]
        operator = ((loc.get("operator") or {}).get("name") or loc.get("party_id") or "").strip()
        out.append((round(lat, 5), round(lon, 5), operator, sorted(rates, key=str), src, checked, currency))
    return out


def ndw(from_dir=None):
    def load(name):
        if from_dir:
            return json.loads(gzip.decompress((Path(from_dir) / name).read_bytes()))
        return json.loads(get(NDW + name))
    tariffs = {t["id"]: t for t in load("charging_point_tariffs_ocpi.json.gz") if "id" in t}
    locations = load("charging_point_locations_ocpi.json.gz")
    return sites_of(locations, tariffs, lambda loc: CREDITS["NL"], box=BOXES["NL"])


def ocpdb(source=None):
    source = source or Ocpdb()
    sources = {s["uid"]: s for s in source.page("v1/sources?limit=1000").get("items", [])}

    def label(uid):
        s = sources.get(uid)
        if not s or not s.get("attribution_license"):
            return None   # no licence: not ours to use
        name = s.get("attribution_contributor") or s.get("name") or uid
        lic = s.get("attribution_license")
        own = "" if lic in ("cc-zero", "cc0", "cc0/1.0") else f" ({lic.upper().replace('/', ' ')})"
        return f"MobiData BW (dl-de/by-2-0) · {name}{own}"

    # OCPI 3.0: tariffs, and associations saying which EVSEs each applies
    # to and for whom (the 2.2 view's connector tariff_ids don't resolve).
    tariffs = {t["id"]: t for t in ocpdb_all(source, "ocpi/3.0/tariffs") if "id" in t}
    evse_tariffs = {}
    for a in ocpdb_all(source, "ocpi/3.0/tariff-associations"):
        t = tariffs.get(a.get("tariff_id"))
        if not t or a.get("audience") not in (None, "AD_HOC_PAYMENT"):
            continue
        for e in a.get("evses") or []:
            if e.get("evse_uid"):
                evse_tariffs[e["evse_uid"]] = {**t, "type": "AD_HOC_PAYMENT"}
    # Only the sources that have tariffs, and that we may use: a fraction of
    # the 110,000 locations.
    priced = sorted({t.get("source") for t in tariffs.values()} - {None})
    locations = []
    for uid in priced:
        if label(uid) is None:
            print(f"DE: {uid} has no licence, left out", file=sys.stderr)
            continue
        found = ocpdb_all(source, f"ocpi/2.2/locations?source_uid={uid}")
        print(f"DE: {uid} {len(found)} locations", file=sys.stderr)
        locations += found
    return sites_of(locations, tariffs, lambda loc: label(loc.get("source")),
                    evse_tariffs=evse_tariffs, box=BOXES["DE"])


# ---------------------------------------------------------------- open feeds

# Operators whose feed gives no VAT, but whose own page has the same price
# with it, to the cent: the feed's is without. {(country, party): percent}.
# The page proves the VAT, nothing else: that the price is for paying at the
# charger is what the feed says (an untyped tariff is for every payment).
# No other price without VAT is guessed: some operators' are with, others'
# without (ePower's 0.73 is already the price drivers pay, ESB's 0.78 isn't).
NET_PRICES = {
    # Feed 0.66 and 0.78; page, contactless, 0.72 and 0.85 (2026-12-29):
    # https://esb.ie/what-we-do/ecars/price-plans
    ("IE", "ESB"): 9,
    # Feed 0.29 AC and 0.37 DC; page 0.35 and 0.45 "su PVM" (2026-12-29):
    # https://www.eldrive.eu/lt-lt/pricing
    ("LT", "ELD"): 21,
}


def snake(value):
    """Digitraffic's OCPI with OCPI's own names: `priceComponents` ->
    `price_components`."""
    if isinstance(value, dict):
        return {re.sub(r"(?<=[a-z])([A-Z])", r"_\1", k).lower(): snake(v) for k, v in value.items()}
    return [snake(v) for v in value] if isinstance(value, list) else value


def in_force(rule, now, start, end):
    """Whether [now] ("2026-12-29T03:17", UTC) is within the dates, or dates
    and times, a tariff or an element gives. The end is the first moment it no
    longer applies."""
    def at(name):
        return str(rule.get(name) or "")[:16].replace(" ", "T")
    since, until = at(start), at(end)
    return since <= now[:len(since)] and (not until or until > now[:len(until)])


def readable(tariff, country, now):
    """A tariff as `tariff_rate` reads it, or None when it isn't in force or
    can't be read. Numbers may be text (OCPI 2.3), and `tax_included` (2.3) is
    the tariff's. VAT of 0 on a price is a blank filled in: charging is taxed
    in all of these countries."""
    try:
        return _readable(tariff, country, now)
    except (AttributeError, TypeError, ValueError):
        return None   # one odd tariff; were they all, `main` keeps the last good ones


def _readable(tariff, country, now):
    if not in_force(tariff, now, "start_date_time", "end_date_time"):
        return None
    with_tax = str(tariff.get("tax_included")).upper() == "YES"
    elements = []
    for el in tariff.get("elements") or []:
        restrictions = {k: float(v) if k.startswith(("min_", "max_")) and v is not None else v
                        for k, v in (el.get("restrictions") or {}).items()}
        if not in_force(restrictions, now, "start_date", "end_date"):
            continue
        components = []
        for c in el.get("price_components") or []:
            vat = 0 if with_tax else float(c.get("vat") or 0) or NET_PRICES.get((country, tariff.get("party_id")))
            components.append({"type": c.get("type"), "price": float(c.get("price") or 0), "vat": vat})
        elements.append({"price_components": components, "restrictions": restrictions})
    return {**tariff, "elements": elements}


def ocpi_sites(country, locations, tariffs, now):
    found = {t["id"]: readable(t, country, now) for t in tariffs}
    return sites_of(locations, found, lambda loc: CREDITS[country], box=BOXES[country])


def ask(url, headers=None):
    # Twice, 4 minutes each: two files a source, side by side with the others,
    # beside the 50 of the job's 75 minutes that Germany's may need.
    return get(url, tries=2, headers=headers, within=240)


def fines(now):
    """Fines Charging lists a price, or the lowest and highest, per station.
    Its terms (art. 14 and 20) say it is the price for every driver, guests
    paying by card included, with VAT."""
    out = []
    for f in json.loads(ask(FINES))["features"]:
        p, price = f["properties"], f["properties"].get("price_range") or {}
        lon, lat = f["geometry"]["coordinates"][:2]
        lo, hi = price.get("min"), price.get("max")
        if (p.get("restricted") or price.get("currency") != "EUR" or price.get("unit") != "kWh"
                or lo is None or hi is None or not 0 < lo <= hi < MAX_PER_KWH or not in_box(lat, lon, BOXES["BG"])):
            continue
        out.append((round(lat, 5), round(lon, 5), "Fines Charging", [[None, None, None, lo, hi, None, None]],
                    CREDITS["BG"], now[:10], "EUR"))
    return out


def qualicharge(now):
    """The register lists points, and tariffs with the points each is for. It
    keeps every version of a tariff, and ends few: of each, the last saved
    counts (`start` is when it was saved). A point can have several (Electra,
    E-Totem's eco, normal and boost): which one a driver pays isn't said, so
    they are one range. Those for paying at the charger count before those
    that don't say. A point the register says can't be paid per charge has
    no price, whatever its tariff is."""
    def rows(name):
        return csv.DictReader(io.StringIO(ask(QUALICHARGE + name).decode("utf-8-sig")))

    csv.field_size_limit(10 ** 8)
    versions = {}   # point -> {tariff: (saved, the tariff or None)}
    for row in rows("ocpi-tarifs"):
        if row["start"][:16].replace(" ", "T") > now:
            continue
        raw = json.loads(row["raw"])
        tariff = readable(raw, "FR", now) if in_force(row, now, "start", "end") else None
        name = (raw.get("party_id"), raw["id"])
        for point in json.loads(row["id_pdc_itinerance"]):
            known = versions.setdefault(point, {})
            if name not in known or row["start"] > known[name][0]:
                known[name] = (row["start"], tariff)
    by_point = {}
    for point, known in versions.items():
        priced = [t for _, t in known.values() if t and tariff_rate(t)]
        ad_hoc = [t for t in priced if t.get("type") == "AD_HOC_PAYMENT"]
        if priced:
            by_point[point] = ad_hoc or priced
    stations = {}
    for row in rows("statique"):
        point = row["id_pdc_itinerance"]
        if point not in by_point or row["paiement_acte"].lower() == "false":
            continue
        name = row["nom_enseigne"] or row["nom_operateur"]
        try:
            lon, lat = json.loads(row["coordonneesXY"])
        except ValueError:
            continue
        station = stations.setdefault((row["id_station_itinerance"], name), {
            "coordinates": {"latitude": lat, "longitude": lon}, "operator": {"name": name}, "evses": []})

        def has(*plugs):
            return any(row[f"prise_type_{plug}"].lower() == "true" for plug in plugs)

        kinds = [kind for kind, there in (("DC", has("combo_ccs", "chademo")), ("AC", has("2", "ef"))) if there]
        station["evses"].append({"uid": point, "connectors": [{"power_type": k} for k in kinds or [None]]})
    return sites_of(stations.values(), {}, lambda loc: CREDITS["FR"], evse_tariffs=by_point, box=BOXES["FR"])


def ireland(now):
    def of(name, what):
        return [x for cpo in json.loads(ask(IRELAND + name))["cpo"] for x in cpo.get(what) or []]
    return ocpi_sites("IE", of("static", "locations"), of("tariffs", "tariffs"), now)


def lithuania(now):
    def every(name):
        # To the page that brings nothing new: a server may send fewer than
        # asked for.
        items = {}
        while True:
            page = json.loads(ask(f"{LITHUANIA}{name}?offset={len(items)}&limit=10000"))["data"]
            new = {(x.get("party_id"), x["id"]): x for x in page} if page else {}
            if new.keys() <= items.keys():
                return list(items.values())
            items |= new
    return ocpi_sites("LT", every("locations"), every("tariffs"), now)


def finland(now):
    def of(name):
        return snake(json.loads(ask(FINLAND + name, {
            "Digitraffic-User": "chargeahead-prices", "Accept-Encoding": "gzip"})))
    locations = []
    for f in of("locations/all")["features"]:
        p, (lon, lat) = f["properties"], f["geometry"]["coordinates"][:2]
        operator = p.get("operator") or {}
        locations.append({**p, "coordinates": {"latitude": lat, "longitude": lon}, "operator": {
            "name": (operator.get("details") or {}).get("name") or operator.get("party_id")}})
    return ocpi_sites("FI", locations, of("tariffs/all")["tariffs"], now)


OPEN = {"BG": fines, "FR": qualicharge, "IE": ireland, "LT": lithuania, "FI": finland}


def read_open(countries, now):
    """Each country's sites, or the error that kept them away. Read side by
    side: most of the time is waiting for a server."""
    def one(country):
        try:
            return OPEN[country](now)
        except Exception as error:   # whatever it is, the other countries go on
            return error
    if not countries:
        return {}
    with ThreadPoolExecutor(len(countries)) as pool:
        return dict(zip(countries, pool.map(one, countries)))


# ---------------------------------------------------------------- cells

def cell_of(lat, lon):
    return f"{math.floor(lat / CELL)}_{math.floor(lon / CELL)}"


def shrunk(counts, previous, floor=1000, keep=0.5):
    """Countries whose priced sites fell below [keep] of the last publish:
    a feed that failed or changed shape, not a market that halved
    overnight. Publishing then would wipe the country's prices."""
    before = (previous or {}).get("countries") or {}
    return sorted(cc for cc, n in before.items()
                  if isinstance(n, int) and n >= floor and counts.get(cc, 0) < n * keep)


def country_of(site):
    return next((cc for cc, credit in CREDITS.items() if credit == site[4]), "DE")


def stamp(at):
    return at.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def imported_at(index, country):
    """When [country] in a published index was imported."""
    at = (index.get("countriesBuiltAt") or {}).get(country) or index["importedAt"]
    return dt.datetime.fromisoformat(at.replace("Z", "+00:00"))


def last_sites(folder, country):
    """The sites of [country] in the published files in [folder], as
    `sites_of` gave them. A file that is missing or broken raises."""
    folder = Path(folder)
    sites = []
    for key in json.loads((folder / "index.json").read_text())["cells"]:
        cell = json.loads((folder / f"{key}.json").read_text())
        for lat, lon, op, rate_set, src, checked, cur in cell["sites"]:
            site = (lat, lon, cell["operators"][op],
                    [cell["rates"][r] for r in cell["rateSets"][rate_set]],
                    cell["sources"][src], checked, cur)
            if country_of(site) == country:
                sites.append(site)
    return sites


def write_cells(sites, out_dir, now=None, counts=None, kept=None):
    """[kept] says when a country taken from the last publish was imported."""
    now = now or dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    kept = kept or {}
    out = Path(out_dir) / "ocpi"
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.json"):
        old.unlink()
    by_cell = {}
    for s in sites:
        by_cell.setdefault(cell_of(s[0], s[1]), []).append(s)
    sizes = {}
    for key, cell_sites in sorted(by_cell.items()):
        sources, operators, rates, rate_sets = [], [], [], []

        def index(seq, item):
            try:
                return seq.index(item)
            except ValueError:
                seq.append(item)
                return len(seq) - 1

        rows = []
        for lat, lon, op, site_rates, src, checked, cur in cell_sites:
            ids = sorted(index(rates, r) for r in site_rates)
            rows.append([lat, lon, index(operators, op), index(rate_sets, ids),
                         index(sources, src), checked, cur])
        # The date the app shows: never newer than any price in the file.
        imported = min(kept.get(country_of(s), now) for s in cell_sites)
        body = json.dumps({"cell": key, "importedAt": stamp(imported),
                           "sources": sources, "operators": operators, "rates": rates,
                           "rateSets": rate_sets, "sites": rows},
                          ensure_ascii=False, separators=(",", ":"))
        (out / f"{key}.json").write_text(body)
        sizes[key] = len(body)
    (out / "index.json").write_text(json.dumps({
        "importedAt": stamp(now),
        "cellDegrees": CELL, "sites": len(sites), "countries": counts or {},
        "countriesBuiltAt": {cc: stamp(kept.get(cc, now)) for cc in counts or {}},
        "cells": sorted(sizes)}, separators=(",", ":")))
    return sizes


def age(index, days, now=None):
    """The countries in [index] imported more than [days] days ago."""
    now = now or dt.datetime.now(dt.timezone.utc)
    return {cc: at for cc in index.get("countries") or {}
            if now - (at := imported_at(index, cc)) > dt.timedelta(days=days)}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("out")
    b.add_argument("--only", choices=["nl", "de", *(cc.lower() for cc in OPEN)])
    b.add_argument("--from-files", help="read the NDW files from this folder instead")
    b.add_argument("--previous", help="the last published index.json, its files beside it: refuse to publish a "
                                      "country that shrank by half, and keep Germany's when its source is down")
    a = sub.add_parser("age", help="fail when a country's prices are old")
    a.add_argument("index")
    a.add_argument("--days", type=int, required=True)
    args = p.parse_args(argv)
    if args.cmd == "age":
        index = json.loads(Path(args.index).read_text())
        old = age(index, args.days)
        for cc, at in old.items():
            print(f"::error::{cc}: its source has not been read since {stamp(at)}, the last good prices are shown")
        never = [cc for cc in ("NL", "DE", *OPEN) if cc not in (index.get("countries") or {})]
        for cc in never:
            print(f"::error::{cc}: its source has not been read, it has no prices")
        return 1 if old or never else 0
    # One that is missing or unreadable raises: never published unchecked.
    previous = json.loads(Path(args.previous).read_text()) if args.previous else None
    sites, counts, kept = [], {}, {}
    if args.only in (None, "nl"):
        nl = ndw(args.from_files)
        print(f"NL: {len(nl)} priced sites", file=sys.stderr)
        sites += nl
        counts["NL"] = len(nl)
    if args.only in (None, "de"):
        try:
            de = ocpdb()
        except SourceDown as down:
            de = last_sites(Path(args.previous).parent, "DE") if previous else []
            if not de:
                raise
            kept["DE"] = imported_at(previous, "DE")
            print(f"::warning::DE: {down}. Its last good prices, of {stamp(kept['DE'])}, are kept")
        print(f"DE: {len(de)} priced sites", file=sys.stderr)
        sites += de
        counts["DE"] = len(de)
    now = dt.datetime.now(dt.timezone.utc).isoformat()[:16]
    for cc, found in read_open([cc for cc in OPEN if args.only in (None, cc.lower())], now).items():
        before = ((previous or {}).get("countries") or {}).get(cc, 0)
        why = None
        if isinstance(found, Exception):
            why = f"{type(found).__name__}: {found}"
        elif len(found) < max(1, before * 0.5):
            why = f"{len(found)} priced sites, {before} the last time"
        if why:
            print(f"::warning::{cc}: {why}. " + ("Its last good prices are kept" if before else "It has no prices"))
            if not before:
                continue
            found, kept[cc] = last_sites(Path(args.previous).parent, cc), imported_at(previous, cc)
        print(f"{cc}: {len(found)} priced sites", file=sys.stderr)
        sites += found
        counts[cc] = len(found)
    if previous:
        if bad := shrunk(counts, previous):
            print(f"refusing to publish: {', '.join(bad)} fell below half of the last import "
                  f"({previous.get('countries')} -> {counts}); yesterday's files stay", file=sys.stderr)
            return 1
    sizes = write_cells(sites, args.out, counts=counts, kept=kept)
    big = max(sizes.values(), default=0)
    print(f"{len(sites)} sites in {len(sizes)} cells, largest {big // 1024} KiB", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
