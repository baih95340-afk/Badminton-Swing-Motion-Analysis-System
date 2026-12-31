"""Flask 接口层。

四个接口，与团队约定一致：

    GET  /api/health     探活，同时告诉前端 MediaPipe 到底能不能用
    POST /api/analyze    上传视频（或请求 demo 数据）→ 返回逐帧特征与判定
    GET  /api/result     最近一次分析结果
    GET  /api/history    历史记录列表

设计要点：**MediaPipe 不可用时接口不崩**。
``/api/analyze`` 检测到后端缺失会降级到合成数据并在响应里标 ``degraded: true``，
这样 C 在没装 MediaPipe 的机器上照样能把界面调完，B 也能先把规则层测透。
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import numpy as np
from flask import Flask, jsonify, request
from werkzeug.utils import secure_filename

from features import analyze
from pose_estimator import NUM_LANDMARKS, BackendUnavailable, PoseEstimator, synthesize_swing
from rules import judge, load_thresholds
from storage import latest, list_records, save_record

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024  # 100 MB

ALLOWED_EXT = {".mp4", ".mov", ".avi", ".mkv", ".webm"}


@app.after_request
def add_cors_headers(response):
    """前后端分离部署时需要，开发期允许所有来源。"""
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return response


# ---------------------------------------------------------------------------
# 探活
# ---------------------------------------------------------------------------
@app.get("/api/health")
def health():
    probe = PoseEstimator()
    backend = probe._kind
    probe.close()
    thresholds = load_thresholds()
    return jsonify(
        {
            "status": "ok",
            "pose_backend": backend,
            "thresholds_loaded": bool(thresholds),
            # 返回完整配置对象：前端按 h.thresholds.features 读取达标线
            "thresholds": thresholds,
        }
    )


@app.errorhandler(BackendUnavailable)
def handle_backend_unavailable(exc):
    return jsonify({"error": "backend_unavailable", "message": str(exc)}), 503


# ---------------------------------------------------------------------------
# 分析
# ---------------------------------------------------------------------------
@app.post("/api/analyze")
def api_analyze():
    """接受两种输入：

    1. ``multipart/form-data`` 带 ``file`` 字段 —— 真实视频
    2. ``application/json`` ``{"demo": "good"|"ok"|"poor"}`` —— 合成数据，供联调
    """
    demo = None
    video_name = "未命名片段"
    tmp_path: Path | None = None
    degraded = False
    note = ""
    quality_meta = {}  # 真实视频的输入质量元数据（亮度/人数），demo 与降级路径为空

    if request.is_json and "demo" in (request.json or {}):
        demo = request.json.get("demo", "good")
        video_name = f"合成样本_{demo}"
    else:
        upload = request.files.get("file")
        if upload is None or not upload.filename:
            return jsonify({"error": "no_file", "message": "请先选择要分析视频文件"}), 400

        suffix = Path(upload.filename).suffix.lower()
        if suffix not in ALLOWED_EXT:
            return (
                jsonify(
                    {
                        "error": "unsupported_format",
                        "message": "仅支持 mp4 / mov / avi / mkv / webm 格式的视频",
                    }
                ),
                400,
            )

        video_name = secure_filename(upload.filename) or "upload.mp4"
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
        upload.save(tmp.name)
        tmp.close()
        tmp_path = Path(tmp.name)

    try:
        if demo:
            landmarks, fps = synthesize_swing(quality=demo)
            source = "synthetic"
        else:
            try:
                with PoseEstimator() as est:
                    landmarks, fps = est.extract_from_video(str(tmp_path))
                    quality_meta = dict(est.last_meta)
                source = "video"
            except BackendUnavailable as exc:
                # 降级：接口仍然给出结果，但明确标记，避免被当成真实分析
                landmarks, fps = synthesize_swing(quality="ok")
                source = "synthetic_fallback"
                degraded = True
                note = str(exc)

        # 先判有效帧数（与 /api/analyze_landmarks 一致）：空镜/遮挡等无人视频应返回 400 而非 500
        landmarks_arr = np.asarray(landmarks)
        valid_frames = int(np.sum(~np.isnan(landmarks_arr[:, 11, 0])))
        if valid_frames < 2:
            return (
                jsonify(
                    {
                        "error": "no_valid_frames",
                        "message": "未检测到人体，请确保全身入镜后重拍",
                    }
                ),
                400,
            )

        thresholds = load_thresholds()
        quality_cfg = thresholds.get("quality") or {}

        # 输入质量 1：画面过暗 —— 亮度来自 pose_estimator.last_meta，阈值在 thresholds.json
        brightness = quality_meta.get("mean_brightness")
        bright_min = quality_cfg.get("brightness_min")
        if brightness is not None and bright_min is not None:
            if float(brightness) < float(bright_min):
                return (
                    jsonify(
                        {
                            "error": "low_light",
                            "message": "画面过暗，无法稳定识别人体关键点，请补光后重拍",
                        }
                    ),
                    400,
                )

        try:
            features = analyze(landmarks, fps=fps)
        except ValueError as exc:
            return jsonify({"error": "analyze_failed", "message": str(exc)}), 400

        verdict = judge(features, thresholds)

        # 输入质量 2：多人入镜 —— 不阻断分析，只附提示（主目标取最清晰的一位）
        warnings = []
        checked = int(quality_meta.get("people_check_frames") or 0)
        multi_frames = int(quality_meta.get("multi_frames") or 0)
        ratio = float(quality_cfg.get("multi_min_ratio", 0.3))
        if checked > 0 and multi_frames / float(checked) >= ratio:
            warnings.append(
                "检测到多人入镜，本次仅分析画面中最清晰的一位；建议单人拍摄"
            )

        record_id = save_record(
            video_name=video_name,
            features=features,
            verdict=verdict,
            source=source,
        )

        return jsonify(
            _analysis_payload(
                record_id=record_id,
                source=source,
                degraded=degraded,
                note=note,
                video_name=video_name,
                fps=fps,
                features=features,
                verdict=verdict,
                warnings=warnings,
            )
        )
    finally:
        if tmp_path and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# 响应构造
# ---------------------------------------------------------------------------
def _analysis_payload(
    *,
    record_id: int,
    source: str,
    degraded: bool,
    note: str,
    video_name: str,
    fps: int,
    features: dict,
    verdict: dict,
    warnings=None,
) -> dict:
    """统一响应结构。

    `/api/analyze` 与 `/api/analyze_landmarks` 共用同一个构造函数，
    避免两个接口的字段慢慢漂移——前端也不用写两套解析。
    """
    return {
        "id": record_id,
        "source": source,
        "degraded": degraded,
        "note": note,
        "video": {
            "name": video_name,
            "fps": fps,
            "frames": features["meta"]["frames"],
            "duration_sec": features["meta"]["duration_sec"],
        },
        "features": {
            k: features[k]
            for k in (
                "swing_arc",
                "elbow_change",
                "hip_shoulder_sep",
                "rotation_amp",
                "stability",
                "impact_frame",
            )
        },
        "series": features["series"],
        "verdict": verdict,
        "warnings": list(warnings or []),
    }


def _landmarks_to_array(raw: list) -> np.ndarray:
    """前端传来的 JSON 关键点 → (T, 33, 3) 数组。

    JSON 里关键点丢失通常传 null，这里统一转成 nan，
    交给特征层按「无效帧」处理，而不是在这里补零——补零会被算成一个
    真实存在的躯干点，把角度全带偏。
    """
    frames = len(raw)
    out = np.full((frames, NUM_LANDMARKS, 3), np.nan, dtype=float)
    for i, frame in enumerate(raw):
        if not isinstance(frame, list):
            continue
        for j, pt in enumerate(frame[:NUM_LANDMARKS]):
            if isinstance(pt, (list, tuple)) and len(pt) >= 3:
                try:
                    out[i, j] = (float(pt[0]), float(pt[1]), float(pt[2]))
                except (TypeError, ValueError):
                    continue
    return out


# ---------------------------------------------------------------------------
# 实时模式：前端算关键点，后端算特征
# ---------------------------------------------------------------------------
@app.post("/api/analyze_landmarks")
def api_analyze_landmarks():
    """接收浏览器端跑 MediaPipe 得到的关键点，只做特征提取与判定。

    为什么这么分工：实时画面叠加骨架必须让姿态估计跑在浏览器里，
    否则要等整段视频传完才有结果，谈不上「实时」。
    但特征算法必须只有一份（Python），前后端各写一套的话，
    同一段动作会得出两个分数，联调时根本没法判断谁错了。

    请求体：
        {
          "landmarks": [[[x, y, z], ...33 个点], ...T 帧],
          "fps": 30,
          "video_name": "实时采集"
        }
    """
    payload = request.get_json(silent=True) or {}
    raw = payload.get("landmarks")

    if not isinstance(raw, list) or len(raw) < 2:
        return (
            jsonify({"error": "bad_landmarks", "message": "landmarks 至少需要 2 帧"}),
            400,
        )
    if len(raw) > 6000:
        return (
            jsonify(
                {
                    "error": "too_many_frames",
                    "message": "单次最多 6000 帧（约 3 分钟 @30fps），超出请分段提交",
                }
            ),
            400,
        )

    try:
        fps = int(payload.get("fps", 30))
    except (TypeError, ValueError):
        fps = 30
    if fps <= 0 or fps > 240:
        fps = 30

    video_name = str(payload.get("video_name") or "实时采集")[:120]

    landmarks = _landmarks_to_array(raw)
    valid_frames = int(np.sum(~np.isnan(landmarks[:, 11, 0])))
    if valid_frames < 2:
        return (
            jsonify(
                {
                    "error": "no_valid_frames",
                    "message": "未检测到人体，请确保全身入镜后重拍",
                }
            ),
            400,
        )

    try:
        features = analyze(landmarks, fps=fps)
    except ValueError as exc:
        return jsonify({"error": "analyze_failed", "message": str(exc)}), 400

    verdict = judge(features, load_thresholds())
    record_id = save_record(
        video_name=video_name,
        features=features,
        verdict=verdict,
        source="landmarks",
    )

    return jsonify(
        _analysis_payload(
            record_id=record_id,
            source="landmarks",
            degraded=False,
            note="关键点由前端浏览器采集，未经服务端姿态估计复核",
            video_name=video_name,
            fps=fps,
            features=features,
            verdict=verdict,
        )
    )


@app.get("/api/result")
def api_result():
    row = latest()
    if row is None:
        return jsonify({"error": "no_record", "message": "暂无分析记录"}), 404
    return jsonify(row)


@app.get("/api/history")
def api_history():
    try:
        limit = min(100, max(1, int(request.args.get("limit", 20))))
    except ValueError:
        limit = 20
    return jsonify({"count": limit, "records": list_records(limit)})


if __name__ == "__main__":
    # 开发服务器：默认 5000 端口，前端 dev server 通过代理或直连访问
    app.run(host="127.0.0.1", port=5000, debug=True)
