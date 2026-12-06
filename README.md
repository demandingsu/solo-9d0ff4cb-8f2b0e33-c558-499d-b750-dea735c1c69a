# 排球训练赛单局记分勘误服务

FastAPI + SQLite 的单局记分勘误服务。录入两队 6 人轮转名单、首发队、终局比分、
最多 60 球的记分胜队，以及录像中认出的部分发球人；服务枚举所有符合规则、比分与
录像**且改动球数最少**的方案，把球号分成 **必改 / 可能要改 / 无需改** 三类供助教回看。
补录或更正标注后自动重算；无可行方案时保留新标注，返回无解并标记旧记分表失效。

## 规则模型

- 球号 `1..N`（N ≤ 60），每球恰有一队得分；每球只有一个「该球得分方」是勘误对象。
- 两队各 6 人轮转名单，均从名单**第 1 人（下标 0）**起算；轮转位置即当前发球人。
- **接发队得分**：该队轮转一位，得分者成为新的发球人。
- **发球队得分**：不轮转，仍由原发球人发球。
- 因此给定首发队与逐球得分方，**每一球的发球人唯一确定**。录像标注（球号 + 发球方 +
  发球人）作为硬约束：该球开始时的发球方与轮转位置必须正好指向标注球员。
- 发球人自动蕴含了得分方序列的全部约束，所以求解只在逐球得分方上改一格。

## 最少改动与三类划分

记分表给出逐球得分方 `sheet[1..N]`，候选方案给出 `w[1..N]`。改动数 =
`#{i : w[i] != sheet[i]}`。在所有满足

1. 首发队；
2. 终局比分 `(score_a, score_b)`；
3. 全部录像标注

的方案中取改动数最小者，令 `OPT` 为该最小值。对每个球 `k`：

- **必改**：每个最优方案都改 `k`；
- **可能要改**：有的最优方案改 `k`、有的不改；
- **无需改**：每个最优方案都不改 `k`。

实现方式是**前向 DP + 后向 DP 的精确最优边判定**，不是只求一条最优解：

- 状态 `(ball, server, rot_a, rot_b, score_a, score_b)`，其中 `server ∈ {A,B}`、
  `rot ∈ 0..5`、比分不超过终局目标；每层状态数 ≤ `2 × 6 × 6 × 61 × 61`，但比分和
  轮转由已选得分方唯一决定，实际远小于上界。
- `fwd[i][s]` = 打完前 `i` 球到达 `s` 的最小改动数；`bwd[i][s]` = 从 `s` 走到终局的最小改动数。
- 第 `i` 球的一条边 `(s --w--> s')` 位于某个全局最优方案上，当且仅当
  `fwd[i][s] + cost(i,w) + bwd[i+1][s'] == OPT`。收集这些边在第 `i` 球上是否出现
  「改」/「不改」，即可判定该球属于三类中的哪一类，无需枚举指数级方案。
- 示例方案用 `bwd` 从起点贪心回溯一条最优路径，同时输出每球发球人与轮转下标。

## 运行

### Docker Compose

```bash
docker compose up --build
```

- 交互演示页：<http://localhost:8000/>
- Swagger 文档：<http://localhost:8000/docs>
- 健康检查：<http://localhost:8000/health>
- 数据持久化在命名卷 `volley-data` 中的 `volley.db`（容器内 `/data/volley.db`）。

### 本地开发

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
uvicorn app.main:app --reload
pytest -q                 # 58 项测试
python scripts/selfcheck.py   # 交付自检：并列最优 / 随机穷举交叉 / 补录后无解 / 60 球
```

## API 一览（全部可在 `/docs` 里直接试）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/matches` | 录入记分表 + 初始标注，立即勘误并落库 |
| GET | `/matches` | 列出全部比赛及最近结果 |
| GET | `/matches/{id}` | 比赛详情：逐球分类、示例方案、发球人 |
| POST | `/matches/{id}/annotations` | 补录/更正一条标注（`ball, team, player`）并重算 |
| DELETE | `/matches/{id}/annotations/{ball}` | 删除标注并重算 |
| POST | `/matches/{id}/solve` | 按库中数据强制重算 |
| GET | `/matches/{id}/runs` | 勘误历史（每轮状态与最少改动数） |

`POST /matches` 请求示例（10 球，6:4，A 首发，记分表 `AABBAABBAB`）：

```json
{
  "name": "训练赛单局",
  "team_a_name": "红队",
  "team_b_name": "蓝队",
  "roster_a": ["a1","a2","a3","a4","a5","a6"],
  "roster_b": ["b1","b2","b3","b4","b5","b6"],
  "first_server": "A",
  "final_a": 6,
  "final_b": 4,
  "sheet_winners": ["A","A","B","B","A","A","B","B","A","B"],
  "annotations": [{"ball": 4, "team": "B", "player": "b2"}]
}
```

响应中关键字段：

```json
{
  "result": {
    "status": "ok",
    "min_changes": 1,
    "must_change": [],
    "may_change": [3, 4, 7, 8, 10],
    "no_change": [1, 2, 5, 6, 9],
    "old_sheet_valid": true,
    "message": "可行；最少改动 1 球（必改 0，可能改 5，无需改 5）"
  },
  "balls": [
    {"ball": 4, "sheet_winner": "B", "category": "may_change",
     "solver_winner": "B", "changed": false,
     "server_team": "B", "server": "b2", "server_rotation": 1,
     "annotation": {"ball": 4, "team": "B", "player": "b2"}}
  ]
}
```

无解时 `status="infeasible"`、`min_changes=null`、三类球号均为空数组、
`old_sheet_valid=false`，`balls[].category` 为 `null`，`message` 说明原因；
新标注已经先落库，因此之后可以更正或删除标注来恢复求解。

## 存储

SQLite 三张业务表：

- `matches`：球队名、两份轮转名单（JSON）、首发队、球数、终局比分、最近结果与 `solve_version`；
- `sheet_balls`：原记分表逐球得分方，**只读保存，不被求解结果覆盖**；
- `annotations`：球号 → 发球方 + 发球人，可增改删，带 `updated_at`；
- `solve_runs`：每次重算的审计记录（时间、状态、最少改动数）。

标注、原表与结果均落库：进程重启后 `GET /matches/{id}` 与 `/runs` 仍可回看；
每次补录/更正都写入一条 `solve_runs`。

## 实测结果（本机验证，2026-12-05）

环境：Python 3.11.2，fastapi 0.165.2 / uvicorn 0.55.0 / pydantic 2.14.4（与 Dockerfile 同版本）。
本机**没有 Docker daemon**（`docker: command not found`），因此容器化只做了文件与依赖静态核对，
未实际 `docker compose up`；本地用同一 `requirements.txt` 启服务并实测了全部接口。

1. **并列最优**：`AABBAABBAB`、6:4、A 首发、无标注 → 穷举 2^10 得 5 个最优方案，`OPT=1`；
   DP 给出 `必改=[]`、`可能改=[3,4,7,8,10]`、`无需改=[1,2,5,6,9]`，与穷举逐项一致。
   示例方案实际只改球 3（属可能改集合）。
2. **随机交叉验证**：60 例随机规模 1..10 球（含随机标注、部分无解）DP 与 `2^N` 穷举的
   `status / min_changes / 三类集合` 全部一致；pytest 另含 40 例同型参数化测试。
3. **补录/更正**：
   - 录球 4 = `B:b2` → `ok`，`solve_version` 2；
   - 更正为球 4 = `B:b1`（与规则矛盾）→ `infeasible`，`old_sheet_valid=false`，
     新标注仍保留（响应 `balls[3].annotation` 为 `b1`）；
   - 删除该标注 → 恢复 `ok`，分类回到 `may=[3,4,7,8,10]`；`/runs` 依次记录
     `ok→ok→infeasible→ok`。
4. **60 球**：24 条真实标注、记分表故意错 5 球 → 10.0 ms，`OPT=4`（翻转某球会改变后续
   轮转/比分，故最优改动数可少于人为错球数），示例方案满足全部标注、终局 35:25；
   记分表全对、无标注 → 85.9 ms，`OPT=0`、60 球全部无需改。
5. **测试**：`pytest -q` → 58 passed；`scripts/selfcheck.py` → 全部自检通过。

## 已知余项 / 边界

- **60 球同队连续得分的比分约束**：DP 状态携带真实比分，因此不会超过终局目标；
  但「最大 60 球」之外没有其他排球规则（如 25 分制、领先 2 分）约束，题目未要求。
- **无解时旧单失效的粒度**：接口层面以整局为单位标记 `old_sheet_valid=false`，
  不区分「哪些球仍可信」；无解时三类球号为空数组是刻意的，因为此时不存在最优方案集合。
- **录像标注的粒度**：标注按「球号 + 发球方 + 发球人」精确匹配轮转下标。
  如果录像只能认出「哪队发球」而认不出人，当前接口要求仍填该队当时可能的发球人，
  不能只标队伍；如需弱化为「只约束队伍」，可把 `Annotation.player` 设为可选并跳过
  轮转下标检查（小改动，未实现）。
- **性能上界**：状态空间随球数线性分层，60 球实测约 10–90 ms；若未来允许单局远超 60 球，
  需按目标比分裁剪状态，当前代码已按 `score_a/score_b` 上界裁剪。
- **Docker 实测缺口**：本机无 Docker daemon，`docker compose up --build` 未实际执行；
  Dockerfile 使用 `python:3.11-slim` + 固定版本依赖，健康检查为 `/health`。
