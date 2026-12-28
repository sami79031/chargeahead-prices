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
