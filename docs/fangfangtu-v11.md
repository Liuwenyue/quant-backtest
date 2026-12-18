# 方方土价格行为 V11 · 二次入场与分批退出

**建议保留 V10.4 作为研究基准。** V11.6 让三股等权组合的收盘回撤变小，但 515 日历史段的净亏损扩大了 0.388 个百分点。151 日桥接段转正，去掉两版共有的最大赢家后，两版都亏。新增 14 日没有 V11.6 成交，无法验证盈利能力。

## 三股回测

每段独立复利，表中为累计净收益。单股以自身日初额度计算，组合每天各分配三分之一，缺数据或空仓的份额保留现金。单边佣金 0.03%，末列额外按进出各滑 1 美分。最大回撤按每日收盘净值计算，盘中可能更大。“—”表示无成交，对应现金收益为零。

|样本|标的|V10.4|V11.6|成交数变化|V11.6 胜笔|原回撤|新回撤|V11.6 加滑点|
|---|---|---:|---:|---:|---:|---:|---:|---:|
|历史 515 日|NVDA|2.222%|-0.010%|27 → 14|5|1.614%|1.263%|-0.129%|
|历史 515 日|AAPL|-0.512%|-0.260%|7 → 1|0|0.514%|0.260%|-0.272%|
|历史 515 日|GOOGL|-2.060%|-1.268%|14 → 5|0|2.060%|1.268%|-1.363%|
|历史 515 日|等权组合|-0.124%|-0.512%|48 → 20|5|0.935%|0.798%|-0.587%|
|桥接 151 日|NVDA|0.233%|0.967%|16 → 12|3|1.757%|1.265%|0.789%|
|桥接 151 日|AAPL|-0.717%|-0.389%|6 → 4|1|0.717%|0.389%|-0.425%|
|桥接 151 日|GOOGL|-1.032%|-0.146%|8 → 3|1|1.051%|0.204%|-0.180%|
|桥接 151 日|等权组合|-0.500%|0.148%|30 → 19|5|0.915%|0.452%|0.067%|
|补充 143 日|NVDA|-1.642%|-1.325%|11 → 8|1|1.870%|1.554%|-1.427%|
|补充 143 日|AAPL|0.333%|-0.519%|6 → 3|0|0.397%|0.519%|-0.539%|
|补充 143 日|GOOGL|-1.764%|-0.879%|10 → 5|0|1.764%|0.879%|-0.915%|
|补充 143 日|等权组合|-1.027%|-0.907%|27 → 16|1|1.027%|0.907%|-0.960%|
|新增 14 日|NVDA|—|—|0 → 0|0|—|—|—|
|新增 14 日|AAPL|-0.159%|—|1 → 0|0|0.159%|—|—|
|新增 14 日|GOOGL|—|—|0 → 0|0|—|—|—|
|新增 14 日|等权组合|-0.053%|—|1 → 0|0|0.053%|—|—|
|11 月末 5 日|NVDA|—|—|0 → 0|0|—|—|—|
|11 月末 5 日|AAPL|-0.074%|—|1 → 0|0|0.074%|—|—|
|11 月末 5 日|GOOGL|—|—|0 → 0|0|—|—|—|
|11 月末 5 日|等权组合|-0.025%|—|1 → 0|0|0.025%|—|—|
|近期 14 日|NVDA|0.893%|0.940%|3 → 3|2|0.141%|0.141%|0.898%|
|近期 14 日|AAPL|—|—|0 → 0|0|—|—|—|
|近期 14 日|GOOGL|-0.369%|-0.177%|2 → 1|0|0.369%|0.177%|-0.183%|
|近期 14 日|等权组合|0.174%|0.254%|5 → 4|2|0.111%|0.059%|0.238%|

## 如何执行

继承 [V10.4](fangfangtu-v10.md) 的开盘方向、完整 15/60 分钟周期、持续方向（Always In）、高潮过滤，以及扣成本后的空间约束。没有启用 V10.5 的短线与波段切换，成交表的 style 仅供观察。仍按[二次入场](fangfangtu-timing.md)执行，第一次上破尝试失败并跌破其前一根低点后，等合格的 5 分钟信号线收完，买入触发价为信号高点向上取整至美分再加 1 美分，只在下一根 5 分钟内有效。保护价先被击穿即取消，跳空越过触发价按开盘成交。空头镜像。每笔按单股额度 0.5% 风险预算估算仓位，上限为该股额度，跳空可能超出预算。

下列数值阈值由研究者设定，课程出处来自第三方转写索引，未逐期核对原片，不能视作讲者逐笔规则。A 为信号前 12 根 5 分钟线的平均高低差。以下用多头说明。

|步骤|新增规则与参考|历史组合|桥接组合|
|---|---|---:|---:|
|V10.4|原基准|−0.124%|−0.500%|
|V11.1|[两段回调](https://www.youtube.com/watch?v=a3XBfMSRC0E&t=226s)。首次尝试前一根低点为锚点。此前两根高点到锚点、锚点到首次尝试至失败前的反弹峰、反弹峰到失败以来低点，三段均至少 0.5A。|−0.124%|−0.500%|
|V11.2|[区间中线](https://www.youtube.com/watch?v=iBdMSwiyuRQ&t=2859s)。区间内买入触发价最多到下方三分之一边界。|−0.145%|−0.237%|
|V11.3|[首次回踩](https://www.youtube.com/watch?v=TiMLdsSd3yo&t=69s)。EMA20 当天首根收盘初始化。连续 6 根最低价在均线上方后，首次触及或跌破算一次，连续触及不重复计数，再次分离 6 根重置。区间外有回踩时，最多两次且信号收回均线上方。用 6 根替代课程所举的 20 根，放宽了强趋势定义。|−0.726%|+0.072%|
|V11.4|宽通道无同向持续趋势时，要求[微型双底](https://www.youtube.com/watch?v=QwnAatdZvWQ&t=250s)或[未回补缺口](https://www.youtube.com/watch?v=B9RCf6aAO-4&t=877s)。两底相差最多 0.25A，反弹至少 0.5A。缺口要求最近 12 根内有强阳线收破此前 6 根最高点，之后至少一根，所有低点严格高于突破位。|−0.251%|+0.079%|
|V11.5|无同向持续趋势且无缺口时，要求信号收盘高于锚点。用价格收复近似[追空受困](https://www.youtube.com/watch?v=i0u_I3VQKKc&t=1835s)，没有真实对手方持仓信息。|−0.481%|+0.136%|
|V11.6|保留[分批与波段仓](https://www.youtube.com/watch?v=C-THGQg5BME&t=1212s)。兑现一半后保本并跟踪已确认的三根线转折。已在中线减半、尚未触达最终目标时，若强阴线收回中线下方，下一根开盘退出。既有退出信号优先，跳空穿止损按开盘价止损。|−0.512%|+0.148%|

## 哪些交易改变了结果

- **515 日**。48 笔减少到 20 笔。按首次拦截原因，区间位置挡掉 3 胜 2 负，均线挡掉 5 胜 4 负，宽通道形态挡掉 2 胜 8 负，锚点收复挡掉 1 胜 3 负。2024-01-09 NVDA 10:50 的基准多单净赚 1.799%，首次回踩未站回均线，随后也不满足宽通道形态。仅去掉均线限制无法恢复此单。V11.6 即使免佣仍亏 0.126%。
- **151 日**。30 笔减少到 19 笔，11 笔全是亏损单，保留全部 5 笔赢家。2025-01-28 NVDA 多单两版均赚 2.257%（单股额度）。保持其他成交不变，移除这笔后组合分别为 −1.243% 和 −0.599%。过滤带来的相对改善还在，绝对盈利消失。
- **分批后退出**。六段 V11.5 与 V11.6 配对仅 3 笔净收益不同，按单股额度分别是 2022-12-12 NVDA −0.094、2024-10-08 GOOGL +0.038、2026-12-04 NVDA +0.047 个百分点。第一笔 11:00 在 171.31 减半，余仓由 13:04 的 171.41 改为 11:15 的 171.09。收益变化主要来自筛选入场。
- **逐项对照**。V11_only1 至 V11_only6 每次只给 V10.4 加一项。单加均线过滤的历史与桥接收益为 −0.705%、−0.192%，单加宽通道形态为 −0.006%、−0.233%。两段同时改善的形态过滤仍未实现两段盈利。V7 留作引擎核验，V11_cross 要求限价被严格越过。六段 V11.6 组合换为严格越价或把分钟内先高后低改为先低后高，净收益未变。分钟线仍无法反映真实成交顺序、排队、延迟、借券成本或最低佣金。
- **不确定性**。按周配对有放回重抽 10,000 次，种子 7。V11.6 减 V10.4 累计净收益差的第 2.5 至 97.5 百分位，历史 108 周为 [−2.188, +0.965]，桥接 32 周为 [+0.247, +1.106] 个百分点。未修正跨周相关、重复试验与样本选择偏差。

## 数据与复现

[上一轮](fangfangtu-v10.md)已使用过五段数据。历史 2022-08-02 至 2024-08-19 共 515 日，NVDA、AAPL、GOOGL 完整日为 514、512、513。桥接 2024-08-20 至 2025-03-27 共 151 日，完整日为 144、139、143。剔除不合格股票日且中断前日水平。补充 2025-03-28 至 2026-09-28 事后从 377 日筛出三股共同完整的 143 日，仅用于诊断。Yahoo 两段分别是 2026-11-20 至 11-27 和 11-30 至 12-17。

本轮新增 [Marilux](https://huggingface.co/datasets/marilux-data/us-stocks-1min-daily-bars-sample/tree/50e8505e4189485211db93533fe9049ac50a7da2/minute) 的 2026-11-02 至 11-19，[三股均完整 14 日](fangfangtu-results/early_nov_v11_coverage.csv)。复权参考价与实际一美分网格可能有差异。V10.4 仅成交 11 月 2 日 AAPL 一笔，V11.4 起被拦截，无法独立验证改进。[2022 上半年](fangfangtu-results/2022h1_v11_excluded.csv) 按桥接同源快照检查，GOOGL 缺 6,746 分钟，0/124 日完整，未达到每股 90% 要求，未回测。

macOS / Linux 在仓库根目录安装 README 依赖和 pyarrow==20.0.0。首次获取历史、桥接、补充及新增段需联网下载约 3 GiB。Yahoo 短期历史过期后需将匹配 SHA-256 的 15 份 JSON 放入 results/fft-cache。both 指历史及近期。

~~~sh
set -e
for panel in both bridge validation early_nov november; do
  .venv/bin/python -m engine.fangfangtu_compare --v11 --panel "$panel"
  .venv/bin/python -m engine.fangfangtu_audit --panel "$panel" --out results/fft-v11
  .venv/bin/python -m engine.fangfangtu_diagnostics --panel "$panel" --out results/fft-v11
done
.venv/bin/python -m pytest -o addopts='' -q tests/test_fangfangtu_v11.py
~~~

独立审计从原始分钟线核对条件、挂单、主路径成交和汇总。六段合计 6,475 条候选记录、2,035 条订单、1,581 笔成交、360 行汇总，包括各版本重复交易机会。旧版五段重跑输出逐文件一致，V11 中 V10.4 的原订单、成交、日净值和汇总字段与旧版逐项一致。CSV 收益为小数。配对键为日期、股票、方向与挂单起始时间，first_rejection 记录第一条未通过的过滤规则，runner_delta 为 V11.6 减 V11.5 的单笔收益差。

|样本|15 组对照|V11.6|逐项筛选|成交配对|集中度与抽样|
|---|---|---|---|---|---|
|历史 515 日|[汇总](fangfangtu-results/history_v11_summary.csv)|[成交](fangfangtu-results/history_v11_trades.csv)|[过滤](fangfangtu-results/history_v11_gates.csv)|[配对](fangfangtu-results/history_v11_paired_trades.csv)|[诊断](fangfangtu-results/history_v11_diagnostics.csv)|
|桥接 151 日|[汇总](fangfangtu-results/bridge_v11_summary.csv)|[成交](fangfangtu-results/bridge_v11_trades.csv)|[过滤](fangfangtu-results/bridge_v11_gates.csv)|[配对](fangfangtu-results/bridge_v11_paired_trades.csv)|[诊断](fangfangtu-results/bridge_v11_diagnostics.csv)|
|补充 143 日|[汇总](fangfangtu-results/validation_v11_summary.csv)|[成交](fangfangtu-results/validation_v11_trades.csv)|[过滤](fangfangtu-results/validation_v11_gates.csv)|[配对](fangfangtu-results/validation_v11_paired_trades.csv)|[诊断](fangfangtu-results/validation_v11_diagnostics.csv)|
|新增 14 日|[汇总](fangfangtu-results/early_nov_v11_summary.csv)|[成交](fangfangtu-results/early_nov_v11_trades.csv)|[过滤](fangfangtu-results/early_nov_v11_gates.csv)|[配对](fangfangtu-results/early_nov_v11_paired_trades.csv)|[诊断](fangfangtu-results/early_nov_v11_diagnostics.csv)|
|11 月末 5 日|[汇总](fangfangtu-results/november_v11_summary.csv)|[成交](fangfangtu-results/november_v11_trades.csv)|[过滤](fangfangtu-results/november_v11_gates.csv)|[配对](fangfangtu-results/november_v11_paired_trades.csv)|[诊断](fangfangtu-results/november_v11_diagnostics.csv)|
|近期 14 日|[汇总](fangfangtu-results/recent_v11_summary.csv)|[成交](fangfangtu-results/recent_v11_trades.csv)|[过滤](fangfangtu-results/recent_v11_gates.csv)|[配对](fangfangtu-results/recent_v11_paired_trades.csv)|[诊断](fangfangtu-results/recent_v11_diagnostics.csv)|
