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
pytest -q                 # 72 项测试（含中断恢复与旧库迁移 14 项）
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

## 中断恢复与旧库升级（v1.1）

### 待重算状态机

`matches.recompute_state` 持久化每局的重算状态，崩溃/重启后可据此补算：

| 值 | 含义 |
|---|---|
| `0` 已同步 | `result_json` 与当前已落库标注一致 |
| `1` 待重算 | 标注已先落库，但重算在结果入库前中断（重启后按已存标注补算） |
| `2` 待迁移 | 旧库（升级前没有该列）的局，需按当前求解规则重新核算 |

- **先写 SQLite 再重算**：补录、更正、删除标注都在同一事务里写标注并置 `1`，
  随后才重算。进程若在结果入库前退出，库里留下的是「新标注 + 待重算 + 旧结果」，
  而不会出现标注丢失。
- **惰性恢复**：查详情、列表、历史，或继续改标注前，先对涉及的局按已存标注补完中断的重算。
  恢复时「结果、版号、历史」在**同一事务条件提交**（`WHERE recompute_state=?` 守卫）：
  - 中断补算**哪怕结论与旧分类相同**，也补记一轮 `solve_runs` 并把 `solve_version+1`；
  - 已经恢复（状态归零）后再次查询、并发恢复或再次重启，条件更新影响 0 行，**不会多记一轮**。
- **恢复出错明确报错且可重试**：恢复中任何异常都返回 `500` 并保留待重算状态，
  不会吞掉状态、不会写半成品历史；下次访问自动重试。
- **录入新局不等待全库恢复**：`POST /matches` 不扫描其他局，旧库再大也不阻塞新录入。
- **无解时照常保留标注**，并继续以 `old_sheet_valid=false` 标明旧单失效。

### 旧库升级规则

- 启动时 `Store.init()` 检测到旧库缺少 `recompute_state` 列就 `ALTER TABLE` 补列，
  所有旧局置 `2`（待迁移），**不抢跑核算**；逐局在首次被访问时才惰性迁移。
- 每个旧局按**当前同一套求解规则**（`model.solve`）重新核算，并只比较核心结论字段
  （状态、最少改动数、三类球号、旧单是否失效、比分等，不含 `message` 文案）：
  - **结论确有出入**：结果、`solve_version`、历史**一起更新**；
  - **结论相同**：保留原 `result_json` 与版号、不改 `updated_at`，仅补一轮迁移历史；
  - 全部旧局迁完后才把 SQLite `user_version` 推进到 `1`，迁移中途再次重启可继续。
- 迁移失败的局保持 `2`，返回 `500`，下次访问重试。

## 存储

SQLite 三张业务表加每局重算状态：

- `matches`：球队名、两份轮转名单（JSON）、首发队、球数、终局比分、最近结果、
  `solve_version` 与 `recompute_state`（0/1/2，见上）；
- `sheet_balls`：原记分表逐球得分方，**只读保存，不被求解结果覆盖**；
- `annotations`：球号 → 发球方 + 发球人，可增改删，带 `updated_at`；
- `solve_runs`：每次重算（含中断补算与旧库迁移补算）的审计记录（时间、状态、最少改动数）。

标注、原表与结果均落库：进程重启后 `GET /matches/{id}` 与 `/runs` 会先恢复再返回；
每次补录/更正、每轮中断补算与旧库迁移都写入一条 `solve_runs`，重复查询不会重复记账。

## 实测结果（本机验证，2026-12-06）

环境：Python 3.11.2，fastapi 0.165.2 / uvicorn 0.55.0 / pydantic 2.14.4（与 Dockerfile 同版本）。
本机**没有 Docker daemon**（`docker: command not found`），`docker compose up` 未能在本机实际执行，
只做了 Dockerfile / compose 文件与依赖版本的静态核对；本地用同一 `requirements.txt` 启 uvicorn 实测。

1. **全量测试**：`pytest -q` → **72 passed**（原 58 项 + 新增 `tests/test_recovery.py` 14 项）；
   `python scripts/selfcheck.py` → 全部自检通过。
2. **中断恢复（端到端，模拟三个进程）**：补录标注后直接把局置为「待重算」模拟重算入库前崩溃 →
   重启后 `GET /matches/{id}` 先恢复：新标注配上重算后的新分类、`solve_version` 推进、
   中断那一轮历史补齐；再重启一次与重复查询均**不多记一轮**；列表与历史接口同样先恢复。
3. **结论相同也要记账**：补一条不增加约束的标注（球 1 = A:a1），重算结论一字不变，
   恢复后仍 `solve_version+1` 并补一轮历史。
4. **并发/重复恢复只提交一次**：8 线程同时恢复同一局，`solve_runs` 只增加 1 轮
   （条件更新 `WHERE recompute_state=?` 守卫，跨进程也安全）。
5. **恢复出错可重试**：注入求解器异常 → 接口返回 `500` 且文案含「恢复」，待重算状态保留、
   不写半成品历史；解除故障后再次访问成功。无解场景下标注保留、`old_sheet_valid=false`、
   该球 `category=null`。
6. **旧库迁移（用 `data/volley.db` 的真实旧结构副本）**：启动加列并置待迁移、`user_version` 暂不推进；
   首访该局时按当前规则核算——真实旧局重算结论与库存一致（均为 `infeasible`），
   故**结果原文与版号（3）保持不变，仅补 1 轮迁移历史**，全部迁完后 `user_version=1`；
   合成的「结论有出入」旧库则更新结果、版号（2→3）并补历史；待迁移局可直接改标注（先迁移后修改）。
7. **新局录入不被旧库阻塞**：旧局挂着待迁移/待重算时，`POST /matches` 立即成功并标记为已同步。
8. **HTTP 实测**：本地 uvicorn 起服务，`/health=200`、`/docs=200`，OpenAPI 含全部 7 条路径；
   完整演练「录入 → 补录 → 模拟崩溃 → 重启 → 详情/列表/历史恢复 → 重复查询不重复记账」。

## 已知余项 / 边界

- **Docker 实测缺口**：本机无 Docker daemon，`docker compose up --build` 未实际执行；
  Dockerfile 使用 `python:3.11-slim` + 固定版本依赖，健康检查为 `/health`，卷 `volley-data`
  挂载到 `/data`，迁移与恢复逻辑不依赖容器，换到有 Docker 的环境即可直接 `docker compose up` 演示。
- **60 球同队连续得分的比分约束**：DP 状态携带真实比分，因此不会超过终局目标；
  但「最大 60 球」之外没有其他排球规则（如 25 分制、领先 2 分）约束，题目未要求。
- **无解时旧单失效的粒度**：接口层面以整局为单位标记 `old_sheet_valid=false`，
  不区分「哪些球仍可信」；无解时三类球号为空数组是刻意的，因为此时不存在最优方案集合。
- **录像标注的粒度**：标注按「球号 + 发球方 + 发球人」精确匹配轮转下标。
  如果录像只能认出「哪队发球」而认不出人，当前接口要求仍填该队当时可能的发球人，
  不能只标队伍；如需弱化为「只约束队伍」，可把 `Annotation.player` 设为可选并跳过
  轮转下标检查（小改动，未实现）。
- **性能上界**：状态空间随球数线性分层，60 球实测约 10–90 ms；恢复是逐局惰性的，
  单局恢复耗时与一次求解相同，不会在启动时全库扫描。
- **多实例部署**：单局串行化靠进程内 `RLock` + SQLite 条件更新；多进程/多容器共享同一 SQLite 文件时，
  条件更新保证不会重复记账，但高并发写入仍受 SQLite 写锁约束（本服务为单卷轻量场景，未引入 WAL/队列）。
