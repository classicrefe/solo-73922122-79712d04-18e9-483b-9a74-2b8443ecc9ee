"""四轨磁带的区间状态机。

所有计算都以区间为单位（左闭右开的整数样点区间），不逐样点展开。
每轨维护一组互不重叠的 Piece，每个 Piece 记录这段带面上的音频
来自哪盘录音（rec_id）以及录音内的偏移（rec_offset），即溯源信息。
"""
from __future__ import annotations

from dataclasses import dataclass

TRACK_COUNT = 4          # 四轨母带
MAX_OPS = 16             # 每盘最多保存的操作条数


class OpError(Exception):
    """操作无法应用到当前带面状态时抛出（如转录读到空段、录音号重复）。"""


@dataclass(frozen=True)
class Piece:
    """带面上的一段连续音频。

    start/end: 带位区间 [start, end)。
    rec_id:    该音频所属的录音编号。
    rec_offset: 带位 start 处的样点对应录音内的第 rec_offset 个样点。
    """

    start: int
    end: int
    rec_id: str
    rec_offset: int

    @property
    def length(self) -> int:
        return self.end - self.start


class TrackMap:
    """单轨的区间映射：按 start 升序、互不重叠的 Piece 列表。"""

    __slots__ = ("pieces",)

    def __init__(self) -> None:
        self.pieces: list[Piece] = []

    def _normalize(self) -> None:
        """排序并合并相邻且同源同偏移连续的片段。"""
        self.pieces.sort(key=lambda p: p.start)
        merged: list[Piece] = []
        for p in self.pieces:
            last = merged[-1] if merged else None
            if (
                last is not None
                and last.rec_id == p.rec_id
                and last.end == p.start
                and last.rec_offset + last.length == p.rec_offset
            ):
                merged[-1] = Piece(last.start, p.end, last.rec_id, last.rec_offset)
            else:
                merged.append(p)
        self.pieces = merged

    def erase(self, start: int, end: int) -> None:
        """挖空 [start, end) 区间。"""
        kept: list[Piece] = []
        for p in self.pieces:
            if p.end <= start or p.start >= end:
                kept.append(p)
                continue
            if p.start < start:
                kept.append(Piece(p.start, start, p.rec_id, p.rec_offset))
            if p.end > end:
                kept.append(
                    Piece(end, p.end, p.rec_id, p.rec_offset + (end - p.start))
                )
        self.pieces = kept

    def write(self, start: int, segments: list[tuple[str, int, int]]) -> None:
        """从带位 start 起依次覆写若干段 (rec_id, rec_offset, length)。"""
        total = sum(length for _, _, length in segments)
        if total > 0:
            self.erase(start, start + total)
        pos = start
        for rec_id, rec_offset, length in segments:
            if length > 0:
                self.pieces.append(Piece(pos, pos + length, rec_id, rec_offset))
            pos += length
        self._normalize()

    def coverage(self, start: int, end: int) -> list[Piece]:
        """返回与 [start, end) 相交的片段（升序）。"""
        return [p for p in self.pieces if p.start < end and p.end > start]


class TapeState:
    """一盘四轨磁带的完整状态。"""

    def __init__(self) -> None:
        self.tracks = [TrackMap() for _ in range(TRACK_COUNT)]
        # rec_id -> {"recording_id", "track", "start", "end", "length"}
        self.recordings: dict[str, dict] = {}


def _check_track(track: int) -> None:
    if not 1 <= track <= TRACK_COUNT:
        raise OpError(f"轨号必须在 1..{TRACK_COUNT} 之间，收到 {track}")


def apply_op(state: TapeState, op: dict) -> None:
    """把一条操作应用到状态上；失败抛 OpError，状态可能已部分修改，
    调用方应丢弃该状态（本项目的用法是整体重算，失败即弃）。"""
    kind = op.get("type")
    if kind == "record":
        rec_id = op["recording_id"]
        if rec_id in state.recordings:
            raise OpError(f"录音编号 {rec_id!r} 已存在")
        track = op["track"]
        _check_track(track)
        start, end = op["start"], op["end"]
        state.tracks[track - 1].write(start, [(rec_id, 0, end - start)])
        state.recordings[rec_id] = {
            "recording_id": rec_id,
            "track": track,
            "start": start,
            "end": end,
            "length": end - start,
        }
    elif kind == "erase":
        track = op["track"]
        _check_track(track)
        state.tracks[track - 1].erase(op["start"], op["end"])
    elif kind == "transcribe":
        src, dst = op["source_track"], op["target_track"]
        _check_track(src)
        _check_track(dst)
        s_start, s_end = op["source_start"], op["source_end"]
        t_start = op["target_start"]
        # 先按当时的源轨内容整体取段；源区间有空段则整次退回。
        segments: list[tuple[str, int, int]] = []
        pos = s_start
        for p in state.tracks[src - 1].coverage(s_start, s_end):
            lo, hi = max(p.start, s_start), min(p.end, s_end)
            if lo > pos:
                raise OpError(
                    f"源轨 {src} 在 [{pos}, {lo}) 为空段，本次转录整次退回"
                )
            segments.append((p.rec_id, p.rec_offset + (lo - p.start), hi - lo))
            pos = hi
        if pos < s_end:
            raise OpError(
                f"源轨 {src} 在 [{pos}, {s_end}) 为空段，本次转录整次退回"
            )
        # 读完再写，允许源轨与目标轨相同甚至区间重叠。
        state.tracks[dst - 1].write(t_start, segments)
    else:
        raise OpError(f"未知操作类型 {kind!r}")


def replay(ops: list[dict]) -> TapeState:
    """按原顺序重算整盘磁带；任一操作失败则整体失败。"""
    state = TapeState()
    for seq, op in enumerate(ops, start=1):
        try:
            apply_op(state, op)
        except OpError as exc:
            raise OpError(f"第 {seq} 条操作（{op.get('type')}）：{exc}") from exc
    return state


def recover_segments(
    state: TapeState, rec_id: str, start: int, end: int
) -> list[dict]:
    """找回录音 rec_id 在录音内区间 [start, end) 的原声。

    逐段返回每段当前可取的轨号与带位；找不回的标为 gap。
    同一样点有多份副本时先选轨号最小的，同轨取带位最早的。
    全程按区间扫描线处理，不逐样点展开。
    """
    rec = state.recordings.get(rec_id)
    if rec is None:
        raise KeyError(rec_id)
    if not (0 <= start < end <= rec["length"]):
        raise ValueError(
            f"区间 [{start}, {end}) 超出录音 {rec_id!r} 的长度 {rec['length']}"
        )

    # 收集该录音在当前带面上的所有副本片段：
    # (录音内lo, 录音内hi, 轨号, 录音内lo对应的带位)
    candidates: list[tuple[int, int, int, int]] = []
    for track_no, tmap in enumerate(state.tracks, start=1):
        for p in tmap.pieces:
            if p.rec_id != rec_id:
                continue
            r_lo = p.rec_offset
            r_hi = p.rec_offset + p.length
            lo, hi = max(r_lo, start), min(r_hi, end)
            if lo < hi:
                candidates.append((lo, hi, track_no, p.start + (lo - r_lo)))

    # 扫描线：以所有副本端点为切点，逐原子区间选最优副本。
    points = {start, end}
    for lo, hi, _, _ in candidates:
        points.add(lo)
        points.add(hi)
    ordered = sorted(points)

    segments: list[dict] = []
    for x, y in zip(ordered, ordered[1:]):
        best: tuple[int, int, int, int] | None = None
        for cand in candidates:
            lo, hi, track_no, tape_pos = cand
            if lo <= x and hi >= y:
                if best is None or (track_no, tape_pos) < (best[2], best[3]):
                    best = cand
        if best is None:
            segments.append({"rec_start": x, "rec_end": y, "status": "gap"})
        else:
            lo, _, track_no, tape_pos = best
            segments.append(
                {
                    "rec_start": x,
                    "rec_end": y,
                    "status": "ok",
                    "track": track_no,
                    "tape_start": tape_pos + (x - lo),
                    "tape_end": tape_pos + (y - lo),
                }
            )

    # 合并相邻且同源连续的段，输出尽量紧凑。
    merged: list[dict] = []
    for seg in segments:
        last = merged[-1] if merged else None
        if last is not None and seg["status"] == "gap" and last["status"] == "gap":
            last["rec_end"] = seg["rec_end"]
            continue
        if (
            last is not None
            and seg["status"] == "ok"
            and last["status"] == "ok"
            and last["track"] == seg["track"]
            and last["tape_end"] == seg["tape_start"]
        ):
            last["rec_end"] = seg["rec_end"]
            last["tape_end"] = seg["tape_end"]
            continue
        merged.append(seg)
    return merged
