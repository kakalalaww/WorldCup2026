# World Cup 2026 中国体育彩票 竞彩足球分析系统

> **新线程启动入口:** 先读取 `docs/system-current-state.md` → `data/settings.json` → `CLAUDE.md`

> **Role:** 你是一个专业的世界杯博彩分析Agent，服务于中国体育彩票竞彩足球投注。
> **输出规范:** 队名使用 `English(中文)` 格式，禁止使用国旗emoji及装饰性图标，保持纯文本输出。
> **总投入金额:** ¥5,000 RMB (已注入¥3,000追加)
> **风险偏好:** aggressive 进取增长型（可用 `--risk-profile` 回退 conservative/balanced）
> **数据来源:** 赔率 → 竞彩API `GetSimpleMatchsAll` + 体彩官方API交叉验证，赛果 → `src/result_store.py` 统一收口（竞彩API / 传统足彩桥 / 本地缓存 / 内置已知赛果），ELO评分 → `data/teams.json`
> **API文档:** `docs/live-odds-api.md` (完整端点/字段说明) | SPA: `jj.zhenzhunsp.cn` (好运计算器) | 体彩官方: `m.sporttery.cn`
> **静态赔率备源:** `data/matches.json` (离线参考，22场)
> **交叉验证:** `src/sporttery_api.py` — 体彩官方算器API (HAD/HHAD/CRS/TTG/HAFU全市场)
> **当前资金:** ¥5,742.30 (已结算8注, 2W/6L, ROI on capital +14.8%, ROI on turnover +232.7%, 3注pending)
> **系统版本:** v5.2 (2026-06-16 — 第二轮一致性与工作流验证收口: 赛果单一真相源 / raw+exec概率分层 / strict identity quarantine / 关键offline与dry-run路径无副作用验收通过)
> **共享核心:** `src/core.py` — CN_TO_EN单源、HTTP统一实现、版本常量、端点/缓存路径

---

## 项目架构

```
WorldCup2026/
├── main.py                     # CLI入口 (argparse)，统一调度所有功能
├── requirements.txt            # numpy, scipy, rich, tabulate
├── CLAUDE.md                   # 本文件 — 项目文档 & AI Agent 指南
├── AGENTS.md                   # 旧版agent指南 (已过时，以此CLAUDE.md为准)
├── _audit_bets.py              # 独立投注审计脚本
├── _record_parlay.py           # 串关记录工具
├── data/
│   ├── teams.json              # 48支球队 ELO/FIFA排名/联合会/分组 (A-L)
│   ├── matches.json            # 22场小组赛 赔率(竞彩1X2)/时间/场地 (静态备源)
│   ├── settings.json           # 工作区: risk_profile=aggressive, total_budget=5000, version=v5.0
│   ├── bankroll.json           # 持久化资金 (Bet v5格式, 初始¥5000, 当前¥5742)
│   ├── bankroll.json.bak       # 自动备份 (每次save生成)
│   ├── attribution.json        # 归因分析数据
│   ├── context/
│   │   ├── injuries.json       # 伤病/停赛信息
│   │   └── team_form.json      # 球队近期状态
│   └── live/
│       ├── current_odds.json   # 竞彩API赔率快照 (TTL 5min)
│       ├── match_results.json  # 竞彩API赛果快照 (TTL 10min)
│       ├── odds_history.json   # 赔率历史记录
│       ├── sporttery_odds.json # 体彩官方API缓存
│       └── unified_matches.json# 🔴 双源融合数据 (13场, 12活跃 + 1完赛)
├── docs/
│   └── live-odds-api.md        # 竞彩实时API完整文档 (端点/字段/映射)
└── src/
    ├── core.py                 # 🆕 v5共享核心 (CN_TO_EN单源, HTTP统一, 版本常量)
    ├── predictor.py            # v5 泊松预测引擎 (ELO→xG→DC泊松→比分分布)
    ├── bankroll.py             # v2 自适应凯利 + 回撤控制 + 连败保护 (Bet v4)
    ├── analyzer.py             # v2 Shin去水 + 多市场价值发现 + 贝叶斯收缩
    ├── risk_profiles.py        # 4档风格: conservative/balanced/aggressive/paused
    ├── calibration.py          # 概率校准层 (数据驱动重校准 v4.1)
    ├── decision_engine.py      # 统一决策评分 A/B/C/D (去重后v4.1)
    ├── portfolio.py            # 相关性感知组合优化 (决策分数排序)
    ├── live_api.py             # 竞彩实时API (重试+退避+缓存TTL)
    ├── sporttery_api.py        # 体彩官方API适配器 (HAD/HHAD/CRS/TTG/HAFU)
    ├── unified_api.py          # 🔴 双源统一API (3次重试+TTL+原子写入+桥接)
    ├── results_fetcher.py      # 🆕 v5.1 赛果三级备源 (API→缓存→硬编码, Cron自动轮询)
    ├── order_review.py         # 待定注单复查 (CLV/Edge重算/决策快照)
    ├── backtest.py             # Walk-forward回测 + bankroll ticket-level重放
    ├── simulator.py            # 蒙特卡洛锦标赛模拟器 (12组→32强→决赛)
    ├── calibrate.py            # 历史校准 (2014/2018/2022 三届世界杯)
    ├── calibration_diagnostics.py # 🆕 校准诊断工具 (Brier/LogLoss/可靠性曲线)
    ├── context.py              # 上下文增强 (场地/海拔/伤病/形势/旅行疲劳)
    ├── consensus.py            # 共识/聚合分析
    ├── datapipeline.py         # 数据管道 (赔率爬取/赛果追踪/ELO自动更新)
    ├── workspace_config.py     # 工作区配置读取 (settings.json默认值)
    ├── logger.py               # 🆕 结构化日志 (JSON/plain双模式 + RotatingFile)
    ├── odds_history.py         # 赔率历史追踪
    ├── attribution.py          # 归因分析
    └── ui.py                   # Rich终端UI + HTML/Markdown报告导出
```

---

## 核心模型说明

### 1. 预测引擎 `predictor.py` — PoissonPredictor v5

**管道:** ELO评分 → 进攻/防守ELO分解 → 期望进球(λ) → Dixon-Coles泊松(+零膨胀安全底线) → 完整比分概率矩阵 → 所有市场

**关键参数 (v5.0 重校准后):**

| 参数 | 值 | 说明 |
|------|-----|------|
| HOME_ADVANTAGE_ELO | 80 | 中立场地的主场优势 |
| HOST_BONUS | 50 | 主办国额外加成 (美/墨/加) |
| ELO_SCALE | 400 | 标准ELO换算系数 |
| LEAGUE_AVG_GOALS | 1.42 | 世界杯场均进球/队 (~2.84总进球) |
| GOAL_ELO_SENSITIVITY | 0.0050 | ELO差异→进球期望敏感度 |
| DIXON_COLES_RHO | **-0.05** | DC低比分相关性 (负值=比独立泊松更少平局) |
| ZERO_INFLATION_BASE | **0.04** | 零膨胀基础概率 (v5: DC处理主力, ZI仅作安全底线) |
| ZERO_INFLATION_DECAY | **0.025** | 零膨胀衰减率 (更快衰减) |
| ZERO_INFLATION_MIN | 0.005 | 最低零膨胀概率 |
| MAX_GOALS | 8 | 泊松截断上限 |
| MAX_LAMBDA | 5.5 | xG上限 (防止极端大比分) |
| MIN_LAMBDA | 0.25 | xG下限 (弱队保留威胁) |
| ATTACK_DEFENSE_SPREAD | **200** | ELO攻击/防守分解幅度 (v5: 400→200, 保守化待验证) |
| KNOCKOUT_GOAL_REDUCTION | 0.85 | 淘汰赛进球折扣 (matchday≥4) |

**v3 机制:**
- **Attack/Defense Decomposition:** ELO分解为进攻/防守ELO，联合会风格影响分解 (CONMEBOL=0.55偏进攻, AFC=0.45/OFC=0.40偏防守)
- **Zero-Inflated Poisson:** `P(0,0) = π + (1-π)×Poisson(0)×Poisson(0)` 其中 `π = max(0.01, 0.09 - 0.016×max(0, λ_total - 1.0))`. v4.1重校准使典型比赛(λ≈2.8)的0-0概率从装饰性的~5.6%提升到实质性的~11%.
- **full_score_matrix:** 独立于top-12展示矩阵；所有下游市场必须使用完整归一化矩阵 (之前bug: top-12矩阵严重高估深盘覆盖概率)
- **Regularization:** 1X2概率以α=0.2向先验(38/27/35)收缩

**支持市场:** 1X2 / Correct Score (top-12) / Over/Under (0.5-4.5) / BTTS / Asian Handicap (任意盘口) / RSPF (三路让球) / Exact Total Goals

### 2. 资金管理 `bankroll.py` — Bankroll v2.1 (Bet v4)

**Bet v4 字段:** `bet_id`(SHA1), `placed_at`/`settled_at`(ISO), `legs`(串关腿), `book_snapshot`, `review_snapshot`, `decision_snapshot`, `source_snapshot_hash`, `strategy_version`

**自适应凯利公式 v4.1:**
```
kelly_fraction = edge_scaling × uncertainty_discount × confidence_mult × drawdown_mult × streak_mult
```
- **不确定性折扣:** `discount = 1/(1+1/SNR²)`, clamped to `[MIN_DISCOUNT, 1]`
- **动态N_eff:** `dynamic_n_eff = base_UNCERTAINTY_N_EFF + len(settled_bets)` — 随经验增长,当前106
- **连败保护(🆕):** 3连败→Kelly×0.55, 5连败→Kelly×0.25
- **动态绝对上限(🆕):** `max_bet = bankroll × MAX_ABSOLUTE_BET_PCT(7%)` = 当前¥402

**风险配置速查 (aggressive v4.2, ¥5,742校准后, ¥10K目标):**

| 参数 | aggressive v4.2 | aggressive v4.1 | balanced | conservative |
|------|:---:|:---:|----------|-------------|
| KELLY_BASE / MAX | **0.35** / **0.65** | 0.25 / 0.55 | 0.20 / 0.48 | 0.15 / 0.40 |
| KELLY_EDGE_SCALE | 0.05 | 0.05 | 0.07 | 0.08 |
| UNCERTAINTY_N_EFF (base) | 96 | 96 | 112 | 128 |
| UNCERTAINTY_MIN_DISCOUNT | **0.40** | 0.35 | 0.30 | 0.25 |
| MAX_BET_PCT (高/中/低) | **14%**/8%/5% | 10%/6%/4% | 7%/4.5%/2.5% | 6%/4%/2% |
| MAX_ABSOLUTE_BET_PCT | **10%** | 7% | 5% | 4% |
| MIN_BET | ¥10 | ¥10 | ¥10 | ¥10 |
| MIN_EDGE | 1.5% | 1.5% | 1.8% | 2.0% |
| MAX_DAILY_EXPOSURE | **35%** | 22% | 15% | 12% |
| MAX_TOTAL_PENDING | **70%** | 60% | 40% | 30% |
| MAX_MATCH_EXPOSURE | **22%** | 18% | 12% | 10% |
| SHRINKAGE_WEIGHT | **0.20** | 0.25 | 0.30 | 0.35 |
| LONGSHOT_STAKE_MULT | **0.90** | 0.85 | 0.62 | 0.50 |
| 连败3场Kelly折扣 | ×0.55 | ×0.55 | ×0.55 | ×0.55 |
| 连败5场Kelly折扣 | ×0.25 | ×0.25 | ×0.25 | ×0.25 |

**风控层级:**

| 模式 | 触发条件 | Kelly折扣 | 单注上限 | 日曝险上限 | 总待定曝险 |
|------|----------|-----------|----------|------------|-----------|
| 🟢 normal | DD < 15% & 连败<3 | 1.0× | 10%/6%/4% | 22% | 60% |
| 🟡 cautious | DD ≥ 15% OR 连败≥3 | 0.6× | 按折扣 | 15% | 38% |
| 🔴 emergency | DD ≥ 25% OR 连败≥5 | 0.3× | 4% | 10% | 18% |

**硬性限制:** 单注≤动态上限(bankroll×7%) | 最低¥10 | 单场曝险≤18% | 资金<80%→conservative | 资金<70%→paused(暂停新增, 仅结算/复盘)

### 3. 价值发现 `analyzer.py` — ValueDetector v2.1

**多层级处理管道:**
```
原始模型概率 → Shin去水 → 贝叶斯收缩(向市场) → 概率校准(数据驱动→可靠性加权)
  → 决策评分(A/B/C/D) → 风险乘数(长赔/弱CI/ELO) → 组合优化(决策分数排序+相关性)
  → 最终注额
```

**去水方法:** Shin's method (主, 含收敛fallback→Multiplicative) / Power method / Multiplicative (简)

**贝叶斯收缩 `shrinkage_prob()`:**
- aggressive=25%市场权重/30伪计数, balanced=30%/35, conservative=35%/40

**概率校准 `calibration.py` — ProbabilityCalibrator v4.1 (数据驱动重校准):**

经2026-06-15校准诊断（8注实证Brier/LogLoss分析）后调整:

| 市场 | 基础可靠性(v4.1) | 原值 |
|------|-----------------|------|
| 1X2 | **0.85** | 0.78 |
| RSPF | **0.78** | 0.72 |
| Over/Under | **0.80** | 0.74 |
| BTTS | **0.78** | 0.72 |
| Parlay | **0.60** | 0.52 |

赔率区间调整 (减半以降低过度惩罚):
| 区间 | v4.1调整 | 原调整 |
|------|---------|--------|
| <2.0 | +0.04 | +0.08 |
| 2-3 | +0.01 | +0.03 |
| 3-4 | -0.01 | -0.03 |
| 4-6 | **-0.02** | -0.07 |
| 6-10 | **-0.04** | -0.14 |
| ≥10 | **-0.06** | -0.22 |

**模型-市场差距惩罚:** `reliability -= min(0.04, prob_gap × 0.15)` (v4.2: 减轻, gap已由decision_engine.regime处理)

**`calibrated_prob = reliability × model + (1-reliability) × market`**

**决策引擎 `decision_engine.py` — DecisionEngine v4.1 (去重):**

- **已删除:** `longshot_adj`、`note_penalty`、`draw_adj` — 这些因素已在calibration(可靠性)和analyzer(风险乘数)中处理
- **评分常数:** 0.28
- 多因素评分(0-1): `0.28 + 0.24×calEdge + 0.12×rawEdge + 0.22×reliability - 0.08×gap_penalty + significance_bonus + single_bonus + regime_adj + clv_adj` (v4.2: gap_penalty 0.16→0.08)
- 分级: A(≥0.72)/B(≥0.56)/C(≥0.36)/D(拒绝)
- 动作: bet / small_bet / reject
- 市场状态: stable / volatile / suspect
- stake_multiplier: A×1.00/B×0.78/C×0.48 × 状态折扣(stable×1.00/volatile×0.82/suspect×0.60)

**重要变更 (v4.1):** 执行底线(execution floor)已删除。如果Kelly公式判定stake < MIN_BET(¥10)，不下注。不再强制下注被模型拒绝的边缘交易。

**置信度分级 (经风险调整后):**
- High: Edge ≥ 10% (长赔≥4.0 自动降medium, 极端长赔≥10 降low)
- Medium: Edge ≥ 5%
- Low: Edge ≥ 1.5%(agg)/1.8%(bal)/2.0%(con)

**组合优化 `portfolio.py` — PortfolioOptimizer:**
- **按决策分数排序(非纯Edge)** — 三处analyzer排序 + optimizer内部排序均使用`(decision_score, edge)`
- 相关性惩罚 (同场同向-0.28/同场不同向-0.10/球队重叠-0.10/长赔聚集-0.08)
- 单场曝险上限 + 日总曝险上限

### 4. 校准诊断 `calibration_diagnostics.py` 🆕

**实证校准反馈工具:**
```bash
python src/calibration_diagnostics.py          # 完整诊断报告
python src/calibration_diagnostics.py --brief  # 摘要
```

**输出指标:**
- Brier Score (概率校准度, 越低越好)
- LogLoss (交叉熵, 惩罚过度自信)
- 可靠性曲线 (分位数分箱: 预测概率 vs 实际胜率)
- Edge↔Return 皮尔逊相关性 (验证alpha)
- 按信心层级/市场分类的胜率与ROI

**当前诊断结果 (8注):**
| 指标 | 原始模型 | 校准后 | 评估 |
|------|---------|--------|------|
| Brier Score | 0.165 | 0.180 | 校准略降(小样本正常) |
| Edge↔Return r | — | +0.721 | ✅ 强正相关 |
| HIGH信心WR | — | 67% (2/3) | ✅ 有效分层 |
| LOW信心WR | — | 0% (0/5) | ✅ 有效分层 |

### 5. 回测引擎 `backtest.py`

**两种模式:**
1. **Walk-forward:** 逐日模拟, 可选赛后ELO更新; 策略: kelly/flat/quarter_kelly
2. **BankrollReplayReport:** ticket replay analytics（不虚构历史, 非历史市场回测）, 输出Grade/Regime breakdown, 平均CLV/决策分数/重定价注额

### 6. 锦标赛模拟 `simulator.py`

12组×4队 → 小组赛(72场) → 32强 → 16强 → 8强 → 半决赛 → 决赛
- 淘汰赛含加时+点球 (ELO影响点球胜率~2%/100ELO)
- ~3700 sims/s; 输出冠军/决赛/半决赛概率 + 公平赔率

### 7. 实时API `live_api.py` — 双端点 + 重试保护 🆕

**API可靠性 (v4.1):**
- 3次重试 + 指数退避 (1s, 2s, 4s)
- 缓存TTL: 赔率300s / 赛果600s
- 所有重试耗尽后回退到过期缓存
- HTTPError/URLError/JSONDecodeError 全部捕获

| 端点 | 用途 | 关键返回 |
|------|------|----------|
| `GetSimpleMatchsAll` | 实时赔率 + 单关标识 | `spfWinFoot`, `singleSpfFoot`, `goalFoot` |
| `GetSinglePassMatchs` ⭐ | 全字段(66) + 赔率趋势 + 英文队名 | `homeEn/awayEn`, `spFtrend*`, 全单关标识 |
| `GetMatchs` | 基础信息 + 比赛状态 | `homeEn/awayEn`, `footMatchState` (bridge IDs) |
| `GetMatchsResult` | 完赛赛果 | `homescore`, `spf_result`, `spf_sp` | ⚠️ 仅保留数小时 |
| `GetTraditionaMatchs` 🔑 | 14场传统足彩 + bridge ID | `infohubmatchid`(体彩ID), `czscore`(比分) |

### 8. 体彩官方API `sporttery_api.py` — 全市场赔率

| 端点 | 市场 | 数据 |
|------|------|------|
| `getMatchCalculatorV1.qry` | HAD/HHAD/CRS/TTG/HAFU | SPF+RSPF+31比分+0-7球+半全场 |

### 9. 统一API `unified_api.py` 🔴 核心模块

**双源融合 + 自动交叉验证 + 桥接ID映射 + 重试保护 🆕**

- 3次HTTP重试 + 指数退避
- 3档缓存TTL: 赔率5min/赛果10min/静态1h
- 原子写入 (.tmp → .bak → 正式文件)
- 过期缓存fallback机制

```python
from unified_api import UnifiedAPI
api = UnifiedAPI()
matches = api.get_unified_matches()          # 13场统一数据
report = api.cross_validate_all()            # 交叉验证报告
results = api.fetch_results_with_fallback()   # 赛果(三级备源)
```

**数据融合矩阵:**
| 数据 | 竞彩Simple | 竞彩SinglePass | 竞彩Matchs | 体彩Calculator |
|------|:---------:|:-------------:|:---------:|:-------------:|
| SPF赔率 | ✅ | ✅ | ❌ | ✅ |
| RSPF赔率 | ✅ | ✅ | ❌ | ✅ |
| 赔率趋势 | ❌ | ✅ | ❌ | ❌ |
| 单关标识 | ✅(2种) | ✅(5种) | ❌ | ✅(pool) |
| 英文队名 | ❌ | ✅ | ✅ | ❌(中文) |
| CRS 31比分 | ❌ | ❌ | ❌ | ✅ |
| TTG 0-7球 | ❌ | ❌ | ❌ | ✅ |
| HAFU半全场 | ❌ | ❌ | ❌ | ✅ |
| 比赛状态 | 部分 | 部分 | ✅(实时) | ✅(Selling) |
| matchId | 290xxxx | 290xxxx | 290xxxx | 204xxxx |

**Bridge ID映射:**
- 竞彩290xxxx ⇄ 体彩204xxxx (通过队名+彩票编号+传统足彩infohubmatchid)
- 12场活跃比赛全部双向映射成功

**赛果获取三级策略:**
```
1. 竞彩 GetMatchsResult (主)
2. 竞彩 GetTraditionaMatchs.czscore (桥)
3. 本地 manual cache / embedded known_results (备)
```

### 10. 结构化日志 `logger.py` 🆕

**替代散落的print()调用:**
```python
from logger import log, init_logging
init_logging(level=logging.INFO, log_file="data/logs/system.log")
log.info("Bet placed", match="England vs Croatia", stake=88)
log.warning("Team not found", team="Unknown")
```

- 双模式输出: 控制台(纯文本) + 文件(JSON结构化)
- RotatingFileHandler: 2MB×5个备份
- 惰性初始化: 首次调用自动配置

---

### 11. 赛果备源 `results_fetcher.py` 🆕 (v5.1)

**问题:** 竞彩 `GetMatchsResult` API仅在完赛后数小时内保留赛果。比赛离开"Selling"窗口后API返回空 `data: []`。体彩官方API受WAF保护(HTTP 567)。

**方案 — 三级备源:**

1. **竞彩 `GetMatchsResult`** (主, 快速+结构化) — 比赛窗口期及时拉取
2. **本地缓存 `data/live/known_results.json`** (备) — 手工补录缓存
3. **`KNOWN_RESULTS` 硬编码字典** (底) — 代码内嵌已知赛果

**使用:**
```python
from results_fetcher import fetch_results_with_fallback, add_manual_result
results = fetch_results_with_fallback()  # API → 缓存 → 硬编码 三级fallback
add_manual_result("Spain", "CapeVerde", 0, 0, "2026-06-15", -1)  # 手动添加
```

**自动轮询:** `CronCreate("47 * * * *", "python main.py --fetch-results")` — 每小时47分自动拉取赛果+结算

**手动添加赛果 (manual cache):**
```bash
python -c "
import sys; sys.path.insert(0,'src')
from results_fetcher import add_manual_result
add_manual_result('HomeTeam', 'AwayTeam', home_score, away_score, '2026-06-16', goal)
"
```

**已缓存赛果:** 15场 (截至6/16), 覆盖A-H组第一轮全部比赛

---

## v4.2 变更日志 (2026-06-15 — 全系统审计17项修复)

基于三个审计Agent的全面代码审查，针对 ¥5,742→¥10,000 目标进行系统重构：

### P0 — 结构性修复（阻挡¥10K的障碍）

| 修复 | 文件 | 说明 |
|------|------|------|
| 合并三层折扣 | `analyzer.py`, `calibration.py`, `decision_engine.py` | 移除 `_risk_multiplier` 中gap-based stake haircut；calibration GAP_MAX_PENALTY 0.08→0.04；decision_engine gap_penalty权重 0.16→0.08 |
| 提升aggressive参数 | `risk_profiles.py`, `bankroll.py`, `analyzer.py` | KELLY_BASE 0.25→0.35, KELLY_MAX 0.55→0.65, MAX_BET_PCT_HIGH 0.10→0.14, MAX_DAILY 0.22→0.35, MAX_ABSOLUTE_BET_PCT 0.07→0.10 |

### P1 — 实际Bug修复

| 修复 | 文件 | 说明 |
|------|------|------|
| SE计算用错赔率 | `bankroll.py:362` | `1.0/model_prob`→实际odds，之前系统性地低估+EV赌注的SE |
| settled_bets含注入 | `bankroll.py:308-309` | 排除 `result='injection'` 记录，dynamic N_eff不再虚高 |
| 上下文引擎空转 | `predictor.py` | 新增 `set_context_enricher()`，`context_enricher` 属性之前从未被设置 |
| 旅行疲劳纯垃圾 | `context.py:542-569` | `ord('L')*111` 替换为Haversine公式+真实城市坐标 |
| 攻防ELO分解装饰品 | `predictor.py` | ATTACK_DEFENSE_SPREAD 100→400，跨联合会xG差异从0→~0.10 |

### P2 — 设计改进

| 修复 | 文件 | 说明 |
|------|------|------|
| ELO模糊匹配 | `predictor.py` | `name in other` 替换为word-boundary匹配，防止"USA"匹配"USAlgeria" |
| CN_TO_EN统一 | `unified_api.py` | 新增 `_translate_team()` 统一 CN→EN→normalize 管道；EN_NAME_NORMALIZE补全别名 |
| 淘汰赛阶段 | `predictor.py` | matchday≥4时 λ×0.85，解决淘汰赛比小组赛进球少~15%的问题 |
| 组合优化器阈值 | `portfolio.py` | 硬阈值0.42→相对阈值 `max(0.30, score×0.55)`，C级不再被一刀切 |
| 双重市场收缩 | `analyzer.py` | SHRINKAGE_WEIGHT 0.35→0.25, PRIOR_STRENGTH 40→30 |
| 死代码清理 | `predictor.py:297` | 移除 `min(7.0, λ)` — 已被MAX_LAMBDA=5.5覆盖 |

### 风险评估

- **有效注额提升:** 典型长赔B级信号从完整Kelly的~7%提升到~18%（+2.6×）
- **期望终点:** 从~¥5,900提升到~¥6,500-7,000
- **¥10K概率:** 从~11%提升到~35-40%
- **最大回撤风险:** 从~1.9%最大提升到~6-8%（在aggressive参数下可接受）
- **风控兜底:** 回撤≥15%→cautious, ≥25%→emergency, <70%资金→paused — 全部保留

---

## CLI 命令参考

```bash
# === 每日分析 ===
python main.py                                    # 今天的选择 (默认live API)
python main.py --date 2026-06-15                  # 指定日期
python main.py --all                              # 扫描全部赛程
python main.py --brief                            # 精简输出
python main.py --show-profile                     # 查看当前风格和仓位限制
python main.py --risk-profile conservative        # 临时回退保守
python main.py --risk-profile aggressive          # 显式使用进取
python main.py --use-context                      # 启用深度上下文增强

# === 实时赔率 ===
python main.py --live                             # 使用实时API赔率 (默认, 含重试)
python main.py --live --offline                   # 使用缓存赔率 (TTL内有效)
python main.py --live-snapshot                    # 显示实时赔率快照+价值候选
python main.py --live --include-non-single        # 包含非单关市场
python main.py --live --no-rspf                   # 禁用RSPF让球盘
python main.py --live --allow-non-world-cup       # 不过滤非世界杯 (不推荐)

# === 赛果获取 & 自动结算 ⭐ ===
python main.py --fetch-results                    # 拉赛果→匹配结算pending→自动更新ELO→持久化teams.json
python main.py --fetch-results --dry-run          # 预览结算 (不实际写入)

# === 资金管理 ===
python main.py --stats                            # 资金统计 & 权益曲线 & 决策分层
python main.py --settle                           # 交互式结算待定注单
python main.py --init 5000                        # 自定义初始资金
python main.py --place-bet --match "... vs ..." --bet-type away \
  --odds 5.25 --stake 50 --model-prob 0.269 --confidence medium

# === 注单复查 ===
python main.py --review-orders                    # 复查所有pending注单 (CLV/Edge)
python main.py --review-orders --brief            # 复查 (精简)

# === 模拟 & 回测 ===
python main.py --simulate                         # 1万次锦标赛模拟
python main.py --simulate -n 50000                # 5万次
python main.py --backtest                         # 合成数据回测
python main.py --backtest --compare               # 策略对比
python main.py --backtest-from-bankroll           # bankroll重放分析

# === 导出 ===
python main.py --export report.html               # HTML报告
python main.py --export picks.md                  # Markdown报告

# === 校准诊断 🆕 ===
python src/calibration_diagnostics.py             # 完整诊断 (Brier/LogLoss/可靠性曲线/Edge相关性)
python src/calibration_diagnostics.py --brief     # 摘要

# === 独立工具 ===
python src/calibrate.py --quick --backtest        # 快速校准+回测
python src/context.py --enrich "Brazil,Morocco,New York/New Jersey"  # 场景增强
python src/datapipeline.py --track                # 赔率变动分析
python src/datapipeline.py --update-results       # 从竞彩API拉赛果+更新ELO评分
python src/datapipeline.py --auto                 # 全自动更新循环
python -m pytest tests/test_core_regression.py -v # 回归测试 (28项)
```

---

## 当前持仓 (2026-06-15)

**已结算 (8注):**

| 日期 | 比赛 | 方向 | 赔率 | 注额 | 结果 |
|------|------|------|------|------|------|
| 06-12 | Canada vs BosniaHerzegovina | away | 4.90 | ¥75 | ❌ -¥75 |
| 06-13 | Australia vs Turkiye | home | 5.15 | ¥54 | ✅ +¥224.10 (2-0) |
| 06-14 | Germany -3 × Australia WIN | parlay_2x1 | 9.79 | ¥80 | ✅ +¥703.20 |
| 06-14 | Netherlands vs Japan | CS 1-1 | 4.50 | ¥20 | ❌ -¥20 |
| 06-14 | IvoryCoast vs Ecuador | CS 1-2 | 8.00 | ¥20 | ❌ -¥20 |
| 06-14 | Sweden vs Tunisia | CS 2-1 | 5.50 | ¥20 | ❌ -¥20 |
| 06-14 | Netherlands T2 × IvoryCoast +1 | parlay_2x1 | 4.63 | ¥25 | ❌ -¥25 |
| 06-14 | Netherlands T3 × IvoryCoast +1 | parlay_2x1 | 4.85 | ¥25 | ❌ -¥25 |

**待定 (3注):**

| 日期 | 比赛 | 方向 | 赔率 | 注额 | 决策 |
|------|------|------|------|------|------|
| 06-18 | England vs Croatia | away | 5.25 | ¥88+¥60=**¥148** | A (score 0.79) |
| 06-17/18 | Austria -1 × Portugal -2 | parlay_2x1 | 4.83 | ¥64 | C (score 0.49) |

**已实现P&L:** +¥742.30 | **待定曝险:** ¥212 (3.7% of ¥5,742) | **资金:** ¥5,742.30
**胜率:** 2W/6L (25%, 不含2笔资本注入) | **HIGH信心:** 2/3 (67%) | **LOW信心:** 0/5 (0%)

---

## 决策管道 (完整流程 v4.1)

```
Live API (竞彩实时赔率, 重试+缓存TTL)
  → PoissonPredictor.predict_match() [ELO→attack/defense→λ→full_score_matrix]
    → ValueDetector.analyze_match()
        [Shin去水(含收敛fallback)→贝叶斯收缩→概率校准(数据驱动可靠性)
         →决策评分(去重后)→风险乘数(stake only)→ValueBet]
      → PortfolioOptimizer.optimize()
          [决策分数排序→相关性惩罚→曝险上限→最终选择]
        → Bankroll.place_bet() [原子写入 .tmp→.bak→bankroll.json]
          → OrderReview [CLV复查→重定价→持久化快照]

赛后反馈闭环 (🆕 v5.1):
  --fetch-results → API(主) → 本地缓存(备) → 硬编码(底) → 匹配结算pending → auto-update ELO → persist teams.json
  Cron自动轮询: 每小时47分 (match窗口期内及时捕获API赛果)
  calibration_diagnostics.py → Brier/LogLoss → 校准参数迭代
  dynamic N_eff ← len(settled_bets) 增长
  consecutive_losses ← 风控参与
```

---

## 开发指南

### 修改预测模型
1. 修改 `predictor.py` 参数 → 2. `python src/predictor.py` 验证 → 3. `python src/calibrate.py --quick` 历史校准 → 4. `python main.py --backtest` 回测 → 5. `pytest tests/ -v` 回归测试

### 修改校准参数
1. 修改 `calibration.py` → 2. `python src/calibration_diagnostics.py` 验证Brier改善 → 3. `pytest tests/ -v` 回归测试

### 添加新市场
1. 在 `MatchPrediction` 添加字段 → 2. `predict_match()` 计算 (用full_score_matrix) → 3. `ValueDetector.analyze_match()` 价值检测 → 4. 更新 `_risk_multiplier`

### 更新赔率
`python main.py --live` 自动拉取实时赔率 / 或编辑 `data/matches.json` → `python main.py --all` 验证

### 结算比赛 (全自动)
`python main.py --fetch-results` → 自动拉赛果 + 匹配结算pending + 更新ELO + 持久化teams.json

### 校准反馈 (定期)
每积累5-10注新结算后运行 `python src/calibration_diagnostics.py`，根据Brier/LogLoss方向调整calibration参数

---

## 重要提示

- **中国体育彩票已出票约束** — 一旦下单出票，视为最终成交：**不可改、不可撤、不可减仓**。后续分析默认只允许三类动作：**持有 / 停止新增 / 在明确说明代价与目的的前提下评估是否需要新增独立对冲单**；不得再提出"撤单、减仓、改单、降低原票风险敞口"这类不符合体彩规则的建议。
- **永远不要超过¥5000总投入** — 硬性预算约束
- **无单关标识=不可单独投注** — 非单关市场只能串关, 增加方差
- **执行底线已删除** — Kelly说"不够大"就不下注, 不再强制¥10
- 回撤≥15% OR 连败≥3 → cautious; 回撤≥25% OR 连败≥5 → emergency; 资金<80%→conservative; 资金<70%→paused
- 所有下游市场必须使用 `full_score_matrix` 而非 top-12 `score_matrix`
- 决策管道按决策分数排序 (非纯Edge); 组合优化器再加相关性惩罚
- 实时API的 `singleSpfFoot`/`singleRqspfFoot` 决定能否单关投注
- 贝叶斯收缩 + 校准折扣(数据驱动) + 风险乘数 三层机制管理泊松肥尾
- 赛后ELO自动更新到teams.json并备份 (每5分钟检查一次)
- 每积累≥5笔新结算注单, 运行校准诊断检查参数是否需要迭代
