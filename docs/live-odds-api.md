# 竞彩实时赔率数据获取指南

> 本文档记录了从竞彩实盘平台获取赔率数据的完整方法，供后续分析使用。

---

## 一、数据来源

### 平台
- **SPA页面:** `https://jj.zhenzhunsp.cn/` （好运计算器 — Vue.js SPA，需JS渲染）
- **API基地址:** `https://justpost.haoyun999.cn/api`
- **微信API:** `https://wxapi.haoyun666.cn`

### 发现API的方法

1. SPA页面是JS动态渲染，直接抓取HTML只能拿到空壳
2. 下载JS bundle: `https://jj.zhenzhunsp.cn/js/app.xxx.js`
3. 在混淆代码中搜索 `baseURL` → 找到 `https://justpost.haoyun999.cn/api`
4. 搜索 `/Game/` → 找到所有竞彩相关端点
5. 搜索 `singleSpfFoot` → 找到包含单关标识+赔率的响应结构

---

## 二、核心API端点

### 1. `/Game/GetSimpleMatchsAll` ⭐ 最重要

**用途:** 获取全部比赛+胜平负赔率+让球盘赔率+单关标识

**请求:**
```bash
curl -s --max-time 10 \
  "https://justpost.haoyun999.cn/api/Game/GetSimpleMatchsAll" \
  -H "User-Agent: Mozilla/5.0"
```

**无需认证，直接返回JSON。**

**响应结构:**
```json
{
  "code": 0,
  "info": "2026-06-12 周五",
  "data": [
    {
      "dateFormat": "2026-06-12 周五",
      "list": [
        {
          "lotteryId": "周五003",
          "matchGuid": "91522385-...",
          "matchId": 2906756,
          "matchTime": "2026-06-13T03:00:00",
          "leagueChs": "世界杯",
          "homeChs": "加拿大",
          "awayChs": "波黑",
          "homeRank": "30",
          "awayRank": "64",
          "color": "#660000",
          "goalFoot": -1,
          "singleSpfFoot": true,
          "singleRqspfFoot": false,
          "singleBfFoot": true,
          "singleJqFoot": true,
          "singleBqcFoot": true,
          "spfWinFoot": 1.61,
          "spfEqualFoot": 3.36,
          "spfLoseFoot": 4.75,
          "rspfWinFoot": 3.2,
          "rspfEqualFoot": 3.11,
          "rspfLoseFoot": 2.02,
          "spFtrend3": -1,
          "spFtrend1": 1,
          "spFtrend0": -1,
          "rspFtrend3": 1,
          "rspFtrend1": -1,
          "rspFtrend0": 1,
          "rspFtrendGoal": 0
        }
      ]
    }
  ]
}
```

### 2. `/Game/GetSinglePassMatchs`

**用途:** 获取单关/过关比赛详情（字段更全，含趋势数据）

**请求:**
```bash
curl -s --max-time 10 \
  "https://justpost.haoyun999.cn/api/Game/GetSinglePassMatchs" \
  -H "User-Agent: Mozilla/5.0"
```

### 3. `/Game/GetMatchs`

**用途:** 获取比赛基础信息（不含赔率，含中英文队名映射）

### 4. `/Game/GetMatchsResult` ⭐ 赛果自动结算

**用途:** 获取已完赛赛果，含所有市场开奖结果+最终赔率。**这是自动结算的核心端点。**

**请求:**
```bash
curl -s --max-time 10 \
  "https://justpost.haoyun999.cn/api/Game/GetMatchsResult" \
  -H "User-Agent: Mozilla/5.0"
```

**响应结构:**
```json
{
  "code": 0,
  "info": "2026-06-14 周日",
  "data": [{
    "matchid": 2906757,
    "leaguechs": "世界杯",
    "hometeamchs": "澳大利亚",
    "awayteamchs": "土耳其",
    "homescore": 2,
    "awayscore": 0,
    "homehalfscore": 1,
    "awayhalfscore": 0,
    "lotteryid": "周六008",
    "color": "#660000",
    "spf_result": "胜",
    "spf_sp": 5.55,
    "goal": "+1",
    "rqspf_result": "胜",
    "rqspf_sp": 2.28,
    "bf_result": "2:0",
    "bf_sp": 32,
    "jq_result": "2",
    "jq_sp": 3.3,
    "bqc_result": "胜胜",
    "bqc_sp": 9.8,
    "matchFinishedUpdateDate": "2026-06-14T13:56:47.007",
    "matchtime": "2026-06-14T12:00:00"
  }]
}
```

**赛果字段说明:**

| 字段 | 含义 | 示例值 |
|------|------|--------|
| `homescore` / `awayscore` | 全场比分 | 2 / 0 |
| `homehalfscore` / `awayhalfscore` | 半场比分 | 1 / 0 |
| `spf_result` | 胜平负开奖 | `"胜"` / `"平"` / `"负"` |
| `spf_sp` | 胜平负最终赔率 | 5.55 |
| `goal` | 让球数 (字符串, 带符号) | `"+1"` / `"-3"` |
| `rqspf_result` | 让球胜平负开奖 | `"胜"` / `"平"` / `"负"` |
| `rqspf_sp` | 让球胜平负最终赔率 | 2.28 |
| `bf_result` | 比分开奖 | `"2:0"` |
| `bf_sp` | 比分最终赔率 | 32 |
| `jq_result` | 总进球开奖 | `"2"` |
| `jq_sp` | 总进球最终赔率 | 3.3 |
| `bqc_result` | 半全场开奖 | `"胜胜"` |
| `bqc_sp` | 半全场最终赔率 | 9.8 |
| `matchFinishedUpdateDate` | 完赛更新时间 | ISO datetime |

> **注意:** API只返回最近完赛的比赛。较早的比赛(如2天前)会被自动移除。建议每场比赛结束后及时拉取。

**自动结算映射:**
```python
# bet_type → 判断逻辑
{'home':  r.spf_result == '胜',
 'away':  r.spf_result == '负',
 'draw':  r.spf_result == '平',
 'rspf_home': r.rqspf_result == '胜',
 'rspf_draw': r.rqspf_result == '平',
 'rspf_away': r.rqspf_result == '负'}
```

### 5. `/Game/GetFootballChampionSPs`

**用途:** 冠军赔率（赛前/赛中可用）

---

## 三、关键字段说明

### 赔率字段

| 字段 | 含义 | 说明 |
|------|------|------|
| `spfWinFoot` | 主胜赔率 | null=该市场不开售 |
| `spfEqualFoot` | 平局赔率 | |
| `spfLoseFoot` | 客胜赔率 | |
| `rspfWinFoot` | 让胜赔率 | 让球盘主胜 |
| `rspfEqualFoot` | 让平赔率 | 让球盘平局 |
| `rspfLoseFoot` | 让负赔率 | 让球盘客胜 |

### 单关标识 (决定能否单场投注)

| 字段 | 含义 |
|------|------|
| `singleSpfFoot` | 胜平负能否单关 |
| `singleRqspfFoot` | 让球胜平负能否单关 |
| `singleBfFoot` | 比分能否单关 |
| `singleJqFoot` | 进球数能否单关 |
| `singleBqcFoot` | 半全场能否单关 |

> **关键规则:** `singleSpfFoot=false` 的场次必须串关，不能单买。通常是让球较深的比赛。

### 让球数 (Handicap)

| `goalFoot` 值 | 含义 |
|---------------|------|
| `-1` | 主队让1球 |
| `-2` | 主队让2球 |
| `-3` | 主队让3球 |
| `+1` (或 `1`) | 主队受让1球 |
| `+2` (或 `2`) | 主队受让2球 |

**让球胜平负计算规则:**
- `让胜` = 主队 ± handicap 后获胜
- `让平` = 主队 ± handicap 后打平
- `让负` = 主队 ± handicap 后输球

### 赔率趋势

| 字段 | 值 | 含义 |
|------|-----|------|
| `spFtrend3` | 1 / -1 / 0 | 主胜赔率 升↑/降↓/稳 |
| `spFtrend1` | 1 / -1 / 0 | 平局赔率 升↑/降↓/稳 |
| `spFtrend0` | 1 / -1 / 0 | 客胜赔率 升↑/降↓/稳 |

> 1 = 赔率上升（资金流出），-1 = 赔率下降（资金流入）

### 其他有用字段

| 字段 | 含义 |
|------|------|
| `homeRank` / `awayRank` | FIFA排名 (字符串) |
| `lotteryId` | 竞彩编号 (周五003, 周六005...) |
| `matchTime` | 比赛时间 ISO格式 |
| `leagueChs` | 联赛中文名 |
| `color` | `#660000`=世界杯 标识色 |

---

## 四、数据获取工作流

### Step 1: 拉取实时赔率
```bash
curl -s "https://justpost.haoyun999.cn/api/Game/GetSimpleMatchsAll" \
  -H "User-Agent: Mozilla/5.0" -o live_odds.json
```

### Step 2: 解析+筛选单关
```python
import json

with open('live_odds.json', encoding='utf-8') as f:
    data = json.load(f)

for day in data['data']:
    for m in day['list']:
        if not m.get('spfWinFoot'):
            continue  # 跳过无SPF的场次
        
        can_single = m['singleSpfFoot']
        home_odds = m['spfWinFoot']
        draw_odds = m['spfEqualFoot'] 
        away_odds = m['spfLoseFoot']
        handicap = m['goalFoot']
        lottery_id = m['lotteryId']
        
        # 能打单关又有赔率的
        if can_single:
            print(f"{lottery_id} {m['homeChs']} vs {m['awayChs']} | "
                  f"{home_odds}/{draw_odds}/{away_odds}")
```

### Step 3: 交叉模型计算Edge
```python
from predictor import PoissonPredictor

p = PoissonPredictor('data/teams.json')

for match in matches:
    pred = p.predict_match(match['home'], match['away'])
    
    for selection, odds, prob in [
        ('HOME', home_odds, pred.prob_home),
        ('DRAW', draw_odds, pred.prob_draw),
        ('AWAY', away_odds, pred.prob_away),
    ]:
        edge = prob * odds - 1.0
        if edge > 0.05:  # 5% minimum edge
            print(f"VALUE: {selection} @ {odds} | Edge: {edge:+.1%}")
```

### Step 4: 排除肥尾伪信号
```python
# 泊松模型天然高估冷门 — ELO差>150的高赔跳过
ELO_FAT_TAIL_THRESHOLD = 150

if abs(elo_diff) > ELO_FAT_TAIL_THRESHOLD and odds > 4.0:
    print(f"SKIP: fat tail — ELO diff {elo_diff}, odds {odds}")
```

---

## 五、实战经验总结

### 5.1 API特点
- **无需认证:** 所有`/Game/`端点公开，直接GET即可
- **实时更新:** 赔率随市场变化，趋势字段反映资金流向
- **日期动态:** 返回数据随当前日期变化，过往比赛自动移除
- **中文队名:** 使用`homeChs`/`awayChs`，需与`teams.json`中的英文名映射

### 5.2 常见陷阱
| 陷阱 | 表现 | 对策 |
|------|------|------|
| 泊松肥尾 | 高赔冷门Edge虚高 | ELO差>150 + 赔率>4.0 → 跳过 |
| 让球不能单关 | singleSpfFoot=false | 换让球盘或串关 |
| SPF为null | 该市场未开售 | 改用让球盘RSPF |
| 赔率实时变化 | 下单时赔率可能已变 | 以API当前值为准 |

### 5.3 串关策略
让球深盘场次（`singleSpfFoot=false`）需串关。策略：
1. 选让球盘中有Edge的方向（如德国让胜@1.90）
2. 配对另一个高Edge单关（如澳大利亚赢@5.15）
3. 2串1综合赔率 = 两场乘积
4. 综合概率 = 两场独立概率乘积
5. 综合Edge = 综合概率 × 综合赔率 - 1

### 5.4 与模型集成
```
竞彩API实时赔率 ──→ Edge计算 ──→ 肥尾过滤 ──→ 凯利仓位 ──→ 下单
         │                  │              │             │
    GetSimpleMatchsAll   prob×odds-1   ELO差>150?   1/4 Kelly
         │                  │              │             │
    singleSpfFoot标识 ────→ 确定能否单关 ─→ 单关/串关
```

---

## 六、端点速查表

| 端点 | 用途 | 认证 | 返回 |
|------|------|------|------|
| `GET /Game/GetSimpleMatchsAll` | 全量赔率+单关标识 | 无 | 按日期分组 |
| `GET /Game/GetSinglePassMatchs` | 单关详情+趋势 | 无 | 含完整趋势数据 |
| `GET /Game/GetMatchs` | 比赛基础信息 | 无 | 含中英文队名 |
| `GET /Game/GetMatchsResult` | 已完赛结果 | 无 | 赛果列表 |
| `GET /Game/GetFootballChampionSPs` | 冠军赔率 | 无 | 冠军SP |
| `GET /Game/GetTraditionaMatchs` | 传统足彩 | 无 | 14场/任9 |

---

## 七、团队名映射 (API中文 → teams.json英文)

| API (homeChs/awayChs) | teams.json key |
|------------------------|----------------|
| 加拿大 | Canada |
| 波黑 | BosniaHerzegovina |
| 美国 | USA |
| 巴拉圭 | Paraguay |
| 卡塔尔 | Qatar |
| 瑞士 | Switzerland |
| 巴西 | Brazil |
| 摩洛哥 | Morocco |
| 海地 | Haiti |
| 苏格兰 | Scotland |
| 澳大利亚 | Australia |
| 土耳其 | Turkiye |
| 德国 | Germany |
| 库拉索 | Curacao |
| 荷兰 | Netherlands |
| 日本 | Japan |
| 科特迪瓦 | IvoryCoast |
| 厄瓜多尔 | Ecuador |
| 瑞典 | Sweden |
| 突尼斯 | Tunisia |
| 西班牙 | Spain |
| 佛得角 | CapeVerde |
| 比利时 | Belgium |
| 埃及 | Egypt |
| 沙特 | SaudiArabia |
| 乌拉圭 | Uruguay |
| 伊朗 | Iran |
| 新西兰 | NewZealand |
| 法国 | France |
| 塞内加尔 | Senegal |
| 伊拉克 | Iraq |
| 挪威 | Norway |
| 阿根廷 | Argentina |
| 阿尔及利 | Algeria |
| 奥地利 | Austria |
| 约旦 | Jordan |
| 葡萄牙 | Portugal |
| 刚果金 | DRCongo |
| 英格兰 | England |
| 克罗地亚 | Croatia |
| 加纳 | Ghana |
| 巴拿马 | Panama |
| 乌兹别克 | Uzbekistan |
| 哥伦比亚 | Colombia |
| 墨西哥 | Mexico |
| 南非 | South Africa |
| 韩国 | South Korea |
| 捷克 | Czechia |

---

## 八、体彩官方API (sporttery.cn) — 交叉验证数据源

> **模块:** `src/sporttery_api.py` | **基地址:** `https://webapi.sporttery.cn/gateway/uniform/football/`
> **网页端:** https://m.sporttery.cn/mjc/jsq/zqspf/ (SPF计算器)

### 8.1 可用端点

| 端点 | 用途 | 返回 |
|------|------|------|
| `getMatchCalculatorV1.qry?channel=c` | 足彩计算器 ⭐ | 全市场赔率(HAD/HHAD/CRS/TTG/HAFU) |
| `getMatchDataPageListV1.qry?method=` | 赛果/直播数据 (WAF保护) | 不可用 — curl被EdgeOne拦截 |
| `getOddsHistoryV1.qry?matchId=` | 赔率历史 | 不可用 — 需匹配的matchId |

### 8.2 计算器API数据结构

```json
{
  "success": true,
  "value": {
    "totalCount": 12,
    "lastUpdateTime": "2026-06-15 10:26:09",
    "matchInfoList": [{
      "businessDate": "2026-06-15",
      "subMatchList": [{
        "matchId": 2040174,
        "matchNumStr": "周一013",
        "matchDate": "2026-06-16",
        "matchTime": "00:00:00",
        "homeTeamAbbName": "西班牙",
        "awayTeamAbbName": "佛得角",
        "leagueAbbName": "世界杯",
        "matchStatus": "Selling",
        "homeRank": "[H组1]",
        "awayRank": "[H组2]",

        "had": {"h": "1.35", "d": "4.02", "f": "...", "updateTime": "..."},
        "hhad": {"h": "2.23", "d": "3.22", "a": "2.70", "goalLine": "-1"},
        "crs": {"goalLine": "", "s00s00": "10.50", "s01s00": "9.00", ...},
        "ttg": {"s0": "10.50", "s1": "4.40", "s2": "3.25", ... "s7": "30.00"},
        "hafu": {"hh": "2.20", "hd": "5.50", "ha": "30.00", ...},

        "poolList": [{"poolCode": "HAD", "bettingSingle": 1, "poolStatus": "Selling"}, ...],
        "oddsList": [{"poolCode": "HAD", "h": "1.350", ...}]
      }]
    }],
    "allUpList": {"HAD": [...], "HHAD": [...], ...}
  }
}
```

### 8.3 赔率市场码对照

| 体彩 PoolCode | 含义 | 字段 | 比分格式 |
|---------------|------|------|----------|
| **HAD** | 胜平负 (1X2) | `h/d/a` → home/draw/away | — |
| **HHAD** | 让球胜平负 | `h/d/a` + `goalLine` | — |
| **CRS** | 正确比分 | `s{home}s{away}` → 31个比分 | `s01s02` = 1-2 |
| **TTG** | 总进球 | `s0`-`s7` → 0-7+球 | — |
| **HAFU** | 半全场 | `hh/hd/ha/dh/dd/da/ah/ad/aa` | h=主胜,d=平,a=客胜 |

### 8.4 HAFU (半全场) 编码

| 编码 | 含义 | 编码 | 含义 | 编码 | 含义 |
|------|------|------|------|------|------|
| `hh` | 胜-胜 | `hd` | 胜-平 | `ha` | 胜-负 |
| `dh` | 平-胜 | `dd` | 平-平 | `da` | 平-负 |
| `ah` | 负-胜 | `ad` | 负-平 | `aa` | 负-负 |

### 8.5 与竞彩API交叉验证

```bash
# 单次验证
python src/sporttery_api.py

# 在分析中交叉验证
python -c "
from sporttery_api import SportteryAPI
from live_api import get_live_matches
api = SportteryAPI()
jc = get_live_matches(refresh=True)
results = api.cross_validate([m.to_match_dict() for m in jc])
for r in results:
    if not r['ok']:
        print(f'{r[\"match\"]}: {len(r[\"discrepancies\"])} discrepancies')
"
```

### 8.6 已知限制

- **matchId不通用:** 体彩(204xxxx) vs 竞彩(290xxxx) — 通过队名+日期匹配
- **仅含未开赛:** `matchStatus: "Selling"` — 已完赛比赛从计算器移除
- **HAD可能为空:** 深盘或非单关场次HAD为`{}`，需用HHAD
- **赛果需WebSearch:** 体彩赛果API受WAF保护，使用WebSearch作为备源
- **赔率微差:** 与竞彩可能有1-10%偏差，5%以内为正常

### 8.7 赛果获取三级策略

```
1. 竞彩 GetMatchsResult ──→ ✅ 成功 → 自动结算
                │
                ├── ❌ 空/过期 →
                │      2. WebSearch ──→ ✅ 找到 → 手动结算
                │                      │
                │                      └── ❌ → 
                │                          3. 等待/手动输入
                │
2. 体彩 WebFetch ──→ 受WAF限制 (域名白名单)
```

**WebSearch提示词模板:**
```
"2026 World Cup {home} vs {away} result score June {date} 2026"
```
