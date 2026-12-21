# 样本特征值说明（features.csv）

> 成员 D 生成 · 2026-12-21
> 用途：给成员 B 的 `rules.calibrate` 提供 18 段正式样本的已计算特征值，解决「GitHub 上的 labels.csv 只有标签、没有特征列」的问题。

## 一、生成方式（可复现）

| 项目 | 内容 |
| --- | --- |
| 输入 | `data/samples/labels.csv` + 18 个 `fallback_*.mp4` |
| 关键点提取 | MediaPipe Tasks `PoseLandmarker`（VIDEO 模式，`num_poses=1`，min_pose_detection_confidence=0.5，min_pose_presence_confidence=0.5，min_tracking_confidence=0.5），模型 `pose_landmarker_lite.task`（SHA-256 `59929e1d1ee95287735ddd833b19cf4ac46d29bc7afddbbf6753c459690d574a`，float16，lite 版） |
| 视频解码 | OpenCV `cv2.VideoCapture`，逐帧 BGR→RGB，按视频 fps 给 `detect_for_video` 递增时间戳 |
| 丢失帧处理 | 某帧未检出 33 个关键点则该帧 33×3 全部记 `NaN`，交给特征层按无效帧跳过（不补 0） |
| 特征计算 | 直接调用成员 A 的 `A/featurespy.py`（远程 main 提交 `e6bcf2a`，即 `features.py` 内容）中的 `analyze(landmarks, fps=fps)` |
| 运行环境 | Windows，Python 3.13，opencv 5.1.0，numpy 2.5.5，mediapipe 0.10.35（tasks 接口） |

说明：仓库里 A 的文件目前叫 `A/featurespy.py`（疑似漏了点号），且不在 `backend/` 下；本次计算按原文件内容加载，没有改 A 的文件。

## 二、`features.csv` 列说明

| 列 | 含义 |
| --- | --- |
| `sample_id` | 样本编号 F01–F18 |
| `file_name` | 对应 mp4 文件名 |
| `subject_id` | 出镜人代号（P2 / P3 暂定） |
| `label` | 中文标签（优秀 / 良好 / 待改进），与 `labels.csv` 一致 |
| `label_en` | 给 `rules.calibrate` 用的英文标签映射：优秀→good、良好→ok、待改进→poor |
| `swing_arc` | 挥拍扫掠角（度） |
| `elbow_change` | 肘关节伸展变化量（度） |
| `hip_shoulder_sep` | 击球时刻肩髋分离角（度） |
| `rotation_amp` | 转体幅度（度） |
| `stability` | 角度序列平滑度（0–1） |
| `impact_frame` | 击球帧（右腕速度峰值帧，0-based） |
| `frames` | 该片段总帧数 |
| `fps` | 视频帧率 |
| `valid_frames` | 检出 33 个关键点的有效帧数 |

## 三、本次计算结果摘要

- 18 段全部完成提取，`valid_frames == frames`（无整帧丢点）。
- 时长 1.4–3.5s，帧数 42–105，fps 30。
- 类别分布：待改进 12（poor）、良好 5（ok）、优秀 1（good）。

需要 A/B 注意的两点（仅记录现象，不擅自改算法或标签）：

1. `hip_shoulder_sep` 18 段全部落在 0.11–4.78° 之间，远低于初始阈值 30°；`rotation_amp` 为 1.23–23.79°，也都低于初始阈值 32°。若用当前初始阈值判定，所有样本的转体维度都不达标，建议 A 核查 3D 肩髋分离角在当前机位/竖屏下的可靠性，B 在标定时关注该分布。
2. `swing_arc` 有 3 段超过 180°（F10 190.85、F16 193.76、F18 218.26），可能是前臂方位角在 ±π 处或整段摆动累积导致 `unwrap` 后极差偏大；请 A 确认是否符合预期口径。

## 四、给 B 的标定输入约定

`features.csv` 每行可直接转成 `rules.calibrate(feature_rows, labels)` 的输入：

- `feature_rows`：每行取 `swing_arc / elbow_change / hip_shoulder_sep / rotation_amp / stability` 五个键组成的 dict；
- `labels`：对应行的 `label_en`（good / ok / poor）。

由于优秀组只有 1 条，按 B 当前 `calibrate` 逻辑，5 个特征都会走「优秀样本不足 5 条，改用 good+ok 组合并组 P25」并产生 warnings；请不要把该结果当作充分标定，报告中需写明样本限制。
