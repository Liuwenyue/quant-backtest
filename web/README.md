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

`npm run check` runs the same adapter smoke check. The official account stays 56 trades at +0.03% and 38 trades at +0.37%. With the warmup guard on, the corrected fee grid stays +3.18% / +0.98% / −4.52% at 55 trades.

Reproducible exports from `/api/export` support trades CSV (`format: "csv"`), a full JSON report (`format: "json"`, carrying config, snapshot identity, summary, and trades), and a one-row summary CSV (`format: "summary_csv"`). Official downloads use the `OFFICIAL-` prefix only for the locked close-stop books; all corrected, expanding, or single-parameter reruns use `NOT-OFFICIAL-`. The workbench also keeps two comparison slots (frozen official book vs. at most one educational rerun) and stacks trades into cards on narrow viewports (`<= 560px`).

`web/package-lock.json` is verified aligned with `web/package.json` (git SHA `c1f85b6`, verified with `npm ci --dry-run` and `npm run build`).

The form starts at the engine's locked constants (`STOP`, `TARGET`, `HOLD_BARS`, `THRESH_FLOOR`, `CAP_MULTIPLE`). An educational rerun may change one of stop, target, hold, threshold, or cap mode. The page does not sweep them. `cap_mode` is `same_session` (official full-session median on the close-stop replay) or `expanding` (causal median, not an official benchmark). Both modes are rerun on the same `NVDA_v3_clean_bars.csv` bars. The corrected engine, including a same-session cap on that engine, is not the official book. The circuit breaker is not passed. Cap variants from `engine.diagnostics` and the AAOI K-line replay stay labeled as not official. Buy-and-hold is `engine.evaluate.buy_and_hold` (first open to last close).

### What the page calls

- `engine.data.load_bars`, `load_trades`, `trade_summary`
- `engine.legacy.run_close_stops` and `engine.legacy.rerun_cap_modes` for the official account and the same-bar cap rerun
- `engine.backtest.run`, `engine.backtest.rerun_cap_modes`, and `engine.backtest.add_features` for the diagnostic run, VWAP, and volume caps
- `engine.legacy.close_stop_features` with `engine.clean.capped_volume` for the expanding-cap VWAP on the close-stop replay
- `engine.costs.commission_grid` and `net_of_commission` for 0.03% / 0.05% / 0.10% per side
- `engine.evaluate.by_regime` and `chronological_split`
- Read-only constants: blackout sets, `COST_GRID`, `STOP`, `TARGET`, `HOLD_BARS`, `THRESH_FLOOR`, `CAP_MULTIPLE`, `BORROW_ANNUAL`

Optional rule arguments are stop, target, hold, threshold, and cap mode. Leaving them at the engine defaults keeps the locked books. `cap_multiple` is passed only when it is the engine default, and the page has no control that changes it. The circuit breaker is not an argument on this page. See the gap list for what is still not exposed.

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

- **Official account:** legacy close-stop replay at the locked defaults and `same_session` (or with cap mode omitted), 56 trades at +0.03% and 38 trades at +0.37%.
- **Not an official benchmark:** the corrected engine, any expanding-cap rerun, and any educational rerun that changes one locked parameter. The corrected fee grid stays +3.18% / +0.98% / −4.52% at 55 trades when the rules are untouched. A same-session cap inside the corrected engine is still not the official 56-trade book. Fees do not change the trade list. Stop-fill versus close-fill is the two columns from one `run()` call.
- Full-day cap versus causal cap is `vol_lookahead` versus `vol_causal` from `add_features`. It is a volume comparison, not a second profit-and-loss. The same-bar `rerun_cap_modes` table is a second view of those two cap modes and is labeled row by row.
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

`npm run check` 会跑适配器烟测。正式账户仍是 56 笔 +0.03% 和 38 笔 +0.37%。修正引擎在预热保护打开、规则保持锁定默认值时仍是 55 笔，+3.18% / +0.98% / −4.52%。适配器会安装 `exchange_calendars==4.13.1`，因为 `engine.calendar` 拒绝其他版本。不导入 vectorbt。

`/api/export` 的可复现导出支持交易明细 CSV（`format: "csv"`）、完整 JSON 报告（`format: "json"`，含配置、快照身份、摘要和交易明细）以及单行摘要 CSV（`format: "summary_csv"`）。只有锁定的收盘价止损正式账本使用 `OFFICIAL-` 文件名前缀，其余修正引擎、扩张封顶和单参数重跑均使用 `NOT-OFFICIAL-`。工作台还提供固定双槽位对照（锁定正式账本 vs 最多一次教学重跑），并在窄屏（`<= 560px`）将交易记录堆叠为卡片展示。

`web/package-lock.json` 已核对与 `web/package.json` 对齐（对应提交 `c1f85b6`，并通过 `npm ci --dry-run` 与 `npm run build` 验证）。

表单的初始值就是引擎锁定常量（`STOP`、`TARGET`、`HOLD_BARS`、`THRESH_FLOOR`、`CAP_MULTIPLE`）。教学重跑一次只能改止损、止盈、持有根数、阈值、封顶方式中的一个，页面不会扫描。`cap_mode` 为 `same_session`（收盘价止损回放上的正式全日中位数）或 `expanding`（因果中位数，不是正式基准）。两种封顶都在同一份 `NVDA_v3_clean_bars.csv` 上重跑。修正引擎即使使用全日封顶，也不是正式账户。不传入熔断器。`engine.diagnostics` 的封顶对照和 AAOI K 线重放仍然标明不是正式基准。买入持有是 `engine.evaluate.buy_and_hold`（第一根开盘到最后一根收盘）。

### 页面调用了什么

- `engine.data.load_bars`、`load_trades`、`trade_summary`
- 正式账户和同一批 K 线的封顶重跑：`engine.legacy.run_close_stops`、`engine.legacy.rerun_cap_modes`
- 诊断运行、VWAP 和成交量封顶：`engine.backtest.run`、`engine.backtest.rerun_cap_modes`、`engine.backtest.add_features`
- 收盘价止损回放在扩张封顶下的 VWAP：`engine.legacy.close_stop_features` 配 `engine.clean.capped_volume`
- 0.03% / 0.05% / 0.10% 单边手续费：`engine.costs.commission_grid` 和 `net_of_commission`
- `engine.evaluate.by_regime`、`chronological_split`
- 只读常量：两套黑名单、`COST_GRID`、`STOP`、`TARGET`、`HOLD_BARS`、`THRESH_FLOOR`、`CAP_MULTIPLE`、`BORROW_ANNUAL`

可选规则参数是止损、止盈、持有根数、阈值和封顶方式。保持引擎默认值时，锁定账本不变。`cap_multiple` 只有在等于引擎默认值时才会传入，页面上没有改它的控件。熔断不是本页的参数。还没暴露的入口写在页面底部。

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

- **正式基准：** 锁定默认值下的收盘价止损回放，封顶为 `same_session`（或不传封顶），56 笔 +0.03%，38 笔 +0.37%。
- **不是正式基准：** 修正引擎、任何 expanding 封顶重跑，以及改动一个锁定参数的教学重跑。规则不动时，修正引擎手续费仍是 55 笔 +3.18% / +0.98% / −4.52%。修正引擎里的全日封顶也不是那本 56 笔正式账。手续费不改变交易清单。止损价和收盘价是同一次 `run()` 的两列。
- 全日中位数封顶和因果封顶是 `add_features` 的 `vol_lookahead` 与 `vol_causal`。这是成交量对照，不是另一份盈亏。同一批 K 线上的 `rerun_cap_modes` 表是这两种封顶的另一份对照，每一行单独标注。
- 不计入借券。这一轮没有 AAOI 借券做空。历史文件里如果原来写了空头方向，仍会照文件显示。
- 交易页只是骨架，确认之后仍不会下单，也不会索取密钥。
