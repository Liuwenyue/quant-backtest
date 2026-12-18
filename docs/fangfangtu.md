# 方方土的十根线突破反手回测

[V1 至 V6 三股回测与风险对照](fangfangtu-versions.md)

[扩样回测 · 29,227 笔新增交易、等权组合净值与成本分析](fangfangtu-expanded.md)

按《踏上交易之路》第 5 课[03:33 的突破示例](https://www.youtube.com/watch?v=V0za4BdLtE0&t=213s)和[04:08 的反手说明](https://www.youtube.com/watch?v=V0za4BdLtE0&t=248s)整理。依据公开中文转写，原片音画尚未全程复核。讲者用这个例子讨论仓位与连续亏损。本次只测试这一条规则。

## 默认股票池与复现

默认股票池为 NVDA、AAPL、GOOGL。谷歌只选一个股类，三只股票每日等权。交易规则、数据源和费用与扩样回测相同。2022-08-02 至 2024-08-19 的 7,097 笔交易组合扣费后为 −80.35%，2026-11-30 至 2026-12-17 的 182 笔为 −1.34%。两段行情分别按日复利，均复用已有样本。

在仓库根目录安装 README 所列依赖并激活虚拟环境后运行以下命令。三股输出位于 results/fft-tech。近期组使用 --panel recent，Yahoo 分钟数据过期后需要本地缓存。

~~~sh
python -m pip install pyarrow==20.0.0
python -m engine.fangfangtu_expand --panel history
~~~

## 旧快照存档

以下旧报告保留原始统计。仓库自带的快照只有 NVDA 属于当前股票池，以下命令仅运行 NVDA。

~~~sh
python -m engine.fangfangtu --out results/fft-tech-bundled
python -m pytest
~~~

每个标的输出三份 CSV。trades 记录逐笔时间、方向、停止单触发价、成交价、退出原因和收益。days 记录逐日净收益、歧义分钟数与异常标记。summary 给出汇总及敏感性分析。CSV 的收益字段均为小数，终端按百分数展示。终端同时输出原文件 SHA-256。重复运行会覆盖指定输出目录中同名的报告。

## 交易规则和本次假设

- 课堂示例是上破此前十根最高价买入，下破最低价卖空，反向触发时平仓并反手。
- 本次选用 5 分钟周期，每个纽约交易日 09:30 重新预热。10:20 开始，每隔 5 分钟根据此前已完成的 50 根分钟线更新上下界，在接下来的 5 分钟内维持不变。价格比较前按 0.0001 美元精度处理，触发价取严格高于或低于边界的最近整美分。
- 在 1 分钟线上检查预挂单。开盘越过触发价时按开盘价成交，否则触及时按触发价成交。相同方向忽略，反向触发收取平旧仓和开新仓两次费用。每个方向每分钟至多触发一次。同分钟两端都触及时优先考虑开盘跳空，否则分别重放先高和先低的顺序。两份样本均无此歧义。交易时间均标分钟起点。
- 独立策略不加仓，无固定止盈、当日笔数上限或事件过滤。按纽约交易所日历，在收市前最后一分钟的收盘价清仓。11 月 27 日按 12:59 那根线退出，排除 13:00 附加记录。缺分钟、重复时间或混合快照均报错。整日缺失需另行核对。
- 沿用仓库每边 0.03% 的简化佣金模型。主结果假设无额外滑点，另算进出各不利 0.01 美元。忽略借券成本与可借数量、成交深度和延迟。读原始 OHLC，成交量及带有未来信息的异常判断均不参与下单。单笔收益按方向乘以价格变动比例，再减两边佣金。按固定名义本金加总。回撤为从零开始累计的平仓净收益相对前峰的最大回落，单位为百分点，不含未实现损益。

## 仓库数据上的结果

| 样本 | 交易日 | 盈利笔数 / 总笔数 | 胜率 | 毛收益合计 | 净收益合计 | 单笔净均值 | 平仓回撤（百分点） |
|---|---:|---:|---:|---:|---:|---:|---:|
| NVDA 2026-11-02 至 11-27 | 19 | 33 / 81 | 40.74% | +11.72% | +6.86% | +0.0847% | 14.22 |
| AAOI 2026-11-17 至 11-27 | 8 | 14 / 33 | 42.42% | +4.23% | +2.25% | +0.0681% | 7.26 |

| 净收益合计 | 每边多付 1 美分 | 去掉最大盈利一笔 | 两项同时施加 |
|---|---:|---:|---:|
| NVDA | +5.89% | +0.05% | −0.92% |
| AAOI | +0.57% | −6.08% | −7.70% |

NVDA 最大盈利是 11 月 20 日 14:09 以 135.08 做空，日终约 125.79 平仓，净赚 6.82%。AAOI 最大盈利是 11 月 25 日 11:55 以 33.61 做多，15:32 以 36.43 反手，净赚 8.33%。去掉最大盈利只用于检查集中程度，保持其余交易不变。不能据此推算实际暂停交易的效果。

NVDA 前 10 日净合计 −0.24%，后 9 日 +7.10%。多单 −6.51%，空单 +13.37%。剔除含异常尖峰的 11 月 10 日，剩余 77 笔合计 +6.19%。AAOI 未满 10 个交易日，未拆分。时段重叠且样本很短，两组结果不能视为独立的长期验证。此次没有按收益调参。策略保留原项目的历史基准，未连接下单接口。

## Reproduction notes

The archived study used both bundled snapshots. The bundled CLI now selects NVDA only. The expanded CLI selects NVDA, AAPL and GOOGL. Stops are at the next whole cent outside the range. The first election is possible at 10:20 New York time. An adverse gap fills at the open. Opposite signals reverse, and the last regular minute closes the position. Each fill costs 3 bps. The tables sum simple returns and measure drawdown at closed trades in percentage points. Both samples turn negative under one cent of adverse slippage per fill and removal of the largest winning trade. The samples overlap and are too short to establish robustness.
