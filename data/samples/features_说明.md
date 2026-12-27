# 样本特征值说明（features.csv）

> 成员 D 生成 · 初版 2026-12-21，**2026-12-27 按 A 新算法重算（v2）**
> 用途：给成员 B 的 `rules.calibrate` 提供 18 段正式样本的已计算特征值，解决「GitHub 上的 labels.csv 只有标签、没有特征列」的问题。

## 一、生成方式（可复现）

| 项目 | 内容 |
| --- | --- |
| 输入 | `data/samples/labels.csv` + 18 个 `fallback_*.mp4` |
| 关键点提取 | MediaPipe Tasks `PoseLandmarker`（VIDEO 模式，`num_poses=1`，min_pose_detection_confidence=0.5，min_pose_presence_confidence=0.5，min_tracking_confidence=0.5），模型 `pose_landmarker_lite.task`（SHA-256 `59929e1d1ee95287735ddd833b19cf4ac46d29bc7afddbbf6753c459690d574a`，float16，lite 版） |
| 视频解码 | OpenCV `cv2.VideoCapture`，逐帧 BGR→RGB，按视频 fps 给 `detect_for_video` 递增时间戳 |
| 丢失帧处理 | 某帧未检出 33 个关键点则该帧 33×3 全部记 `NaN`，交给特征层按无效帧跳过（不补 0） |
| 特征计算 | 调用 `main` 提交 `2efb914` 的 `backend/features.py`（A 于 2026-12-26 修改后的版本，与仓库文件一致）中的 `analyze(landmarks, fps=fps)` |
| 重算日期 | 2026-12-27 |
| 运行环境 | Windows，Python 3.13，opencv 5.1.0，numpy 2.5.5，mediapipe 0.10.35（tasks 接口） |

本次重算相对 v1（2026-12-21，旧 `features.py`）的算法差异（A 的改动，详见 `文档/问题清单.md` P-04）：

- `shoulder_hip_separation`：由「两线三维夹角」改为「两线在水平面 xz 的方位角差（0–180°）」，剔除俯仰/侧倾混入；
- `swing_arc`：由「水平面方位角序列 `unwrap` 后极差」改为「水平面方位角序列最大张角（0–180°，单位向量最小点积求解）」，避免 ±π 换行处累积。

## 二、`features.csv` 列说明

| 列 | 含义 |
| --- | --- |
| `sample_id` | 样本编号 F01–F18 |
| `file_name` | 对应 mp4 文件名 |
| `subject_id` | 出镜人代号（P2 / P3 暂定） |
| `label` | 中文标签（优秀 / 良好 / 待改进），与 `labels.csv` 一致 |
| `label_en` | 给 `rules.calibrate` 用的英文标签映射：优秀→good、良好→ok、待改进→poor |
| `swing_arc` | 挥拍扫掠角（度，0–180） |
| `elbow_change` | 肘关节伸展变化量（度） |
| `hip_shoulder_sep` | 击球时刻肩髋分离角（度） |
| `rotation_amp` | 转体幅度（度） |
| `stability` | 角度序列平滑度（0–1） |
| `impact_frame` | 击球帧（右腕速度峰值帧，0-based） |
| `frames` | 该片段总帧数 |
| `fps` | 视频帧率 |
| `valid_frames` | 检出 33 个关键点的有效帧数 |

## 三、本次重算结果摘要（2026-12-27）

- 18 段全部完成提取，`valid_frames == frames`（无整帧丢点）；帧数 42–105，fps 30；时长 1.4–3.5s。
- 类别分布：待改进 12（poor）、良好 5（ok）、优秀 1（good），与 `labels.csv` 一致。
- 各特征取值范围：

| 特征 | 最小值 | 最大值 | 与旧版（2026-12-21）对比 |
| --- | --- | --- | --- |
| `swing_arc` | 12.16（F08） | 179.99（F18） | 旧版 3 段 >180°（190.85/193.76/218.26）已消失，上限收敛到 180° |
| `elbow_change` | 13.18（F07） | 122.98（F13） | 基本不变 |
| `hip_shoulder_sep` | 0.09（F13） | 3.66（F10） | 旧版 0.11–4.78°，仍为个位数 |
| `rotation_amp` | 1.77（F07） | 23.78（F13） | 旧版 1.23–23.79°，量级不变 |
| `stability` | 0.8441（F07） | 0.9487（F09） | 略有下降，仍全部高于初始阈值 0.78 |

需要 A/B 注意的现象（仅记录，不擅自改算法或标签）：

1. **`swing_arc` 超过 180° 的问题已修**，但新口径在 180° 处饱和：F10（待改进）179.97、F16（良好）179.97、F18（良好）179.99、F13（良好）177.05，彼此无法区分；而唯一「优秀」F17 只有 85.2。是素材本身如此，还是「最大张角」定义在接近 180° 时区分度不足，请 A 判断。
2. **转体类特征仍偏小**：`hip_shoulder_sep` 0.09–3.66°、`rotation_amp` 1.77–23.78°，仍远低于初始阈值 30° / 32°，说明改动只解决了坐标口径/累积误差，未改变量级；这批素材本身转体是否就这么小，需要 A 确认。
3. **`stability` 区分度低**：18 段全部 0.8441–0.9487，均高于初始阈值 0.78；标定后该阈值为 good+ok 组 P25（约 0.88），仍有约半数样本由其决定，需留意。

## 四、给 B 的标定输入约定

`features.csv` 每行可直接转成 `rules.calibrate(feature_rows, labels)` 的输入：

- `feature_rows`：每行取 `swing_arc / elbow_change / hip_shoulder_sep / rotation_amp / stability` 五个键组成的 dict；
- `labels`：对应行的 `label_en`（good / ok / poor）。

用本版 `features.csv` 试跑 `rules.calibrate`（2026-12-27，只读预览，未写回 `thresholds.json`）的结果：

- `swing_arc 50.79`、`elbow_change 46.46`、`hip_shoulder_sep 0.2475`、`rotation_amp 2.99`、`stability 0.8804`；
- 5 条 warnings，均为「优秀样本不足 5 条，达标线改用 good+ok 组的 P25」。

由于优秀组只有 1 条，请不要把该结果当作充分标定，报告中需写明样本限制。
