# API 说明（成员 B 交付物）

> 本文只依据项目资产里的 `backend/app.py` 与《分工与任务卡》的「接口速查 / 接口细节」编写。
> **联调状态（2026-12-22）**：PR #1 已合入 main，A 的 `features.py`、`pose_estimator.py` 已归入 `backend/`，五接口全部实测通过（见文末）。`demo=good/ok/poor` 三档分别返回优秀 / 良好 / 待改进，符合任务卡验收要求。真实视频链路仍待在装有 MediaPipe 的机器上用 `data/samples/` 实拍样本补测；阈值仍为初始经验值，未复标入库。

## 基础信息

- 开发地址：`http://127.0.0.1:5000`
- 跨域：所有响应带 `Access-Control-Allow-Origin: *`
- 上传大小上限：100 MB
- 判定规则与阈值：`backend/thresholds.json`（初始经验值；D 的 18 段样本已到，但特征口径待 A 核查，标定结果未入库，详见文末）

## 接口清单

| 接口 | 方法 | 用途 |
| --- | --- | --- |
| `/api/health` | GET | 探活，返回 MediaPipe 后端状态与阈值是否加载 |
| `/api/analyze` | POST | 上传视频，或请求合成样本（联调用） |
| `/api/analyze_landmarks` | POST | 实时模式：前端传关键点，后端算特征与判定 |
| `/api/result` | GET | 最近一次分析结果 |
| `/api/history` | GET | 历史记录列表 |

## 1. GET /api/health

响应示例：

```json
{
  "status": "ok",
  "pose_backend": "legacy",
  "thresholds_loaded": true
}
```

`pose_backend` 取值为 `legacy` 或 `tasks`。

## 2. POST /api/analyze

两种输入，响应结构完全一致：

```text
multipart/form-data    file=<binary>       # mp4 / mov / avi / mkv / webm，≤100MB
application/json       {"demo": "good"}    # good / ok / poor，联调用，不需要视频
```

错误码：

| 状态码 | error | 含义 |
| --- | --- | --- |
| 400 | `no_file` | 缺少 file 字段或文件名为空 |
| 400 | `unsupported_format` | 扩展名不在白名单 |
| 503 | `backend_unavailable` | MediaPipe 不可用 |

**degraded 铁律**：MediaPipe 缺失时接口会降级到合成数据并在响应里标
`degraded: true`、`source: "synthetic_fallback"`、`note` 写明原因。
前端必须显示提示条，**不能把降级结果当真实分析展示**。

## 3. POST /api/analyze_landmarks

请求体：

```json
{
  "landmarks": [[[0.51, 0.34, -0.02], "...共 33 个点"], "...共 T 帧"],
  "fps": 30,
  "video_name": "实时采集"
}
```

约束：

- 至少 2 帧，最多 6000 帧（约 3 分钟 @30fps）
- 坐标为 MediaPipe 归一化值（0–1）
- **丢失的关键点传 `null`，不要传 0**；后端转成 `nan` 按无效帧跳过

错误码：

| 状态码 | error | 含义 |
| --- | --- | --- |
| 400 | `bad_landmarks` | landmarks 少于 2 帧 |
| 400 | `too_many_frames` | 超过 6000 帧 |
| 400 | `no_valid_frames` | 画面里没有人 |
| 400 | `analyze_failed` | 特征计算抛出异常 |

## 4. GET /api/result

返回最近一次分析结果；无记录时：

```json
{"error": "no_record", "message": "还没有任何分析记录"}
```

HTTP 状态码 404。

## 5. GET /api/history

`?limit=20`（范围 1–100，默认 20）。响应：

```json
{"count": 20, "records": []}
```

## 响应骨架

```json
{
  "id": 12,
  "source": "video",
  "degraded": false,
  "note": "",
  "video": {
    "name": "swing.mp4",
    "fps": 30,
    "frames": 90,
    "duration_sec": 3.0
  },
  "features": {
    "swing_arc": 132.4,
    "elbow_change": 68.9,
    "hip_shoulder_sep": 34.7,
    "rotation_amp": 30.1,
    "stability": 0.91,
    "impact_frame": 52
  },
  "series": {
    "elbow": [],
    "shoulder_hip": [],
    "wrist_speed": []
  },
  "verdict": {
    "total": 98.0,
    "level": "优秀",
    "dimensions": {
      "amplitude": 100.0,
      "rotation": 95.1,
      "stability": 100.0
    },
    "tips": ["幅度、转体、稳定性三项都达标，动作结构完整，继续保持。"],
    "hits": ["all_good"]
  }
}
```

字段说明：

- `source`：`video` / `synthetic` / `synthetic_fallback` / `landmarks`
- `features` 五个核心特征键不可改名；`stability` 为 0–1，其余单位为度
- `verdict.level`：优秀 / 良好 / 待改进
- `verdict.tips`：2–3 条可照做的改进提示
- `verdict.hits`：命中规则标识，三项全达标时为 `["all_good"]`

## 联调验证

用 Python 3.14 + numpy 2.5.3 + flask 离线跑通（合成数据，无需视频/摄像头）：

- **2026-12-18 三档端到端**：`good`→优秀(100.0)、`ok`→良好(85.0)、`poor`→待改进(60.5)，判定单调符合预期；`/api/health` 200（pose_backend=tasks、thresholds_loaded=true）；三档 `/api/analyze` 均 200 且 `degraded=false`、`source=synthetic`。
- **2026-12-22 main 合并后五接口冒烟**（使用 main 上 `backend/` 全部六个文件，CORS 头 `*`）：
  - `/api/health` 200（`pose_backend=tasks`）
  - `/api/analyze` demo 三档 200，优秀 100.0 / 良好 85.0 / 待改进 60.5；空 JSON 400 `no_file`，非法扩展名 400 `unsupported_format`
  - `/api/analyze_landmarks` 传含 `null` 丢失点的合成关键点 200（`source=landmarks`、`degraded=false`、优秀 100.0）；`<2 帧` / 全空 / `>6000 帧` 分别 400 `bad_landmarks` / `no_valid_frames` / `too_many_frames`
  - `/api/result` 200 返回最新一条；`/api/history?limit=20` 200 返回 4 条
  - 前端 `index.html` 当前只调用 `/api/analyze`，与后端契约一致

## 阈值标定状态（2026-12-21 实测，未入库）

D 已交付 18 段样本及 `data/samples/features.csv`（每行含五个固定特征键与 `label_en`），可直接作为 `rules.calibrate(feature_rows, labels)` 的输入；`calibrate` 已实现为 P25 分位数标定。按该批样本跑出的结果**未写入 `thresholds.json`**，原因：

- 优秀组仅 1 条，五个特征全部回退 good+ok 合并组 P25（min：swing_arc 50.79、elbow_change 46.46、hip_shoulder_sep 1.6025、rotation_amp 3.4475、stability 0.897），并产生 5 条小样本告警。
- 回判准确率从初始阈值的 12/18 降到 7/18，且待改进样本 F03、F10 被误判为优秀。
- 特征口径存在待核查问题：`hip_shoulder_sep` 全在 0.11–4.78°、`rotation_amp` 全在 1.23–23.79°（远低于初始 30/32）；`swing_arc` 有 3 段 >180°，且待改进样本 F10(190.85°) 高于唯一优秀样本 F17(85.2°)，疑为 ±π 处 `unwrap` 累积。

因此 `thresholds.json` 仍为任务卡初始经验值。等 A 核查特征口径、或补够优秀样本后，再用同一 `calibrate` 复标并回判。

## 已知未验证项

1. 真实视频链路（上传 mp4 → MediaPipe 逐帧提取 → 判定）尚未实跑：本机实测用 Python 3.14；需在装有 MediaPipe 的机器上用 `data/samples/` 实拍样本补测。
2. 阈值尚未完成有效标定：样本类别不均（待改进 12 / 良好 5 / 优秀 1）且特征口径待核查，当前判定数值基于初始经验值，实验报告需如实写明。
