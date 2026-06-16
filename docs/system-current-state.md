# WorldCup2026 当前系统状态（新线程启动入口）

- 工作区：`C:\Users\17330\Desktop\WorldCup2026`
- 当前分支：`codex/system-remediation`
- 最新已推送提交：`accc124`
- 当前系统版本：`v5.2`
- 状态：`synced-and-verified`
- 最后验证日期：`2026-06-16`

---

## 1. 新线程进入工作区后，必须先读

1. `C:\Users\17330\Desktop\WorldCup2026\CLAUDE.md`
2. `C:\Users\17330\Desktop\WorldCup2026\AGENTS.md`
3. `C:\Users\17330\Desktop\WorldCup2026\data\settings.json`
4. `C:\Users\17330\Desktop\WorldCup2026\docs\system-current-state.md`

---

## 2. 当前系统真相

### 2.1 版本与核心入口

- CLI入口：`C:\Users\17330\Desktop\WorldCup2026\main.py`
- 共享核心：`C:\Users\17330\Desktop\WorldCup2026\src\core.py`
- 统一版本常量：`STRATEGY_VERSION = "v5.2"`

### 2.2 赛果单一真相源

- 单一入口：`C:\Users\17330\Desktop\WorldCup2026\src\result_store.py`
- source priority：
  1. `jingcai_api`
  2. `jingcai_traditional_bridge`
  3. `manual_cache`
  4. `known_results`

### 2.3 概率分层

- `1X2` 执行概率：`exec_prob_home/draw/away`
- 原始比分分布概率：`raw_prob_home/draw/away`
- `full_score_matrix` 表示原始分布层
- 兼容字段 `prob_home/prob_draw/prob_away` 映射到 `exec` 层

### 2.4 identity 处理

- live 路径默认 strict team lookup
- 未识别球队不会 silent skip
- 现在会写入 `predictor.identity_quarantine`

### 2.5 资金契约

- 单一注额上限契约：`Bankroll.effective_ticket_cap()`
- 历史导入：`record_historical_import()`
- 实时外部票：`record_live_external_bet()`

---

## 3. 已完成的关键验证

### 3.1 静态与测试

- `python -m ruff check main.py src tests _record_parlay.py`
- `python -m pytest -q`
- 结果：`46 passed`

### 3.2 CLI 验证

- `python main.py --stats`
- `python main.py --fetch-results --dry-run`
- `python main.py --review-orders --brief --offline`
- `python main.py --live-snapshot --offline`
- `python main.py --backtest-from-bankroll`
- `python src/calibration_diagnostics.py --brief`

### 3.3 无副作用验证

以下文件已做前后哈希校验，执行关键 dry-run/offline 命令后保持不变：

- `C:\Users\17330\Desktop\WorldCup2026\data\bankroll.json`
- `C:\Users\17330\Desktop\WorldCup2026\data\teams.json`
- `C:\Users\17330\Desktop\WorldCup2026\data\live\odds_history.json`
- `C:\Users\17330\Desktop\WorldCup2026\data\live\current_odds.json`

已验证命令：

- `python main.py --fetch-results --dry-run`
- `python main.py --review-orders --brief --offline`
- `python main.py --live-snapshot --offline`

---

## 4. 新线程不要再做的旧假设

- 不要再把 `results_fetcher.py` 视为主赛果逻辑实现；主入口是 `result_store.py`
- 不要再把 `backtest-from-bankroll` 当作历史市场回测；它是 ticket replay analytics
- 不要再默认 `prob_home/prob_draw/prob_away` 代表 raw 层；现在它们代表 exec 层
- 不要再默认 offline 验证命令可以随便写状态；关键验证路径已经按只读目标收口

---

## 5. 如果要继续开发

优先顺序：

1. 先保持 `docs/system-current-state.md` 与 `data/settings.json` 同步
2. 再改实现代码
3. 再跑：
   - `ruff`
   - `pytest`
   - 关键 CLI
   - 无副作用哈希校验

