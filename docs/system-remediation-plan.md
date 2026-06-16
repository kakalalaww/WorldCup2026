# WorldCup2026 系统全面整改总方案

- 适用目录：`C:\Users\17330\Desktop\WorldCup2026`
- 生成日期：`2026-06-16`
- 文档目标：在**不先盲修代码**的前提下，先给出一份可执行、可验收、可回滚的系统级整改蓝图。

---

## 0. 先给结论

当前系统**不应继续按“可持续自动决策系统”对待**。
它更接近：

1. **功能表面完整，但状态一致性不足**
2. **账本、结算、球队名规范、回测链路存在结构性断裂**
3. **测试全绿不能证明热路径可用**

### 当前总判断

- 在 **P0 未完成前，暂停继续调模型参数**。
- 优先级必须是：**账本可信度 > 结算闭环 > 名称规范 > CLI热路径稳定性 > 回测一致性 > 模型优化**。
- 在整改完成前，**禁止继续依赖根目录 `_*.py` 临时脚本直接改正式数据**。

---

## 1. 审计证据摘要（已确认事实）

以下事实已经被静态/动态验证，可直接作为整改依据：

### 1.1 测试绿，但热路径并不安全

- `python -m pytest -q`
  - 结果：`28 passed`
- `python -m ruff check main.py src tests`
  - 结果：`144 errors`
  - 其中包含热路径致命问题：
    - `C:\Users\17330\Desktop\WorldCup2026\main.py:433` `F821 Undefined name predictor`

### 1.2 自动结算实际会崩

- `C:\Users\17330\Desktop\WorldCup2026\main.py`
- `cmd_fetch_results()` 在非 `--dry-run` 且命中结算后，调用：
  - `_auto_update_elo_from_results(predictor, results)`
- 但当前作用域内 `predictor` 未定义，导致 `NameError`

### 1.3 账本当前资金与历史不一致

来自 `C:\Users\17330\Desktop\WorldCup2026\data\bankroll.json`：

- `initial_capital = 5000.0`
- 已结算利润重算：`+742.3`
- 理论 `current_capital = 5742.3`
- 文件中的 `current_capital = 5604.3`

同时：

- `python main.py --stats` 显示 `Current Capital = ¥5604`
- 说明系统**信任持久化字段**，而不是从历史重放得到真值

### 1.4 `place_bet()` 可绕过风控直接写入异常大注

- 文件：`C:\Users\17330\Desktop\WorldCup2026\src\bankroll.py`
- `place_bet()` 当前更像“记录器”，不是“受控下注入口”
- 已验证可在 bankroll=1000 时写入 `stake=50000`

### 1.5 球队名 canonicalization 断裂，ELO 会退回默认值

涉及：

- `C:\Users\17330\Desktop\WorldCup2026\src\core.py`
- `C:\Users\17330\Desktop\WorldCup2026\src\predictor.py`
- `C:\Users\17330\Desktop\WorldCup2026\data\teams.json`

已验证示例：

- `SouthAfrica -> 1700`
- `SouthKorea -> 1700`
- `Saudi Arabia -> 1700`
- `Cape Verde -> 1700`

这意味着 live/API/缓存/账本中只要名称形态偏离，模型就会静默退回默认强度。

### 1.6 `--use-context` 开关目前没有形成真实语义边界

- `main.py` 在 CLI 层设置 `predictor.use_context`
- `predictor.py` 并不真正消费这个开关
- `analyzer.py` 又会持续把 context 传给 `predict_match()`
- 结果：用户以为自己在控制上下文开关，实际不是

### 1.7 串关生命周期没有闭环

- `main.py:399-401` 对 `parlay` 直接 `continue`
- `_update_parlay_leg_status()` 只是 notes 字符串替换
- 当前系统能记账，但不能可靠自动结算串关

### 1.8 回测与实盘决策链不是同一条链

- `C:\Users\17330\Desktop\WorldCup2026\src\backtest.py`
- 当前回测主要跑简化版 1X2 逻辑，未完整复用生产决策链
- 所以“回测好看”并不能说明“实盘链条可信”

### 1.9 文档、代码、数据三者已发生漂移

例如：

- 项目文档描述“3注 pending / ¥212”
- 实际 `bankroll.json` 与 `--stats` 显示 `4 pending / ¥350`
- 文档宣称 `results_fetcher` 有 WebSearch 备源；实现并没有真正接入 WebSearch

---

## 2. 整改总体策略

### 2.1 总体原则

1. **先止血，再收口，再重构，再优化模型**
2. **先修数据可信度，再修分析能力**
3. **所有正式状态必须可重放、可校验、可回滚**
4. **所有 live 决策必须建立在统一命名、统一账本、统一结算之上**

### 2.2 三条硬规则

在 Phase 0 完成前，必须执行以下约束：

1. **暂停参数调优**
   - 不再继续改 `predictor.py` / `calibration.py` 的模型参数
   - 不再依据当前回测结果做资金扩大决策

2. **暂停非受控数据修改**
   - 禁止直接运行根目录 `_*.py` 脚本修改正式账本或球队数据
   - 禁止手工编辑 `data/bankroll.json`、`data/teams.json`

3. **所有迁移先备份**
   - 对 `data/bankroll.json`
   - 对 `data/teams.json`
   - 对 `data/live/*.json`
   - 必须先做快照，再执行修复/迁移

---

## 3. 问题分级总表

| 级别 | 问题 | 影响 | 处置原则 |
|---|---|---|---|
| P0 | 自动结算热路径崩溃 | 赛果结算/ELO更新链断裂 | 立即修 |
| P0 | `current_capital` 与 history 脱节 | 资金统计、仓位、风控全失真 | 立即修 |
| P0 | `place_bet()` 可绕过风控 | 任何上层调用都可写入异常仓位 | 立即修 |
| P0 | 球队名规范断裂导致 ELO 静默回退1700 | 预测输入失真，影响全市场 | 立即修 |
| P0 | CLI/数据/文档漂移严重 | 使用者对系统状态形成错误判断 | 立即修 |
| P1 | 串关没有真正自动结算 | pending 状态、收益、曝险失真 | 尽快修 |
| P1 | `--use-context` 语义无效 | 用户控制面板失真 | 尽快修 |
| P1 | `results_fetcher.py` 实现弱于文档 | 赛果链稳定性被高估 | 尽快修 |
| P1 | API统一层未彻底统一，部分写入不原子 | 缓存/桥接/状态管理易漂移 | 尽快修 |
| P1 | 回测与实盘决策链不一致 | 校准、ROI、策略比较不可信 | 尽快修 |
| P2 | `main.py` 过胖，事务边界不清 | 很难稳定维护 | 架构修 |
| P2 | 启发式惩罚多层叠加，难解释 | 模型治理困难 | 架构修 |
| P2 | 不确定性参数语义分裂 | stake/评分/校准口径不一致 | 架构修 |
| P2 | `_*.py` 临时脚本侵蚀正式系统 | 运维与审计不可控 | 架构修 |
| P3 | lint/死代码/未用导入/风格漂移 | 维护噪音高，掩盖真实错误 | 系统清理 |
| P3 | 报告导出功能是壳 | 可交付物不足 | 功能补齐 |

---

## 4. 实施阶段规划

---

## 4.1 Phase 0 — 止血与可信度恢复（必须先做）

### 目标

让系统先恢复成一个**不会继续扩大错误状态**的最小可信版本。

### 任务包

#### P0-1 账本冻结与取证快照

先做一次正式快照，禁止后续整改把原始问题覆盖掉。

建议命令：

```powershell
$ts = Get-Date -Format 'yyyyMMdd-HHmmss'
$dir = "C:\Users\17330\Desktop\WorldCup2026\data\migrations\$ts"
New-Item -ItemType Directory -Force $dir | Out-Null
Copy-Item "C:\Users\17330\Desktop\WorldCup2026\data\bankroll.json" "$dir\bankroll.before.json"
Copy-Item "C:\Users\17330\Desktop\WorldCup2026\data\teams.json" "$dir\teams.before.json"
Copy-Item "C:\Users\17330\Desktop\WorldCup2026\data\live" "$dir\live" -Recurse
Get-FileHash "$dir\bankroll.before.json","$dir\teams.before.json"
```

#### P0-2 修复 `cmd_fetch_results()` 热路径

目标：

- 非 `--dry-run` 场景不能崩
- 结算、保存、ELO 更新必须在一个明确事务里

整改方向：

- 在 `C:\Users\17330\Desktop\WorldCup2026\main.py`
  - 显式创建或注入 `predictor`
  - 将“抓赛果 → 映射待定票 → 结算 → 保存 → ELO 更新”收敛为同一 command service
- 失败时：
  - 允许结算失败不写半状态
  - 允许 ELO 更新失败但必须可见、可重试、不可静默

#### P0-3 账本完整性修复

目标：

- `current_capital` 不再被盲目信任
- 系统启动时可以自检
- 历史可重放并生成唯一真值

整改方向：

- 在 `C:\Users\17330\Desktop\WorldCup2026\src\bankroll.py`
  - 增加 `recompute_capital_from_history()`
  - 增加 `validate_integrity()`
  - `_load()` 默认执行完整性校验
  - 发现不一致时：
    - `strict=True`：抛错并拒绝继续 live 操作
    - `strict=False`：记录告警并自动重算
- 在 `C:\Users\17330\Desktop\WorldCup2026\data\bankroll.json`
  - 执行一次账本对账迁移
  - 明确区分：
    - `initial_capital`
    - `capital_injections`
    - `realized_profit`
    - `current_capital`
    - `pending_exposure`

#### P0-4 封死 `place_bet()` 风控绕过

目标：

- 任何正式入口都不能直接把任意 stake 写入历史

整改方向：

- `C:\Users\17330\Desktop\WorldCup2026\src\bankroll.py`
  - `place_bet()` 增加硬校验：
    - `stake > 0`
    - `stake <= max_bet_for_confidence()`
    - `stake <= current_capital * MAX_ABSOLUTE_BET_PCT`
    - `pending_exposure` / `daily exposure` / `match exposure` 不可超限
  - 若需要保留“历史导入/修复写入”，新增：
    - `record_external_bet(..., bypass_checks=False, reason='')`
  - 正常业务路径只允许调用受控接口

#### P0-5 修复球队名 canonicalization

目标：

- 所有 known teams 必须解析到同一 canonical key
- live/API/cache/history 中不能再因别名差异掉回 1700

整改方向：

- 在 `C:\Users\17330\Desktop\WorldCup2026\src\core.py`
  - 不再只做“翻译 + 去空格”
  - 升级为真正的 `TeamRegistry`
- 在 `C:\Users\17330\Desktop\WorldCup2026\data\teams.json`
  - 引入稳定主键（建议 `team_id`）
  - 显式记录：
    - `display_name`
    - `aliases`
    - `cn_aliases`
    - `api_aliases`

短期热修原则：

- live 路径中对 unknown team **fail closed**
- 不允许静默回退默认 1700 参与正式下注决策

#### P0-6 暂停/收紧串关新写入

在真正自动结算完成前：

- 对新串关下注增加显式保护：
  - 要么临时禁止自动新增串关
  - 要么标记为 `manual_settlement_required=true`
- 防止继续积累无法可靠自动结算的负债状态

### Phase 0 交付物

1. 账本迁移脚本
2. 账本完整性检查器
3. 修复后的 `fetch-results` 热路径
4. 团队/球队名统一注册表方案
5. 串关临时风控闸门
6. 对应测试

### Phase 0 验收标准

- `python main.py --fetch-results`：非 dry-run 不崩
- `python main.py --stats`：`current_capital == initial_capital + settled_profit (+ injections)`
- 风控测试：异常大注会被拒绝
- 所有已知国家名别名都能映射到唯一 canonical key
- live 正式链路中不允许 unknown team 静默回退 1700

---

## 4.2 Phase 1 — 业务闭环收口

### 目标

让“下注 → pending → 复查 → 结算 → 赛后更新”变成一条闭环。

### 任务包

#### P1-1 重做串关状态机

整改方向：

- 引入 parlay leg 数据结构：
  - `leg_id`
  - `match_key`
  - `selection`
  - `market`
  - `odds`
  - `status` = `pending/win/loss/push/void`
- 在结算阶段：
  - 先结算每个 leg
  - 再汇总 parlay 总结果
  - 不再依赖 notes 文本替换

#### P1-2 修正 `--use-context` 的真实语义

整改方向：

- `main.py` 的 CLI 选项必须进入统一配置对象
- `predictor.py` / `analyzer.py` / `context.py` 必须共享同一上下文开关语义
- 最终要求：
  - `--use-context` 开启时，确实注入 context enhancer
  - 关闭时，不得隐式继续使用 context

#### P1-3 修复 `results_fetcher.py` 的“文档强于实现”

整改方向二选一，必须选一个：

1. **实现补齐**
   - 真正接入第三层备源
   - 增加来源字段和可信度标签

2. **文档收口**
   - 若短期不能接 WebSearch，则删掉夸大描述
   - 明确当前只有 API + 本地缓存/hardcoded

#### P1-4 API/缓存统一层彻底收口

整改方向：

- `C:\Users\17330\Desktop\WorldCup2026\src\live_api.py`
- `C:\Users\17330\Desktop\WorldCup2026\src\sporttery_api.py`
- `C:\Users\17330\Desktop\WorldCup2026\src\unified_api.py`

统一：

- HTTP 重试
- TTL 逻辑
- 原子写入
- stale cache fallback
- bridge id 规范
- team normalize 管道

#### P1-5 `order_review` / `pending` / `settlement` 数据契约统一

目标：

- 订单复查、待定状态、结算输出的字段口径一致
- 不再出现不同模块各自拼装 match key、team name、market name

### Phase 1 交付物

1. 串关状态机
2. 统一 context 开关
3. 统一 API/缓存访问层
4. 赛果来源标签
5. pending/review/settlement 数据契约

### Phase 1 验收标准

- 串关可自动结算，且可回放
- `--use-context` 开关对输出有可预期差异
- `results_fetcher` 实现与文档一致
- 缓存写入具备原子性与失败回退

---

## 4.3 Phase 2 — 架构重构

### 目标

把当前“能跑但难控”的脚本式系统收敛成可维护架构。

### 重构重点

#### P2-1 拆分 `main.py`

建议拆分为：

- `src/commands/analyze.py`
- `src/commands/fetch_results.py`
- `src/commands/review_orders.py`
- `src/commands/stats.py`
- `src/commands/backtest.py`
- `src/app_context.py`

`main.py` 只做：

- argparse
- 参数校验
- command dispatch

#### P2-2 引入服务层

建议至少拆出：

- `LedgerService`
- `SettlementService`
- `TeamRegistry`
- `OddsRepository`
- `ResultsRepository`
- `BetPlacementService`

#### P2-3 清理临时脚本

根目录下：

- `C:\Users\17330\Desktop\WorldCup2026\_audit_bets.py`
- `C:\Users\17330\Desktop\WorldCup2026\_record_parlay.py`
- `C:\Users\17330\Desktop\WorldCup2026\_fix_team_names.py`
- `C:\Users\17330\Desktop\WorldCup2026\_tmp_analysis.py`
- `C:\Users\17330\Desktop\WorldCup2026\_tmp_full.py`
- `C:\Users\17330\Desktop\WorldCup2026\_tmp_scores.py`
- `C:\Users\17330\Desktop\WorldCup2026\_v5_comparison.py`

处理原则：

- 正式化的移入 `scripts/` 或 `src/tools/`
- 一次性排障脚本删除
- 涉及正式数据写入的脚本必须改成明确子命令

#### P2-4 报告/导出功能补齐

- `src/ui.py` 的 HTML/Markdown 导出必须从占位符升级为正式报告渲染
- 需要包含：
  - picks
  - bankroll summary
  - pending exposure
  - reviewed tickets
  - decision snapshots
  - data source/time stamps

---

## 4.4 Phase 3 — 模型治理与策略校准

### 前置条件

只有在 Phase 0 + Phase 1 完成后，才允许进入本阶段。

### 目标

让“模型输出、校准、决策评分、资金分配、回测解释”使用同一套语义。

### 任务包

#### P3-1 统一不确定性语义

当前分裂点：

- `bankroll.py`：动态 `N_eff`
- `analyzer.py`：固定 `n_eff`
- `decision_engine.py` / `calibration.py`：各自又有风险惩罚

整改目标：

- 不确定性要么来自统一样本量估计
- 要么来自统一 reliability object
- 不再每层各扣一次

#### P3-2 回测复用生产决策链

回测必须复用：

- 同一名称规范
- 同一 shrinkage
- 同一 calibration
- 同一 decision engine
- 同一 bankroll sizing

禁止：

- 回测使用简化流程却拿去证明生产收益

#### P3-3 建立模型改动治理门槛

任何模型/风控参数改动必须满足：

1. 数据链可信
2. 回测与生产链一致
3. 校准指标有基线对比
4. 关键场景回归不退化

---

## 5. 按模块整改计划

---

## 5.1 CLI / Orchestration

### 主要问题

- `main.py` 过胖
- 命令间共享隐式状态
- 事务边界不清
- 热路径变量注入不完整

### 整改目标

- 让每个 CLI 命令都有明确输入、输出、依赖注入、错误处理

### 必做动作

1. 引入 `AppContext`
2. 所有 command handler 显式接收：
   - predictor
   - bankroll
   - detector
   - api clients
3. `fetch-results` 形成单独 service
4. `--dry-run` 与正式执行共享同一逻辑，只在 commit 阶段分叉

---

## 5.2 Ledger / Bankroll

### 主要问题

- 状态真值来源不唯一
- `place_bet()` 无风控边界
- pending / settled / injection 语义混杂

### 整改目标

- 账本变成单一可信源

### 必做动作

1. 启动时重放 history 生成真值
2. 持久化前后都做 integrity check
3. 将“正式下注入口”和“历史导入入口”分开
4. 显式记录 schema version 与 migration version

---

## 5.3 Team Registry / Naming

### 主要问题

- CN/EN/API/cache/bet-history 之间没有统一 team identity
- 目前只是 alias patch，不是主键系统

### 整改目标

- 所有模块共享同一 `team_id`

### 必做动作

1. 设计 `team_id`
2. 所有数据流都做 `raw_name -> normalized -> team_id -> display_name`
3. live 正式链路遇到未注册球队时，默认报错/告警，不静默使用默认 ELO

---

## 5.4 Predictor / Context

### 主要问题

- context 开关无真实边界
- 预测路径对 unknown team 容忍过高

### 整改目标

- 模型输入必须可解释、可审计

### 必做动作

1. `predict_match()` 显式声明 context 行为
2. 在 live 模式下使用 strict team lookup
3. 对 fallback 行为做日志与统计

---

## 5.5 API / Cache / Unified Client

### 主要问题

- HTTP 逻辑虽已抽象，但仍有重复实现和写入漂移
- 部分模块文档宣称原子写，但实现不一致

### 整改目标

- 所有外部接口接入统一 client 和统一缓存策略

### 必做动作

1. 所有 API 模块只通过 `core` 中统一 HTTP 基建访问
2. 所有缓存写入必须原子化
3. 所有缓存读取都要带 schema/version/source metadata

---

## 5.6 Settlement / Review / Parlay Lifecycle

### 主要问题

- 单关、串关、review、settlement 没有统一生命周期

### 整改目标

- 票据状态变更必须由统一状态机驱动

### 必做动作

1. 统一 bet status model
2. 串关 leg 级结算
3. 自动结算日志与重试机制

---

## 5.7 Backtest / Diagnostics

### 主要问题

- 回测不是生产链复刻
- 诊断输出可看，但不足以证明生产有效

### 整改目标

- 回测只做“生产链仿真”，不做另一个平行系统

### 必做动作

1. 复用生产 decision stack
2. 输出 data provenance
3. 为每个 backtest result 记录 profile / config / code version

---

## 5.8 Reporting / Export

### 主要问题

- 导出只是壳
- 不适合沉淀为正式交付件

### 整改目标

- 输出真实可归档报告

### 必做动作

1. 实现 Markdown/HTML 模板
2. 增加 runtime metadata
3. 增加数据来源与缓存时间

---

## 6. 逐文件任务清单

| 文件 | 当前问题 | 必须改动 | 验收标准 |
|---|---|---|---|
| `C:\Users\17330\Desktop\WorldCup2026\main.py` | 过胖；`predictor` 未定义；parlay `continue`；context 开关失真 | 拆 command；修复依赖注入；形成 fetch-results service；统一 dry-run/commit 逻辑 | 非 dry-run 结算不崩；命令职责清晰 |
| `C:\Users\17330\Desktop\WorldCup2026\src\bankroll.py` | load 盲信 persisted capital；`place_bet()` 可绕过风控；账本语义不严 | 增加 integrity check / replay / strict mode；拆正式下注与导入接口；统一 exposure 校验 | 账本重算一致；异常 stake 被拒绝 |
| `C:\Users\17330\Desktop\WorldCup2026\data\bankroll.json` | 当前真值漂移；pending 记录与文档不同步 | 做一次迁移重算；补 version / migration metadata | stats 与 history 完全一致 |
| `C:\Users\17330\Desktop\WorldCup2026\src\core.py` | 仅有基础 normalize，缺少主键级 team registry | 引入 team registry / strict lookup / source-aware alias | 所有 known team 映射唯一 |
| `C:\Users\17330\Desktop\WorldCup2026\data\teams.json` | key 设计与运行时 canonical 不统一 | 引入 `team_id`、`aliases`、`display_name` | 不再因为空格/别名丢 ELO |
| `C:\Users\17330\Desktop\WorldCup2026\src\predictor.py` | unknown team 容忍过高；context 行为不透明 | live 模式 strict；context 明确开关；fallback 记录日志 | 预测输入可追踪 |
| `C:\Users\17330\Desktop\WorldCup2026\src\analyzer.py` | context/不确定性/风险惩罚耦合复杂 | 明确输入契约；统一 uncertainty/reliability 接口 | 决策链解释一致 |
| `C:\Users\17330\Desktop\WorldCup2026\src\decision_engine.py` | 与 calibration/analyzer 有语义重叠 | 收口评分职责，避免多层重复惩罚 | 同一风险只扣一次 |
| `C:\Users\17330\Desktop\WorldCup2026\src\calibration.py` | 与其他层重复调风险 | 改成纯校准层；输出 reliability object | 校准职责单一 |
| `C:\Users\17330\Desktop\WorldCup2026\src\live_api.py` | 命名/缓存/bridge 逻辑与 unified 层重复 | 只保留解析和业务转换；HTTP/cache 下沉 core | API 行为一致 |
| `C:\Users\17330\Desktop\WorldCup2026\src\unified_api.py` | 统一只做到一半；写缓存未完全原子 | 收敛为唯一融合入口；所有写入走原子 helper | 缓存一致性提高 |
| `C:\Users\17330\Desktop\WorldCup2026\src\sporttery_api.py` | 仍有重复 HTTP/解析/缓存职责 | 收口到统一 client；补 source metadata | 双源对账路径稳定 |
| `C:\Users\17330\Desktop\WorldCup2026\src\results_fetcher.py` | 文档强于实现 | 实现补齐或文档收口；引入 source/confidence 字段 | 赛果来源透明 |
| `C:\Users\17330\Desktop\WorldCup2026\src\order_review.py` | 与 placement/settlement 契约松散 | 使用统一 bet identity / team key / market key | 复查结果可回写、可比较 |
| `C:\Users\17330\Desktop\WorldCup2026\src\backtest.py` | 不是生产链复刻 | 重构为复用生产 stack；补 config/version provenance | 回测结果可解释、可对照 |
| `C:\Users\17330\Desktop\WorldCup2026\src\ui.py` | 导出功能占位 | 实现真实 Markdown/HTML 模板 | 可输出正式报告 |
| `C:\Users\17330\Desktop\WorldCup2026\tests\test_core_regression.py` | 回归覆盖窄，缺 e2e 热路径 | 拆分并补关键测试 | 热路径有回归保护 |
| `C:\Users\17330\Desktop\WorldCup2026\_*.py` | 临时脚本侵蚀正式系统 | 分类迁移/删除/收敛 | 无未治理正式写入脚本 |

---

## 7. 测试补齐计划

现有 28 个测试不够，必须新增以下测试层：

### 7.1 账本完整性测试

建议新增：

- `C:\Users\17330\Desktop\WorldCup2026\tests\test_bankroll_integrity.py`

覆盖：

- history 重放重算 current capital
- injection 不计入 settled bet
- pending exposure 与 pending records 一致
- 异常大注被拒绝

### 7.2 CLI 结算热路径测试

建议新增：

- `C:\Users\17330\Desktop\WorldCup2026\tests\test_cli_fetch_results.py`

覆盖：

- dry-run
- non-dry-run
- 无匹配赛果
- 结算后 ELO 更新
- ELO 更新失败时的事务行为

### 7.3 Team Registry 测试

建议新增：

- `C:\Users\17330\Desktop\WorldCup2026\tests\test_team_registry.py`

覆盖：

- `South Africa` / `SouthAfrica`
- `Cape Verde` / `CapeVerde`
- `Saudi Arabia` / `SaudiArabia`
- 中文名 / API 缩写 / 历史别名

### 7.4 串关结算测试

建议新增：

- `C:\Users\17330\Desktop\WorldCup2026\tests\test_parlay_settlement.py`

覆盖：

- 多个 leg 全赢
- 含 push/void
- 任一 leg 失败
- pending → settled 状态转移

### 7.5 回测一致性测试

建议新增：

- `C:\Users\17330\Desktop\WorldCup2026\tests\test_backtest_parity.py`

覆盖：

- 生产链与回测链对同一 match 的 shrinkage / calibration / decision score 一致

### 7.6 导出测试

建议新增：

- `C:\Users\17330\Desktop\WorldCup2026\tests\test_report_export.py`

覆盖：

- Markdown 报告非空
- HTML 报告包含关键 sections
- 输出含 data provenance

---

## 8. 质量门槛与验收标准

### 8.1 功能门槛

必须满足：

1. `fetch-results` 非 dry-run 不崩
2. 单关/串关 pending 都能稳定结算
3. `stats` 输出与 history 重算一致
4. `review-orders` 可复查所有 pending 订单

### 8.2 数据门槛

必须满足：

1. 所有正式 bet record 有稳定 identity
2. 所有 team 都能映射到唯一主键
3. live/cache/history/doc 的命名规范统一
4. `current_capital` 不再是孤立字段

### 8.3 工程门槛

分两层：

#### Gate A（Phase 0 结束必须过）

- `ruff` 至少清掉热路径中的：
  - `F821`
  - 明显未定义引用
  - 会掩盖真实问题的结构性错误

#### Gate B（Phase 2 结束必须过）

- `python -m ruff check main.py src tests` 全绿

### 8.4 模型治理门槛

在进入 Phase 3 前必须满足：

1. 账本真值可信
2. 结算闭环可信
3. 名称规范可信
4. 回测链与生产链一致

否则不允许继续谈“调参数提升 ROI”

---

## 9. 回滚与数据保护策略

### 9.1 数据回滚

所有涉及正式数据的整改必须遵循：

1. 先快照
2. 再 dry-run
3. 再 apply
4. 再验证

### 9.2 代码回滚

建议每个阶段单独提交：

- `phase0-stop-bleed`
- `phase1-lifecycle-closure`
- `phase2-architecture-refactor`
- `phase3-model-governance`

### 9.3 迁移脚本要求

所有迁移脚本都必须支持：

- `--dry-run`
- `--apply`
- `--backup-dir`
- `--strict`

---

## 10. 明确禁止事项

整改期间，禁止以下行为：

1. 继续用当前回测结果给 aggressive 参数加杠杆
2. 继续信任 `data/bankroll.json` 里的 `current_capital`
3. 继续让 unknown team 静默使用默认 1700
4. 继续通过 `_*.py` 临时脚本直接改正式账本
5. 在串关自动结算未完成前继续扩大串关仓位
6. 把“pytest 全绿”当成系统已经可靠

---

## 11. 推荐执行顺序（实际开工顺序）

### Top 1

**先冻结数据并做迁移快照**

理由：后续所有修复都依赖可回放基线。

### Top 2

**先修账本完整性和下注入口风控**

理由：账本不可信，所有 stats / risk / bankroll 结论都不可信。

### Top 3

**修 `fetch-results` 热路径 + 串关临时闸门**

理由：当前 live 结算路径会崩，且串关 pending 会持续累积不确定状态。

### Top 4

**统一 team registry**

理由：名称断裂会让模型在不知道的情况下错误工作。

### Top 5

**最后再谈回测一致性、校准、模型优化**

理由：在数据和状态不可靠时，任何模型调优都可能是在优化幻觉。

---

## 12. 最终验收门槛（系统级）

只有满足以下全部条件，才可以认为系统完成本轮整改：

1. `fetch-results`、`stats`、`review-orders`、`backtest-from-bankroll`、`export` 均可稳定执行
2. 账本从 history 重放得到的资金、P&L、pending exposure 与 UI 完全一致
3. known team 不存在因别名问题回落到默认 1700 的情况
4. 串关订单具备真实 leg-level 状态与自动结算能力
5. 回测复用生产决策链，而不是平行简化链
6. repo 级 lint 通过
7. 文档描述与实现一致，不再夸大能力

---

## 13. 这份方案之后的执行方式

建议按下面的节奏推进，而不是并行乱修：

1. **先做 Phase 0**
2. 每完成一个 P0 子项，立刻补对应测试
3. Phase 0 全部通过后，再进入 Phase 1
4. Phase 1 收口后，再拆架构
5. 最后才做模型治理和参数层优化

如果按这个顺序执行，系统会先恢复“可信”，再恢复“可维护”，最后才恢复“可优化”。
