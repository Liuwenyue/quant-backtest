**English** · [简体中文](OPTIMIZATION_PLAN.zh.md)

# Standing design for the remaining work

The file name is an optimization plan. In this repository that means the design of the remaining system. It does not mean a search for a higher in-sample return.

This is a standing design for the remaining work on an educational NVDA / AAOI minute-bar momentum backtest. The project can grow into a complete research workbench, then paper trading, then live trading. An engineer should be able to implement from this text. It is not a promise of returns, and it is not trade advice.

> This document discusses probability and risk only. It is not trade advice, it does not promise returns, and it does not place orders.

The Simplified Chinese file is the primary copy. Both files have the same sections and the same facts. A later edit changes both in the same commit. `engine/constants.py` remains the source of the frozen rule numbers. This document does not replace it.

## 1. What this document is

The educational backtest replays one precommitted minute-bar momentum rule and checks whether the old result still stands once cleaning and fills are causal. Sums below are sums of per-trade simple returns on one historical sample. They are not an account curve, not a trading signal, and not a forecast.

Work that is already on `main` is summarized so it is not redone. The six sections after the constraints are the remaining design, in the order an implementer should read them. Section 8 says which slice is allowed to land first.

## 2. Starting point

| Item | Value |
|---|---|
| Repository | `Liuwenyue/-` (the repository name is the hyphen) |
| Branch this design is written against | `main` |
| Commit | `40ae10b730b75c8ed0a46d402d41d540513e2079` |
| Parent | `6dea71fd0a97f092dc4fcd594139bb0935c6645e` (`6dea71f`) |
| What that commit is | Current `main` after PR #9, which wires the workbench to the engine's rule parameters |

If `main` moves before an implementation PR, that PR rebases onto the latest `main` without a force-push and says so in the pull request. This design was written when `main` was still the commit above.

## 3. Locked baseline

The official baseline is the legacy close-stop path in `engine/legacy.py` (`run_close_stops`) on `NVDA_v3_clean_bars.csv`. It uses the same-day full-session volume cap and checks stops on the close. Those two books stay locked unless a later, explicit product decision replaces them. This document is not that decision.

| Book | Trades | Displayed sum | Engine sum of stored `net_pct` |
|---|---|---|---|
| v3 clean, no handover blackout | 56 | about +0.03% | +0.0340% |
| v3 clean, handover blackout | 38 | about +0.37% | +0.3690% |

The stored `net_pct` column is already in percent points. The 56-trade engine sum is about `0.034`, which is +0.0340% and which rounds to +0.03% at two decimals. The 38-trade engine sum is about `0.369`, which is +0.3690% and which rounds to +0.37%. A later report must not multiply those sums by 100 again.

Cost sensitivity on the official 56-trade gross book, same trades, three one-way rates, no borrow:

| One-way commission | Sum |
|---|---|
| 0.03% per side | +0.034% |
| 0.05% per side | −2.206% |
| 0.10% per side | −7.806% |

`engine/costs.py` builds that table with `sensitivity_from_gross_percent` on the stored gross. The grid is `COST_GRID = (0.0003, 0.0005, 0.0010)`. It is a sensitivity, not a search for a better rate.

The frozen rule, unchanged, lives in `engine/constants.py`:

- Signal: 15-minute momentum (`MOM_WINDOW = 15`), threshold `max(THRESH_FLOOR, ATR_MULTIPLE × ATR%)` with `THRESH_FLOOR = 0.004` and `ATR_MULTIPLE = 1.5`, ATR window 14, VWAP side, volume above `VOLUME_MULTIPLE = 1.2` times the volume SMA of window 20.
- Position: stop `STOP = 0.005` (0.50%), target `TARGET = 0.01` (1.00%), hold `HOLD_BARS = 15` minutes, at most `MAX_COMPLETED_TRADES_PER_DAY = 3` completed trades a day, next entry only after the exit, signals from `SIGNAL_START = 10:00` ET.
- Volume cap multiple `CAP_MULTIPLE = 5`. On the official path the cap is the same-session median (`cap_mode` omitted or `same_session`). That median uses later bars in the session. It is the historical baseline, not a point-in-time signal.
- Borrow: `BORROW_ANNUAL = 0.0`. `net_of_commission` rejects a non-zero `borrow_annual`. Net PnL excludes borrow until a rate is precommitted. This document does not invent an AAOI borrow rate.
- Regime labels use a finished session's open-to-close return and `REGIME_UP = 0.01`, `REGIME_DOWN = -0.01`. They are not entry filters. `TRAIN_SESSIONS = 10`.
- Calendar: pinned `exchange_calendars` 4.13.1, calendar `XNYS`.

A row is the official book only when all of the following hold:

- The engine entry is `engine.legacy.run_close_stops`.
- Stop, target, hold, threshold floor, and cap multiple are the locked constants. Cap mode is omitted or `same_session`.
- The bars are the bundled `NVDA_v3_clean_bars.csv` snapshot.
- The calendar is no blackout (56 trades) or the handover blackout (38 trades).
- Borrow is absent.

The corrected engine is not that book, including a run that happens to print 56 trades.

## 4. Figures that cannot be compared

These numbers stay diagnostic, or they stay incomparable. They are not optimization targets, and they are not a new official baseline.

Diagnostic only, from swapping the volume cap inside the old close-stop loop on `NVDA_v2_expanded_bars.csv`:

| Cap | Trades | Sum |
|---|---|---|
| Causal expanding median through the current bar | 55 | about +2.25% |
| Prior-day median | 56 | about +0.05% |
| Uncapped | 55 | about −1.26% |

Do not tune thresholds from these figures.

Corrected engine on the bundled v3 sample: causal expanding cap, current-bar spike screening, and stop-or-gap fills together. 55 trades. About +3.1828% / +0.9828% / −4.5172% at 0.03% / 0.05% / 0.10% per side. Close-fill about +3.1217%. The corrected columns `net_stop` and `net_close` are fractional returns, so the published percent is `100 × sum`. That combined path is not the +2.25% cap-only diagnostic. The sign is not stable across the commission grid. That is a statement about costs. The README rounds the 0.03% / 0.05% / 0.10% stop-fill sums to about +3.18% / +0.98% / −4.52%. Those rounded figures and the four-decimal figures are the same result.

`NVDA_vbt_trades.csv` is a different rule (vectorbt prefilter, about +3.91%). Do not cite it as comparable to this engine, and do not use it as an optimization target. `engine/orders.py` sends the handwritten 56 trades through `Portfolio.from_orders`. That is not a license to chase the prefilter.

`AAOI_v2_trades.csv` sums to −5.901% (displayed in some notes as −5.90%). Replaying the v2 rules on the only bundled AAOI bars, `AAOI_1m_bars.csv`, yields −2.733%. The file cannot be reproduced from the bundled bars. Keep it under "cannot compare." Do not invent bars, and do not change rules, to match −5.901%.

The first expanded v2 print (−3.58%) and the polluted blackout print (−0.52%) were discarded in `HANDOVER.md` because Yahoo volume changed between downloads. Leave them discarded.

Yahoo full-market volume and Alpaca IEX volume are different tapes. `engine.snapshot.tape_of` maps `yahoo` to one tape and `iex` / `alpaca` / `alpaca_iex` to the other. `assert_snapshot_identity` refuses a frame that mixes them.

## 5. Already on main

Summarized so a later PR does not rebuild it.

- Causal engine and the bilingual root README landed in PR #1, with later documentation fixes. The corrected mechanics are causal volume, a current-bar spike screen (2026-11-10 13:00), next-bar-open entries, stop-or-gap fills, and a close-fill column beside them.
- Seven engine checks landed in PR #4. They do not move the locked baseline.
  1. Lookahead residual on truncated series, including daily VWAP. The comparison is the one freqtrade's lookahead analysis makes. freqtrade is not imported. Every prefix must match exactly, including the spike bar.
  2. ATR(14) and volume-SMA(20) warmup. A bar can signal only after both windows are full.
  3. Snapshot hashing. Each loaded file is stamped with the sha256 of its bytes, the source tape, and the timestamp of its last bar. Mixed stamps are refused. Yahoo volume mixed with Alpaca IEX volume is refused.
  4. Regime and chronological-split reporting via `engine.evaluate.by_regime`, `chronological_split`, and `describe_performance`. One split is not confirmation. `trade_sum_minus_buy_and_hold` is not an excess return.
  5. NYSE calendar from pinned `exchange_calendars` 4.13.1 (`XNYS`), not from the last bar in the file. 2026-11-27 closes at 13:00 ET, so the signal window ends at 12:30. 2026-11-26 is closed.
  6. Fill and spread stress in `engine.stress.stress_table`: 0, 1, and 2 ticks adverse (`TICK_SIZE = 0.01`) and quoted spreads of $0.01 and $0.05, at the three commission rates, on the stop fill and the close fill. Every row's role is `stress diagnostic, not a baseline`. This is not a calibration.
  7. Circuit-breaker switches in `engine.breaker`. `daily_loss_enabled` and `consecutive_stop_enabled` default to off. `daily_loss_limit` and `consecutive_stop_limit` stay unset. Turning a switch on without its limit raises. A limit does not turn its switch on. No limit is taken from this sample.
- Vue 3 + Vite workbench in `web/` landed in PR #5. PR #8 and PR #9 wire it to stop, target, hold, threshold, and `cap_mode` (`same_session` versus `expanding`). Defaults keep the official books. Expanding-cap rows and corrected-engine rows stay labeled not official. One educational rerun may change only one of those fields. The page does not sweep them. `cap_multiple` is passed only at the locked default. The circuit breaker is not an argument on the page. `web/server/service.py` rejects breaker and borrow keys.
- The trading route is a shell. Its confirmation sets a local "done" step, shows that the order was not sent, and does not ask for a key.
- `legacy/alpaca_validate.py` reads `APCA_API_KEY_ID` and `APCA_API_SECRET_KEY` from the environment, exits before any request when either is missing, and requests `feed=iex` only. It does not place an order.

The bundled v3 window is short: about 19 trading days, 2026-11-02 through 2026-11-27 (`NVDA_v3_clean_bars.csv`, 7,231 bars). 2026-11-26 is closed. Do not claim out-of-sample robustness on this window alone.

## 6. Residuals to record

These are recorded so they are not mistaken for strategy bugs and not used as a reason to change rules.

- `web/package-lock.json` is not proven aligned to a git SHA.
- The trade table overflows horizontally around a 500px viewport. `web/src/styles.css` sets `.table-wrap { overflow-x: auto }` and `th, td { white-space: nowrap }`.
- The Chinese README SVG fonts are not proven on a real Windows machine.

## 7. Hard constraints

These apply to every slice below.

- Educational only. Discuss probability and risk. Do not promise returns. Do not give trade advice. Do not place a live order without an extra confirmation beyond the current shell checkbox.
- No secrets in the repo, in logs, in the UI, or in chat. If paper or live work starts, Alpaca keys are read only from `APCA_API_KEY_ID` and `APCA_API_SECRET_KEY`.
- Do not tune or sweep parameters on the dirty Yahoo sample or on look-ahead cleaning.
- Do not change the data source and the strategy, or the data source and a large parameter sweep, in the same round.
- Do not relax rules, hide constraints, or invent fills to make a backtest look better.
- Do not invent an AAOI borrow rate. Net PnL excludes borrow until a rate is precommitted. A non-zero `borrow_annual` stays rejected.
- The official 56-trade and 38-trade books stay locked unless a later, explicit product decision replaces them. Diagnostic numbers stay diagnostic.
- Prefer existing open-source ideas, and do not import a project merely to borrow a number.
  - freqtrade lookahead analysis is already the model for the truncation check. freqtrade protections are the family the circuit breaker belongs to. Do not copy freqtrade's default protection numbers. Limits stay unset until they are precommitted.
  - Qlib point-in-time data and dataset snapshots are the model for the named, hashed dataset. A signal feature uses only information known at that bar. The official same-session cap is the historical baseline and is not the point-in-time path.
  - Lean, backtesting.py, and Nautilus slippage stress are the model for `engine.stress`. The stress table stays a stress. It is not a fitted edge.
  - quantstats and vectorbt holdout reporting are the model for how a split is reported (counts, expectancy, dispersion, regime). They are not a reason to import vectorbt and search. The vectorbt prefilter is not a target.
  - `exchange_calendars` stays pinned at 4.13.1, calendar `XNYS`.
- Do not use mlfinlab. It is a stub and it is not an open-source license. Purge and embargo are written in this repository.
- Do not use information-driven bars. Do not use FinRL or any other small-sample reinforcement learner to change rules.
- Yahoo 1-minute volume is unreliable. The intended clean source is Alpaca Paper IEX. Do not mix Yahoo full-market volume or Yahoo VWAP with Alpaca IEX volume.
- The current bundled sample is about 19 trading days. Do not claim out-of-sample robustness on that window alone.

## 8. Implementation order

Read the six designs in the order below. Land them as separate slices.

1. This documentation pull request. It changes no engine, test, web, CSV, strategy, or lockfile code.
2. Anti-overfitting evaluation (section 10) is the first engine slice after the docs land. It is implementable on the bundled file, before a longer dataset exists. It does not create a new PnL baseline.
3. The data layer (section 9) is the prerequisite for calling a later result more realistic. It is its own pull request. That pull request replays frozen rules and does not retune. It may be written before or after section 10. It must not share a pull request with a strategy change or with section 10's protocol if that would mix a new file and a new metric into one result.
4. Execution realism (section 11) waits until a clean single-tape volume file exists.
5. Workbench completeness (section 12) is `web/` only. It may proceed beside the engine slices. It does not edit `engine/`, and it does not unblock paper trading.
6. Paper trading (section 13) waits until the evaluation protocol is in the tree. It is not an engine-check pull request.
7. Live trading (section 14) waits until paper trading has orders, cancels, reconciliation, and logs.

## 9. Data layer

### Goal

Add a named, hashed dataset adapter behind `engine.data`, reuse the existing snapshot hash, and replay the frozen official rules on a longer clean local file without changing a parameter.

### Why

More realistic results need a longer clean tape. The bundled window is about 19 trading days, and Yahoo 1-minute volume is unreliable (the handover already saw volume and closes change on a re-download). Changing the file and the rule in one round makes it impossible to tell which change moved the sum. The adapter is the prerequisite. It is not, by itself, a new baseline.

### Approach

Keep `engine.data.load_bars` as the loader for the bundled names, including `NVDA_v3_clean_bars.csv`. Current tests call it. The new adapter is an additional entry point, not a silent change to the bundled stamp.

Intended interface, for a later pull request to implement:

```python
@dataclass(frozen=True)
class DatasetSpec:
    name: str            # stable id, unique in the registry
    relative_path: str   # local file, repo-relative
    feed: str            # "yahoo" or "iex"; passed through engine.snapshot.tape_of
    symbol: str

def load_dataset(spec: DatasetSpec) -> pd.DataFrame:
    """Read one local file. Stamp sha256, source, timestamp, and feed. Then assert_snapshot_identity."""
```

- `sha256` is the existing `engine.data.sha256` of the file bytes.
- Stamps match `engine.snapshot.SNAPSHOT_COLUMNS`: `snapshot_sha256`, `snapshot_source`, `snapshot_timestamp`. `snapshot_timestamp` is the last `ts` in the file, which is the rule `load_bars` already uses. `feed` is the tape. `assert_snapshot_identity` already refuses mixed stamps, a missing stamp, and a source tape that disagrees with `feed`.
- Register the bundled file as a named spec, for example `nvda_v3_clean_yahoo`, pointing at `NVDA_v3_clean_bars.csv` with `feed="yahoo"` and `symbol="NVDA"`. A longer file gets a new name. An unknown name raises. `load_dataset` does not open a socket.

Bar schema for a new local file:

- Required raw columns: `ts`, `open`, `high`, `low`, `close`, `volume`, `date` (`YYYY-MM-DD` in America/New_York), `time` (`HH:MM` ET). Keep `et` when the file is meant to match the bundled schema column-for-column.
- The bundled v3 file also carries derived columns (`vol_raw`, `vol_cap`, `typ`, `pv`, `vwap`, `atr`, `atr_pct`, `thresh`, `mom15`, `vol_sma20`) from the old lookahead clean. On a new file those columns are absent, or they are ignored. Features are recomputed. Do not trust a stored VWAP on a new tape.
- Replaying the official book on the bundled file still calls `run_close_stops` with cap mode omitted, which reads the stored columns and must keep matching the 56-trade and 38-trade files.
- Replaying the frozen official rules on a new file means the locked constants and the legacy close-stop path. `cap_mode="same_session"` rebuilds the full-session median through `engine.clean.capped_volume` and `engine.legacy.close_stop_features`. That is the historical rule, applied to the new file. It is reported as a new sample. It does not become the official book.

First milestone:

- Ingest one longer clean local dataset with that schema. Do not download it inside the loader.
- Replay with no parameter change: locked stop, target, hold, threshold, and cap multiple. Report both calendars (no blackout, and the handover blackout).
- Compare the overlap with `NVDA_v3_clean_bars.csv` on timestamp, close, and volume.
- Verdict `reproduced_official_book` is allowed only when the sha256 is the bundled v3 file and the 56-trade and 38-trade sums still match. Every other file, including a file whose overlap differs in volume, is `new_sample`. A volume difference is recorded and is not a reason to retune in that same round.
- Suggested report fields: `dataset_name`, `sha256`, `feed`, `symbol`, `sessions`, `first_ts`, `last_ts`, `engine`, `rules_locked`, `blackout`, `trades`, `sum_net_pct`, `overlap_close_mismatches`, `overlap_volume_mismatches`, `verdict`.

A later download, if it is ever needed, is a separate change. It stays env-only, uses the IEX feed, and stays out of this documentation pull request and out of the first local-replay milestone. `legacy/alpaca_validate.py` is the existing pattern: missing key, no request. Do not extend that validator into an order client.

### Acceptance checks

- The bundled v3 file still replays to 56 trades at an engine sum of +0.0340% (displayed about +0.03%) and 38 trades at an engine sum of +0.3690% (displayed about +0.37%). Trade identity (signal time, side, reason, `net_pct`) still matches the bundled trade files.
- A loaded dataset has one sha256, one source, and one feed. A Yahoo row concatenated with an IEX row raises through `assert_snapshot_identity`.
- The rules object echoed in the report equals the locked constants. The diff of `STOP`, `TARGET`, `HOLD_BARS`, `THRESH_FLOOR`, and `CAP_MULTIPLE` is empty.
- The new file's verdict is `new_sample` when its sha256 differs or when overlap volume differs. The pull request that adds the file does not change those constants.
- `load_dataset` performs no network call. A test can prove that by loading a local fixture with sockets disabled, or by inspecting that the function has no HTTP client.
- `pytest` and `python -m engine.report` still pass, and the report still prints the locked baseline rather than the new file's sum.

### What not to do

- Do not pull Yahoo in this slice.
- Do not commit API keys, tokens, or account identifiers.
- Do not change a threshold, stop, target, hold, cap, blackout date, or fill rule in the same pull request as the new file.
- Do not mix Yahoo volume or Yahoo VWAP with Alpaca IEX volume in one frame or one run.
- Do not treat a volume mismatch as a failed test that the strategy must be adjusted to pass.
- Do not invent bars to fill gaps.
- Do not promote the new sample's sum to the official book.

## 10. Anti-overfitting evaluation

### Goal

Make frozen-rule holdout, walk-forward, and a self-written purge and embargo into an official evaluation protocol. The protocol reports. It does not replace the 56-trade or 38-trade baseline.

### Why

`engine.evaluate.chronological_split` already takes the first `TRAIN_SESSIONS` (10) sessions as the period where the rules were fixed and reports the later sessions once. `by_regime` labels a finished session after the fact. Neither function purges a trade whose label crosses the cut, and the ATR and volume SMA roll across session boundaries (momentum is reset when the date changes; ATR and the volume SMA are not). On about 19 sessions, one split can look like confirmation when it is only a description of this window. The protocol has to be written down before the test number is read, and it has to stop when the test side fails.

This is the first engine slice after the docs. It does not need the longer dataset.

### Approach

Add the protocol next to the existing functions in `engine/evaluate.py`. Do not replace `chronological_split` or `by_regime`. Call them.

Precommit record, reviewed before any test metric is treated as a result. If the record is missing, the protocol raises and returns no test sum. Suggested fields:

| Field | Value to lock before reading the test side |
|---|---|
| `protocol_id` | a name, for example `frozen-rules-v1` |
| `rules` | `engine.constants`, no overrides |
| `train_sessions` | `TRAIN_SESSIONS` (10) |
| `embargo_bars` | at least the lookback below |
| `test_sessions` | the sessions that remain after the train block and the embargo, or an explicit count |
| `step_sessions` | the walk-forward step; unused when only one fold fits |
| `min_confirmation` | confirmation stays off for this window |
| `role` | `evaluation protocol, not a PnL baseline` |

Lookback and embargo, derived from the frozen windows, not from a PnL:

- `L = max(ATR_WINDOW, VOL_SMA_WINDOW, MOM_WINDOW) = max(14, 20, 15) = 20` bars. ATR and the volume SMA can see that far across the cut.
- `H = HOLD_BARS = 15` bars. A label lasts at most that many bars.
- Minimum embargo `E = max(L, H) = 20` bars. The record may set a longer embargo, including a whole session, if that longer value is what was written down first. A value below 20 raises. Do not shrink it after seeing the test sum.

Purge, self-written, in the same module. Do not import mlfinlab.

- The split index is the first bar of the first session that `chronological_split` places on the test side.
- The embargo occupies `[split_index - embargo_bars, split_index + embargo_bars)`.
- Drop a train trade whose exit bar falls inside the embargo or on the test side.
- Drop a test trade whose signal bar falls inside the embargo or on the train side, and any test trade whose feature window of `L` bars reaches into the train region.
- Scored test sessions start after the embargo. Train sessions used for the train metric end before the embargo.

Walk-forward uses the same frozen rules, the same embargo, and the same purge. `train_sessions` starts at 10. `test_sessions` and `step_sessions` come from the record. On this snapshot a second fold may not exist. Report the fold count. Do not shorten the train block so that another fold appears.

Each fold's report contains: train dates, test dates, embargo length, trade counts after purge, sum of per-trade nets, and `trade_uncertainty` (count, expectancy, standard deviation, standard error), plus `by_regime` and the long/short split from `describe_performance`. The role string is on every fold.

Confirmation flag: false on the bundled v3 window. A longer dataset does not set the flag to true inside the same pull request that adds the file. Flipping the flag is a separate explicit decision that does not also change the rules.

Stop rule: if the train sum is positive and the test sum is negative, the protocol returns `status: stop` together with the metrics it already computed. It does not offer a parameter grid, a neighbor of the threshold, or a second blackout. The research response is to stop and report. The same stop applies when the only place the rules "work" is this about-19-session window. `status: stop` is a research instruction. It is not a trading instruction.

The official books are computed by the existing legacy replay and are left untouched by this module.

### Acceptance checks

- A test refuses to return a test sum when the precommit record is absent, and when `embargo_bars` is below 20.
- A synthetic series with a train trade whose exit crosses the split is purged. A synthetic test signal whose lookback reaches into the train region is purged.
- On `NVDA_v3_clean_bars.csv` with frozen rules, the protocol runs, prints the session count, and includes the sentence "This window alone is not out-of-sample confirmation." The confirmation flag is false.
- The 56-trade and 38-trade replays are unchanged.
- The report role is `evaluation protocol, not a PnL baseline`. No test asserts a better official sum.
- The module's imports do not include mlfinlab, vectorbt, or a reinforcement-learning package.
- `STOP`, `TARGET`, `HOLD_BARS`, `THRESH_FLOOR`, and `CAP_MULTIPLE` are unchanged in that pull request.

### What not to do

- Do not promote a fold's test sum, or the existing 10-session split, to the official baseline.
- Do not fit the embargo, the train length, or the step after seeing the test number.
- Do not search for a prettier parameter set when the test side is poor.
- Do not claim out-of-sample robustness on the bundled window.
- Do not use information-driven bars or a learned policy to change the rule.
- Do not use the vectorbt prefilter as the holdout target.

## 11. Execution realism

### Goal

Once a clean single-tape volume file exists, add volume-share slippage, keep the 0.03% / 0.05% / 0.10% fee grid, leave the existing stress table as a stress, and leave the circuit breaker off unless a limit was precommitted independently of this sample.

### Why

The stress table moves fills by a predeclared tick or half-spread after entries are chosen. It does not look at volume, and it is not a fitted cost. A volume-share model on Yahoo volume would fit an unreliable tape. Clean volume is the gate. The fee grid already shows that the official 56-trade gross book changes sign between 0.03% and 0.05% per side, and that the corrected 55-trade path is negative at 0.10% per side. Costs stay visible.

### Approach

Gate: the dataset adapter from section 9 has loaded a file whose `tape_of(feed)` is `iex`, with one sha256. Until that file exists, this slice does not land. Yahoo-stamped frames are refused by the new function even if someone passes them.

Add a new function, suggested home `engine/execution.py`, so `engine.stress` keeps a single meaning. Formula, linear in participation, adverse to the position:

- `adverse_dollars = k * (shares / bar_volume) * fill_price` on the entry bar and again on the exit bar.
- Then the same sign convention as `engine.stress.adverse_gross` (`side` is +1 for a long and −1 for a short).
- Then `engine.costs.net_of_commission` at each rate in `COST_GRID`. Trade count does not change with the rate, which is the property `commission_grid` already has.

`k` and `shares` are fields in a precommit record. This document does not choose them. If `k` is missing, the function raises and the caller continues to report `stress_table` only. Do not default `k` from residuals on this sample. Do not estimate `k` by matching the stress table.

Zero, missing, or non-finite `bar_volume` raises. Do not substitute a median volume. That would invent a fill.

The stress table is still produced, still unsorted by PnL, and still labeled `stress diagnostic, not a baseline`. The volume-share table is labeled `precommitted impact, not a baseline`. Neither table replaces the official 56-trade or 38-trade book. Applying volume-share to a diagnostic run keeps that run diagnostic.

Circuit breaker: no change to the defaults in `engine.breaker`. This slice does not choose `daily_loss_limit` or `consecutive_stop_limit`. Enabling a switch still requires a limit that was written down independently of this sample, in a record that states the limit was not chosen by scanning `NVDA_v3_clean_bars.csv` or this 19-day window. If that statement is absent, the loader refuses to enable the switch. Do not fit a limit on 19 days. The workbench slice does not gain breaker controls (section 12).

Borrow stays at 0. A non-zero `borrow_annual` still raises. Net figures from this slice exclude borrow.

### Acceptance checks

- Volume-share slippage raises on `feed=yahoo` and on `snapshot_source=yahoo`.
- It raises on zero or missing volume, and the official replay is not invoked as a fallback fill.
- The three commission rates are still 0.03%, 0.05%, and 0.10% per side, and the trade count is the same at each rate.
- `stress_table` still marks every row `stress diagnostic, not a baseline`.
- `CircuitBreaker()` still has both switches off and both limits unset. Enabling a switch with a limit of `None` still raises.
- The 56-trade and 38-trade books are unchanged when this function is not applied to them. A row that uses volume-share is labeled not official.
- The pull request does not modify `THRESH_FLOOR`, `STOP`, `TARGET`, `HOLD_BARS`, or the blackout sets.

### What not to do

- Do not fit `k`, the tick schedule, or the spread schedule on this sample.
- Do not promote the prettiest stress tier, or the volume-share sum, to an official edge.
- Do not run this slice on Yahoo volume.
- Do not turn the breaker on with a limit taken from the 19-day window.
- Do not invent a borrow rate so the net "includes financing."
- Do not mix tapes inside the impact calculation.

## 12. Workbench completeness

### Goal

From `web/` only, export a reproducible report of one run, optionally compare the frozen official book with one educational rerun, and fix the recorded maintenance residuals. Leave the engine untouched. Leave the circuit breaker unwired.

### Why

`export_csv` in `web/server/service.py` already writes the trade `DataFrame` returned by `engine.backtest.run` or `engine.legacy.run_close_stops`. Official names use the prefix `OFFICIAL-` only for the locked close-stop path. Everything else uses `NOT-OFFICIAL-`. The engine has no export function. A third party still cannot see the run config and the summary beside the trades without re-running. The narrow layout still hides a trade row behind horizontal scrolling around 500px. The lockfile residual is still open. None of that is a reason to hide a constraint or to mark a diagnostic as official.

### Approach

Adapter and Vue only. No edits under `engine/`.

Reproducible report. Keep the existing CSV export. Add a download that contains all three of config, trades, and summary:

- JSON: `official` boolean, `role`, `engine` (`engine.legacy.run_close_stops` or `engine.backtest.run`), `book`, `blackout`, `rules` (stop, target, hold, threshold, cap_multiple, cap_mode), `enforce_warmup`, `cost_per_side` as the three-rate grid, `borrow_annual` (0), `snapshot_sha256`, `snapshot_source`, `snapshot_timestamp`, `feed`, trade count, summary, and the trades.
- CSV of the trades, with the current filename rule (`OFFICIAL-` only when `_legacy_is_official` is true).
- One-row CSV of the summary, including the official flag, the trade count, the published percent sum, the source column (`net_pct` for the legacy book, `net_stop` or `net_close` for the corrected book), and the snapshot sha256.

Units in that summary: the official `net_pct` sum is already in percent points (+0.0340% is about `0.034`, displayed +0.03%). The corrected `net_stop` / `net_close` sums are fractions and are published as percents (+3.1828% is `100 × sum`). The JSON names the source column so a reader does not rescale twice.

`official: true` only for the locked legacy books in section 3. An expanding cap, a corrected-engine run, and a one-field educational rerun have `official: false` and a `NOT-OFFICIAL-` filename, even if the trade count is 56. The corrected fee grid, when the rules are untouched, stays the diagnostic 55-trade result: about +3.1828% / +0.9828% / −4.5172%, close-fill about +3.1217%.

Optional run history. Keep two slots on the client: the frozen official payload, and at most one educational rerun. Show them side by side. The rerun carries the not-official label. If the rerun changed no field, show one official book rather than a fake comparison. Do not sort by PnL. Do not persist orders. One rerun may change only one of stop, target, hold, threshold, or `cap_mode`. The server guard that rejects a multi-field change stays. `cap_multiple` stays at 5. Breaker keys stay in `REJECTED_KEYS`.

Maintenance, still `web/` only:

- Prove `web/package-lock.json` against `web/package.json` and record the git SHA that the lock matches. If the lockfile diff is large, put it in its own web-only commit inside the workbench slice. This documentation pull request does not touch the lockfile. Until that commit, the residual in section 6 remains.
- Around a 500px viewport, present each trade as a stacked record (a definition list or one card per trade) that includes every column: side, times, prices, reason, net, and the official or not-official label. Removing `white-space: nowrap` without a stacked fallback is not enough if columns then collapse into an unreadable line. A horizontal scroll may remain as a secondary path. It must not be the only way to read the row.
- Stack the rule inputs in one column at that width. Stop, target, hold, threshold, and cap mode each keep their label. The not-official banner, the one-change rule, the cost grid, the borrow-excluded note, and the bottom disclaimer stay on the page.

The trading route stays the shell it is now. This slice does not connect it to a broker.

The Chinese README SVG font residual is not part of this slice. A font that has not been checked on a real Windows machine is not a strategy bug. A later docs change may add a fallback only after that check fails.

### Acceptance checks

- A downloaded JSON for the locked no-blackout legacy run contains the config, 56 trades, and a summary whose published sum is +0.0340% (about +0.03%). The handover download is 38 trades at +0.3690% (about +0.37%).
- A corrected or expanding download is named and flagged not official, and its untouched fee grid still matches the diagnostic figures in section 4.
- A request that includes `breaker`, `circuit_breaker`, `daily_loss_limit`, or `borrow_annual` other than the rejected path is refused. The UI has no breaker inputs.
- The trading-route confirmation still does not send an order and still does not ask for a key.
- At about 500px, a trade's side, prices, net, and official flag are visible in the stacked record, and the constraint text in the previous paragraph is still on the page.
- The workbench pull request's diff does not touch `engine/`, `tests/`, the CSV data, or the Python strategy scripts. A lockfile commit, if included, touches only `web/`.

### What not to do

- Do not hide the not-official label, the cost grid, or the one-change rule to make the page quieter.
- Do not wire breaker thresholds into the UI in this slice.
- Do not add a sweep, a heat map of parameters, or a second free field on one rerun.
- Do not mark an expanding or corrected row as the official account.
- Do not place an order or add a key field.
- Do not edit the engine to make the export "easier." The adapter writes the frame the engine already returns.

## 13. Paper trading

### Goal

Send orders, read positions, and cancel orders on Alpaca Paper, using signals from the engine's causal path. Reconcile the intended fill with the actual fill. Log the difference. Keep keys in the environment.

### Why

The trading route is a shell. A second copy of the strategy in a broker script would drift from the backtest. Paper is also the first time a signal can meet a real order, so it waits until the evaluation protocol in section 10 is already in the tree. It is a separate pull request from any engine-check pull request. Paper does not exist to retune the 19-day sample.

### Approach

New module, suggested package `paper/`, which imports `engine` and does not modify it. Do not add order endpoints to `legacy/alpaca_validate.py`. That file remains a data validator.

Signals:

- Call the causal engine path, `engine.backtest`, with locked `RuleParams` (the corrected-engine defaults: expanding cap, frozen stop, target, hold, threshold). Entry remains the next bar's open. Features come from bars that have already closed.
- Do not reimplement momentum, the ATR floor, the VWAP side, the volume filter, the stop, the target, or the hold inside the broker module. Import them.
- Do not send `engine.legacy` same-session-cap signals to the broker. That cap uses later bars in the session, so it is not a point-in-time order. Using the causal path for paper does not promote the corrected-engine sum (about +3.1828% at 0.03% per side, or the rest of that grid) to the official book. The log line says `not official`.
- The log records which engine function was called and the locked parameter values.

Broker:

- Alpaca Paper only. Trading host `https://paper-api.alpaca.markets`. Data host `https://data.alpaca.markets` with `feed=iex`, matching `legacy/alpaca_validate.py`. A live host is rejected in this slice, including a host passed as a parameter.
- Read `APCA_API_KEY_ID` and `APCA_API_SECRET_KEY` from the environment at process start. If either is missing, exit before any HTTP request. Never accept a key in a request body, a Vue field, a query string, or a log line.
- Operations: submit an order for a new causal signal, list positions, cancel an open order.
- The current shell's confirm button stays a non-order until this slice replaces that path on purpose. When the UI is connected, it still has a confirmation step, it still has no key field, and a missing environment variable still means no request.

Reconciliation, one row per order: signal timestamp, side, intended entry (next open, as the engine defines it), order id, actual fill price, actual quantity, status, feed, and the dataset sha256 of the bars that produced the signal. A difference is a log record. It is not, in this pull request, a change to `engine.fills`.

Logs are local and uncommitted. A test fixture with a fake key asserts that the key string does not appear in the log. Do not log account secrets. Prefer the order id as the handle.

Market data used for the signal is one tape. Mixing Yahoo into the paper IEX session raises through the same snapshot identity check.

### Acceptance checks

- With either environment variable unset, the process exits and no HTTP client is called.
- A repository search of the pull request finds no key material.
- A submitted paper order's side and quantity match the engine signal, and the log names `engine.backtest` plus the locked parameters and the words `not official`.
- Positions and cancels round-trip against the paper API, or against a fake paper server in the test.
- Every completed order has a reconciliation row with intended price and actual price.
- The live trading host is rejected.
- The official 56-trade and 38-trade books and the engine-check tests are unchanged. The pull request does not edit `engine/` rule constants.

### What not to do

- Do not put keys in the repo, the UI, the logs, or chat.
- Do not start live trading in this slice.
- Do not retune stops, thresholds, or caps from paper fills.
- Do not add a second strategy implementation beside the engine.
- Do not treat a paper profit as a new official backtest.
- Do not mix Yahoo volume into the paper session.

## 14. Live trading and risk operations

### Goal

After paper trading works, support the same operations on a live account, with an extra confirmation before any live order, position limits, a kill-switch, logs, reconciliation, and stored market and fill data.

### Why

The shell checkbox was built to demonstrate that confirmation does not send an order. Reusing it as the live gate would skip the extra confirmation this project requires. Risk limits that are fit on 19 Yahoo days would be the parameter search this plan refuses, moved one step closer to a real account.

### Approach

Separate from the paper default. The order function refuses the live host unless every gate below has passed in this process.

Extra confirmation:

- The paper checkbox, the current shell's confirm button, and a single click are not sufficient.
- The operator types the symbol. The request also carries an explicit live flag. The server checks that the typed symbol matches the order and that the flag is the live flag.
- The confirmation is bound to symbol, side, quantity, and a timestamp. It is logged. It is not an API key, and the key is still read only from the environment.
- Until this path exists, the Vue shell continues to show that the order was not sent.

Position limits: a precommitted record with `max_shares` and `max_notional`, both present, both chosen before the session, neither derived from a backtest sum on the bundled window. An order that would breach either limit is refused. A missing record fails closed: live orders are refused. This document does not contain those two numbers.

Kill-switch:

- A manual halt cancels open orders and sets a latch. While the latch is set, no new entry is submitted. The latch is cleared only by an explicit operator action that is itself logged.
- The automatic daily-loss and consecutive-stop switches stay off unless their limits were precommitted independently of this sample, under the same rule as section 11. This document does not supply the limits. A missing automatic limit does not get a default from the 19-day window. The manual halt is available regardless.

Logs and reconciliation match section 13, with the live flag and the confirmation timestamp added. Each signal stores the bar that was used (timestamp, open, high, low, close, volume, feed, snapshot id). One feed per session. A mixed Yahoo and IEX frame raises.

Live keys, if they are a different pair from the paper keys, are still only the two environment variables. They are never written into the repo, the UI, or the log.

The official backtest books are not redefined by live fills.

### Acceptance checks

- The paper confirmation path cannot call the live submit function. A test that posts the shell's payload to the live function is rejected.
- A live order without the typed symbol and the live flag is rejected, and no order request is sent.
- A breach of `max_shares` or `max_notional` is refused. A missing limit record is refused.
- The manual halt cancels open orders and blocks a following entry. With both breaker limits unset, the automatic switch does not invent a number and does not turn on.
- Reconciliation and the signal bar are stored for each live order. The log fixture contains no key.
- Engine constants and the official 56-trade and 38-trade books are unchanged.

### What not to do

- Do not place a live order from the current shell checkbox.
- Do not fit position limits, daily-loss limits, or consecutive-stop limits on the bundled window.
- Do not promise that a backtest sum will occur live.
- Do not mix tapes.
- Do not store a key.

## 15. Out of scope

The following are refused. A pull request that does them does not implement this plan.

- In-sample hyperopt, or any large parameter sweep, on the about-19-day Yahoo sample.
- Changing the data source and the strategy in one pull request.
- Promoting the expanding-median diagnostic (about +2.25%), the corrected-engine result (about +3.18%, which is the +3.1828% figure at 0.03% per side), or the vectorbt prefilter (about +3.91%) to the official book.
- Inventing an AAOI borrow rate.
- Inventing bars so the replay matches the AAOI v2 file (−5.90% / −5.901%).
- FinRL, or any small-sample reinforcement-learning rule change.
- Information-driven bars.
- Putting secrets in the repo, the UI, the logs, or chat.
- Importing mlfinlab.
- Wiring circuit-breaker thresholds in the workbench slice.
- Treating the current shell confirmation as a live order.

> This document discusses probability and risk only. It is not trade advice, it does not promise returns, and it does not place orders.
