"""请求体的 Pydantic 模型：三类操作，按 type 字段判别。"""
from __future__ import annotations

from typing import Annotated, Literal, Union

from pydantic import BaseModel, Field, model_validator

from .tape import TRACK_COUNT


class RecordOp(BaseModel):
    """新录音：把一段新音频录到指定轨的 [start, end)，覆写该区间原有内容。"""

    type: Literal["record"]
    recording_id: str = Field(
        min_length=1, max_length=64, description="唯一录音编号（本盘内不得重复）"
    )
    track: int = Field(ge=1, le=TRACK_COUNT, description="轨号 1-4")
    start: int = Field(ge=0, description="带位起点（含）")
    end: int = Field(ge=1, description="带位终点（不含）")

    @model_validator(mode="after")
    def _check_interval(self) -> "RecordOp":
        if self.end <= self.start:
            raise ValueError("end 必须大于 start（左闭右开区间）")
        return self


class EraseOp(BaseModel):
    """擦除：挖空指定轨的 [start, end) 区间。"""

    type: Literal["erase"]
    track: int = Field(ge=1, le=TRACK_COUNT, description="轨号 1-4")
    start: int = Field(ge=0, description="带位起点（含）")
    end: int = Field(ge=1, description="带位终点（不含）")

    @model_validator(mode="after")
    def _check_interval(self) -> "EraseOp":
        if self.end <= self.start:
            raise ValueError("end 必须大于 start（左闭右开区间）")
        return self


class TranscribeOp(BaseModel):
    """等长转录：把源轨 [source_start, source_end) 的当前内容
    等长写入目标轨自 target_start 起的区间。源区间有空段则整次退回。"""

    type: Literal["transcribe"]
    source_track: int = Field(ge=1, le=TRACK_COUNT, description="源轨号 1-4")
    target_track: int = Field(ge=1, le=TRACK_COUNT, description="目标轨号 1-4")
    source_start: int = Field(ge=0, description="源带位起点（含）")
    source_end: int = Field(ge=1, description="源带位终点（不含）")
    target_start: int = Field(ge=0, description="目标带位起点（含），长度与源区间相同")

    @model_validator(mode="after")
    def _check_interval(self) -> "TranscribeOp":
        if self.source_end <= self.source_start:
            raise ValueError("source_end 必须大于 source_start（左闭右开区间）")
        return self


Op = Annotated[
    Union[RecordOp, EraseOp, TranscribeOp],
    Field(discriminator="type"),
]


class TapeCreate(BaseModel):
    name: str = Field(default="", max_length=128, description="磁带备注名")
