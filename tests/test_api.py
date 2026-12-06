import pytest
from fastapi.testclient import TestClient

from app.main import create_app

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


def test_create_returns_categories(client):
    m = make(client)
    res = m["result"]
    assert res["status"] == "ok" and res["min_changes"] == 1
    assert res["must_change"] == []
    assert res["may_change"] == [3, 4, 7, 8, 10]
    assert res["no_change"] == [1, 2, 5, 6, 9]
    assert res["old_sheet_valid"] is True
    cats = {b["ball"]: b["category"] for b in m["balls"]}
    assert cats[3] == "may_change" and cats[1] == "no_change"
    # 示例方案满足终局比分
    assert sum(1 for b in m["balls"] if b["solver_winner"] == "A") == 6
    # 每球发球人应由示例方案逐球重放规则推出（与方案得分方一致）
    assert m["balls"][0]["server"] == "a1"
    server_team, rot_a, rot_b = "A", 0, 0
    for ball in m["balls"]:
        team_idx = 0 if server_team == "A" else 1
        rot = rot_a if team_idx == 0 else rot_b
        assert ball["server_team"] == server_team
        assert ball["server"] == (RA if team_idx == 0 else RB)[rot]
        winner = ball["solver_winner"]
        if winner != server_team:
            server_team = winner
            if winner == "A":
                rot_a = (rot_a + 1) % 6
            else:
                rot_b = (rot_b + 1) % 6


def test_annotation_roundtrip_and_resolve(client):
    m = make(client)
    body = {"ball": 4, "team": "B", "player": "b2"}
    r = client.post(f"/matches/{m['id']}/annotations", json=body)
    assert r.status_code == 200, r.text
    mm = r.json()
    assert mm["balls"][3]["annotation"] == body
    assert mm["solve_version"] == 2  # 录入时 1 次 + 本次重算

    # 更正标注后重算
    r2 = client.post(
        f"/matches/{m['id']}/annotations",
        json={"ball": 4, "team": "B", "player": "b1"},
    )
    assert r2.status_code == 200
    assert r2.json()["result"]["status"] == "infeasible"
    assert r2.json()["result"]["old_sheet_valid"] is False
    # 新标注保留
    assert r2.json()["balls"][3]["annotation"]["player"] == "b1"
    assert r2.json()["result"]["must_change"] == []


def test_annotation_validation(client):
    m = make(client)
    r = client.post(
        f"/matches/{m['id']}/annotations",
        json={"ball": 99, "team": "A", "player": "a1"},
    )
    assert r.status_code == 422 and "超出" in r.json()["detail"]
    r = client.post(
        f"/matches/{m['id']}/annotations",
        json={"ball": 1, "team": "A", "player": "z9"},
    )
    assert r.status_code == 422 and "不在" in r.json()["detail"]
    r = client.post(f"/matches/999/annotations", json={"ball": 1, "team": "A", "player": "a1"})
    assert r.status_code == 404


def test_infeasible_at_create_keeps_record(client):
    m = make(client, first_server="B", annotations=[{"ball": 1, "team": "A", "player": "a1"}])
    assert m["result"]["status"] == "infeasible"
    assert m["result"]["old_sheet_valid"] is False
    assert m["balls"][0]["category"] is None
    # 记录仍可取回
    again = client.get(f"/matches/{m['id']}").json()
    assert again["result"]["status"] == "infeasible"


def test_delete_annotation_recomputes(client):
    m = make(client, annotations=[{"ball": 4, "team": "B", "player": "b1"}])
    assert m["result"]["status"] == "infeasible"
    r = client.delete(f"/matches/{m['id']}/annotations/4")
    assert r.status_code == 200
    assert r.json()["result"]["status"] == "ok"
    assert r.json()["balls"][3]["annotation"] is None
    r = client.delete(f"/matches/{m['id']}/annotations/4")
    assert r.status_code == 404


def test_solve_runs_history(client):
    m = make(client)
    client.post(f"/matches/{m['id']}/annotations", json={"ball": 4, "team": "B", "player": "b2"})
    runs = client.get(f"/matches/{m['id']}/runs").json()
    assert len(runs) == 2
    assert runs[0]["status"] == "ok" and runs[1]["status"] == "ok"


def test_request_validation(client):
    r = client.post("/matches", json={**BASE, "sheet_winners": list("AABBAABBAB")[:3]})
    assert r.status_code == 422
    r = client.post("/matches", json={**BASE, "roster_a": ["a1"]})
    assert r.status_code == 422
    r = client.post("/matches", json={**BASE, "final_a": 7})
    assert r.status_code == 422


def test_list_matches(client):
    make(client)
    make(client, name="第二局")
    rows = client.get("/matches").json()
    assert len(rows) == 2
    assert rows[1]["name"] == "第二局"
    assert rows[0]["result"]["status"] == "ok"


def test_openapi_and_docs(client):
    schema = client.get("/openapi.json").json()
    assert schema["info"]["title"]
    for path in ("/matches", "/matches/{match_id}/annotations", "/matches/{match_id}/solve"):
        assert path in schema["paths"]
    assert client.get("/docs").status_code == 200
    assert client.get("/health").json() == {"status": "ok"}


def test_persistence_across_app_instances(tmp_path):
    db = str(tmp_path / "persist.db")
    app1 = create_app(db)
    with TestClient(app1) as c1:
        m = make(c1)
    app2 = create_app(db)
    with TestClient(app2) as c2:
        again = c2.get(f"/matches/{m['id']}").json()
        assert again["result"]["min_changes"] == 1
        assert again["solve_version"] == 1
