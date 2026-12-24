# 方方土 V15 / V15.4 冻结前瞻与模拟盘跟踪协议

本协议将 [V15 策略规则](fangfangtu-v15.md) 与 V15.4 半仓对照、V14 基线一起加密冻结，用于在 **2026-12-17 之后的全新交易日** 与 **Alpaca Paper 模拟盘** 上做无调参前瞻验证。所有输出均标注 `not official`，仅作教学与研究验证，不构成实盘建议。

## 一、冻结锁定与预注册验收门槛

冻结清单固化在 [v15_freeze.json](fangfangtu-results/v15_freeze.json)（`freeze_sha256: 088add911440df9f27908d85c18d4d12abe365500e45d9eafedb5ef8c7392c64`），同时锁定全部 26 份核心引擎源码哈希、12 组策略配置、标的池（NVDA / AAPL / GOOGL）、单股风险预算（0.5%）、单边佣金（0.03%）、滑点刻度（$0.01）以及 8 份 V15 历史归档 CSV 哈希。任何对冻结策略源码或参数的改动都会立刻触发 `FreezeViolationError`，禁止把改参后的代码混入同一本前瞻账本。

在累积样本前预先锁定以下评审门槛（满足样本门槛前状态始终为 `accumulating`）：

| 评审维度 | 预注册门槛 |
|---|---|
| 最少前瞻交易日 | **≥ 120 个** 已收盘美东常规交易日（约 6 个月，严格晚于 2026-12-17） |
| 最少 V15 成交笔数 | **≥ 30 笔** 经分钟线审计的 V15 回放成交 |
| 扣佣金收益 | 单边 0.03% 佣金后组合净收益 **> 0** |
| 加滑点收益 | 进出各加 1 美分滑点后组合净收益 **> 0** |
| 去单一最大赢家 | 剔除单笔最大盈利单后组合净收益 **> 0** |
| 风险上限 | 日收盘最大回撤 **≤ 2.0%** |
| 相对基线 | V15 跑赢同周期冻结 V14 基线，V15.4 仅作半仓对照 |

## 二、首批真实未见前瞻结果（2026-12-18 至 2026-12-23）

系统已自动衔接 2026-12-17 锚定前日极值（不计入前瞻收益），归档并逐分钟审计了 V15 冻结后的前 4 个完整交易日（`results/fft-forward/yahoo/`）：

| 日期 | NVDA 分钟数 | AAPL 分钟数 | GOOGL 分钟数 | 候选信号 | 二次入场候选 | V15 / V15.4 / V14 成交 | 独立审计 |
|---|---:|---:|---:|---:|---:|---:|---|
| 2026-12-18 | 390 / 390 | 390 / 390 | 390 / 390 | 4 | 1（AAPL 13:10 收盘 / 13:15 有效 `pullback_2` 空，因 `always_in=+1` 过滤） | 0 | ✅ 通过 |
| 2026-12-21 | 390 / 390 | 390 / 390 | 390 / 390 | 8 | 0 | 0 | ✅ 通过 |
| 2026-12-22 | 390 / 390 | 390 / 390 | 390 / 390 | 6 | 0 | 0 | ✅ 通过 |
| 2026-12-23 | 390 / 390 | 390 / 390 | 390 / 390 | 4 | 0 | 0 | ✅ 通过 |

截至美东 2026-12-23，累计 **4 / 120 交易日**、**0 / 30 笔 V15 回放成交**，状态为 `accumulating`。四个交易日的 22 条候选全部被拒（17 条 `room_after_cost` 空间不足、4 条 `background`、1 条 `eligible` 但无后续触发）。历史样本为 852 日 34 笔，仅凭前四个交易日还无法判断成交频率。交易日和成交笔数必须同时达标才能评审。

## 三、日常运行命令（macOS / Linux Shell）

在 `quant-backtest` 仓库根目录运行。Yahoo 与 Alpaca IEX 账本严格分目录存放，互不混源；已归档日期的原始行情快照只读不可覆盖。

### 1. 检查冻结锁是否完好

~~~sh
.venv/bin/python -m paper.fangfangtu_v15 freeze-check
~~~

### 2. 每个美股收盘后追加前瞻记录并自动审计（无需 API Key，Yahoo 1m）

~~~sh
.venv/bin/python -m paper.fangfangtu_v15 forward --source yahoo
~~~

结果写入 `results/fft-forward/yahoo/`（含 `forward_manifest.json`、`forward_tracked.csv`、`forward_trades.csv`、`forward_orders.csv`、`forward_decisions.csv` 与不可变 `snapshots/`）。

- 交易所收盘满 5 分钟后才纳入当天。三只股票的常规时段都要完整，普通交易日每股 390 分钟，提前收盘日按交易所日历计算。缺分钟、缺价格或高低价异常时，整批停止，样本天数保持不变。新行情补齐后重跑同一命令即可。
- 程序先暂存新快照和报表，逐分钟回放并审计，再复核旧账本和文件哈希。发布时先追加快照，再更新报表，最后写清单。没有新交易日时仍会复核，结果一致则保留所有文件及其修改时间。
- 旧快照缺失、报表被修改或审计失败时，请保留现场并核对可信备份。遇到并发发布，等另一进程结束后重试。若进程被强制终止后仍有 `.publishing` 目录，请先检查进程、清单和文件哈希，勿直接覆盖原账本。
- 日常追踪只使用 Yahoo。候选记录见 `forward_decisions.csv`，统计 V15 挂单和回放成交时分别从 `forward_orders.csv` 与 `forward_trades.csv` 筛选 `version == "V15"`。该命令不连接券商或下单。

### 3. 单日因果干跑检查（复核每根 5 分钟收盘发出的挂单意图）

~~~sh
.venv/bin/python -m paper.fangfangtu_v15 inspect --symbol NVDA --date 2026-12-21 --source yahoo --version V15 --equity 30000
~~~

### 4. Alpaca Paper 模拟盘跟踪与下单（严格 Fail-Closed）

只允许 `https://paper-api.alpaca.markets` 与 IEX 单一磁带，拒绝任何实盘地址；未导出环境变量时会在发出任何 HTTP 请求前直接退出。请勿把密钥写入仓库、日志或对话。

~~~sh
export APCA_API_KEY_ID="你的_PAPER_KEY_ID"
export APCA_API_SECRET_KEY="你的_PAPER_SECRET_KEY"

# 按日归档 IEX 前瞻账本并审计
.venv/bin/python -m paper.fangfangtu_v15 forward --source alpaca

# 5 分钟线刚收盘时因果评估并向 Alpaca Paper 提交停止入场单（V15 或 V15.4）
.venv/bin/python -m paper.fangfangtu_v15 submit-latest --symbol NVDA --date 2026-12-22 --version V15 --equity 30000
~~~

所有模拟盘停止单提交事件与脱敏审计记录均写入未提交的 `paper_logs/v15/events.jsonl`。相关代码见 [冻结锁](../paper/fangfangtu_freeze.py)、[前瞻跟踪器](../paper/fangfangtu_forward.py)、[Paper 适配器](../paper/fangfangtu_v15.py) 及 [单元测试](../tests/test_fangfangtu_forward_paper.py)。
