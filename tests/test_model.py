import random

import pytest

from app.model import Annotation, InputError, Lineup, brute_force, solve

RA = ["a1", "a2", "a3", "a4", "a5", "a6"]
RB = ["b1", "b2", "b3", "b4", "b5", "b6"]


def test_rule_rotation_and_continuation():
    """接发得分轮转一位；发球得分原人继续。"""
    lineup = Lineup.build(RA, RB, "A")
    # 球 1、2 A 连得分（a1 连发）；球 3 B 接发得分 → B 轮转一位，b2 发球；
    # 球 4 B 再得分（b2 连发）；球 5 A 接发得分 → A 轮转一位，a2 发球。
    winners = ["A", "A", "B", "B", "A", "A"]
    result = solve(lineup, 4, 2, winners, [])
    assert result.status == "ok"
    servers = [s.server for s in result.example]
    assert servers == ["a1", "a1", "a1", "b2", "b2", "a2"]
    assert [s.server_rotation for s in result.example] == [0, 0, 0, 1, 1, 1]
    assert result.min_changes == 0


def test_annotations_pin_server_identity():
    lineup = Lineup.build(RA, RB, "A")
    # 第 4 球按原表由 b2 发球（B 接了第 3 球后轮转一位）；标注 b2 可行
    ok = solve(lineup, 4, 2, ["A", "A", "B", "B", "A", "A"], [Annotation(4, "B", "b2")])
    assert ok.status == "ok" and ok.min_changes == 0
    # 标注 b1 不可行（第 4 球时 B 队轮转已在 1 位）
    bad = solve(lineup, 4, 2, ["A", "A", "B", "B", "A", "A"], [Annotation(4, "B", "b1")])
    assert bad.status == "infeasible" and bad.old_sheet_valid is False


def test_must_change_example():
    """真实「必改」实例：无标注也可能出现必改球。"""
    lineup = Lineup.build(RA, RB, "B")
    winners = ["A", "B", "B", "A"]
    anns = [Annotation(3, "A", "a2")]
    r = solve(lineup, 2, 2, winners, anns)
    b = brute_force(lineup, 2, 2, winners, anns)
    assert r.status == "ok" and r.min_changes == b["min_changes"] == 2
    assert r.must_change == b["must_change"] == [2]
    assert r.may_change == b["may_change"] == [1, 4]
    assert r.no_change == b["no_change"] == [3]
    assert b["optimal_count"] >= 2


def test_tie_may_change_matches_bruteforce():
    """并列最优：至少有一个球「可改可不改」，分类与穷举一致。"""
    lineup = Lineup.build(RA, RB, "A")
    winners = list("AABBAABBAB")
    r = solve(lineup, 6, 4, winners, [])
    b = brute_force(lineup, 6, 4, winners, [])
    assert r.status == "ok" and r.min_changes == b["min_changes"]
    assert r.must_change == b["must_change"]
    assert r.may_change == b["may_change"]
    assert r.no_change == b["no_change"]
    assert b["optimal_count"] >= 2, "该示例应存在多个并列最优方案"
    assert r.may_change, "并列最优时应出现「可能要改」的球"


@pytest.mark.parametrize(
    "seed",
    list(range(40)),
)
def test_dp_against_bruteforce_random(seed):
    rnd = random.Random(seed)
    n = rnd.randint(1, 10)
    first = rnd.choice("AB")
    # 一半用例从真实序列构造记分表（保证可行），一半随机
    true_seq = [rnd.choice("AB") for _ in range(n)]
    if rnd.random() < 0.5:
        winners = true_seq[:]
    else:
        winners = [rnd.choice("AB") for _ in range(n)]
    sa, sb = winners.count("A"), winners.count("B")
    anns = []
    # 基于 true 序列模拟出真实发球人，随机取一些作为录像标注
    state = (0 if first == "A" else 1, 0, 0, sa, sb)
    # 重新用真实序列模拟以获得发球人：起点分数从 0 开始即可
    st = (0 if first == "A" else 1, 0, 0)
    for i, w in enumerate(true_seq, start=1):
        if rnd.random() < 0.15:
            server = st[0]
            rot = st[1] if server == 0 else st[2]
            anns.append(
                Annotation(i, "AB"[server], (RA if server == 0 else RB)[rot])
            )
        wi = "AB".index(w)
        if wi == st[0]:
            st = (st[0], st[1], st[2])
        elif wi == 0:
            st = (0, (st[1] + 1) % 6, st[2])
        else:
            st = (1, st[1], (st[2] + 1) % 6)
    lineup = Lineup.build(RA, RB, first)
    r = solve(lineup, sa, sb, winners, anns)
    b = brute_force(lineup, sa, sb, winners, anns)
    assert r.status == b["status"]
    if r.status == "ok":
        assert r.min_changes == b["min_changes"]
        assert r.must_change == b["must_change"]
        assert r.may_change == b["may_change"]
        assert r.no_change == b["no_change"]
        assert sum(s.changed for s in r.example) == r.min_changes
        # 示例方案必须满足比分与标注
        assert sum(1 for s in r.example if s.solver_winner == "A") == sa
        for ann in anns:
            s = r.example[ann.ball - 1]
            assert (s.server_team, s.server) == (ann.team, ann.player)
    else:
        assert r.old_sheet_valid is False
        assert r.must_change == [] and r.may_change == [] and r.no_change == []


def test_infeasible_when_score_impossible():
    """终局比分本身总是可得（每球可任选得分方）；无解只能由标注造成。"""
    lineup = Lineup.build(RA, RB, "A")
    # 第 1 球必为 A 的 a1 发球。第 2 球：若 A 得球 1 则仍 a1 发球；
    # 若 B 得球 1 则 b2 发球。因此「第 2 球 A 的 a2 发球」无解。
    r = solve(lineup, 2, 2, ["A", "A", "B", "B"], [Annotation(2, "A", "a2")])
    assert r.status == "infeasible"
    assert r.old_sheet_valid is False
    assert r.min_changes is None
    # 对照：第 1 球 a1 发球可行
    ok = solve(lineup, 2, 2, ["A", "A", "B", "B"], [Annotation(1, "A", "a1")])
    assert ok.status == "ok"


def test_infeasible_annotation_contradiction():
    lineup = Lineup.build(RA, RB, "B")
    # B 首发：第 1 球必由 b1 发球；标注 a1 发球不可能
    r = solve(lineup, 6, 4, list("AABBAABBAB"), [Annotation(1, "A", "a1")])
    assert r.status == "infeasible"
    assert r.old_sheet_valid is False


def test_input_validation():
    with pytest.raises(InputError):
        Lineup.build(["a1"], RB, "A")
    with pytest.raises(InputError):
        Lineup.build(RA, ["b1", "b1", "b3", "b4", "b5", "b6"], "A")
    with pytest.raises(InputError):
        solve(Lineup.build(RA, RB, "A"), 3, 0, ["A", "A"], [])
    with pytest.raises(InputError):
        solve(Lineup.build(RA, RB, "A"), 1, 1, ["A"], [])
    with pytest.raises(InputError):
        solve(Lineup.build(RA, RB, "A"), 1, 1, ["A", "B"], [Annotation(3, "A", "a1")])
    with pytest.raises(InputError):
        solve(Lineup.build(RA, RB, "A"), 1, 1, ["A", "B"], [Annotation(1, "A", "nobody")])


def test_60_balls_completes_quickly():
    import time

    rnd = random.Random(11)
    seq = [rnd.choice("AB") for _ in range(60)]
    sa = seq.count("A")
    lineup = Lineup.build(RA, RB, "A")
    start = time.perf_counter()
    r = solve(lineup, sa, 60 - sa, seq, [])
    elapsed = time.perf_counter() - start
    assert r.status == "ok" and r.min_changes == 0
    assert elapsed < 5.0
