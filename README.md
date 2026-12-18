# ancillary-services

Monthly trends for the Swedish ancillary-services capacity markets (FCR, aFRR, mFRR), built from
Svenska kraftnät's open data (data.svk.se, licence CC BY 4.0). Prototype for a "Market insights" tab on bouncyenergy.com.

- `scripts/fetch_data.py` – fetches the three datasets through the portal's API, validates them strictly
  (licence, fields, zones, units, row counts, freshness) and writes `docs/data.js` and `data/monthly.csv`.
  FCR was discontinued by Svenska kraftnät in April 2026, so it is aggregated once and cached in `data/fcr-cache.json`.
- `.github/workflows/update.yml` – runs every Monday (and manually). If the script fails, an issue is opened.
- `docs/` – the static web page (Chart.js, no build step).

Methodology notes (also shown on the page): FCR prices before 1 Feb 2024 are averages of contracted capacity, afterwards marginal prices;
aFRR only covers hours with local procurement in Sweden; the current incomplete month is not shown.
Attribution: Svenska kraftnät, Electricity market – Open data (CC BY 4.0).
