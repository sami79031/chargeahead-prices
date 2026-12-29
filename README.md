# ChargeAhead charging prices

Per-operator EV charging prices, per kWh with VAT, as each operator
publishes them on its own website or app, with the day they were last
checked. The [ChargeAhead](https://github.com/sami79031) app shows them on
charging stops.

| File | Country | Currency | What the numbers are |
|---|---|---|---|
| [`tr.json`](tr.json) | Türkiye | TRY | List price (one AC and one DC price per operator by law) |
| [`bg.json`](bg.json) | Bulgaria | EUR | As the operator publishes it: its app price without a subscription (a card terminal may charge another price), or, for OMV eMotion, the price at the card terminal |

Not priced on purpose, because a number for the whole network would be a
guess. Bulgaria:

- **Electrocharge** publishes 0.35 € AC and 0.39 € DC, but says on the same
  site that prices can vary by time of day and that there may be a minimum
  charge (checked 2026-11-30). No station of it was in the data either.
- **Tesla, Lidl, Kaufland, EVN2GO, Wink, Kia Hypercharge, Electrip** publish
  no pay-at-the-charger price on a page of their own (checked 2026-11-29).

**Fines Charging** prices per station, so it has no row either: its prices come
station by station from its public list ("Open-data sources", below).

Prices are list prices: operators may charge less at some places or times,
and app or membership prices can differ. Every morning a script reads each
operator's page: a price is updated only when the page's wording is the
same but for its numbers and it moved 30% at most, and withdrawn when the
page can't confirm it for three days, or at once when the page says
something else. They are provided as-is,
without warranty: the price that applies is the one the operator shows at
the start of charging.

## Open-data sources

Prices for the Netherlands, Germany, France, Ireland, Lithuania and Finland,
and those of Fines Charging in Bulgaria, are pay-at-the-charger (ad hoc)
prices, station by station, imported daily by `feeds.py` into per-area files
on the [`feeds`](../../tree/feeds) branch.

| Country | Source | Licence |
|---|---|---|
| Netherlands | [NDW open data](https://opendata.ndw.nu/), charging point locations and tariffs (OCPI) | [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/) |
| Germany | [MobiData BW](https://www.mobidata-bw.de/), "Gebündelte Daten E-Ladesäulen" ([OCPDB](https://api.mobidata-bw.de/ocpdb/)) | [Datenlizenz Deutschland – Namensnennung – 2.0](https://www.govdata.de/dl-de/by-2-0) |
| Germany, within MobiData BW | Eco-Movement, EnBW AG | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| Germany, within MobiData BW | chargecloud, Wirelane, Smatrics, Inergia | [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/) |
| France | [QualiCharge](https://transport.data.gouv.fr/datasets/6818bce2d9af175f6e01a1b2), the national register of charging points, on transport.data.gouv.fr | [Licence Ouverte 2.0](https://www.etalab.gouv.fr/licence-ouverte-open-licence/) |
| Ireland | [Transport Infrastructure Ireland, Data Exchange Platform](https://www.zevi.ie/data-exchange-platform-dxp-api-service) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| Lithuania | [Via Lietuva](https://ev.vialietuva.lt/en/data-provision) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| Finland | [Fintraffic / digitraffic.fi](https://www.digitraffic.fi/en/) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| Bulgaria | [Fines Charging](https://finescharging.com/public-api), the operator's own list | None named: published by the operator "for public integrations" |

Changes made to the data: only prices for paying at the charger are kept;
VAT is added where the source gives it separately, and prices whose VAT is
not given are left out, except ESB ecars (Ireland) and Eldrive (Lithuania):
their own pages have the same prices with VAT, so theirs are without, and it
is added; where a site has several prices for one kind of plug they are given
as a range; French points the register says can't be paid per charge are left
out; blocking fees and parking are left out; sites are
matched to ChargeAhead's stations by position and operator. Each price in
the app names its source.

## The private bucket

The tables and the open-data files are also published, as releases, to the
Google Cloud Storage bucket `chargeahead-places-prices` (`release.py`), which
the backend will read instead of this repository later:

```
price-tables/live.json                  {"release": "<id>", "kept": ["<id>", …], "movedAt": "…"}
price-tables/releases/<id>/bg.json
price-feeds/live.json
price-feeds/releases/<id>/index.json    the same files as `ocpi/` on the `feeds` branch
```

A release never changes once it is live, and `live.json` moves to a new one only when all of
it is there. The last 7 of each are kept. The tables are published after every
merge that changes one and after each daily check, the open data once a day.
The very first release of each needs the workflow's `first` ticked. The
Actions log in without a stored key: Google Cloud accepts only the `main`
branch.

After every publish the run compares the bucket with GitHub, file by file
(`release.py sync`). When they differ it publishes again, and the run fails
when they still do.

The German source limits how much it may be read, and refuses many requests at
busy hours. The import asks one page at a time and keeps asking, for 45 minutes at
most. When it still can't read it, the last good
German prices stay, with the date they were imported, beside the day's Dutch
ones, and the run warns. Once they are more than 3 days old every run fails,
though it publishes, until the source answers again. The backend shows none
older than 30 days. The five other sources (France, Ireland, Lithuania, Finland and
Fines Charging) go the same way: one that can't be read, or suddenly has under half
its sites, keeps its last good prices, and never stops the others.

To undo a bad list, make an older release live, with a Google login that may
write to the bucket: `python3 release.py show chargeahead-places-prices/price-tables`,
then `python3 release.py restore chargeahead-places-prices/price-tables <id>`.
For a table, **also revert the change on `main`**: the next run would publish
it again. Until the backend reads the bucket, only `main` counts.

`python3 prices.py validate` checks the files; `python3 prices.py summary`
shows what a branch changes.

The hand-kept tables (`tr.json`) and the code are released under
[CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/): use them
freely. The open data on the `feeds` branch keeps its sources' licences
(above).
