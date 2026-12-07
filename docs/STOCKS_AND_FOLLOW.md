# Stock agent and bot follower

Two paper-only agents that sit beside the Kalshi bot. Neither can place a real
order: fills are simulated and stored in their own SQLite files
(`stock_trading.db`, `follow_trading.db`).

## Run

```bash
python cli.py stocks run        # stock agent: ticks every 60s, trades in market hours
python cli.py follow run        # bot follower: reviews accounts, copies trades
npm run dev                     # dashboard: /stocks and /follow
```

Other commands: `stocks status`, `stocks backtest [--mode daily|intraday]`,
`stocks reset --yes`, `stocks politicians`, `follow status`, `follow reset --yes`.

Settings (environment): `STOCKS_UNIVERSE` (space/comma separated symbols),
`STOCKS_STARTING_CASH` (default 100000), `STOCKS_TICK_SECONDS`,
`STOCKS_MAX_POSITION_PCT`, `STOCKS_DAILY_LOSS_HALT_PCT`, `STOCKS_DB_PATH`,
`FOLLOW_DB_PATH`.

## Stock agent (`src/stocks/`)

Data is Yahoo Finance's keyless chart/spark endpoints (near real time) and its
per-symbol RSS headlines. The same `StockAgent.tick()` runs live and in
backtests (`ReplayMarketData` hides every bar until it has closed).

Capital is split across sleeves:

| Sleeve | What it does | Starts with |
| --- | --- | --- |
| core | Capital the others are not using sits in SPY | whatever is left |
| momentum | Weekly: hold the 5 strongest uptrending names, trailing ATR stop | 15%, real |
| pullback | At the close: buy uptrending names with RSI-2 < 10, sell the bounce | 20%, real |
| scalper | Intraday opening-range breakout on unusual volume | 5%, trial only |
| congress | Copies fresh stock buys disclosed by followed politicians | 5%, trial only |

The allocator re-weights each sleeve from its last 40 closed trades, moves any
sleeve whose record turns clearly negative to the trial ("shadow") book, and
promotes a trial sleeve only after 30+ trial trades with a clearly positive
record. Risk rules: 12% max per stock, no margin, no shorting, new buys halt
for the day after a 3% drop, stale quotes are never traded on, negative
headlines veto new entries.

### What the backtests say (2016-11 to 2026-11, daily bars, costs included)

| Universe | Agent CAGR / Sharpe / max DD | SPY buy-and-hold |
| --- | --- | --- |
| Default 40 names (picked today - hindsight) | 16.3% / 0.86 / -34% | 12.1% / 0.70 / -34% |
| Dow 30 as of 2021 | 11.4% / 0.68 / -33% | same |
| Sector ETFs | 11.3% / 0.68 / -33% | same |

Read this as: the agent earns roughly the market's return. The outperformance
on the default universe comes from choosing this cycle's winners in advance and
should not be expected live. Intraday strategies tested on 60 days of 5-minute
bars (opening-range breakout, VWAP reversion, intraday momentum, gap fades)
lost money after 2 bps/side costs, which is why the scalper is trial-only.

The dashboard compares the account with "the same money in SPY" from the first
tick that recorded an index price, and shows the largest fall from a peak.

### Politician trades (`src/stocks/congress.py`, dashboard `/politicians`)

Members of Congress must disclose their own and their spouse's stock trades
within 45 days (STOCK Act). The agent polls those filings every 30 minutes
through Capitol Trades' public feed (an unofficial aggregation of the House
Clerk and Senate eFD filings; each trade links back to the official filing)
and stores them in `stock_trading.db`.

```bash
python cli.py stocks politicians                    # sync and list the newest filings
python cli.py stocks politicians --name pelosi      # one politician's trades
python cli.py stocks politicians --follow "Khanna"  # add to the follow list (--unfollow removes)
python cli.py stocks politicians --score            # measure disclosed buys against SPY
```

Nancy Pelosi is followed by default (`CONGRESS_FOLLOW`, comma separated names
or bioguide ids, sets the initial list). Up to three more members are followed
automatically when their disclosed buys have clearly beaten the market.

Each stock buy is scored from the first close *after* it was published against
SPY over the same days - what a follower could have earned, not what the
politician earned. The `congress` sleeve paper-buys a followed member's
disclosed purchase when it is $15K or more and no older than a week, and sells
when they disclose a sale, after 90 days, or at a 15% loss. It trades in the
trial book only: filings lag the trade by days to weeks and studies of
post-2012 disclosures find little dependable edge in copying them, so it has
to earn real (paper) capital through its own record like any other sleeve.

To connect a real broker later, implement `Broker` in `src/stocks/broker.py`
(`buy`, `sell`, `positions`, `equity`) and pass it to `StockAgent`.

## Bot follower (`src/follow/`)

Stock exchanges and Kalshi publish an anonymous tape, so nobody can see which
account made a trade or what it earned. Polymarket settles on a public chain,
so every account's trades, positions and profit are public; that is the data
this agent uses.

Every 30 minutes it pulls the 40 most profitable accounts of the month, reads
each one's last 500 trades and scores how bot-like it is (trades per day,
whether it ever goes quiet, seconds between trades, repeated order sizes). It
follows the 8 most profitable accounts that score as bots, skipping market
makers whose fills are spread capture. Every minute it checks the followed
accounts for new trades and paper-copies a buy when it is at least $250, priced
0.05-0.95, and still available within 3 cents of what the bot paid. It sells
when the bot sells or the market resolves. Each account review, trade seen and
copy/skip decision is stored with its timestamp and shown on `/follow`.

"Bot" is an inference from behaviour, not a label the venue provides.
