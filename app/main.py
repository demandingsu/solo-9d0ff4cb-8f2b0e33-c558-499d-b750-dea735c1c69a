"""FastAPI 应用：单局排球记分勘误。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal, Sequence

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, model_validator

from .model import Annotation, InputError, Lineup, solve, MAX_BALLS
from .storage import Store

DEFAULT_DB = os.getenv("VOLLEY_DB", str(Path(__file__).resolve().parent.parent / "data" / "volley.db"))


# --------------------------------------------------------------------------
# 请求 / 响应模型
# ------------------------------------------------------------------


class AnnotationIn(BaseModel):
    ball: int = Field(..., ge=1, description="球号（1 起）")
    team: Literal["A", "B"] = Field(..., description="录像中认出的发球方")
    player: str = Field(..., min_length=1, description="录像中认出的发球人，须在该队名单内")


class CreateMatchIn(BaseModel):
    name: str = Field(default="训练赛单局", min_length=1, max_length=80)
    team_a_name: str = Field(default="A 队", min_length=1, max_length=40)
    team_b_name: str = Field(default="B 队", min_length=1, max_length=40)
    roster_a: list[str] = Field(..., description="A 队 6 人轮转名单，按轮转顺序")
    roster_b: list[str] = Field(..., description="B 队 6 人轮转名单，按轮转顺序")
    first_server: Literal["A", "B"] = Field(..., description="首发队")
    final_a: int = Field(..., ge=0, description="A 队终局得分")
    final_b: int = Field(..., ge=0, description="B 队终局得分")
    sheet_winners: list[Literal["A", "B"]] = Field(
        ..., min_length=1, max_length=MAX_BALLS, description="记分表逐球得分方，第 i 项为球 i"
    )
    annotations: list[AnnotationIn] = Field(default_factory=list, description="录像标注（可部分）")

    @model_validator(mode="after")
    def _score_matches_balls(self) -> "CreateMatchIn":
        if self.final_a + self.final_b != len(self.sheet_winners):
            raise ValueError(
                f"终局比分之和 {self.final_a}+{self.final_b} 必须等于球数 {len(self.sheet_winners)}"
            )
        return self


class BallView(BaseModel):
    ball: int
    sheet_winner: Literal["A", "B"]
    category: Literal["must_change", "may_change", "no_change"] | None = Field(
        default=None, description="无解时为 null"
    )
    solver_winner: Literal["A", "B"] | None = None
    changed: bool | None = None
    server_team: Literal["A", "B"] | None = None
    server: str | None = None
    server_rotation: int | None = None
    annotation: AnnotationIn | None = None


class ResultView(BaseModel):
    status: Literal["ok", "infeasible"]
    min_changes: int | None
    message: str
    must_change: list[int]
    may_change: list[int]
    no_change: list[int]
    old_sheet_valid: bool


class MatchView(BaseModel):
    id: int
    name: str
    team_a_name: str
    team_b_name: str
    roster_a: list[str]
    roster_b: list[str]
    first_server: Literal["A", "B"]
    final_score: dict[str, int]
    ball_count: int
    created_at: str
    updated_at: str
    solve_version: int
    result: ResultView
    balls: list[BallView]


def _lineup(body: CreateMatchIn) -> Lineup:
    try:
        return Lineup.build(body.roster_a, body.roster_b, body.first_server)
    except InputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _annotations(body: CreateMatchIn) -> list[Annotation]:
    return [Annotation(a.ball, a.team, a.player) for a in body.annotations]


def _run_solve(lineup: Lineup, final_a: int, final_b: int, winners: Sequence[str], anns: Sequence[Annotation]) -> dict:
    try:
        result = solve(lineup, final_a, final_b, winners, anns)
    except InputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return result.to_dict()


def _build_view(match: dict) -> MatchView:
    result = match["result"]
    example = {s["ball"]: s for s in result.get("example") or []}
    ann_by_ball = {a["ball"]: a for a in match["annotations"]}
    must = set(result["must_change"])
    may = set(result["may_change"])

    balls: list[BallView] = []
    for i, winner in enumerate(match["winners"], start=1):
        if result["status"] != "ok":
            category = None
        elif i in must:
            category = "must_change"
        elif i in may:
            category = "may_change"
        else:
            category = "no_change"
        ex = example.get(i)
        balls.append(
            BallView(
                ball=i,
                sheet_winner=winner,
                category=category,
                solver_winner=(ex or {}).get("solver_winner"),
                changed=(ex or {}).get("changed"),
                server_team=(ex or {}).get("server_team"),
                server=(ex or {}).get("server"),
                server_rotation=(ex or {}).get("server_rotation"),
                annotation=ann_by_ball.get(i),
            )
        )

    return MatchView(
        id=match["id"],
        name=match["name"],
        team_a_name=match["team_a_name"],
        team_b_name=match["team_b_name"],
        roster_a=match["roster_a"],
        roster_b=match["roster_b"],
        first_server=match["first_server"],
        final_score=match["final_score"],
        ball_count=match["ball_count"],
        created_at=match["created_at"],
        updated_at=match["updated_at"],
        solve_version=match["solve_version"],
        result=ResultView(
            status=result["status"],
            min_changes=result["min_changes"],
            message=result["message"],
            must_change=result["must_change"],
            may_change=result["may_change"],
            no_change=result["no_change"],
            old_sheet_valid=result["old_sheet_valid"],
        ),
        balls=balls,
    )


def _resolved_annotations(store: Store, match_id: int) -> tuple[Lineup, list[Annotation]]:
    match = store.get_match(match_id)
    if match is None:
        raise HTTPException(status_code=404, detail="比赛不存在")
    try:
        lineup = Lineup.build(match["roster_a"], match["roster_b"], match["first_server"])
        anns = [Annotation(a["ball"], a["team"], a["player"]) for a in match["annotations"]]
    except InputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return lineup, anns


def _resolve_and_save(store: Store, match_id: int) -> MatchView:
    match = store.get_match(match_id)
    if match is None:
        raise HTTPException(status_code=404, detail="比赛不存在")
    lineup, anns = _resolved_annotations(store, match_id)
    result = _run_solve(
        lineup, match["final_score"]["a"], match["final_score"]["b"], match["winners"], anns
    )
    store.save_result(match_id, result)
    updated = store.get_match(match_id)
    assert updated is not None
    return _build_view(updated)


def _validate_annotation_payload(
    lineup: Lineup, ball: int, team: str, player: str, n_balls: int
) -> None:
    if not (1 <= ball <= n_balls):
        raise HTTPException(status_code=422, detail=f"球号 {ball} 超出 1..{n_balls}")
    roster = lineup.roster_a if team == "A" else lineup.roster_b
    if player not in roster:
        raise HTTPException(
            status_code=422, detail=f"球员 {player!r} 不在 {team} 队轮转名单中"
        )


def create_app(db_path: str | None = None) -> FastAPI:
    store = Store(db_path or DEFAULT_DB)
    store.init()

    app = FastAPI(
        title="排球训练赛单局记分勘误",
        description=(
            "录入两队各 6 人的轮转名单、首发队、终局比分、最多 60 球的记分胜队，"
            "以及录像中认出的部分发球人。服务求出所有**改动球数最少**的可行方案，"
            "把每个球划分为**必改 / 可能要改 / 无需改**三类，供助教回看。\n\n"
            "补录或更正录像标注后自动重算；找不到可行方案时保留新标注，"
            "返回 `infeasible` 并标记 `old_sheet_valid=false`（原记分表失效）。\n\n"
            "规则：接发队得分 → 该队轮转一位、得分者发球；发球队得分 → 原人继续发球。"
        ),
        version="1.0.0",
    )
    app.state.store = store

    @app.get("/health", tags=["运维"], summary="健康检查")
    def health() -> dict:
        return {"status": "ok"}

    @app.post(
        "/matches",
        response_model=MatchView,
        status_code=201,
        tags=["比赛"],
        summary="录入记分表并首次勘误",
    )
    def create_match(body: CreateMatchIn) -> MatchView:
        lineup = _lineup(body)
        anns = _annotations(body)
        result = _run_solve(
            lineup, body.final_a, body.final_b, body.sheet_winners, anns
        )
        match_id = store.create_match(
            name=body.name,
            team_a_name=body.team_a_name,
            team_b_name=body.team_b_name,
            roster_a=lineup.roster_a,
            roster_b=lineup.roster_b,
            first_server=lineup.first_server,
            winners=[w for w in body.sheet_winners],
            final_a=body.final_a,
            final_b=body.final_b,
            annotations=[a.model_dump() for a in body.annotations],
            result=result,
        )
        match = store.get_match(match_id)
        assert match is not None
        return _build_view(match)

    @app.get(
        "/matches",
        response_model=list[MatchView],
        tags=["比赛"],
        summary="列出全部比赛及最近一次勘误结果",
    )
    def list_matches() -> list[MatchView]:
        matches = store.list_matches()
        return [
            _build_view(store.get_match(m["id"]))  # type: ignore[arg-type]
            for m in matches
        ]

    @app.get(
        "/matches/{match_id}",
        response_model=MatchView,
        tags=["比赛"],
        summary="查看比赛与逐球分类",
    )
    def get_match(match_id: int) -> MatchView:
        match = store.get_match(match_id)
        if match is None:
            raise HTTPException(status_code=404, detail="比赛不存在")
        return _build_view(match)

    @app.post(
        "/matches/{match_id}/annotations",
        response_model=MatchView,
        tags=["标注"],
        summary="补录或更正一条录像标注并重算",
    )
    def upsert_annotation(match_id: int, body: AnnotationIn) -> MatchView:
        match = store.get_match(match_id)
        if match is None:
            raise HTTPException(status_code=404, detail="比赛不存在")
        lineup, _ = _resolved_annotations(store, match_id)
        _validate_annotation_payload(
            lineup, body.ball, body.team, body.player, match["ball_count"]
        )
        store.upsert_annotation(
            match_id, ball=body.ball, team=body.team, player=body.player
        )
        # 先落库再重算：即使新标注导致无解，标注也会保留
        return _resolve_and_save(store, match_id)

    @app.delete(
        "/matches/{match_id}/annotations/{ball}",
        response_model=MatchView,
        tags=["标注"],
        summary="删除一条录像标注并重算",
    )
    def delete_annotation(match_id: int, ball: int) -> MatchView:
        match = store.get_match(match_id)
        if match is None:
            raise HTTPException(status_code=404, detail="比赛不存在")
        if not store.delete_annotation(match_id, ball):
            raise HTTPException(status_code=404, detail=f"球 {ball} 没有标注")
        return _resolve_and_save(store, match_id)

    @app.post(
        "/matches/{match_id}/solve",
        response_model=MatchView,
        tags=["比赛"],
        summary="按当前落库数据强制重算",
    )
    def re_solve(match_id: int) -> MatchView:
        return _resolve_and_save(store, match_id)

    @app.get(
        "/matches/{match_id}/runs",
        tags=["比赛"],
        summary="勘误历史（每次重算的摘要）",
    )
    def runs(match_id: int) -> list[dict]:
        if store.get_match(match_id) is None:
            raise HTTPException(status_code=404, detail="比赛不存在")
        return store.solve_runs(match_id)

    @app.get("/", include_in_schema=False)
    def root() -> FileResponse:
        return FileResponse(Path(__file__).resolve().parent / "static" / "index.html")

    return app


app = create_app()
