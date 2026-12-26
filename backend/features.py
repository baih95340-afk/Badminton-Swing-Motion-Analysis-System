"""特征提取层：MediaPipe 关键点序列 -> 量化特征。

职责边界（项目硬规则）：
- 只做特征计算，不做达标判定；阈值/权重在 thresholds.json，由 rules.py 读取。
- 不 import cv2，只依赖 math + numpy，保证可单独 import 与单测；Python 3.8 兼容。
- 特征键固定：swing_arc / elbow_change / hip_shoulder_sep / rotation_amp /
  stability / impact_frame。改名需先通知 A/B/C。

计算口径（A 负责定义，写在这里便于团队 review）：
- 关键点索引遵循 MediaPipe Pose 33 与任务卡：左肩 11 右肩 12 / 左肘 13 右肘 14 /
  左腕 15 右腕 16 / 左髋 23 右髋 24。只处理右手正手（用 12/14/16）。
- shoulder_hip_separation：右肩-左肩 与 右髋-左髋 两条线在水平面 xz 的
  方位角差（0-180 度，绕竖直轴 y），剔除俯仰/侧倾混入；z/x 尺度仍影响该角。
- swing_arc：右前臂（肘->腕）方向向量在水平面 xz 的方位角序列最大张角
  （0-180 度），用单位向量最小点积求解，不受 +/-pi 换行抖动累积影响。
- elbow_change：右肘角（肩-肘-腕）序列极差；引拍弯曲、击球伸展。
- rotation_amp：肩髋分离角序列极差；hip_shoulder_sep：击球帧处的分离角。
- impact_frame：右腕速度峰值帧；stability：角度序列二阶抖动/动态范围，1 为平滑。
- 无效帧（关键点含 nan）不参与计算，series 对应位置输出 None。

运行自测：cd backend && python features.py
"""

import math

import numpy as np

# MediaPipe Pose 33 关键点索引（不要用硬编码下标散落在代码里）
L_SHOULDER, R_SHOULDER = 11, 12
L_ELBOW, R_ELBOW = 13, 14
L_WRIST, R_WRIST = 15, 16
L_HIP, R_HIP = 23, 24

NUM_LANDMARKS = 33
# 计算所必需的点：少任意一个则该帧视为无效
REQUIRED = (L_SHOULDER, R_SHOULDER, R_ELBOW, R_WRIST, L_HIP, R_HIP)

FEATURE_KEYS = (
    "swing_arc",
    "elbow_change",
    "hip_shoulder_sep",
    "rotation_amp",
    "stability",
    "impact_frame",
)


# ---------------------------------------------------------------------------
# 基础几何：被上层函数复用，避免各写一套
# ---------------------------------------------------------------------------
def angle_between_vectors(v1, v2):
    """两向量夹角，返回 0-180 度；含 z 的三维向量直接参与计算。

    退化（零向量/非法值）返回 nan，由调用方按无效帧处理。
    不做任何取反：取反会把 30 度算成 150 度。
    """
    a = np.asarray(v1, dtype=float)
    b = np.asarray(v2, dtype=float)
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na == 0.0 or nb == 0.0 or not (np.isfinite(na) and np.isfinite(nb)):
        return float("nan")
    cosang = float(np.dot(a, b) / (na * nb))
    cosang = max(-1.0, min(1.0, cosang))  # 浮点误差保护
    return math.degrees(math.acos(cosang))


def _azimuth_xz_vec(vec):
    """水平面 xz 向量的方位角（弧度）；零向量或非法值返回 nan。"""
    dx, dz = float(vec[0]), float(vec[2])
    if not (math.isfinite(dx) and math.isfinite(dz)) or (dx == 0.0 and dz == 0.0):
        return float("nan")
    return math.atan2(dz, dx)


def shoulder_hip_separation(landmarks):
    """单帧肩髋分离角：右肩-左肩 与 右髋-左髋 在水平面 xz 的方位角差（度，0-180）。

    只绕竖直轴 y 计转体，剔除俯仰/侧倾混入（z/x 尺度仍影响方位角）；不取反。
    输入 landmarks: np.ndarray (33, 3)；返回 float。
    验收：两线平行返回 0，垂直返回 90（误差 < 0.01）。
    """
    lm = np.asarray(landmarks, dtype=float)
    if lm.shape != (NUM_LANDMARKS, 3):
        raise ValueError("单帧关键点形状应为 (33, 3)，收到 " + str(lm.shape))
    a = _azimuth_xz_vec(lm[R_SHOULDER] - lm[L_SHOULDER])
    b = _azimuth_xz_vec(lm[R_HIP] - lm[L_HIP])
    if not (math.isfinite(a) and math.isfinite(b)):
        return float("nan")
    diff = abs(math.degrees(a - b)) % 360.0
    return 360.0 - diff if diff > 180.0 else diff


def elbow_angle(landmarks):
    """单帧右肘角（肩 12 - 肘 14 - 腕 16），肘为顶点；伸直趋于 180。"""
    lm = np.asarray(landmarks, dtype=float)
    upper = lm[R_SHOULDER] - lm[R_ELBOW]
    fore = lm[R_WRIST] - lm[R_ELBOW]
    return angle_between_vectors(upper, fore)


def _azimuth_xz(landmarks):
    """单帧右前臂（肘->腕）在水平面 xz 的方位角（弧度），用于扫掠角。"""
    lm = np.asarray(landmarks, dtype=float)
    fore = lm[R_WRIST] - lm[R_ELBOW]
    dx, dz = float(fore[0]), float(fore[2])
    if not (math.isfinite(dx) and math.isfinite(dz)) or (dx == 0.0 and dz == 0.0):
        return float("nan")
    return math.atan2(dz, dx)


# ---------------------------------------------------------------------------
# 序列层：处理 nan 无效帧
# ---------------------------------------------------------------------------
def _valid_mask(landmarks):
    """返回 bool 数组：该帧所需关键点全部有限才为 True。"""
    pts = landmarks[:, list(REQUIRED), :]
    return np.all(np.isfinite(pts), axis=(1, 2))


def _frame_series(landmarks, fn):
    """对每帧调用 fn(单帧)->float；无效帧或 fn 返回 nan 时记为 nan。"""
    mask = _valid_mask(landmarks)
    out = np.full(len(landmarks), np.nan, dtype=float)
    for i in range(len(landmarks)):
        if mask[i]:
            out[i] = fn(landmarks[i])
    return out, mask


def _wrist_speed(landmarks, fps, mask):
    """右腕逐帧位移速度（归一化坐标/秒）；相邻帧任一无效则不跨帧计算。"""
    speed = np.full(len(landmarks), np.nan, dtype=float)
    pos = landmarks[:, R_WRIST, :]
    for i in range(1, len(landmarks)):
        if mask[i] and mask[i - 1]:
            speed[i] = float(np.linalg.norm(pos[i] - pos[i - 1])) * float(fps)
    return speed


def _smoothness(seq):
    """平滑度：1/(1+二阶抖动/动态范围)，无硬编码阈值，1 为完全平滑。"""
    seq = np.asarray(seq, dtype=float)
    seq = seq[np.isfinite(seq)]
    if len(seq) < 3:
        return 1.0
    jitter = float(np.mean(np.abs(np.diff(seq, n=2))))
    span = float(np.max(seq) - np.min(seq))
    if span <= 0.0:
        return 1.0
    return 1.0 / (1.0 + jitter / span)


def _azimuth_span(az_valid):
    """方位角序列在水平面内的最大张角（度，0-180），无 unwrap 累积误差。

    映射到单位圆后取两两单位向量点积的最小值；分块计算避免 6000 帧大矩阵。
    """
    u = np.stack([np.cos(az_valid), np.sin(az_valid)], axis=1)
    min_dot = 1.0
    for start in range(0, len(u), 512):
        block = u[start:start + 512].dot(u.T)
        min_dot = min(min_dot, float(np.min(block)))
    return math.degrees(math.acos(max(-1.0, min(1.0, min_dot))))


def _range(values):
    values = np.asarray(values, dtype=float)
    values = values[np.isfinite(values)]
    if len(values) == 0:
        return float("nan")
    return float(np.max(values) - np.min(values))


def _to_list(values):
    """numpy 序列 -> JSON 安全列表：nan 转 None。"""
    return [None if not math.isfinite(float(v)) else round(float(v), 4) for v in values]


# ---------------------------------------------------------------------------
# 对外入口
# ---------------------------------------------------------------------------
def analyze(landmarks, fps=30):
    """关键点序列 -> 特征字典。

    输入 landmarks: np.ndarray (T, 33, 3)，含 nan 的帧按无效帧跳过；fps > 0。
    输出键固定，含 meta 与 series，供 app.py 直接构造响应。
    有效帧不足 2 帧时抛 ValueError（app.py 捕获为 analyze_failed）。
    """
    lm = np.asarray(landmarks, dtype=float)
    if lm.ndim != 3 or lm.shape[1] != NUM_LANDMARKS or lm.shape[2] != 3:
        raise ValueError("landmarks 形状应为 (T, 33, 3)，收到 " + str(lm.shape))
    frames = lm.shape[0]
    if frames < 2:
        raise ValueError("至少需要 2 帧")
    try:
        fps = float(fps)
    except (TypeError, ValueError):
        raise ValueError("fps 必须是正数")
    if not math.isfinite(fps) or fps <= 0.0:
        raise ValueError("fps 必须是正数")

    elbow, mask = _frame_series(lm, elbow_angle)
    sep, _ = _frame_series(lm, shoulder_hip_separation)
    az, _ = _frame_series(lm, _azimuth_xz)
    speed = _wrist_speed(lm, fps, mask)

    if int(np.sum(mask)) < 2:
        raise ValueError("有效帧少于 2 帧，无法计算特征")

    # 扫掠角：水平面方位角最大张角，避免 +/-pi 处 unwrap 抖动累积成 360 度
    az_valid = az[np.isfinite(az)]
    swing_arc = _azimuth_span(az_valid) if len(az_valid) >= 2 else float("nan")

    # 击球帧 = 腕速度峰值；全无效时退化到第一个有效帧
    if np.all(np.isnan(speed)):
        impact_frame = int(np.flatnonzero(mask)[0])
    else:
        impact_frame = int(np.nanargmax(speed))

    features = {
        "swing_arc": round(swing_arc, 2),
        "elbow_change": round(_range(elbow), 2),
        "hip_shoulder_sep": round(float(sep[impact_frame]), 2),
        "rotation_amp": round(_range(sep), 2),
        "stability": round(
            (_smoothness(elbow) + _smoothness(sep)) / 2.0, 4
        ),
        "impact_frame": impact_frame,
        "meta": {
            "frames": int(frames),
            "duration_sec": round(frames / fps, 4),
        },
        "series": {
            "elbow": _to_list(elbow),
            "shoulder_hip": _to_list(sep),
            "wrist_speed": _to_list(speed),
        },
    }
    return features


# ---------------------------------------------------------------------------
# 自测：合成一段可复现的挥拍关键点（非真实样本，仅验证算法链路）
# ---------------------------------------------------------------------------
def _synthesize_swing(frames=60, fps=30):
    """构造水平面挥拍：前臂方位角扫约 110 度，转体峰值在中段。"""
    lm = np.full((frames, NUM_LANDMARKS, 3), np.nan, dtype=float)
    shoulder = np.array([0.60, 0.45, 0.00])
    lm[:, L_SHOULDER] = [0.40, 0.45, 0.00]
    lm[:, R_SHOULDER] = shoulder

    lu = 0.12  # 上臂长
    lf = 0.13  # 前臂长
    beta = math.radians(-55.0)  # 上臂水平朝向（固定）
    elbow = shoulder + lu * np.array([math.cos(beta), 0.0, math.sin(beta)])

    mid = (frames - 1) / 2.0
    for i in range(frames):
        t = i / float(frames - 1)
        # 前臂方位角：-55 -> +55 度，用 smoothstep 使中段角速度最大，
        # 于是腕速峰、击球帧、转体峰落在同一时刻（贴合真实挥拍）
        s = t * t * (3.0 - 2.0 * t)
        alpha = math.radians(-55.0 + 110.0 * s)
        lm[i, R_ELBOW] = elbow
        lm[i, R_WRIST] = elbow + lf * np.array(
            [math.cos(alpha), 0.0, math.sin(alpha)]
        )
        # 髋线相对 x 轴旋转 phi，峰值在中段约 42 度
        phi = math.radians(8.0 + 34.0 * math.exp(-((i - mid) / (frames / 4.0)) ** 2))
        hip_c = np.array([0.50, 0.65, 0.00])
        hip_dir = np.array([math.cos(phi), 0.0, math.sin(phi)])
        lm[i, L_HIP] = hip_c - 0.07 * hip_dir
        lm[i, R_HIP] = hip_c + 0.07 * hip_dir
        lm[i, L_ELBOW] = [0.32, 0.56, 0.0]  # 非必需点，仅填充
        lm[i, L_WRIST] = [0.26, 0.66, 0.0]

    # 模拟两帧关键点丢失，验证无效帧处理（腕点置 nan）
    lm[5, R_WRIST] = np.nan
    lm[6, R_WRIST] = np.nan
    return lm, fps


def _self_test():
    # 1) 基础夹角
    assert abs(angle_between_vectors([1, 0, 0], [1, 0, 0])) < 0.01
    assert abs(angle_between_vectors([1, 0, 0], [0, 1, 0]) - 90.0) < 0.01

    # 2) 肩髋分离：平行 0、垂直 90、30 度不取反成 150
    frame = np.full((NUM_LANDMARKS, 3), np.nan, dtype=float)
    frame[L_SHOULDER] = [0.4, 0.45, 0.0]
    frame[R_SHOULDER] = [0.6, 0.45, 0.0]  # 肩线沿 x
    frame[L_HIP] = [0.43, 0.65, 0.0]
    frame[R_HIP] = [0.57, 0.65, 0.0]  # 髋线沿 x -> 平行
    assert abs(shoulder_hip_separation(frame) - 0.0) < 0.01
    frame[L_HIP] = [0.50, 0.65, 0.00]
    frame[R_HIP] = [0.50, 0.65, 0.14]  # 髋线纯 z -> 垂直
    assert abs(shoulder_hip_separation(frame) - 90.0) < 0.01
    angle30 = math.radians(30.0)
    frame[R_HIP] = frame[L_HIP] + [0.14 * math.cos(angle30), 0.0, 0.14 * math.sin(angle30)]
    sep = shoulder_hip_separation(frame)
    assert abs(sep - 30.0) < 0.01, sep  # 不是 150

    # 2b) 转体口径：水平面 30 度不随髋线俯仰改变
    yaw = math.radians(30.0)
    for pitch_deg in (0.0, 20.0, 40.0):
        p = math.radians(pitch_deg)
        d = np.array([math.cos(yaw) * math.cos(p), math.sin(p),
                      math.sin(yaw) * math.cos(p)])
        frame[L_HIP] = np.array([0.50, 0.65, 0.00]) - 0.07 * d
        frame[R_HIP] = np.array([0.50, 0.65, 0.00]) + 0.07 * d
        assert abs(shoulder_hip_separation(frame) - 30.0) < 0.01, pitch_deg

    # 2c) 扫掠角：+/-pi 附近来回穿越不产生 360 度累积
    az_case = np.radians(np.array([0.0, 170.0, 179.0, -179.0, 0.0]))
    assert _azimuth_span(az_case) <= 180.01

    # 3) analyze 结构化输出 + 确定性 + 无效帧
    lm, fps = _synthesize_swing()
    f1 = analyze(lm, fps=fps)
    f2 = analyze(lm, fps=fps)
    assert f1 == f2, "同输入必须得到完全一致的结果"
    for key in FEATURE_KEYS:
        assert key in f1, key
    assert set(f1["series"]) == {"elbow", "shoulder_hip", "wrist_speed"}
    assert f1["meta"]["frames"] == lm.shape[0]
    assert abs(f1["meta"]["duration_sec"] - lm.shape[0] / fps) < 0.01
    assert 0.0 <= f1["stability"] <= 1.0
    assert 0 <= f1["impact_frame"] < lm.shape[0]
    assert f1["series"]["elbow"][5] is None  # 无效帧
    assert f1["swing_arc"] > 0 and f1["elbow_change"] > 0
    assert f1["hip_shoulder_sep"] > 0 and f1["rotation_amp"] > 0

    print("swing_arc       =", f1["swing_arc"])
    print("elbow_change    =", f1["elbow_change"])
    print("hip_shoulder_sep=", f1["hip_shoulder_sep"])
    print("rotation_amp    =", f1["rotation_amp"])
    print("stability       =", f1["stability"])
    print("impact_frame    =", f1["impact_frame"])
    print("self-test passed")


if __name__ == "__main__":
    _self_test()
