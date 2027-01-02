"""姿态估计层：视频 -> 关键点序列；并提供联调用的合成挥拍样本。

职责边界（项目硬规则）：
- 只产出 (T, 33, 3) 关键点，不做特征计算、不做判定；特征在 features.py，阈值在 thresholds.json。
- 顶层只依赖 numpy + 标准库：cv2 / mediapipe 全部延迟导入，保证 app.py 能 import 本模块、
  且 MediaPipe 缺失时能走 degraded 降级（而不是在 import 阶段崩掉）。
- 不 import cv2 于顶层（算法层可单测）；Python 3.8 兼容；单文件 <= 400 行。

app.py 的调用契约（签名已定死，不可改）：
- NUM_LANDMARKS = 33
- BackendUnavailable：MediaPipe / cv2 不可用异常
- PoseEstimator()：支持 with；._kind ∈ {"legacy", "tasks", "unavailable"}；.close()；
  .extract_from_video(path) -> (landmarks (T,33,3), fps int)
- synthesize_swing(quality="good"|"ok"|"poor") -> (landmarks (T,33,3), fps int)
- .last_meta：最近一次 extract_from_video 的输入质量元数据
  （frames / mean_brightness / max_people / multi_frames），供上层做暗光、多人提示。

计算口径说明：
- MediaPipe 归一化坐标 x,y ∈ [0,1]，z 为相对深度；丢失关键点用 nan（不补 0）。
- 构造时只探测后端、不加载模型：health 接口据此报告后端状态；真正读取视频时
  若后端或模型不可用才抛 BackendUnavailable，由 app.py 标记 degraded 并降级合成数据。
- tasks 后端模型来源（按优先级）：model_asset_path 参数、环境变量 POSE_TASK_MODEL、
  与本文件同目录的 pose_landmarker.task。app.py 无参构造，故需提供后两者之一。
- synthesize_swing 的幅度参数是「合成动作的形状」，用于生成三档样例，不是评分阈值；
  评分阈值只在 thresholds.json。注意：demo 档位依赖当前阈值，B 重新标定后需同步复核。

运行自测：cd backend && python pose_estimator.py
"""

import math
import os
import threading

import numpy as np

NUM_LANDMARKS = 33
_DEFAULT_FPS = 30

# MediaPipe Pose 33 关键点索引（与 features.py、任务卡保持一致）
L_SHOULDER, R_SHOULDER = 11, 12
L_ELBOW, R_ELBOW = 13, 14
L_WRIST, R_WRIST = 15, 16
L_HIP, R_HIP = 23, 24


class BackendUnavailable(RuntimeError):
    """姿态估计后端（cv2 / MediaPipe）不可用；app.py 捕获后降级到合成数据。"""


_DEFAULT_MODEL_NAME = "pose_landmarker.task"
# 多人入镜检测：独立检测器 num_poses=2，每 _PEOPLE_CHECK_STRIDE 帧抽样一次；
# 主链路仍用 num_poses=1，保证特征与历史结果不变。
_MAX_POSES = 2
_PEOPLE_CHECK_STRIDE = 5


def _ascii_model_path(path):
    """Windows 下 MediaPipe 打不开非 ASCII 路径：复制到临时目录再加载。"""
    if os.name != "nt" or str(path).isascii():
        return path
    import hashlib, shutil, tempfile
    name = "pose_%s.task" % hashlib.md5(path.encode("utf-8")).hexdigest()[:10]
    dst = os.path.join(tempfile.gettempdir(), name)
    if not os.path.isfile(dst) or os.path.getsize(dst) != os.path.getsize(path):
        shutil.copyfile(path, dst)
    return dst


class PoseEstimator:
    """封装 MediaPipe Pose。构造便宜、不加载模型，close() 释放资源。"""

    def __init__(self, model_asset_path=None):
        self._model_asset_path = model_asset_path
        self._mp = None
        self._pose = None
        self._import_error = None
        self._kind = "legacy"  # 声明目标后端，符合 health 接口的 legacy/tasks 约定
        # 最近一次 extract_from_video 的输入质量元数据（亮度、同框人数），
        # 供 app.py 判断画面过暗 / 多人入镜；不参与特征与评分。
        self.last_meta = {
            "frames": 0,
            "mean_brightness": None,
            "max_people": 0,
            "multi_frames": 0,
        }
        self._probe()

    def _probe(self):
        """探测 MediaPipe 是否可用、属于 legacy 还是 tasks 后端。

        导入阶段任何异常都只记录、不抛出：health 接口据此报告后端状态，
        真正读取视频时才由 extract_from_video 抛 BackendUnavailable。
        """
        try:
            import mediapipe as mp
        except Exception as exc:  # 含 ImportError 及原生依赖加载失败
            self._mp = None
            self._import_error = exc
            self._kind = "unavailable"
            return
        self._mp = mp
        self._import_error = None
        solutions = getattr(mp, "solutions", None)
        if solutions is not None and getattr(solutions, "pose", None) is not None:
            self._kind = "legacy"
        elif hasattr(getattr(getattr(mp, "tasks", None), "vision", None), "PoseLandmarker"):
            self._kind = "tasks"
        else:
            self._mp = None
            self._kind = "unavailable"
            self._import_error = RuntimeError(
                "MediaPipe 未暴露 legacy Pose 或 tasks PoseLandmarker"
            )

    def _resolve_task_model(self):
        """确定 tasks 模型路径（Windows 中文路径自动转临时英文路径）；缺失时报错。"""
        here = os.path.dirname(os.path.abspath(__file__))
        explicit = self._model_asset_path
        if explicit:
            if not os.path.isfile(explicit):
                raise BackendUnavailable("指定的 tasks 模型不存在：" + str(explicit))
            return _ascii_model_path(os.path.abspath(explicit))
        for path in (os.environ.get("POSE_TASK_MODEL"),
                     os.path.join(here, _DEFAULT_MODEL_NAME)):
            if path and os.path.isfile(path):
                return _ascii_model_path(os.path.abspath(path))
        raise BackendUnavailable(
            "tasks 后端缺少 .task 模型文件：请通过 model_asset_path 传入、"
            "设置环境变量 POSE_TASK_MODEL，或将 " + _DEFAULT_MODEL_NAME + " 放在 " + here
        )

    @property
    def kind(self):
        return self._kind

    def close(self):
        if self._pose is not None:
            try:
                closer = getattr(self._pose, "close", None)
                if closer is not None:
                    closer()
            finally:
                self._pose = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def extract_from_video(self, video_path):
        """读取视频逐帧跑姿态估计，返回 (landmarks (T,33,3), fps)。

        cv2 / mediapipe 均在此处延迟导入。后端或模型不可用时抛 BackendUnavailable，
        交由 app.py 标记 degraded 并降级合成数据。
        """
        if self._mp is None:
            reason = str(self._import_error) if self._import_error is not None else "未安装或缺少可用后端"
            raise BackendUnavailable("MediaPipe 不可用，无法进行真实姿态估计：" + reason)
        try:
            import cv2
        except ImportError as exc:
            raise BackendUnavailable("OpenCV 未安装，无法读取视频：" + str(exc))

        model_path = self._resolve_task_model() if self._kind == "tasks" else None
        cap = cv2.VideoCapture(str(video_path))
        if not cap.isOpened():
            raise ValueError("视频无法打开：" + str(video_path))
        raw_fps = cap.get(cv2.CAP_PROP_FPS)
        fps = int(round(raw_fps)) if raw_fps and raw_fps > 0 else _DEFAULT_FPS

        frames = []
        brightness = []
        max_people = 0
        multi_frames = 0
        checked = 0
        pose = None
        crowd = None
        timestamp_ms = 0
        crowd_ts = 0
        frame_index = 0
        try:
            if self._kind == "legacy":
                pose = self._mp.solutions.pose.Pose(
                    static_image_mode=False,
                    model_complexity=1,
                    min_detection_confidence=0.5,
                    min_tracking_confidence=0.5,
                )
            else:
                vision = self._mp.tasks.vision
                try:
                    pose = vision.PoseLandmarker.create_from_options(
                        vision.PoseLandmarkerOptions(
                            base_options=self._mp.tasks.BaseOptions(
                                model_asset_path=model_path
                            ),
                            running_mode=vision.RunningMode.VIDEO,
                            num_poses=1,
                        )
                    )
                    # 第二个检测器只做多人抽样，不参与主目标关键点
                    crowd = vision.PoseLandmarker.create_from_options(
                        vision.PoseLandmarkerOptions(
                            base_options=self._mp.tasks.BaseOptions(
                                model_asset_path=model_path
                            ),
                            running_mode=vision.RunningMode.VIDEO,
                            num_poses=_MAX_POSES,
                        )
                    )
                except Exception as exc:
                    raise BackendUnavailable("tasks 模型加载失败：" + str(exc))

            while True:
                ok, frame = cap.read()
                if not ok:
                    break
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                # 逐帧平均亮度（0–255），只做输入质量判断，不参与特征计算
                brightness.append(float(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY).mean()))
                if self._kind == "legacy":
                    result = pose.process(rgb)
                    detected = getattr(result, "pose_landmarks", None)
                    lm = detected.landmark if detected is not None else None
                else:
                    # VIDEO 模式要求时间戳单调递增，用帧号/帧率换算毫秒
                    cur_ms = int(round(frame_index * 1000.0 / fps))
                    timestamp_ms = max(cur_ms, timestamp_ms + 1)
                    mp_image = self._mp.Image(
                        image_format=self._mp.ImageFormat.SRGB, data=rgb
                    )
                    result = pose.detect_for_video(mp_image, timestamp_ms)
                    # Python 版字段为 pose_landmarks；兼容未来版本的 landmarks
                    poses = getattr(result, "pose_landmarks", None) or getattr(result, "landmarks", None) or []
                    lm = poses[0] if poses else None
                    if crowd is not None and frame_index % _PEOPLE_CHECK_STRIDE == 0:
                        crowd_ts = max(cur_ms, crowd_ts + 1)
                        crow = crowd.detect_for_video(mp_image, crowd_ts)
                        n_people = len(getattr(crow, "pose_landmarks", None) or getattr(crow, "landmarks", None) or [])
                        max_people = max(max_people, n_people)
                        checked += 1
                        if n_people > 1:
                            multi_frames += 1
                if lm is not None and len(lm) == NUM_LANDMARKS:
                    frames.append(
                        np.asarray([[p.x, p.y, p.z] for p in lm], dtype=float)
                    )
                else:
                    frames.append(np.full((NUM_LANDMARKS, 3), np.nan, dtype=float))
                frame_index += 1
        finally:
            cap.release()
            # 本机 MediaPipe 1.5.0 的 close() 会阻塞约 40s（线程回收），放后台线程避免卡住接口
            for obj in (pose, crowd):
                if obj is not None:
                    threading.Thread(target=obj.close, daemon=True).start()

        if not frames:
            raise ValueError("视频中没有可读取的帧：" + str(video_path))
        self.last_meta = {
            "frames": len(frames),
            "mean_brightness": round(sum(brightness) / len(brightness), 1)
            if brightness
            else None,
            "max_people": max_people,
            "multi_frames": multi_frames,
            "people_check_frames": checked,
        }
        return np.stack(frames, axis=0), fps


# ---------------------------------------------------------------------------
# 合成挥拍样本：三档联调用，确定性、可复现，不依赖 cv2 / MediaPipe
# ---------------------------------------------------------------------------
# 形状参数（非评分阈值）：alpha_span=前臂扫掠度，phi_peak=转体峰度，phi_base=起始转体。
# good 全达标；ok 幅度达标、转体不足；poor 幅度与转体都不足、仅稳定性达标。
_QUALITY_SHAPES = {
    "good": {"alpha_span": 110.0, "phi_peak": 42.0, "phi_base": 8.0},
    "ok": {"alpha_span": 110.0, "phi_peak": 22.0, "phi_base": 6.0},
    "poor": {"alpha_span": 50.0, "phi_peak": 12.0, "phi_base": 5.0},
}


def synthesize_swing(quality="good", frames=90, fps=_DEFAULT_FPS):
    """生成一段右手正手挥拍关键点 (T,33,3) 与 fps。

    quality ∈ {good, ok, poor}；同参数两次调用结果完全一致（可复现）。
    前臂方位角用 smoothstep 使腕速峰落在中段，对齐击球帧；肩髋分离角峰值同在中段。
    """
    if quality not in _QUALITY_SHAPES:
        raise ValueError(
            "quality 必须是 good/ok/poor 之一，收到：" + str(quality)
        )
    frames = int(frames)
    if frames < 2:
        raise ValueError("frames 至少为 2")
    fps = int(fps)
    if fps <= 0:
        fps = _DEFAULT_FPS

    shape = _QUALITY_SHAPES[quality]
    half = shape["alpha_span"] / 2.0
    peak = shape["phi_peak"]
    base = shape["phi_base"]

    lm = np.full((frames, NUM_LANDMARKS, 3), np.nan, dtype=float)

    shoulder = np.array([0.60, 0.45, 0.00])  # 右肩固定
    beta = math.radians(-55.0)  # 上臂水平朝向（固定）
    lu, lf = 0.12, 0.13  # 上臂、前臂长
    elbow = shoulder + lu * np.array([math.cos(beta), 0.0, math.sin(beta)])

    lm[:, L_SHOULDER] = [0.40, 0.45, 0.00]
    lm[:, R_SHOULDER] = shoulder
    lm[:, R_ELBOW] = elbow
    lm[:, L_ELBOW] = [0.32, 0.56, 0.00]
    lm[:, L_WRIST] = [0.26, 0.66, 0.00]

    mid = (frames - 1) / 2.0
    for i in range(frames):
        t = i / float(frames - 1)
        s = t * t * (3.0 - 2.0 * t)  # smoothstep：中段角速度最大
        alpha = math.radians(-half + shape["alpha_span"] * s)
        lm[i, R_WRIST] = elbow + lf * np.array(
            [math.cos(alpha), 0.0, math.sin(alpha)]
        )

        phi = math.radians(base + (peak - base) * math.exp(-((i - mid) / (frames / 4.0)) ** 2))
        hip_c = np.array([0.50, 0.65, 0.00])
        hip_dir = np.array([math.cos(phi), 0.0, math.sin(phi)])
        lm[i, L_HIP] = hip_c - 0.07 * hip_dir
        lm[i, R_HIP] = hip_c + 0.07 * hip_dir

    return lm, fps


# ---------------------------------------------------------------------------
# 自测：不依赖 cv2 / MediaPipe，验证接口契约、确定性与降级路径
# ---------------------------------------------------------------------------
def _self_test():
    assert NUM_LANDMARKS == 33
    assert issubclass(BackendUnavailable, Exception)

    # 1) 三档形状、确定性
    out = {}
    for quality in ("good", "ok", "poor"):
        lm, fps = synthesize_swing(quality)
        lm2, fps2 = synthesize_swing(quality)
        assert lm.shape == (90, 33, 3), lm.shape
        assert fps == _DEFAULT_FPS == fps2
        assert np.array_equal(lm, lm2, equal_nan=True), quality + " 必须可复现"
        assert not np.isnan(lm[:, R_WRIST, :]).any(), quality + " 右腕不应缺失"
        out[quality] = lm

    # 2) 幅度单调：good/poor 的腕轨迹跨度应有明显差异（用形状本身验证，不碰阈值）
    def wrist_span(lm):
        w = lm[:, R_WRIST, :]
        return float(np.max(w[:, 0]) - np.min(w[:, 0]))

    assert wrist_span(out["good"]) > wrist_span(out["poor"])

    # 3) 降级路径：无 MediaPipe 时构造成功，真正读视频才抛 BackendUnavailable
    est = PoseEstimator()
    kind = est._kind
    assert kind in ("legacy", "tasks", "unavailable"), kind
    if est._mp is None:  # 本环境未装 mediapipe
        try:
            est.extract_from_video("dummy.mp4")
            raise AssertionError("应抛 BackendUnavailable")
        except BackendUnavailable:
            pass
    with PoseEstimator() as ctx:
        assert isinstance(ctx, PoseEstimator)
    est.close()

    # 4) tasks 模型路径：显式不存在的模型必须抛 BackendUnavailable（含可操作提示）
    est2 = PoseEstimator(model_asset_path="/nonexistent/pose_landmarker.task")
    try:
        est2._resolve_task_model()
        raise AssertionError("应抛 BackendUnavailable")
    except BackendUnavailable as exc:
        assert ".task" in str(exc), str(exc)
    try:
        est2.extract_from_video("dummy.mp4")
        raise AssertionError("应抛 BackendUnavailable")
    except BackendUnavailable:
        pass
    est2.close()

    print("kind =", kind, "| mediapipe =", est._mp is not None)
    for quality in ("good", "ok", "poor"):
        print(quality, "shape =", out[quality].shape)
    print("self-test passed")


if __name__ == "__main__":
    _self_test()
