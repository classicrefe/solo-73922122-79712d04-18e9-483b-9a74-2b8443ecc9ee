# 四轨母带找回 API

四轨母带上的原声被后来的录音盖掉了。本服务按档案员录入的操作单
（新录音 / 擦除 / 等长转录）重算四轨带面，回答：**每段原声现在还能去
哪条轨、哪个带位复听**，找不回的标出缺口。

- FastAPI + SQLite，每盘磁带最多保存 **16 条操作**
- 带位一律为**左闭右开的整数样点区间** `[start, end)`
- 转录按**当时的源轨内容**等长写入目标轨，可跨多段录音；
  源区间有空段则**整次退回**
- 找回按录音号 + 录音内区间逐段列出原区间、当前可取的轨号和带位；
  同一样点有多份时**先选轨号最小的，同轨取带位最早的**
- 更正旧操作后**按原顺序重算**；若有转录因此读到空段，**退回更正**，
  继续用原操作单查找
- 全部计算**按区间处理**，不逐样点展开

## 启动

```bash
docker compose up --build
```

服务起在 <http://localhost:8000>，打开 <http://localhost:8000/docs>
即为 Swagger UI（`/` 会重定向到 `/docs`）。SQLite 数据落在命名卷
`tape-data`（容器内 `/data/tapes.db`）。

本地开发（Python 3.11+）：

```bash
pip install -r requirements-dev.txt
uvicorn app.main:app --reload     # 默认库文件 ./tapes.db，可用 TAPE_DB 指定
python3 -m pytest                 # 跑测试
```

## 操作单：三类操作

`POST /tapes/{tape_id}/operations`，按先后录入，每盘最多 16 条：

```jsonc
// 新录音：唯一编号，覆写该轨 [start, end)
{"type": "record", "recording_id": "R-ORIG", "track": 1, "start": 0, "end": 1000}
// 擦除：挖空该轨 [start, end)
{"type": "erase", "track": 2, "start": 2200, "end": 2300}
// 等长转录：源轨 [source_start, source_end) 的当前内容 -> 目标轨 target_start 起
{"type": "transcribe", "source_track": 1, "target_track": 2,
 "source_start": 0, "source_end": 1000, "target_start": 2000}
```

## 从 /docs 演示

下面两步即题目要求的两个情形。也可直接跑 `scripts/demo.sh` 一键演示。

### 情形一：覆录后的找回

1. `POST /tapes`：`{"name": "四轨母带 A"}` → 得 `tape_id`（下面假设为 1）
2. `POST /tapes/1/operations` 依次录入 5 条：
   - 原声：`{"type":"record","recording_id":"R-ORIG","track":1,"start":0,"end":1000}`
   - 备份：`{"type":"transcribe","source_track":1,"target_track":2,"source_start":0,"source_end":1000,"target_start":2000}`
   - 擦轨2一段：`{"type":"erase","track":2,"start":2200,"end":2300}`
   - **覆录**：`{"type":"record","recording_id":"R-OVER","track":1,"start":300,"end":600}`
   - 再擦轨2一段：`{"type":"erase","track":2,"start":2500,"end":2600}`
3. `GET /tapes/1/recordings/R-ORIG/recovery?start=0&end=1000` →

```jsonc
{"recovered_samples": 900, "missing_samples": 100, "segments": [
  {"rec_start": 0,   "rec_end": 300,  "status": "ok",  "track": 1, "tape_start": 0,    "tape_end": 300},
  {"rec_start": 300, "rec_end": 500,  "status": "ok",  "track": 2, "tape_start": 2300, "tape_end": 2500},
  {"rec_start": 500, "rec_end": 600,  "status": "gap"},
  {"rec_start": 600, "rec_end": 1000, "status": "ok",  "track": 1, "tape_start": 600,  "tape_end": 1000}
]}
```

读法：原声 0–300 在轨 1 原址还在（轨 2 也有备份，按规则选轨号最小的）；
300–500 在轨 1 已被 R-OVER 盖掉，但轨 2 备份 [2300,2500) 还能复听；
500–600 两处都没了，标缺口；600–1000 在轨 1 原址。

### 情形二：更正被退回

`PUT /tapes/1/operations/1`，把第 1 条原声更正为 `[0,500)`：

```json
{"type": "record", "recording_id": "R-ORIG", "track": 1, "start": 0, "end": 500}
```

重算时第 2 条转录的源区间 `[0,1000)` 会在 `[500,1000)` 读到空段，
于是 **409 退回更正**，原操作单不动：

```json
{"detail": {"message": "更正被退回，继续用原操作单查找",
            "reason": "第 2 条操作（transcribe）：源轨 1 在 [500, 1000) 为空段，本次转录整次退回"}}
```

再查一次情形一的找回接口，结果不变，即继续用原操作单查找。

（对照：把第 5 条更正为 `{"type":"erase","track":2,"start":2500,"end":2550}`
会成功，重算后缺口缩小为 `[500,550)`，`[550,600)` 改由轨 2 `[2550,2600)` 提供。）

## API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/tapes` | 建一盘四轨磁带 |
| GET | `/tapes` / `/tapes/{id}` | 列表 / 详情（操作单、录音清单、当前各轨内容） |
| POST | `/tapes/{id}/operations` | 录入操作（满 16 条或转录读空段 → 409） |
| PUT | `/tapes/{id}/operations/{seq}` | 更正第 seq 条并重算（重算失败 → 409，原单不动） |
| GET | `/tapes/{id}/recordings/{rid}/recovery?start=&end=` | 找回：逐段给出轨号带位或缺口 |

## 设计要点

- **区间模型**：每轨是一组互不重叠的片段，片段携带 `(录音号, 录音内偏移)`
  溯源；录入=覆写、擦除=挖空、转录=读源轨区间链再写目标轨。找回用
  扫描线按原子区间选最优副本（轨号小者优先，同轨带位早者优先），
  全程区间运算，不展开到样点。
- **重算语义**：库里只存操作单（SQLite，每盘 ≤16 条），任何读取都按
  原顺序整体重算，因此更正只需原位替换后重放；重放失败即拒绝落库，
  天然保证"退回更正、继续用原操作单"。
- **先读后写**：转录先完整取出源区间再写目标轨，源/目标同轨甚至区间
  重叠也有确定语义。

## 完成情况

- [x] FastAPI 找回 API：建带、录入三类操作、找回、更正、带面查看
- [x] SQLite 持久化，每盘最多 16 条操作（追加超限 409）
- [x] 左闭右开整数样点区间；新录音唯一编号；转录等长、跨段、读空段整次退回
- [x] 找回逐段输出原区间 / 轨号 / 带位 / 缺口，择优规则与区间化计算
- [x] 更正后按原顺序重算，转录读空段则退回更正、保留原操作单
- [x] Docker Compose 启动，`/docs` 可演示两种情形；`scripts/demo.sh` 一键演示
- [x] 11 个 pytest 用例覆盖关键路径

## 实测结果

- `python3 -m pytest`：**11 passed**（覆录找回、子区间找回、转录读空段退回、
  跨多段录音转录、双择优规则、更正退回且原单不变、更正生效重算、16 条上限、
  重复编号、404/422 参数校验）
- 实测运行 `uvicorn app.main:app` + curl（即上文两种情形）：
  - 覆录后找回 `R-ORIG [0,1000)`：返回 4 段，`recovered=900 / missing=100`，
    与预期逐段一致
  - 更正第 1 条使转录读空段：**HTTP 409**，`reason` 指明第 2 条转录读到
    `[500,1000)` 空段；再查找回结果与操作单均未变
  - 更正第 5 条擦除为 `[2500,2550)`：HTTP 200，重算后缺口缩小为 `[500,550)`
  - `GET /docs` 200，Swagger UI 正常

## 余项

- 本环境无 Docker，`Dockerfile` / `docker-compose.yml` 经静态核对未实际构建；
  首次在有 Docker 的机器上跑 `docker compose up --build` 验证即可
- 16 条上限的检查在应用层完成，未加数据库级约束；高并发追加同一盘时
  依赖 `(tape_id, seq)` 主键防重，极端竞态下可能短暂超限一条
- 更正目前只允许替换整条操作，不支持"删除某条操作"；如需删除可再加
  `DELETE /operations/{seq}`（同样走重算校验）
- 找回结果未做分页；单盘 16 条操作下分段数量有限，暂不需要
