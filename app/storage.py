"""SQLite 存储层：原记分表、录像标注与最近一次勘误结果。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Sequence

SCHEMA = """
CREATE TABLE IF NOT EXISTS matches (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    name           TEXT NOT NULL,
    team_a_name    TEXT NOT NULL,
    team_b_name    TEXT NOT NULL,
    roster_a       TEXT NOT NULL,           -- JSON 数组，轮转顺序
    roster_b       TEXT NOT NULL,
    first_server   TEXT NOT NULL CHECK (first_server IN ('A','B')),
    ball_count     INTEGER NOT NULL CHECK (ball_count BETWEEN 1 AND 60),
    final_a        INTEGER NOT NULL,
    final_b        INTEGER NOT NULL,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    result_json    TEXT NOT NULL,           -- 最近一次求解结果（含无解）
    solve_version  INTEGER NOT NULL DEFAULT 0,
    recompute_state INTEGER NOT NULL DEFAULT 0
        CHECK (recompute_state IN (0, 1, 2))
);

-- recompute_state 语义：
--   0 = 已同步：result_json 与当前已落库标注一致；
--   1 = 待重算：标注已先落库，但重算在结果入库前中断（重启后按已存标注补算）；
--   2 = 待迁移：旧库（升级前没有该列）的局，需按当前求解规则重新核算。

CREATE TABLE IF NOT EXISTS sheet_balls (
    match_id  INTEGER NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
    ball_no   INTEGER NOT NULL,
    winner    TEXT NOT NULL CHECK (winner IN ('A','B')),
    PRIMARY KEY (match_id, ball_no)
);

CREATE TABLE IF NOT EXISTS annotations (
    match_id   INTEGER NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
    ball_no    INTEGER NOT NULL,
    team       TEXT NOT NULL CHECK (team IN ('A','B')),
    player     TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (match_id, ball_no)
);

CREATE TABLE IF NOT EXISTS solve_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id    INTEGER NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
    solved_at   TEXT NOT NULL,
    status      TEXT NOT NULL,
    min_changes INTEGER,
    result_json TEXT NOT NULL
);
"""


# 重算状态：见 SCHEMA 中的说明
STATE_CLEAN = 0
STATE_PENDING_RECOMPUTE = 1
STATE_PENDING_MIGRATION = 2

SCHEMA_VERSION = 1

# 「结论」字段：旧库迁移时只比较这些求解结论，忽略 message 文案、example 呈现等表面差异
CONCLUSION_FIELDS = (
    "status",
    "min_changes",
    "changed_balls_count",
    "must_change",
    "may_change",
    "no_change",
    "old_sheet_valid",
    "n_balls",
    "score_a",
    "score_b",
    "first_server",
)


def same_conclusion(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """两份求解结果的核心结论是否一致（不比较文案与示例方案呈现）。"""
    return all(left.get(k) == right.get(k) for k in CONCLUSION_FIELDS)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)

    def init(self) -> None:
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.executescript(SCHEMA)
            self._migrate(conn)

    def _migrate(self, conn: sqlite3.Connection) -> None:
        """增量升级旧库：补列并把旧局标记为待迁移（state=2）。

        迁移本身可重入：旧局逐局惰性核算，全部处理完后才推进 user_version。
        """
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(matches)")}
        if "recompute_state" not in cols:
            # 旧库加列：默认 2（待迁移），新局建表时自带 DEFAULT 0
            conn.execute(
                "ALTER TABLE matches ADD COLUMN recompute_state INTEGER NOT NULL "
                f"DEFAULT {STATE_PENDING_MIGRATION} "
                "CHECK (recompute_state IN (0, 1, 2))"
            )
            conn.execute(
                "UPDATE matches SET recompute_state=?",
                (STATE_PENDING_MIGRATION,),
            )
        # 仍有局没核算完时，不推进 schema 版本号，下次启动继续
        pending = conn.execute(
            "SELECT COUNT(*) FROM matches WHERE recompute_state=?",
            (STATE_PENDING_MIGRATION,),
        ).fetchone()[0]
        if pending == 0:
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ---------------------------------------------------------------- create

    def create_match(
        self,
        *,
        name: str,
        team_a_name: str,
        team_b_name: str,
        roster_a: Sequence[str],
        roster_b: Sequence[str],
        first_server: str,
        winners: Sequence[str],
        final_a: int,
        final_b: int,
        annotations: Sequence[dict[str, Any]],
        result: dict[str, Any],
    ) -> int:
        stamp = now_iso()
        with self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO matches (
                    name, team_a_name, team_b_name, roster_a, roster_b,
                    first_server, ball_count, final_a, final_b,
                    created_at, updated_at, result_json, solve_version,
                    recompute_state
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,1,0)
                """,
                (
                    name,
                    team_a_name,
                    team_b_name,
                    json.dumps(list(roster_a), ensure_ascii=False),
                    json.dumps(list(roster_b), ensure_ascii=False),
                    first_server,
                    len(winners),
                    final_a,
                    final_b,
                    stamp,
                    stamp,
                    json.dumps(result, ensure_ascii=False),
                ),
            )
            match_id = int(cur.lastrowid)
            conn.executemany(
                "INSERT INTO sheet_balls (match_id, ball_no, winner) VALUES (?,?,?)",
                [(match_id, i + 1, w) for i, w in enumerate(winners)],
            )
            conn.executemany(
                """
                INSERT INTO annotations (match_id, ball_no, team, player, updated_at)
                VALUES (?,?,?,?,?)
                """,
                [
                    (match_id, a["ball"], a["team"], a["player"], stamp)
                    for a in annotations
                ],
            )
            conn.execute(
                """
                INSERT INTO solve_runs (match_id, solved_at, status, min_changes, result_json)
                VALUES (?,?,?,?,?)
                """,
                (
                    match_id,
                    stamp,
                    result["status"],
                    result["min_changes"],
                    json.dumps(result, ensure_ascii=False),
                ),
            )
        return match_id

    # ---------------------------------------------------------------- read

    def list_matches(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT id, name, team_a_name, team_b_name, first_server,
                       ball_count, final_a, final_b, created_at, updated_at,
                       result_json, recompute_state
                FROM matches ORDER BY id
                """
            ).fetchall()
        out = []
        for row in rows:
            result = json.loads(row["result_json"])
            out.append(
                {
                    "id": row["id"],
                    "name": row["name"],
                    "team_a_name": row["team_a_name"],
                    "team_b_name": row["team_b_name"],
                    "first_server": row["first_server"],
                    "ball_count": row["ball_count"],
                    "final_score": {"a": row["final_a"], "b": row["final_b"]},
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"],
                    "recompute_state": row["recompute_state"],
                    "result": result,
                }
            )
        return out

    def get_match(self, match_id: int) -> dict[str, Any] | None:
        with self._conn() as conn:
            match = conn.execute("SELECT * FROM matches WHERE id=?", (match_id,)).fetchone()
            if match is None:
                return None
            balls = conn.execute(
                "SELECT ball_no, winner FROM sheet_balls WHERE match_id=? ORDER BY ball_no",
                (match_id,),
            ).fetchall()
            anns = conn.execute(
                """
                SELECT ball_no, team, player FROM annotations
                WHERE match_id=? ORDER BY ball_no
                """,
                (match_id,),
            ).fetchall()
        return {
            "id": match["id"],
            "name": match["name"],
            "team_a_name": match["team_a_name"],
            "team_b_name": match["team_b_name"],
            "roster_a": json.loads(match["roster_a"]),
            "roster_b": json.loads(match["roster_b"]),
            "first_server": match["first_server"],
            "ball_count": match["ball_count"],
            "final_score": {"a": match["final_a"], "b": match["final_b"]},
            "winners": [b["winner"] for b in balls],
            "annotations": [
                {"ball": a["ball_no"], "team": a["team"], "player": a["player"]}
                for a in anns
            ],
            "created_at": match["created_at"],
            "updated_at": match["updated_at"],
            "solve_version": match["solve_version"],
            "recompute_state": match["recompute_state"],
            "result": json.loads(match["result_json"]),
        }

    # ----------------------------------------------------------- annotations

    def replace_annotations(
        self, match_id: int, annotations: Sequence[dict[str, Any]]
    ) -> None:
        """整包替换标注（备用入口）：同样同事务置「待重算」。"""
        stamp = now_iso()
        with self._conn() as conn:
            conn.execute("DELETE FROM annotations WHERE match_id=?", (match_id,))
            conn.executemany(
                """
                INSERT INTO annotations (match_id, ball_no, team, player, updated_at)
                VALUES (?,?,?,?,?)
                """,
                [(match_id, a["ball"], a["team"], a["player"], stamp) for a in annotations],
            )
            conn.execute(
                "UPDATE matches SET recompute_state=? WHERE id=?",
                (STATE_PENDING_RECOMPUTE, match_id),
            )

    def upsert_annotation(
        self, match_id: int, *, ball: int, team: str, player: str
    ) -> None:
        """补录/更正标注：标注落库的同一事务把局置为「待重算」。

        先落库、后重算：即使进程在重算结果入库前退出，重启后也能凭已存标注补算。
        """
        stamp = now_iso()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO annotations (match_id, ball_no, team, player, updated_at)
                VALUES (?,?,?,?,?)
                ON CONFLICT(match_id, ball_no)
                DO UPDATE SET team=excluded.team, player=excluded.player,
                              updated_at=excluded.updated_at
                """,
                (match_id, ball, team, player, stamp),
            )
            conn.execute(
                "UPDATE matches SET recompute_state=? WHERE id=?",
                (STATE_PENDING_RECOMPUTE, match_id),
            )

    def delete_annotation(self, match_id: int, ball: int) -> bool:
        with self._conn() as conn:
            cur = conn.execute(
                "DELETE FROM annotations WHERE match_id=? AND ball_no=?",
                (match_id, ball),
            )
            deleted = cur.rowcount > 0
            if deleted:
                # 同样先落库（删除即落库）再置待重算
                conn.execute(
                    "UPDATE matches SET recompute_state=? WHERE id=?",
                    (STATE_PENDING_RECOMPUTE, match_id),
                )
            return deleted

    def annotations(self, match_id: int) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT ball_no, team, player FROM annotations
                WHERE match_id=? ORDER BY ball_no
                """,
                (match_id,),
            ).fetchall()
        return [
            {"ball": r["ball_no"], "team": r["team"], "player": r["player"]}
            for r in rows
        ]

    # --------------------------------------------------------------- results

    def recompute_state_of(self, match_id: int) -> int | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT recompute_state FROM matches WHERE id=?", (match_id,)
            ).fetchone()
            return None if row is None else int(row["recompute_state"])

    def pending_match_ids(self) -> list[int]:
        """所有未完成重算/迁移的局（启动后按需惰性恢复，不阻塞新局录入）。"""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT id FROM matches WHERE recompute_state != ? ORDER BY id",
                (STATE_CLEAN,),
            ).fetchall()
        return [int(r["id"]) for r in rows]

    def commit_recompute(
        self,
        match_id: int,
        result: dict[str, Any],
        *,
        expected_state: int,
        conclusion_changed: bool,
    ) -> bool:
        """把一次重算结果与历史在**同一事务**中条件提交。

        仅当库中状态仍等于 ``expected_state``（1=中断补算 / 2=旧库迁移）时提交，
        因此再次中断、并发恢复或重复查询都不会多记一轮历史。

        旧库迁移且结论无出入时：只补本轮历史、状态归零，结果与版号保持不变；
        结论确有出入时：结果、版号与历史一起更新。
        """
        stamp = now_iso()
        payload = json.dumps(result, ensure_ascii=False)
        with self._conn() as conn:
            row = conn.execute(
                "SELECT recompute_state FROM matches WHERE id=?",
                (match_id,),
            ).fetchone()
            if row is None:
                return False
            if int(row["recompute_state"]) != expected_state:
                # 已被别的请求恢复：本轮结果作废，绝不重复写历史
                return False

            if expected_state == STATE_PENDING_MIGRATION and not conclusion_changed:
                # 结论相同：结果、版号、updated_at 全部保留，仅清迁移状态
                cur = conn.execute(
                    "UPDATE matches SET recompute_state=? "
                    "WHERE id=? AND recompute_state=?",
                    (STATE_CLEAN, match_id, expected_state),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE matches
                    SET result_json=?, updated_at=?,
                        solve_version=solve_version+1, recompute_state=?
                    WHERE id=? AND recompute_state=?
                    """,
                    (payload, stamp, STATE_CLEAN, match_id, expected_state),
                )
            if cur.rowcount == 0:
                # 并发下状态已被其他进程改掉：回滚本轮，不插历史
                return False

            # 只有抢到提交权才写本轮历史，与上面的更新同事务
            conn.execute(
                "INSERT INTO solve_runs (match_id, solved_at, status, min_changes, result_json) "
                "VALUES (?,?,?,?,?)",
                (match_id, stamp, result["status"], result["min_changes"], payload),
            )
            # 该库的迁移局已全部处理完时推进 schema 版本号
            left = conn.execute(
                "SELECT COUNT(*) FROM matches WHERE recompute_state=?",
                (STATE_PENDING_MIGRATION,),
            ).fetchone()[0]
            if left == 0:
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            return True

    def force_save_result(self, match_id: int, result: dict[str, Any]) -> None:
        """POST /solve 的强制重算：无条件更新结果/版号并追加一轮历史。"""
        stamp = now_iso()
        payload = json.dumps(result, ensure_ascii=False)
        with self._conn() as conn:
            cur = conn.execute(
                """
                UPDATE matches
                SET result_json=?, updated_at=?,
                    solve_version=solve_version+1, recompute_state=?
                WHERE id=?
                """,
                (payload, stamp, STATE_CLEAN, match_id),
            )
            if cur.rowcount == 0:
                return
            conn.execute(
                "INSERT INTO solve_runs (match_id, solved_at, status, min_changes, result_json) "
                "VALUES (?,?,?,?,?)",
                (
                    match_id,
                    stamp,
                    result["status"],
                    result["min_changes"],
                    payload,
                ),
            )
            left = conn.execute(
                "SELECT COUNT(*) FROM matches WHERE recompute_state=?",
                (STATE_PENDING_MIGRATION,),
            ).fetchone()[0]
            if left == 0:
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def solve_runs(self, match_id: int) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT id, solved_at, status, min_changes
                FROM solve_runs WHERE match_id=? ORDER BY id
                """,
                (match_id,),
            ).fetchall()
        return [dict(r) for r in rows]
