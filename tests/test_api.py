"""关键场景的端到端测试：覆录找回、转录退回、更正退回、择优规则、16 条上限。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("TAPE_DB", str(tmp_path / "test.db"))
    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


def new_tape(client: TestClient, name: str = "四轨母带") -> int:
    resp = client.post("/tapes", json={"name": name})
    assert resp.status_code == 201, resp.text
    return resp.json()["tape_id"]


def add_op(client: TestClient, tape_id: int, op: dict) -> dict:
    resp = client.post(f"/tapes/{tape_id}/operations", json=op)
    assert resp.status_code == 201, resp.text
    return resp.json()


def recover(
    client: TestClient, tape_id: int, rec_id: str, start: int, end: int
) -> dict:
    resp = client.get(
        f"/tapes/{tape_id}/recordings/{rec_id}/recovery",
        params={"start": start, "end": end},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def build_overwrite_scenario(client: TestClient) -> int:
    """README 演示场景：原声录入后被覆录，备份轨也被部分擦除。"""
    tape_id = new_tape(client)
    add_op(client, tape_id, {
        "type": "record", "recording_id": "R-ORIG",
        "track": 1, "start": 0, "end": 1000,
    })
    add_op(client, tape_id, {
        "type": "transcribe", "source_track": 1, "target_track": 2,
        "source_start": 0, "source_end": 1000, "target_start": 2000,
    })
    add_op(client, tape_id, {"type": "erase", "track": 2, "start": 2200, "end": 2300})
    add_op(client, tape_id, {
        "type": "record", "recording_id": "R-OVER",
        "track": 1, "start": 300, "end": 600,
    })
    add_op(client, tape_id, {"type": "erase", "track": 2, "start": 2500, "end": 2600})
    return tape_id


def test_recover_after_overwrite_with_gap(client):
    tape_id = build_overwrite_scenario(client)
    result = recover(client, tape_id, "R-ORIG", 0, 1000)
    assert result["segments"] == [
        # 1、2 轨都有，选轨号最小的 1 轨
        {"rec_start": 0, "rec_end": 300, "status": "ok",
         "track": 1, "tape_start": 0, "tape_end": 300},
        # 1 轨 [300,600) 已被 R-OVER 覆录，只能去 2 轨备份找
        {"rec_start": 300, "rec_end": 500, "status": "ok",
         "track": 2, "tape_start": 2300, "tape_end": 2500},
        # 1 轨被覆录、2 轨被擦除，两头都没了 → 缺口
        {"rec_start": 500, "rec_end": 600, "status": "gap"},
        {"rec_start": 600, "rec_end": 1000, "status": "ok",
         "track": 1, "tape_start": 600, "tape_end": 1000},
    ]
    assert result["recovered_samples"] == 900
    assert result["missing_samples"] == 100


def test_recover_subrange_within_recording(client):
    tape_id = build_overwrite_scenario(client)
    result = recover(client, tape_id, "R-ORIG", 250, 700)
    assert result["segments"] == [
        {"rec_start": 250, "rec_end": 300, "status": "ok",
         "track": 1, "tape_start": 250, "tape_end": 300},
        {"rec_start": 300, "rec_end": 500, "status": "ok",
         "track": 2, "tape_start": 2300, "tape_end": 2500},
        {"rec_start": 500, "rec_end": 600, "status": "gap"},
        {"rec_start": 600, "rec_end": 700, "status": "ok",
         "track": 1, "tape_start": 600, "tape_end": 700},
    ]


def test_transcribe_rejected_when_source_has_gap(client):
    tape_id = new_tape(client)
    add_op(client, tape_id, {
        "type": "record", "recording_id": "A", "track": 1, "start": 0, "end": 100,
    })
    add_op(client, tape_id, {"type": "erase", "track": 1, "start": 40, "end": 60})
    resp = client.post(f"/tapes/{tape_id}/operations", json={
        "type": "transcribe", "source_track": 1, "target_track": 2,
        "source_start": 0, "source_end": 100, "target_start": 500,
    })
    assert resp.status_code == 409
    assert "空段" in resp.json()["detail"]
    # 整次退回：操作单仍是 2 条，目标轨没有写入任何内容
    tape = client.get(f"/tapes/{tape_id}").json()
    assert tape["operations_used"] == 2
    assert tape["tracks"][1]["segments"] == []


def test_transcribe_spanning_multiple_recordings(client):
    tape_id = new_tape(client)
    add_op(client, tape_id, {
        "type": "record", "recording_id": "X", "track": 1, "start": 0, "end": 100,
    })
    add_op(client, tape_id, {
        "type": "record", "recording_id": "Y", "track": 1, "start": 100, "end": 250,
    })
    # 源区间跨两段录音，转录按当时内容逐段保留溯源
    add_op(client, tape_id, {
        "type": "transcribe", "source_track": 1, "target_track": 4,
        "source_start": 0, "source_end": 250, "target_start": 5000,
    })
    add_op(client, tape_id, {"type": "erase", "track": 1, "start": 0, "end": 250})
    assert recover(client, tape_id, "X", 0, 100)["segments"] == [
        {"rec_start": 0, "rec_end": 100, "status": "ok",
         "track": 4, "tape_start": 5000, "tape_end": 5100},
    ]
    assert recover(client, tape_id, "Y", 0, 150)["segments"] == [
        {"rec_start": 0, "rec_end": 150, "status": "ok",
         "track": 4, "tape_start": 5100, "tape_end": 5250},
    ]


def test_tie_break_smallest_track_then_earliest_position(client):
    tape_id = new_tape(client)
    add_op(client, tape_id, {
        "type": "record", "recording_id": "A", "track": 3, "start": 0, "end": 100,
    })
    add_op(client, tape_id, {
        "type": "transcribe", "source_track": 3, "target_track": 2,
        "source_start": 0, "source_end": 100, "target_start": 900,
    })
    add_op(client, tape_id, {
        "type": "transcribe", "source_track": 3, "target_track": 1,
        "source_start": 0, "source_end": 100, "target_start": 500,
    })
    add_op(client, tape_id, {"type": "erase", "track": 3, "start": 0, "end": 100})
    # 1、2 轨都有完整副本 → 选轨号最小的 1 轨
    assert recover(client, tape_id, "A", 0, 100)["segments"] == [
        {"rec_start": 0, "rec_end": 100, "status": "ok",
         "track": 1, "tape_start": 500, "tape_end": 600},
    ]
    # 同轨多份 → 取带位最早的
    add_op(client, tape_id, {
        "type": "record", "recording_id": "B", "track": 2, "start": 2000, "end": 2050,
    })
    add_op(client, tape_id, {
        "type": "transcribe", "source_track": 2, "target_track": 2,
        "source_start": 2000, "source_end": 2050, "target_start": 3000,
    })
    add_op(client, tape_id, {
        "type": "transcribe", "source_track": 2, "target_track": 2,
        "source_start": 2000, "source_end": 2050, "target_start": 1500,
    })
    add_op(client, tape_id, {"type": "erase", "track": 2, "start": 2000, "end": 2050})
    assert recover(client, tape_id, "B", 0, 50)["segments"] == [
        {"rec_start": 0, "rec_end": 50, "status": "ok",
         "track": 2, "tape_start": 1500, "tape_end": 1550},
    ]


def test_correction_rejected_and_original_list_preserved(client):
    tape_id = build_overwrite_scenario(client)
    before = recover(client, tape_id, "R-ORIG", 0, 1000)
    # 把第 1 条（原声录入）更正为 [0,500)：第 2 条转录的源区间 [0,1000)
    # 会在 [500,1000) 读到空段 → 更正整次退回
    resp = client.put(f"/tapes/{tape_id}/operations/1", json={
        "type": "record", "recording_id": "R-ORIG",
        "track": 1, "start": 0, "end": 500,
    })
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert detail["message"] == "更正被退回，继续用原操作单查找"
    assert "空段" in detail["reason"]
    # 操作单与找回结果都保持原样
    tape = client.get(f"/tapes/{tape_id}").json()
    assert tape["operations_used"] == 5
    assert tape["operations"][0]["end"] == 1000
    assert recover(client, tape_id, "R-ORIG", 0, 1000) == before


def test_correction_applied_and_recomputed(client):
    tape_id = build_overwrite_scenario(client)
    # 把第 5 条擦除从 [2500,2600) 更正为 [2500,2550)：重算后缺口变小
    resp = client.put(f"/tapes/{tape_id}/operations/5", json={
        "type": "erase", "track": 2, "start": 2500, "end": 2550,
    })
    assert resp.status_code == 200, resp.text
    result = recover(client, tape_id, "R-ORIG", 0, 1000)
    assert result["segments"] == [
        {"rec_start": 0, "rec_end": 300, "status": "ok",
         "track": 1, "tape_start": 0, "tape_end": 300},
        {"rec_start": 300, "rec_end": 500, "status": "ok",
         "track": 2, "tape_start": 2300, "tape_end": 2500},
        {"rec_start": 500, "rec_end": 550, "status": "gap"},
        {"rec_start": 550, "rec_end": 600, "status": "ok",
         "track": 2, "tape_start": 2550, "tape_end": 2600},
        {"rec_start": 600, "rec_end": 1000, "status": "ok",
         "track": 1, "tape_start": 600, "tape_end": 1000},
    ]


def test_max_16_operations_per_tape(client):
    tape_id = new_tape(client)
    for i in range(16):
        add_op(client, tape_id, {
            "type": "erase", "track": 1, "start": i * 10, "end": i * 10 + 5,
        })
    resp = client.post(f"/tapes/{tape_id}/operations", json={
        "type": "erase", "track": 1, "start": 500, "end": 510,
    })
    assert resp.status_code == 409
    assert "16" in resp.json()["detail"]
    # 更正不占新名额，第 16 条仍可更正
    resp = client.put(f"/tapes/{tape_id}/operations/16", json={
        "type": "erase", "track": 2, "start": 0, "end": 5,
    })
    assert resp.status_code == 200, resp.text


def test_duplicate_recording_id_rejected(client):
    tape_id = new_tape(client)
    add_op(client, tape_id, {
        "type": "record", "recording_id": "DUP", "track": 1, "start": 0, "end": 10,
    })
    resp = client.post(f"/tapes/{tape_id}/operations", json={
        "type": "record", "recording_id": "DUP", "track": 2, "start": 0, "end": 10,
    })
    assert resp.status_code == 409
    # 更正成重复编号同样被退回
    add_op(client, tape_id, {
        "type": "record", "recording_id": "OK", "track": 2, "start": 0, "end": 10,
    })
    resp = client.put(f"/tapes/{tape_id}/operations/2", json={
        "type": "record", "recording_id": "DUP", "track": 2, "start": 0, "end": 10,
    })
    assert resp.status_code == 409


def test_recovery_errors(client):
    tape_id = build_overwrite_scenario(client)
    resp = client.get(
        f"/tapes/{tape_id}/recordings/NOPE/recovery",
        params={"start": 0, "end": 10},
    )
    assert resp.status_code == 404
    resp = client.get(
        f"/tapes/{tape_id}/recordings/R-ORIG/recovery",
        params={"start": 0, "end": 1001},
    )
    assert resp.status_code == 422
    resp = client.get(
        f"/tapes/{tape_id}/recordings/R-ORIG/recovery",
        params={"start": 500, "end": 500},
    )
    assert resp.status_code == 422
    resp = client.get("/tapes/999/recordings/R-ORIG/recovery",
                      params={"start": 0, "end": 10})
    assert resp.status_code == 404


def test_validation_of_intervals_and_tracks(client):
    tape_id = new_tape(client)
    bad_ops = [
        {"type": "record", "recording_id": "V", "track": 5, "start": 0, "end": 10},
        {"type": "record", "recording_id": "V", "track": 1, "start": 10, "end": 10},
        {"type": "erase", "track": 1, "start": -1, "end": 10},
        {"type": "transcribe", "source_track": 1, "target_track": 2,
         "source_start": 0, "source_end": 0, "target_start": 0},
        {"type": "transcribe", "source_track": 1, "target_track": 2,
         "source_start": 0, "source_end": 10, "target_start": -5},
    ]
    for op in bad_ops:
        resp = client.post(f"/tapes/{tape_id}/operations", json=op)
        assert resp.status_code == 422, op
    assert client.get(f"/tapes/{tape_id}").json()["operations_used"] == 0
