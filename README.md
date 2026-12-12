# Continental Watch

A live, open-source map of Africa built for Alex: an ERM view (trigger signals, AU/REC response, elections, analysis), news from 32 feeds including The Economist, NYT and Al Jazeera tabs, GDELT conflict and unrest events, military aircraft, disaster alerts, earthquakes, internet disruptions, AU suspensions, peace operations and a personal watchlist.

**Live site:** https://nbehabtu.github.io/continental-watch/

## How it works

- `index.html` is the whole site.
- `scripts/fetch.py` runs every 30 minutes in GitHub Actions (`.github/workflows/pages.yml`). It reads the news feeds, the last 24 hours of GDELT event exports for Africa and military aircraft from adsb.lol, writes them to `data/`, and republishes the site. Standard library only.
- Disaster alerts (GDACS), earthquakes (USGS), internet outages (IODA) and country summaries (Wikipedia) load in the browser straight from their sources.
- If the server copy is missing or stale, the page reads the news feeds itself through rss2json.

## Updating

- **News feeds:** edit the `FEEDS` list in `index.html` (one feed per line). The fetch script reads the same list.
- **AU suspensions, peace operations, regional bodies, REC membership:** edit `SUSP`, `OPS`, `RECS`, `RECM` and `RECNOTE` in `index.html`.
- **ERM trigger keywords:** edit `TRIG` (domains) and `ACT` (responders) in `index.html`. They are fixed, current as of December 2026.
- **NPR podcasts:** edit the `PODS` list in `index.html`; the fetch script reads it too.
- **Emblem and icons:** `assets/`.
- **Starter watchlist:** edit `STARTER` in `index.html`. Topics Alex adds are saved in his browser.
- **Run now:** Actions tab → "Refresh data and publish" → Run workflow.

GitHub pauses scheduled workflows after 60 days without a commit; the workflow makes an empty commit every 45 days to stay on.

Design inspired by [ShadowBroker](https://github.com/BigBodyCobain/Shadowbroker) (AGPL-3.0). No ShadowBroker code is included.
