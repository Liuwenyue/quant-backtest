# ICT 2022 Model · 独立策略回测

把 The Inner Circle Trader 的 2022 Model 做成独立策略，跑在 `quant-backtest` 的冻结面板上，与阿布体系的 V15 同口径对照。八步骨架来自 [ict-2022-model.md](../../ict-workspace/concepts/31-models/ict-2022-model.md)，独立引擎实现见 [engine/ict_2022.py](../engine/ict_2022.py)（命名独立于 `fangfangtu*.py`，不触发 V15 冻结锁）。阿布管线不动，只复用共享基础设施（K 线聚合、分钟 tape、仓位、费用、曲线）。

## 八步骨架与引擎落点

所有价格比较均在 `Bar.oriented(side)` 镜像坐标下运行，确保多空严格数学对称：

| 步 | ICT 原话 | 引擎实现 |
|---|---|---|
| 1 HTF bias | 「bias is bearish and we're looking at a daily chart」（EP18 07:49） | 前一个完整交易日收盘对开盘方向（`prev_close` vs `prev_open`），日内数据无 D/W 图时的唯一无前视代理 |
| 2 NY 窗口 | indices AM「8 30 to 11 o'clock」（EP17 25:38）、PM「1 30 to 4」（EP41 05:53） | 信号收盘落在第 0–17 根（09:30–11:00，AM 窗口在开盘处截断，用前日最后 12 根 5 分钟线作流动性池回看前缀，无前视）或第 48–76 根（13:30–15:55，留至少一根线在 16:00 收盘前） |
| 3 扫荡 | 「price runs above an old high then it breaks down」（EP06 15:14） | 当前交易日内的扫荡 bar `t` 影线逆向扫穿前 12 根流动性池（多单扫低 SSL、空单扫高 BSL） |
| 4 MSS | 「displacement with the energetic move take out a short term low」（EP24 33:30） | 扫荡后 4 根内出现顺向强位移 K 线 `u`（`good_signal(bars[u], side)`）收破 `t..u−1` 的短期顺向极值 |
| 5 FVG | 「if there isn't one there you don't have a trade」（EP06 23:55） | 严格三根 K 线 wick-to-wick 失衡（以位移 K 线 `u` 为中间根，镜像坐标下 `c1.h < c3.l`，即多单 1 号高 `<` 3 号低、空单 1 号低 `>` 3 号高） |
| 6 限价入场 | 「limit order in to sell short right at that price」（EP18 32:47） | 限价单挂在 3 号 K 线的近边（多单 `c3.l`、空单 `c3.h`），挂 12 根（60 分钟）后撤单（`ORDER_LIFE = 12`）；同一标的同时至多挂一笔有效限价单，未到期前不叠单、撤单后不回拨时钟 |
| 7 止损 | 「one tick two ticks above that」（EP25 43:39） | 1 号与 2 号 K 线逆向极值外两美分（多单下方、空单上方），且距入场至少 `RISK_FLOOR = $0.20` |
| 8 目标 | 「partials internal range external range your trade」（EP06 45:41） | 信号前 12 根的顺向极值（old pool），仅当其位于入场价顺向外侧时设为目标，否则持至止损或收盘 |

项目自定数值：HTF bias 代理、AM 窗口截断与前日 12 根池回看前缀、限价 12 根寿命与单挂单排队规则、最小风险 20 美分（`RISK_FLOOR`）、每天每股一笔（`traded_today`）。ICT 没给这些数值，每条在 [engine/ict_2022.py](../engine/ict_2022.py) docstring 中标注出处。成交当分钟按路径先后裁剪入场前价格，并同时计算 `high_first` 与 `low_first` 路径对照、记录歧义笔数（`ambiguous`）。

> 审计修复记录（2026-12-24）：初版 `engine/fangfangtu_ict.py` 存在命名命中 V15 冻结锁通配符、多单 MSS/FVG/止损写反（导致 599 笔多单 100% 在成交当分钟止损并刷出 182 笔幽灵盈利）、AM 窗口 bar 0–15 全盲、旧位移腿遮蔽新信号、管理变体空单 `fee_be`/`actual_risk` 写反、以及 `one_tick` 滑点未还原价格缩放等致命缺陷；二次复核又查出 `_simulate_day` 未在限价单过期前推进 `busy_through` 导致 146 个交易日发生跨单顺序倒挂与 143 个交易日过期后回拨时钟的前视泄露。上述问题已全部在 `engine/ict_2022.py` 中修复，并由 [tests/test_ict_2022.py](../tests/test_ict_2022.py) 的 15 项单元测试（含多空严格镜像、路径裁剪、单挂单禁叠单禁回拨、未来行情极端扰动因果测试、单变体空表落盘与滑点校验）验证，以下数据全部基于严格因果修复后的重跑结果。

## 七段回测（纯 ICT 2022 Model 与持仓管理变体）

沿用 V15 的七段面板（`july`、`history`、`bridge`、`november`、`early_nov`、`recent`、`validation`，合计 852 个交易日），三股日初等权、缺股留现金、单边佣金 0.03%、进出各加 1 美分滑点对照。

三个变体共享同一入场池（`find_setup` 与单挂单排队规则完全不变），只在 `execute` 的出场路径上逐层叠加阿布体系持仓管理，检验持仓管理能否让 ICT 追上 V15：

| 变体 | 管理层 | 语义 |
|---|---|---|
| `ICT` | 无（冻结纯版） | 止损、12 根目标位或收盘平仓 |
| `ICT_RUN` | 目标武装 + `fee_be` + `lost_ema` | 触及 Step 8 目标位（若无目标位则五分钟收盘浮盈 ≥ 1R）不平仓，武装 runner 并将止损抬至含费保本（V15.4 `fee_be`），随后以连续两根反向实体收破 EMA20 于五分钟开盘退出（V15 `lost_ema`）或持至收盘 |
| `ICT_RUN_EMA` | 再加 `actual_risk` | 在 `ICT_RUN` 基础上叠加 V15.1 `actual_risk`：入场后连续两根顺向强收盘且第二根收得更远、均优于成交价时，在五分钟边界将止损收紧至入场根以来完成线极值外一美分 |

### 分段组合净收益（三股等权复利）

| 段 | 笔数 | ICT 胜笔 | ICT 组合净收益 | ICT_RUN 组合净收益 | ICT_RUN_EMA 组合净收益 |
|---|---:|---:|---:|---:|---:|
| july | 13 | 4 | −0.398% | −0.578% | −0.477% |
| history | 774 | 343 | −6.381% | −9.344% | −9.868% |
| bridge | 198 | 69 | −7.213% | −5.715% | −5.854% |
| november | 4 | 1 | −0.079% | −0.079% | −0.079% |
| early_nov | 19 | 8 | **+0.918%** | **+1.069%** | **+1.072%** |
| recent | 20 | 11 | **+0.604%** | **+0.051%** | −0.013% |
| validation | 149 | 55 | −5.520% | −6.354% | −6.103% |

纯 `ICT` 在七段中仅 **两段为正**（`early_nov`、`recent`）、**五段为负**（`july`、`history`、`bridge`、`november`、`validation`）。

### 全七段同口径对照（V15 vs ICT 三变体）

下表严格对齐同一口径（三股等权组合复利与逐笔净和分列，不混比）：

| 口径（七段 852 交易日） | V15（阿布） | ICT（纯版） | ICT_RUN | ICT_RUN_EMA |
|---|---:|---:|---:|---:|
| 笔数 / 胜笔 | 34 / 9 | 1,177 / 491 | 1,177 / 513 | 1,177 / 483 |
| 胜率 | 26.5% | 41.7% | 43.6% | 41.0% |
| **三股等权组合毛收益** | +0.959% | +1.733% | −1.355% | −1.769% |
| **三股等权组合净收益（0.03%/边）** | **+0.308%** | −17.072% | −19.591% | −19.928% |
| 组合净值终值 | 1.0031 | 0.8293 | 0.8041 | 0.8007 |
| **组合最大回撤** | **0.921%** | 19.637% | 21.994% | 21.956% |
| **加 1 美分滑点组合净收益** | **+0.184%** | −20.206% | −22.630% | −22.954% |
| `low_first` 路径组合净收益（歧义笔数） | +0.308% (0) | −16.880% (40) | −19.105% (75) | −19.444% (75) |
| 逐笔毛和 | +2.882% | +5.531% | −3.641% | −4.935% |
| **逐笔净和** | **+0.941%** | −55.777% | −64.949% | −66.243% |

### 拆解与归因

1. **多空、时段与撮合体检（严格因果验证）。** 1,177 笔中做多 631 笔（53.6%）、做空 546 笔（46.4%），全部顺应前日 `bias`；AM 窗口 529 笔（44.9%）、PM 窗口 648 笔（55.1%）；初始止损当分钟即止损仅 11 笔（0.9%），初始止损净利为正笔数为 0；最大单笔实际止损风险占比严格 ≤ 0.500%。
2. **三只标的扣费后全负（纯 `ICT`）。**
   - `NVDA`：383 笔、155 胜（40.5%），单股复利净收益 −22.776%（逐笔净和 −25.432%，回撤 28.451%）；
   - `AAPL`：389 笔、160 胜（41.1%），单股复利净收益 −11.993%（逐笔净和 −12.497%，回撤 12.150%）；
   - `GOOGL`：405 笔、176 胜（43.5%），单股复利净收益 −16.631%（逐笔净和 −17.849%，回撤 22.962%）。
3. **毛收益微弱，高频佣金拖累叠加下午盘全线亏损。**
   - 去除挂单重叠前视后，纯 `ICT` 七段组合毛收益仅 **+1.733%**（逐笔毛和 +5.531%，胜率 41.7%），在 1,177 笔紧止损高频交易下，单边 0.03% 佣金吃掉近 19 个百分点，净收益跌至 **−17.072%**，加进出各 1 美分滑点进一步跌至 **−20.206%**；
   - 按窗口拆解：**AM 窗口**（529 笔，42.7% 胜）逐笔毛和 `+6.299%`、扣费后逐笔净和 **−17.858%**；**PM 窗口**（648 笔，40.9% 胜）连毛收益也为负（逐笔毛和 `−0.768%`、逐笔净和 **−37.920%**）；
   - 纯版缺少 V15 的净 1R 费用门槛（`cost_screen`），406 笔 `target` 止盈中有 23 笔目标距离过近（低于双边佣金）即使触及目标仍为净亏。
4. **为什么加持仓管理反而更差（`ICT` −17.07% → `ICT_RUN` −19.59% → `ICT_RUN_EMA` −19.93%）。**
   - 纯 `ICT` 出场分布：`stop` 596 笔（−219.74%）、`target` 406 笔（+134.29%）、`session_close` 175 笔（+29.67%）；
   - `ICT_RUN` 将 406 笔 `target` 止盈改为武装 runner，结果 **206 笔**利润全部回吐打至 `breakeven`（仅收 +0.42%，其中 1 笔因分钟开盘跳空略亏），虽然 `lost_ema`（79 笔，+41.11%）与增加的 `session_close`（296 笔，+113.26%，较纯版多 +83.60%）把超 1% 大单从 24 笔增至 35 笔，但新增趋势收益合计 `+124.71%` 仍低于放弃的 `target` 止盈 `+134.29%`，连组合**毛收益也从 +1.73% 翻负至 −1.36%**、净收益降至 −19.59%、回撤扩至 21.99%；
   - `ICT_RUN_EMA` 再叠加 `actual_risk` 后，有 126 笔触发收紧止损（−23.65%，初始 `stop` 从 596 笔降至 516 笔 / −187.46%），止损总额从 −219.74% 略降至 −211.12%，但同时震出部分盈利单（`lost_ema` + `session_close` 净和从 +154.37% 降至 +144.47%），组合毛收益进一步降至 −1.77%、净收益降至 −19.93%。

## 结论

1. **严格因果版 ICT 2022 Model 在美股三股日内数据上大幅输给 V15，且加持仓管理不仅追不上、反而连毛收益也翻负。** 纯 `ICT` 组合净收益 −17.072%（回撤 19.637%），`ICT_RUN` −19.591%，`ICT_RUN_EMA` −19.928%，全面落后于 V15 的 +0.308%（回撤 0.921%）。
2. **输因在于无背景门控的高频信号、紧止损高仓位的佣金侵蚀以及缺少净 1R 空间筛选。** 纯 `ICT` 毛收益仅 +1.733%（远不足以覆盖 1,177 笔交易的双边佣金），且大量震荡/非趋势行情令“第一目标后持仓奔跑”把已到手利润反吐给保本单。
3. **阿布体系的持仓管理无法孤立移植给无门控入场池。** `full_runner`、`lost_ema` 和 `actual_risk` 依赖 V15 前置筛选出的低频强趋势二次入场（34 笔）；套在 1,177 笔全量 ICT 信号上只会净损毛收益并放大回撤。

## 复现命令（简化外壳版）

引擎在 [engine/ict_2022.py](../engine/ict_2022.py)，七段输出在 `results/fft-ict/`（含纯版明细与全变体汇总 `*_variants_*.csv`）。

~~~sh
cd quant-backtest
.venv/bin/python -m pytest -q tests/test_ict_2022.py tests/test_fangfangtu_forward_paper.py
.venv/bin/python -m engine.ict_2022 --panel all --out results/fft-ict
~~~

---

## 严格蒸馏库版回测（`engine/ict_2022_library.py`，2026-12-24 追加）

上述 `engine/ict_2022.py` 亏至 −17.07% 的根因经取证查明并非 ICT 骨架本身失效，而是四处核心简化偏离了蒸馏库原意：强制每日单向 `bias`（无 Neutral 空仓态）、用 1 小时滚动极值代替未扫荡真实流动性池（PDH/PDL 与 3 根摆动点）、41.4% 的“MSS”实为单根反弹（`u − t = 1`）、缺少折价/溢价区与最小 R 门槛且 16.7% 信号把位移 K 线自身当目标位。

为此单独实现 [engine/ict_2022_library.py](../engine/ict_2022_library.py)（单元测试 [tests/test_ict_2022_library.py](../tests/test_ict_2022_library.py)，与 V15 冻结锁完全隔离），**100% 只遵循蒸馏库 `ict-workspace/concepts/` 规则**，零阿布/V15 规则、零任意 K 线跨度或美元止损下限常数：

| 步 | 严格蒸馏库规则 | 蒸馏库出处 |
|---|---|---|
| 1 日线偏向 | 已完成前序日线 3 根摆动点 + 日线 MSS + 日线 IOF；冲突或未建立时判 **Neutral 不做单** | [daily-bias.md](../../ict-workspace/concepts/25-htf-bias/daily-bias.md)、[swing-high.md](../../ict-workspace/concepts/01-market-structure/swing-high.md) |
| 2 NY 时段 | 2022 指数 AM（09:30–11:00）与 PM（13:30–15:55）；时段内挂单、允许时段外成交（EP18 48:30）；扫荡与 MSS 须在同一时段内（不跨午盘配对） | [killzone-times-table.md](../../ict-workspace/concepts/10-killzones/killzone-times-table.md) |
| 3 真实未扫池 | 动态维护 `unswept` 池（PDH/PDL + 未扫日线摆动点 + 未扫 M5 确认 3 根摆动点），被扫一次即置为已扫 | [liquidity-pool.md](../../ict-workspace/concepts/02-liquidity/liquidity-pool.md)、[liquidity-sweep.md](../../ict-workspace/concepts/02-liquidity/liquidity-sweep.md) |
| 4 真摆动点 MSS | 实体占振幅 ≥ 50% 的顺向位移 K 线（EP19 15:16）收盘严格突破最近前序已确认 3 根摆动点（STH/STL） | [mss.md](../../ict-workspace/concepts/01-market-structure/mss.md)、[displacement-definition.md](../../ict-workspace/concepts/09-displacement/displacement-definition.md) |
| 5 折价/溢价 FVG | 严格 3 根 wick-to-wick FVG，且入场边位于扫荡极值至位移高点交易区间（dealing range）的折价区（多 `< EQ`）/ 溢价区（空 `> EQ`） | [fair-value-gap.md](../../ict-workspace/concepts/06-fair-value-gaps/fair-value-gap.md)、[dealing-range.md](../../ict-workspace/concepts/05-pd-arrays/dealing-range.md)、[discount-array.md](../../ict-workspace/concepts/05-pd-arrays/discount-array.md) |
| 6 限价挂单 | 挂在 FVG 近边（单挂单不叠单）；**若成交前目标 DOL 池已被扫荡则自动撤单**（池被取走即不再是引力目标） | [ict-2022-model.md](../../ict-workspace/concepts/31-models/ict-2022-model.md)、[liquidity-pool.md](../../ict-workspace/concepts/02-liquidity/liquidity-pool.md) |
| 7 结构止损 | 1/2 号 K 线逆向极值外 2 美分（EP06 36:06、EP25 43:39），沿用仓库 0.5% 风险预算 `size()` 同口径定仓 | [stop-placement-by-pd-array.md](../../ict-workspace/concepts/32-risk-management/stop-placement-by-pd-array.md) |
| 8 对向 DOL 目标与分批 | 取入场顺向外侧最近未扫对向流动性池：`ICT_LIB_1R`（≥ 1:1 R，Vol.01 41:51）、`ICT_LIB_2R`（≥ 2:1 R，Primer 17:17）、`ICT_LIB_PARTIAL`（≥ 2:1 R，1R 平半仓→保本→余仓至 DOL） | [draw-on-liquidity.md](../../ict-workspace/concepts/02-liquidity/draw-on-liquidity.md)、[r-multiple.md](../../ict-workspace/concepts/32-risk-management/r-multiple.md)、[partial-takes.md](../../ict-workspace/concepts/32-risk-management/partial-takes.md) |

### 七段同口径对照（V15 vs 简化版 ICT vs 严格蒸馏库版 ICT）

| 口径（七段 852 交易日） | V15（阿布） | 简化版 ICT | **ICT_LIB_1R** | **ICT_LIB_2R** | ICT_LIB_PARTIAL |
|---|---:|---:|---:|---:|---:|
| 笔数 / 胜笔 | 34 / 9 | 1,177 / 491 | **36 / 18** | **35 / 14** | 35 / 17 |
| 胜率 | 26.5% | 41.7% | **50.0%** | 40.0% | 48.6% |
| **三股等权组合毛收益** | +0.959% | +1.733% | **+1.146%** | +1.140% | +0.607% |
| **三股等权组合净收益（0.03%/边）** | +0.308% | −17.072% | **+0.478%** | **+0.487%** | −0.043% |
| **组合最大回撤** | 0.921% | 19.637% | **0.678%** | 0.779% | **0.545%** |
| **加 1 美分滑点组合净收益** | +0.184% | −20.206% | **+0.364%** | **+0.372%** | −0.157% |
| `low_first` 路径组合净收益（歧义笔数） | +0.308% (0) | −16.880% (40) | **+0.478% (0)** | **+0.487% (0)** | −0.043% (1) |
| **剔除最大单笔盈利后组合净收益** | −0.291% | — | **+0.133%** | −0.388% | −0.526% |
| 逐笔净和 | +0.941% | −55.777% | **+1.439%** | **+1.476%** | −0.123% |

### 分段与维度拆解

| 段 | 笔数（1R / 2R） | ICT_LIB_1R 组合净收益 | ICT_LIB_2R 组合净收益 | ICT_LIB_PARTIAL 组合净收益 |
|---|---:|---:|---:|---:|
| july | 0 / 0 | +0.000% | +0.000% | +0.000% |
| history | 23 / 22 | **+0.286%** | **+0.579%** | +0.102% |
| bridge | 6 / 6 | **+0.098%** | **+0.086%** | −0.032% |
| november | 0 / 0 | +0.000% | +0.000% | +0.000% |
| early_nov | 0 / 0 | +0.000% | +0.000% | +0.000% |
| recent | 2 / 2 | **+0.259%** | **+0.259%** | +0.151% |
| validation | 5 / 5 | −0.165% | −0.435% | −0.264% |

- **`ICT_LIB_1R` 全面均衡**：三只标的扣费后全部为正（NVDA 13 笔 +0.956%、AAPL 13 笔 +0.120%、GOOGL 10 笔 +0.342%），多空双正（多 16 笔 +0.465%、空 20 笔 +0.975%），AM/PM 双正（AM 8 笔 +1.335%、PM 28 笔 +0.105%），且剔除最大单笔盈利（2024-04-16 NVDA 多单 +1.033%）后组合净收益仍维持 **+0.133%**（V15 剔除最大单后转负至 −0.291%）。在 V15 亏损的 `history`（−0.580%）与 `bridge`（−0.110%）两段上，`ICT_LIB_1R` 与 `ICT_LIB_2R` 均为正收益。
- **`ICT_LIB_PARTIAL` 印证了与 V15.4 相同的规律**：1R 平半仓 + 保本确实把回撤压到最低（0.545%），但同时切掉了 2R+ 尾部大赢家的一半收益（组合净收益从 `ICT_LIB_2R` 的 +0.487% 降至 −0.043%）。
- **严格因果校验**：对全部七段 × 三变体的全部 106 笔成交（其中 79 笔在收盘前平仓）执行了 **158 次** `exit_time` 后 ±15% 极端未来价格替换重放，**0 处泄露**。
- **边界与局限**：与 V15 一样，35–36 笔仍是小样本，`validation` 段（5 笔）为负（−0.165% / −0.435%），且稀疏缺股样本 `extra` 因日期不连续无法形成多日日线结构（0 笔成交）。结果足以推翻“ICT 2022 在美股日内必然大亏”的旧判断，但同样不足以证明长期实盘稳定盈利，仍需冻结后前瞻样本检验。

### 复现命令（严格蒸馏库版）

输出写至 `results/fft-ict-lib/`：

~~~sh
cd quant-backtest
.venv/bin/python -m pytest -q tests/test_ict_2022_library.py tests/test_fangfangtu_forward_paper.py
.venv/bin/python -m engine.ict_2022_library --panel all --out results/fft-ict-lib
~~~
