# Multi-Symbol Cross-Stock OOS Evaluation & Forward Tracking Protocol

> **Zero-parameter-fishing stress test** of the frozen strict-library engines
> (`engine/ict_2022_library.py` and `engine/brooks_library.py`) across 4 cached
> multi-symbol US equity/ETF datasets (`results/fft-cache/`), plus dynamic
> capital-pool / leverage / fee sensitivity analysis and an independent
> cryptographic forward freeze (`docs/library-results/library_freeze.json`).

## 1. Executive Conclusion

1. **Both strict-library engines have a real but razor-thin raw gross edge on general US equities (`+0.9` to `+3.2 bp` per trade), which is smaller than conservative retail equity friction (`6 bp` round-trip at `0.03%/side`).**
2. **Expanding from the 3 research tech stocks (`NVDA, AAPL, GOOGL`) to 37–50 unseen stocks across 2022–2026 shows that the earlier `+0.48% / +0.52%` 3-stock results benefited heavily from high-beta AI/mega-cap regime tailwinds and small-sample variance (`n = 35–36`).**
3. **Adding leverage (`2×`) or dynamic slot concentration at `0.03%/side` friction amplifies losses instead of creating alpha** (`UNSEEN_OOS_ONLY` combined: `−3.99%` at `1×/3-slot` → `−5.06%` at `2×/5-slot`, max DD `6.78%` → `8.35%`). Even at institutional/futures-tier friction (`0.5 bp/side`), unseen OOS combined CAGR is only `+0.13%/yr` (Sharpe `0.07`, `ex_top1 −0.71%`).
4. **One structural property held up cleanly out-of-sample**: across **381 trades** (`187` `ICT_LIB_1R` + `194` `BROOKS_RUNNER`) spanning 50+ tickers and 4 regimes, the two strategies overlapped on the same stock & same day only **2 times (`0.5%`)**. They genuinely detect orthogonal intraday price-action events.
5. **Actionable takeaway**: Do **not** deploy leverage or blindly expand these 5-minute textbook rules to broad US stocks under equity commissions. Keep both engines frozen under `docs/library-results/library_freeze.json` and accumulate pure forward OOS data via `paper/library_forward.py` alongside frozen `V15` (and if pursuing higher Sharpe later, focus on **lower-friction instruments like micro-futures / high-beta trend regime selection** rather than leverage).

---

## 2. Datasets Audited (`results/fft-cache/`)

All runs use exact 390-minute regular NYSE sessions (`valid_days`) with an automatic overnight split-jump reset guard (`cur_open / prev_close < 0.55` or `> 1.80`):

| Universe | Period | Sessions | Symbols (`≥90%` complete) | Unseen OOS Symbols (excl. NVDA/AAPL/GOOGL) | Market Regime |
|---|---|---:|---:|---:|---|
| `2022h1_39` | `2022-01-03 .. 2022-07-29` | 144 | 39 (7 ETFs + 32 stocks) | 37 | 2022 bear market |
| `history_11` | `2022-08-02 .. 2024-08-19` | 515 | 11 independent Nasdaq mega-caps (`GOOG` dropped) | 8 (`AMZN, CMCSA, GILD, META, MSFT, PEP, QCOM, TSLA`) | Bear bottom + AI bull |
| `bridge_18` | `2024-08-20 .. 2025-03-27` | 151 | 18 (4 ETFs + 14 stocks) | 15 | Late-2024 rally + early-2025 selloff |
| `validation_top9` *(diagnostic, sparse IEX)* | `2025-03-28 .. 2026-09-28` | 377 | 9 highest-coverage stocks (113–347 valid days each; `NFLX` 10:1 split `2025-11-17` guarded) | 6 | 2025–2026 regime |

---

## 3. Cross-Stock OOS Static Equal-Weight (`1/N`) Results (`0.03%/side`)

| Universe | Subset | Strategy | Syms | Trades | Win Rate | Gross | Net (`3bp`) | 1-Tick | Max DD | Ex-Top1 | Sharpe |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `2022h1_39` | `unseen_oos` | `ICT_LIB_1R` | 37 | 56 | 33.9% | −0.02% | −0.10% | −0.14% | 0.14% | −0.14% | −1.50 |
| `2022h1_39` | `unseen_oos` | `BROOKS_RUNNER` | 37 | 69 | 26.1% | +0.04% | −0.05% | −0.11% | 0.25% | −0.14% | −0.43 |
| `2022h1_39` | `unseen_oos` | `BLEND_50_50` | 37 | 125 | 29.6% | +0.01% | −0.08% | −0.13% | 0.16% | −0.12% | −0.99 |
| `history_11` | `unseen_oos` | `ICT_LIB_1R` | 8 | 57 | 40.4% | +0.36% | −0.06% | −0.18% | 0.25% | −0.21% | −0.12 |
| `history_11` | `unseen_oos` | `BROOKS_RUNNER` | 8 | 49 | 36.7% | **+0.71%** | **+0.37%** | **+0.26%** | 0.32% | **+0.08%** | **+0.49** |
| `history_11` | `unseen_oos` | `BLEND_50_50` | 8 | 106 | 38.7% | **+0.54%** | **+0.16%** | **+0.04%** | 0.26% | **+0.01%** | **+0.35** |
| `bridge_18` | `unseen_oos` | `ICT_LIB_1R` | 15 | 18 | 33.3% | −0.05% | −0.12% | −0.13% | 0.17% | −0.15% | −1.79 |
| `bridge_18` | `unseen_oos` | `BROOKS_RUNNER` | 15 | 23 | 17.4% | −0.12% | −0.19% | −0.23% | 0.30% | −0.28% | −1.61 |
| `bridge_18` | `unseen_oos` | `BLEND_50_50` | 15 | 41 | 24.4% | −0.08% | −0.15% | −0.18% | 0.21% | −0.20% | −2.24 |
| `validation_top9` | `unseen_oos` | `ICT_LIB_1R` | 6 | 14 | 42.9% | −0.08% | −0.21% | −0.23% | 0.28% | −0.28% | −0.92 |
| `validation_top9` | `unseen_oos` | `BROOKS_RUNNER` | 6 | 11 | 18.2% | −0.35% | −0.45% | −0.47% | 0.45% | −0.50% | −1.92 |
| `validation_top9` | `unseen_oos` | `BLEND_50_50` | 6 | 25 | 32.0% | −0.21% | −0.33% | −0.35% | 0.33% | −0.37% | −2.16 |

### Aggregate Gross vs Fee Decomposition (Strict 3 Panels, `2022-01..2025-03`, 810 sessions)

| Scope | Strategy | Trades | Gross Win% | Net Win% | Gross Sum | Fee Drag (`3bp/side`) | Net Sum | Mean Raw Gross (bp) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `ORIG_3` (`NVDA/AAPL/GOOGL`) | `ICT_LIB_1R` | 30 | 53.3% | 53.3% | +2.42% | 1.66% | **+0.76%** | +3.02 bp |
| `ORIG_3` (`NVDA/AAPL/GOOGL`) | `BROOKS_RUNNER` | 32 | 34.4% | 34.4% | +3.93% | 1.71% | **+2.22%** | +13.38 bp |
| `UNSEEN_OOS_ONLY` | `ICT_LIB_1R` | 131 | 40.5% | 36.6% | +1.44% | 7.43% | −6.00% | +1.58 bp |
| `UNSEEN_OOS_ONLY` | `ICT_LIB_2R` | 147 | 32.7% | 29.3% | +1.96% | 8.37% | −6.42% | +1.12 bp |
| `UNSEEN_OOS_ONLY` | `BROOKS_RUNNER` | 141 | 29.8% | 28.4% | +5.56% | 7.54% | −1.98% | +0.90 bp |

---

## 4. Dynamic Capital Pool, Leverage & Fee Sensitivity (`2022-01..2025-03`, 810 sessions = 3.21 yrs)

Strictly causal chronological slot replay (`engine/universe_eval.py:simulate_pooled_portfolio`, releasing slots at `exit_time`):

| Scope | Strategy | Config | Taken | Win% | Total Net | CAGR | Max DD | Sharpe | Ex-Top1 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| `all_symbols` | `COMBINED (ICT1R+BROOKS)` | `1× gross, 3 slots, 0.5% risk, 3bp` | 333 | 34.5% | −3.53% | −1.11% | 7.46% | −0.48 | −4.69% |
| `all_symbols` | `COMBINED (ICT1R+BROOKS)` | `2× gross, 5 slots, 1.0% risk, 3bp` | 334 | 34.4% | −4.52% | −1.43% | 9.15% | −0.50 | −5.89% |
| `all_symbols` | `COMBINED (ICT1R+BROOKS)` | `1× gross, 3 slots, 0.5% risk, 0.5bp` | 333 | 36.6% | **+1.96%** | **+0.61%** | 5.63% | +0.27 | +0.72% |
| `unseen_oos_only` | `COMBINED (ICT1R+BROOKS)` | `1× gross, 3 slots, 0.5% risk, 3bp` | 271 | 32.5% | −3.99% | −1.26% | 6.78% | −0.59 | −5.07% |
| `unseen_oos_only` | `COMBINED (ICT1R+BROOKS)` | `2× gross, 5 slots, 1.0% risk, 3bp` | 272 | 32.4% | −5.06% | −1.60% | 8.35% | −0.61 | −6.34% |
| `unseen_oos_only` | `COMBINED (ICT1R+BROOKS)` | `1× gross, 3 slots, 0.5% risk, 0.5bp` | 271 | 35.1% | **+0.43%** | **+0.13%** | 4.92% | +0.07 | −0.71% |

---

## 5. Independent Freeze Lock & Forward OOS Tracking

- Freeze manifest: `docs/library-results/library_freeze.json` (`sha256=98fde8139a2bcbae82af1e63e211b958e8232740ab72e0464a505297c583ab76`), locking `engine/ict_2022_library.py`, `engine/brooks_library.py`, and shared cost/pattern modules without touching `v15_freeze.json`.
- Forward runner: `paper/library_forward.py` warms up cross-session state causally on the pinned 14-session `recent` window (`2026-11-30..2026-12-17`) and replays unseen sessions strictly after `2026-12-17` into `results/library-forward/yahoo/`.
- Initial 4 unseen forward sessions (`2026-12-18`, `2026-12-21`, `2026-12-22`, `2026-12-23` on `NVDA, AAPL, GOOGL`): `ICT_LIB_1R`, `ICT_LIB_2R`, `BROOKS_RUNNER`, `BLEND_50_50`, and frozen `V15` all triggered **0 trades** (`0.00%` net, `0.00%` DD).

### Reproduction Commands

```bash
cd quant-backtest
.venv/bin/python -m engine.universe_eval --cache results/fft-cache --out results/universe-eval
.venv/bin/python -m paper.library_forward freeze-check
.venv/bin/python -m paper.library_forward forward
.venv/bin/python -m paper.fangfangtu_v15 freeze-check
```
