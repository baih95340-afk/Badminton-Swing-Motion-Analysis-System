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


# 标定用的统计规则（算法参数，不是特征达标阈值；达标阈值仍全部来自样本分布）
CALIBRATION_QUANTILE = 0.25   # 取「优秀组」的 P25 作为达标线
MIN_SAMPLES_TOTAL = 15        # 总样本少于此数，结果只供试用
MIN_SAMPLES_GROUP = 5         # 单组少于此数，改用 good+ok 合并组


def _percentile(values, p):
    """线性插值分位数，与 numpy.percentile 默认算法一致；纯标准库实现。"""
    ordered = sorted(float(v) for v in values)
    if not ordered:
        raise ValueError("分位数计算收到空样本")
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * p
    lower = int(pos)
    upper = min(lower + 1, len(ordered) - 1)
    frac = pos - lower
    return ordered[lower] * (1.0 - frac) + ordered[upper] * frac


def calibrate(feature_rows, labels, base_thresholds=None):
    """用已标注样本为每个特征标定达标线。

    参数：
        feature_rows: 特征字典列表，每项都要含 FEATURE_KEYS 全部键。
        labels: 与 feature_rows 等长的标签列表，取值 good/ok/poor。
        base_thresholds: 可选；沿用其中 features 的 unit/direction，默认读同目录配置。

    返回：
        {"features": {...}, "warnings": [...]}
        features 可直接替换 thresholds.json["features"]；
        warnings 是样本量提示，写回配置时可忽略。
    """
    if len(feature_rows) != len(labels):
        raise ValueError("feature_rows 与 labels 长度不一致")
    if not feature_rows:
        raise ValueError("没有可用于标定的样本")

    if base_thresholds is None:
        base_thresholds = load_thresholds()
    template = base_thresholds["features"]

    groups = {}
    for row, label in zip(feature_rows, labels):
        groups.setdefault(str(label).strip().lower(), []).append(row)

    warnings = []
    n_total = len(feature_rows)
    if n_total < MIN_SAMPLES_TOTAL:
        warnings.append(
            "样本仅 %d 条（建议不少于 %d 条），标定结果仅供试用，报告需注明未充分标定"
            % (n_total, MIN_SAMPLES_TOTAL)
        )

    features = {}
    for name in FEATURE_KEYS:
        good_values = [
            float(r[name]) for r in groups.get("good", []) if name in r
        ]
        if len(good_values) >= MIN_SAMPLES_GROUP:
            source, values = "good", good_values
        else:
            values = good_values + [
                float(r[name]) for r in groups.get("ok", []) if name in r
            ]
            source = "good+ok"
            warnings.append(
                "%s 的优秀样本不足 %d 条，达标线改用 good+ok 组的 P25"
                % (name, MIN_SAMPLES_GROUP)
            )
        if not values:
            raise ValueError("特征 %s 没有可用样本，无法标定" % name)

        line = _percentile(values, CALIBRATION_QUANTILE)
        item = dict(template[name])  # 沿用 unit/direction 等原有字段
        item["min"] = round(line, 4)
        item["_basis"] = "%s 组 P25 (n=%d)" % (source, len(values))
        features[name] = item

    return {"features": features, "warnings": warnings}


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

    # calibrate 自测：构造数据只验证算法正确，不作为真实标定结果
    assert abs(_percentile([0, 10, 20, 30], 0.25) - 7.5) < 1e-9

    rows, labs = [], []
    for i in range(10):  # 优秀组
        rows.append({
            "swing_arc": 100 + i,
            "elbow_change": 60 + i,
            "hip_shoulder_sep": 35 + i,
            "rotation_amp": 38 + i,
            "stability": round(0.85 + i * 0.01, 3),
        })
        labs.append("good")
    for i in range(5):  # 良好组
        rows.append({
            "swing_arc": 80 + i,
            "elbow_change": 50 + i,
            "hip_shoulder_sep": 28 + i,
            "rotation_amp": 30 + i,
            "stability": round(0.80 + i * 0.01, 3),
        })
        labs.append("ok")
    for i in range(5):  # 待改进组
        rows.append({
            "swing_arc": 40 + i,
            "elbow_change": 20 + i,
            "hip_shoulder_sep": 10 + i,
            "rotation_amp": 12 + i,
            "stability": round(0.40 + i * 0.01, 3),
        })
        labs.append("poor")

    cal = calibrate(rows, labs, cfg)
    assert not cal["warnings"], cal["warnings"]
    assert abs(cal["features"]["swing_arc"]["min"] - 102.25) < 1e-6
    assert cal["features"]["swing_arc"]["unit"] == "deg"
    assert cal["features"]["swing_arc"]["direction"] == "gte"
    assert "good 组 P25" in cal["features"]["swing_arc"]["_basis"]
    cal_cfg = dict(cfg)
    cal_cfg["features"] = cal["features"]
    assert judge(good_case, cal_cfg)["level"] == LEVEL_ALL_GOOD

    small = calibrate(rows[:5], labs[:5], cfg)
    assert small["warnings"], small

    print("poor:", poor_verdict["level"], poor_verdict["total"])
    print("good:", good_verdict["level"], good_verdict["total"])
    print("changed threshold ->", judge(good_case, changed)["level"])
    print("hip-weak tip:", hip_v["tips"][0])
    print("rot-weak tip:", rot_v["tips"][0])
    print("calibrate: swing_arc P25 =", cal["features"]["swing_arc"]["min"],
          "warnings =", len(cal["warnings"]))
    print("self-test passed")
