# chargeahead-prices

Public per-operator EV charging prices that the ChargeAhead backend reads
every 10 minutes (`PRICE_TABLES_URL`), one file per country: `tr.json`.
Everything here is public: put nothing in this repo you wouldn't publish.

## What a row is

```json
{"name": "ZES", "keys": ["Zorlu Energy Solutions"], "ac": 10.99, "dc": [12.99, 16.49],
 "source": "https://zes.net/tr/fiyatlandirma", "check": "page",
 "checked": "2026-11-21", "changed": "2026-11-05", "note": "…"}
```

- `ac`, `dc`: per kWh, VAT included, in the file's `currency`; a number, a
  `[min, max]` range, or `null` when not offered or not known.
- `keys`: other spellings of the brand in station data, so the backend
  matches a station to its operator.
- `check`: `page` when the price is on the operator's own website, `app`
  when only its app shows it (Sami checks those by hand).
- `checked`: the day the price was last seen to be current; `changed`: the
  day it last changed. The app shows "as of <checked>" (and "N days ago"
  from a week), greys a price after 21 days, and the backend drops a row
  after the table's `maxAgeDays` (60 without one; Bulgaria 45).
- `kind`: `list` for a legally single list price (Turkey), `adhoc` for the
  operator's price for paying at the charger without an account (AFIR
  art. 5). The app words the two differently; required outside Turkey.
- `prefixes`: keys that may also match a *longer* station brand ("OMV"
  for "OMV eMotion"). Without one, a key matches whole only. `exclude`:
  brands a prefix must never price ("Tesla Destination"). The backend
  picks the most specific row, so row order never decides a price.
- `acTiers`, `dcTiers`: `[{"minKw": 50, "maxKw": 60, "perKwh": 0.35}, …]`
  where the operator prices by power band; `ac`/`dc` is then the tiers'
  `[min, max]`. List every band: one tier alone is refused, and the backend
  shows no price for a current with a tier it can't trust.
- `quote`: the page's price text, verbatim, in its language (required for
  `check: page` outside Turkey). Every number in `ac`, `dc` and the tiers
  must appear in it: quote-or-nothing, so a price is never typed from
  memory.
- `vat`: `stated` (the page says VAT is included), `assumed` (consumer
  prices include it by law, the page is silent) or `added-20` (the page
  gives prices without VAT; 20% was added). Required outside Turkey.
- Keys: in Bulgaria (and Greece) a row needs a key in the local script too,
  as station data may write the brand that way.
- Never a key that is a generic phrase, a roaming platform or a hardware
  maker, and never a `source` on a comparison site or news page:
  `validate` refuses both.
- Prices are typed in the operator's own currency as published; the
  validator bounds them per currency (EUR 0.10–1.50, TRY 3–40 per kWh).

## Rules

- Prices come from each operator's **own** public page or app. Never copy
  from comparison sites or news: their compiled tables are their work.
- Every change goes through a pull request that Sami merges. Routines and
  sessions never merge and never push to `main`.
- `python3 prices.py validate` must pass (CI runs it on every pull request).
- Slack: only **#charger-prices**, through the Slack connector; no DMs, no
  reactions.
- The weekly check is the `prices-check` skill.

## Bulgaria

No one-price law: operators price their app, memberships and paying at
the charger differently, DC often by power band, and some add session or
idle fees. Only the **pay-at-the-charger per-kWh price from the
operator's own page** goes in `bg.json`, as `kind: adhoc`, in EUR (the lev
ended 1 Jan 2026; convert a page still in BGN at 1.95583 and say so in
`note`). Operators that publish no such price (Fines Charging, Tesla,
Lidl, Kaufland, EVN2GO, Wink as of 2026-11-29) get **no row**: a missing
price beats a wrong one. Keep them in README's "Not priced" list with the
reason, so the weekly check does not propose them again. A `changed` of
more than 30% is marked "needs eyes" by `summary`: open the page yourself
before merging.

## Turkey

The Şarj Hizmeti Yönetmeliği (amended 23 Mar 2026, art. 25) allows one AC
and one DC price per kWh per operator, without session or connection fees;
discounts by place and time are allowed (hence ranges). Operators must
publish their prices on their website, in their app and at the station.
