#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Phase 1 可重复运行测试：算法模块独立验证。

覆盖：
  · 模型加载（wait_time_model.pkl / anomaly_model.pkl）
  · pickle 顶层模块名路径兼容（algorithms/ 在 sys.path）
  · 等待时间三层对比 + 输出合法性 + 边界输入 + 未训练行为
  · 异常检测场景 + 批量扫描 + 未训练行为 + 已知缺口复现
  · 跨区域推荐 5 场景 + 断言校验

运行（必须使用独立算法环境）：
    .venv-algo/bin/python scripts/verify_algorithm_modules.py

退出码：0 = 全部通过；1 = 存在失败项。
只读：不写 Redis、不改算法源码、不重新训练、不改主 .venv。
"""

import json
import math
import os
import sys
import warnings

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ALGO_DIR = os.path.join(ROOT, "algorithms")
WAIT_MODEL = os.path.join(ALGO_DIR, "models", "wait_time_model.pkl")
ANOMALY_MODEL = os.path.join(ALGO_DIR, "models", "anomaly_model.pkl")
sys.path.insert(0, ALGO_DIR)

FAILS = []


def check(name, cond, detail=""):
    print("  %-5s %s%s" % ("PASS" if cond else "FAIL", name,
                           ("  [%s]" % detail) if detail else ""))
    if not cond:
        FAILS.append(name)


def section(title):
    print("\n=== %s ===" % title)


# ============================================================
# 1. 等待时间模型
# ============================================================
def test_wait_model():
    section("1. 等待时间模型（wait_time_model.pkl，三层）")
    import numpy as np
    import pandas as pd
    import wait_time_predictor as W

    check("import wait_time_predictor", W.__file__.startswith(ALGO_DIR), W.__file__)

    with warnings.catch_warnings(record=True) as wl:
        warnings.simplefilter("always")
        pred = W.WaitTimePredictor()
        pred.load(WAIT_MODEL)
        warns = [w.category.__name__ for w in wl]

    check("模型加载无 warning", len(warns) == 0, ",".join(warns))
    check("feature_cols 与源码 FEATURE_COLS 一致",
          pred.feature_cols == list(W.FEATURE_COLS))
    check("is_trained", bool(pred.is_trained))
    check("ml.is_trained", bool(getattr(pred.ml, "is_trained", False)))
    check("ml.backend == LightGBM", getattr(pred.ml, "backend", None) == "LightGBM",
          str(getattr(pred.ml, "backend", None)))

    meta = pred.training_meta
    print("  training_meta =", json.dumps(meta, ensure_ascii=False))
    print("  feature_importance(split) =",
          json.dumps(pred.feature_importance(), ensure_ascii=False))

    scenarios = [
        ("零排队(非高峰)", 0, 10, 22.0, 8, False, False),
        ("无空闲隔间(高峰)", 10, 21, 8.0, 0, False, False),
        ("高峰-周五", 12, 21, 8.0, 1, False, False),
        ("非高峰-午后", 3, 13, 22.0, 6, False, False),
        ("周末-晚间", 6, 20, 10.0, 3, True, False),
        ("故障区域-高峰", 8, 21, 8.0, 2, False, True),
    ]
    print("  %-18s %9s %10s %9s %10s" % ("场景", "ML", "Stat", "Rule", "predict()"))
    all_finite = True
    for name, q, h, t, fs, wk, flt in scenarios:
        df = pd.DataFrame([{
            "queue_len": q, "hour": h, "temperature": t, "avg_duration": 18.8,
            "free_stalls": fs, "gender": "F",
            "is_weekend": int(wk), "is_fault_area": int(flt),
        }])
        X = pred.build_features(df)
        ml = float(np.atleast_1d(pred.ml.predict(X))[0])
        stat = float(np.atleast_1d(pred.calibrator.predict(X))[0])
        rule = float(np.atleast_1d(pred.baseline.predict(X))[0])
        out = pred.predict(queue_len=q, hour=h, temperature=t, avg_duration=18.8,
                           free_stalls=fs, gender="F", is_weekend=wk, is_fault_area=flt)
        print("  %-18s %9.2f %10.2f %9.2f %10.2f" % (name, ml, stat, rule, out))
        all_finite &= (isinstance(out, float) and math.isfinite(out) and out >= 0)
    check("全部场景输出有限且非负（分钟）", all_finite)

    # 边界输入
    b1 = pred.predict(queue_len=-3, hour=21, temperature=20.0, avg_duration=18.8, free_stalls=2)
    b2 = pred.predict(queue_len=5, hour=21, temperature=None, avg_duration=18.8, free_stalls=2)
    b3 = pred.predict(queue_len=5, hour=21, temperature=20.0, avg_duration=18.8, free_stalls=0)
    print("  边界：负数排队=%s  温度None=%s  free=0=%s" % (b1, b2, b3))
    check("边界输入不产生 NaN/负值",
          all(math.isfinite(x) and x >= 0 for x in (b1, b2, b3)))

    fresh = W.WaitTimePredictor()
    raised = False
    try:
        fresh.predict(queue_len=1, hour=21, temperature=20.0, avg_duration=18.8, free_stalls=1)
    except RuntimeError as e:
        raised = "尚未训练" in str(e)
    check("未训练模型 predict 抛 RuntimeError('模型尚未训练')", raised)


# ============================================================
# 2. 异常检测模型
# ============================================================
def test_anomaly_model():
    section("2. 异常检测模型（anomaly_model.pkl）")
    import numpy as np
    import joblib
    import anomaly_detector as A

    check("import anomaly_detector", A.__file__.startswith(ALGO_DIR), A.__file__)

    with warnings.catch_warnings(record=True) as wl:
        warnings.simplefilter("always")
        det = joblib.load(ANOMALY_MODEL)
        warns = [w.category.__name__ for w in wl]

    check("模型加载无 warning", len(warns) == 0, ",".join(warns))
    check("is_trained", bool(det.is_trained))
    check("max_duration_min == 60", det.max_duration_min == 60)
    check("iso.contamination == 0.01", abs(float(det.iso.contamination) - 0.01) < 1e-12)

    hist = list(np.random.default_rng(42).normal(15, 3, 200).clip(5, 30))
    cases = [
        ("正常", 14, 85, 21, False),
        ("超长占用", 75, 90, 21, True),
        ("用水异常偏低", 20, 2, 20, True),
        ("用水异常偏高", 18, 600, 19, True),
    ]
    for name, dur, wu, hour, expect in cases:
        r = det.detect(duration_min=dur, water_usage_l=wu, hour=hour, history_durations=hist)
        check("异常检测[%s] is_anomaly=%s" % (name, r["is_anomaly"]),
              bool(r["is_anomaly"]) == expect, r["reason"])

    stalls = [
        {"stall_id": "F01", "duration_min": 12, "water_usage_l": 85, "hour": 21},
        {"stall_id": "F02", "duration_min": 75, "water_usage_l": 90, "hour": 21},
        {"stall_id": "F03", "duration_min": 20, "water_usage_l": 2, "hour": 20},
    ]
    alerts = det.scan_stalls(stalls)
    check("scan_stalls 命中 2/3", len(alerts) == 2, "alerts=%d" % len(alerts))

    fresh = A.AnomalyDetector()
    r = fresh.detect(duration_min=75, water_usage_l=90, hour=21)
    check("未训练时规则层仍生效（超长占用命中）", bool(r["is_anomaly"]))

    # 已知缺口（预期行为，非失败）：缺真实用水量会误报阀门故障
    r = det.detect(duration_min=20, water_usage_l=0, hour=20)
    print("  [已知缺口] water_usage=0 -> is_anomaly=%s | %s" % (r["is_anomaly"], r["reason"]))
    print("             说明：缺少真实用水量数据源时会误报“阀门故障”，"
          "故适配层在 water_usage_l=None 时不调用模型。")


# ============================================================
# 3. 跨区域推荐
# ============================================================
def test_recommender():
    section("3. 跨区域推荐（recommender.py，合成配置）")
    import recommender as R

    check("import recommender", R.__file__.startswith(ALGO_DIR), R.__file__)

    areas = {"A": {"walk_min": 0, "stalls": 15},
             "B": {"walk_min": 3, "stalls": 10},
             "C": {"walk_min": 8, "stalls": 20}}
    rec = R.CrossAreaRecommender(areas)
    check("walk_threshold_min == 3", rec.walk_threshold == 3)
    check("min_improve_min == 5.0", rec.min_improve == 5.0)

    r1 = rec.recommend("A", 40, {"A": 40, "B": 5, "C": 2})
    check("场景1 A拥挤/B空闲 -> 推荐 B", r1["recommend"] and r1["target_area"] == "B",
          json.dumps(r1, ensure_ascii=False))
    costs = [x["cost"] for x in r1["ranking"]]
    check("ranking 按 cost 升序", costs == sorted(costs), str(costs))
    b = next(x for x in r1["ranking"] if x["area_id"] == "B")
    check("B cost = wait(5)+walk(3) = 8", abs(b["cost"] - 8.0) < 1e-9)
    check("场景1 saving = 40-(5+3) = 32", abs(r1["saving_min"] - 32.0) < 1e-9)

    r2 = rec.recommend("A", 10, {"A": 10, "B": 8, "C": 6})
    check("场景2 差别不大 -> 不推荐", r2["recommend"] is False)
    r3 = rec.recommend("A", 40, {"A": 40, "C": 2})
    check("场景3 步行超阈值 -> 不推荐", r3["recommend"] is False and "步行" in r3["reason"])
    r4 = rec.recommend("A", 10, {"A": 10, "B": 7})
    check("场景4 节省不足 -> 不推荐", r4["recommend"] is False)
    r5 = rec.recommend("A", 30, {"A": 30})
    check("场景5 无候选区域 -> 不推荐", r5["recommend"] is False
          and "无其他候选" in r5["reason"])


def main():
    print("ROOT =", ROOT)
    test_wait_model()
    test_anomaly_model()
    test_recommender()
    section("汇总")
    if FAILS:
        print("  结果：FAIL（%d 项）" % len(FAILS))
        for f in FAILS:
            print("   -", f)
        return 1
    print("  结果：PASS（全部通过）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
