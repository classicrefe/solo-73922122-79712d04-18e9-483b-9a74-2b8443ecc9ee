"""四轨母带找回 API。

背景：四轨母带上的原声被后来的录音盖掉了，档案员需要知道
每一段原声现在还能去哪条轨、哪个带位复听。

- 操作按先后录入：新录音 record / 擦除 erase / 等长转录 transcribe。
- 带位一律为左闭右开的整数样点区间 [start, end)。
- 转录按当时的源轨内容等长写入目标轨；源区间有空段则整次退回。
- 找回：按录音号与录音内区间，逐段给出当前可取的轨号与带位，
  找不回的标为缺口；同一样点有多份时先选轨号最小的，同轨取带位最早的。
- 更正旧操作后按原顺序重算；若有转录因此读到空段，退回更正，
  继续用原操作单查找。
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import RedirectResponse

from . import store
from .schemas import Op, TapeCreate
from .tape import MAX_OPS, TRACK_COUNT, OpError, recover_segments, replay


@asynccontextmanager
async def lifespan(_: FastAPI):
    store.init_db()
    yield


app = FastAPI(
    title="四轨母带找回 API",
    description=(
        "按操作单（新录音 / 擦除 / 等长转录，每盘最多 16 条）重算四轨带面，"
        "支持覆录后的原声找回与旧操作更正（更正导致转录读到空段则退回）。"
    ),
    version="1.0.0",
    lifespan=lifespan,
)


def _load_ops(tape_id: int) -> list[dict]:
    if not store.tape_exists(tape_id):
        raise HTTPException(status_code=404, detail=f"磁带 {tape_id} 不存在")
    return store.get_ops(tape_id)


def _tape_view(tape_id: int) -> dict:
    tape = store.get_tape(tape_id)
    if tape is None:
        raise HTTPException(status_code=404, detail=f"磁带 {tape_id} 不存在")
    ops = store.get_ops(tape_id)
    state = replay(ops)
    return {
        **tape,
        "track_count": TRACK_COUNT,
        "operations_used": len(ops),
        "operations_max": MAX_OPS,
        "operations": [{"seq": i, **op} for i, op in enumerate(ops, start=1)],
        "recordings": list(state.recordings.values()),
        "tracks": [
            {
                "track": track_no,
                "segments": [
                    {
                        "start": p.start,
                        "end": p.end,
                        "recording_id": p.rec_id,
                        "rec_offset": p.rec_offset,
                    }
                    for p in tmap.pieces
                ],
            }
            for track_no, tmap in enumerate(state.tracks, start=1)
        ],
    }


@app.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    return RedirectResponse(url="/docs")


@app.post("/tapes", status_code=201, summary="建一盘四轨磁带")
def create_tape(body: TapeCreate = TapeCreate()) -> dict:
    tape_id = store.create_tape(body.name)
    return {"tape_id": tape_id, "name": body.name, "track_count": TRACK_COUNT}


@app.get("/tapes", summary="列出所有磁带")
def list_tapes() -> list[dict]:
    return store.list_tapes()


@app.get("/tapes/{tape_id}", summary="查看磁带：操作单、录音清单与当前各轨内容")
def get_tape(tape_id: int) -> dict:
    return _tape_view(tape_id)


@app.post("/tapes/{tape_id}/operations", status_code=201, summary="按先后录入一条操作")
def append_operation(tape_id: int, op: Op) -> dict:
    """录入新录音 / 擦除 / 等长转录。每盘最多 16 条。

    转录时若源区间有空段，整次退回（409），操作单不变。
    """
    ops = _load_ops(tape_id)
    if len(ops) >= MAX_OPS:
        raise HTTPException(
            status_code=409, detail=f"每盘最多保存 {MAX_OPS} 条操作，已达上限"
        )
    body = op.model_dump()
    try:
        replay(ops + [body])
    except OpError as exc:
        raise HTTPException(status_code=409, detail=f"操作被退回：{exc}") from exc
    seq = store.append_op(tape_id, body)
    return {
        "tape_id": tape_id,
        "seq": seq,
        "operations_used": seq,
        "operations_max": MAX_OPS,
        "operation": body,
    }


@app.put("/tapes/{tape_id}/operations/{seq}", summary="更正旧操作并按原顺序重算")
def correct_operation(tape_id: int, seq: int, op: Op) -> dict:
    """用新内容替换第 seq 条操作，然后按原顺序整体重算。

    若重算时有转录因此读到空段（或其他操作非法），退回本次更正（409），
    操作单保持原样，后续查找仍用原操作单。
    """
    ops = _load_ops(tape_id)
    if not 1 <= seq <= len(ops):
        raise HTTPException(
            status_code=404, detail=f"磁带 {tape_id} 没有第 {seq} 条操作"
        )
    new_ops = ops[: seq - 1] + [op.model_dump()] + ops[seq:]
    try:
        replay(new_ops)
    except OpError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "更正被退回，继续用原操作单查找",
                "reason": str(exc),
            },
        ) from exc
    store.replace_op(tape_id, seq, op.model_dump())
    return {
        "tape_id": tape_id,
        "seq": seq,
        "message": "更正已生效，已按原顺序重算",
        "operation": op.model_dump(),
    }


@app.get(
    "/tapes/{tape_id}/recordings/{recording_id}/recovery",
    summary="找回：逐段列出原声当前可取的轨号与带位",
)
def recover_recording(
    tape_id: int,
    recording_id: str,
    start: int = Query(ge=0, description="录音内起点（含）"),
    end: int = Query(ge=1, description="录音内终点（不含）"),
) -> dict:
    """按录音号和录音内区间 [start, end) 查找原声。

    顺着原声逐段列出原区间、当前可取的轨号和带位；找不回的标出缺口。
    同一样点有多份时先选轨号最小的，同轨取带位最早的。
    """
    ops = _load_ops(tape_id)
    state = replay(ops)
    try:
        segments = recover_segments(state, recording_id, start, end)
    except KeyError:
        raise HTTPException(
            status_code=404, detail=f"录音 {recording_id!r} 不存在"
        ) from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    recovered = sum(
        s["rec_end"] - s["rec_start"] for s in segments if s["status"] == "ok"
    )
    return {
        "tape_id": tape_id,
        "recording_id": recording_id,
        "range": {"start": start, "end": end},
        "recovered_samples": recovered,
        "missing_samples": (end - start) - recovered,
        "segments": segments,
    }
