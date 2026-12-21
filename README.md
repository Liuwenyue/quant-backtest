<p>
  <a href="README.md"><img alt="English" src="assets/readme/en-on.svg"></a>
  &nbsp;
  <a href="README.zh.md"><img alt="中文" src="assets/readme/zh-off.svg"></a>
</p>

# Minute-bar momentum backtest (educational)

This repository replays a precommitted NVDA / AAOI minute-bar momentum rule and checks whether the old result still stands once the data cleaning and the fills are causal. The sums below are sums of per-trade simple returns on one historical sample. They are not an account curve, not a trading signal, and not a forecast.

This is an educational backtest about probability and risk. It is not investment advice, and nothing here places an order.

The standing design for the remaining work is in [docs/OPTIMIZATION_PLAN.md](docs/OPTIMIZATION_PLAN.md) ([简体中文](docs/OPTIMIZATION_PLAN.zh.md)).

[Ten-bar stop-and-reverse study](docs/fangfangtu.md) defaults to NVDA, AAPL and GOOGL. Install `pyarrow==20.0.0` and run `python -m engine.fangfangtu_expand --panel history`.

[Six strategies and per-stock results](docs/fangfangtu-versions.md) · Run `python -m engine.fangfangtu_compare --panel history`.

[Timed stop entries, audit and three-stock comparison](docs/fangfangtu-timing.md) · `python -m engine.fangfangtu_compare --timed --panel history`.

[V7 context filters and per-stock comparison](docs/fangfangtu-context.md) · `python -m engine.fangfangtu_compare --context --panel history`

[V8 context-based exits and matched trades](docs/fangfangtu-exits.md) · `python -m engine.fangfangtu_compare --exits --panel history`

[V9 rolling context, entry costs and three-stock results](docs/fangfangtu-dynamic.md) · `python -m engine.fangfangtu_compare --dynamic --panel history`

[V10 multi-timeframe filters, exit styles and fixed-rule checks](docs/fangfangtu-v10.md) · `python -m engine.fangfangtu_compare --v10 --panel history`

[V11 entry filters and partial exits vs V10.4](docs/fangfangtu-v11.md) · `python -m engine.fangfangtu_compare --v11 --panel history`

[V12 regime filters, trend exits and 1R sensitivity](docs/fangfangtu-v12.md) · `python -m engine.fangfangtu_compare --v12 --panel history`

[V12 replay parity and live risk controls](docs/fangfangtu-refactor.md)

## Run

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest
.venv/bin/python -m engine.report
```

`pytest` locks the bundled CSV totals and the corrected engine. `python -m engine.report` prints the same figures. The test harness should set `QUANT_NEW_ENGINE_DIR` to this repository's root directory, so imports such as `engine.backtest` resolve. Do not point it at the `engine` package folder.

Alpaca is not contacted unless you export `APCA_API_KEY_ID` and `APCA_API_SECRET_KEY`. If either variable is missing, `legacy/alpaca_validate.py` exits before any request. Do not put keys in the repo.

## Local Eastmoney files

Read `SYMBOL_INTERVAL.csv` under `~/quant-data/eastmoney/` or pass `--root`. The collector writes `time_utc,open,close,high,low,volume`. Date filters include both endpoints and use US Eastern trading dates.

~~~bash
.venv/bin/python -m engine.eastmoney NVDA --interval 5m --start 2026-11-20 --end 2026-12-17
.venv/bin/python -m engine.eastmoney AAOI --interval 1m
.venv/bin/python -m engine.eastmoney NVDA --interval 1d
~~~

The Python loader `engine.data.load_eastmoney` maps intraday end stamps to NYSE bar opens, including DST and short sessions. Daily dates use the collector's UTC+8 midnight convention. The JSON report records the full file SHA-256 and the closing timestamp of the last selected bar. Each run uses one symbol, interval and feed. The loader rejects unordered, duplicate and off-grid timestamps and invalid OHLCV. The engine checks for intraday gaps.

The 15-minute lookback and maximum hold span 15, 3 or 1 bar on 1m, 5m or 15m data. Interpret each interval separately. ATR14 and volume SMA20 count bars, and coarse bars obscure intrabar ordering. The CLI reports coverage only for 60m and 1d, which exceed the strategy horizon. Commission is a fixed fraction of entry notional per side.

Of the 24 files in the server snapshot through 2026-12-17, 18 passed whole-file loading. DRAM 1m and 5m and GLW daily had inconsistent OHLC, while DRAM 15m and 60m and GLW 15m had off-grid timestamps. Each of the four valid 1m files covered one day. The table sums simple net returns per trade over each full 5m file with no blackout and 0.03% commission per side.

| Symbol | SHA-256 prefix | Sessions | Trades | Stop/gap sum | Close sum |
|---|---|---:|---:|---:|---:|
| NVDA | dd9fc2c42d | 19 | 26 | +0.8812% | +0.1233% |
| AAOI | 2a17ea45ea | 19 | 30 | −3.8226% | −1.2823% |
| COHR | 39fc83d3af | 19 | 26 | −3.8347% | −3.6755% |
| GLW | cbcfac0859 | 18 | 22 | −3.0795% | −2.7284% |

## What can be compared with the handover

On `NVDA_v3_clean_bars.csv`, the old close-stop loop in `engine/legacy.py` reproduces the bundled trade files exactly:

| Book | Trades | Sum of stored `net_pct` |
|---|---|---|
| v3 clean, no blackout | 56 | **+0.03%** |
| v3 clean, handover blackout | 38 | **+0.37%** |

Those two numbers use a same-day full-session volume cap and stops checked on the close. They are the baseline. The other bundled files that do replay from the bars in the package are: v1 NVDA 0.40% −8.30% (127 trades), AAOI v1 −40.24% (141), NVDA v1 at 0.80% −4.75% (61), v2 NVDA +0.17% (24, from `nvda_1m_bars.csv`).

## What is not comparable

- `NVDA_vbt_trades.csv` is the vectorbt prefilter (first three signals of the day, 32 trades, about +3.91%). That is a different rule. The +1.7% to +4.45% sweep in `legacy/vbt_nvda_v2.py` was run on that prefilter. It is not an optimization result. `engine/orders.py` sends the handwritten 56 trades through `Portfolio.from_orders` instead.
- The first expanded v2 print (−3.58%) and the polluted blackout print (−0.52%) were discarded in `HANDOVER.md` because Yahoo volume changed between downloads. Do not cite them.
- Swapping only the volume cap inside the old close-stop loop, on `NVDA_v2_expanded_bars.csv`, is a comparison, not a new baseline and not a parameter search. Expanding median through the current bar prints **+2.25%** (55 trades, win rate about 54.5%). Prior-day median prints **+0.05%** (56 trades). No cap prints −1.26% (55 trades). Do not tune thresholds from these figures. The locked result remains +0.03%.
- `AAOI_v2_trades.csv` sums to **−5.901%** (24 trades, win rate 33.3%). Replaying the same v2 rules on the only AAOI bars in the package, `AAOI_1m_bars.csv`, yields **−2.733%**: 21 trades match, 3 appear only in the replay, 3 appear only in the file, and 3 shared trades have a different net. There is no contemporaneous AAOI v2 bar file in the package, so −5.901% is not reproducible from the bundled bars. The rules are not retuned to force that number.
- The corrected engine below changes the volume cap and the fill. Its sums are not a revision of +0.03%.
- Yahoo full-market volume and Alpaca IEX volume are different tapes. The engine refuses a frame that mixes `feed=yahoo` with `feed=iex`.

## What the corrected engine changes

The rule itself is unchanged: 15-minute momentum, threshold `max(0.40%, 1.5 × ATR14%)`, VWAP side, volume above 1.2 × SMA20, stop 0.50%, target 1.00%, hold 15 minutes, at most three completed trades a day, next entry only after the exit, 10:00 ET onward.

The mechanics that were not causal are:

- Volume is capped at 5× the expanding median through the current bar. The stored `vol_cap` column is 5× the whole session's median, and 39 of the 56 official signals fall in 10:00–10:59 ET, before that median exists. Tests show the morning cap moves when the afternoon is included, and that the expanding cap does not.
- A bar moving at least 5% from open to close on at most 3× the session's expanding median volume (e.g. 2026-11-10 13:00 ET) is flagged at its close. Indicators substitute the open for its high, low and close, and the bar cannot signal. Standing orders use raw OHLC. Only the retrospective audit uses the following open.
- Count the entry bar as bar one. In the previous loop, 18 of 55 trades reached bar 16. A time exit on 1m bars now uses the 15th close. Truncating the file leaves an unfinished position out of the completed book. A target already crossed at the open fills at its limit. When both levels first touch intrabar, the stop wins. Levels use decimal arithmetic before comparison with observed prices.
- A signal uses a finished bar and the entry is the next bar's open. The stop is checked on the entry bar. A touch is the low or the high. An adverse gap fills at the open, which can be worse than the stop. The same path is also filled at the close. On this sample the worst close-fill is about −1.14%, past the −0.56% that a 0.50% stop plus 0.03% each way would suggest. The bundled v2 files already showed official closes worse than −0.56% (NVDA −1.053%, AAOI −2.027%).
- Early closes and holidays come from pinned `exchange_calendars` 4.13.1 (`XNYS`), not from the last bar in the file. 2026-11-27 closes at 13:00 ET, so the signal window ends at 12:30. 2026-11-26 is closed. 2026-12-24 is the other early close in that calendar (13:00 ET).
- One-way commission is reported at 0.03%, 0.05%, and 0.10%. AAOI borrow is not in any net this round. No borrow rate is stored or estimated. `borrow_annual` stays at 0 and is not applied to PnL; it is wired in only after a rate is precommitted. A non-zero value is rejected.

On this one sample, with a causal cap, current-bar spike screening, and stop-or-gap fills together, the no-blackout book is 55 trades and the sum of per-trade nets is about **+3.18%** at 0.03% per side, **+0.98%** at 0.05%, and **−4.52%** at 0.10%. The close-fill sum is about +3.12%. That combined path is not the +2.25% cap-only diagnostic, and it is not a new baseline. The sign is not stable across the commission grid. That is a statement about costs, not a claim of an edge. The locked cost table on the original 56-trade gross is +0.034% / −2.206% / −7.806% at those three rates.

Regime labels (session open to session close, ±1%) are applied after the session. They do not filter entries. Up, down, and range days are all in the file. A chronological split keeps the first 10 sessions as the period where the rules were already fixed and reports the later 9 sessions once. Rules are not refit on the later part. One split is not confirmation.

The handover blackout (NFP, CPI, PPI, 2026-11-17, FOMC minutes, PCE) still reproduces the 38-trade file. 2026-11-17 was earnings after the close, so the corrected calendar does not drop that regular session. Dropping it remains available only as the historical control, not as a new search.

## Checks and stress diagnostics

These checks do not move the locked baseline (v3 clean, no blackout, 56 trades, +0.03%). The expanding-median +2.25%, the prior-day-median +0.05%, and the vectorbt prefilter are still diagnostics, not baselines. Nothing here places an order.

1. **Truncated series.** The report recomputes indicators, spike flags, execution prices and signals on 262 prefixes of the bundled sample. Every residual must be exactly zero, including the last bar at the spike.
2. **Warmup.** ATR period 14 and volume SMA period 20 are the precommitted windows. A bar can signal only after both are full (the longer window is first full at index 19). The startup table compares that guard with a partial-window pass. The partial pass is not a baseline.
3. **Snapshot identity.** Each loaded bar file is stamped with the sha256 of its bytes, the source tape (`yahoo` for the bundled files), and the timestamp of its last bar. A run refuses mixed stamps and refuses Yahoo volume mixed with Alpaca IEX volume.
4. **Regime report.** Buy-and-hold, up versus down sessions, long versus short, trade count, expectancy, and the standard deviation and standard error of the trade returns are printed together. A single total is not the report. The difference between the trade-return sum and buy-and-hold is not an excess return.
5. **NYSE calendar.** See the early-close bullet above. The window does not move when later bars are dropped from the frame.
6. **Slippage stress.** Predeclared, not fit on this sample: 0, 1, and 2 ticks adverse (tick = $0.01) and quoted spreads of $0.01 and $0.05. Half of a spread is charged against the position on the entry and half on the exit. Each tier is shown at the existing 0.03%, 0.05%, and 0.10% one-way commission, on both the stop fill and the close fill. Every figure is a stress diagnostic. The prettiest tier is not a new baseline.
7. **Circuit breakers.** Daily-loss and consecutive-stop switches exist and default to off. No precommitted threshold exists, so `daily_loss_limit` and `consecutive_stop_limit` stay unset. Turning a switch on without its limit raises. A limit does not turn its switch on. The numbers are not taken from this sample.

## Data

`NVDA_v3_clean_bars.csv` is the Yahoo minute file the handover cleaned with the lookahead cap (7,231 bars, 2026-11-02 through 2026-11-27). Yahoo minute volume in that note changed on a re-download (2,455 of 7,231 volume values, 126 closes). Do not re-fetch Yahoo and treat the new file as the same sample. Do not tune thresholds on it.

The historical scripts listed in `HANDOVER.md` now live in `legacy/`. The early minute backtests (`nvda_1m_backtest.py`, `nvda_1m_08_backtest.py`, `aaoi_1m_backtest.py`), `v2_backtest.py`, `v2_expanded.py`, `v3_news_blackout.py`, `v3_clean.py` and `vbt_nvda_v2.py` retain their original workspace paths. Some download fresh data or overwrite CSV files. Use `python -m engine.report` to reproduce the bundled results.

`original/alpaca_validate.py` is the validator as imported. The updated `legacy/alpaca_validate.py` flags outliers against each day's median and a rolling median, uses a looser open-minute check, and lists bad bars instead of failing the whole file. It does not quote the discarded −3.58% run.

`engine.data.DatasetSpec`, `load_dataset`, and `replay_dataset` load named local files without network IO, enforce unique increasing timestamps and snapshot identity, drop stored derived columns on non-bundled files, and replay the locked legacy rules without retuning. A replay reports `verdict="reproduced_official_book"` only if the file’s SHA-256 matches the bundled v3 snapshot and the replay reproduces both the 56-trade and 38-trade books. Every other file reports `"new_sample"`.

## Evaluation protocol and Alpaca Paper adapter

- **Purged walk-forward (`engine.evaluate.walk_forward`):** runs `FROZEN_V1` with a precommitted embargo of at least 20 bars (`max(ATR_WINDOW, VOL_SMA_WINDOW, MOM_WINDOW, HOLD_BARS)`), purges crossing train/test labels, stops on a positive-train to negative-test reversal (`status="stop"`), and keeps `confirmation=False` on the 19-session sample.
- **Paper trading (`paper/`):** delegates signals directly to the causal `engine.backtest` with locked parameters and never calls `engine.legacy`. It refuses Yahoo or mixed tapes and allows only `https://paper-api.alpaca.markets` and `https://data.alpaca.markets` with `feed=iex`. It reads `APCA_API_KEY_ID` and `APCA_API_SECRET_KEY` only from the environment and exits before any HTTP request if either is missing. It writes redacted local event and fill-reconciliation logs under `paper_logs/` (uncommitted). All paper records carry `role="not official"`.
- **Gated live operations (`live/`):** operates separately from the paper adapter and workbench shell. The live gate rejects workbench shell payloads and paper-trading checkboxes as confirmation. It refuses every live order unless an explicit `LiveConfirmation` (`live=True`, typed symbol matching the order, bound side/qty, timezone-aware timestamp), a `PositionLimits` record precommitted independently of the 19-session sample (`max_shares` and `max_notional`, failing closed when absent), an unlatched persistent `KillSwitch` (`manual_halt` cancels open orders and blocks entries until a logged `clear_halt`), and complete single-tape IEX `signal_bar` metadata are all present. Automatic breakers stay off unless independently precommitted. Local redacted audit, signal-bar, and fill-reconciliation logs write under `live_logs/` (uncommitted) with `role="not official"`.

```bash
# Requires APCA_API_KEY_ID and APCA_API_SECRET_KEY; exits before any HTTP call when missing
.venv/bin/python -m paper positions
.venv/bin/python -m paper cancel <order_id>
.venv/bin/python -m live positions
.venv/bin/python -m live halt --operator ops --reason "manual check"
```
