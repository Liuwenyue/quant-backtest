# 方方土价格行为 V12 · 按行情筛选二次入场

**暂时保留 V10.4 作为研究基准。** V12.3 在历史段亏损 0.440%，即使免佣仍亏 0.094%。桥接段赚 0.015%，每边多付 1 美分滑点就亏 0.054%。七段主版共 48 笔、12 胜，盈利全部来自 NVDA（12/31）。AAPL 为 0/7，GOOGL 为 0/10。样本不足以说明三股能稳定盈利。

## 分段净收益

各段独立复利，不年化。组合每天给每只股票分配三分之一，空仓与缺数据的份额留现金。单股按自身额度计收益，每笔风险预算 0.5%，仓位不超过单股额度，跳空可能超出预算。单边佣金 0.03%。回撤取每日收盘净值的最大回撤，盘中可能更大。末列额外按进出各滑 1 美分。无成交的现金收益为零，以“—”表示。

|样本|标的|V10.4|V11.6|形态基准|V12.3|胜笔/成交|回撤|加滑点|
|---|---|---:|---:|---:|---:|---:|---:|---:|
|历史 515 日|NVDA|+2.222%|-0.010%|+1.478%|+0.060%|6/13|0.840%|-0.056%|
|历史 515 日|AAPL|-0.512%|-0.260%|-0.538%|-0.260%|0/1|0.260%|-0.272%|
|历史 515 日|GOOGL|-2.060%|-1.268%|-0.954%|-1.123%|0/4|1.123%|-1.197%|
|历史 515 日|等权组合|-0.124%|-0.512%|-0.006%|-0.440%|6/18|0.726%|-0.508%|
|桥接 151 日|NVDA|+0.233%|+0.967%|+0.785%|+0.999%|4/11|1.099%|+0.837%|
|桥接 151 日|AAPL|-0.717%|-0.389%|-0.462%|-0.624%|0/3|0.624%|-0.650%|
|桥接 151 日|GOOGL|-1.032%|-0.146%|-1.032%|-0.343%|0/2|0.343%|-0.363%|
|桥接 151 日|等权组合|-0.500%|+0.148%|-0.233%|+0.015%|4/16|0.548%|-0.054%|
|补充 143 日|NVDA|-1.642%|-1.325%|-1.435%|-0.993%|1/5|0.993%|-1.058%|
|补充 143 日|AAPL|+0.333%|-0.519%|-0.519%|-0.641%|0/3|0.641%|-0.661%|
|补充 143 日|GOOGL|-1.764%|-0.879%|-1.110%|-0.635%|0/3|0.635%|-0.661%|
|补充 143 日|等权组合|-1.027%|-0.907%|-1.021%|-0.755%|1/11|0.755%|-0.792%|
|11 月初 14 日|NVDA|—|—|—|—|0/0|—|—|
|11 月初 14 日|AAPL|-0.159%|—|—|—|0/0|—|—|
|11 月初 14 日|GOOGL|—|—|—|—|0/0|—|—|
|11 月初 14 日|等权组合|-0.053%|—|—|—|0/0|—|—|
|11 月末 5 日|NVDA|—|—|—|—|0/0|—|—|
|11 月末 5 日|AAPL|-0.074%|—|—|—|0/0|—|—|
|11 月末 5 日|GOOGL|—|—|—|—|0/0|—|—|
|11 月末 5 日|等权组合|-0.025%|—|—|—|0/0|—|—|
|近期 14 日|NVDA|+0.893%|+0.940%|+0.893%|+0.673%|1/1|0.000%|+0.658%|
|近期 14 日|AAPL|—|—|—|—|0/0|—|—|
|近期 14 日|GOOGL|-0.369%|-0.177%|-0.177%|-0.280%|0/1|0.280%|-0.286%|
|近期 14 日|等权组合|+0.174%|+0.254%|+0.238%|+0.131%|1/2|0.093%|+0.124%|
|7 月新增 10 日|NVDA|-0.348%|-0.348%|-0.348%|-0.348%|0/1|0.348%|-0.360%|
|7 月新增 10 日|AAPL|—|—|—|—|0/0|—|—|
|7 月新增 10 日|GOOGL|—|—|—|—|0/0|—|—|
|7 月新增 10 日|等权组合|-0.116%|-0.116%|-0.116%|-0.116%|0/1|0.116%|-0.120%|

## 入场与背景

课程依据来自第三方转写，未逐期核对原片。链接标出参考片段，阈值、规则组合和成交模型均为研究假设，不能据此声称逐笔复现讲者判断。下文以多头为例，空头镜像。时间均为美东时间。

1. **形态基准 V11_only4** 在 [V10.4](fangfangtu-v10.md) 的开盘、15/60 分钟方向、持续方向（Always In）、高潮和成本过滤上，只增加 [V11.4 的宽通道形态规则](fangfangtu-v11.md)。宽通道缺乏同向持续方向时，要求微型双底或未回补缺口。style 只作记录。
2. **入场时机**沿用[二次入场](fangfangtu-timing.md)。[第一次上破失败](https://www.youtube.com/watch?v=1o9nbPA1BGo&t=324s)且跌破首次尝试前一根低点后，等待合格信号线收盘。信号高点向上取整到美分再加 1 美分，只在下一根 5 分钟线内挂触发单。用 1 分钟线撮合，保护价先到撤单，跳空越过触发价按开盘成交。
3. **V12.1** 将窄通道、突破和[同向 Always In 的宽通道](https://www.youtube.com/watch?v=TiMLdsSd3yo&t=1402s)归入趋势。仅对[顺势单](https://www.youtube.com/watch?v=OBcf89c67GM&t=951s)检查 EMA20。均线从当日首根 5 分钟收盘价开始计算。连续 6 根低点高于均线后开始计次，连续触碰只计一次，再次分离 6 根重置。未计到回踩可通过，有回踩则最多两次且信号收回均线上方。
4. **V12.2** 对弱宽通道和[区间](https://www.youtube.com/watch?v=ZzgpK1cTYI4&t=1123s)加严信号。要求阳线实体至少占全幅一半，收盘在顶部三分之一，且收复首次尝试前一根低点。[高二强信号示例](https://www.youtube.com/watch?v=OBcf89c67GM&t=1503s)。
5. **主版 V12.3** 只调整趋势单在最终目标触及前的退出。将原来的 failed_entry 和 no_follow 换为[均线失守](https://www.youtube.com/watch?v=olMrXR1v81M&t=250s)。从成交所在 5 分钟线起，连续两根阴线均收在各自 EMA20 下方，下一根开盘退出。反向强趋势与保护止损仍优先，触及最终目标后沿用原有管理规则。

|等权组合|形态基准|V12.1|V12.2|V12.3|只加弱势信号|只改趋势退出|
|---|---:|---:|---:|---:|---:|---:|
|历史 515 日|-0.006%|-0.006%|-0.505%|-0.440%|-0.505%|+0.059%|
|桥接 151 日|-0.233%|-0.233%|+0.236%|+0.015%|+0.236%|-0.452%|
|补充 143 日|-1.021%|-0.984%|-0.811%|-0.755%|-0.848%|-1.028%|
|11 月初 14 日|—|—|—|—|—|—|
|11 月末 5 日|—|—|—|—|—|—|
|近期 14 日|+0.238%|+0.238%|+0.165%|+0.131%|+0.165%|+0.204%|
|7 月新增 10 日|-0.116%|-0.116%|-0.116%|-0.116%|-0.116%|-0.116%|

历史段 V12.1 到 V12.2 从 32 笔减到 18 笔，筛掉 6 胜 8 负，净收益少了约 0.499 个百分点。桥接段同一步从 26 笔减到 16 笔，收益多了约 0.469 个百分点。七段 V12.2 和 V12.3 的 48 笔入场相同，改变趋势退出后 4 笔收益增加、15 笔降低、29 笔不变。主版趋势单 10/44 胜，弱宽通道 0/1，区间 2/3。

## 为什么 1R 全平仍不可靠

主版 20 笔曾浮盈至少 1R，其中 10 笔最终亏损。看到这一结果后追加了[1R 目标](https://www.youtube.com/watch?v=OBcf89c67GM&t=1503s)的事后实验。1R 是实际进场价到初始有效保护价的距离。保持 48 笔入场与仓位，取消分批，将目标向盈利方向取整至美分，触及即全平。其他保护机制仍可提前出场。严格越价测试要求价格穿过限价才计成交，成交价仍取限价。

|等权组合|V12.3|1R 触价|1R 胜笔/成交|1R 加滑点|1R 严格越价|
|---|---:|---:|---:|---:|---:|
|历史 515 日|-0.440%|+0.032%|9/18|-0.036%|-0.395%|
|桥接 151 日|+0.015%|+0.013%|8/16|-0.056%|+0.013%|
|补充 143 日|-0.755%|-0.664%|3/11|-0.701%|-0.664%|
|11 月初 14 日|—|—|0/0|—|—|
|11 月末 5 日|—|—|0/0|—|—|
|近期 14 日|+0.131%|-0.018%|1/2|-0.025%|-0.018%|
|7 月新增 10 日|-0.116%|-0.116%|0/1|-0.120%|-0.116%|

- 触价全平有 21 笔盈利，严格越价降至 19 笔。仅两笔改变结果。2022-09-02 NVDA 多单目标 140.40，收益从 +0.382% 变成 −0.128%。2023-01-04 GOOGL 空单目标 87.62，收益从 +0.327% 变成 −0.447%。两笔均按单股额度计算。
- 2025-01-28 NVDA 12:55 买入 125.55，主版 15:59 在 128.99 退出，净赚 2.257%。1R 版 13:04 在 126.20 退出，仅赚 0.386%。保持其余交易不变，去掉这笔最大赢家后，桥接段主版组合亏损 0.732%。
- 主版改为严格越价或将分钟内的开高低收路径改为开低高收，七段组合收益均不变。分钟线无法确认真实排队、成交顺序或延迟，未计借券成本与最低佣金。
- 按周配对有放回抽样 10,000 次，种子 7。主版减形态基准的累计净收益差，第 2.5 至 97.5 百分位在历史 108 周为 [−1.388, +0.368]，桥接 32 周为 [−0.293, +0.831] 个百分点。两段均跨零，未修正跨周相关、重复试验及选样偏差。

## 数据与复现

[旧版六段](fangfangtu-v11.md)已反复研究。历史 2022-08-02 至 2024-08-19，NVDA、AAPL、GOOGL 完整日为 514、512、513。桥接 2024-08-20 至 2025-03-27，完整日为 144、139、143。补充 2025-03-28 至 2026-09-28 从 377 日事后筛出共同完整的 143 日。2026-11-02 至 11-19 来自 Marilux，复权参考价可能偏离真实一美分网格。Yahoo 两段为 2026-11-20 至 11-27、11-30 至 12-17。

本轮新增 [2022 年 7 月快照](https://huggingface.co/datasets/mito0o852/OHLCV-1m/tree/776328445b7ac6e7815ef3a483e9c8ded1eb6d56/data)。[全月检查](fangfangtu-results/july_v12_month.csv)显示 GOOGL 前 10 个交易日每天缺分钟，仅纳入 [7 月 18 日至 29 日共同完整的 10 日](fangfangtu-results/july_v12_coverage.csv)。主版只在 7 月 20 日成交一笔 NVDA，176.94 入场，176.43 结构止损，单股 −0.348%。完整性选样与成交太少均限制推断，七段均不能视作独立的样本外验证。

macOS / Linux 在项目根目录安装 README 依赖及 pyarrow==20.0.0 后运行。首次下载约 3.2 GiB，经 SHA-256 校验。Yahoo 分钟历史过期后需将匹配的 15 份 JSON 放入 results/fft-cache。both 包括历史和近期。审计先生成浮盈浮亏表，再做配对诊断。

~~~sh
set -e
for panel in both bridge validation early_nov november july; do
  .venv/bin/python -m engine.fangfangtu_compare --v12 --panel "$panel"
  .venv/bin/python -m engine.fangfangtu_audit --panel "$panel" --out results/fft-v12
  .venv/bin/python -m engine.fangfangtu_diagnostics --panel "$panel" --out results/fft-v12
done
.venv/bin/python -m pytest -o addopts='' -q tests/test_fangfangtu_v12.py
~~~

审计从原始分钟数据重算条件、订单、成交和汇总。七段含跨版本重复机会，共 6,542 条候选记录、1,336 条订单、1,051 笔成交、336 行汇总。旧版六段重跑逐文件一致。V7、V10.4、V11.6 和 V11_only4 的原订单、成交、日净值和汇总字段均与旧版一致。

CSV 收益为小数。按日期、股票、方向、挂单起始时间配对，核对成交时间、成交价、仓位与初始止损。exit_delta 为 V12.3 减 V12.2，target_delta 为 1R 触价减 V12.3，queue_delta 为 1R 越价减触价。浮盈、浮亏与回吐按毛 R 计算，分批后计入已实现部分和剩余仓位估值，剔除入场前及退出后极值。net_r 已扣佣金。

|样本|12 组对照|V12.3|逐笔对照|持仓路径|集中度与抽样|
|---|---|---|---|---|---|
|历史 515 日|[汇总](fangfangtu-results/history_v12_summary.csv)|[成交](fangfangtu-results/history_v12_trades.csv)|[配对](fangfangtu-results/history_v12_paired_trades.csv)|[浮盈浮亏](fangfangtu-results/history_v12_excursions.csv)|[诊断](fangfangtu-results/history_v12_diagnostics.csv)|
|桥接 151 日|[汇总](fangfangtu-results/bridge_v12_summary.csv)|[成交](fangfangtu-results/bridge_v12_trades.csv)|[配对](fangfangtu-results/bridge_v12_paired_trades.csv)|[浮盈浮亏](fangfangtu-results/bridge_v12_excursions.csv)|[诊断](fangfangtu-results/bridge_v12_diagnostics.csv)|
|补充 143 日|[汇总](fangfangtu-results/validation_v12_summary.csv)|[成交](fangfangtu-results/validation_v12_trades.csv)|[配对](fangfangtu-results/validation_v12_paired_trades.csv)|[浮盈浮亏](fangfangtu-results/validation_v12_excursions.csv)|[诊断](fangfangtu-results/validation_v12_diagnostics.csv)|
|11 月初 14 日|[汇总](fangfangtu-results/early_nov_v12_summary.csv)|[成交](fangfangtu-results/early_nov_v12_trades.csv)|[配对](fangfangtu-results/early_nov_v12_paired_trades.csv)|[浮盈浮亏](fangfangtu-results/early_nov_v12_excursions.csv)|[诊断](fangfangtu-results/early_nov_v12_diagnostics.csv)|
|11 月末 5 日|[汇总](fangfangtu-results/november_v12_summary.csv)|[成交](fangfangtu-results/november_v12_trades.csv)|[配对](fangfangtu-results/november_v12_paired_trades.csv)|[浮盈浮亏](fangfangtu-results/november_v12_excursions.csv)|[诊断](fangfangtu-results/november_v12_diagnostics.csv)|
|近期 14 日|[汇总](fangfangtu-results/recent_v12_summary.csv)|[成交](fangfangtu-results/recent_v12_trades.csv)|[配对](fangfangtu-results/recent_v12_paired_trades.csv)|[浮盈浮亏](fangfangtu-results/recent_v12_excursions.csv)|[诊断](fangfangtu-results/recent_v12_diagnostics.csv)|
|7 月新增 10 日|[汇总](fangfangtu-results/july_v12_summary.csv)|[成交](fangfangtu-results/july_v12_trades.csv)|[配对](fangfangtu-results/july_v12_paired_trades.csv)|[浮盈浮亏](fangfangtu-results/july_v12_excursions.csv)|[诊断](fangfangtu-results/july_v12_diagnostics.csv)|
