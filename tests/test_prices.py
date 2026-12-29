"""Run: python3 -m unittest discover -s tests"""

import contextlib
import datetime as dt
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import prices  # noqa: E402

TODAY = dt.date(2026, 11, 21)


def row(**kw):
    base = {"name": "ZES", "keys": ["Zorlu Energy Solutions"], "ac": 10.99, "dc": [12.99, 16.49],
            "source": "https://zes.net/tr/fiyatlandirma", "check": "page",
            "checked": "2026-11-21", "changed": "2026-11-05",
            "quote": "AC 10,99₺ / kWh DC-1 DC-2 12,99₺ / kWh - 16,49₺ / kWh"}
    return {**base, **kw}


class ValidateTest(unittest.TestCase):
    def check(self, rows, **table):
        t = {"country": "TR", "currency": "TRY", "operators": rows, **table}
        return prices.problems(Path("tr.json"), t, TODAY)

    def test_a_good_table_passes(self):
        self.assertEqual(self.check([row(), row(name="Eşarj", keys=[], ac=9.9, dc=13.5,
                                                 source="https://esarj.com/fiyatlandirma",
                                                 quote="AC 9,90 TL DC 13,50 TL")]), [])

    def test_every_page_price_is_quoted(self):
        # check.py confirms a price by its quote: without one it would be
        # withdrawn after three days, in Turkey too.
        self.assertIn("quote the page's price text", " ".join(self.check([row(quote=None)])))
        self.assertIn("16.49 not in the quote", " ".join(self.check([row(quote="AC 10,99 DC 12,99")])))
        self.assertEqual(self.check([row(ac=None, dc=None, check="app", quote=None)]), [])

    def test_a_price_check_py_withdrew(self):
        held = {"since": "2026-11-20", "why": "quote not on the page", "ac": 10.99, "dc": [12.99, 16.49]}
        self.assertEqual(self.check([row(ac=None, dc=None, withdrawn=held)]), [])
        cases = {
            "shows no price": row(withdrawn=held),
            "for a page price": row(ac=None, dc=None, check="app", withdrawn=held),
            "keeps no price": row(ac=None, dc=None, withdrawn={**held, "ac": None, "dc": None}),
            "needs a why": row(ac=None, dc=None, withdrawn={**held, "why": " "}),
            "in the future": row(ac=None, dc=None, withdrawn={**held, "since": "2026-11-22"}),
            "unknown field": row(ac=None, dc=None, withdrawn={**held, "when": "x"}),
            "out of range": row(ac=None, dc=None, withdrawn={**held, "dc": 1649}),
            "not in the quote": row(ac=None, dc=None, withdrawn={**held, "ac": 11.99}),
        }
        for problem, r in cases.items():
            self.assertIn(problem, " ".join(self.check([r])), problem)

    def test_a_watched_news_page(self):
        watch = {"url": "https://zes.net/haberler", "words": ["fiyat"], "days": 92}
        self.assertEqual(self.check([row(watch=watch)]), [])
        cases = {
            "{url, words, days}": row(watch={"url": "https://zes.net/haberler"}),
            "https page": row(watch={**watch, "url": "http://zes.net"}),
            "list of words": row(watch={**watch, "words": []}),
            "from 7 to 365": row(watch={**watch, "days": 3}),
            "for a page price": row(ac=None, dc=None, check="app", watch=watch),
        }
        for problem, r in cases.items():
            self.assertIn(problem, " ".join(self.check([r])), problem)

    def test_app_only_rows_may_have_no_price(self):
        self.assertEqual(self.check([row(ac=None, dc=None, check="app")]), [])
        self.assertTrue(self.check([row(ac=None, dc=None)]))

    def test_problems(self):
        cases = {
            "out of range": row(dc=16490),
            "[min, max]": row(dc=[1, 2, 3]),
            "future": row(checked="2026-12-01"),
            "after checked": row(changed="2026-11-22"),
            "YYYY-MM-DD": row(checked="21.11.2026"),
            "https": row(source="http://zes.net"),
            "check must": row(check="maybe"),
            "needs a name": row(name=" "),
        }
        for problem, r in cases.items():
            self.assertIn(problem, " ".join(self.check([r])), problem)

    def test_keys_must_not_price_two_operators(self):
        errors = self.check([row(), row(name="Other", keys=["ZES"])])
        self.assertIn("also ZES's", " ".join(errors))

    def test_file_name_and_country_agree(self):
        self.assertIn("country must be TR", " ".join(self.check([row()], country="DE")))


class FoldTest(unittest.TestCase):
    def test_folds_like_the_backend(self):
        # The backend's operatorKeyFor: qualifiers dropped, accents folded,
        # other scripts kept.
        self.assertEqual(prices.fold("Eşarj (TR)"), "esarj")
        self.assertEqual(prices.fold("ZES (Zorlu Enerji)"), "zes")
        self.assertEqual(prices.fold("ΔΕΗ (Blue)"), "δεη")
        self.assertEqual(prices.fold("Şarj Ağı İşletmecisi"), "sarjagiisletmecisi")
        self.assertEqual(prices.fold("Елдрайв"), "елдрайв")
        self.assertEqual(prices.fold("Straßen-Lader"), "strassenlader")
        self.assertEqual(prices.fold("OMV eMotion"), "omvemotion")

    def test_parity_with_the_backend_table(self):
        # Outputs of the backend's operatorKeyFor for the same names.
        cases = {
            "Ανανεώσιμες Πηγές": "ανανεωσιμεσπηγεσ",
            "ΟΔΟΣ Χάρτης": "οδοσχαρτησ",
            "Ёлка Заряд": "елказаряд",
            "Eŭropa Ŝarĝo": "eŭropaŝarĝo",
            "Ĳsselstein": "ĳsselstein",
            "E²": "e²",
            "ﬁne": "ﬁne",
            "Ħal Luqa": "halluqa",
            "Ǎo": "ǎo",
            "ｅＶ": "ｅｖ",
            "Petrol Ofisi A.Ş.": "petrolofisias",
            "Şarj Ağı İşletmecisi": "sarjagiisletmecisi",
            "İstanbul Şarj": "istanbulsarj",
            "ǅemal": "ǆemal",
        }
        for name, key in cases.items():
            self.assertEqual(prices.fold(name), key, name)


def bg_row(**kw):
    base = {"name": "Eldrive", "keys": ["Елдрайв"], "kind": "adhoc", "ac": 0.45, "dc": 0.50,
            "quote": "AC 7–22 kW: 0,45 €/kWh; DC 24–500 kW: 0,50 €/kWh, с ДДС", "vat": "stated",
            "source": "https://eldrive.eu/bg-en/pricing", "check": "page",
            "checked": "2026-11-29", "changed": None}
    return {**base, **kw}


class BulgariaTest(unittest.TestCase):
    """Countries without a one-price law must show their evidence."""

    def check(self, rows, **table):
        t = {"country": "BG", "currency": "EUR", "maxAgeDays": 45, "operators": rows, **table}
        return prices.problems(Path("bg.json"), t, dt.date(2026, 11, 29))

    def test_a_good_row_passes(self):
        self.assertEqual(self.check([bg_row()], maxAgeDays=45), [])

    def test_an_empty_table_withdraws_a_country(self):
        self.assertEqual(self.check([], maxAgeDays=45), [])

    def test_a_swap_of_ac_and_dc(self):
        self.assertIn("swapped", " ".join(self.check([bg_row(ac=0.50, dc=0.45)], maxAgeDays=45)))

    def test_rows_never_live_longer_than_45_days(self):
        for table in ({"maxAgeDays": None}, {"maxAgeDays": 46}):
            self.assertIn("45 at most", " ".join(self.check([bg_row()], **table)))

    def test_the_kinds(self):
        for kind in ("list", "adhoc", "registered"):
            self.assertEqual(self.check([bg_row(kind=kind)], maxAgeDays=45), [])

    def test_evidence_is_required(self):
        cases = {
            "kind is required": bg_row(kind=None),
            "kind must be": bg_row(kind="app"),
            "vat must be": bg_row(vat=None),
            "quote the page": bg_row(quote=""),
            "0.5 not in the quote": bg_row(quote="AC 0,45 €/kWh"),
            "Cyrillic letters": bg_row(keys=[]),
            "not a comparison site": bg_row(source="https://www.plugshare.com/x"),
            "names no operator": bg_row(keys=["Елдрайв", "EV Charging"]),
            "maxAgeDays": bg_row(),
        }
        for problem, r in cases.items():
            table = {"maxAgeDays": 3} if problem == "maxAgeDays" else {}
            self.assertIn(problem, " ".join(self.check([r], **table)), problem)

    def test_a_quote_may_use_a_dot_or_a_comma(self):
        self.assertEqual(self.check([bg_row(quote="0.45 and 0.50 EUR per kWh")]), [])

    def test_prices_are_bounded_by_currency(self):
        self.assertIn("out of range", " ".join(self.check([bg_row(dc=39, quote="39 0,45")])))
        self.assertEqual(self.check([bg_row(dc=1.5, quote="0,45 1,50")]), [])

    def test_tiers(self):
        tiers = [{"minKw": 50, "maxKw": 60, "perKwh": 0.35}, {"minKw": 120, "maxKw": 300, "perKwh": 0.39}]
        omv = bg_row(name="OMV eMotion", keys=["ОМВ"], prefixes=["OMV"], ac=None, dc=[0.35, 0.39],
                     dcTiers=tiers, quote="50–60 kW: 0,35 €/kWh; 120–300 kW: 0,39 €/kWh")
        self.assertEqual(self.check([omv]), [])
        self.assertIn("tiers' [min, max]", " ".join(self.check([{**omv, "dc": 0.39}])))
        self.assertIn("minKw above maxKw", " ".join(self.check([{**omv, "dcTiers": [
            {"minKw": 60, "maxKw": 50, "perKwh": 0.35}]}])))
        self.assertIn("tiers' [min, max]", " ".join(self.check([{**omv, "dc": None}])))
        self.assertIn("must not overlap", " ".join(self.check([{**omv, "dcTiers": [
            {"minKw": 50, "maxKw": 150, "perKwh": 0.35}, {"minKw": 120, "maxKw": 300, "perKwh": 0.39}]}])))
        self.assertIn("needs minKw or maxKw", " ".join(self.check([{**omv, "dcTiers": [
            {"perKwh": 0.35}, {"minKw": 120, "maxKw": 300, "perKwh": 0.39}]}])))
        self.assertIn("must not overlap", " ".join(self.check([{**omv, "dcTiers": [
            {"minKw": 50, "maxKw": 120, "perKwh": 0.35}, {"minKw": 120, "maxKw": 300, "perKwh": 0.39}]}])))
        self.assertIn("says nothing about other plugs", " ".join(self.check([{**omv, "dc": 0.35, "dcTiers": tiers[:1]}])))
        for bad in (float("inf"), float("nan"), -1):
            self.assertIn("must be a power in kW", " ".join(self.check([{**omv, "dcTiers": [
                tiers[0], {"minKw": 120, "maxKw": bad, "perKwh": 0.39}]}])))
        self.assertIn("unknown 'minKW'", " ".join(self.check([{**omv, "dcTiers": [
            {"minKW": 50, "maxKw": 60, "perKwh": 0.35}, {"minKw": 120, "maxKw": 300, "perKwh": 0.39}]}])))

    def test_excludes(self):
        tesla = bg_row(name="Tesla Supercharger", keys=["Tesla", "Тесла"], prefixes=["Tesla Supercharger"],
                       exclude=["Tesla Destination"], quote="0,45 0,50")
        self.assertIn("excludes nothing", " ".join(self.check([tesla])))
        tesla["prefixes"] = ["Tesla"]
        self.assertEqual(self.check([tesla]), [])
        self.assertIn("switch the row's own key off",
                      " ".join(self.check([{**tesla, "exclude": ["Tesla"]}])))

    def test_prefixes(self):
        self.assertIn("shorter than 3", " ".join(self.check([bg_row(prefixes=["el"])])))
        self.assertIn("half the country", " ".join(self.check([bg_row(prefixes=["EV"])])))
        two = [bg_row(prefixes=["Eldrive"]),
               bg_row(name="Eldrive Partner", keys=["Елдрайв Партнер"], quote="0,45 0,50")]
        self.assertEqual(self.check(two), [], "the most specific key wins in the backend")
        clash = [bg_row(prefixes=["Fines"]), bg_row(name="Fines", keys=["Файнс"], quote="0,45 0,50")]
        self.assertIn("prefix 'fines' is Fines's key", " ".join(self.check(clash)))


class FieldsTest(unittest.TestCase):
    def check(self, rows, **table):
        t = {"country": "TR", "currency": "TRY", "operators": rows, **table}
        return " ".join(prices.problems(Path("tr.json"), t, TODAY))

    def test_misspelled_fields(self):
        for field in ("excludes", "Dc", "dcTier"):
            self.assertIn(f"unknown field {field!r}", self.check([row(**{field: []})]))
        self.assertIn("unknown field 'maxAge'", self.check([row()], maxAge=45))

    def test_a_currency_needs_bounds(self):
        self.assertIn("TRL has no price bounds", self.check([row()], currency="TRL"))

    def test_a_prefix_is_one_rows(self):
        rows = [row(prefixes=["Zor"]), row(name="Other", keys=[], prefixes=["Zor"])]
        self.assertIn("prefix 'zor' is also ZES's", self.check(rows))


class TurkeyTest(unittest.TestCase):
    """The backend used to price any name longer than a key of four or more
    letters; now only a listed prefix does that. Every such key of the rows
    priced back then must therefore start with a prefix, or their stations
    lose their price. Rows added later choose their own prefixes."""

    def test_every_key_is_reached_by_a_prefix(self):
        table = json.loads((prices.ROOT / "tr.json").read_text())
        before = {"ZES", "Trugo", "Beefull", "Otopriz", "Petrol Ofisi e-POwer", "Aksa Şarj", "WAT Mobilite"}
        priced = [r for r in table["operators"]
                  if r["name"] in before and (r.get("ac") is not None or r.get("dc") is not None)]
        missing = [f"{r['name']}: {k}" for r in priced
                   for k in sorted({prices.fold(n) for n in (r["name"], *r["keys"])})
                   if len(k) >= 4 and not any(k.startswith(prices.fold(p)) for p in r.get("prefixes", []))]
        self.assertEqual(missing, [])


class PublishedBulgariaTest(unittest.TestCase):
    def test_no_row_claims_to_be_paid_at_the_charger(self):
        # On 2026-11-30 no Bulgarian operator said in words that its
        # published price is paid at the charger without an account. A row
        # may become adhoc only with such a sentence: then name it here.
        file = prices.ROOT / "bg.json"
        if not file.exists():
            return   # withdrawn
        table = json.loads(file.read_text())
        proven = {
            # 2026-12-29, its tariff page, eMotion Start: "Без регистрация,
            # договор или месечна такса" and "Плащайте директно с Вашата
            # банкова карта на платежния терминал."
            "OMV eMotion",
        }
        self.assertEqual({r["name"] for r in table["operators"] if r["kind"] != "registered"} - proven, set())


class JumpTest(unittest.TestCase):
    def test_a_move_of_over_30_percent_needs_eyes(self):
        self.assertGreater(prices._jump(10.0, 13.5), 0.3)
        self.assertLess(prices._jump([12.99, 16.49], [13.49, 16.99]), 0.3)
        self.assertEqual(prices._jump(None, 10.0), 1.0)


class SummaryTest(unittest.TestCase):
    def test_lists_changes_additions_and_rechecks(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = {"country": "TR", "currency": "TRY", "operators": [
                row(), row(name="Trugo", ac=9.95, dc=[12.0, 14.98], checked="2026-11-14",
                           source="https://trugo.com.tr")]}
            new = {"country": "TR", "currency": "TRY", "operators": [
                row(dc=[13.49, 16.99]), row(name="Trugo", ac=9.95, dc=[12.0, 14.98],
                                            source="https://trugo.com.tr"),
                row(name="Voltrun", keys=[], ac=9.9, dc=12.9, source="https://voltrun.com")]}
            orig_root = prices.ROOT
            try:
                prices.ROOT = Path(tmp)
                import subprocess
                subprocess.run(["git", "init", "-q", "-b", "main"], cwd=tmp, check=True)
                (Path(tmp) / "tr.json").write_text(json.dumps(old))
                subprocess.run(["git", "add", "tr.json"], cwd=tmp, check=True)
                subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"],
                               cwd=tmp, check=True)
                (Path(tmp) / "tr.json").write_text(json.dumps(new))
                lines = prices.summary("HEAD")
            finally:
                prices.ROOT = orig_root
        text = "\n".join(lines)
        self.assertIn("**ZES**: DC 12.99–16.49 → 13.49–16.99 TRY/kWh", text)
        self.assertIn("**Voltrun** added: AC 9.9, DC 12.9", text)
        self.assertIn("unchanged, checked again: Trugo", text)


class DueTest(unittest.TestCase):
    def test_rows_checked_a_week_ago_are_due(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "tr.json"
            f.write_text(json.dumps({"country": "TR", "currency": "TRY", "operators": [
                row(checked="2026-11-14"), row(name="New", keys=[], checked="2026-11-20")]}))
            self.assertEqual(prices.due(7, [f], TODAY), ["TR ZES: checked 2026-11-14"])

    def test_the_alert_is_about_prices_the_app_shows(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "tr.json"
            old = "2026-11-13"
            f.write_text(json.dumps({"country": "TR", "currency": "TRY", "operators": [
                row(checked=old), row(name="App only", ac=None, dc=None, check="app", checked=old),
                row(name="DC only", ac=None, checked=old), row(name="Week", checked="2026-11-14")]}))
            self.assertEqual(prices.due(8, [f], TODAY, priced=True),
                             ["TR ZES: checked 2026-11-13", "TR DC only: checked 2026-11-13"])

    def test_the_alert_fails_only_when_asked_and_due(self):
        real = prices.due
        try:
            for rows, args, code in ((["TR ZES"], ["--fail"], 1), (["TR ZES"], [], 0), ([], ["--fail"], 0)):
                prices.due = lambda *a, **k: rows
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(prices.main(["due", *args]), code)
        finally:
            prices.due = real


if __name__ == "__main__":
    unittest.main()
