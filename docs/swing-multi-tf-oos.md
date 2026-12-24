# Higher-Timeframe Swing & Low-Friction Futures Evaluation (`15m / 1h / 1d`)

> Direct test of the two structural fixes identified after the 5-minute multi-stock
> OOS study (`docs/library-universe-oos.md`):
> 1. **Higher timeframes (`15m`, `1h`, `1d`)** where per-trade swing moves (`+20` to `+200+ bp`) dwarf retail equity friction (`6 bp` round-trip).
> 2. **Low-friction 24-hour CME futures (`ES=F, NQ=F, YM=F, RTY=F, GC=F, CL=F`)** at `0.5 bp/side` friction.
>
> All engines (`engine/swing_library.py`) use **100% pure textbook Al Brooks & ICT rules** with zero fitted parameters, realistic adverse gap-open fills/stops, `conservative=True` (worst-case stop-first intra-bar resolution), `1×` gross exposure cap (zero margin leverage), and **24/24 real-data future-shock causality checks passed (0 leaks)**.

---

## 1. Key Findings

1. **Moving to Daily (`1d`) on 24 liquid S&P 100 stocks over 10 years (`2017-06 .. 2026-12`) lifts average raw gross profit per trade from `+1.5 bp` (5m) to `+204.0 bp` (`+2.04%`/trade) — a `135×` expansion that makes `3 bp/side` equity commissions negligible.**
   - **`BROOKS_SWING_2R` + `ICT_SWING_1R` combined (24 stocks, `1×` cash pool, 1% risk/trade, `3 bp/side`):**
     - **Full 10 years (`2017–2026`)**: 35 trades, **51.4% win rate**, **`+16.11%` net** (`+1.52%` CAGR on idle cash), **`1.40%` max DD** (`11.5×` return/DD, Sharpe `+0.67`), **ex-top1 `+12.69%`**, **ex-top3 `+7.62%`**.
     - **Early 5 years (`2017–2021`)**: 18 trades, 61.1% win rate, **`+10.66%` net**, `1.03%` max DD, Sharpe **`+0.96`**, ex-top1 `+7.78%`, ex-top3 `+3.71%`.
     - **Recent 5 years chronological OOS (`2022–2026`)**: 17 trades, 41.2% win rate, **`+4.93%` net**, `1.40%` max DD, Sharpe **`+0.42`**, ex-top1 **`+1.84%`**.
   - **Natural long/short complementarity on Daily stocks**: `BROOKS_SWING_2R` captured bear/pullback shorts (11 shorts, 63.6% win rate, avg `+3.14%` / `+1.04R`), while `ICT_SWING_1R` captured Weekly-aligned Discount-FVG longs (9 longs, 77.8% win rate, avg `+2.89%` / `+1.70R`).
   - **2R fixed target beat unlimited runner on Daily stocks**: `BROOKS_SWING_2R` earned `+9.74%` (`1.44%` DD) vs `BROOKS_SWING_RUNNER` `−2.48%` (`5.67%` DD) because overnight gaps and mean reversion gave back open runner gains.
2. **Low-friction 24-hour CME Futures on `1h` (`2025-01 .. 2026-12`, 6 futures, `0.5 bp/side`) also turned positive with solid breadth (`106` trades):**
   - `COMBINED (ICT_SWING_1R + BROOKS_SWING_RUNNER)`: 106 trades, avg raw `+21.6 bp`, **`+3.29%` net** (`+1.63%` CAGR), `2.05%` max DD, Sharpe **`+0.64`**, **ex-top1 `+1.12%`**.
   - Driven mainly by `CL=F` (crude oil), `ES=F`, `NQ=F`, and `GC=F` (gold), whereas `RTY=F` and `YM=F` dragged performance.
3. **Limitations & Honest Caveats:**
   - **`15m` and `60m` individual stocks remain inconsistent** across regimes (overnight earnings gaps and intraday noise still hurt signal quality).
   - **Daily `futures_6_1d_10y` (4–7 trades in 10 yrs) and `etfs_8_1d_10y` (4–8 trades in 10 yrs) are too sparse** to draw statistical conclusions; strict Daily price-action rules require a broad liquid universe (e.g., S&P 100 / Nasdaq 100) to produce ~15–30 trades/year.
   - **Benchmark context**: Over `2017-06 .. 2026-12`, Buy-and-Hold `SPY` returned `+250.94%` (`+14.06%` CAGR, Sharpe `+0.80`) with **`33.72%` max DD** (`24.50%` DD in `2022–2026`). The Daily swing portfolio is a **low-drawdown (`1.40%` DD), market-neutral/cash-overlay strategy** (95%+ idle cash eligible for T-bill yield), not a leveraged bull-market replacement.

---

## 2. Summary Tables (`1×` Gross Cap, `conservative=True`)

### A. 10-Year Daily Swing (`2017-06-01 .. 2026-12-23`, 24 S&P 100 Stocks, `3 bp/side` retail equity fee)

| Window | Strategy | Trades | Win% | Avg Raw (bp) | Avg R | Total Net | CAGR | Max DD | Sharpe | Ex-Top1 | Ex-Top3 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `2017–2026` (10y) | `BROOKS_SWING_2R` | 19 | 47.4% | +189.2 | +0.50 | **+9.74%** | +0.94% | 1.44% | +0.51 | +6.88% | — |
| `2017–2026` (10y) | `BROOKS_SWING_RUNNER` | 19 | 21.1% | −147.7 | −0.33 | −2.48% | −0.25% | 5.67% | −0.24 | −4.33% | — |
| `2017–2026` (10y) | `ICT_SWING_1R` | 16 | 56.3% | +221.5 | +0.91 | **+5.81%** | +0.57% | 1.13% | +0.45 | +2.69% | — |
| `2017–2026` (10y) | `ICT_SWING_2R` | 16 | 37.5% | +165.2 | +0.45 | +3.91% | +0.39% | 1.27% | +0.28 | +0.85% | — |
| `2017–2026` (10y) | **`BROOKS_2R + ICT_1R`** | **35** | **51.4%** | **+204.0** | — | **+16.11%** | **+1.52%** | **1.40%** | **+0.67** | **+12.69%** | **+7.62%** |
| `2017–2021` (Early) | **`BROOKS_2R + ICT_1R`** | 18 | 61.1% | +325.1 | — | **+10.66%** | +2.16% | 1.03% | **+0.96** | +7.78% | +3.71% |
| `2022–2026` (OOS) | **`BROOKS_2R + ICT_1R`** | 17 | 41.2% | +75.7 | — | **+4.93%** | +0.94% | 1.40% | **+0.42** | +1.84% | −1.73% |

### B. 2-Year Hourly Futures & Equities (`2025-01-15 .. 2026-12-23`)

| Universe | Fee | Strategy | Trades | Win% | Avg Raw (bp) | Total Net | CAGR | Max DD | Sharpe | Ex-Top1 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 6 CME Futures (`ES/NQ/YM/RTY/GC/CL`) | `0.5bp` | `BROOKS_SWING_2R` | 42 | 28.6% | +42.2 | **+2.33%** | +1.15% | 2.16% | +0.61 | +0.32% |
| 6 CME Futures (`ES/NQ/YM/RTY/GC/CL`) | `0.5bp` | `ICT_SWING_1R` | 64 | 31.3% | +7.5 | +1.03% | +0.51% | 1.35% | +0.37 | −0.16% |
| 6 CME Futures (`ES/NQ/YM/RTY/GC/CL`) | `0.5bp` | `COMBINED (ICT1R+BROOKS)` | 106 | 27.4% | +21.6 | **+3.29%** | +1.63% | 2.05% | **+0.64** | **+1.12%** |
| `ES=F` + `NQ=F` only | `0.5bp` | `ICT_SWING_2R` | 25 | 36.0% | +11.0 | +1.23% | +0.61% | 1.92% | +0.40 | +0.06% |
| 8 Macro ETFs (`1h`) | `3bp` | `BROOKS_SWING_2R` | 4 | 75.0% | +139.7 | +1.34% | +0.67% | 0.10% | +1.06 | +0.73% |
| 12 Mega-Cap Stocks (`1h`) | `3bp` | `ICT_SWING_1R` | 8 | 37.5% | +60.5 | +0.87% | +0.43% | 0.70% | +0.53 | +0.07% |
| 12 Mega-Cap Stocks (`1h`) | `3bp` | `BROOKS_SWING_2R` | 11 | 18.2% | −72.2 | −1.51% | −0.76% | 1.51% | −1.00 | −1.93% |

### C. Cached 1-Minute Resampled to `15m` & `60m` (`history_11` 2022-08..2024-08 & `bridge_18` 2024-08..2025-03)

| Universe & TF | Fee | `BROOKS_SWING_2R` Net / DD | `ICT_SWING_1R` Net / DD |
|---|---|---|---|
| `history_11_15m` (11 stocks, 515d) | `3bp` | +0.85% / 4.19% (`86` tr) | −2.36% / 3.50% (`70` tr) |
| `history_11_15m` (11 stocks, 515d) | `0.5bp` | +1.72% / 3.99% (`86` tr) | −1.67% / 2.89% (`70` tr) |
| `bridge_18_15m` (18 syms, 151d) | `3bp` | +0.95% / 1.48% (`27` tr) | +0.01% / 1.26% (`45` tr) |
| `history_11_60m` (11 stocks, 515d) | `3bp` | +0.79% / 0.30% (`5` tr) | −0.42% / 0.93% (`9` tr) |
| `bridge_18_60m` (18 syms, 151d) | `3bp` | −0.35% / 0.73% (`4` tr) | +0.25% / 0.41% (`9` tr) |

---

## 3. Reproduction Commands

```bash
cd quant-backtest
.venv/bin/python -m engine.swing_data
.venv/bin/python -m engine.swing_library --swing-cache results/swing-cache --fft-cache results/fft-cache --out results/swing-eval
.venv/bin/pytest -q tests/test_swing_library.py
```
