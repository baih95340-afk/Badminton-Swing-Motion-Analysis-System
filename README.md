# 羽毛球挥拍姿态分析系统

基于 Python + MediaPipe Pose + OpenCV + Flask 的课程设计项目：上传一段右手正手挥拍视频，系统提取 33 个姿态关键点，计算挥拍幅度与转体特征，按规则输出评分、等级（优秀 / 良好 / 待改进）与 2–3 条可照做的改进提示，并在网页中展示。

- 功能范围：F1 姿态捕捉、F2 幅度判定、F3 转体判定、F4 改进提示、F5 交互
- 明确不做：多人分析、球种分类、自训模型、移动端
- 特征键约定：`swing_arc`、`elbow_change`、`hip_shoulder_sep`、`rotation_amp`（另有 `stability` 与 `impact_frame`）
- 课程提交文档见 `文档/实验报告.md`；测试记录见 `文档/测试用例.md`；问题清单见 `文档/问题清单.md`

## 目录结构

```
.
├── backend/
│   ├── app.py              # Flask 接口层（5 个接口）
│   ├── pose_estimator.py   # MediaPipe Pose 封装（legacy / tasks 双后端 + 合成样本）
│   ├── features.py         # 关键点 -> 特征
│   ├── rules.py            # 规则判定、提示生成、P25 标定 calibrate
│   ├── storage.py          # SQLite 历史记录
│   └── thresholds.json     # 阈值与权重配置（禁止硬编码阈值）
├── index.html              # 单文件前端（原生 HTML + JS）
├── data/
│   ├── samples/            # 18 段正式样本说明、labels.csv、features.csv（mp4 不入库）
│   └── 异常素材/           # 无人/多人/昏暗/非挥拍/遮挡素材（mp4 不入库）
├── 文档/                   # 实验报告、测试用例、问题清单、API 说明
└── 交互说明.md
```

## 环境依赖

- Python 3.8+（开发实测 3.13）
- 依赖见 `requirements.txt`：`flask`、`numpy`、`opencv-python`、`mediapipe`
- 浏览器：Chrome / Edge 最新版

```bash
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## 快速开始

### 1. 准备姿态模型（真实视频链路必需）

`backend/pose_estimator.py` 支持两种后端：

1. **legacy**：MediaPipe 含 `mediapipe.solutions.pose` 时自动使用，无需模型文件；
2. **tasks**：使用 `PoseLandmarker`，需要一个 `.task` 模型文件，按以下顺序查找：
   - `PoseEstimator(model_asset_path=...)` 显式传入；
   - 环境变量 `POSE_TASK_MODEL` 指向的路径；
   - `backend/pose_landmarker.task`（默认位置，推荐；仓库路径含中文时程序会自动处理，见下方 Windows 注意）。

仓库不包含模型文件，请任选其一获取（约 5.6 MB）：

```bash
# 官方地址（float16 lite 版）
curl -L -o backend/pose_landmarker.task \
  https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/latest/pose_landmarker_lite.task
```

或设置环境变量：

```bash
# PowerShell: $env:POSE_TASK_MODEL="D:\path\to\pose_landmarker.task"
export POSE_TASK_MODEL=/path/to/pose_landmarker.task
```

> **Windows 中文路径兼容**：MediaPipe 的 tasks 后端本身打不开含中文的模型路径（会报 `tasks 模型加载失败：Unable to open file at ...`）。`pose_estimator` 已自动处理：检测到模型路径含非 ASCII 字符（如 `D:\大学生活\上课\python\大作业\...`）时，会先把模型复制到系统临时目录（纯英文路径）再加载。所以**通常无需手动配置**，把模型放到 `backend\pose_landmarker.task` 后直接 `python app.py` 即可。若要放在其它位置，也可用环境变量指定（建议纯英文路径）：
>
> ```powershell
> cd backend
> $env:POSE_TASK_MODEL = "D:\path\to\pose_landmarker.task"
> python app.py
> ```
>
> 若模型缺失或 MediaPipe 不可用，`/api/analyze` **不会报错崩溃**，而是降级返回合成数据并在响应中标记 `degraded: true`、`source: synthetic_fallback`，前端顶部显示黄色提示条。演示与验收时请确认已提供模型，否则结果不是真实视频分析。

### 2. 启动后端

```bash
cd backend
python app.py            # 默认监听 http://127.0.0.1:5000
```

可以在另一个终端确认：`curl http://127.0.0.1:5000/api/health`，返回中应含 `"thresholds_loaded": true` 与 `"pose_backend": "tasks"`（或 `legacy`；MediaPipe 不可用时为 `unavailable`）。

### 3. 启动前端

```bash
# 在仓库根目录
python -m http.server 8000
```

浏览器打开 `http://127.0.0.1:8000/index.html`：

- 点击 `demo 优秀 / 良好 / 待改进` 查看联调合成数据（不是真实分析）；
- 选择一段 mp4 视频点击「上传并分析」，等待约 10 秒出结果（含总分、等级、维度分、五项特征及达标线、角度曲线、示意回放、改进提示）；
- 历史记录保存在浏览器 `localStorage`（最多 10 条），不写入服务端。

## 接口速查

| 接口 | 方法 | 说明 |
| --- | --- | --- |
| `/api/health` | GET | 探活；返回 `pose_backend`、`thresholds_loaded` 与完整 `thresholds`（前端达标线来源） |
| `/api/analyze` | POST | multipart `file` 上传视频；或 JSON `{"demo":"good\|ok\|poor"}`；无有效人体返回 400 `no_valid_frames`；不支持格式 400 `unsupported_format`；未选文件 400 `no_file` |
| `/api/analyze_landmarks` | POST | 直接提交关键点序列（≤6000 帧），供实时模式/调试；错误码 `bad_landmarks`、`too_many_frames`、`no_valid_frames` |
| `/api/result` | GET | 最近一次分析结果；无记录 404 `no_record` |
| `/api/history` | GET | 历史记录列表（服务端 SQLite） |

详细字段见 `文档/API说明.md`。

## 数据与测试

- **正式样本**：`data/samples/` 下 18 段单次挥拍片段（F01–F18，来自已有自拍视频裁剪的降级方案），标签为待改进 12 / 良好 5 / 优秀 1。视频文件因体积与肖像原因未入库，说明与特征值（`features.csv`）已入库。
- **异常素材**：`data/异常素材/` 含无人空镜、多人入镜、人工压暗、非挥拍、遮挡 5 段（说明见该目录 `说明.md`）。
- **测试**：`文档/测试用例.md` 共 31 条。截至 2026-12-29 第 2 轮：执行 30，通过 11，不通过 19，未执行 1（实时摄像头未实现）。
- **准确率**：18 段样本在初始阈值下与人工标签一致 12/18（66.7%）；`rules.calibrate` 试算（v2 特征）因优秀样本仅 1 段全部回退 good+ok 组 P25，回判仅 3/18，故 `thresholds.json` 仍为初始经验值 90 / 55 / 30 / 32 / 0.78，**标定为未完成项**。
- **标定复现**：

```python
import csv, sys
sys.path.insert(0, "backend")
import rules
rows = list(csv.DictReader(open("data/samples/features.csv", encoding="utf-8")))
feats = [{k: float(r[k]) for k in rules.FEATURE_KEYS} for r in rows]
labels = [r["label_en"] for r in rows]
res = rules.calibrate(feats, labels)   # {"features": {...}, "warnings": [...]}
```

## 已知限制与未实现项

1. 阈值仍为初始经验值，未完成“阈值来自样本分布”的有效标定；当前标定会把待改进误判为优秀。
2. `hip_shoulder_sep`（0.09–3.66°）与 `rotation_amp`（1.77–23.78°）量级偏小；`swing_arc` 新口径在 180° 处饱和，优秀样本 F17 特征反而低于部分待改进样本（P-04）。
3. 异常场景部分未实现：非挥拍无法识别（P-11）、昏暗无过暗提示（P-12）、多人无提示（P-13）；空镜/遮挡返回 400 `no_valid_frames`（2026-12-30 修复）。
4. 前端未实现实时摄像头、真实骨架叠加、服务端历史记录页；历史为浏览器 localStorage。
5. 样本为降级采集（竖屏/裁剪、时长 1.4–3.5s、机位未统一 45°），且 F01–F14 同源同人，泛化能力有限。
6. 样本片段由 OpenCV `mp4v` 编码，部分浏览器可能需转 H.264 才能直接预览。

## 成员分工

| 成员 | 内容 |
| --- | --- |
| A | 姿态估计与特征算法：`pose_estimator.py`、`features.py`、算法说明 |
| B | 后端与规则引擎：`app.py`、`rules.py`、`storage.py`、`thresholds.json`、API 说明与标定复核 |
| C | 前端与交互：`index.html`、`交互说明.md`、文案与体验修复 |
| D | 数据与测试：样本采集与标注、异常素材、测试用例与两轮执行、问题清单、实验报告、演示视频 |

## 仓库

https://github.com/baih95340-afk/Badminton-Swing-Motion-Analysis-System
