# API 说明（成员 B 交付物）

> 本文只依据项目资产里的 `backend/app.py` 与《分工与任务卡》的「接口速查 / 接口细节」编写。
> **联调状态（2026-12-18）**：A 已交付 `features.py`、`pose_estimator.py`，后端可启动；合成数据链路已实测通过（见文末）。真实视频链路仍待在装有 MediaPipe 的机器上用 `data/samples/` 实拍样本补测。
> `demo=good/ok/poor` 三档已实测分别返回优秀 / 良好 / 待改进，符合任务卡验收要求。

## 基础信息

- 开发地址：`http://127.0.0.1:5000`
- 跨域：所有响应带 `Access-Control-Allow-Origin: *`
- 上传大小上限：100 MB
- 判定规则与阈值：`backend/thresholds.json`（初始经验值，待 D 的标注样本复标）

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

## 联调验证（2026-12-18 实测）

用 Python 3.14 + numpy 2.5.3 + flask 离线跑通（合成数据，无需视频/摄像头）：

- 三档端到端：`good`→优秀(100.0)、`ok`→良好(85.0)、`poor`→待改进(60.5)，判定单调符合预期。
- Flask 冒烟：`/api/health` 200（pose_backend=tasks、thresholds_loaded=true）；三档 POST `/api/analyze` 均 200 且 `degraded=false`、`source=synthetic`；`GET /api/history` 返回 3 条；`GET /api/result` 返回最新一条；空 JSON 请求返回 400 `no_file`。

## 已知未验证项

1. 真实视频链路（上传 mp4 → MediaPipe 逐帧提取 → 判定）尚未实跑：本机原默认 Python 无 numpy，实测用的是 Python 3.14；需在装有 MediaPipe 的机器上用 `data/samples/` 实拍样本补测。
2. 阈值为初始经验值，未使用 D 的标注样本标定；`labels.csv` 当前只有表头、无样本数据，`rules.calibrate` 仍是占位实现。
