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
    solve_version  INTEGER NOT NULL DEFAULT 0
);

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


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)

    def init(self) -> None:
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.executescript(SCHEMA)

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
                    created_at, updated_at, result_json, solve_version
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,1)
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
                       result_json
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
            "result": json.loads(match["result_json"]),
        }

    # ----------------------------------------------------------- annotations

    def replace_annotations(
        self, match_id: int, annotations: Sequence[dict[str, Any]]
    ) -> None:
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

    def upsert_annotation(
        self, match_id: int, *, ball: int, team: str, player: str
    ) -> None:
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

    def delete_annotation(self, match_id: int, ball: int) -> bool:
        with self._conn() as conn:
            cur = conn.execute(
                "DELETE FROM annotations WHERE match_id=? AND ball_no=?",
                (match_id, ball),
            )
            return cur.rowcount > 0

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

    def save_result(self, match_id: int, result: dict[str, Any]) -> None:
        stamp = now_iso()
        with self._conn() as conn:
            conn.execute(
                """
                UPDATE matches
                SET result_json=?, updated_at=?, solve_version=solve_version+1
                WHERE id=?
                """,
                (json.dumps(result, ensure_ascii=False), stamp, match_id),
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
