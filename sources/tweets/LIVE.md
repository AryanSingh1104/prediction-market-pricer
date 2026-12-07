# Live Musk post-count pricing

Run from the root of the prediction-market-pricer bundle with Python 3.10 or later and Internet access.

```sh
python3 sources/tweets/live.py --output musk_live_snapshot.json
```

Generate the baseline archive with `python3 sources/tweets/download.py --output data/tweets_history.json`. Use `--history` to point to another local archive. On a Mac where standalone Python cannot find the system certificates, set `SSL_CERT_FILE=/etc/ssl/cert.pem` for the command. Public endpoint access requires no account or exchange credentials.

The script verifies that the XTracker and Gamma names and time windows match. It independently queries the official tracker total and counts archived posts whose recorded import time is at or before the snapshot cutoff. The official tracker total is requested a few seconds later, so a new import can produce a visible mismatch. The script reads the Polymarket order book for each currently open Yes token. The timestamp and size are the exchange-reported time and quantity at each best quote. An order book can change while a snapshot is being collected.

For a currently running market with a count window of up to seven days, probabilities come from the historical clock-matched count model. The offline replays measured Tuesday-to-Tuesday and Friday-to-Friday events at 6, 24, and 72 hours before the window ends. Shorter contracts and horizons outside that range are extrapolations. Pre-window, closed, and monthly events retain counts, status, and available quotes in the snapshot. They have blank model probabilities. Each snapshot captures one point in time.

The optional 80% market and 20% model blend needs two-sided, age-limited quotes for every bracket that the current count still allows. Quote prices in the blend are normalized across the event. Missing books for still-possible brackets leave the blend blank. The separate model probabilities cover every bucket. Bid and ask data are shown as available and can be one-sided.

For forward scoring, keep successive snapshot JSONs under different names. Run `python3 sources/tweets/score_snapshot.py musk_live_snapshot.json` to score saved predictions after official settlement. The stable keys are each event's `slug` and bracket's `condition_id`. An ended count window with a pending settlement is a different status. `current_count_bucket` describes the observed count even while a market remains open.

Public data come from XTracker, Gamma and the Polymarket CLOB. The script also checks the official Kalshi series listing. It has no order-entry code. [XTracker](https://xtracker.polymarket.com/docs) · [Gamma](https://docs.polymarket.com/api-reference/events/get-event-by-slug) · [CLOB](https://docs.polymarket.com/api-reference/market-data/get-order-books-request-body) · [Kalshi](https://docs.kalshi.com/api-reference/market/get-markets)
