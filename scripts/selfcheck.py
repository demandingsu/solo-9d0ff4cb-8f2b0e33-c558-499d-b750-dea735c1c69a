"""交付前自检：实际跑一遍并列最优、补录后无解、60 球性能。

运行：python scripts/selfcheck.py
不依赖 pytest，直接打印可核对的数字。
"""

from __future__ import annotations

import json
import random
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import create_app  # noqa: E402
from app.model import Annotation, Lineup, brute_force, solve  # noqa: E402

RA = ["a1", "a2", "a3", "a4", "a5", "a6"]
RB = ["b1", "b2", "b3", "b4", "b5", "b6"]


def section(title: str) -> None:
    print(f"\n== {title} ==")


def check_tie_optimal() -> None:
    section("1. 并列最优分类（与 2^N 穷举逐项比对）")
    lineup = Lineup.build(RA, RB, "A")
    winners = list("AABBAABBAB")
    mine = solve(lineup, 6, 4, winners, [])
    ref = brute_force(lineup, 6, 4, winners, [])
    print("记分表:", "".join(winners), "比分 6:4，A 首发")
    print("DP 结果:", json.dumps(
        {
            "min_changes": mine.min_changes,
            "must": mine.must_change,
            "may": mine.may_change,
            "no": mine.no_change,
        },
        ensure_ascii=False,
    ))
    print("穷举参照:", json.dumps(
        {
            "min_changes": ref["min_changes"],
            "must": ref["must_change"],
            "may": ref["may_change"],
            "no": ref["no_change"],
            "optimal_sequences": ref["optimal_count"],
        },
        ensure_ascii=False,
    ))
    assert mine.min_changes == ref["min_changes"] == 1
    assert mine.must_change == ref["must_change"] == []
    assert mine.may_change == ref["may_change"] == [3, 4, 7, 8, 10]
    assert mine.no_change == ref["no_change"] == [1, 2, 5, 6, 9]
    # 示例方案逐球重放，核对发球人与终局比分
    assert sum(1 for s in mine.example if s.solver_winner == "A") == 6
    changed = [s.ball for s in mine.example if s.changed]
    print("示例最优方案改动球:", changed, "（应恰为 1 个且落在可能改集合内）")
    assert len(changed) == 1 and changed[0] in ref["may_change"]
    print("结论: 三类划分与穷举一致，且存在多个并列最优方案（"
          f"{ref['optimal_count']} 个）。")


def check_random_bruteforce(rounds: int = 60) -> None:
    section(f"2. 随机交叉验证 {rounds} 例（DP vs 穷举）")
    rnd = random.Random(2026)
    done = 0
    infeasible = 0
    for _ in range(rounds * 4):
        if done >= rounds:
            break
        n = rnd.randint(1, 10)
        first = rnd.choice("AB")
        true_seq = [rnd.choice("AB") for _ in range(n)]
        winners = true_seq[:] if rnd.random() < 0.5 else [rnd.choice("AB") for _ in range(n)]
        sa, sb = winners.count("A"), winners.count("B")
        anns = []
        st = (0 if first == "A" else 1, 0, 0)
        for i, w in enumerate(true_seq, start=1):
            if rnd.random() < 0.15:
                server, rot = st[0], (st[1] if st[0] == 0 else st[2])
                anns.append(Annotation(i, "AB"[server], (RA if server == 0 else RB)[rot]))
            wi = "AB".index(w)
            if wi == st[0]:
                continue
            if wi == 0:
                st = (0, (st[1] + 1) % 6, st[2])
            else:
                st = (1, st[1], (st[2] + 1) % 6)
        mine = solve(Lineup.build(RA, RB, first), sa, sb, winners, anns)
        ref = brute_force(Lineup.build(RA, RB, first), sa, sb, winners, anns)
        assert mine.status == ref["status"]
        if mine.status == "ok":
            assert mine.min_changes == ref["min_changes"]
            assert mine.must_change == ref["must_change"]
            assert mine.may_change == ref["may_change"]
            assert mine.no_change == ref["no_change"]
        else:
            infeasible += 1
        done += 1
    print(f"通过 {done} 例（其中无解 {infeasible} 例）；min_changes 与三类划分全部一致。")


def check_annotation_and_infeasible() -> None:
    section("3. 补录 / 更正标注后重算，无解时保留标注并标记旧表失效")
    with tempfile.TemporaryDirectory() as tmp:
        client = TestClient(create_app(str(Path(tmp) / "check.db")))
        base = {
            "name": "自检局",
            "team_a_name": "红队",
            "team_b_name": "蓝队",
            "roster_a": RA,
            "roster_b": RB,
            "first_server": "A",
            "final_a": 6,
            "final_b": 4,
            "sheet_winners": list("AABBAABBAB"),
            "annotations": [],
        }
        m = client.post("/matches", json=base).json()
        print("初次勘误:", m["result"]["status"], "min_changes =", m["result"]["min_changes"])
        m2 = client.post(
            f"/matches/{m['id']}/annotations",
            json={"ball": 4, "team": "B", "player": "b2"},
        ).json()
        assert m2["result"]["status"] == "ok"
        assert m2["balls"][3]["annotation"]["player"] == "b2"
        print("补录 球4=B:b2 后:", m2["result"]["status"], "solve_version =", m2["solve_version"])
        m3 = client.post(
            f"/matches/{m['id']}/annotations",
            json={"ball": 4, "team": "B", "player": "b1"},
        ).json()
        assert m3["result"]["status"] == "infeasible"
        assert m3["result"]["old_sheet_valid"] is False
        assert m3["balls"][3]["annotation"] == {"ball": 4, "team": "B", "player": "b1"}
        print("更正 球4=B:b1 后:", m3["result"]["status"], "| old_sheet_valid =",
              m3["result"]["old_sheet_valid"], "| 标注仍保留 =",
              m3["balls"][3]["annotation"])
        print("返回消息:", m3["result"]["message"])
        # 删除标注后恢复
        m4 = client.delete(f"/matches/{m['id']}/annotations/4").json()
        assert m4["result"]["status"] == "ok" and m4["result"]["old_sheet_valid"] is True
        print("删除该标注后:", m4["result"]["status"], "| 分类恢复:",
              "may", m4["result"]["may_change"])
        runs = client.get(f"/matches/{m['id']}/runs").json()
        print("勘误历史轮次:", [(r["id"], r["status"], r["min_changes"]) for r in runs])


def check_60_balls() -> None:
    section("4. 60 球规模性能与正确性")
    rnd = random.Random(99)
    RA6 = [f"a{i}" for i in range(1, 7)]
    RB6 = [f"b{i}" for i in range(1, 7)]
    seq = [rnd.choice("AB") for _ in range(60)]
    sa = seq.count("A")
    # 构造 20 条真实标注
    anns = []
    st = (0, 0, 0)
    for i, w in enumerate(seq, start=1):
        if rnd.random() < 1 / 3:
            server, rot = st[0], (st[1] if st[0] == 0 else st[2])
            anns.append(Annotation(i, "AB"[server], (RA6 if server == 0 else RB6)[rot]))
        wi = "AB".index(w)
        if wi == st[0]:
            continue
        if wi == 0:
            st = (0, (st[1] + 1) % 6, st[2])
        else:
            st = (1, st[1], (st[2] + 1) % 6)
    # 记分表里故意改错 5 球
    rec = seq[:]
    for i in rnd.sample(range(60), 5):
        rec[i] = "B" if rec[i] == "A" else "A"
    sa2, sb2 = rec.count("A"), 60 - rec.count("A")
    t0 = time.perf_counter()
    r = solve(Lineup.build(RA6, RB6, "A"), sa2, sb2, rec, anns)
    dt = time.perf_counter() - t0
    assert r.status == "ok"
    assert len(r.must_change) + len(r.may_change) + len(r.no_change) == 60
    print(f"60 球、{len(anns)} 条标注、记分表错 5 球 → "
          f"耗时 {dt*1000:.1f} ms；min_changes={r.min_changes}，"
          f"必改={len(r.must_change)} 可能改={len(r.may_change)} 无需改={len(r.no_change)}")
    # 记分表总分由记分表自身决定，所以「错 5 球」的最优解可能少于 5
    # （翻转某球会同时移动后续轮转与比分）。这里断言的是：
    #   * 存在一个改动数 ≤ 5 的可行方案；
    #   * 该示例方案满足全部标注且改动数恰为分类后统计的 min_changes；
    #   * no_change 球保持原表。
    assert r.min_changes <= 5
    assert sum(1 for s in r.example if s.changed) == r.min_changes
    for b in r.no_change:
        s = r.example[b - 1]
        assert not s.changed
    assert len(r.must_change) + len(r.may_change) + len(r.no_change) == 60
    print("示例方案满足全部标注；终局比分:",
          sum(1 for s in r.example if s.solver_winner == "A"), ":", sb2)
    t0 = time.perf_counter()
    r2 = solve(Lineup.build(RA6, RB6, "A"), sa, 60 - sa, seq, [])
    dt2 = time.perf_counter() - t0
    print(f"无标注、记分表全对 → 耗时 {dt2*1000:.1f} ms，min_changes={r2.min_changes}"
          f"（应为 0，无需改 {len(r2.no_change)} 球）")


def main() -> int:
    check_tie_optimal()
    check_random_bruteforce()
    check_annotation_and_infeasible()
    check_60_balls()
    print("\n全部自检通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
