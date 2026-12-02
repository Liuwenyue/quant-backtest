# Minute-bar workbench

[English](#english) · [中文](#中文)

## English

Offline Vue 3 + Vite workbench for the bundled NVDA / AAOI minute-bar sample. Calculations come from the repository `engine` package. The page does not fetch Yahoo and does not place orders.

### Run

From the repository root, install the adapter's Python dependencies. `exchange_calendars` is pinned to 4.13.1 because the engine refuses any other version. vectorbt is not imported:

```bash
pip install -r web/server/requirements.txt
python3 web/server/check_service.py
python3 web/server/app.py
```

In another shell:

```bash
cd web
npm install
npm run dev
```

Open http://127.0.0.1:5173 . The dev server proxies `/api` to http://127.0.0.1:8787 .

Production build, then one process that serves the built page and the engine API:

```bash
cd web
npm run build
python3 server/app.py
```

Open http://127.0.0.1:8787 .

`npm run check` runs the same adapter smoke check. The official account stays 56 trades at +0.03% and 38 trades at +0.37%. With the warmup guard on, the corrected fee grid stays +3.19% / +0.99% / −4.51% at 55 trades.

`engine.backtest.run` is called with `enforce_warmup` (default on) and no circuit breaker. Stop, target, hold, and threshold are still not arguments. Cap variants and the AAOI K-line replay come from `engine.diagnostics`. Buy-and-hold is `engine.evaluate.buy_and_hold` (first open to last close).

### What the page calls

- `engine.data.load_bars`, `load_trades`, `trade_summary`
- `engine.legacy.run_close_stops` for the official account
- `engine.backtest.run` and `engine.backtest.add_features` for the diagnostic run, VWAP, and volume caps
- `engine.costs.commission_grid` and `net_of_commission` for 0.03% / 0.05% / 0.10% per side
- `engine.evaluate.by_regime` and `chronological_split`
- Read-only constants: blackout sets, `COST_GRID`, `STOP`, `TARGET`, `BORROW_ANNUAL`

The only run parameters the engine accepts today are the blackout calendar (`none`, `session`, `handover`) and the fee column. Stop, target, hold, threshold, and cap mode are not arguments. The workbench does not invent a second engine for them. See the gap list on the page.

### Files used

| File | Role |
|---|---|
| `NVDA_v3_clean_bars.csv` | Bars for the official account and the corrected run |
| `NVDA_v3_clean_noblackout_trades.csv` | Official 56-trade file. Legacy replay must match it. |
| `NVDA_v3_clean_blackout_trades.csv` | Official 38-trade file. Legacy replay must match it. |
| `nvda_1m_bars.csv`, `nvda_1m_trades.csv`, `nvda_1m_08_trades.csv`, `NVDA_v2_trades.csv` | Historical record, summarized with `trade_summary` |
| `AAOI_1m_bars.csv`, `AAOI_1m_trades.csv` | Historical AAOI v1 record |
| `AAOI_v2_trades.csv` | Stored total rounds to −5.90%. Not reproducible from the bundled K-lines. A project note records a first replay of −2.733%. This app does not recompute that replay and does not change the file total. |

Not loaded: `NVDA_vbt_trades.csv`, `NVDA_v2_expanded_trades.csv`, `NVDA_v3_news_trades.csv`, and their bar files. Their results are not shown.

### Labels

- **Official account:** legacy close-stop replay, 56 trades at +0.03% and 38 trades at +0.37%.
- **Not an official benchmark:** corrected engine, 55 trades, fee grid +3.19% / +0.99% / −4.51%. Fees do not change the trade list. Stop-fill versus close-fill is the two columns from one `run()` call.
- Full-day cap versus causal cap is `vol_lookahead` versus `vol_causal` from `add_features`. It is a volume comparison, not a second profit-and-loss.
- Borrow is not applied. There is no AAOI short-selling flow in this round. Historical files can still show a stored short side.
- The trading route is a shell with a second confirmation step. Confirming does not send an order and does not ask for a key.

## 中文

这是随包 NVDA / AAOI 分钟线样本的离线 Vue 3 + Vite 工作台。计算只走仓库里的 `engine` 包。页面不访问 Yahoo，也不下单。

### 运行

在仓库根目录安装适配器的 Python 依赖（pandas 和 numpy，不需要 vectorbt）：

```bash
pip install -r web/server/requirements.txt
python3 web/server/check_service.py
python3 web/server/app.py
```

另一个终端：

```bash
cd web
npm install
npm run dev
```

打开 http://127.0.0.1:5173 。开发服务器把 `/api` 转到 http://127.0.0.1:8787 。

生产构建后，也可以由同一个 Python 进程同时提供页面和引擎 API：

```bash
cd web
npm run build
python3 server/app.py
```

打开 http://127.0.0.1:8787 。

`npm run check` 会跑适配器烟测。正式账户仍是 56 笔 +0.03% 和 38 笔 +0.37%。修正引擎在预热保护打开时仍是 55 笔，+3.19% / +0.99% / −4.51%。适配器会安装 `exchange_calendars==4.13.1`，因为 `engine.calendar` 拒绝其他版本。不导入 vectorbt。

`engine.backtest.run` 会带上 `enforce_warmup`（默认打开），不传熔断器。止损、止盈、持有根数和阈值仍然不是参数。封顶对照和 AAOI K 线重放来自 `engine.diagnostics`。买入持有是 `engine.evaluate.buy_and_hold`（第一根开盘到最后一根收盘）。

### 页面调用了什么

- `engine.data.load_bars`、`load_trades`、`trade_summary`
- 正式账户：`engine.legacy.run_close_stops`
- 诊断运行、VWAP 和成交量封顶：`engine.backtest.run`、`engine.backtest.add_features`
- 0.03% / 0.05% / 0.10% 单边手续费：`engine.costs.commission_grid` 和 `net_of_commission`
- `engine.evaluate.by_regime`、`chronological_split`
- 只读常量：两套黑名单、`COST_GRID`、`STOP`、`TARGET`、`BORROW_ANNUAL`

引擎今天真正接受的运行参数只有黑名单（`none` / `session` / `handover`）和手续费列。止损、止盈、持有根数、阈值和封顶方式都不是参数。工作台没有为此再写一套引擎。缺口写在页面底部。

### 用到的文件

| 文件 | 用途 |
|---|---|
| `NVDA_v3_clean_bars.csv` | 正式账户和修正运行的 K 线 |
| `NVDA_v3_clean_noblackout_trades.csv` | 正式 56 笔。旧版回放必须与它一致。 |
| `NVDA_v3_clean_blackout_trades.csv` | 正式 38 笔。旧版回放必须与它一致。 |
| `nvda_1m_bars.csv`、`nvda_1m_trades.csv`、`nvda_1m_08_trades.csv`、`NVDA_v2_trades.csv` | 历史存档，用 `trade_summary` 汇总 |
| `AAOI_1m_bars.csv`、`AAOI_1m_trades.csv` | AAOI v1 历史存档 |
| `AAOI_v2_trades.csv` | 存好的合计四舍五入是 −5.90%。不能用现有 K 线重放。项目记录里的第一次重放是 −2.733%。本应用不重算那个数，也不改文件合计。 |

不加载 `NVDA_vbt_trades.csv`、`NVDA_v2_expanded_trades.csv`、`NVDA_v3_news_trades.csv` 以及它们的 K 线。那些结果不显示。

### 标注

- **正式基准：** 旧版收盘价止损回放，56 笔 +0.03%，38 笔 +0.37%。
- **不是正式基准：** 修正引擎 55 笔，手续费 +3.19% / +0.99% / −4.51%。手续费不改变交易清单。止损价和收盘价是同一次 `run()` 的两列。
- 全日中位数封顶和因果封顶是 `add_features` 的 `vol_lookahead` 与 `vol_causal`。这是成交量对照，不是另一份盈亏。
- 不计入借券。这一轮没有 AAOI 借券做空。历史文件里如果原来写了空头方向，仍会照文件显示。
- 交易页只是骨架，确认之后仍不会下单，也不会索取密钥。
