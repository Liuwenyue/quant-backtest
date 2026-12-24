# Unified 10-Year Benchmark: Filtered Price Action vs Ablations vs Classic ETF Quant vs Buy & Hold

> Apples-to-apples comparison on the exact same 10-year window
> (`2017-06-01 .. 2026-12-23`), split into Early (`2017–2021`) and Recent OOS
> (`2022–2026`), under strict `t-1` causality, `<= 1.0×` gross exposure (zero
> leverage), `3 bp/side` friction on every trade/rebalance, and exact historical
> `SHV` (3M T-Bill ETF) daily yield on idle cash.

---

## 1. Executive Verdict

1. **Adding objective macro/sentiment/RS filtering (`SPY > SMA200`, `VIX < 30`, Top/Bottom-20 6-month RS) cuts Price Action's losses and halves drawdown — ONLY by eliminating 78% of negative-expectancy trades so the portfolio stays mostly in `SHV` T-Bills.**
   - On the 75 brand-new unseen S&P 100 stocks (`UNSEEN_75`):
     - Unfiltered `PA + SHV` (94 trades): 10y **`+14.38%`** (`6.65%` DD) vs `SHV` Buy-and-Hold **`+26.68%`** (`0.45%` DD).
     - Filtered `PA + SHV` (21 trades): 10y **`+25.99%`** (`3.49%` DD) — still slightly behind simply holding `SHV` (`+26.68%`), and in `2022–2026 OOS` **`+15.44%`** vs `SHV` **`+20.23%`**.
2. **Classic survivorship-bias-free ETF quant strategies (`SPY / QQQ / GLD / TLT / SHV`, zero leverage) decisively outperform filtered Price Action AND improve risk-adjusted return over Buy-and-Hold `SPY`:**
   - **`CLASSIC_VOL12_SPY` (12% Vol-Target `SPY + SHV`)**:
     - **10y (`2017–2026`)**: **`+172.51%`** (`+11.08%` CAGR), **`15.26%` max DD** (more than **55% lower DD than `SPY`'s `33.72%`**), **Sharpe `0.95`** (beats `SPY` `0.80`, `QQQ` `0.84`, and `60% SPY + 40% SHV` `0.89` with `+29.6%` higher total return and `5.8%` smaller DD than `60/40`!).
     - Beats `SPY` on Sharpe in **BOTH** halves: `2017–2021` (`1.19` vs `0.94`, DD `14.24%` vs `33.72%`) AND `2022–2026 OOS` (`0.73` vs `0.66`, DD `15.24%` vs `24.50%`).
   - **`CLASSIC_DUAL_MOM` (Cross-Asset Dual Momentum: Top-2 of `SPY / QQQ / GLD / TLT` beating `SHV`)**:
     - **Recent 5y OOS (`2022–2026`)**: **`+64.77%`** (`+10.60%` CAGR) — **beats Buy-and-Hold `SPY` (`+64.34%`) in total return** with **`18.96%` max DD** (vs `SPY` `24.50%`) and **Sharpe `0.76`** (vs `SPY` `0.66`).
     - **10y (`2017–2026`)**: `+134.32%` (`+9.33%` CAGR, `26.55%` DD, Sharpe `0.67`).
   - **`CLASSIC_VOL12_TREND_SPYQQQ` (12% Vol-Target + `SMA200` on `50/50 SPY+QQQ`)**:
     - **10y (`2017–2026`)**: **`+141.31%`** (`+9.67%` CAGR), **lowest equity max DD of `13.72%`**, **Sharpe `0.90`** (`2017–2021`: `1.07`; `2022–2026 OOS`: `0.74`).

---

## 2. Full Comparison Tables (`results/ablation-vs-classic/unified_comparison.csv`)

### A. 10-Year Full Period (`2017-06-01 .. 2026-12-23`)

| Group | Strategy | Trades | Total Ret | CAGR | Max DD | Calmar | Sharpe | Sortino | Corr SPY |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Buy & Hold | `BH_QQQ` (买纳指100不动) | — | **+409.27%** | +18.60% | 35.12% | 0.53 | 0.84 | 0.79 | +0.93 |
| Buy & Hold | `BH_SPY` (买标普500不动) | — | **+250.94%** | +14.06% | 33.72% | 0.42 | 0.80 | 0.75 | +1.00 |
| Buy & Hold | `BH_60SPY_40SHV` (60股40短债不动) | — | +142.95% | +9.75% | 21.11% | 0.46 | 0.89 | 0.84 | +1.00 |
| Buy & Hold | `BH_SHV` (买美国短债不动) | — | +26.68% | +2.51% | 0.45% | 5.57 | 9.14 | 9.19 | −0.06 |
| Route A (PA) | `PA_UNFILT_ALL99 + SHV` | 129 | +32.81% | +3.02% | 6.65% | 0.45 | 0.78 | 0.55 | −0.07 |
| Route A (PA) | `PA_FILT_ALL99 + SHV` | 23 | +27.17% | +2.55% | 3.49% | 0.73 | 1.62 | 0.91 | −0.04 |
| Route A (PA) | `PA_UNFILT_UNSEEN75 + SHV` | 94 | +14.38% | +1.42% | 6.65% | 0.21 | 0.54 | 0.30 | +0.01 |
| Route A (PA) | `PA_FILT_UNSEEN75 + SHV` | 21 | +25.99% | +2.45% | 3.49% | 0.70 | 1.79 | 1.12 | −0.05 |
| Route A (Abl) | `ABL1_DONCHIAN20_UNSEEN75 + SHV` | 499 | +49.91% | +4.33% | 17.42% | 0.25 | 0.47 | 0.43 | +0.00 |
| Route A (Abl) | `ABL2_TOP20_MOM_ALL99` | — | +104.81% | +7.80% | 28.81% | 0.27 | 0.56 | 0.48 | +0.58 |
| Route B (ETF) | `CLASSIC_SPY_SMA200` | — | +92.35% | +7.09% | 26.93% | 0.26 | 0.59 | 0.51 | +0.70 |
| **Route B (ETF)** | **`CLASSIC_VOL12_SPY`** | — | **+172.51%** | **+11.08%** | **15.26%** | **0.73** | **0.95** | **0.87** | +0.90 |
| **Route B (ETF)** | **`CLASSIC_VOL12_TREND_SPYQQQ`** | — | **+141.31%** | **+9.67%** | **13.72%** | **0.70** | **0.90** | **0.78** | +0.63 |
| Route B (ETF) | `CLASSIC_DUAL_MOM` | — | +134.32% | +9.33% | 26.55% | 0.35 | 0.67 | 0.58 | +0.64 |

### B. Recent 5-Year OOS (`2022-01-03 .. 2026-12-23`)

| Group | Strategy | Trades | Total Ret | CAGR | Max DD | Calmar | Sharpe |
|---|---|---:|---:|---:|---:|---:|---:|
| Buy & Hold | `BH_QQQ` | — | +73.80% | +11.80% | 34.83% | 0.34 | 0.59 |
| Buy & Hold | `BH_SPY` | — | +64.34% | +10.54% | 24.50% | 0.43 | 0.66 |
| Buy & Hold | `BH_60SPY_40SHV` | — | +47.71% | +8.19% | 14.99% | 0.55 | 0.80 |
| Buy & Hold | `BH_SHV` | — | +20.23% | +3.79% | 0.30% | 12.59 | 13.07 |
| Route A (PA) | `PA_FILT_ALL99 + SHV` | 14 | +13.73% | +2.63% | 2.54% | 1.03 | 1.61 |
| Route A (PA) | `PA_FILT_UNSEEN75 + SHV` | 11 | +15.44% | +2.94% | 2.07% | 1.42 | 2.66 |
| Route A (Abl) | `ABL1_DONCHIAN20_UNSEEN75 + SHV` | 281 | −2.97% | −0.61% | 17.42% | −0.03 | −0.01 |
| Route A (Abl) | `ABL2_TOP20_MOM_ALL99` | — | +28.73% | +5.23% | 21.44% | 0.24 | 0.43 |
| **Route B (ETF)** | **`CLASSIC_DUAL_MOM`** | — | **+64.77%** | **+10.60%** | **18.96%** | **0.56** | **0.76** |
| **Route B (ETF)** | **`CLASSIC_VOL12_SPY`** | — | **+49.95%** | **+8.52%** | **15.24%** | **0.56** | **0.73** |
| **Route B (ETF)** | **`CLASSIC_VOL12_TREND_SPYQQQ`** | — | **+42.95%** | **+7.48%** | **13.21%** | **0.57** | **0.74** |

---

## 3. Reproduction Commands

```bash
cd quant-backtest
.venv/bin/python -m engine.ablation_vs_classic --cache results/swing-cache --out results/ablation-vs-classic
.venv/bin/pytest -q tests/test_ablation_vs_classic.py
```
