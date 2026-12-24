# ICT 2022 Model · 独立策略回测

把 The Inner Circle Trader 的 2022 Model 做成独立策略，跑在 quant-backtest 的冻结面板上，与阿布体系的 V15 对照。骨架来自 [ict-workspace concepts/31-models/ict-2022-model.md](../ict-workspace/concepts/31-models/ict-2022-model.md) 的八步，引擎实现见 [engine/fangfangtu_ict.py](../engine/fangfangtu_ict.py)。阿布管线不动，只复用共享件（K 线聚合、分钟 tape、仓位、费用、曲线）。

## 八步骨架与引擎落点

| 步 | ICT 原话 | 引擎实现 |
|---|---|---|
| 1 HTF bias | 「bias is bearish and we're looking at a daily chart」（EP18 07:49） | 前一个完整交易日的收盘对开盘方向（`run_panel` 的 `bias`），日内数据无 D/W 图，这是唯一可行的代理 |
| 2 NY 窗口 | indices AM「8 30 to 11 o'clock」（EP17 25:38）、PM「1 30 to 4」（EP41 05:53） | 信号收盘落在第 0–17 根（09:30–11:00，AM 窗口在开盘处截断）或第 48–77 根（13:30–16:00） |
| 3 扫荡 | 「price runs above an old high then it breaks down」（EP06 15:14） | 扫荡 bar 的影线穿过前十二根池（`find_setup` Step 3） |
| 4 MSS | 「displacement with the energetic move take out a short term low」（EP24 33:30） | 四根内出现 `good_signal` 阴线收过扫荡 bar 低点（Step 4） |
| 5 FVG | 「if there isn't one there you don't have a trade」（EP06 23:55） | 三根 K 线失衡，位移 K 线为中间根，缺口在一号 K 线高点与三号 K 线低点之间（Step 5） |
| 6 限价入场 | 「limit order in to sell short right at that price」（EP18 32:47） | 限价单挂在三号 K 线的 Facing 极值（FVG 近边），挂 12 根后撤（Step 6、`ORDER_LIFE`） |
| 7 止损 | 「one tick two ticks above that」（EP25 43:39） | 创建 FVG 的一号 K 线（swing high）外两美分，多空同一参考（Step 7） |
| 8 目标 | 「partials internal range external range your trade」（EP06 45:41） | 信号前十二根的最高/最低 old pool，在入场价外侧才作目标（Step 8），否则持到止损或收盘 |

项目自定数值：HTF bias 代理、AM 窗口截断、限价 12 根寿命、最小风险 20 美分（`RISK_FLOOR`）、每天每股一笔（`traded_today`）。ICT 没给这些数字，每条在 `engine/fangfangtu_ict.py` 的 docstring 里标注出处。

## 七段回测

沿用 V15 的七段面板（july、history、bridge、november、early_nov、recent、validation），三股日初等权，单边佣金 0.03%，一美分滑点对照。

| 段 | 笔数 | 胜 | 净 |
|---|---:|---:|---:|
| july | 6 | 1 | −0.045% |
| history | 398 | 131 | +0.438% |
| bridge | 114 | 31 | −0.642% |
| november | 4 | 0 | −0.218% |
| early_nov | 5 | 3 | +0.003% |
| recent | 9 | 2 | −0.262% |
| validation | 94 | 20 | −0.580% |

七段合计 630 笔、188 胜、胜率 29.8%，逐笔净和 −3.90%，组合净值终值 0.987、最大回撤 2.15%。

按股票：NVDA 199 笔 +4.29%（41.2% 胜率）独赢，AAPL 207 笔 −3.20%，GOOGL 224 笔 −4.99%。按方向：599 笔做多 −6.11%，31 笔做空 +2.21%。按出场：623 笔止损 −11.78%，5 笔收盘 +6.69%，2 笔目标 +1.19%。

## 与 V15 的对照

| 维度 | V15（阿布） | ICT 2022 Model |
|---|---|---|
| 笔数 | 34 | 630 |
| 胜率 | 26.5% | 29.8% |
| 净收益 | +0.308% | −3.90% |
| 最大回撤 | 0.921% | 2.15% |
| 大赢家来源 | `full_runner` 第一目标后全仓持趋势 | 纯 hold-to-close（5 笔 session_close） |
| 入场 | 二次入场（H1→失败→H2）加多层背景门 | 扫荡加 MSS 加 FVG 限价 |
| 持仓管理 | actual_risk、lost_ema、fee_be | 无，止损或目标或收盘 |

两套策略形态相同：紧止损小亏累积加少数大赢家。差异在大赢家机制，V15 的全仓持趋势制造了 +1.80%、+1.60% 的尾部，ICT 的纯 hold-to-close 只有两笔超过 1%。ICT 的 630 笔里 97% 在成交当分钟触发止损（FVG 近边入场加位移 K 线外止损的结构性结果），靠紧止损的小亏和少数持仓大赢家维持，history 段转正但其余六段为负。

## 结论

ICT 2022 Model 在美股三股日内数据上不优于阿布体系。六段负一段正，组合净值 0.987。NVDA 独赢说明模型对高波动趋势股有效，AAPL/GOOGL 的负收益说明 bias 代理（前日收盘方向）在震荡日失效。八步骨架原样落地，没有加阿布体系的背景门和持仓管理，这是「单独策略」的定义，也是它输给 V15 的原因。如果给 ICT 策略加上 V15 的 `full_runner` 或背景门，就变成 hybrid，不再是纯 ICT。

引擎冻结在 `engine/fangfangtu_ict.py`，七段输出在 `results/fft-ict/`。复现命令见下。

## 持仓管理变体（2026-12-24 追加）

用户问「给 ICT 加持仓管理能不能追上 V15」。三个变体共享同一入场池（`find_setup` 不动），只在 `execute` 的出场路径上加管理层，逐层累加：

| 变体 | 管理层 | 语义 |
|---|---|---|
| `ICT` | 无 | 冻结纯版，止损、十二根目标或收盘 |
| `ICT_RUN` | fee_be + lost_ema | 浮盈满 1R 后止损抬至含费保本（V15.4 `fee_be`）；连续两根反向实体收破 EMA20 退出（V15 `lost_ema`） |
| `ICT_RUN_EMA` | 再加 actual_risk | 两根连续顺向强收盘且第二根收得更远、均在成交价顺向侧后，止损收紧至入场根以来完成线极值外一美分（V15.1 `actual_risk`） |

`--variants` 参数控制跑哪些，默认三个全跑。`ICT` 的逐笔输出照旧写 `results/fft-ict/`，变体只在内存里汇总。

### 七段结果

| 段 | ICT | ICT_RUN | ICT_RUN_EMA |
|---|---:|---:|---:|
| history | +0.438% | +0.423% | **+0.493%** |
| bridge | −0.642% | −0.642% | −0.642% |
| validation | −0.580% | −0.571% | −0.481% |
| recent | −0.262% | −0.208% | −0.208% |
| july | −0.045% | −0.045% | −0.045% |
| early_nov | +0.003% | +0.003% | +0.003% |
| november | −0.218% | −0.218% | −0.218% |

| 口径 | ICT | ICT_RUN | ICT_RUN_EMA | V15 |
|---|---:|---:|---:|---:|
| 笔数 / 胜 | 630 / 188 | 630 / 191 | 630 / 191 | 34 / 9 |
| 胜率 | 29.8% | 30.3% | 30.3% | 26.5% |
| 逐笔净和 | −3.90% | −3.75% | −3.27% | +0.308% |
| 组合净值（分段乘积） | 0.987 | 0.987 | 0.989 | — |
| 拼接最大回撤 | 2.15% | 2.10% | 1.94% | 0.921% |

出场归因：ICT 623 笔止损、5 笔收盘、2 笔目标。两个管理变体都是 621 笔 runner_stop、5 笔 lost_ema、4 笔 session_close，target 出场消失（目标位变成 runner 的途经点而非终点）。

按股票（ICT_RUN_EMA）：NVDA 199 笔 +5.42%（纯版 +4.29%），AAPL 207 笔 −3.87%，GOOGL 224 笔 −4.82%。按方向：599 笔顺 bias −6.11%，31 笔逆 bias +2.84%（纯版 +2.21%）。

### 为什么追不上

管理层只在浮盈满 1R 后才起作用，而 ICT 的结构性止损让绝大多数交易根本到不了 1R。history 段 398 笔里只有 12 笔（3%）最大顺向浮盈达到 1R，623/630 笔在成交当分钟或几分钟内触发止损。V15 的大赢家机制（`full_runner` 第一目标后全仓持趋势）依赖的是「二次入场确认后趋势延续」这个前提，ICT 的 FVG 近边入场加位移 K 线外止损在结构上先止掉了大部分仓位，runner 还没有机会武装交易就死了。

actual_risk 那层第一版实现用「单根收盘过 1R」武装加「上一根极值」跟踪，把 2024-05-01 NVDA 的 +2.9% 大赢家在 +0.34% 砍掉，history 段从 +0.438% 掉到 −1.080%。改成 V15.1 原口径（两根连续顺向强收盘、第二根收得更远、均在成交价顺向侧，收紧至入场根以来完成线极值外一美分）后回到 +0.493%。这个修正是本轮唯一改变结论的改动。

### 结论

持仓管理给 ICT 带来边际改善（逐笔净和 −3.90% → −3.27%，回撤 2.15% → 1.94%，NVDA +4.29% → +5.42%），但追不上 V15 的 +0.308%。差距不在管理层本身，在入场结构：V15 的 34 笔是背景门筛过的高质量二次入场，ICT 的 630 笔是无门控的全量信号。给 ICT 加持仓管理等于给紧止损系统装趋势尾巴，尾巴够不着。要追上 V15 得改入场（加背景门或减少信号频率），那就不是纯 ICT 了。

复现命令（三个变体全跑，`ICT` 的逐笔输出写 `results/fft-ict/`）：

~~~sh
.venv/bin/python -m engine.fangfangtu_ict --panel all --out results/fft-ict
~~~
