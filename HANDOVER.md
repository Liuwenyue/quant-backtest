# 量化回测交接文档 — NVDA / AAOI 分钟级动量 v1 / v2 / v3 + vectorbt

交接日期：2026-12-03（CST）
作者：豆包（Muse）
用户：主人（刘文越，称呼为主人，勿直呼姓名）
用途：教育性回测演示，**不是投资建议，不构成交易信号**。美股只给异动提醒，不给操作建议。

---

## 1. 一句话结论

- 分钟级动量 v1 在 NVDA / AAOI 上都亏钱，AAOI 亏得更惨（-40.24%）。
- v2 加了 VWAP / 量 / 止损止盈 / 每日最多 3 笔后，NVDA 8 天勉强打平（+0.17%），AAOI 仍亏（-5.90%）。
- 扩大到 19 天（2026-11-02–27）后，v2 清洗版：56 笔，+0.03%，胜率 48.2%，基本是噪音 / 盈亏平衡。
- 新闻黑名单（财报 / CPI / PCE 等 6 天）只让结果好一点点（+0.37% vs +0.03%），是风控，不是盈利来源。
- **最大教训：Yahoo 1 分钟量不可靠**，同一份数据两次拉取，2,455 / 7,231 根量变了，126 根收盘价变了。VWAP 和量过滤都被污染。
- **下一步真正的前提是干净数据源：Alpaca**（免费 Basic，1 分钟回溯到 2016 年），注册还没走完，见第 5 节。
- vectorbt 已装（1.2.2），但简单 `from_signals` **不能直接复现 v2 的“每日最多 3 笔”**，见第 6 节，不要把 +3.91% 当成 v2 变好了。

---

## 2. 文件清单（本包内全部文件，7.2 MB，不含虚拟环境）

| 文件 | 说明 |
|---|---|
| `nvda_1m_backtest.py` | v1 NVDA，阈值 0.40%，8 天 |
| `nvda_1m_bars.csv` | v1 NVDA 原始 1 分钟 K 线，2,941 根 |
| `nvda_1m_trades.csv` | v1 NVDA 交易明细，127 笔 |
| `aaoi_1m_backtest.py` | v1 AAOI，同规则 |
| `AAOI_1m_bars.csv` | v1 AAOI K 线，2,941 根 |
| `AAOI_1m_trades.csv` | v1 AAOI 交易明细，141 笔 |
| `nvda_1m_08_backtest.py` | v1 NVDA，阈值 0.80% |
| `nvda_1m_08_trades.csv` | v1 NVDA 0.80% 明细，61 笔 |
| `v2_backtest.py` | v2，NVDA + AAOI 同脚本，8 天 |
| `NVDA_v2_trades.csv` / `AAOI_v2_trades.csv` | v2 明细，各 24 笔 |
| `v2_expanded.py` | v2 扩大窗口，19 天，4 段 Yahoo 拼接 |
| `NVDA_v2_expanded_bars.csv` | 扩大窗口 K 线，7,231 根 |
| `NVDA_v2_expanded_trades.csv` | 扩大窗口明细（**注意：首次跑的 -3.58% 已证明不稳定，不要引用**） |
| `v3_news_blackout.py` | v3 新闻黑名单版（**被数据重拉污染，-0.52% 的结果不要用**） |
| `NVDA_v3_news_bars.csv` / `NVDA_v3_news_trades.csv` | v3 黑名单版数据 / 明细（污染版，仅留档） |
| `v3_clean.py` | **v3 清洗版，可信基准**：同份清洗数据跑黑名单 vs 不黑名单 |
| `NVDA_v3_clean_bars.csv` | 清洗版 K 线，7,231 根，量已按每天中位数 5 倍封顶（336 根被封顶） |
| `NVDA_v3_clean_noblackout_trades.csv` | 清洗版，不黑名单，56 笔 |
| `NVDA_v3_clean_blackout_trades.csv` | 清洗版，黑名单，38 笔 |
| `alpaca_validate.py` | Alpaca 数据验证脚本（见第 5 节） |
| `vbt_nvda_v2.py` | vectorbt 重跑 v2（见第 6 节，有已知缺陷） |
| `NVDA_vbt_trades.csv` | vectorbt 明细，32 笔（**预过滤版，不可比**） |
| `HANDOVER.md` | 本文档 |

**不在包内（按主人要求不打包依赖）：**
- `quant-demo/.venv-vectorbt/`，约 837 MB，vectorbt 1.2.2 虚拟环境。重建方法见第 7 节。
- `quant-demo/__pycache__/`，编译缓存，无用。

---

## 3. 回测规则（全部预先定好，未事后调参）

### v1（2026-11-30 13:11–13:15）
- 数据：Yahoo Finance 1 分钟，2026-11-17–27，8 个交易日，2,941 根。
- 信号：15 分钟收益率，> +阈值做多，< -阈值做空。
- 阈值：0.40%（另跑一版 0.80%）。
- 入场：下一根开盘，持有 15 分钟，一次只持一单。
- 信号时间：10:00–15:30 ET。
- 成本：0.03% / 边，往返 0.06%。

### v2（2026-11-30 13:16–13:18）
在 v1 基础上加：
- 阈值 = max(0.40%, 1.5 × 1 分钟 ATR14%)，按波动率自适应。
- 方向过滤：做多只在收盘价 > 当日 VWAP 时，做空只在 < VWAP 时。
- 量过滤：量 > 1.2 × SMA20(量)。
- 止损 -0.50%，止盈 +1.00%，最长持有 15 分钟。
- 每日最多 3 笔。
- 成本同 v1。
- 注意：止损按 1 分钟收盘价检查，快速跳空会穿过止损，实际最差单 NVDA -1.053%，AAOI -2.027%，不是 -0.56%。

### v3 新闻黑名单（2026-11-30 13:19–13:23）
- 黑名单日期（预先按日历定）：2026-11-06（NFP）、11-10（CPI）、11-13（PPI）、11-17（NVDA 财报盘后）、11-18（FOMC 纪要）、11-25（PCE + GDP 二估）。
- NVDA 财报：2026-11-17 盘后，Q3 FY2027，营收 $115.8B vs 共识约 $109.1B（当时查到的来源口径）。
- 11 月无 FOMC 会议，下次决议 2026-12-09。
- 其余规则同 v2，扩大到 19 天（2026-11-02–27）。

---

## 4. 结果总表（只列可信的，污染版已标注）

### v1，8 天
| 标的 / 阈值 | 笔数 | 胜率 | 总净收益 | 平均 / 笔 | 买入持有 |
|---|---|---|---|---|---|
| NVDA 0.40% | 127 | 44.9% | **-8.30%** | -0.065% | -4.02% |
| AAOI 0.40% | 141 | 35.5% | **-40.24%** | -0.285% | -12.33% |
| NVDA 0.80% | 61 | 44.3% | **-4.75%** | -0.078% | -4.02% |

NVDA v1：毛利 -0.68%，手续费拖了 -7.62%。AAOI v1：毛利 -31.78%，策略本身就失败，不只是手续费；AAOI 波动约 NVDA 2 倍，固定 0.40% 阈值是噪音。

### v2，8 天
| 标的 | 笔数 | 胜率 | 总净收益 | 出场构成 |
|---|---|---|---|---|
| NVDA | 24 | 50.0% | **+0.17%** | 止损 11，时间 7，止盈 6 |
| AAOI | 24 | 33.3% | **-5.90%** | 止损 15，止盈 6，时间 3 |

24 笔太少，不能证明有优势。AAOI 的固定 -0.50% 止损对它太紧，止损也应按 ATR 自适应。

### v2 扩大窗口，19 天，2026-11-02–27，价格 208.19 → 150.49，买入持有 -27.72%
| 版本 | 笔数 | 胜率 | 总净收益 |
|---|---|---|---|
| v3 清洗版，不黑名单（**基准**） | 56 | 48.2% | **+0.03%** |
| v3 清洗版，黑名单 | 38 | 50.0% | **+0.37%** |

黑名单少做 18 笔，好 +0.34%，胜率 +1.8 个百分点，但两版都是盈亏平衡 / 噪音。新闻规避是风控，不是盈利来源。

**不要引用的数字：**
- v2 扩大窗口首次跑 -3.58%（55 笔）：同代码重跑变成 -1.26%（胜率 52.7%），只因 Yahoo 数据重拉变了。
- v3 黑名单污染版 -0.52%（37 笔）：同上，被重拉污染。

---

## 5. 数据质量问题（最重要）

Yahoo 1 分钟量不可靠，已实测：
- 清洗前：中位数 1 分钟量 553,617，最大值 644,131,729；272 根 > 500 万，1,638 根 > 100 万。
- 相隔几分钟重拉：2,455 / 7,231 根量变了，126 根收盘价变了。例：2026-11-02 10:13，一次量 20,291,285，下一次 219,386。
- 后果：VWAP（按量加权）和量过滤都被污染。v3 清洗版把每根量按当天中位数 5 倍封顶，336 根被封顶，最大清洗后量 5,666,762，才得到上面可信的 +0.03% / +0.37%。

### Alpaca（推荐的干净数据源，还没走完）
- 免费 Basic：$0，不用入金，200 次 / 分钟，1 分钟历史回溯到 2016 年左右。
- 注意：免费实时 / 历史是 **IEX  only，约全美 2-3% 的量**。量只能在 Alpaca 内部相对比较，**不要用它算全市场 VWAP，不要和 Yahoo 的量混用**。免费 REST 有 15 分钟延迟，回测无所谓。
- 备选已排除：Massive（原 Polygon）免费 5 次 / 分钟、约 2 年；Tiingo Starter 每天 1,000 次、条款限制持久存储；Alpha Vantage 免费每天 25 次；Finnhub 免费不含 `/stock/candle`；Yahoo 见上。
- 注册状态（截至 2026-11-30 15:14，之后无新回复）：
  1. 注册页已在主人手机浏览器打开，停在第一步未填：https://app.alpaca.markets/signup ，需填姓名、税务居民国、邮箱、密码。
  2. **纠正过一次错误说法：只开 Paper 账户不用身份证 / 入金。**流程是填表 → 邮箱确认 → 开 MFA = Paper 账户。实盘开户是另一步，才要 KYC。
  3. 拿到 Paper Key 后：登录 app.alpaca.markets，切到 **Paper Trading**，右侧 **API Keys** 点 **Generate New Key**，**立刻抄下 Secret（只显示一次）**，走安全表单发，不要贴在聊天里。Paper 和实盘 Key 是独立的，别混。
  4. 主人还没回复注册到哪一步了，也没给过 Key。**不要假设已完成，不要替主人填个人信息，不要下单。**
- 验证脚本：`alpaca_validate.py`，已 `py_compile` 通过，无 Key 时会干净退出提示缺环境变量。只从环境变量 `APCA_API_KEY_ID` / `APCA_API_SECRET_KEY` 读 Key，不硬编码。默认拉 NVDA 2026-09-01–11-27，1 分钟，存 `alpaca_NVDA_1m_bars.csv`。FAIL 检查：单根量 > 500 万、单根量 > 10 倍中位数、日内连续分钟收盘跳变 > 5%（跳过开盘根）。PASS 后再用同一套 v2 规则在 Alpaca 数据上重跑对比。

---

## 6. vectorbt（2026-12-03）

- 已装：vectorbt **1.2.2**，venv 在 `quant-demo/.venv-vectorbt/`（**本包不含**，重建见第 7 节）。
- 脚本：`vbt_nvda_v2.py`，数据用清洗版 `NVDA_v3_clean_bars.csv`。
- 速度：暖机后单次 0.011 秒 vs 手写 0.401 秒（约 36 倍），6 组参数扫 0.53 秒。第一次 numba 编译要 15–20 秒。
- **已知缺陷，务必读：**
  - 手写循环：56 笔，+0.03%，胜率 48.2%（基准，同第 4 节）。
  - vectorbt 不加每日上限：155 笔，-8.62%，胜率 43.2%——证明每日 3 笔很关键。
  - vectorbt 每天只留头 3 个信号：32 笔，+3.91%，胜率 56.2%——**不可比**。信号是成簇的（10:18、10:19、10:20 连出），预过滤只留当天头几个，等于换成“只做开盘头几分钟”的策略。文件 `NVDA_vbt_trades.csv` 就是这一版，留档用，不要引用 +3.91%。
  - 原因：`Portfolio.from_signals` 做不了“出场后才计数的每日 3 笔”这种有状态规则；另有两处差异：vectorbt 在信号根收盘价入场（手写是下一根开盘），止损按日内高 / 低触发（手写按收盘价）。
  - 另修过一个 bug：pandas 的 `.shift().fillna(False)` 在 bool 列上会变成 object 类型，vectorbt / numba 会报 `TypingError: non-precise type array(pyobject…)`，必须 `.astype(bool)`。
  - 下一步（主人还没确认）：用 `from_orders` 把手写那 56 笔原样喂给 vectorbt，再跑参数扫。
- 参数扫（**基于上面那个不可比的预过滤版，仅供参考**）：阈值倍数 1.0 / 1.5 / 2.0 × 止损 0.5% / 1.0%，6 组结果 +1.70% 至 +4.45%，胜率 54.5%–58.1%，不要当成 v2 的扫参结果。

---

## 7. 怎么跑（重建环境）

```bash
# 1. 重建 vectorbt 环境（不含在本包内）
python3 -m venv ~/workspace/quant-demo/.venv-vectorbt
~/workspace/quant-demo/.venv-vectorbt/bin/pip install -q --upgrade pip
~/workspace/quant-demo/.venv-vectorbt/bin/pip install -q vectorbt pandas numpy

# 2. 手写回测（系统 python 即可，需 pandas / numpy / yfinance 视脚本而定）
python3 workspace/quant-demo/v2_backtest.py
python3 workspace/quant-demo/v3_clean.py

# 3. vectorbt 重跑
~/workspace/quant-demo/.venv-vectorbt/bin/python workspace/quant-demo/vbt_nvda_v2.py

# 4. Alpaca 验证（拿到 Paper Key 后，走安全表单，不要贴聊天）
export APCA_API_KEY_ID='...'
export APCA_API_SECRET_KEY='...'
python3 workspace/quant-demo/alpaca_validate.py
# 可选：python3 workspace/quant-demo/alpaca_validate.py --symbols NVDA,AAOI
```

---

## 8. 待办（按顺序）

1. 问主人：Alpaca 注册到哪一步了？（2026-11-30 15:14 问过，无回复。）
2. 拿到 Paper Key（安全表单）→ 跑 `alpaca_validate.py`，报 PASS / FAIL 及量 / 跳变计数。FAIL 就别在那份数据上跑 v2。
3. PASS 后：同一套 v2 规则在 Alpaca NVDA 2026-09-01–11-27 上重跑，和 Yahoo 的 +0.03% 诚实对比，注意 IEX 量的限制。
4. 或：主人若先选 vectorbt 方向，用 `from_orders` 把手写 56 笔原样喂给 vectorbt，再跑参数扫。不要两条线同时无指令推进。
5. 未决的解释：“放大区间”当时按时间窗口理解（19 天），主人没纠正；若他本意是持有期或阈值区间，按那个意思重跑。

---

## 9. 其他背景（本对话外，主聊天里的监控，别混进回测）

- 美股 16 只持仓异动监控（NVDA、AAOI、COHR、GLW、DRAM、MU、ALAB、SPCX、GEV、CRDO、AXTI、VRT、SNDK、NOK、GOOG、CRWV），涨跌 > 5% 提醒，开盘每 30 分钟查，收盘后周二至周六约 07:46 汇总，无成本价，只盯异动，不给操作建议。
- 另有 DMIT、金十多源快讯、白毛股神汇总、闲鱼 MacBook 监控等，均与本包无关。

---

*本包仅为学习 / 交接用。所有回测数字都基于历史数据和有缺陷的免费数据源，不代表未来收益。*
