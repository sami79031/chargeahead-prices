# chargeahead-prices

Public per-operator EV charging prices that the ChargeAhead backend reads
every 10 minutes (`PRICE_TABLES_URL`), one file per country: `tr.json`.
Every table on `main` is also published to a private bucket (`tables.yml`,
`release.py`; README, "The private bucket").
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
- `check`: `page` when the price is on the operator's own website (the
  daily check reads it), `app` when only its app shows it (nothing checks
  it).
- `withdrawn`: set by `check.py` only. The price it took out (`ac`, `dc`,
  tiers), `since` and `why`; the row shows null prices meanwhile, and the
  price comes back by itself when its page confirms it.
- `watch`: `{"url", "words", "days"}`, the operator's news page. While a
  post dated within `days` has a word starting with one of `words`, the
  daily check withdraws the price (Eldrive: campaigns at some stations).
- `checked`: the day the price was last seen to be current; `changed`: the
  day it last changed. The app shows "as of <checked>" (and "N days ago"
  from a week), greys a price after 21 days, and the backend drops a row
  after the table's `maxAgeDays` (60 without one). Both tables say 5: the
  daily check moves `checked` every morning, so a price older than that
  means the check has stopped, and the backend then hides it by itself.
- `kind`: `list` for a legally single list price (Turkey), `adhoc` for the
  operator's price for paying at the charger without an account (AFIR
  art. 5), `registered` for what a customer registered in the operator's
  app pays without a subscription. The app words each differently;
  required outside Turkey. `adhoc` only where the operator says in words
  that the price is paid at the charger without an account. When it says
  nothing, or ties the price to its app's customers, it is `registered`,
  which the backend sends only to apps that know it.
- `prefixes`: keys that may also match a *longer* station brand ("OMV"
  for "OMV eMotion"). Without one, a key matches whole only. `exclude`:
  brands a prefix must never price ("Tesla Destination"). The backend
  picks the most specific row, so row order never decides a price.
- `acTiers`, `dcTiers`: `[{"minKw": 50, "maxKw": 60, "perKwh": 0.35}, …]`
  where the operator prices by power band; `ac`/`dc` is then the tiers'
  `[min, max]`. List every band: one tier alone is refused, and the backend
  shows no price for a current with a tier it can't trust.
- `quote`: the page's price text, verbatim, in its language, as
  `check.py`'s `page_text` writes it (spaces as one); required for every
  `check: page` row, Turkey too, as the daily check finds the price by it. Every number in `ac`, `dc` and the tiers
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
- The daily check (`check.py`, run by `.github/workflows/check.yml` at
  04:17 UTC) is the one thing that publishes to `main` by itself. It only
  moves `checked`, updates a price whose quote is unchanged but for its
  numbers and that moved 30% at most, and withdraws or brings back a price
  (`withdrawn`). It withdraws a price at once when its page says something
  else it can't take over (a move of more than 30%, numbers it can't tell
  apart, a tiered price's page changed, a recent news post about prices),
  and after 3 days when its page can't be read or no longer has the quote.
- Everything else (a new row, keys, kind, a quote's words, a price withdrawn
  by hand) goes through a pull request that Sami merges. Routines and
  sessions never merge and never push to `main`.
- `python3 prices.py validate` must pass (CI runs it on every pull request).
- The `prices-check` skill is for what the daily check can't do: a price it
  withdrew because its page changed, and new operators.
- `unchecked.yml` fails daily once a shown price is 4 days unchecked: the
  daily check has stopped. Never move `checked` by hand just to quiet it.

## Bulgaria

No one-price law: operators price their app, memberships and paying at
the charger differently, DC often by power band, and some add session or
idle fees. Only a **per-kWh price from the operator's own page that holds
for its whole network** goes in `bg.json`, in EUR (the lev ended 1 Jan
2026; convert a page still in BGN at 1.95583 and say so in `note`), as
`kind: registered` unless the operator says it is paid at the charger
without an account. Operators that publish no such price (Tesla,
Lidl, Kaufland, EVN2GO, Wink as of 2026-11-29), or that price per station
(Fines Charging, whose list `feeds.py` reads instead) or by time of day
(Electrocharge), get **no row**: a missing price beats a wrong one. Read the
whole page, not its first price: OMV's tariff page has six, and only the
eMotion Start ones, by card at the terminal, are what a driver without an
account pays. Eldrive's terms allow
other prices per station, and in summer 2025 it used them on two
motorways: its row's `watch` reads its news page every day and withdraws
the price while a recent post speaks of prices.
Keep operators without a row in README's "Not priced" list with the reason,
so no one proposes them again. A `changed` of more than
30% is marked "needs eyes" by `summary`: open the page yourself before
merging.

**To withdraw a price**, keep its row: set `ac` and `dc` to null and
`check` to `app`, take `acTiers` and `dcTiers` out, and say why in `note`.
Don't remove the row: its stations would then be no one's, and a prefix of
another row could price them. The daily check leaves such a row alone,
so the price comes back only when someone puts it and `check: page` back
(the daily check's own withdrawals, under `withdrawn`, come back by
themselves). For a whole country outside Turkey, leave
`"operators": []` (it passes the checks). The backend stops sending the
price within about 15 minutes of the merge. A phone that already has it
shows an app price (`registered`) for up to 24 hours, other kinds as long
as it keeps the search (30 days).

## Open feeds (`feeds.py`)

- A feed's price counts only when it is for paying at the charger (typed so,
  or untyped) and its VAT is known. **Never guess a missing VAT**: ESB's feed
  prices are without it and ePower's look to be with it, in the same feed. An
  operator goes in `NET_PRICES` only when its own page has the same prices
  with VAT, to the cent; write the page and both prices beside it. When a
  country's VAT rate changes, check these.
- A new source goes in `OPEN` with its credit (`CREDITS`), its box (`BOXES`)
  and its licence in the README's table and in `feeds.yml`. One that needs a
  key, or has no licence and no words from its owner that others may use it,
  isn't added.
- A source of `OPEN` never stops the others: what fails keeps its last good
  prices. The Dutch source failing, or a broken German answer, still stops
  the whole publish.
- Two prices for one kind of plug at a site are one range: the app shows a
  single price for it, and the cheaper alone would be wrong.

## Turkey

The Şarj Hizmeti Yönetmeliği (amended 23 Mar 2026, art. 25) allows one AC
and one DC price per kWh per operator, without session or connection fees;
discounts by place and time are allowed (hence ranges). Operators must
publish their prices on their website, in their app and at the station.
