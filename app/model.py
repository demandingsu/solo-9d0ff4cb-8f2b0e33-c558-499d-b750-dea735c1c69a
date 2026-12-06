"""单局排球记分勘误：规则模型与「最少改动」求解。

规则（按题目约定）：

* 球号 1..N，N ≤ 60；每球有且仅有一队得分。
* 两队各 6 人轮转名单，均从名单第 1 人（下标 0）起算。
* 接发队得分：该队轮转一位，得分者成为新的发球人。
* 发球队得分：不轮转，仍由原发球人发球。
* 由此，给定首发队和逐球得分方，每一球的发球人唯一确定。

勘误对象是记分表上的「逐球得分方」。录像标注给出部分球号的发球人，
方案必须与该发球人一致。目标是改动得分方格子的球数最少。

分类定义（对全部最少改动方案取并/交）：

* 必改：所有最少方案都改动该球；
* 可能要改：有的最少方案改、有的不改；
* 无需改：所有最少方案都不改该球。

实现：前向 DP + 后向 DP。前向给出到达每个状态的最小改动数，
后向给出从该状态到终局的最小改动数；二者相加等于全局最优的边，
恰好位于某个全局最优方案上。逐球收集这些边覆盖的「改 / 不改」，
即可得到三类球号，而不必枚举指数级的方案。
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from typing import Iterable, Mapping, Sequence

MAX_BALLS = 60
TEAM_SIZE = 6
INF = 10**9
TEAM_INDEX = {"A": 0, "B": 1}
TEAM_NAME = ("A", "B")


class InputError(ValueError):
    """输入不合法（区别于「无可行方案」）。"""


def normalize_roster(names: Sequence[str]) -> tuple[str, ...]:
    if isinstance(names, str):
        raise InputError("轮转名单必须是 6 个名字的数组")
    cleaned = tuple(str(x).strip() for x in names)
    if len(cleaned) != TEAM_SIZE:
        raise InputError(f"轮转名单必须恰好 {TEAM_SIZE} 人，收到 {len(cleaned)} 人")
    if any(not x for x in cleaned):
        raise InputError("轮转名单不能含空名字")
    if len(set(cleaned)) != len(cleaned):
        raise InputError("同一队的轮转名单不能有重名")
    return cleaned


@dataclass(frozen=True)
class Lineup:
    roster_a: tuple[str, ...]
    roster_b: tuple[str, ...]
    first_server: str  # "A" / "B"

    @classmethod
    def build(
        cls,
        roster_a: Sequence[str],
        roster_b: Sequence[str],
        first_server: str,
    ) -> "Lineup":
        team = str(first_server).strip().upper()
        if team not in ("A", "B"):
            raise InputError("首发队必须是 A 或 B")
        return cls(normalize_roster(roster_a), normalize_roster(roster_b), team)

    def roster(self, team_idx: int) -> tuple[str, ...]:
        return self.roster_a if team_idx == 0 else self.roster_b


@dataclass(frozen=True)
class Annotation:
    """录像标注：某球由某队某人发球。"""

    ball: int
    team: str
    player: str


@dataclass
class Serve:
    """示例方案中的一球。"""

    ball: int
    sheet_winner: str  # 原表得分方
    solver_winner: str  # 方案得分方
    changed: bool
    server_team: str  # 本球发球方
    server: str  # 本球发球人
    server_rotation: int  # 发球人在该队轮转中的下标（0..5）


@dataclass
class SolveResult:
    status: str  # "ok" | "infeasible"
    n_balls: int
    score_a: int
    score_b: int
    first_server: str
    min_changes: int | None
    changed_balls_count: int | None
    must_change: list[int] = field(default_factory=list)
    may_change: list[int] = field(default_factory=list)
    no_change: list[int] = field(default_factory=list)
    example: list[Serve] | None = None
    old_sheet_valid: bool = True
    message: str = ""

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "n_balls": self.n_balls,
            "score_a": self.score_a,
            "score_b": self.score_b,
            "first_server": self.first_server,
            "min_changes": self.min_changes,
            "changed_balls_count": self.changed_balls_count,
            "must_change": self.must_change,
            "may_change": self.may_change,
            "no_change": self.no_change,
            "example": [
                {
                    "ball": s.ball,
                    "sheet_winner": s.sheet_winner,
                    "solver_winner": s.solver_winner,
                    "changed": s.changed,
                    "server_team": s.server_team,
                    "server": s.server,
                    "server_rotation": s.server_rotation,
                }
                for s in (self.example or [])
            ],
            "old_sheet_valid": self.old_sheet_valid,
            "message": self.message,
        }


def _validate_inputs(
    lineup: Lineup,
    score_a: int,
    score_b: int,
    recorded: Sequence[str],
    annotations: Iterable[Annotation],
) -> tuple[int, list[int], dict[int, tuple[int, int]]]:
    n = len(recorded)
    if not (1 <= n <= MAX_BALLS):
        raise InputError(f"球数必须在 1..{MAX_BALLS}，收到 {n}")
    if score_a < 0 or score_b < 0:
        raise InputError("终局比分不能为负")
    if score_a + score_b != n:
        raise InputError(
            f"终局比分之和 {score_a}+{score_b} 与球数 {n} 不一致：每个球恰有一队得分"
        )
    rec: list[int] = []
    for i, w in enumerate(recorded, start=1):
        key = str(w).strip().upper()
        if key not in TEAM_INDEX:
            raise InputError(f"第 {i} 球的得分方必须是 A 或 B，收到 {w!r}")
        rec.append(TEAM_INDEX[key])

    ann_map: dict[int, tuple[int, int]] = {}
    for ann in annotations:
        ball = ann.ball
        if not (1 <= ball <= n):
            raise InputError(f"标注球号 {ball} 超出 1..{n}")
        key = str(ann.team).strip().upper()
        if key not in TEAM_INDEX:
            raise InputError(f"球 {ball} 的标注队伍必须是 A 或 B")
        ti = TEAM_INDEX[key]
        try:
            ri = lineup.roster(ti).index(str(ann.player).strip())
        except ValueError:
            raise InputError(
                f"球 {ball} 的标注球员 {ann.player!r} 不在 {key} 队轮转名单中"
            ) from None
        if ball in ann_map:
            raise InputError(f"球 {ball} 有重复标注")
        ann_map[ball] = (ti, ri)
    return n, rec, ann_map


def _step(
    state: tuple[int, int, int, int, int],
    winner: int,
    target_a: int,
    target_b: int,
) -> tuple[int, int, int, int, int] | None:
    """状态 (server, rot_a, rot_b, score_a, score_b) 在本球得分方 winner 下的下一状态。"""
    server, ra, rb, sa, sb = state
    if winner == server:
        # 发球队得分：不轮转，原发球人继续
        if winner == 0:
            if sa + 1 > target_a:
                return None
            return (server, ra, rb, sa + 1, sb)
        if sb + 1 > target_b:
            return None
        return (server, ra, rb, sa, sb + 1)
    # 接发队得分：轮转一位，得分者成为新的发球人
    if winner == 0:
        if sa + 1 > target_a:
            return None
        return (0, (ra + 1) % TEAM_SIZE, rb, sa + 1, sb)
    if sb + 1 > target_b:
        return None
    return (1, ra, (rb + 1) % TEAM_SIZE, sa, sb + 1)


def _state_ok_for_annotation(
    state: tuple[int, int, int, int, int], ann: tuple[int, int] | None
) -> bool:
    if ann is None:
        return True
    team, rot = ann
    server = state[0]
    if server != team:
        return False
    return (state[1] if team == 0 else state[2]) == rot


def solve(
    lineup: Lineup,
    score_a: int,
    score_b: int,
    recorded: Sequence[str],
    annotations: Iterable[Annotation] = (),
) -> SolveResult:
    n, rec, ann_map = _validate_inputs(lineup, score_a, score_b, recorded, annotations)
    s0 = (TEAM_INDEX[lineup.first_server], 0, 0, 0, 0)

    # ---- 前向 DP：fwd[i][state] = 打完 i 球到达 state 的最小改动数 ----
    fwd: list[dict[tuple[int, int, int, int, int], int]] = [dict() for _ in range(n + 1)]
    fwd[0][s0] = 0
    for i in range(n):
        ann = ann_map.get(i + 1)
        nxt: dict[tuple[int, int, int, int, int], int] = {}
        for state, cost in fwd[i].items():
            if not _state_ok_for_annotation(state, ann):
                continue
            for winner in (0, 1):
                ns = _step(state, winner, score_a, score_b)
                if ns is None:
                    continue
                nc = cost + (1 if winner != rec[i] else 0)
                old = nxt.get(ns)
                if old is None or nc < old:
                    nxt[ns] = nc
        fwd[i + 1] = nxt
        if not nxt:
            return _infeasible(n, score_a, score_b, lineup)

    # ---- 后向 DP：bwd[i][state] = 从打完 i 球的状态走到终局的最小改动数 ----
    bwd: list[dict[tuple[int, int, int, int, int], int]] = [dict() for _ in range(n + 1)]
    for state in fwd[n]:
        # 前向已保证每层分数之和 = 球数且不超目标，终局必然恰为目标
        bwd[n][state] = 0
    for i in range(n - 1, -1, -1):
        ann = ann_map.get(i + 1)
        layer = bwd[i]
        for state in fwd[i]:
            if not _state_ok_for_annotation(state, ann):
                layer[state] = INF
                continue
            best = INF
            for winner in (0, 1):
                ns = _step(state, winner, score_a, score_b)
                if ns is None:
                    continue
                sub = bwd[i + 1].get(ns)
                if sub is None or sub >= INF:
                    continue
                val = sub + (1 if winner != rec[i] else 0)
                if val < best:
                    best = val
            layer[state] = best

    opt = bwd[0].get(s0, INF)
    if opt >= INF:
        return _infeasible(n, score_a, score_b, lineup)

    # ---- 标出位于某个最优方案上的边，收集每球是否可「改」/「不改」 ----
    can_keep = [False] * n
    can_change = [False] * n
    for i in range(n):
        ann = ann_map.get(i + 1)
        bi = bwd[i]
        bnext = bwd[i + 1]
        for state, fcost in fwd[i].items():
            if not _state_ok_for_annotation(state, ann):
                continue
            if bi.get(state, INF) >= INF:
                continue
            for winner in (0, 1):
                ns = _step(state, winner, score_a, score_b)
                if ns is None:
                    continue
                sub = bnext.get(ns)
                if sub is None or sub >= INF:
                    continue
                edge_cost = 1 if winner != rec[i] else 0
                if fcost + edge_cost + sub == opt:
                    if edge_cost == 0:
                        can_keep[i] = True
                    else:
                        can_change[i] = True

    must = [i + 1 for i in range(n) if can_change[i] and not can_keep[i]]
    may = [i + 1 for i in range(n) if can_change[i] and can_keep[i]]
    no = [i + 1 for i in range(n) if can_keep[i] and not can_change[i]]
    if any(not can_keep[i] and not can_change[i] for i in range(n)):
        raise AssertionError("存在没有任何最优方案经过的球，DP 实现有误")

    exam = _rebuild_example(lineup, s0, score_a, score_b, rec, ann_map, n, bwd, opt)
    return SolveResult(
        status="ok",
        n_balls=n,
        score_a=score_a,
        score_b=score_b,
        first_server=lineup.first_server,
        min_changes=opt,
        changed_balls_count=sum(1 for s in exam if s.changed),
        must_change=must,
        may_change=may,
        no_change=no,
        example=exam,
        old_sheet_valid=True,
        message=(
            f"可行；最少改动 {opt} 球（必改 {len(must)}，可能改 {len(may)}，"
            f"无需改 {len(no)}）"
        ),
    )


def _infeasible(n: int, score_a: int, score_b: int, lineup: Lineup) -> SolveResult:
    return SolveResult(
        status="infeasible",
        n_balls=n,
        score_a=score_a,
        score_b=score_b,
        first_server=lineup.first_server,
        min_changes=None,
        changed_balls_count=None,
        must_change=[],
        may_change=[],
        no_change=[],
        example=None,
        old_sheet_valid=False,
        message="无可行方案：没有任何逐球得分方序列同时满足终局比分、首发队与录像发球标注；原记分表失效",
    )


def _rebuild_example(
    lineup: Lineup,
    s0: tuple[int, int, int, int, int],
    target_a: int,
    target_b: int,
    rec: list[int],
    ann_map: Mapping[int, tuple[int, int]],
    n: int,
    bwd: list[dict[tuple[int, int, int, int, int], int]],
    opt: int,
) -> list[Serve]:
    state = s0
    plan: list[Serve] = []
    for i in range(n):
        ann = ann_map.get(i + 1)
        best_w = None
        best_val = INF
        best_ns = None
        for winner in (0, 1):
            ns = _step(state, winner, target_a, target_b)
            if ns is None:
                continue
            sub = bwd[i + 1].get(ns)
            if sub is None or sub >= INF:
                continue
            val = sub + (1 if winner != rec[i] else 0)
            if val < best_val:
                best_val = val
                best_w = winner
                best_ns = ns
        if best_w is None or best_ns is None:
            raise AssertionError("无法沿最优路径回溯")
        server = state[0]
        rot = state[1] if server == 0 else state[2]
        plan.append(
            Serve(
                ball=i + 1,
                sheet_winner=TEAM_NAME[rec[i]],
                solver_winner=TEAM_NAME[best_w],
                changed=best_w != rec[i],
                server_team=TEAM_NAME[server],
                server=lineup.roster(server)[rot],
                server_rotation=rot,
            )
        )
        state = best_ns
    if state[3] != target_a or state[4] != target_b:
        raise AssertionError("示例方案终局比分不符")
    return plan


# --------------------------------------------------------------------------
# 供测试/审计使用的穷举参照实现（仅适用于小球数）
# --------------------------------------------------------------------------

def brute_force(
    lineup: Lineup,
    score_a: int,
    score_b: int,
    recorded: Sequence[str],
    annotations: Iterable[Annotation] = (),
) -> dict:
    """穷举所有 2^N 得分方序列，返回与 solve() 同构的分类结果。

    只用于测试中的小规模交叉验证；时间复杂度 O(2^N)。
    """
    n, rec, ann_map = _validate_inputs(lineup, score_a, score_b, recorded, annotations)
    s0 = (TEAM_INDEX[lineup.first_server], 0, 0, 0, 0)
    best_cost = None
    optimal_sequences: list[tuple[int, ...]] = []

    for seq in itertools.product((0, 1), repeat=n):
        state = s0
        ok = True
        for i, winner in enumerate(seq):
            if not _state_ok_for_annotation(state, ann_map.get(i + 1)):
                ok = False
                break
            ns = _step(state, winner, score_a, score_b)
            if ns is None:
                ok = False
                break
            state = ns
        if not ok or state[3] != score_a or state[4] != score_b:
            continue
        cost = sum(1 for w, r in zip(seq, rec) if w != r)
        if best_cost is None or cost < best_cost:
            best_cost = cost
            optimal_sequences = [seq]
        elif cost == best_cost:
            optimal_sequences.append(seq)

    if best_cost is None:
        return {
            "status": "infeasible",
            "min_changes": None,
            "must_change": [],
            "may_change": [],
            "no_change": [],
            "optimal_count": 0,
        }
    can_keep = [any(seq[i] == rec[i] for seq in optimal_sequences) for i in range(n)]
    can_change = [any(seq[i] != rec[i] for seq in optimal_sequences) for i in range(n)]
    return {
        "status": "ok",
        "min_changes": best_cost,
        "must_change": [i + 1 for i in range(n) if can_change[i] and not can_keep[i]],
        "may_change": [i + 1 for i in range(n) if can_change[i] and can_keep[i]],
        "no_change": [i + 1 for i in range(n) if can_keep[i] and not can_change[i]],
        "optimal_count": len(optimal_sequences),
    }
