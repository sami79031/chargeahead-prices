"""Run: python3 -m unittest discover -s tests"""

import contextlib
import datetime as dt
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import feeds  # noqa: E402

AD_HOC = {"id": "t1", "currency": "EUR", "type": "AD_HOC_PAYMENT", "last_updated": "2026-11-09T11:50:36Z",
          "elements": [{"price_components": [{"type": "ENERGY", "price": 0.5, "vat": 21, "step_size": 1},
                                             {"type": "TIME", "price": 1.2, "vat": 21, "step_size": 60}]},
                       {"price_components": [{"type": "TIME", "price": 6.0, "vat": 21}],
                        "restrictions": {"min_duration": 5400}}]}


class TariffTest(unittest.TestCase):
    def test_energy_and_time_with_vat_blocking_fee_left_out(self):
        lo, hi, per_min, per_session, _, _ = feeds.tariff_rate(AD_HOC)
        self.assertEqual((lo, hi), (0.605, 0.605))
        self.assertAlmostEqual(per_min, 1.2 * 1.21 / 60, places=4)
        self.assertIsNone(per_session)

    def test_ocpdb_taxes(self):
        t = {"type": "AD_HOC_PAYMENT", "elements": [{"price_components": [
            {"type": "ENERGY", "price": 0.496, "taxes": [{"name": "VAT", "percentage": "19"}], "tax_included": False}]}]}
        self.assertEqual(feeds.tariff_rate(t)[0], round(0.496 * 1.19, 4))
        t["elements"][0]["price_components"][0]["tax_included"] = True
        self.assertEqual(feeds.tariff_rate(t)[0], 0.496)

    def test_a_session_fee_from_the_first_half_kwh_is_a_session_fee(self):
        def fee(price=1.0, **restrictions):
            return feeds.tariff_rate({"type": None, "elements": [
                {"price_components": [{"type": "FLAT", "price": price, "vat": 20}], "restrictions": restrictions},
                {"price_components": [{"type": "ENERGY", "price": 0.3, "vat": 20}]}]})[3]
        self.assertEqual(fee(min_kwh=0.5), 1.2)
        self.assertEqual(fee(min_kwh=1, min_duration=300), 1.2)
        self.assertIsNone(fee(min_duration=3600))
        self.assertIsNone(fee(min_kwh=20))
        self.assertIsNone(fee(reservation="RESERVATION"))
        self.assertIsNone(fee(price=0.0001))

    def test_what_follows_a_price_that_always_applies_never_does(self):
        def energy(price, **restrictions):
            return {"price_components": [{"type": "ENERGY", "price": price, "vat": 20}], "restrictions": restrictions}
        t = {"type": None, "elements": [energy(0.5), energy(0.1, start_time="02:00"), energy(0.9)]}
        self.assertEqual(feeds.tariff_rate(t)[:2], (0.6, 0.6))
        # Before it, a price for some hours does.
        t = {"type": None, "elements": [energy(0.25, start_time="22:00", end_time="06:00"), energy(0.5), energy(0.9)]}
        self.assertEqual(feeds.tariff_rate(t)[:2], (0.3, 0.6))

    def test_unknown_vat_gives_no_price(self):
        t = {"type": None, "elements": [{"price_components": [{"type": "ENERGY", "price": 0.36, "vat": None}]}]}
        self.assertIsNone(feeds.tariff_rate(t))
        t["elements"][0]["price_components"][0]["vat"] = 0.21   # a fraction, read as 21%
        self.assertEqual(feeds.tariff_rate(t)[0], round(0.36 * 1.21, 4))
        free_time = {"type": None, "elements": [{"price_components": [
            {"type": "ENERGY", "price": 0.5, "vat": 21}, {"type": "TIME", "price": 0, "vat": None}]}]}
        self.assertIsNotNone(feeds.tariff_rate(free_time), "a free component needs no VAT")

    def test_power_bands_only_from_restrictions(self):
        def tariff(*bands):
            return {"type": None, "elements": [
                {"price_components": [{"type": "ENERGY", "price": p, "vat": 21}], "restrictions": r}
                for p, r in bands]}
        one = feeds.tariff_rate(tariff((0.5, {"min_power": 50})))
        self.assertEqual(one[4:], (50.0, None))
        zero = feeds.tariff_rate(tariff((0.5, {"min_power": 150, "max_power": 0})))
        self.assertEqual(zero[4:], (150.0, None), "max_power 0 is no limit")
        upside = feeds.tariff_rate(tariff((0.5, {"min_power": 150, "max_power": 50})))
        self.assertEqual(upside[4:], (None, None))
        two = feeds.tariff_rate(tariff((0.4, {"max_power": 50}), (0.6, {"min_power": 50})))
        self.assertEqual(two[:2], (0.484, 0.726))
        self.assertEqual(two[4:], (None, None), "several bands become one range")

    def test_only_paying_at_the_charger(self):
        self.assertIsNone(feeds.tariff_rate({**AD_HOC, "type": "REGULAR"}))
        self.assertIsNotNone(feeds.tariff_rate({**AD_HOC, "type": None}))
        no_energy = {"type": None, "elements": [{"price_components": [{"type": "TIME", "price": 1}]}]}
        self.assertIsNone(feeds.tariff_rate(no_energy))
        typo = {"type": None, "elements": [{"price_components": [{"type": "ENERGY", "price": 49}]}]}
        self.assertIsNone(feeds.tariff_rate(typo))


class SitesTest(unittest.TestCase):
    def location(self, **kw):
        return {"id": "L1", "coordinates": {"latitude": "52.36878", "longitude": "4.92901"},
                "operator": {"name": "Fastned"}, "evses": [
                    {"connectors": [{"power_type": "DC", "max_electric_power": 300000, "tariff_ids": ["t1"]}]},
                    {"connectors": [{"power_type": "DC", "max_electric_power": 50000, "tariff_ids": ["t1"]}]},
                    {"connectors": [{"power_type": "AC_3_PHASE", "max_electric_power": 22000, "tariff_ids": ["missing"]}]}],
                **kw}

    def test_a_site_per_priced_location(self):
        [site] = feeds.sites_of([self.location()], {"t1": AD_HOC}, lambda loc: "NDW")
        lat, lon, op, rates, src, checked, cur = site
        self.assertEqual((lat, lon, op, src, checked, cur), (52.36878, 4.92901, "Fastned", "NDW", "2026-11-09", "EUR"))
        self.assertEqual(len(rates), 1)
        # No band: the tariff has no power restriction.
        self.assertEqual(rates[0][:5], [1, None, None, 0.605, 0.605])

    def test_tariffs_found_through_evse_associations(self):
        loc = self.location()
        for i, evse in enumerate(loc["evses"]):
            evse["uid"] = f"e{i}"
            for con in evse["connectors"]:
                con["tariff_ids"] = ["does-not-resolve"]
        [site] = feeds.sites_of([loc], {}, lambda l: "X", evse_tariffs={"e0": AD_HOC})
        self.assertEqual(site[3][0][:5], [1, None, None, 0.605, 0.605])

    def test_sites_outside_the_country_are_left_out(self):
        far = self.location(coordinates={"latitude": "39.6", "longitude": "-95.8"})
        self.assertEqual(feeds.sites_of([far], {"t1": AD_HOC}, lambda l: "NDW", box=feeds.BOXES["NL"]), [])

    def test_unlicensed_and_unpriced_locations_are_left_out(self):
        self.assertEqual(feeds.sites_of([self.location()], {"t1": AD_HOC}, lambda loc: None), [])
        self.assertEqual(feeds.sites_of([self.location()], {}, lambda loc: "NDW"), [])


class ShrinkTest(unittest.TestCase):
    def test_a_country_that_halved_is_not_published(self):
        previous = {"countries": {"NL": 47000, "DE": 26000}}
        self.assertEqual(feeds.shrunk({"NL": 47100, "DE": 0}, previous), ["DE"])
        self.assertEqual(feeds.shrunk({"NL": 30000, "DE": 25000}, previous), [])
        self.assertEqual(feeds.shrunk({"NL": 10}, None), [])

    def test_a_previous_index_that_cannot_be_read_publishes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(feeds, "ndw", return_value=[]):
            broken = Path(tmp) / "index.json"
            for text in (None, "<html>"):
                if text:
                    broken.write_text(text)
                with self.assertRaises((OSError, ValueError)):
                    feeds.main(["build", f"{tmp}/out", "--only", "nl", "--previous", str(broken)])
            self.assertFalse((Path(tmp) / "out").exists())


def refusal(code):
    return urllib.error.HTTPError("https://x", code, "no", {}, None)


class Server:
    """OCPDB, answering what it is told to; time passes only by waiting."""

    def __init__(self, *answers):
        self.answers, self.urls, self.waits, self.now = list(answers), [], [], 0
        self.source = feeds.Ocpdb(fetch=self.fetch, sleep=self.sleep, clock=lambda: self.now)

    def fetch(self, url):
        self.urls.append(url)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.now += seconds


class OcpdbTest(unittest.TestCase):
    def setUp(self):
        quiet = contextlib.redirect_stderr(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def test_pages_are_asked_one_by_one_with_a_pause_after_each(self):
        s = Server('{"items": [1, 2], "next_offset": 1000}', '{"items": [3]}')
        self.assertEqual(feeds.ocpdb_all(s.source, "locations?source_uid=a"), [1, 2, 3])
        self.assertEqual([u.split("locations")[1] for u in s.urls],
                         [f"?source_uid=a&sorted_by=id&limit=1000&offset={o}" for o in (0, 1000)])
        self.assertEqual(s.waits, [feeds.Ocpdb.PAUSE] * 2)

    def test_a_refusal_a_timeout_or_a_broken_answer_is_asked_again(self):
        s = Server(refusal(429), TimeoutError(), refusal(502), "<html>",
                   '{"message": "maintenance"}', '{"items": []}', refusal(429), '{"items": []}')
        s.source.page("a")
        self.assertEqual(s.waits, [15, 60, 60, 60, 60, 5])
        s.source.page("b")
        self.assertEqual(s.waits[6:], [15, 5])

    def test_it_gives_up_within_its_patience(self):
        s = Server(refusal(429))
        with self.assertRaises(feeds.SourceDown):
            s.source.page("a")
        self.assertLessEqual(s.now, feeds.Ocpdb.PATIENCE)
        self.assertGreater(s.now, feeds.Ocpdb.PATIENCE - 16)

    def test_a_server_that_answers_too_slowly_is_given_up_too(self):
        s = Server('{"items": [1], "next_offset": 1}')
        s.source.PAUSE = 600
        s.source._sleep(feeds.Ocpdb.PATIENCE)
        with self.assertRaisesRegex(feeds.SourceDown, "not read within 45 minutes"):
            feeds.ocpdb_all(s.source, "a")

    def test_a_wrong_request_is_not_asked_again(self):
        s = Server(refusal(404))
        with self.assertRaises(feeds.SourceDown):
            s.source.page("a")
        self.assertEqual((len(s.urls), s.waits), (1, []))


class KeptTest(unittest.TestCase):
    """The German source down: its last good prices beside today's Dutch ones."""

    NL = (52.36, 4.90, "EFL", [[1, 50.0, 300.0, 0.69, 0.69, None, None]], "NDW", "2026-11-01", "EUR")
    BORDER = (51.90, 6.10, "Fastned", [[None, None, None, 0.7, 0.7, None, 0.35]], "NDW", "2026-11-01", "EUR")
    DE = [(51.91, 6.11, "EnBW", [[0, None, None, 0.49, 0.59, 0.1, None], [1, None, None, 0.6, 0.6, None, None]],
           "MobiData BW · EnBW", "2026-11-02", "EUR"),
          (48.137, 11.575, "", [[1, None, None, 0.59, 0.59, None, None]], "MobiData BW · X", "2026-11-03", "EUR")]
    DAY = dt.datetime(2026, 12, 24, 3, 17, tzinfo=dt.timezone.utc)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        # The other countries have tests of their own; here none is asked for.
        nothing = mock.patch.object(feeds, "OPEN", {})
        nothing.start()
        self.addCleanup(nothing.stop)
        feeds.write_cells([self.NL, self.BORDER, *self.DE], self.tmp / "last", now=self.DAY,
                          counts={"NL": 2, "DE": 2})

    def build(self, out, last, german):
        printed = io.StringIO()
        with mock.patch.object(feeds, "ndw", return_value=[self.NL, self.BORDER]), \
                mock.patch.object(feeds, "ocpdb", **german), \
                contextlib.redirect_stdout(printed), contextlib.redirect_stderr(io.StringIO()):
            code = feeds.main(["build", str(self.tmp / out), "--previous", str(self.tmp / last / "ocpi" / "index.json")])
        return code, printed.getvalue()

    def read(self, out, name):
        return json.loads((self.tmp / out / "ocpi" / f"{name}.json").read_text())

    def test_the_last_german_prices_are_kept_with_their_own_date(self):
        # Two days in a row, the second from what the first published.
        for last, out in (("last", "one"), ("one", "two")):
            code, said = self.build(out, last, {"side_effect": feeds.SourceDown("429")})
            self.assertEqual(code, 0)
            self.assertIn("::warning::DE: 429. Its last good prices, of 2026-12-24T03:17:00Z", said)
        self.assertCountEqual(feeds.last_sites(self.tmp / "two" / "ocpi", "DE"), self.DE)
        index = self.read("two", "index")
        self.assertEqual(index["countries"], {"NL": 2, "DE": 2})
        self.assertEqual(index["countriesBuiltAt"]["DE"], "2026-12-24T03:17:00Z")
        self.assertEqual(index["countriesBuiltAt"]["NL"], index["importedAt"])
        # The app shows a file's date: the old one wherever a German price is.
        self.assertEqual(self.read("two", feeds.cell_of(48.137, 11.575))["importedAt"], "2026-12-24T03:17:00Z")
        self.assertEqual(self.read("two", feeds.cell_of(51.90, 6.10))["importedAt"], "2026-12-24T03:17:00Z")
        self.assertEqual(self.read("two", feeds.cell_of(52.36, 4.90))["importedAt"], index["importedAt"])

    def test_once_the_source_answers_everything_is_new_again(self):
        self.build("one", "last", {"side_effect": feeds.SourceDown("429")})
        self.build("two", "one", {"return_value": self.DE})
        index = self.read("two", "index")
        self.assertEqual(set(index["countriesBuiltAt"].values()), {index["importedAt"]})
        self.assertEqual(self.read("two", feeds.cell_of(51.90, 6.10))["importedAt"], index["importedAt"])

    def test_with_nothing_to_keep_nothing_is_published(self):
        with mock.patch.object(feeds, "ndw", return_value=[self.NL]), \
                mock.patch.object(feeds, "ocpdb", side_effect=feeds.SourceDown("429")), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(feeds.SourceDown):
            feeds.main(["build", str(self.tmp / "out")])
        self.assertFalse((self.tmp / "out").exists())

    def test_a_broken_german_answer_is_no_reason_to_keep_the_old_ones(self):
        with self.assertRaises(KeyError):
            self.build("one", "last", {"side_effect": KeyError("uid")})

    def test_age_names_the_country_whose_prices_are_old(self):
        self.build("one", "last", {"side_effect": feeds.SourceDown("429")})
        index = self.read("one", "index")
        index["importedAt"] = index["countriesBuiltAt"]["NL"] = "2026-12-27T04:00:00Z"
        three = dt.timedelta(days=3)
        self.assertEqual(feeds.age(index, 3, self.DAY + three), {})
        self.assertEqual(feeds.age(index, 3, self.DAY + three + dt.timedelta(minutes=1)), {"DE": self.DAY})
        # An index from before `countriesBuiltAt` has one date for all.
        del index["countriesBuiltAt"]
        self.assertEqual(feeds.age(index, 3, self.DAY + three + dt.timedelta(hours=1)), {})


class TwoPricesTest(unittest.TestCase):
    def test_two_prices_for_one_kind_of_plug_are_one_range(self):
        def tariff(id, price, *more):
            return {"id": id, "currency": "EUR", "last_updated": "2026-12-20", "elements": [
                {"price_components": [{"type": "ENERGY", "price": price, "vat": 0}, *more]}]}
        tariffs = {t["id"]: t for t in (tariff("slow", 0.35), tariff("fast", 0.47, {"type": "FLAT", "price": 1, "vat": 0}),
                                        tariff("ac", 0.25))}
        site = {"coordinates": {"latitude": 54.9, "longitude": 23.9}, "evses": [{"connectors": [
            {"power_type": "DC", "tariff_ids": ["slow"]}, {"power_type": "DC", "tariff_ids": ["fast"]},
            {"power_type": "AC", "tariff_ids": ["ac"]}]}]}
        self.assertEqual(feeds.sites_of([site], tariffs, lambda _: "X")[0][3], [
            [0, None, None, 0.25, 0.25, None, None], [1, None, None, 0.35, 0.47, None, 1]])


class DeadlineTest(unittest.TestCase):
    def test_a_server_that_trickles_is_given_up(self):
        clock = iter(range(0, 10_000, 50))
        answer = mock.MagicMock()
        answer.__enter__.return_value.read1.return_value = b"x"
        with mock.patch("urllib.request.urlopen", return_value=answer), \
                mock.patch.object(feeds.time, "monotonic", lambda: next(clock)), \
                self.assertRaisesRegex(TimeoutError, "not read within 240 s"):
            feeds.get("https://x", tries=1, within=240)


class OpenFeedsTest(unittest.TestCase):
    """The five sources read without a key, each from what its server sends."""

    NOW = "2026-12-29T03:17"
    TODAY = NOW[:10]

    def served(self, pages):
        """Answers `ask` by the end of the address; anything else fails."""
        def ask(url, headers=None):
            self.asked.append((url, headers))
            for end, body in pages.items():
                if end in url:
                    return body.encode() if isinstance(body, str) else json.dumps(body).encode()
            raise AssertionError(url)
        self.asked = []
        patch = mock.patch.object(feeds, "ask", ask)
        patch.start()
        self.addCleanup(patch.stop)

    @staticmethod
    def tariff(id="t", price=0.4, vat=21, party="XXX", restrictions=None, **more):
        return {"id": id, "party_id": party, "currency": "EUR", "last_updated": "2026-12-20T10:00:00Z",
                "elements": [{"price_components": [{"type": "ENERGY", "price": price, "vat": vat}],
                              "restrictions": restrictions}], **more}

    def rate(self, tariff, country="LT"):
        t = feeds.readable(tariff, country, self.NOW)
        rate = t and feeds.tariff_rate(t)
        return rate and rate[:2]

    def test_prices_written_as_text_and_tax_included(self):
        self.assertEqual(self.rate(self.tariff(price="0.2479", vat="21.0000")), (0.3, 0.3))
        self.assertEqual(self.rate(self.tariff(price="0.40", vat="21.0000", tax_included="NO")), (0.484, 0.484))
        self.assertEqual(self.rate(self.tariff(price="0.40", vat=None, tax_included="YES")), (0.4, 0.4))
        self.assertEqual(self.rate(self.tariff(price="0.40", vat="21.0000", tax_included="YES")), (0.4, 0.4))

    def test_vat_not_given_or_zero_is_no_price(self):
        for vat in (None, 0, "0.0000"):
            self.assertIsNone(self.rate(self.tariff(vat=vat)))
            self.assertIsNone(self.rate(self.tariff(vat=vat, tax_included="N/A")))

    def test_an_operator_whose_page_proves_its_prices_are_without_vat(self):
        # What a driver pays by contactless card, on ESB's own page.
        self.assertEqual(self.rate(self.tariff(price=0.66, vat=None, party="ESB"), "IE"), (0.7194, 0.7194))
        self.assertEqual(self.rate(self.tariff(price=0.78, vat=None, party="ESB"), "IE"), (0.8502, 0.8502))
        self.assertEqual(self.rate(self.tariff(price="0.3700", vat=None, party="ELD")), (0.4477, 0.4477))
        # The same letters elsewhere are another company.
        self.assertIsNone(self.rate(self.tariff(vat=None, party="ESB"), "LT"))

    def test_only_what_is_in_force_today(self):
        self.assertIsNone(self.rate(self.tariff(end_date_time="2026-12-01T00:00:00Z")))
        self.assertIsNone(self.rate(self.tariff(start_date_time="2027-01-01T00:00:00Z")))
        self.assertIsNotNone(self.rate(self.tariff(start_date_time="2026-12-01T00:00:00Z", end_date_time=None)))
        self.assertIsNone(self.rate(self.tariff(restrictions={"start_date": "2026-12-01", "end_date": "2026-12-29"})))
        self.assertIsNotNone(self.rate(self.tariff(restrictions={"start_date": "2026-12-29", "end_date": "2026-12-30"})))

    def test_a_time_later_today_is_not_yet(self):
        self.assertIsNone(self.rate(self.tariff(start_date_time="2026-12-29T23:00:00Z")))
        self.assertIsNotNone(self.rate(self.tariff(start_date_time="2026-12-29 03:00:00+00:00")))
        self.assertIsNotNone(self.rate(self.tariff(end_date_time="2026-12-29T23:00:00Z")))

    def test_power_limits_written_as_text(self):
        t = feeds.readable(self.tariff(restrictions={"min_power": "50.0000", "max_power": None}), "LT", self.NOW)
        self.assertEqual(feeds.tariff_rate(t)[4:], (50.0, None))

    def test_a_tariff_that_cant_be_read_is_left_out_alone(self):
        self.assertIsNone(self.rate(self.tariff(price="n/a")))

    def test_a_price_for_an_app_or_contract_is_left_out(self):
        self.assertIsNone(self.rate(self.tariff(type="REGULAR")))
        self.assertIsNotNone(self.rate(self.tariff(type="AD_HOC_PAYMENT")))

    def test_fines(self):
        def station(lo, hi, lon=23.3, lat=42.7, currency="EUR", **more):
            return {"geometry": {"coordinates": [lon, lat]}, "properties": {
                "price_range": {"min": lo, "max": hi, "currency": currency, "unit": "kWh"}, **more}}
        self.served({"finescharging": {"features": [
            station(0.45, 0.45, restricted=False), station(0.38, 0.45, lon=27.9, lat=43.2),
            station(0.45, 0.45, restricted=True), station(0.45, 0.45, lon=42.7, lat=23.3),
            station(0, 0), station(0.9, 0.9, currency="BGN"),
            {"geometry": {"coordinates": [23, 42]}, "properties": {"price_range": None}}]}})
        self.assertEqual(feeds.fines(self.NOW), [
            (42.7, 23.3, "Fines Charging", [[None, None, None, 0.45, 0.45, None, None]], "Fines Charging", self.TODAY, "EUR"),
            (43.2, 27.9, "Fines Charging", [[None, None, None, 0.38, 0.45, None, None]], "Fines Charging", self.TODAY, "EUR")])

    def csv(self, rows):
        out = io.StringIO()
        writer = feeds.csv.DictWriter(out, rows[0])
        writer.writeheader()
        writer.writerows(rows)
        return out.getvalue()

    def test_france_takes_each_tariffs_last_version_and_paying_at_the_charger_first(self):
        def row(start, price, points, type="AD_HOC_PAYMENT", end="", id="t"):
            return {"start": f"{start} 00:20:00+00:00", "end": end, "id_pdc_itinerance": json.dumps(points),
                    "raw": json.dumps(self.tariff(id, price=price, vat=20, type=type))}

        def point(id, station="S1", paid="True", **plugs):
            return {"id_pdc_itinerance": id, "id_station_itinerance": station, "nom_enseigne": "", "nom_operateur": "Izi",
                    "paiement_acte": paid,
                    "coordonneesXY": "[2.35, 48.85]",
                    **{f"prise_type_{k}": str(plugs.get(k, False)) for k in ("ef", "2", "combo_ccs", "chademo")}}
        self.served({
            "tarifs": self.csv([
                row("2026-12-28", 0.5, ["A", "B", "F"]), row("2026-12-27", 0.3, ["A"]),      # an older version
                row("2026-12-29", 0.2, ["A"], type=None, id="any"),                      # doesn't say for whom
                row("2026-12-20", 0.25, ["C"], type=None, id="any2"),
                row("2026-12-29", 0.9, ["B"], type="REGULAR", id="app"),
                row("2026-12-27", 0.9, ["B"], end="2026-12-28", id="ended"),
                row("2026-12-30", 0.9, ["B"]),                                          # tomorrow's
                row("2026-10-01", 0.35, ["E"], id="eco"), row("2026-10-01", 0.45, ["E"], id="boost")]),
            "statique": self.csv([
                point("A", combo_ccs=True), point("B", combo_ccs=True, **{"2": True}),
                point("C", station="S2", **{"2": True}), point("D", station="S3"),
                point("E", station="S4", combo_ccs=True), point("F", station="S5", paid="False", combo_ccs=True)])})
        sites = feeds.qualicharge(self.NOW)
        self.assertEqual([s[3] for s in sites], [
            [[0, None, None, 0.6, 0.6, None, None], [1, None, None, 0.6, 0.6, None, None]],
            [[0, None, None, 0.3, 0.3, None, None]],
            [[1, None, None, 0.42, 0.54, None, None]]])   # several that may apply: a range
        self.assertEqual({(s[2], s[4]) for s in sites}, {("Izi", "QualiCharge (Licence Ouverte 2.0)")})

    def test_ireland(self):
        location = {"coordinates": {"latitude": "53.35", "longitude": "-6.26"}, "operator": {"name": "ESB ecars"},
                    "evses": [{"uid": "e", "connectors": [{"power_type": "DC", "tariff_ids": ["t"]}]}]}
        self.served({"static": {"cpo": [{"locations": [location]}, {"locations": None}]},
                     "tariffs": {"cpo": [{"tariffs": [self.tariff(price=0.78, vat=None, party="ESB")]}]}})
        self.assertEqual(feeds.ireland(self.NOW), [
            (53.35, -6.26, "ESB ecars", [[1, None, None, 0.8502, 0.8502, None, None]],
             "Transport Infrastructure Ireland (CC BY 4.0)", "2026-12-20", "EUR")])

    def test_lithuania_is_read_to_its_last_page(self):
        a, b, c = ({"party_id": "X", "id": x} for x in "abc")
        for pages in ({"offset=0&": [a, b], "offset=2&": [c], "offset=3&": []},
                      {"offset": [a, b, c]}):   # a server that ignores the offset
            self.served({k: {"data": v} for k, v in pages.items()})
            with mock.patch.object(feeds, "ocpi_sites", side_effect=lambda cc, locs, tariffs, now: (locs, tariffs)):
                self.assertEqual(feeds.lithuania(self.NOW), ([a, b, c], [a, b, c]))

    def test_finland_writes_ocpi_its_own_way(self):
        self.served({
            "locations/all": {"features": [{
                "geometry": {"coordinates": [24.94, 60.17]},
                "properties": {"operator": {"partyId": "ABC", "details": {"name": "K-Lataus"}},
                               "evses": [{"id": "e", "connectors": [{"powerType": "DC", "tariffIds": ["t"]},
                                                                    {"powerType": "DC", "tariffIds": None}]}]}}]},
            "tariffs/all": {"tariffs": [{
                "id": "t", "partyId": "ABC", "currency": "EUR", "type": "AD_HOC_PAYMENT", "taxIncluded": "NO",
                "lastUpdated": "2026-12-20T10:00:00Z", "elements": [
                    {"priceComponents": [{"type": "ENERGY", "price": 0.2, "vat": 25.5}], "restrictions": {"minPower": 50}},
                    {"priceComponents": [{"type": "TIME", "price": 9, "vat": 25.5}], "restrictions": {"minDuration": 3600}}]}]}})
        self.assertEqual(feeds.finland(self.NOW), [
            (60.17, 24.94, "K-Lataus", [[1, 50.0, None, 0.251, 0.251, None, None]],
             "Fintraffic / digitraffic.fi (CC BY 4.0)", "2026-12-20", "EUR")])
        self.assertEqual(self.asked[0][1]["Digitraffic-User"], "chargeahead-prices")


class OneSourceNeverStopsTheOthersTest(unittest.TestCase):
    DAY = dt.datetime(2026, 12, 28, 3, 17, tzinfo=dt.timezone.utc)
    NL = (52.36, 4.90, "EFL", [[1, 50.0, 300.0, 0.69, 0.69, None, None]], "NDW", "2026-11-01", "EUR")

    def site(self, cc, i=0):
        lat, lon = {"BG": (42.7, 23.3), "IE": (53.3, -6.3)}[cc]
        return (round(lat + i / 100, 5), lon, "X", [[None, None, None, 0.45, 0.45, None, None]],
                feeds.CREDITS[cc], "2026-12-28", "EUR")

    def build(self, out, bg, ie, last=None):
        def answer(got):
            return mock.Mock(side_effect=got) if isinstance(got, Exception) else mock.Mock(return_value=got)
        said = io.StringIO()
        with mock.patch.object(feeds, "OPEN", {"BG": answer(bg), "IE": answer(ie)}), \
                mock.patch.object(feeds, "ndw", return_value=[self.NL]), \
                mock.patch.object(feeds, "ocpdb", return_value=[]), \
                contextlib.redirect_stdout(said), contextlib.redirect_stderr(io.StringIO()):
            code = feeds.main(["build", str(self.tmp / out),
                               *(["--previous", str(self.tmp / last / "ocpi" / "index.json")] if last else [])])
            index = json.loads((self.tmp / out / "ocpi" / "index.json").read_text())
            old = feeds.main(["age", str(self.tmp / out / "ocpi" / "index.json"), "--days", "3"])
        self.assertEqual(code, 0)
        return index, said.getvalue(), old

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_one_that_fails_keeps_its_last_good_prices(self):
        four = [self.site("BG", i) for i in range(4)]
        first, _, old = self.build("one", four, [self.site("IE")])
        self.assertEqual((first["countries"], old), ({"NL": 1, "DE": 0, "BG": 4, "IE": 1}, 0))
        # An error of any kind, or under half of its sites.
        for i, bad in enumerate((OSError("down"), KeyError("features"), four[:1], [])):
            index, said, _ = self.build(f"next{i}", bad, [self.site("IE")], last="one")
            self.assertEqual(index["countries"], {"NL": 1, "DE": 0, "BG": 4, "IE": 1})
            self.assertEqual(index["countriesBuiltAt"]["BG"], first["importedAt"])
            self.assertIn("::warning::BG: ", said)
            self.assertNotIn("::warning::IE", said)
            self.assertCountEqual(feeds.last_sites(self.tmp / f"next{i}" / "ocpi", "BG"), four)

    def test_one_never_read_has_no_prices_and_the_run_says_so(self):
        index, said, old = self.build("one", OSError("down"), [self.site("IE")])
        self.assertEqual(index["countries"], {"NL": 1, "DE": 0, "IE": 1})
        self.assertIn("::warning::BG: OSError: down. It has no prices", said)
        self.assertIn("::error::BG: its source has not been read", said)
        self.assertEqual(old, 1)


class CellsTest(unittest.TestCase):
    def test_cells_share_rates_and_list_an_index(self):
        sites = [(52.36878, 4.92901, "Fastned", [[1, 50.0, 300.0, 0.69, 0.69, None, None]], "NDW", "2026-11-09", "EUR"),
                 (52.36, 4.90, "EFL", [[1, 50.0, 300.0, 0.69, 0.69, None, None]], "NDW", "2026-11-01", "EUR"),
                 (48.137, 11.575, "EnBW", [[1, 50.0, 300.0, 0.59, 0.59, None, None]], "X", "2026-11-01", "EUR")]
        with tempfile.TemporaryDirectory() as tmp:
            feeds.write_cells(sites, tmp)
            index = json.loads((Path(tmp) / "ocpi" / "index.json").read_text())
            self.assertEqual(index["cells"], ["240_57", "261_24"])
            cell = json.loads((Path(tmp) / "ocpi" / "261_24.json").read_text())
        self.assertEqual(len(cell["sites"]), 2)
        self.assertEqual(len(cell["rates"]), 1)
        self.assertEqual(cell["sites"][0][:2], [52.36878, 4.92901])


if __name__ == "__main__":
    unittest.main()
