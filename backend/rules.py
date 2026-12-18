"""规则层：特征字典 -> 得分 / 等级 / 改进提示。

设计约束（项目硬规则）：
- 所有达标阈值、权重、子权重都从同目录的 thresholds.json 读取，代码里不写死阈值。
- 本文件不 import cv2，也不依赖任何第三方库；Python 3.8 可直接运行。
- 特征键固定：swing_arc / elbow_change / hip_shoulder_sep / rotation_amp / stability。
- 等级按「达标维度数」判定：3 个维度全达标=优秀，2 个=良好，<=1 个=待改进。
  这样不需要编造文档里没有的分数截断线。
"""

import json
import os

SCORE_SCALE = 100.0  # 百分制换算系数，不是阈值
LEVEL_ALL_GOOD = "优秀"
LEVEL_TWO_GOOD = "良好"
LEVEL_WEAK = "待改进"

FEATURE_KEYS = (
    "swing_arc",
    "elbow_change",
    "hip_shoulder_sep",
    "rotation_amp",
    "stability",
)

# 五条文案与旧版逐字一致；key 改为对应的子特征，便于按薄弱项精确命中。
TIP_POOL = {
    "swing_arc": "注意充分后引，击球后完成随挥",
    "elbow_change": "手臂过于僵硬，注意伸肘发力",
    "hip_shoulder_sep": "击球时髋部先于肩部转动，用转体带动手臂",
    "rotation_amp": "击球瞬间让肩线跟随髋线一起转正",
    "stability": "角度曲线波动较大，放慢挥拍并保持躯干稳定",
}
GENERAL_TIP = "按引拍-击球-随挥的完整节奏重复练习后再测"


def load_thresholds():
    """读取同目录 thresholds.json；文件缺失或坏格式直接报错，不静默兜底。"""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "thresholds.json")
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    for key in FEATURE_KEYS:
        if key not in data["features"]:
            raise ValueError("thresholds.json 缺少特征阈值: " + key)
    return data


def _ratio(value, minimum):
    """达标程度：达到阈值记满分 1.0，超出不额外加分，避免个别指标刷总分。"""
    if minimum <= 0:
        raise ValueError("阈值必须为正数，收到: " + str(minimum))
    return min(float(value) / float(minimum), 1.0)


def _feature(features, key):
    if key not in features:
        raise ValueError("特征字典缺少键: " + key)
    return float(features[key])


def _dimension_score(features, thresholds, dimension):
    """返回 (得分, 是否达标)。子权重与阈值全部来自配置文件。"""
    cfg = thresholds["features"]

    if dimension == "stability":
        value = _ratio(
            _feature(features, "stability"), cfg["stability"]["min"]
        )
        return round(value * SCORE_SCALE, 1), value >= 1.0

    sub = thresholds["subweights"][dimension]
    total_weight = 0.0
    weighted = 0.0
    for name, weight in sub.items():
        ratio = _ratio(_feature(features, name), cfg[name]["min"])
        weighted += ratio * float(weight)
        total_weight += float(weight)
    if total_weight <= 0:
        raise ValueError("子权重之和必须为正: " + dimension)
    score = weighted / total_weight
    return round(score * SCORE_SCALE, 1), score >= 1.0


# 维度 -> 子特征 -> 提示键；提示键与 TIP_POOL 的键一致
SUBFEATURE_TIPS = {
    "amplitude": {"swing_arc": "swing_arc", "elbow_change": "elbow_change"},
    "rotation": {
        "hip_shoulder_sep": "hip_shoulder_sep",
        "rotation_amp": "rotation_amp",
    },
}


def _make_tips(features, thresholds, failed):
    """按命中的薄弱子特征给 2-3 条可照做的提示。

    规则：某维度未达标时，逐个检查它的子特征；哪个子特征没到阈值，
    就给对应的那一条提示（不再整维度一次性给全部文案）。这样两个
    rotation 得分接近但薄弱点不同的动作，会拿到不同的提示。
    子特征是否达标仍用 thresholds.json 的 min 判断，不新增硬编码阈值。
    """
    cfg = thresholds["features"]
    tips = []
    for dimension in ("amplitude", "rotation", "stability"):
        if dimension not in failed:
            continue
        if dimension == "stability":
            tips.append(TIP_POOL["stability"])
            continue
        for name, tip_key in SUBFEATURE_TIPS[dimension].items():
            value = _feature(features, name)
            if value < float(cfg[name]["min"]):
                tips.append(TIP_POOL[tip_key])
        if len(tips) >= 3:
            break
    if not failed:
        tips.append("幅度、转体、稳定性三项都达标，动作结构完整，继续保持。")
    if len(tips) < 2:
        tips.append(GENERAL_TIP)
    return tips[:3]


def judge(features, thresholds=None):
    """对一组特征打分并返回 verdict。

    app.py 里的调用是 judge(features, load_thresholds())；
    thresholds 留空时本函数自己读配置，方便单独测试和脚本调用。
    """
    if thresholds is None:
        thresholds = load_thresholds()

    weights = thresholds["weights"]
    dimensions = {}
    passed = {}
    for name in ("amplitude", "rotation", "stability"):
        dimensions[name], passed[name] = _dimension_score(
            features, thresholds, name
        )

    total = (
        dimensions["amplitude"] * float(weights["amplitude"])
        + dimensions["rotation"] * float(weights["rotation"])
        + dimensions["stability"] * float(weights["stability"])
    )

    good_count = sum(1 for ok in passed.values() if ok)
    if good_count == 3:
        level = LEVEL_ALL_GOOD
    elif good_count == 2:
        level = LEVEL_TWO_GOOD
    else:
        level = LEVEL_WEAK

    failed = [name for name, ok in passed.items() if not ok]
    hits = ["all_good"] if good_count == 3 else [
        "low_" + name for name in failed
    ]

    return {
        "total": round(total, 1),
        "level": level,
        "dimensions": dimensions,
        "tips": _make_tips(features, thresholds, failed),
        "hits": hits,
    }


def calibrate(feature_rows, labels=None):
    """占位：等待 D 交付标注样本后实现分位数标定。

    目前不做任何计算，也不返回假阈值；调用会明确报错，避免在报告里
    把初始经验值误写成「已标定」。
    """
    raise NotImplementedError(
        "等待 D 的标注样本后再实现 calibrate（P25/P75 或 μ±σ）"
    )


if __name__ == "__main__":
    # 自测：任务卡 B 提示词给出的两条用例 + 阈值可配置性验证
    cfg = load_thresholds()

    poor_case = {
        "swing_arc": 40,
        "elbow_change": 10,
        "hip_shoulder_sep": 5,
        "rotation_amp": 8,
        "stability": 0.3,
    }
    good_case = {
        "swing_arc": 120,
        "elbow_change": 70,
        "hip_shoulder_sep": 40,
        "rotation_amp": 45,
        "stability": 0.95,
    }

    poor_verdict = judge(poor_case, cfg)
    good_verdict = judge(good_case, cfg)
    assert poor_verdict["level"] == LEVEL_WEAK, poor_verdict
    assert good_verdict["level"] == LEVEL_ALL_GOOD, good_verdict
    assert good_verdict["hits"] == ["all_good"], good_verdict
    assert 2 <= len(poor_verdict["tips"]) <= 3, poor_verdict

    # 只改配置、不改代码：把扫掠角阈值抬到 130，good 应掉到「良好」
    changed = json.loads(json.dumps(cfg))
    changed["features"]["swing_arc"]["min"] = 130
    assert judge(good_case, changed)["level"] == LEVEL_TWO_GOOD

    # rotation 薄弱点不同：hip_shoulder_sep 低 vs rotation_amp 低 -> 提示应不同
    hip_weak = dict(good_case, hip_shoulder_sep=10, rotation_amp=45)
    rot_weak = dict(good_case, hip_shoulder_sep=40, rotation_amp=10)
    hip_v = judge(hip_weak, cfg)
    rot_v = judge(rot_weak, cfg)
    assert hip_v["level"] == LEVEL_TWO_GOOD, hip_v
    assert rot_v["level"] == LEVEL_TWO_GOOD, rot_v
    assert "髋部先于肩部" in hip_v["tips"][0], hip_v["tips"]
    assert "肩线跟随髋线" in rot_v["tips"][0], rot_v["tips"]
    assert hip_v["tips"][0] != rot_v["tips"][0]

    print("poor:", poor_verdict["level"], poor_verdict["total"])
    print("good:", good_verdict["level"], good_verdict["total"])
    print("changed threshold ->", judge(good_case, changed)["level"])
    print("hip-weak tip:", hip_v["tips"][0])
    print("rot-weak tip:", rot_v["tips"][0])
    print("self-test passed")
