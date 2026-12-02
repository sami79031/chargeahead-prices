---
name: prices-check
description: Hand check of ChargeAhead's per-operator charging prices (tr.json and any other <cc>.json), for what the unattended daily check (check.py) can't do: prices it withdrew because their page changed, and new operators. Reads each operator's own pricing page, fixes rows on a branch and opens one pull request for Sami to merge. Use when asked to "check prices" or "fix a withdrawn price".
---

# prices-check

Read `CLAUDE.md` first. You propose; Sami approves by merging the pull
request. Never merge, never push to `main`.

The daily check (`check.py`) already confirms every price whose page still
shows its quote, so start with the rows it could not: those with
`withdrawn`. Its `why` says what happened. When the page's wording changed,
write the page's new price text into `quote`, the numbers into `ac`/`dc`,
`changed` and `checked` to today, and remove `withdrawn`. Check
`python3 check.py run <copy of the file>` finds the new quote.

## 1. Start a branch

```bash
git fetch -q origin
git switch -c prices/$(date +%Y-%m-%d) origin/main
```

If a `prices/*` pull request is already open (`gh api repos/sami79031/chargeahead-prices/pulls`),
add to its branch instead of opening a second one.

## 2. Check every operator

For each row in each `<cc>.json`:

- **`check: page`**: fetch `source` (WebFetch). Read the per-kWh price, VAT
  included (KDV dahil), for AC and for DC. A range (discounts by place or
  time) is `[min, max]`.
  - Same as the row: set `checked` to today (and refresh `quote` if the
    page's wording changed).
  - Different: set the new `ac`/`dc` (and tiers), `changed` and `checked`
    to today, and copy the page's price text verbatim into `quote`
    (outside Turkey `validate` refuses a number that is not in the quote).
    Never write a number you did not read on the page: quote or nothing.
  - Page unreadable, or the numbers unclear (members only, excl. VAT, a
    campaign): leave the row as it is and list it under "Check by hand".
    Exception: Eldrive, below.
  - Outside Turkey, record the price for paying at the charger without an
    account (`kind: adhoc`) where the operator says in words that it is
    that; else its app's price without a subscription (`kind: registered`),
    and only where one price per current holds for the whole network.
    Subscription prices go in `note`. Never change a row's kind in a routine
    check: list it under "Check by hand". An operator that prices per
    station, by time of day or by minute gets no row.
- **`check: app`**: the price is only in the operator's app. Leave the row
  and list it under "Check by hand" with its `source`.

Only the operator's own pages count. Comparison sites and news (araclo.com,
karekod.org, tamindir, newspapers) may only tell you to look again at an
operator's own page: never copy a price from them.

New operator found on an operator's own site or in drivers' reports? Add a
row with `check: page` or `app`, its `source`, `kind`, `vat`, `quote`, and
its brand's other spellings in `keys` (how station data writes the brand:
"Zorlu Energy Solutions" for ZES; in Bulgaria the Cyrillic spelling too).
Skip operators in README's "Not priced on purpose" list unless the reason
given there no longer holds on their own page.

Eldrive (Bulgaria): its row's `watch` reads its news page every day and
withdraws the price while a recent post speaks of prices. If the daily
check withdrew it for a post that is not about prices, say so in the pull
request; don't loosen `words` to bring it back early.

A change `summary` marks "⚠ needs eyes" (over 30%, or a new row) goes in
the pull request under its own heading with the page text, so Sami opens
the page before merging.

## 3. Validate and summarise

```bash
python3 prices.py validate
python3 prices.py summary origin/main
```

Fix every problem `validate` reports.

## 4. Open the pull request

Commit only the `<cc>.json` files you changed, push the branch, and open
the pull request with `gh api`:

- Title: `Prices <date>: <n> changed` (or `Prices <date>: no changes`).
- Body: the `summary` lines; for each change, the page text you read;
  then "Check by hand" with each operator, its `source` and why.

## 5. Finish

Print: `prices-check: <n> rows checked, <c> changed, <h> by hand, PR <url>`.
