# WorldCup2026 第二轮深度审计整改与全面升级计划

- 项目目录：`C:\Users\17330\Desktop\WorldCup2026`
- 计划版本：`phase2`
- 生成日期：`2026-06-16`
- 适用范围：**模型一致性 / 资金一致性 / 数据一致性 / 回测与赛果链一致性**
- 前置状态：
  - 第一轮系统整改已完成并推送：`codex/system-remediation`
  - 当前系统已具备：
    - 统一核心层 `src/core.py`
    - replay-backed `src/bankroll.py`
    - `results_fetcher.py`
    - 结构化串关结算
    - `ruff` 全绿
    - `pytest` 通过

---

## 0. 先给结论

第二轮不要再把重点放在“继续调模型参数”上。  
当前最该解决的是：

1. **同一场比赛内部存在两套概率语义**
2. **同一套系统内部存在两条赛果真相链**
3. **外部补录与正式下注路径还不是同一套风控契约**
4. **上下文增强里仍有方向性错误，会把错误信号注入模型**
5. **手工单、回放单、自动单的 market baseline 还不统一**

### 第二轮目标

把系统从：

- “已经能稳定运行”

升级到：

- “模型、资金、数据三条主链语义统一”
- “所有核心状态有单一真相源”
- “所有热路径可做一致性验证”

---

## 1. 第二轮问题定义

本轮聚焦的不是单点 bug，而是**系统契约不一致**。

### 1.1 模型链问题

- `predictor.py` 中：
  - `1X2` 结果经过正则化
  - 但 `full_score_matrix`、`OU`、`BTTS`、`AH` 仍基于原始分布
- 导致：
  - `1X2` 执行概率与其他市场分布不处于同一概率层

### 1.2 资金链问题

- `recommended_stake()` 与 `place_bet()` 的 cap 规则并不完全同构
- `record_external_bet()` 仍可绕过实时风控限制
- 手工补录、历史导入、实时外部票，语义没有完全拆开

### 1.3 数据链问题

- `results_fetcher.py` 和 `unified_api.py` 各自维护一套结果 fallback
- 当前仍存在：
  - CLI 看见的赛果集合
  - UnifiedAPI 看见的赛果集合
  - 来源优先级
  - 对缓存 / known_results 的使用方式
  不完全一致

### 1.4 上下文链问题

- `context.py` 中旅行疲劳基于“home_base ↔ away_base 距离”
- 真实应该是“team_base ↔ venue 距离差”
- 这会把错误方向的修正注入 `effective_diff`

### 1.5 回放链问题

- `backtest-from-bankroll` 当前是 **ticket replay analytics**
- 不是完整意义上的 historical market backtest
- 但路径命名和用户直觉之间仍容易混淆

---

## 2. 第二轮总体原则

### 2.1 核心原则

1. **先统一语义，再扩展能力**
2. **先消灭双真相，再谈精细调参**
3. **先做单一契约，再做更多市场**
4. **所有正式状态必须有 provenance**
5. **所有推断值必须有质量标签**

### 2.2 执行原则

1. 一次只改一条主链
2. 每条主链都必须新增 invariant tests
3. 每条主链都必须提供 dry-run 或 side-effect-free 验证方式
4. 每个阶段结束都必须可以独立验收

---

## 3. 第二轮整改范围

---

### 3.1 必改文件

- `C:\Users\17330\Desktop\WorldCup2026\src\predictor.py`
- `C:\Users\17330\Desktop\WorldCup2026\src\context.py`
- `C:\Users\17330\Desktop\WorldCup2026\src\bankroll.py`
- `C:\Users\17330\Desktop\WorldCup2026\src\analyzer.py`
- `C:\Users\17330\Desktop\WorldCup2026\src\unified_api.py`
- `C:\Users\17330\Desktop\WorldCup2026\src\results_fetcher.py`
- `C:\Users\17330\Desktop\WorldCup2026\main.py`

### 3.2 建议新增文件

- `C:\Users\17330\Desktop\WorldCup2026\src\result_store.py`
- `C:\Users\17330\Desktop\WorldCup2026\tests\test_invariants.py`
- `C:\Users\17330\Desktop\WorldCup2026\data\model_registry\calibration.json`
- `C:\Users\17330\Desktop\WorldCup2026\docs\phase2-consistency-upgrade-plan.md`（本文件）

### 3.3 文档同步范围

- `C:\Users\17330\Desktop\WorldCup2026\AGENTS.md`
- `C:\Users\17330\Desktop\WorldCup2026\CLAUDE.md`

---

## 4. 第二轮分阶段实施计划

---

# Phase A — 单一契约硬化（P0）

目标：消灭模型 / 资金 / 赛果三条主链中的“双语义 / 双真相 / 双入口”

---

## A1. 拆分预测对象：raw 概率层 vs execution 概率层

### 问题

当前 `MatchPrediction` 中：

- `prob_home/prob_draw/prob_away` 已经做过先验收缩
- `full_score_matrix` 仍是原始 Poisson/DC/ZI 分布
- `over_under` / `btts` / `handicap_prob` 继续沿用原始分布

这会导致对象内部“同名概率”并不属于同一语义层。

### 目标

把预测结果拆成两层：

#### 1）原始模型层

- `raw_prob_home`
- `raw_prob_draw`
- `raw_prob_away`
- `full_score_matrix`
- `raw_expected_score`

#### 2）执行层

- `exec_prob_home`
- `exec_prob_draw`
- `exec_prob_away`
- `exec_expected_score`
- `exec_fair_odds_*`

### 修改点

#### 文件
- `src/predictor.py`

### 具体动作

1. 修改 `MatchPrediction` 数据结构
2. 在 `predict_match()` 中：
   - 先计算 raw 1X2
   - 再计算 exec 1X2
3. `fair_odds_*` 改为明确基于 exec 层
4. `expected_score` 字段需要拆分或重命名
5. 下游引用统一梳理：
   - `analyzer.py`
   - `backtest.py`
   - `ui.py`
   - `order_review.py`

### 验收标准

必须满足：

1. `raw_prob_home + raw_prob_draw + raw_prob_away == 1`
2. `raw_prob_*` 与 `full_score_matrix` 汇总完全一致
3. `exec_prob_*` 与 raw 层显式不同，但字段名不可混淆
4. AH / OU / BTTS 全部显式标注使用 raw 层
5. 下注决策链显式使用 exec 层

### 新增测试

在 `tests/test_invariants.py` 中新增：

- `test_raw_1x2_matches_full_score_matrix`
- `test_exec_probs_are_explicitly_separate_from_raw_probs`
- `test_derived_markets_use_raw_distribution_only`

---

## A2. 严格队名解析模式（strict identity mode）

### 问题

当前 `predictor.get_elo()` 仍允许：

- unresolved team → warning → fallback 1700

这不适合生产链。

### 目标

把“未知队名”从 silent degradation 改成：

- **live/settlement/unified path：hard fail or quarantine**
- **research/demo path：显式 fallback**

### 修改点

#### 文件
- `src/predictor.py`
- `src/live_api.py`
- `src/unified_api.py`
- `main.py`

### 具体动作

1. 在 `PoissonPredictor` 中保留 `strict_team_lookup`
2. 在生产链 `build_components()` 中可按模式启用 strict
3. 对 live matches 增加 quarantine 列表
4. 对 unresolved match：
   - 不进入选票生成
   - 记录日志
   - 输出告警摘要
5. `ui` 或 CLI 中显示：
   - skipped by identity mismatch

### 验收标准

1. live 模式下未知球队不会默默进入模型
2. unresolved team 会进入 quarantine，而不是直接 1700
3. research/demo 模式仍可显式 fallback

### 新增测试

- `test_strict_team_lookup_rejects_unknown_team_in_live_mode`
- `test_research_mode_can_explicitly_fallback_unknown_team`

---

## A3. 收口赛果真相：引入 `result_store.py`

### 问题

当前有两套赛果获取逻辑：

1. `results_fetcher.fetch_results_with_fallback()`
2. `UnifiedAPI.fetch_results_with_fallback()`

返回对象、来源优先级、缓存使用方式均不同。

### 目标

建立唯一赛果服务层：

- `src/result_store.py`

作为：

- CLI 结算主入口
- UnifiedAPI 结果视图入口
- 回放/复盘/对账统一入口

### 设计目标

统一输出结构，例如：

```python
ResultRecord(
    match_key,
    home,
    away,
    home_score,
    away_score,
    half_score,
    date,
    source,
    source_priority,
    fetched_at,
    freshness_seconds,
    bridge_used,
    raw,
)
```

### 修改点

#### 文件
- 新增 `src/result_store.py`
- `src/results_fetcher.py`
- `src/unified_api.py`
- `main.py`

### 具体动作

1. 把 API / traditional / cache / known_results 逻辑收口到 `result_store.py`
2. `results_fetcher.py` 改成该服务的轻包装或兼容层
3. `UnifiedAPI.fetch_results_with_fallback()` 删除本地重复实现，改调 `result_store`
4. 统一 source priority：
   - `jingcai_api`
   - `jingcai_traditional_bridge`
   - `manual_cache`
   - `known_results`
5. 增加 provenance 字段

### 验收标准

1. `main.py --fetch-results` 与 `UnifiedAPI.fetch_results_with_fallback()` 看见同一结果集合
2. 相同 match_key 的来源优先级一致
3. 所有赛果对象有统一 source 标记

### 新增测试

- `test_result_store_returns_same_match_set_for_cli_and_unified_api`
- `test_result_store_source_priority_is_stable`
- `test_known_results_only_fill_missing_api_results`

---

## A4. 统一注额上限契约（single cap contract）

### 问题

当前：

- `recommended_stake()` 用一套 cap
- `_validate_bet_inputs()` 用另一套 cap
- 手工落单与系统推荐并不完全同一条约束链

### 目标

抽出唯一上限函数：

- `effective_ticket_cap(...)`

供以下所有路径共用：

1. 推荐注额
2. 手工下单
3. 外部录单
4. review reprice
5. future hedge module

### 修改点

#### 文件
- `src/bankroll.py`

### 具体动作

1. 新增 `effective_ticket_cap(...)`
2. `recommended_stake()` 改为调用此函数
3. `_validate_bet_inputs()` 改为调用此函数
4. 错误信息统一输出 cap 细项
5. `MAX_ABSOLUTE_BET` 与 `MAX_ABSOLUTE_BET_PCT` 同时纳入正式约束

### 验收标准

1. 推荐路径和持久化路径对同一 stake 的 accept/reject 一致
2. `MAX_ABSOLUTE_BET` 不再只作用于推荐，不作用于录单
3. per-match / daily / pending 三层 cap 都通过单一函数可解释

### 新增测试

- `test_recommended_stake_and_place_bet_share_same_cap_contract`
- `test_static_and_dynamic_caps_both_apply`
- `test_match_daily_pending_caps_have_same_source_of_truth`

---

## A5. 拆分外部录单语义：历史导入 vs 实时外部票

### 问题

当前 `record_external_bet()` 实际绕开了实时风控限制。

### 目标

拆成两个正式入口：

#### 1）历史导入
- `record_historical_import()`

#### 2）实时外部已出票补录
- `record_live_external_bet()`

### 设计原则

#### 历史导入
- 可 bypass exposure checks
- 必须：
  - `import_reason`
  - `imported=True`
  - `import_batch_id`
  - `source_type`

#### 实时外部票
- 必须经过正式 cap / exposure checks
- 只允许“来源不同”，不允许“规则不同”

### 修改点

#### 文件
- `src/bankroll.py`
- `_record_parlay.py`
- `main.py`

### 具体动作

1. 废弃现有宽泛 `record_external_bet()`
2. 改为两个清晰 API
3. `_record_parlay.py` 默认只支持历史导入或 dry-run
4. CLI 后续如扩展外部录票，必须显式指定类型

### 验收标准

1. 历史导入不会伪装成实时风控通过的票
2. 实时外部票不能绕过 exposure checks
3. replay/report 中可以区分 imported vs live-external

### 新增测试

- `test_historical_import_is_marked_and_quarantined_from_live_risk`
- `test_live_external_bet_must_pass_same_exposure_checks`

---

# Phase B — 数据血缘与质量标签（P1）

目标：让系统不仅能算，还能解释“这些值从哪来、质量如何”

---

## B1. 给核心对象加 provenance / quality tags

### 目标对象

#### 赛果对象
- `source`
- `source_priority`
- `fetched_at`
- `freshness_seconds`
- `bridge_used`

#### 注单对象
- `market_prob_source`
- `market_prob_quality`
- `odds_snapshot_quality`
- `identity_resolution_mode`

#### 预测对象
- `model_version`
- `context_applied`
- `context_components`
- `probability_layer`

### 修改点

- `src/result_store.py`
- `src/bankroll.py`
- `src/analyzer.py`
- `src/predictor.py`
- `src/ui.py`

### 验收标准

1. 导出报告中能看见 provenance 摘要
2. replay report 可按 source / quality 分组
3. manual tickets 与 auto tickets 可区分 baseline 质量

---

## B2. schema version 化

### 目标

以下数据文件必须有 schema version：

- `data/bankroll.json`
- `data/live/known_results.json`
- `data/live/unified_matches.json`
- `data/model_registry/calibration.json`

### 字段建议

```json
{
  "schema_version": "v2",
  "generated_at": "...",
  "generated_by": "...",
  "source_summary": [...],
  "data": ...
}
```

### 验收标准

1. 所有新写入文件包含 schema version
2. 读取层兼容旧结构
3. migration 可审计

---

## B3. 新增 invariant tests

### 文件
- `tests/test_invariants.py`

### 覆盖范围

1. 概率契约 invariant
2. 队名解析 invariant
3. 赛果来源 invariant
4. 资金 cap invariant
5. external import invariant
6. dry-run no side effect invariant

### 验收标准

1. `pytest` 必须覆盖这些 invariant
2. CI 或本地验收链必须包含该测试文件

---

# Phase C — 模型治理升级（P2）

目标：让模型与回放链从“能解释”进一步升级到“可治理”

---

## C1. 上下文增强 v2：修复 travel / venue 语义

### 问题

当前 `travel_fatigue()` 不依赖比赛地，方向错。

### 目标

重写为：

- `travel_to_venue(team, venue)`
- `travel_diff(home, away, venue)`

### 修改点

- `src/context.py`
- `src/predictor.py`

### 具体动作

1. travel 改成以 `venue_name` 为中心
2. 如果没有 venue，不应用 travel 修正
3. `enrich_elo_diff()` 文档与返回值同步
4. 为 modifier 记录来源与数值

### 验收标准

1. 有 venue 与无 venue 的行为差异合理
2. travel 不再取决于 home_base ↔ away_base 直接距离
3. context 应用日志可解释

---

## C2. calibration registry

### 目标

把关键 calibration 常量移出“只活在代码里”的状态。

### 新增文件

- `data/model_registry/calibration.json`

### 内容建议

```json
{
  "schema_version": "v1",
  "updated_at": "...",
  "markets": {
    "1X2": {
      "reliability": 0.82,
      "sample_count": 8,
      "source_window": "bankroll settled through 2026-06-16",
      "notes": "phase2 baseline"
    }
  }
}
```

### 修改点

- `src/calibration.py`
- `src/calibration_diagnostics.py`

### 验收标准

1. calibration 参数可追溯
2. 参数变更可回滚
3. 诊断结果与 registry 有关联

---

## C3. replay / backtest 语义彻底拆分

### 目标

把以下三条路径彻底区分：

1. `ticket replay report`
2. `partial bankroll replay sample`
3. `historical market backtest`

### 修改点

- `src/backtest.py`
- `main.py`
- `ui.py`

### 具体动作

1. 重命名或明确输出文案
2. 不再让 `backtest-from-bankroll` 给人“完整回测”的印象
3. 报告中显式声明：
   - 哪些数据是真实 market book
   - 哪些是合成/缺失/降级恢复

### 验收标准

1. CLI 文案与真实能力严格一致
2. 报告中不再混淆 replay 与 backtest

---

## 5. 文件级改动矩阵

| 文件 | 必做改动 | 目标 |
|------|----------|------|
| `src/predictor.py` | raw/exec 概率分层、strict live mode接入 | 模型契约统一 |
| `src/context.py` | travel based on venue、修正文档与返回值 | 上下文语义正确 |
| `src/bankroll.py` | 单一 cap contract、拆分 external import | 资金契约统一 |
| `src/analyzer.py` | manual market_prob 质量标签、exec probs接入 | 决策层一致 |
| `src/results_fetcher.py` | 降为兼容层或 wrapper | 赛果链收口 |
| `src/unified_api.py` | 删除自有结果 fallback，实现调用 result_store | 消灭双真相 |
| `src/result_store.py` | 新增单一赛果服务 | 数据真相统一 |
| `src/backtest.py` | replay/backtest 语义拆分 | 回放口径清晰 |
| `main.py` | CLI 路由/文案同步 | 用户操作路径可信 |
| `tests/test_invariants.py` | 新增 invariants | 防止二次漂移 |

---

## 6. 阶段性验收命令

---

### Phase A 验收

```powershell
cd C:\Users\17330\Desktop\WorldCup2026
python -m ruff check main.py src tests _record_parlay.py
python -m pytest -q
python -m pytest tests/test_invariants.py -q
python main.py --stats
python main.py --fetch-results --dry-run
python main.py --review-orders --brief
python main.py --backtest-from-bankroll
```

### Phase B 验收

```powershell
python -m pytest tests/test_invariants.py -q
python main.py --export phase2_validation.md
python main.py --export phase2_validation.html
```

### Phase C 验收

```powershell
python src/calibration_diagnostics.py --brief
python main.py --backtest
python main.py --backtest-from-bankroll
```

---

## 7. 第二轮验收清单

### 7.1 模型链验收

- [ ] raw 1X2 概率与 full_score_matrix 汇总完全一致
- [ ] exec 1X2 概率与 raw 层显式分离
- [ ] AH / OU / BTTS 明确使用 raw 层
- [ ] travel 修正依赖 venue，而不是 home_base ↔ away_base
- [ ] strict team lookup 能隔离未知队名

### 7.2 资金链验收

- [ ] 推荐注额与手工录单共享同一 cap contract
- [ ] `MAX_ABSOLUTE_BET` 与动态 cap 同时生效
- [ ] 实时外部录票不能绕过风控
- [ ] 历史导入带 imported 标记，不伪装成 live signal

### 7.3 数据链验收

- [ ] CLI 与 UnifiedAPI 看到同一赛果真相
- [ ] result source priority 固化
- [ ] 所有新写文件包含 schema version / provenance
- [ ] dry-run 前后关键文件 hash 不变

---

## 8. 非目标（本轮明确不做）

本轮**不作为主目标**的事情：

1. 不先追求更激进的模型收益率
2. 不先新增更多投注市场
3. 不先做更复杂的模拟器功能扩张
4. 不先接入新的第三方远程数据源
5. 不先做 UI 美化

理由：

这些都应该建立在“单一契约 + 单一真相 + 可验证热路径”完成之后。

---

## 9. 回滚方案

### 9.1 代码回滚

```powershell
git switch codex/system-remediation
git log --oneline -n 10
git revert <phase2_commit>
```

### 9.2 数据回滚

优先保护：

- `data/bankroll.json`
- `data/teams.json`
- `data/live/known_results.json`
- `data/live/unified_matches.json`

建议在 Phase A 开始前创建：

```powershell
$ts = Get-Date -Format "yyyyMMdd-HHmmss"
$dir = "C:\\Users\\17330\\Desktop\\WorldCup2026\\data\\migrations\\phase2-$ts"
New-Item -ItemType Directory -Force -Path $dir | Out-Null
Copy-Item "C:\\Users\\17330\\Desktop\\WorldCup2026\\data\\bankroll.json" "$dir\\bankroll.before.json"
Copy-Item "C:\\Users\\17330\\Desktop\\WorldCup2026\\data\\teams.json" "$dir\\teams.before.json"
Copy-Item "C:\\Users\\17330\\Desktop\\WorldCup2026\\data\\live\\known_results.json" "$dir\\known_results.before.json" -ErrorAction SilentlyContinue
Copy-Item "C:\\Users\\17330\\Desktop\\WorldCup2026\\data\\live\\unified_matches.json" "$dir\\unified_matches.before.json" -ErrorAction SilentlyContinue
```

---

## 10. 建议执行顺序

### Day / Slice 1

1. `predictor.py` raw/exec 分层
2. `tests/test_invariants.py` 第一批概率契约测试

### Day / Slice 2

1. `context.py` travel 修正
2. strict team lookup + quarantine

### Day / Slice 3

1. `result_store.py`
2. `results_fetcher.py` / `unified_api.py` 收口

### Day / Slice 4

1. `bankroll.py` 单一 cap contract
2. external import 双通道

### Day / Slice 5

1. `analyzer.py` market_prob quality tagging
2. `backtest.py` replay/backtest 语义拆分
3. 文档收口

---

## 11. 第二轮完成定义（Definition of Done）

只有满足以下全部条件，第二轮才算真正完成：

1. **模型内部概率层语义已分离**
2. **赛果链只有一个真相服务**
3. **资金 cap 只有一个真相函数**
4. **外部补录不再伪装成实时风控票**
5. **上下文增强不再注入方向错误的旅行修正**
6. **手工单 / 自动单 / replay 单的 baseline 质量可识别**
7. **新增 invariant tests 全部通过**
8. **CLI 文案与实现能力完全一致**
9. **核心数据文件具备 schema version 与 provenance**

---

## 12. 最后结论

第二轮不是“做点优化”，而是把系统从：

- **第一轮的“能跑、能结算、能复盘”**

推进到：

- **第二轮的“模型/资金/数据三条主链语义统一、单一真相、可持续治理”**

如果按本计划执行，完成后系统会获得三项真正长期价值：

1. **模型输出更可信**
2. **资金约束更统一**
3. **数据来源更可审计**

这才是后续继续冲：

- 更强 calibration
- 更可靠 ROI 归因
- 更真实 bankroll replay
- 更稳的 live picks

的基础。
