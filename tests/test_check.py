"""Run: python3 -m unittest discover -s tests"""

import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check  # noqa: E402

TODAY = dt.date(2026, 12, 10)
PRICE = "https://www.eldrive.eu/bg-bg/pricing"
NEWS = "https://www.eldrive.eu/bg-bg/news"
QUOTE = ("AC зарядни станции 7-22 kW €0.45 / kWh €0.10 / мин такса "
         "DC зарядни станции 24-500 kW €0.50 / kWh €0.10 / мин такса")


def page(quote=QUOTE):
    return f"<html><head><title>Цени</title></head><body><nav>Цени</nav><p>{quote}</p></body></html>"


def news(*posts):
    items = "".join(f"<div><span>{d}</span><h3>{t}</h3></div>" for d, t in posts)
    return f"<html><body><nav>Цени Новини</nav>{items}<footer>Цени kWh</footer></body></html>"


QUIET = news(("September 17, 2026", "Eldrive в казус на ООН"), ("June 2, 2025", "По-ниски цени на АМ „Тракия“"))


class Pages(check.WebPages):
    def __init__(self, **by_url):
        def fetch(url):
            if by_url.get(url) is None:
                raise OSError("down")
            return by_url[url]
        super().__init__(fetch)


def eldrive(**kw):
    base = {"name": "Eldrive", "keys": ["Елдрайв"], "kind": "registered", "vat": "stated",
            "ac": 0.45, "dc": 0.5, "source": PRICE, "check": "page",
            "checked": "2026-12-09", "changed": None, "quote": QUOTE,
            "watch": {"url": NEWS, "words": ["цен", "евтин", "безплат", "kwh"], "days": 92},
            "note": "…"}
    return {**base, **kw}


def table(*rows):
    return {"country": "BG", "currency": "EUR", "maxAgeDays": 45, "note": "…", "operators": list(rows)}


class CheckTest(unittest.TestCase):
    def run_on(self, t, pages, today=TODAY):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "bg.json"
            path.write_text(json.dumps(t, indent=2, ensure_ascii=False) + "\n")
            lines, confirmed, written = check.run([path], pages, today)
            after = json.loads(path.read_text())
        self.assertEqual(check.prices.problems(Path("bg.json"), after, today), [])
        return after["operators"][0], lines, confirmed, bool(written)

    def test_a_price_still_on_its_page_is_checked_today(self):
        row, lines, confirmed, written = self.run_on(table(eldrive()), Pages(**{PRICE: page(), NEWS: QUIET}))
        self.assertEqual((row["checked"], row["ac"], row["dc"], row["changed"]), ("2026-12-10", 0.45, 0.5, None))
        self.assertEqual((lines, confirmed, written), ([], 1, True))

    def test_a_changed_price_is_updated(self):
        moved = QUOTE.replace("€0.50", "€0.55").replace("€0.45", "€0.42")
        row, lines, _, _ = self.run_on(table(eldrive()), Pages(**{PRICE: page(moved), NEWS: QUIET}))
        self.assertEqual((row["ac"], row["dc"], row["changed"], row["checked"]), (0.42, 0.55, "2026-12-10", "2026-12-10"))
        self.assertEqual(row["quote"], moved)
        self.assertEqual(lines, ["BG Eldrive: changed to AC 0.42, DC 0.55"])

    def test_numbers_that_are_not_prices_may_change(self):
        moved = QUOTE.replace("€0.10", "€0.15")
        row, lines, _, _ = self.run_on(table(eldrive()), Pages(**{PRICE: page(moved), NEWS: QUIET}))
        self.assertEqual((row["ac"], row["dc"], row["changed"]), (0.45, 0.5, "2026-12-10"))
        self.assertIn("€0.15", row["quote"])

    def test_a_large_move_is_withdrawn(self):
        moved = QUOTE.replace("€0.50", "€0.69")
        row, lines, _, _ = self.run_on(table(eldrive(checked="2026-12-01")), Pages(**{PRICE: page(moved), NEWS: QUIET}))
        self.assertEqual((row["ac"], row["dc"]), (None, None))
        self.assertEqual(row["withdrawn"], {"since": "2026-12-10", "why": "the price moved 38%", "ac": 0.45, "dc": 0.5})
        self.assertIn("withdrawn", lines[0])

    def test_a_page_that_says_otherwise_withdraws_at_once(self):
        # Checked yesterday: no grace when the page is read and disagrees.
        moved = QUOTE.replace("€0.50", "€0.69")
        row, lines, _, _ = self.run_on(table(eldrive()), Pages(**{PRICE: page(moved), NEWS: QUIET}))
        self.assertEqual((row["ac"], row["dc"]), (None, None))
        self.assertEqual(lines, ["BG Eldrive: withdrawn (the price moved 38%)"])

    def test_a_tiered_price_whose_page_changed_is_withdrawn(self):
        # A band's kW is in the quote too: 100 kW becoming 150 kW would
        # leave the old bands priced.
        quote = "DC 50-100 kW €0.35 / kWh, 100-400 kW €0.45 / kWh"
        tiers = [{"minKw": 50, "maxKw": 100, "perKwh": 0.35}, {"minKw": 101, "maxKw": 400, "perKwh": 0.45}]
        tiered = eldrive(ac=None, dc=[0.35, 0.45], dcTiers=tiers, quote=quote)
        tiered.pop("watch")
        row, _, _, _ = self.run_on(table(tiered), Pages(**{PRICE: page(quote)}))
        self.assertEqual((row["dc"], row["dcTiers"], row["checked"]), ([0.35, 0.45], tiers, "2026-12-10"))
        moved = quote.replace("100-400", "150-400").replace("50-100", "50-150")
        row, lines, _, _ = self.run_on(table(tiered), Pages(**{PRICE: page(moved)}))
        self.assertEqual((row["dc"], "dcTiers" in row), (None, False))
        self.assertEqual(row["withdrawn"]["dcTiers"], tiers)
        self.assertEqual(lines, ["BG Eldrive: withdrawn (the page of a tiered price changed)"])

    def test_a_price_post_withdraws_even_while_the_page_is_down(self):
        loud = news(("December 9, 2026", "Зареждай безплатно по АМ Тракия"), ("June 2, 2025", "Стар пост"))
        row, lines, _, _ = self.run_on(table(eldrive()), Pages(**{NEWS: loud}))
        self.assertEqual(row["dc"], None)
        self.assertTrue(row["withdrawn"]["why"].startswith("news: 2026-12-09"))

    def test_an_unreadable_page_withdraws_the_price_after_three_days(self):
        for checked, shown in (("2026-12-09", 0.5), ("2026-12-08", 0.5), ("2026-12-07", None)):
            row, lines, confirmed, _ = self.run_on(table(eldrive(checked=checked)), Pages(**{NEWS: QUIET}))
            self.assertEqual(row["dc"], shown, checked)
            self.assertEqual(confirmed, 0)
            self.assertIn(f"unreadable: {PRICE}", lines[-1])

    def test_a_quote_gone_from_the_page_counts_as_unconfirmed(self):
        row, lines, _, _ = self.run_on(table(eldrive(checked="2026-12-01")),
                                       Pages(**{PRICE: page("Нов ценоразпис скоро"), NEWS: QUIET}))
        self.assertEqual(row["withdrawn"]["why"], "quote not on the page")

    def test_a_withdrawn_price_comes_back_when_confirmed(self):
        held = {"since": "2026-12-01", "why": "page unreadable", "ac": 0.45, "dc": 0.5}
        row, lines, confirmed, _ = self.run_on(table(eldrive(ac=None, dc=None, checked="2026-11-28", withdrawn=held)),
                                               Pages(**{PRICE: page(), NEWS: QUIET}))
        self.assertNotIn("withdrawn", row)
        self.assertEqual((row["ac"], row["dc"], row["checked"], row["changed"]), (0.45, 0.5, "2026-12-10", None))
        self.assertEqual((lines, confirmed), (["BG Eldrive: back, confirmed on its page"], 1))

    def test_a_withdrawn_price_comes_back_changed_within_bounds(self):
        held = {"since": "2026-12-01", "why": "page unreadable", "ac": 0.45, "dc": 0.5}
        moved = QUOTE.replace("€0.50", "€0.52")
        row, _, _, _ = self.run_on(table(eldrive(ac=None, dc=None, withdrawn=held)),
                                   Pages(**{PRICE: page(moved), NEWS: QUIET}))
        self.assertEqual((row["dc"], row["changed"]), (0.52, "2026-12-10"))

    def test_a_withdrawn_price_stays_out_while_unconfirmed(self):
        held = {"since": "2026-12-01", "why": "page unreadable", "ac": 0.45, "dc": 0.5}
        start = table(eldrive(ac=None, dc=None, withdrawn=held))
        row, lines, _, written = self.run_on(start, Pages(**{NEWS: QUIET}))
        self.assertEqual(row, start["operators"][0])
        self.assertFalse(written)
        row, lines, _, _ = self.run_on(start, Pages(**{PRICE: page("другo"), NEWS: QUIET}))
        self.assertEqual(row["withdrawn"], {**held, "why": "quote not on the page"})

    def test_a_recent_price_post_withdraws_at_once(self):
        loud = news(("November 30, 2026", "По-ниски цени на АМ „Тракия“ тази зима"))
        row, lines, _, _ = self.run_on(table(eldrive()), Pages(**{PRICE: page(), NEWS: loud}))
        self.assertEqual((row["ac"], row["dc"]), (None, None))
        self.assertTrue(row["withdrawn"]["why"].startswith("news: 2026-11-30: По-ниски цени"))
        # Still withdrawn while the post is recent, back once it is not.
        row, _, _, _ = self.run_on(table(row), Pages(**{PRICE: page(), NEWS: loud}), TODAY + dt.timedelta(days=80))
        self.assertIn("withdrawn", row)
        row, _, _, _ = self.run_on(table(row), Pages(**{PRICE: page(), NEWS: loud}), TODAY + dt.timedelta(days=90))
        self.assertEqual((row["ac"], row["dc"]), (0.45, 0.5))

    def test_words_must_start_a_word(self):
        # "оценка" (assessment) holds "цен" but is not about prices.
        calm = news(("November 30, 2026", "Висока оценка от ООН"), ("June 2, 2025", "Стар пост"))
        row, _, _, _ = self.run_on(table(eldrive()), Pages(**{PRICE: page(), NEWS: calm}))
        self.assertEqual(row["dc"], 0.5)

    def test_the_footer_is_not_a_post(self):
        # The footer's "Цени kWh" follows the last post; a post is short.
        lone = news(("November 30, 2026", "Eldrive в казус на ООН" + " текст" * 80))
        row, _, _, _ = self.run_on(table(eldrive()), Pages(**{PRICE: page(), NEWS: lone}))
        self.assertEqual(row["dc"], 0.5)

    def test_an_unreadable_news_page_counts_as_unconfirmed(self):
        for pages in (Pages(**{PRICE: page()}), Pages(**{PRICE: page(), NEWS: "<p>Новини</p>"})):
            row, lines, _, _ = self.run_on(table(eldrive(checked="2026-12-05")), pages)
            self.assertEqual(row["dc"], None)
            self.assertIn(NEWS, row["withdrawn"]["why"])

    def test_numbers_that_cant_be_told_apart_withdraw(self):
        same = QUOTE.replace("€0.45", "€0.50")
        row0 = eldrive(ac=0.5, dc=0.5, quote=same, checked="2026-12-01")
        apart = same.replace("€0.50 / kWh €0.10 / мин такса DC", "€0.40 / kWh €0.10 / мин такса DC")
        row, _, _, _ = self.run_on(table(row0), Pages(**{PRICE: page(apart), NEWS: QUIET}))
        self.assertEqual(row["withdrawn"]["why"], "the page's numbers can't be told apart")

    def test_a_number_inside_a_longer_one_is_not_the_quote(self):
        # Read whole: 112,99 is a new number (then a 770% move), not 12,99.
        self.assertEqual(check.find_quote("AC 12,99 TL", "AC 112,99 TL"), ("AC 112,99 TL", ["112,99"]))
        self.assertEqual(check.find_quote("AC 12,99 TL", "AC 12,995 TL")[1], ["12,995"])
        self.assertEqual(check.find_quote("AC 12,99 TL", "x AC 13,49 TL y"), ("AC 13,49 TL", ["13,49"]))

    def test_a_quote_twice_with_other_numbers_is_ambiguous(self):
        self.assertIsNone(check.find_quote("AC 12,99 TL", "AC 12,99 TL … AC 13,99 TL"))
        self.assertIsNotNone(check.find_quote("AC 12,99 TL", "AC 12,99 TL … AC 12,99 TL"))

    def test_page_text_ignores_scripts_and_invisible_marks(self):
        html = "<p>DC:&nbsp;11,99 -​ 14,49 ₺/kWh</p><script>var p='9,99'</script>"
        self.assertEqual(check.page_text(html), "DC: 11,99 - 14,49 ₺/kWh")

    def test_a_new_price_the_validator_refuses_is_withdrawn(self):
        # AC above DC: the validator asks a person.
        moved = QUOTE.replace("€0.45", "€0.52")
        row, lines, _, _ = self.run_on(table(eldrive(checked="2026-12-01")), Pages(**{PRICE: page(moved), NEWS: QUIET}))
        self.assertIn("the new price fails a check: ", row["withdrawn"]["why"])

    def test_app_rows_and_hand_withdrawals_are_left_alone(self):
        app = {"name": "Fines", "keys": ["Файнс"], "kind": "registered", "vat": "stated", "ac": None, "dc": None,
               "source": "https://fines.bg", "check": "app", "checked": "2026-11-01", "changed": None}
        t = table(app)
        row, lines, confirmed, written = self.run_on(t, Pages())
        self.assertEqual((row, lines, confirmed, written), (app, [], 0, False))

    def test_the_file_keeps_its_layout(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "bg.json"
            path.write_text(json.dumps(table(eldrive()), indent=2, ensure_ascii=False) + "\n")
            before = path.read_text()
            check.run([path], Pages(**{PRICE: page(), NEWS: QUIET}), TODAY)
            self.assertEqual(path.read_text(), before.replace('"checked": "2026-12-09"', '"checked": "2026-12-10"'))


if __name__ == "__main__":
    unittest.main()
