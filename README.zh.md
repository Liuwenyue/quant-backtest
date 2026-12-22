<p>
  <a href="README.md"><img alt="English" src="assets/readme/en-off.svg"></a>
  &nbsp;
  <a href="README.zh.md"><img alt="中文" src="assets/readme/zh-on.svg"></a>
</p>

# 分钟线动量回测（教学）

这个仓库重放一套事先写定的 NVDA / AAOI 分钟动量规则，并检查：把成交量清洗和成交假设改成当时已经知道的信息之后，旧结果还是否是同一本账。下面的数字都是单笔简单收益的加总，不是账户净值曲线，不是交易信号，也不是对未来的预测。

这是一份关于概率和风险的教学回测，不是投资建议，这里也不会下单。

后续工作的设计说明在 [docs/OPTIMIZATION_PLAN.zh.md](docs/OPTIMIZATION_PLAN.zh.md)（[English](docs/OPTIMIZATION_PLAN.md)）。

[方方土策略](docs/fangfangtu.md) 默认只回测 NVDA、AAPL 和 GOOGL。安装 `pyarrow==20.0.0` 后运行 `python -m engine.fangfangtu_expand --panel history`。

[六版策略回测和单股结果](docs/fangfangtu-versions.md) · 运行 `python -m engine.fangfangtu_compare --panel history`。

[挂单时机修正、逐笔核验与三股对照](docs/fangfangtu-timing.md) · 运行 `python -m engine.fangfangtu_compare --timed --panel history`。

[V7 交易背景判断和三股回测](docs/fangfangtu-context.md) · `python -m engine.fangfangtu_compare --context --panel history`

[V8 按背景止盈、提前退出与同一入场对照](docs/fangfangtu-exits.md) · `python -m engine.fangfangtu_compare --exits --panel history`

[V9 持仓中重判背景、成本过滤和三股回测](docs/fangfangtu-dynamic.md) · `python -m engine.fangfangtu_compare --dynamic --panel history`

[V10 多周期背景、短线与波段出场、固定规则验证](docs/fangfangtu-v10.md) · `python -m engine.fangfangtu_compare --v10 --panel history`

[V11 入场过滤与分批退出，逐笔对照 V10.4](docs/fangfangtu-v11.md) · `python -m engine.fangfangtu_compare --v11 --panel history`

[V12 分行情判断二次入场、趋势退出与 1R 止盈对照](docs/fangfangtu-v12.md) · `python -m engine.fangfangtu_compare --v12 --panel history`

[V12 重构复测、风险明细与实盘风控约束](docs/fangfangtu-refactor.md)

[V13 课件规则、逐笔审计与关闭突破跟随的对照](docs/fangfangtu-v13.md) · `python -m engine.fangfangtu_compare --v13 --panel history --out results/fft-v13-verified`

[V14 二次入场、方向筛选与等笔数随机对照](docs/fangfangtu-v14.md) · [信号和挂单明细](docs/fangfangtu-results/v14_signals.csv) · `python -m engine.fangfangtu_compare --v14 --panel history --out results/fft-v14-verified`

[V15 止损收紧与顺势持仓管理、同入场逐笔对照](docs/fangfangtu-v15.md) · [同入场逐笔对照](docs/fangfangtu-results/v15_paired.csv) · `python -m engine.fangfangtu_compare --v15 --panel history --out results/fft-v15-verified`

[V15 冻结锁、前瞻样本外追踪与 Alpaca Paper 接入说明](docs/fangfangtu-v15-forward.md) · [冻结锁清单](docs/fangfangtu-results/v15_freeze.json) · `python -m paper.fangfangtu_v15 forward --source yahoo`

## 怎么跑

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest
.venv/bin/python -m engine.report
```

`pytest` 锁住随包 CSV 的合计，也锁住修正后的引擎。`python -m engine.report` 打印同一组数字。验收脚本请把 `QUANT_NEW_ENGINE_DIR` 设为本仓库的根目录，以便 `engine.backtest` 这类导入能解析。不要指到 `engine` 包目录本身。

没有同时设置环境变量 `APCA_API_KEY_ID` 和 `APCA_API_SECRET_KEY` 时，`legacy/alpaca_validate.py` 在发出任何请求之前退出。不要把密钥写进仓库。

## 本地东财数据

默认读取 `~/quant-data/eastmoney/` 下的 `SYMBOL_INTERVAL.csv`，列为 `time_utc,open,close,high,low,volume`。用 `--root` 指定其他目录，起止日期均包含在内，按美东交易日筛选。

~~~bash
.venv/bin/python -m engine.eastmoney NVDA --interval 5m --start 2026-11-20 --end 2026-12-17
.venv/bin/python -m engine.eastmoney AAOI --interval 1m
.venv/bin/python -m engine.eastmoney NVDA --interval 1d
~~~

Python 入口为 `engine.data.load_eastmoney`。分时线按收盘时间记录，转换成美东开盘标签（含夏令时和提前收盘）。日线按采集器的 UTC+8 零点还原交易日。JSON 输出包含整份文件的 SHA-256 和选取区间的最后收盘时刻。成交量来自单个标的、周期和来源。时间乱序、重复、偏离交易网格或 OHLCV 越界会报错，回测还检查日内缺口。

1m、5m、15m 分别用 15、3、1 根表示 15 分钟动量和最长持仓。ATR14 和量均线 SMA20 按根数计算，粗周期的盘中触价顺序也更难判断，应按周期分别解读。60m 和 1d 仅检查数据覆盖，粒度超出 15 分钟。费用按入场名义本金每边扣一次。结果为无黑名单、逐笔简单净收益之和。

截至 2026-12-17 的服务器快照共 24 份，18 份通过整文件加载。DRAM 的 1m、5m 与 GLW 的日线存在 OHLC 越界，DRAM 的 15m、60m 和 GLW 的 15m 存在时间错位。四个通过校验的 1m 文件各只有一天。以下为 5m 全文件结果，手续费每边 0.03%。

| 标的 | SHA-256 前缀 | 交易日数 | 笔数 | 止损或跳空成交 | 收盘对照 |
|---|---|---:|---:|---:|---:|
| NVDA | dd9fc2c42d | 19 | 26 | +0.8812% | +0.1233% |
| AAOI | 2a17ea45ea | 19 | 30 | −3.8226% | −1.2823% |
| COHR | 39fc83d3af | 19 | 26 | −3.8347% | −3.6755% |
| GLW | cbcfac0859 | 18 | 22 | −3.0795% | −2.7284% |

## 哪些数字可以和交接文档对照

在 `NVDA_v3_clean_bars.csv` 上，`engine/legacy.py` 里的旧版“收盘价止损”循环与随包成交明细完全一致：

| 账本 | 笔数 | 文件里 `net_pct` 的合计 |
|---|---|---|
| v3 清洗，不黑名单 | 56 | **+0.03%** |
| v3 清洗，交接文档里的黑名单 | 38 | **+0.37%** |

这两个数用的是“当天全部分钟的成交量中位数”封顶，并且在收盘价上检查止损。它们是基准。能用包内 K 线复现的更早文件是：v1 NVDA 阈值 0.40% 为 −8.30%（127 笔），AAOI v1 为 −40.24%（141 笔），NVDA v1 阈值 0.80% 为 −4.75%（61 笔），v2 NVDA 为 +0.17%（24 笔，来自 `nvda_1m_bars.csv`）。

## 哪些数字不能对照

- `NVDA_vbt_trades.csv` 是 vectorbt 的预过滤版本（每天只留最先出现的 3 个信号，32 笔，大约 +3.91%）。那是另一条规则。`legacy/vbt_nvda_v2.py` 里 +1.7% 到 +4.45% 的扫描跑在这个预过滤上，不是参数优化的结果。`engine/orders.py` 改用 `Portfolio.from_orders`，把手写的 56 笔送进去。
- 扩大窗口第一次打印的 −3.58%，以及被重新下载污染的黑名单 −0.52%，在 `HANDOVER.md` 里已经作废，因为 Yahoo 的成交量在两次下载之间变了。不要引用。
- 只把旧的收盘止损循环里的成交量封顶换掉，在 `NVDA_v2_expanded_bars.csv` 上只是对照，不是新基准，也不是调参。截至当前棒的扩张中位数约为 **+2.25%**（55 笔，胜率约 54.5%）。前一日中位数约为 **+0.05%**（56 笔）。完全不封顶是 −1.26%（55 笔）。不要用这些数字去改阈值。被锁定的结果仍是 +0.03%。
- `AAOI_v2_trades.csv` 合计是 **−5.901%**（24 笔，胜率 33.3%）。用包里唯一的 AAOI K 线 `AAOI_1m_bars.csv` 按同一套 v2 规则回放，得到 **−2.733%**：21 笔对得上，3 笔只在回放里，3 笔只在文件里，还有 3 笔主键相同但净收益不同。包里没有当时那份 AAOI v2 K 线，所以不能说 −5.901% 可以从现有 K 线复现。不会为了凑上这个数去改规则。
- 下面修正引擎的合计换了成交量封顶和成交假设，不是对 +0.03% 的修订。
- Yahoo 的全市场成交量和 Alpaca IEX 的成交量不是同一条磁带。同一张表里如果同时出现 `feed=yahoo` 和 `feed=iex`，引擎会拒绝。

## 修正引擎改了什么

规则本身没有改：15 分钟动量，阈值 `max(0.40%, 1.5 × ATR14%)`，VWAP 同向，成交量大于 1.2 × SMA20，止损 0.50%，止盈 1.00%，最长持有 15 分钟，每天最多 3 笔已完成交易，退出之后才能再开，信号从美东 10:00 开始。

原先做不到“当时已经知道”的部分：

- 成交量按“开盘到当前这根”的扩张中位数的 5 倍封顶。文件里的 `vol_cap` 是全天中位数的 5 倍。56 笔正式信号里有 39 笔落在美东 10:00–10:59，那时全天中位数还不存在。测试表明，把下午的量加进来，上午的封顶会变；扩张中位数封顶不会。
- 当根开盘到收盘的涨跌幅绝对值达到 5%，且原始成交量不超过当日扩张中位数的 3 倍时，在收盘时标记可疑跳变（如美东 2026-11-10 13:00）。指标以当根开盘价代替高、低、收，暂停该根信号。已挂订单按原始 OHLC 撮合。只有事后审计使用下一根开盘价。
- 入场根计作第一根。旧循环里 55 笔有 18 笔检查到第 16 根，现在 1m 线按第 15 根收盘到期。数据中途截断时，未平仓交易留在已完成账本之外。开盘越过止盈价按限价成交，盘中首次同时触及两档则按止损优先。触发价用十进制计算后再与行情比较。
- 信号只用已经走完的 K 线，进场价是下一根开盘。进场这根也检查止损。触发看最低价或最高价。不利跳空按开盘价成交，这个价格可以比止损更差。同一条路径另外按收盘价记一笔账。这个样本上，收盘价记账最差大约是 −1.14%，差过“0.50% 止损再加每边 0.03% 手续费”对应的 −0.56%。随包的 v2 明细里，正式交易已经差过 −0.56%（NVDA −1.053%，AAOI −2.027%）。
- 提前收盘和休市来自固定版本 `exchange_calendars` 4.13.1 的 `XNYS` 日历，不由文件里最后一根 K 线推断。2026-11-27 美东 13:00 收盘，所以信号窗口收到 12:30。2026-11-26 休市。2026-12-24 是这份日历里的另一个提前收盘日（美东 13:00）。
- 单边手续费按 0.03%、0.05%、0.10% 各报一次。这一轮的净收益不含 AAOI 借券成本。仓库里不保存、也不估算借券利率。`borrow_annual` 保持为 0，不计入盈亏；只有事先锁定利率之后才会接入。传入非零值会被拒绝。

在这一份样本上，因果封顶、当根尖刺筛查和止损价或跳空价成交叠在一起之后，不黑名单的账是 55 笔。单笔净收益合计在每边 0.03% 时大约是 **+3.18%**，每边 0.05% 时大约 **+0.98%**，每边 0.10% 时大约 **−4.52%**。按收盘价成交的合计大约是 +3.12%。这不是上面那个只换封顶的 +2.25% 诊断，也不是新基准。手续费一换，符号就变了。这是成本的陈述，不是优势。原先 56 笔毛利上的费用表仍是 +0.034% / −2.206% / −7.806%。

涨、跌、震荡按当天第一根开盘到最后一根收盘、±1% 事后划分，不参与进场。文件里三种日子都有。按日期切开时，前 10 个交易日是规则已经写定的那段，后 9 个交易日只报告一次，不在后半段上改规则。一次切分不是确认。

交接文档里的黑名单（非农、CPI、PPI、2026-11-17、FOMC 纪要、PCE）仍然能复现那 38 笔。2026-11-17 的财报在收盘之后，所以修正后的日历不拿掉当天的常规时段。拿掉它只作为历史对照，不是新的搜索。

## 检查和压力诊断

这些检查不改被锁定的基准（v3 清洗、不黑名单、56 笔、+0.03%）。扩张中位数的 +2.25%、前一日中位数的 +0.05%，以及 vectorbt 预过滤，仍然只是诊断，不是基准。这里不会下单。

1. **截断序列。** 报告在随包样本的 262 个截断点重算指标、尖刺标记、成交价格输入和逐根信号。包括截断在尖刺当根的情况，残差均须为零。
2. **预热。** ATR 周期 14 和成交量 SMA 周期 20 是事先写定的窗口。两个窗口都满了之后（第 20 根第一次算满，零起始索引为 19）才允许发信号。启动窗口对照表给出打开这个限制和关掉它的差别。关掉它的那一列不是基准。
3. **快照身份。** 读入的每份 K 线文件带上文件字节的 sha256、来源（随包文件是 `yahoo`）和最后一根的时间戳。一次运行拒绝混用不同快照，也拒绝把 Yahoo 成交量和 Alpaca IEX 成交量混在一起。
4. **市况报告。** 买入持有、上涨日对下跌日、多头对空头、笔数、期望值，以及单笔收益的标准差和标准误会一起打印。不只报一个总收益。单笔收益合计减去买入持有，不是超额收益。
5. **纽交所日历。** 见上面的提前收盘。去掉后面的 K 线不会改信号窗口。
6. **滑点压力。** 在看结果之前就定好：不利 0、1、2 个最小价位（1 个价位 = $0.01），以及 $0.01 和 $0.05 两档价差。价差的一半记在进场、一半记在出场。每一档都配上原有的单边 0.03%、0.05%、0.10% 手续费，止损价和收盘价两条路径都报。每一格都是压力诊断。不把最好看的一档当成新基准。
7. **熔断。** 日内亏损和连续止损两个开关都存在，默认关闭。没有事先写定的阈值，所以 `daily_loss_limit` 和 `consecutive_stop_limit` 保持未设置。打开开关却不给阈值会报错。只填阈值不会把开关打开。这些数不从本样本里挑。

## 数据

`NVDA_v3_clean_bars.csv` 是交接时用“全天中位数封顶”清洗过的 Yahoo 分钟线（7,231 根，2026-11-02 到 2026-11-27）。那份说明里，重新下载后 7,231 根里有 2,455 根成交量变了，126 根收盘价变了。不要再拉 Yahoo，把新文件当成同一样本。不要在这份数据上调阈值。

`HANDOVER.md` 中的历史脚本现已归入 `legacy/`。早期分钟回测（`nvda_1m_backtest.py`、`nvda_1m_08_backtest.py`、`aaoi_1m_backtest.py`）、`v2_backtest.py`、`v2_expanded.py`、`v3_news_blackout.py`、`v3_clean.py` 和 `vbt_nvda_v2.py` 沿用当时的工作目录路径。部分脚本会重新下载数据或覆盖 CSV。复现随包结果请用 `python -m engine.report`。

`original/alpaca_validate.py` 是导入时的验证脚本。更新后的 `legacy/alpaca_validate.py` 用当天中位数和滚动中位数标异常，开盘分钟用更松的量检查，把坏 K 线列出来，而不是整份文件判失败。里面不再引用已经作废的 −3.58% 那次运行。

`engine.data.DatasetSpec`、`load_dataset` 与 `replay_dataset` 提供无网络 IO 的命名本地数据集加载与冻结规则重放：强制校验唯一递增时间戳和快照身份，非随包文件会自动丢弃已有派生列再重算特征；只有 sha256 与随包 v3 一致且复现 56 笔 / 38 笔账本时才标注 `verdict="reproduced_official_book"`，其余一律标为 `"new_sample"`。

## 评估协议与 Alpaca Paper 模拟盘

- **Purged 滚动评估（`engine.evaluate.walk_forward`）：** 使用事先锁定的 `FROZEN_V1` 与至少 20 根的隔离带（`max(ATR_WINDOW, VOL_SMA_WINDOW, MOM_WINDOW, HOLD_BARS)`），清除跨边界交易标签；训练集为正而测试集转负时立即停止（`status="stop"`），在当前 19 个交易日样本上 `confirmation` 保持 `False`。
- **模拟盘适配器（`paper/`）：** 直接调用因果路径 `engine.backtest` 与锁定规则，不重写策略，不调用 `engine.legacy`；拒绝 Yahoo 或混合磁带，拒绝任何实盘主机（只允许 `https://paper-api.alpaca.markets` 与 `https://data.alpaca.markets` 的 `feed=iex`）；仅从环境变量读取 `APCA_API_KEY_ID` 和 `APCA_API_SECRET_KEY`，缺失时在任何 HTTP 请求前退出；本地事件与成交对账日志经脱敏后写入未提交的 `paper_logs/`，每条记录均标注 `not official`。
- **实盘风控门禁（`live/`）：** 与 `paper/` 和工作台骨架完全隔离。所有实盘下单默认失败关闭（fail-closed），必须同时满足：显式 `LiveConfirmation`（`live=True`、手输标的一致、绑定方向/数量/带时区时间戳，拒绝工作台壳载荷与模拟盘复选框）、事先承诺且独立于 19 日样本的 `PositionLimits`（`max_shares` 与 `max_notional`）、未锁定的持久化手动熔断开关 `KillSwitch`（`manual_halt` 撤掉全部挂单并锁仓，必须经记录日志的 `clear_halt` 解除）以及完整的单磁带 IEX `signal_bar` 审计数据。自动熔断保持默认关闭，未经独立预承诺不可开启；脱敏事件、信号 K 线与成交对账写入未提交的 `live_logs/`，同样标注 `not official`。

```bash
# 需要先导出 APCA_API_KEY_ID 和 APCA_API_SECRET_KEY；任一缺失会在发请求前退出
.venv/bin/python -m paper positions
.venv/bin/python -m paper cancel <order_id>
.venv/bin/python -m live positions
.venv/bin/python -m live halt --operator ops --reason "manual check"
```
