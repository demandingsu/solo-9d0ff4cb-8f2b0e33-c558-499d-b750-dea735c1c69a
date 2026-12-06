"""中断恢复与旧库迁移的专项测试。

场景覆盖（对应交付要求）：

* 标注先落库、重算结果入库前「崩溃」：重启后详情/列表/历史先恢复，新标注配上新分类；
* 哪怕重算结论与旧分类相同，也要补记一轮历史并推进版号；
* 重复查询 / 并发恢复 / 再次中断都不能多记一轮（条件提交）；
* 恢复出错明确 500、状态保留，下次可重试；
* 无解时标注保留、旧单失效标记保留；
* 旧库升级：加列标记待迁移，按当前规则逐局核算；结论相同只补历史不动结果/版号，
  结论确有出入才一起更新结果、版号与历史；全部迁完才推进 schema 版本号；
* 录入新局不等待全库恢复。
"""

from __future__ import annotations

import json
import sqlite3
import threading

import pytest
from fastapi.testclient import TestClient

from app import main as main_module
from app.main import RecoveryError, create_app
from app.storage import (
    STATE_CLEAN,
    STATE_PENDING_MIGRATION,
    STATE_PENDING_RECOMPUTE,
    Store,
)

RA = ["a1", "a2", "a3", "a4", "a5", "a6"]
RB = ["b1", "b2", "b3", "b4", "b5", "b6"]

BASE = {
    "name": "训练赛单局",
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


@pytest.fixture()
def client(tmp_path):
    app = create_app(str(tmp_path / "test.db"))
    with TestClient(app) as c:
        yield c


def make(client, **overrides):
    body = dict(BASE)
    body.update(overrides)
    r = client.post("/matches", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _store_of(client) -> Store:
    return client.app.state.store


# ---------------------------------------------------------- 中断恢复（重启）


def test_crash_between_annotation_and_save_recovers_on_restart(tmp_path):
    db = str(tmp_path / "crash.db")
    app1 = create_app(db)
    with TestClient(app1) as c1:
        m = make(c1)
        store = _store_of(c1)
        # 模拟「标注已落库、结果入库前进程退出」：直接写标注（同事务置待重算），
        # 不走 API 的重算提交。
        store.upsert_annotation(m["id"], ball=4, team="B", player="b2")
        assert store.recompute_state_of(m["id"]) == STATE_PENDING_RECOMPUTE
        stale = store.get_match(m["id"])
        # 崩溃现场：新标注已经在库里，但结果还是旧分类
        assert stale["annotations"][0]["player"] == "b2"
        assert store.solve_runs(m["id"]) and len(store.solve_runs(m["id"])) == 1

    # 重启：新进程打开同一个库
    app2 = create_app(db)
    with TestClient(app2) as c2:
        got = c2.get(f"/matches/{m['id']}").json()
        # 新标注配上重算后的新分类（不再是旧结果）
        assert got["balls"][3]["annotation"] == {"ball": 4, "team": "B", "player": "b2"}
        assert got["result"]["status"] == "ok"
        assert got["solve_version"] == 2
        store2 = _store_of(c2)
        assert store2.recompute_state_of(m["id"]) == STATE_CLEAN
        # 中断的那一轮历史已补齐
        runs = c2.get(f"/matches/{m['id']}/runs").json()
        assert len(runs) == 2
        assert [r["status"] for r in runs] == ["ok", "ok"]


def test_recovery_runs_before_list_and_history(tmp_path):
    db = str(tmp_path / "crash2.db")
    app1 = create_app(db)
    with TestClient(app1) as c1:
        m = make(c1)
        _store_of(c1).upsert_annotation(m["id"], ball=4, team="B", player="b2")

    with TestClient(create_app(db)) as c2:
        # 列表接口先恢复：不能返回「新标注 + 旧分类」
        rows = c2.get("/matches").json()
        assert len(rows) == 1
        assert rows[0]["solve_version"] == 2
        assert rows[0]["balls"][3]["annotation"]["player"] == "b2"
        assert _store_of(c2).recompute_state_of(m["id"]) == STATE_CLEAN
        # 历史接口同样先恢复
        runs = c2.get(f"/matches/{m['id']}/runs").json()
        assert len(runs) == 2


def test_same_conclusion_still_records_one_run(tmp_path):
    """结论相同的中断补算：结果内容不变，也要记本轮历史、推进版号。"""
    db = str(tmp_path / "same.db")
    app1 = create_app(db)
    with TestClient(app1) as c1:
        m = make(c1)
        before = c1.get(f"/matches/{m['id']}").json()
        store = _store_of(c1)
        # A 首发时球 1 必由 a1 发球：该标注不增加任何约束，重算结论必然相同
        store.upsert_annotation(m["id"], ball=1, team="A", player="a1")

    with TestClient(create_app(db)) as c2:
        after = c2.get(f"/matches/{m['id']}").json()
        assert after["result"] == before["result"]  # 结论一字未变
        assert after["solve_version"] == before["solve_version"] + 1  # 版号仍 +1
        runs = c2.get(f"/matches/{m['id']}/runs").json()
        assert len(runs) == 2  # 历史仍补了一轮
        # 再来一次查询不能多记
        c2.get(f"/matches/{m['id']}")
        c2.get("/matches")
        assert len(c2.get(f"/matches/{m['id']}/runs").json()) == 2
        assert c2.get(f"/matches/{m['id']}").json()["solve_version"] == 2


def test_repeated_and_concurrent_recovery_commit_once(tmp_path):
    db = str(tmp_path / "concurrent.db")
    app1 = create_app(db)
    with TestClient(app1) as c1:
        m = make(c1)
        _store_of(c1).upsert_annotation(m["id"], ball=4, team="B", player="b2")

    app2 = create_app(db)
    with TestClient(app2) as c2:
        recovery = c2.app.state.recovery
        barrier = threading.Barrier(8)

        def worker() -> None:
            barrier.wait()
            recovery.ensure_recovered(m["id"])

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        runs = c2.get(f"/matches/{m['id']}/runs").json()
        assert len(runs) == 2  # 8 个并发恢复只允许落一轮
        assert _store_of(c2).recompute_state_of(m["id"]) == STATE_CLEAN


def test_recovery_failure_is_explicit_and_retryable(tmp_path, monkeypatch):
    db = str(tmp_path / "fail.db")
    app1 = create_app(db)
    with TestClient(app1) as c1:
        m = make(c1)
        _store_of(c1).upsert_annotation(m["id"], ball=4, team="B", player="b2")

    app2 = create_app(db)
    with TestClient(app2) as c2:
        store = _store_of(c2)

        def boom(_match):
            raise RuntimeError("模拟求解器崩溃")

        monkeypatch.setattr(main_module, "_compute_result", boom)
        r = c2.get(f"/matches/{m['id']}")
        assert r.status_code == 500
        assert "恢复" in r.json()["detail"]
        # 状态保留：下次可重试
        assert store.recompute_state_of(m["id"]) == STATE_PENDING_RECOMPUTE
        assert len(store.solve_runs(m["id"])) == 1  # 失败不写历史

        monkeypatch.undo()
        ok = c2.get(f"/matches/{m['id']}")
        assert ok.status_code == 200
        assert store.recompute_state_of(m["id"]) == STATE_CLEAN
        assert len(store.solve_runs(m["id"])) == 2


def test_recovery_to_infeasible_keeps_annotation_and_marks_sheet_invalid(tmp_path):
    db = str(tmp_path / "infeasible.db")
    app1 = create_app(db)
    with TestClient(app1) as c1:
        m = make(c1)
        # 球 4 标 B:b1 与规则矛盾 → 无解
        _store_of(c1).upsert_annotation(m["id"], ball=4, team="B", player="b1")

    with TestClient(create_app(db)) as c2:
        got = c2.get(f"/matches/{m['id']}").json()
        assert got["result"]["status"] == "infeasible"
        assert got["result"]["old_sheet_valid"] is False
        assert got["balls"][3]["category"] is None
        # 标注照常保留
        assert got["balls"][3]["annotation"] == {"ball": 4, "team": "B", "player": "b1"}
        runs = c2.get(f"/matches/{m['id']}/runs").json()
        assert runs[-1]["status"] == "infeasible"


def test_pending_match_blocks_stale_reads_but_new_match_creation_skips_recovery(tmp_path):
    db = str(tmp_path / "pending.db")
    app1 = create_app(db)
    with TestClient(app1) as c1:
        old = make(c1)
        _store_of(c1).upsert_annotation(old["id"], ball=4, team="B", player="b2")

    app2 = create_app(db)
    with TestClient(app2) as c2:
        # 旧局还挂着待恢复时，录入新局无需等全库恢复
        new = make(c2, name="第二局")
        assert new["id"] != old["id"]
        assert _store_of(c2).recompute_state_of(old["id"]) == STATE_PENDING_RECOMPUTE
        assert _store_of(c2).recompute_state_of(new["id"]) == STATE_CLEAN
        # 旧局详情访问即触发恢复
        got = c2.get(f"/matches/{old['id']}").json()
        assert got["solve_version"] == 2


def test_annotation_api_on_pending_match_recovers_first(tmp_path):
    db = str(tmp_path / "pre.db")
    app1 = create_app(db)
    with TestClient(app1) as c1:
        m = make(c1)
        _store_of(c1).upsert_annotation(m["id"], ball=4, team="B", player="b2")

    with TestClient(create_app(db)) as c2:
        # 改标注前先恢复上一轮中断，再应用本次修改
        r = c2.post(
            f"/matches/{m['id']}/annotations",
            json={"ball": 4, "team": "B", "player": "b1"},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["result"]["status"] == "infeasible"
        assert body["balls"][3]["annotation"]["player"] == "b1"
        store = _store_of(c2)
        assert store.recompute_state_of(m["id"]) == STATE_CLEAN
        # 历史：创建 1 轮 + 中断恢复 1 轮 + 本次无解 1 轮
        assert len(store.solve_runs(m["id"])) == 3

        # 删除标注同样先确保已恢复，删除后重算回 ok
        r2 = c2.delete(f"/matches/{m['id']}/annotations/4")
        assert r2.status_code == 200
        assert r2.json()["result"]["status"] == "ok"
        assert len(store.solve_runs(m["id"])) == 4
        assert store.recompute_state_of(m["id"]) == STATE_CLEAN


def test_solve_endpoint_recovers_pending_match(tmp_path):
    db = str(tmp_path / "solve.db")
    app1 = create_app(db)
    with TestClient(app1) as c1:
        m = make(c1)
        _store_of(c1).upsert_annotation(m["id"], ball=4, team="B", player="b2")

    with TestClient(create_app(db)) as c2:
        r = c2.post(f"/matches/{m['id']}/solve")
        assert r.status_code == 200
        store = _store_of(c2)
        assert store.recompute_state_of(m["id"]) == STATE_CLEAN
        # 恢复提交一轮 + 强制重算再一轮
        assert len(store.solve_runs(m["id"])) == 3


# ---------------------------------------------------------- 存储层条件提交


def test_commit_recompute_is_conditional_and_idempotent(tmp_path):
    store = Store(str(tmp_path / "store.db"))
    store.init()
    mid = store.create_match(
        name="x",
        team_a_name="A",
        team_b_name="B",
        roster_a=RA,
        roster_b=RB,
        first_server="A",
        winners=list("AABBAABBAB"),
        final_a=6,
        final_b=4,
        annotations=[],
        result={"status": "ok", "min_changes": 1, "message": "old",
                "must_change": [], "may_change": [], "no_change": [],
                "example": [], "old_sheet_valid": True, "n_balls": 10,
                "score_a": 6, "score_b": 4, "first_server": "A",
                "changed_balls_count": 1},
    )
    store.upsert_annotation(mid, ball=1, team="A", player="a1")
    result = store.get_match(mid)["result"]

    ok = store.commit_recompute(
        mid, result, expected_state=STATE_PENDING_RECOMPUTE, conclusion_changed=True
    )
    assert ok is True
    runs_after_first = len(store.solve_runs(mid))
    # 状态已归零：同参数再提交必须作废，不能多记一轮
    again = store.commit_recompute(
        mid, result, expected_state=STATE_PENDING_RECOMPUTE, conclusion_changed=True
    )
    assert again is False
    assert len(store.solve_runs(mid)) == runs_after_first
    assert store.recompute_state_of(mid) == STATE_CLEAN


# ---------------------------------------------------------- 旧库迁移


OLD_SCHEMA = """
CREATE TABLE matches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    team_a_name TEXT NOT NULL,
    team_b_name TEXT NOT NULL,
    roster_a TEXT NOT NULL,
    roster_b TEXT NOT NULL,
    first_server TEXT NOT NULL CHECK (first_server IN ('A','B')),
    ball_count INTEGER NOT NULL CHECK (ball_count BETWEEN 1 AND 60),
    final_a INTEGER NOT NULL,
    final_b INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    result_json TEXT NOT NULL,
    solve_version INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE sheet_balls (
    match_id INTEGER NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
    ball_no INTEGER NOT NULL,
    winner TEXT NOT NULL CHECK (winner IN ('A','B')),
    PRIMARY KEY (match_id, ball_no)
);
CREATE TABLE annotations (
    match_id INTEGER NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
    ball_no INTEGER NOT NULL,
    team TEXT NOT NULL CHECK (team IN ('A','B')),
    player TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (match_id, ball_no)
);
CREATE TABLE solve_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id INTEGER NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
    solved_at TEXT NOT NULL,
    status TEXT NOT NULL,
    min_changes INTEGER,
    result_json TEXT NOT NULL
);
"""


def _build_old_db(path: str, rows: list[dict]) -> None:
    con = sqlite3.connect(path)
    try:
        con.executescript(OLD_SCHEMA)
        for row in rows:
            cur = con.execute(
                """
                INSERT INTO matches (
                    name, team_a_name, team_b_name, roster_a, roster_b,
                    first_server, ball_count, final_a, final_b,
                    created_at, updated_at, result_json, solve_version
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    row["name"], "红队", "蓝队",
                    json.dumps(RA), json.dumps(RB), "A",
                    len(row["winners"]), 6, 4,
                    "2026-12-01T00:00:00+00:00", "2026-12-01T00:00:00+00:00",
                    json.dumps(row["result"], ensure_ascii=False),
                    row["solve_version"],
                ),
            )
            mid = cur.lastrowid
            con.executemany(
                "INSERT INTO sheet_balls (match_id, ball_no, winner) VALUES (?,?,?)",
                [(mid, i + 1, w) for i, w in enumerate(row["winners"])],
            )
            for ann in row.get("annotations", []):
                con.execute(
                    "INSERT INTO annotations (match_id, ball_no, team, player, updated_at) "
                    "VALUES (?,?,?,?,?)",
                    (mid, ann["ball"], ann["team"], ann["player"],
                     "2026-12-01T00:00:00+00:00"),
                )
            con.execute(
                "INSERT INTO solve_runs (match_id, solved_at, status, min_changes, result_json) "
                "VALUES (?,?,?,?,?)",
                (mid, "2026-12-01T00:00:00+00:00", row["result"]["status"],
                 row["result"]["min_changes"], json.dumps(row["result"])),
            )
        con.commit()
    finally:
        con.close()


CORRECT_RESULT = {
    "status": "ok",
    "n_balls": 10,
    "score_a": 6,
    "score_b": 4,
    "first_server": "A",
    "min_changes": 1,
    "changed_balls_count": 1,
    "must_change": [],
    "may_change": [3, 4, 7, 8, 10],
    "no_change": [1, 2, 5, 6, 9],
    "example": [],
    "old_sheet_valid": True,
    "message": "旧库时代的正确结论",
}

WRONG_RESULT = dict(CORRECT_RESULT, min_changes=7, changed_balls_count=7,
                    message="旧库时代的错误结论")


def test_old_db_marks_pending_and_lazily_migrates_same_and_different(tmp_path):
    db = str(tmp_path / "old.db")
    _build_old_db(
        db,
        [
            # 局 1：库存结论与当前规则一致 → 只补历史，结果/版号不动
            {"name": "结论相同局", "winners": list("AABBAABBAB"),
             "result": CORRECT_RESULT, "solve_version": 3},
            # 局 2：库存结论有误 → 结果、版号、历史一起更新
            {"name": "结论有出入局", "winners": list("AABBAABBAB"),
             "result": WRONG_RESULT, "solve_version": 2},
        ],
    )

    store = Store(db)
    store.init()
    # 升级瞬间：加列、全部标记待迁移，但不抢跑核算；schema 版本号暂不推进
    assert store.pending_match_ids() == [1, 2]
    with sqlite3.connect(db) as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == 0
        assert con.execute(
            "SELECT recompute_state FROM matches ORDER BY id"
        ).fetchall() == [(STATE_PENDING_MIGRATION,), (STATE_PENDING_MIGRATION,)]

    with TestClient(create_app(db)) as c:
        # 只访问局 1：惰性、按局恢复，不碰局 2
        got1 = c.get("/matches/1").json()
        # 结论相同：result_json 原样保留（连旧文案都不改），仅补迁移历史
        assert got1["result"]["min_changes"] == 1
        assert got1["result"]["may_change"] == [3, 4, 7, 8, 10]
        assert got1["result"]["message"] == "旧库时代的正确结论"
        assert got1["solve_version"] == 3  # 版号不变
        runs1 = c.get("/matches/1/runs").json()
        assert len(runs1) == 2  # 仅补一轮迁移历史
        assert _store_of(c).recompute_state_of(2) == STATE_PENDING_MIGRATION
        with sqlite3.connect(db) as con:
            assert con.execute("PRAGMA user_version").fetchone()[0] == 0

        # 访问局 2：结论确有出入，结果/版号一起更新
        got2 = c.get("/matches/2").json()
        assert got2["result"]["min_changes"] == 1
        assert got2["result"]["message"] != "旧库时代的错误结论"
        assert got2["solve_version"] == 3  # 2 + 1
        assert len(c.get("/matches/2/runs").json()) == 2
        # 全部迁完才推进 schema 版本号
        with sqlite3.connect(db) as con:
            assert con.execute("PRAGMA user_version").fetchone()[0] == 1

        # 重复访问不再多记
        c.get("/matches/1")
        c.get("/matches/2")
        assert len(c.get("/matches/1/runs").json()) == 2
        assert len(c.get("/matches/2/runs").json()) == 2


def test_old_db_migration_recovers_infeasible_match_with_annotation(tmp_path):
    """旧库中无解局（带矛盾标注）：迁移核算仍无解，结论相同则只补历史。"""
    db = str(tmp_path / "old_inf.db")
    infeasible = dict(CORRECT_RESULT, status="infeasible", min_changes=None,
                      changed_balls_count=None, must_change=[], may_change=[],
                      no_change=[], example=[], old_sheet_valid=False,
                      message="无可行方案：旧库标注")
    _build_old_db(
        db,
        [
            {"name": "旧无解局", "winners": list("AABBAABBAB"),
             "result": infeasible, "solve_version": 3,
             "annotations": [{"ball": 4, "team": "B", "player": "b1"}]},
        ],
    )
    with TestClient(create_app(db)) as c:
        got = c.get("/matches/1").json()
        assert got["result"]["status"] == "infeasible"
        assert got["result"]["old_sheet_valid"] is False
        assert got["balls"][3]["annotation"] == {"ball": 4, "team": "B", "player": "b1"}
        assert got["solve_version"] == 3  # 结论一致，版号不动
        runs = c.get("/matches/1/runs").json()
        assert len(runs) == 2 and runs[-1]["status"] == "infeasible"


def test_old_db_migration_failure_keeps_pending_and_retries(tmp_path, monkeypatch):
    db = str(tmp_path / "old_fail.db")
    _build_old_db(
        db,
        [{"name": "待迁移局", "winners": list("AABBAABBAB"),
          "result": WRONG_RESULT, "solve_version": 2}],
    )
    app = create_app(db)
    with TestClient(app) as c:
        store = _store_of(c)
        assert store.recompute_state_of(1) == STATE_PENDING_MIGRATION

        def boom(_match):
            raise RuntimeError("迁移核算爆炸")

        monkeypatch.setattr(main_module, "_compute_result", boom)
        r = c.get("/matches/1")
        assert r.status_code == 500 and "恢复" in r.json()["detail"]
        assert store.recompute_state_of(1) == STATE_PENDING_MIGRATION  # 可重试

        monkeypatch.undo()
        got = c.get("/matches/1")
        assert got.status_code == 200
        assert store.recompute_state_of(1) == STATE_CLEAN
        assert got.json()["solve_version"] == 3


def test_re_restart_on_old_db_is_idempotent(tmp_path):
    db = str(tmp_path / "old_restart.db")
    _build_old_db(
        db,
        [{"name": "局", "winners": list("AABBAABBAB"),
          "result": WRONG_RESULT, "solve_version": 2}],
    )
    # 第一次启动并迁完
    with TestClient(create_app(db)) as c1:
        assert c1.get("/matches/1").json()["solve_version"] == 3
    # 再次启动：列已存在、无待迁移局，不应重复补历史
    with TestClient(create_app(db)) as c2:
        assert len(c2.get("/matches/1/runs").json()) == 2
        assert c2.get("/matches/1").json()["solve_version"] == 3
