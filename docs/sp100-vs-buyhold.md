# Full S&P 100 10-Year Daily Swing OOS Study vs "Buy & Do Nothing" Benchmarks

> Definitive cross-stock out-of-sample test of frozen textbook Daily Swing rules
> (`BROOKS_SWING_2R` + `ICT_SWING_1R`, zero parameter changes) across **99 S&P 100
> large-cap stocks** over **10 years (`2017-06-01 .. 2026-12-23`)**, split into
> the **24 previously seen stocks** vs **75 brand-new unseen S&P 100 stocks**,
> and compared directly against **Buy-and-Hold ("买完不做任何操作")** benchmarks.

---

## 1. Verdict (No Sugarcoating)

1. **The earlier 24-stock `+16.11%` Daily result did NOT generalize to the 75 brand-new unseen S&P 100 stocks.**
   - On the **75 unseen S&P 100 stocks** (`94` trades over 10 years, `1×` gross cap, `1%` risk/trade, `3 bp/side`):
     - `BROOKS_SWING_2R` (43 trades): **`−3.74%`** (`−0.40%/yr`, max DD `6.38%`, win rate `23.3%`, Sharpe `−0.32`) — negative in BOTH `2017–2021` (`−1.82%`) and `2022–2026` (`−1.96%`).
     - `ICT_SWING_1R` (51 trades): **`−1.35%`** (`−0.14%/yr`, max DD `4.63%`, win rate `35.3%`, Sharpe `−0.14`) — `+1.24%` in `2017–2021`, `−2.56%` in `2022–2026`.
     - Combined `UNSEEN_75` (94 trades): **`−5.04%`** (max DD `8.25%`, Sharpe `−0.33`).
2. **Even when idle cash earns real-world US T-Bill yield (`SHV`), the active strategy STILL underperformed simply buying `SHV` and doing nothing!**
   - `2017–2026` (10y): Buy `SHV` and do nothing = **`+26.68%`** (`0.45%` DD) vs `UNSEEN_75_COMB + SHV` = **`+14.38%`** (`6.65%` DD).
   - `2022–2026` (5y OOS): Buy `SHV` and do nothing = **`+20.23%`** (`0.30%` DD) vs `ALL_99_COMB + SHV` = **`+17.73%`** (`2.23%` DD) and `UNSEEN_75_COMB + SHV` = **`+10.80%`** (`4.31%` DD).
3. **Against Buying & Holding Equities (`SPY`, `QQQ`, or `80% SPY + 20% SHV`) and doing nothing, the gap is decisive:**
   - `2017–2026` (10y): Buy `SPY` = **`+250.94%`** (`+14.06%/yr`, Sharpe `0.80`), Buy `QQQ` = **`+409.27%`** (`+18.60%/yr`, Sharpe `0.84`), Buy `60% SPY + 40% TLT` = **`+144.70%`** (`+9.83%/yr`, Sharpe `0.79`).
   - `2022–2026` (5y OOS):
     - `80% SPY + 20% SHV` (**do nothing**): **`+56.28%`** (`+9.43%/yr`, DD `19.81%`, Sharpe `0.71`)
     - `80% SPY + 20% Swing+SHV` (**trade active swing**): **`+55.05%`** (`+9.25%/yr`, DD `19.82%`, Sharpe `0.70`) — trading dragged returns by `−1.23%`.
     - `60% SPY + 40% SHV` (**do nothing**): **`+47.71%`** (`+8.19%/yr`, DD `14.99%`, Sharpe `0.80`)
     - `60% SPY + 40% Swing+SHV` (**trade active swing**): **`+45.32%`** (`+7.83%/yr`, DD `15.02%`, Sharpe `0.77`) — trading dragged returns by `−2.39%`.

---

## 2. Full Comparison Tables (`results/sp100-daily-eval/sp100_vs_buyhold.csv`)

### A. 10-Year Window (`2017-06-01 .. 2026-12-23`)

| Portfolio / Benchmark | Trades | Win% | Total Return | CAGR | Max DD | Calmar | Sharpe | Corr w/ SPY |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **Buy & Hold `QQQ`** | — | — | **+409.27%** | **+18.60%** | 35.12% | 0.53 | 0.84 | +0.93 |
| **Buy & Hold `99 S&P 100 EqWt`*** | — | — | +337.67% | +16.73% | 33.06% | 0.51 | 0.88 | +0.98 |
| **Buy & Hold `SPY`** | — | — | **+250.94%** | **+14.06%** | 33.72% | 0.42 | 0.80 | +1.00 |
| **Buy & Hold `80% SPY + 20% SHV`** | — | — | +193.94% | +11.96% | 27.60% | 0.43 | 0.83 | +1.00 |
| **Buy & Hold `75 Unseen EqWt`*** | — | — | +175.67% | +11.21% | 33.62% | 0.33 | 0.69 | +0.95 |
| **Buy & Hold `60% SPY + 40% TLT`** | — | — | +144.70% | +9.83% | 26.69% | 0.37 | 0.79 | +0.91 |
| **Buy & Hold `60% SPY + 40% SHV`** | — | — | +142.95% | +9.75% | 21.11% | 0.46 | 0.89 | +1.00 |
| **Buy & Hold `SHV` (3M T-Bill)** | — | — | **+26.68%** | **+2.51%** | **0.45%** | **5.57** | **9.14** | −0.06 |
| `ALL_99_COMB` (`1%` risk, 0% cash) | 129 | 35.7% | +5.05% | +0.52% | 6.07% | 0.09 | 0.23 | −0.07 |
| `UNSEEN_75_COMB` (`1%` risk, 0% cash) | 94 | 29.8% | **−5.04%** | **−0.54%** | 8.25% | −0.07 | −0.33 | +0.01 |
| `ALL_99_COMB + SHV` (`1%` risk) | 129 | 35.7% | +32.21% | +2.97% | 3.71% | 0.80 | 1.25 | −0.08 |
| `UNSEEN_75_COMB + SHV` (`2%` risk) | 94 | 29.8% | **+14.38%** | **+1.42%** | 6.65% | 0.21 | 0.54 | +0.01 |

*\*Equal-weight S&P 100 buy-and-hold uses current S&P 100 constituents (contains survivorship bias); `SPY` and `QQQ` are survivorship-bias-free ETF benchmarks.*

### B. Recent 5-Year OOS Window (`2022-01-03 .. 2026-12-23`)

| Portfolio / Benchmark | Trades | Win% | Total Return | CAGR | Max DD | Sharpe |
|---|---:|---:|---:|---:|---:|---:|
| **Buy & Hold `QQQ`** | — | — | **+73.80%** | **+11.80%** | 34.83% | 0.59 |
| **Buy & Hold `SPY`** | — | — | **+64.34%** | **+10.54%** | 24.50% | 0.66 |
| **Buy & Hold `80% SPY + 20% SHV`** | — | — | **+56.28%** | **+9.43%** | 19.81% | 0.71 |
| `80% SPY + 20% (ALL_99_COMB + SHV)` | 58 | 29.3% | +55.05% | +9.25% | 19.82% | 0.70 |
| **Buy & Hold `60% SPY + 40% SHV`** | — | — | **+47.71%** | **+8.19%** | 14.99% | 0.80 |
| `60% SPY + 40% (ALL_99_COMB + SHV)` | 58 | 29.3% | +45.32% | +7.83% | 15.02% | 0.77 |
| **Buy & Hold `SHV` (3M T-Bill)** | — | — | **+20.23%** | **+3.79%** | **0.30%** | **13.08** |
| `ALL_99_COMB + SHV` (`1%` risk) | 58 | 29.3% | +17.73% | +3.35% | 2.23% | 1.48 |
| `UNSEEN_75_COMB + SHV` (`2%` risk) | 41 | 24.4% | +10.80% | +2.09% | 4.31% | 0.98 |
| `ALL_99_COMB` (`1%` risk, 0% cash) | 58 | 29.3% | **−1.57%** | **−0.32%** | 6.07% | −0.13 |
| `UNSEEN_75_COMB` (`1%` risk, 0% cash) | 41 | 24.4% | **−4.47%** | **−0.92%** | 7.77% | −0.70 |

---

## 3. Research Conclusion Across All Timeframes (`5m / 15m / 1h / 1d`)

Across every strict out-of-sample test we ran (5-minute 39-stock bear/bull/choppy panels, 15m/1h resamples, 2-year 1h futures/stocks, and 10-year 99-stock Daily S&P 100):
- **Pure mechanical textbook Price Action (both ICT 2022 Model and Al Brooks H2/L2) fails to deliver reliable, positive cross-symbol out-of-sample alpha on US equities.** Small positive pockets (like 3 tech stocks on 5m, or 24 selected stocks on 1d) consistently disappear when tested on 37–75 unseen stocks.
- **For an equity investor, simply buying and holding low-cost index ETFs (`SPY` / `QQQ`) paired with short Treasuries (`SHV`) to match desired drawdown tolerance beat every mechanical price-action variant across both return AND risk-adjusted metrics.**

### Reproduction Commands

```bash
cd quant-backtest
.venv/bin/python -m engine.sp100_daily_eval --cache results/swing-cache --out results/sp100-daily-eval
.venv/bin/python -m paper.swing_daily_scanner freeze-check
.venv/bin/python -m paper.swing_daily_scanner scan
```
