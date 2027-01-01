# API 说明（成员 B 交付物）

> 本文依据远程 `main` 的 `backend/app.py`、《分工与任务卡》与最新测试记录编写。
> **联调状态（2026-12-31）**：PR #1–#5 已合入 main；P-02/P-09 的 B 侧修复已生效。P-01 已实现 tasks 真实视频提取，D 带模型实测 `source=video`；P-10 空镜/遮挡 5 条用例、P-12 过暗与 P-13 多人提示均已复测通过。B 本次重新运行 main 五接口回归，全部通过。`demo=good/ok/poor` 三档仍分别返回优秀 / 良好 / 待改进。D 的 v2 样本标定回判仍不可用，`thresholds.json` 保持初始经验值；P-05 与 P-11 未解决。

## 基础信息

- 开发地址：`http://127.0.0.1:5000`
- 跨域：所有响应带 `Access-Control-Allow-Origin: *`
- 上传大小上限：100 MB
- 判定规则与阈值：`backend/thresholds.json`（初始经验值；D 的 18 段样本已到，但特征口径待 A 核查，标定结果未入库，详见文末）

## 接口清单

| 接口 | 方法 | 用途 |
| --- | --- | --- |
| `/api/health` | GET | 探活，返回 MediaPipe 后端状态、阈值加载状态与完整阈值配置 |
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
  "thresholds_loaded": true,
  "thresholds": {
    "features": {
      "swing_arc": {"min": 90, "unit": "deg", "direction": "gte"},
      "elbow_change": {"min": 55, "unit": "deg", "direction": "gte"},
      "hip_shoulder_sep": {"min": 30, "unit": "deg", "direction": "gte"},
      "rotation_amp": {"min": 32, "unit": "deg", "direction": "gte"},
      "stability": {"min": 0.78, "unit": "0-1", "direction": "gte"}
    },
    "weights": {"amplitude": 0.4, "rotation": 0.4, "stability": 0.2},
    "subweights": {
      "amplitude": {"swing_arc": 0.6, "elbow_change": 0.4},
      "rotation": {"hip_shoulder_sep": 0.55, "rotation_amp": 0.45}
    },
    "quality": {
      "_note": "输入质量门控，不参与评分。",
      "brightness_min": 62.2,
      "_brightness_basis": "18 段正常样本平均亮度均值 124.5 的 50%；人工压暗样本为 29.0",
      "multi_min_ratio": 0.3,
      "_people_basis": "每 5 帧抽样，多帧中不少于 30% 出现至少 2 人时提示多人"
    }
  }
}
```

`pose_backend` 取值为 `legacy` 或 `tasks`；MediaPipe 导入失败或未暴露可用后端时为 `unavailable`（2027-01-01，`069f61b` 起不再假报 `legacy`）。`thresholds` 返回 `backend/thresholds.json` 的完整对象；前端按 `h.thresholds.features` 读取五个 `min`，用于展示达标线。

## 2. POST /api/analyze

两种输入，响应结构完全一致：

```text
multipart/form-data    file=<binary>       # mp4 / mov / avi / mkv / webm，≤100MB
application/json       {"demo": "good"}    # good / ok / poor，联调用，不需要视频
```

错误码：

| 状态码 | error | 含义 |
| --- | --- | --- |
| 400 | `no_file` | `message`：请先选择要分析视频文件 |
| 400 | `unsupported_format` | `message`：仅支持 mp4 / mov / avi / mkv / webm 格式的视频 |
| 400 | `no_valid_frames` | `message`：未检测到人体，请确保全身入镜后重拍 |
| 400 | `low_light` | `message`：画面过暗，无法稳定识别人体关键点，请补光后重拍 |
| 400 | `analyze_failed` | 特征计算失败，`message` 返回具体原因 |

**degraded 铁律**：`/api/analyze` 捕获到 `BackendUnavailable` 时会降级到合成数据，仍返回 HTTP 200，并在响应里标 `degraded: true`、`source: "synthetic_fallback"`、`note` 写明原因。前端必须显示提示条，**不能把降级结果当真实分析展示**。全局错误处理中的 503 `backend_unavailable` 仅用于未被上述分支捕获的后端不可用异常。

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
| 400 | `no_valid_frames` | `message`：未检测到人体，请确保全身入镜后重拍 |
| 400 | `analyze_failed` | 特征计算抛出异常 |

## 4. GET /api/result

返回最近一次分析结果；无记录时：

```json
{"error": "no_record", "message": "暂无分析记录"}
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
  },
  "warnings": []
}
```

字段说明：

- `source`：`video` / `synthetic` / `synthetic_fallback` / `landmarks`
- `features` 五个核心特征键不可改名；`stability` 为 0–1，其余单位为度
- `verdict.level`：优秀 / 良好 / 待改进
- `verdict.tips`：2–3 条可照做的改进提示
- `verdict.hits`：命中规则标识，三项全达标时为 `["all_good"]`
- `warnings`：输入质量提示数组；检测到多人入镜时包含“仅分析最清晰一位、建议单人拍摄”，不阻断正常判定
- `thresholds.quality`：输入质量门控配置，不参与评分；`brightness_min` 用于过暗拦截，`multi_min_ratio` 用于多人提示

## 联调验证

用 Python 3.14 + numpy 2.5.3 + flask 离线跑通（合成数据，无需视频/摄像头）：

- **2026-12-18 三档端到端**：`good`→优秀(100.0)、`ok`→良好(85.0)、`poor`→待改进(60.5)，判定单调符合预期；`/api/health` 200（pose_backend=tasks、thresholds_loaded=true）；三档 `/api/analyze` 均 200 且 `degraded=false`、`source=synthetic`。
- **2026-12-22 main 合并后五接口冒烟**（使用 main 上 `backend/` 全部六个文件，CORS 头 `*`）：
  - `/api/health` 200（`pose_backend=tasks`）
  - `/api/analyze` demo 三档 200，优秀 100.0 / 良好 85.0 / 待改进 60.5；空 JSON 400 `no_file`，非法扩展名 400 `unsupported_format`
  - `/api/analyze_landmarks` 传含 `null` 丢失点的合成关键点 200（`source=landmarks`、`degraded=false`、优秀 100.0）；`<2 帧` / 全空 / `>6000 帧` 分别 400 `bad_landmarks` / `no_valid_frames` / `too_many_frames`
  - `/api/result` 200 返回最新一条；`/api/history?limit=20` 200 返回 4 条
  - 前端 `index.html` 当前只调用 `/api/analyze`，与后端契约一致
- **2026-12-26 P-02/P-09 修复回归**（PR #3/#4，已合并）：`/api/health` 新增完整 `thresholds` 对象，五个 `features.*.min` 能被前端 `applyThresholds()` 读取；`no_file` / `unsupported_format` / `no_valid_frames` / `no_record` 四条 `message` 与 `测试用例.md` 逐字一致；demo 三档与 `analyze_landmarks` 原功能无回归。
- **2026-12-27 main 最新后端回归**：health 200 且返回五个阈值；空结果 404 `no_record`；demo 三档 200；空文件与错误扩展名 400；全空关键点 400 `no_valid_frames`；result/history 200。
- **2026-12-31 B 最新 main 回归**：health 200 且返回五个特征阈值与 `quality` 配置；空结果 404 `no_record`；demo 三档 200 且等级正确；空文件、错误扩展名、全空关键点、少于 2 帧、超过 6000 帧分别返回约定 400；result/history 200，历史记录数为 3。
- **2026-12-30 至 12-31 D 复测记录**：P-10 空镜/遮挡上传返回 400 `no_valid_frames`，F1-02、F2-02、F3-02、F4-02、F5-02 通过；P-12 昏暗素材返回 400 `low_light`；P-13 多人素材正常返回结果并带 `warnings`，对应 5 条用例通过。P-01 已由 A 实现 tasks 提取，D 带模型实测 `source=video`。

## 阈值标定状态（2026-12-27 D v2 数据复核，仍未入库）

`rules.calibrate` 已实现为 P25 分位数标定。旧版 `features.csv` 试算回判为 7/18；2026-12-27 D 已按 main 最新 `backend/features.py` 重算并提交 v2 数据，B 使用该官方 v2 文件再次复核：

- 18 段样本的 `swing_arc` 已全部落在 0–180°，旧版 3 段 >180° 的问题消失；但 F10/F16/F18 在 180° 附近饱和，区分度不足。
- 转体特征仍偏小：`hip_shoulder_sep` 为 0.09–3.66°，`rotation_amp` 为 1.77–23.78°，与初始阈值 30/32 仍差一个量级。
- 标签与特征排序仍不一致：待改进组 `swing_arc` 可达 179.97°，高于唯一优秀样本 F17 的 85.20°；待改进组 `elbow_change` 可达 116.64°，也高于优秀样本的 40.55°。
- v2 标定结果全部回退 good+ok 合并组 P25：`swing_arc 50.79`、`elbow_change 46.46`、`hip_shoulder_sep 0.2475`、`rotation_amp 2.99`、`stability 0.8804`，产生 5 条小样本告警。
- 回判准确率为初始阈值 **12/18**、v2 标定阈值 **3/18**；F03、F06、F10 等待改进样本被标定阈值误判为优秀。因此结果不具可用性，**未写入 `thresholds.json`**。

`thresholds.json` 继续保持任务卡初始经验值。P-05 仍需 A/D 核查转体口径、标签依据并补足优秀样本；在特征与标签可分之前，复标不能作为有效验收结果。

## 已知未解决项

1. **P-05 阈值标定**：样本类别不均（待改进 12 / 良好 5 / 优秀 1）且特征口径与标签可分性仍待核查；当前判定数值基于初始经验值，实验报告需如实写明。
2. **P-11 非挥拍识别**：现有腕部抬升高度、腕速与挥拍样本大量重叠，无法仅凭这些特征可靠区分非挥拍视频；需要新增有效挥拍判定特征或动作检测模型，本次未实现，不能将非挥拍误判为正常评级。
3. **运行环境依赖**：真实视频分析需要 MediaPipe tasks 与 `pose_landmarker_lite.task` 模型；模型文件不入仓库，部署时需按 README 下载并放置。中文模型路径已自动复制到临时英文目录（`42b0e2a` 起，`pose_estimator._ascii_model_path`）。
