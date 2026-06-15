# World Cup 2026 中国体育彩票 竞彩足球分析系统

> **Role:** 你是一个专业的世界杯博彩分析Agent，服务于中国体育彩票竞彩足球投注。
> **输出规范:** 队名使用 `English(中文)` 格式，禁止使用国旗emoji及装饰性图标，保持纯文本输出。
> **总投入金额:** ¥5,000 RMB
> **风险偏好:** aggressive 进取增长型（可用 `--risk-profile` 回退 conservative/balanced）
> **数据来源:** 赔率 → 竞彩API `GetSimpleMatchsAll` + 体彩官方API交叉验证，赛果 → 竞彩API `GetMatchsResult` + WebSearch备源，ELO评分 → `data/teams.json`
> **API文档:** `docs/live-odds-api.md` (完整端点/字段说明) | SPA: `jj.zhenzhunsp.cn` (好运计算器) | 体彩官方: `m.sporttery.cn`
> **静态赔率备源:** `data/matches.json` (离线参考)
> **交叉验证:** `src/sporttery_api.py` — 体彩官方算器API (HAD/HHAD/CRS/TTG/HAFU全市场)
> **当前资金:** ¥5,742.30 (已结算8注, ROI +14.8%, 2注pending)

---

## 项目架构

```
WorldCup2026/
├── main.py                # CLI入口 (argparse)，统一调度所有功能
├── requirements.txt       # numpy, scipy, rich, tabulate
├── CLAUDE.md              # 本文件 — 项目文档 & AI Agent 指南
├── AGENTS.md              # 旧版agent指南 (已过时，以此CLAUDE.md为准)
├── _audit_bets.py         # 独立投注审计脚本
├── data/
│   ├── teams.json         # 48支球队 ELO/FIFA排名/联合会/分组 (A-L)
│   ├── matches.json       # 24场小组赛 赔率(竞彩1X2)/时间/场地
│   ├── settings.json      # 工作区默认: risk_profile=aggressive, total_budget=2000
│   ├── bankroll.json      # 持久化资金 (Bet v4格式, 初始¥2000, 当前¥1925)
│   ├── bankroll.json.bak  # 自动备份 (每次save生成)
│   ├── context/
│   │   └── injuries.json  # 伤病/停赛信息
│   └── live/
│       ├── current_odds.json  # 最近一次API赔率快照缓存
│       └── match_results.json # 最近一次API赛果快照缓存
├── docs/
│   └── live-odds-api.md   # 竞彩实时API完整文档 (端点/字段/队名映射)
└── src/
    ├── predictor.py       # v3 泊松预测引擎 (ELO→xG→比分分布)
    ├── bankroll.py        # v2 自适应凯利 + 回撤控制 (Bet v4扩展)
    ├── analyzer.py        # v2 Shin去水 + 多市场价值发现 + 贝叶斯收缩
    ├── risk_profiles.py   # 4档风格: conservative/balanced/aggressive/paused
    ├── calibration.py     # 概率校准层 (可靠性→校准概率)
    ├── decision_engine.py # 统一决策评分 A/B/C/D + 市场状态分类
    ├── portfolio.py       # 相关性感知组合优化 (替代纯贪心)
    ├── live_api.py        # 竞彩实时API适配器 (中文映射/SPF/RSPF)
    ├── sporttery_api.py   # 体彩官方API适配器 (HAD/HHAD/CRS/TTG/HAFU)
    ├── unified_api.py     # 🔴 双源统一API (自动融合+交叉验证+ID桥接)
    ├── order_review.py    # 待定注单复查 (CLV/Edge重算/决策快照)
    ├── backtest.py        # Walk-forward回测 + bankroll ticket-level重放
    ├── simulator.py       # 蒙特卡洛锦标赛模拟器 (12组→32强→决赛)
    ├── calibrate.py       # 历史校准 (2014/2018/2022 三届世界杯)
    ├── context.py         # 上下文增强 (场地/海拔/伤病/形势/旅行疲劳)
    ├── datapipeline.py    # 数据管道 (赔率爬取/赛果追踪/ELO自动更新)
    ├── workspace_config.py# 工作区配置读取 (settings.json默认值)
    └── ui.py              # Rich终端UI + HTML/Markdown报告导出
```

---

## 核心模型说明

### 1. 预测引擎 `predictor.py` — PoissonPredictor v3

**管道:** ELO评分 → 进攻/防守ELO分解 → 期望进球(λ) → 零膨胀Dixon-Coles泊松 → 完整比分概率矩阵 → 所有市场

**关键参数 (2026-06 校准后):**

| 参数 | 值 | 说明 |
|------|-----|------|
| HOME_ADVANTAGE_ELO | 80 | 中立场地的主场优势 (从100下调) |
| HOST_BONUS | 50 | 主办国额外加成 (美/墨/加) |
| ELO_SCALE | 400 | 标准ELO换算系数 |
| LEAGUE_AVG_GOALS | 1.42 | 世界杯场均进球/队 (~2.84总进球) |
| GOAL_ELO_SENSITIVITY | 0.0050 | ELO差异→进球期望敏感度 (从0.0035上调) |
| DIXON_COLES_RHO | 0.0 | DC低比分相关性 (校准发现独立泊松最优) |
| ZERO_INFLATION_BASE | 0.06 | 零膨胀基础概率 (解决0-0低估) |
| ZERO_INFLATION_DECAY | 0.03 | 零膨胀衰减率 |
| MAX_GOALS | 8 | 泊松截断上限 |
| MAX_LAMBDA | 5.5 | xG上限 (防止极端大比分) |
| MIN_LAMBDA | 0.25 | xG下限 (弱队保留威胁) |
| ATTACK_DEFENSE_SPREAD | 100 | ELO攻击/防守分解幅度 |

**v3 新增机制:**
- **Attack/Defense Decomposition:** ELO分解为进攻/防守ELO，联合会风格影响分解 (CONMEBOL=0.55偏进攻, AFC=0.45/OFC=0.40偏防守)
- **Zero-Inflated Poisson:** `P(0,0) = π + (1-π)×Poisson(0)×Poisson(0)` 其中 `π = max(0.01, 0.06 - 0.03×max(0, λ_total - 1.0))`
- **full_score_matrix:** 独立于top-12展示矩阵；所有下游市场必须使用完整归一化矩阵 (之前bug: top-12矩阵严重高估深盘覆盖概率)
- **Regularization:** 1X2概率以α=0.2向先验(38/27/35)收缩

**支持市场:** 1X2 / Correct Score (top-12) / Over/Under (0.5-4.5) / BTTS / Asian Handicap (任意盘口) / RSPF (三路让球) / Exact Total Goals

### 2. 资金管理 `bankroll.py` — Bankroll v2 (Bet v4)

**Bet v4 新增字段:** `bet_id`(SHA1), `placed_at`/`settled_at`(ISO), `legs`(串关腿), `book_snapshot`, `review_snapshot`, `decision_snapshot`, `source_snapshot_hash`, `strategy_version`

**自适应凯利公式:**

默认值 (Bankroll类属性) 被 `risk_profiles.py` 覆盖:

| 参数 | 类默认 | aggressive | balanced | conservative |
|------|--------|-----------|----------|-------------|
| KELLY_BASE | 0.15 | 0.25 | 0.20 | 0.15 |
| KELLY_MAX | 0.40 | 0.55 | 0.48 | 0.40 |
| UNCERTAINTY_N_EFF | 128 | 96 | 112 | 128 |
| UNCERTAINTY_MIN_DISCOUNT | 0.25 | 0.35 | 0.30 | 0.25 |
| MAX_ABSOLUTE_BET | ¥300 | ¥180 | ¥150 | ¥120 |
| MIN_BET | ¥10 | ¥10 | ¥10 | ¥10 |
| MIN_EDGE | 2.0% | 1.5% | 1.8% | 2.0% |

**凯利不确定性折扣:** `discount = 1/(1+1/SNR²)`, clamped to `[MIN_DISCOUNT, 1]`
**最终kelly_fraction:** `edge_scaling × uncertainty_discount × confidence_mult × drawdown_mult`

**风控层级:**

| 模式 | 触发条件 | Kelly折扣 | 单注上限 | 日曝险上限 | 总待定曝险 |
|------|----------|-----------|----------|------------|-----------|
| 🟢 normal | DD < 15% | 1.0× | 高10%/中6%/低4% | 22% | 60% |
| 🟡 cautious | DD ≥ 15% | 0.6× | 按折扣 | 15% | 38% |
| 🔴 emergency | DD ≥ 25% | 0.3× | 统一4% | 10% | 18% |

**硬性限制:** 单注¥350(agg)/¥150(bal)/¥120(con) | 最低¥10 | 单场曝险≤18% | 资金<80%自动降conservative | 资金<70%自动paused(暂停新增)

### 3. 价值发现 `analyzer.py` — ValueDetector v2

**多层级处理管道:**
```
原始模型概率 → 贝叶斯收缩(向市场) → 概率校准(可靠性加权) → 决策评分(A/B/C/D) → 风险乘数(长赔/弱CI) → 组合优化(相关性) → 最终注额
```

**去水方法:** Shin's method (主) / Power method / Multiplicative (简)

**贝叶斯收缩 `shrinkage_prob()`:**
- 将模型概率向市场隐含概率收缩: aggressive=25%市场权重/30伪计数, balanced=30%/35, conservative=35%/40

**概率校准 `calibration.py` — ProbabilityCalibrator:**
- 基础可靠性: 1X2=0.78, RSPF=0.72, O/U=0.74, BTTS=0.72, Parlay=0.52
- 赔率区间折扣: <2.0 +0.08, 2-3 +0.03, 3-4 -0.03, 4-6 -0.07, ≥6 -0.14
- 模型-市场差距惩罚 + 非单关惩罚 + 弱CI惩罚 + 长赔折扣
- `calibrated_prob = reliability × model + (1-reliability) × market`

**决策引擎 `decision_engine.py` — DecisionEngine:**
- 多因素评分 (0-1): 校准Edge(0.24) + 原始Edge(0.12) + 可靠性(0.22) - 差距惩罚(0.16) + 显著性/单关/状态/长赔修正
- 分级: A(≥0.72)/B(≥0.56)/C(≥0.36)/D(拒绝)
- 动作: bet / small_bet / reject
- 市场状态: stable / volatile / suspect (赔率/差距/变动综合)
- stake_multiplier: A×1.00/B×0.78/C×0.48 × 状态折扣 (stable×1.00/volatile×0.82/suspect×0.60)

**置信度分级 (经风险调整后):**
- 🟢 High: Edge ≥ 10% (长赔≥4.0 自动降medium, 极端长赔+大差距 降low)
- 🟡 Medium: Edge ≥ 5%
- 🟠 Low: Edge ≥ 1.5%(agg)/1.8%(bal)/2.0%(con)

**组合优化 `portfolio.py` — PortfolioOptimizer:**
- 按决策分数(非纯Edge)排序 → 相关性惩罚 (同场同向-0.28/同场不同向-0.10/球队重叠-0.10/长赔聚集-0.08)
- 单场曝险上限 + 日总曝险上限

### 4. 回测引擎 `backtest.py`

**两种模式:**
1. **Walk-forward:** 逐日模拟, 可选赛后ELO更新; 策略: kelly/flat/quarter_kelly
2. **BankrollReplayReport:** ticket-level分析 (不虚构历史), 输出Grade/Regime breakdown, 平均CLV/决策分数/重定价注额

### 5. 锦标赛模拟 `simulator.py`

12组×4队 → 小组赛(72场) → 32强 → 16强 → 8强 → 半决赛 → 决赛
- 淘汰赛含加时+点球 (ELO影响点球胜率~2%/100ELO)
- ~3700 sims/s; 输出冠军/决赛/半决赛概率 + 公平赔率

### 6. 实时API `live_api.py` — 双端点全覆盖

| 端点 | 用途 | 关键返回 |
|------|------|----------|
| `GetSimpleMatchsAll` | 实时赔率 + 单关标识 | `spfWinFoot`, `singleSpfFoot`, `goalFoot` |
| `GetSinglePassMatchs` ⭐ | 全字段(66) + 赔率趋势 + 英文队名 | `homeEn/awayEn`, `spFtrend*`, 全单关标识 |
| `GetMatchs` | 基础信息 + 比赛状态 | `homeEn/awayEn`, `footMatchState` (bridge IDs) |
| `GetMatchsResult` | 完赛赛果 | `homescore`, `spf_result`, `spf_sp` |
| `GetTraditionaMatchs` 🔑 | 14场传统足彩 + bridge ID | `infohubmatchid`(体彩ID), `czscore`(比分) |

### 7. 体彩官方API `sporttery_api.py` — 全市场赔率

| 端点 | 市场 | 数据 |
|------|------|------|
| `getMatchCalculatorV1.qry` | HAD/HHAD/CRS/TTG/HAFU | SPF+RSPF+31比分+0-7球+半全场 |

### 8. 统一API `unified_api.py` 🔴 核心模块

**双源融合 + 自动交叉验证 + 桥接ID映射**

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
3. WebSearch (备)
```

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
python main.py --use-context                      # 启用上下文增强

# === 实时赔率 ===
python main.py --live                             # 使用实时API赔率 (默认)
python main.py --live --offline                   # 使用缓存赔率
python main.py --live-snapshot                    # 显示实时赔率快照+价值候选
python main.py --live --include-non-single        # 包含非单关市场
python main.py --live --no-rspf                   # 禁用RSPF让球盘
python main.py --live --allow-non-world-cup       # 不过滤非世界杯 (不推荐)

# === 赛果获取 & 自动结算 ⭐ ===
python main.py --fetch-results                    # 从API拉赛果+自动匹配结算pending注单
python main.py --fetch-results --dry-run          # 预览结算 (不实际写入)

# === 资金管理 ===
python main.py --stats                            # 资金统计 & 权益曲线 & 决策分层
python main.py --settle                           # 交互式结算待定注单
python main.py --init 2000                        # 自定义初始资金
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

# === 独立工具 ===
python src/calibrate.py --quick --backtest        # 快速校准+回测
python src/context.py --enrich "Brazil,Morocco,New York/New Jersey"  # 场景增强
python src/datapipeline.py --track                # 赔率变动分析
python src/datapipeline.py --update-results       # 从竞彩API拉赛果+更新ELO评分
python src/datapipeline.py --auto                 # 全自动更新循环
python -m pytest tests/test_core_regression.py -v # 回归测试 (17项)
```

---

## 风险配置速查

| 配置项 | aggressive | balanced | conservative |
|--------|-----------|----------|-------------|
| Kelly base/max | 0.25/0.55 | 0.20/0.48 | 0.15/0.40 |
| Max absolute bet | ¥350 | ¥150 | ¥120 |
| Daily exposure (normal) | 22% | 15% | 12% |
| Total pending exposure | 60% | 40% | 30% |
| Min edge | 1.5% | 1.8% | 2.0% |
| Shrinkage (market weight) | 25% | 30% | 35% |
| Longshot stake mult | ×0.85 | ×0.62 | ×0.50 |
| Longshot max confidence | medium | medium | low |

**自动降级:** 资金<80%→conservative | 资金<70%→paused(暂停新增, 仅结算/复盘)

---

## 数据文件格式

### bankroll.json — Bet v4 格式 (自动管理)
```json
{
  "initial_capital": 2000.0,
  "current_capital": 1925.0,
  "history": [{
    "bet_id": "fc64049e5e",
    "date": "2026-06-12",
    "match": "Canada vs BosniaHerzegovina",
    "bet_type": "away",
    "odds": 4.90,
    "stake": 75.0,
    "model_prob": 0.279,
    "edge": 0.367,
    "confidence": "high",
    "market": "1X2",
    "result": "loss",
    "profit": -75.0,
    "placed_at": "",
    "settled_at": "2026-06-13T10:55:20",
    "legs": [],
    "book_snapshot": {},
    "review_snapshot": {},
    "decision_snapshot": {},
    "source_snapshot_hash": "",
    "strategy_version": "v4"
  }]
}
```

---

## 当前持仓 (2026-06-15)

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
| 06-18 | England vs Croatia | away | 5.25 | ¥88 | ⏳ 06-18 |
| 06-17 | Austria -1 × Portugal -2 | parlay_2x1 | 4.83 | ¥64 | ⏳ 06-17/18 |

**已实现P&L:** +¥742.30 | **待定曝险:** ¥152 (5.5% of ¥2,742.30) | **资金:** ¥2,742.30

---

## 决策管道 (完整流程)

```
Live API (竞彩实时赔率)
  → PoissonPredictor.predict_match() [ELO→attack/defense→λ→full_score_matrix]
    → ValueDetector.analyze_match()
        [Shin去水→贝叶斯收缩→概率校准→决策评分→风险乘数→ValueBet]
      → PortfolioOptimizer.optimize()
          [决策分数排序→相关性惩罚→曝险上限→最终选择]
        → Bankroll.place_bet() [原子写入 .tmp→.bak→bankroll.json]
          → OrderReview [CLV复查→重定价→持久化快照]
```

---

## 开发指南

### 修改预测模型
1. 修改 `predictor.py` 参数 → 2. `python src/predictor.py` 验证 → 3. `python src/calibrate.py --quick` 历史校准 → 4. `python main.py --backtest` 回测 → 5. `pytest tests/ -v` 回归测试

### 添加新市场
1. 在 `MatchPrediction` 添加字段 → 2. `predict_match()` 计算 (用full_score_matrix) → 3. `ValueDetector.analyze_match()` 价值检测 → 4. 更新 `_risk_multiplier`/`_risk_adjusted_confidence`

### 更新赔率
`python main.py --live` 自动拉取实时赔率 / 或编辑 `data/matches.json` → `python main.py --all` 验证

### 结算比赛
1. `python main.py --fetch-results` 自动从竞彩API拉赛果并匹配结算pending注单
2. `python main.py --settle` 手动交互式结算 (备用)
3. `python src/datapipeline.py --update-results` 拉赛果 + 自动更新ELO评分

---

## 重要提示

- **中国体育彩票已出票约束** — 一旦下单出票，视为最终成交：**不可改、不可撤、不可减仓**。后续分析默认只允许三类动作：**持有 / 停止新增 / 在明确说明代价与目的的前提下评估是否需要新增独立对冲单**；不得再提出"撤单、减仓、改单、降低原票风险敞口"这类不符合体彩规则的建议。
- **永远不要超过¥5000总投入** — 硬性预算约束
- 回撤≥15% → cautious; 回撤≥25% → emergency; 资金<80%→conservative; 资金<70%→paused
- 所有下游市场必须使用 `full_score_matrix` 而非 top-12 `score_matrix` (修复RSPF/AH定价偏误)
- 决策管道已从纯Edge排序升级为多因素评分 (校准概率 × 可靠性 × 市场状态 × 相关性)
- 实时API的 `singleSpfFoot`/`singleRqspfFoot` 决定能否单关投注
- 贝叶斯收缩 + 长赔置信度上限 + 风险乘数 三层机制管理泊松肥尾
