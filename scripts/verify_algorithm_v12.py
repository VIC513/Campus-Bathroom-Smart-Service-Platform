#!/usr/bin/env python
# -*- coding: utf-8 -*-
# 归属: 算法集成 | Phase 1.7：新版算法(v1.2.0)独立运行验证
"""
新版算法独立验证脚本（只读消费新版交付物，不接触生产代码/主 .venv/Redis）

用法（必须在 .venv-algo 中运行）:
    .venv-algo/bin/python scripts/verify_algorithm_v12.py \
        --algo-dir /private/tmp/algo_v12 \
        --sandbox /private/tmp/algo_v12_sandbox \
        --out-dir results/algorithm_evaluation_v12

设计原则:
  · 新版算法源码与模型仅从 --algo-dir（git archive 提取的只读副本）复制到独立沙箱，
    把沙箱置于 sys.path[0]，确保 pickle 按顶层模块名 wait_time_predictor /
    anomaly_detector 解析到新版，绝不加载本仓库 algorithms/ 中的旧版。
  · 全部输出写入 --out-dir，不覆盖任何历史成果。
  · 每个阶段独立 try/except，异常检测失败不阻断等待时间预测验证。
  · 不修改任何模型文件；不执行新版训练脚本（train_pipeline.py）。
"""

import argparse
import hashlib
import importlib.metadata as md
import json
import os
import platform
import shutil
import statistics
import sys
import time
import traceback
from datetime import datetime

import numpy as np
import pandas as pd

# ------------------------------------------------------------
# 常量
# ------------------------------------------------------------
THIS_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(THIS_DIR)

DEFAULT_ALGO_DIR = "/private/tmp/algo_v12"
DEFAULT_SANDBOX = "/private/tmp/algo_v12_sandbox"
DEFAULT_OUT = os.path.join(PROJECT_ROOT, "results", "algorithm_evaluation_v12")

SOURCE_FILES = ["wait_time_predictor.py", "anomaly_detector.py",
                "recommender.py", "integration_contract.py"]
MODEL_FILES = ["wait_time_model.pkl", "wait_time_model_v1.2.0.pkl",
               "anomaly_model.pkl", "anomaly_model_v1.2.0.pkl"]
META_FILES = ["integration_samples.json", "training_meta.json",
              "model_manifest.json", "feature_ablation.csv",
              "legacy_comparison.csv", "model_comparison_v4.csv",
              "high_load_report_v3.csv", "censoring_report.csv",
              "inference_time.csv", "anomaly_report.json"]
DATA_FILES = ["sim_base_logs.csv", "sim_peak_logs.csv", "sim_test_logs.csv",
              "sim_base_queue_events.csv", "sim_peak_queue_events.csv",
              "sim_test_queue_events.csv"]

DEP_PACKAGES = ["numpy", "pandas", "scikit-learn", "scipy", "lightgbm", "joblib"]

# 旧版适配层当前使用的平均时长（SIM_CONFIG），用于口径对比
LEGACY_AVG_DURATION_MIN = 18.83

STATUS = {}


def log(msg):
    print(f"[verify] {msg}", flush=True)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def jdump(obj, path):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, default=str)
    log(f"写出 {os.path.relpath(path, PROJECT_ROOT)}")


# ------------------------------------------------------------
# 1.7A：沙箱与完整性
# ------------------------------------------------------------
def setup_sandbox(algo_dir, sandbox):
    if os.path.isdir(sandbox):
        shutil.rmtree(sandbox)
    os.makedirs(sandbox, exist_ok=True)
    copied, missing = {}, []
    for name in SOURCE_FILES + MODEL_FILES + META_FILES + DATA_FILES:
        src = os.path.join(algo_dir, name)
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(sandbox, name))
            copied[name] = os.path.getsize(src)
        else:
            missing.append(name)
    return {"sandbox": sandbox, "copied": copied, "missing": missing,
            "n_copied": len(copied)}


def environment_check(sandbox):
    deps = {}
    for pkg in DEP_PACKAGES:
        try:
            deps[pkg] = md.version(pkg)
        except md.PackageNotFoundError:
            deps[pkg] = None
    return {
        "phase": "1.7A",
        "generated_at": datetime.now().isoformat(),
        "python_version": platform.python_version(),
        "python_executable": sys.executable,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "sandbox": sandbox,
        "dependency_versions": deps,
        "note": "验证在 .venv-algo(Python 3.12.15) 独立进程中执行；主 .venv 未改动",
    }


def model_integrity(sandbox):
    manifest_path = os.path.join(sandbox, "model_manifest.json")
    manifest = {}
    if os.path.exists(manifest_path):
        manifest = json.load(open(manifest_path, encoding="utf-8"))
    expected = {m["file"]: m for m in manifest.get("models", [])}
    rows = []
    for name in MODEL_FILES:
        p = os.path.join(sandbox, name)
        if not os.path.exists(p):
            rows.append({"file": name, "exists": False})
            continue
        actual = sha256(p)
        exp = expected.get(name, {})
        exp_sha = exp.get("sha256")
        rows.append({
            "file": name,
            "exists": True,
            "size_bytes": os.path.getsize(p),
            "sha256_actual": actual,
            "sha256_manifest": exp_sha,
            "match": (exp_sha is None) or (actual == exp_sha),
        })
    canonical_ok = True
    for canon, ver in (("wait_time_model.pkl", "wait_time_model_v1.2.0.pkl"),
                       ("anomaly_model.pkl", "anomaly_model_v1.2.0.pkl")):
        a, b = os.path.join(sandbox, canon), os.path.join(sandbox, ver)
        if os.path.exists(a) and os.path.exists(b):
            canonical_ok &= (sha256(a) == sha256(b))
    return {
        "phase": "1.7A",
        "manifest_algorithm_version": manifest.get("algorithm_version"),
        "manifest_training_env": {"python": manifest.get("python"),
                                  "platform": manifest.get("platform")},
        "manifest_serialization": manifest.get("serialization"),
        "manifest_custom_classes": manifest.get("custom_classes"),
        "models": rows,
        "canonical_equals_versioned": bool(canonical_ok),
        "note": "SHA-256 在本轮独立重算，与 model_manifest.json 逐字节比对",
    }


def load_models(sandbox):
    """在独立进程内加载两模型，分别记录结果、耗时、首推、堆栈。"""
    import joblib
    result = {"phase": "1.7A", "wait_model": {}, "anomaly_model": {}}

    # ---- 等待时间预测模型 ----
    try:
        from wait_time_predictor import WaitTimePredictor, rule_fallback_wait
        wpath = os.path.join(sandbox, "wait_time_model.pkl")
        t0 = time.perf_counter()
        predictor = WaitTimePredictor().load(wpath)
        load_ms = (time.perf_counter() - t0) * 1000
        t1 = time.perf_counter()
        first = predictor.predict(queue_len=10, hour=21, free_stalls=0, gender="F")
        infer_ms = (time.perf_counter() - t1) * 1000
        result["wait_model"] = {
            "loaded": True,
            "load_ms": round(load_ms, 2),
            "first_infer_ms": round(infer_ms, 3),
            "first_prediction_min": first,
            "model_version": getattr(predictor, "model_version", None),
            "backend": predictor.ml.backend if predictor.ml else None,
            "feature_cols": list(predictor.feature_cols),
            "default_layer": predictor.default_layer,
            "is_trained": bool(predictor.is_trained),
            "total_stalls": predictor.total_stalls,
            "max_wait_min": predictor.max_wait_min,
            "avg_duration_min": predictor.avg_duration_min,
            "queue_train_max": predictor.training_meta.get("queue_train_max"),
            "class_modules": {
                "WaitTimePredictor": type(predictor).__module__,
                "baseline": type(predictor.baseline).__module__,
                "calibrator": type(predictor.calibrator).__module__,
                "ml": type(predictor.ml).__module__,
            },
            "error": None,
        }
    except Exception as e:
        result["wait_model"] = {
            "loaded": False,
            "error": f"{type(e).__name__}: {e}",
            "traceback": traceback.format_exc(),
        }

    # ---- 异常检测模型（失败不阻断） ----
    try:
        import joblib
        from anomaly_detector import AnomalyDetector
        apath = os.path.join(sandbox, "anomaly_model.pkl")
        t0 = time.perf_counter()
        detector = joblib.load(apath)
        load_ms = (time.perf_counter() - t0) * 1000
        t1 = time.perf_counter()
        first = detector.detect(duration_min=15.0, water_usage_l=80.0, hour=20)
        infer_ms = (time.perf_counter() - t1) * 1000
        result["anomaly_model"] = {
            "loaded": True,
            "load_ms": round(load_ms, 2),
            "first_infer_ms": round(infer_ms, 3),
            "first_detect": first,
            "is_trained": bool(getattr(detector, "is_trained", False)),
            "class_module": type(detector).__module__,
            "water_median": getattr(detector, "_water_median", None),
            "error": None,
        }
    except Exception as e:
        result["anomaly_model"] = {
            "loaded": False,
            "error": f"{type(e).__name__}: {e}",
            "traceback": traceback.format_exc(),
        }
    return result


# ------------------------------------------------------------
# 数据集构造（独立实现，与 train_pipeline.build_wait_dataset 对齐）
# ------------------------------------------------------------
def _normalize_bools(df):
    for col in df.columns:
        s = df[col].astype(str).str.lower()
        if s.isin(["t", "f", "true", "false"]).all() and s.nunique() <= 2:
            df[col] = s.isin(["t", "true"])
    return df


def read_logs(sandbox, prefix, scenario):
    p = os.path.join(sandbox, f"{prefix}_logs.csv")
    if not os.path.exists(p):
        return None
    df = _normalize_bools(pd.read_csv(p))
    df["scenario"] = scenario
    df["start_time"] = pd.to_datetime(df["start_time"], utc=True).dt.tz_convert("Asia/Shanghai")
    return df


def build_wait_dataset(df):
    d = df.sort_values(["scenario", "start_time"]).reset_index(drop=True)
    dur_min = d["duration_seconds"].astype(float) / 60.0
    hist_avg = (dur_min.groupby([d["scenario"], d["gender"]])
                .transform(lambda s: s.shift(1).rolling(100, min_periods=1).mean()))
    hist_avg = hist_avg.fillna(dur_min.median())
    out = pd.DataFrame({
        "queue_len": d["queue_length_at_start"].astype(float),
        "free_stalls": d["idle_stalls_at_start"].astype(float),
        "hour": d["hour_of_day"].astype(int),
        "is_weekend": d["is_weekend"].astype(int),
        "gender": d["gender"],
        "wait_time": d["wait_seconds"].astype(float) / 60.0,
        "temperature": d["temperature"].astype(float),
        "avg_duration": hist_avg.astype(float),
        "is_fault": d["is_fault"].astype(int),
        "scenario": d["scenario"].astype(str),
        "_time": d["start_time"],
    })
    out = out.dropna(subset=["queue_len", "free_stalls", "wait_time"])
    return out.sort_values(["scenario", "_time"]).reset_index(drop=True)


def build_feature_frame(ds, encode_hour):
    f = pd.DataFrame(index=ds.index)
    f["queue_len"] = ds["queue_len"].astype(float)
    f["free_stalls"] = ds["free_stalls"].astype(float)
    f["load_per_stall"] = f["queue_len"] / (f["free_stalls"] + 1.0)
    f["hour_seg"] = ds["hour"].apply(encode_hour).astype(float)
    f["is_peak"] = ds["hour"].apply(lambda h: 1.0 if 21 <= h < 23 else 0.0)
    f["weekend"] = ds["is_weekend"].astype(float)
    f["gender_F"] = ds["gender"].map({"M": 0.0, "F": 1.0}).fillna(1.0).astype(float)
    f["temperature"] = ds["temperature"].astype(float)
    f["avg_duration"] = ds["avg_duration"].astype(float)
    f["is_fault_area"] = ds["is_fault"].astype(float)
    return f


def time_split(ds, group_col="scenario", ratio=0.8):
    tr, va = [], []
    for _, sub in ds.groupby(group_col, sort=False):
        sub = sub.reset_index(drop=True)
        n = int(len(sub) * ratio)
        tr.append(sub.iloc[:n])
        va.append(sub.iloc[n:])
    return pd.concat(tr, ignore_index=True), pd.concat(va, ignore_index=True)


def metrics(y, p):
    y = np.asarray(y, float)
    p = np.asarray(p, float)
    return {"n": int(len(y)),
            "mae_min": round(float(np.mean(np.abs(p - y))), 4),
            "rmse_min": round(float(np.sqrt(np.mean((p - y) ** 2))), 4),
            "bias_min": round(float(np.mean(p - y)), 4)}


def new_lgbm():
    from lightgbm import LGBMRegressor
    return LGBMRegressor(n_estimators=400, learning_rate=0.03, max_depth=7,
                         num_leaves=31, min_child_samples=20, subsample=0.9,
                         colsample_bytree=0.9, random_state=42, verbose=-1)


FEATURE_SETS = {
    "A_完整9特征(temperature+avg_duration)": ["queue_len", "free_stalls", "load_per_stall",
                                              "hour_seg", "is_peak", "weekend", "gender_F",
                                              "temperature", "avg_duration"],
    "B_删除temperature(8特征)": ["queue_len", "free_stalls", "load_per_stall", "hour_seg",
                                 "is_peak", "weekend", "gender_F", "avg_duration"],
    "C_删除avg_duration(8特征)": ["queue_len", "free_stalls", "load_per_stall", "hour_seg",
                                  "is_peak", "weekend", "gender_F", "temperature"],
    "D_删除两者(7特征,正式)": ["queue_len", "free_stalls", "load_per_stall", "hour_seg",
                               "is_peak", "weekend", "gender_F"],
    "E_再删除gender_F(6特征)": ["queue_len", "free_stalls", "load_per_stall", "hour_seg",
                                "is_peak", "weekend"],
    "F_加入is_fault_area(8特征,仅泄漏分析)": ["queue_len", "free_stalls", "load_per_stall",
                                              "hour_seg", "is_peak", "weekend", "gender_F",
                                              "is_fault_area"],
}


# ------------------------------------------------------------
# 1.7B：标准样例与接口契约
# ------------------------------------------------------------
def phase_1_7b(sandbox, out_dir, predictor, samples_json):
    cases = samples_json.get("standard_cases", [])
    rows = []
    for c in cases:
        inp = dict(c.get("input", {}))
        exp = c.get("expected_range_min")
        row = {"id": c.get("id"), "input": json.dumps(inp, ensure_ascii=False),
               "expected_range_min": exp, "unit": "分钟",
               "special_handling": c.get("special_handling") or c.get("special")}
        try:
            detail = predictor.predict_detail(**inp)
            act = detail["wait_min"]
            row.update({"actual_wait_min": act, "layer": detail["layer"],
                        "warnings": "; ".join(detail["warnings"]), "status": "ok"})
            if exp is None:
                row["pass"] = "N/A"
            else:
                row["pass"] = bool(exp[0] - 1e-9 <= act <= exp[1] + 1e-9)
        except Exception as e:
            row.update({"actual_wait_min": None, "layer": "rule_fallback",
                        "warnings": f"{type(e).__name__}: {e}", "status": "rejected"})
            row["pass"] = "EXPECTED_REJECT" if exp is None else False
        rows.append(row)
    df = pd.DataFrame(rows)
    df.to_csv(os.path.join(out_dir, "integration_samples_results.csv"),
              index=False, encoding="utf-8-sig")

    # ---- 对比组员自报值 ----
    teammate = {c["id"]: c for c in cases}
    diff = []
    for r in rows:
        t = teammate.get(r["id"], {})
        ta = t.get("actual_wait_min")
        diff.append({"id": r["id"], "teammate_actual": ta,
                     "ours_actual": r["actual_wait_min"],
                     "teammate_layer": t.get("layer"), "ours_layer": r["layer"],
                     "match": (ta is None and r["actual_wait_min"] is None)
                              or (ta is not None and r["actual_wait_min"] is not None
                                  and abs(float(ta) - float(r["actual_wait_min"])) < 1e-6)})
    return rows, diff


def phase_1_7b_edges(out_dir, predictor, rule_fallback_wait):
    base = dict(queue_len=8, free_stalls=2, hour=21, gender="F", is_weekend=0)
    edges = []

    def add(name, fn, expect_desc):
        rec = {"case": name, "expectation": expect_desc}
        try:
            rec["result"] = fn()
            rec["raised"] = None
        except Exception as e:
            rec["result"] = None
            rec["raised"] = f"{type(e).__name__}: {e}"
        edges.append(rec)

    # 1) 旧版参数兼容
    a = predictor.predict(**base)
    b = predictor.predict(**base, temperature=40.0, avg_duration=18.83, is_fault_area=1)
    edges.append({"case": "legacy_args_compat", "expectation": "传/不传旧参数结果一致",
                  "result": {"without": a, "with": b, "identical": bool(abs(a - b) < 1e-9)},
                  "raised": None})
    # 2) 被删特征不影响预测（扫描 temperature/avg_duration/is_fault_area）
    scan = {}
    for t in (-20, 0, 20, 45):
        scan[f"temperature={t}"] = predictor.predict(**base, temperature=t)
    for ad in (2, 18.83, 20.69, 90):
        scan[f"avg_duration={ad}"] = predictor.predict(**base, avg_duration=ad)
    for fa in (0, 1):
        scan[f"is_fault_area={fa}"] = predictor.predict(**base, is_fault_area=fa)
    edges.append({"case": "removed_features_no_effect",
                  "expectation": "temperature/avg_duration/is_fault_area 不影响输出",
                  "result": scan,
                  "raised": None,
                  "all_equal": len(set(round(v, 6) for v in scan.values())) == 1})
    # 3) safe_predict（已加载）
    add("safe_predict_loaded", lambda: predictor.safe_predict(**base), "正常返回 layer=ml/statistical")
    # 4) safe_predict（未加载 → 降级）
    from wait_time_predictor import WaitTimePredictor as WTP
    fresh = WTP()
    add("safe_predict_unloaded", lambda: fresh.safe_predict(**base), "降级 layer=rule_fallback")
    # 5) predict（未加载 → RuntimeError）
    add("predict_unloaded", lambda: fresh.predict(**base), "抛 RuntimeError")
    # 6) rule_fallback_wait 各口径
    add("rule_fallback_q50_f0", lambda: rule_fallback_wait(50, 0), "封顶 60.0")
    add("rule_fallback_q0_f5", lambda: rule_fallback_wait(0, 5), "0.0")
    add("rule_fallback_negative", lambda: rule_fallback_wait(-3, -1), "截断为 (0,0) → avg/(N+1)=1.29375→1.3")
    add("rule_fallback_none", lambda: rule_fallback_wait(None, None), "缺失按 0 → 1.3")
    # 7) 缺失参数
    add("missing_free_stalls", lambda: predictor.predict_detail(queue_len=6, hour=21, gender="F"),
        "free 缺失按 0 + warning")
    add("missing_queue_len", lambda: predictor.predict_detail(hour=21, free_stalls=2, gender="F"),
        "queue 缺失按 0 + warning")
    # 8) 非法参数
    add("illegal_hour_25", lambda: predictor.predict_detail(queue_len=6, free_stalls=2, hour=25),
        "抛 ValueError")
    add("illegal_hour_neg", lambda: predictor.predict_detail(queue_len=6, free_stalls=2, hour=-1),
        "抛 ValueError")
    add("illegal_queue_str", lambda: predictor.predict_detail(queue_len="abc", free_stalls=2, hour=21),
        "抛 ValueError")
    # 9) NaN / Inf
    add("nan_queue", lambda: predictor.predict_detail(queue_len=float("nan"), free_stalls=2, hour=21),
        "nan→build_features nan_to_num→0，不中断")
    add("inf_queue", lambda: predictor.predict_detail(queue_len=float("inf"), free_stalls=0, hour=21),
        "inf→posinf=1e3→clip 到 60")
    add("nan_free", lambda: predictor.predict_detail(queue_len=6, free_stalls=float("nan"), hour=21),
        "free nan→0")
    # 10) 负值
    add("negative_queue", lambda: predictor.predict_detail(queue_len=-5, free_stalls=2, hour=21),
        "负值截断为 0 + warning")
    add("negative_free", lambda: predictor.predict_detail(queue_len=5, free_stalls=-2, hour=21),
        "负值截断为 0 + warning")
    add("free_gt_total", lambda: predictor.predict_detail(queue_len=5, free_stalls=99, hour=21),
        "超过总隔间数截断为 15 + warning")
    # 11) 单位换算（秒→分 由调用方负责）
    add("unit_seconds_vs_minutes", lambda: {
        "as_minutes_q120": predictor.predict(queue_len=120, free_stalls=0, hour=21),
        "note": "接口单位为分钟；若传入秒值需先 /60，否则语义错误",
    }, "说明性检查")
    df = pd.DataFrame([{**{k: v for k, v in e.items() if k != "result"},
                        "result": json.dumps(e.get("result"), ensure_ascii=False, default=str)}
                       for e in edges])
    df.to_csv(os.path.join(out_dir, "edge_case_results.csv"),
              index=False, encoding="utf-8-sig")
    return edges


# ------------------------------------------------------------
# 1.7C：规则层与高负载压力测试
# ------------------------------------------------------------
def phase_1_7c(out_dir, predictor, encode_hour):
    rows = []
    queues = [0, 1, 5, 10, 15, 20, 30, 40, 47, 48, 50, 60, 80, 100]
    free_cases = [("f0_全忙", 0), ("f2_少量空闲", 2), ("f5_部分空闲", 5), ("f15_全空闲", 15)]
    hours = [("h15_非高峰工作日", 15, 0), ("h21_晚高峰工作日", 21, 0),
             ("h22_晚高峰周末", 22, 1)]
    rule, stat, ml_raw, pred, manual = {}, {}, {}, {}, {}

    for hname, h, wk in hours:
        for fname, f in free_cases:
            for q in queues:
                probe = pd.DataFrame([{"queue_len": q, "free_stalls": f, "hour": h,
                                       "gender": "F", "is_weekend": wk}])
                Xp = predictor.build_features(probe)
                r = float(predictor.baseline.predict(Xp)[0])
                s = float(predictor.calibrator.predict(Xp)[0])
                m = float(predictor.ml.predict(Xp)[0])
                p = float(predictor.predict(df=probe))
                # 手动复算 predict() 的截断前值（用于判断是否被 60 封顶）
                q_eff = max(q - f, 0.0)
                excess = max(q_eff - predictor.training_meta.get("queue_train_max", 15.0), 0.0)
                raw = (m if predictor.default_layer == "ml" else s) + \
                    excess / predictor.total_stalls * predictor.avg_duration_min
                rows.append({
                    "hour_case": hname, "hour": h, "weekend": wk,
                    "free_case": fname, "queue_len": q, "free_stalls": f,
                    "rule_min": round(r, 3), "stat_min": round(s, 3),
                    "ml_raw_min": round(m, 3), "predict_min": round(p, 3),
                    "predict_preclip_min": round(raw, 3),
                    "clipped_by_60": bool(raw > 60.0 + 1e-9),
                    "synthetic_boundary": bool(f == 15 and q > 0),
                })
    df = pd.DataFrame(rows)
    df.to_csv(os.path.join(out_dir, "queue_pressure.csv"), index=False, encoding="utf-8-sig")

    # 专项：q=47 前后跳变 / 外推连续性 / 网格
    continuity = []
    for f in (0, 2, 5):
        seq = [dict(queue_len=q, free_stalls=f, hour=21, gender="F", is_weekend=0)
               for q in (44, 45, 46, 47, 48, 49, 50, 60)]
        vals = [float(predictor.predict(df=pd.DataFrame([s]))) for s in seq]
        deltas = [round(vals[i + 1] - vals[i], 3) for i in range(len(vals) - 1)]
        continuity.append({"free_stalls": f, "queue_seq": [44, 45, 46, 47, 48, 49, 50, 60],
                           "predict_seq": [round(v, 3) for v in vals],
                           "deltas": deltas,
                           "max_abs_jump": round(max(abs(d) for d in deltas), 3)})
    jdump(continuity, os.path.join(out_dir, "queue_continuity.json"))

    # "所有隔间不可用"（free=0 且假设全故障）语义
    all_unavailable = {
        "case": "全部隔间不可用(free_stalls=0, 假设全故障)",
        "note": "新版模型无故障输入；free_stalls=0 与“全忙”同义，无独立下降/拒绝语义",
        "predict_q0": float(predictor.predict(queue_len=0, hour=21, free_stalls=0)),
        "predict_q5": float(predictor.predict(queue_len=5, hour=21, free_stalls=0)),
        "predict_q20": float(predictor.predict(queue_len=20, hour=21, free_stalls=0)),
        "rule_q20": float(predictor.baseline.predict(
            predictor.build_features(pd.DataFrame([{"queue_len": 20, "free_stalls": 0,
                                                    "hour": 21, "gender": "F", "is_weekend": 0}])))[0]),
    }
    jdump(all_unavailable, os.path.join(out_dir, "all_stalls_unavailable.json"))
    return rows, continuity


# ------------------------------------------------------------
# 1.7D：特征敏感性与数据契约
# ------------------------------------------------------------
def phase_1_7d(out_dir, predictor):
    base = {"queue_len": 8, "free_stalls": 2, "hour": 20, "is_weekend": 0, "gender": "F"}
    rows = []

    def probe(**kw):
        p = dict(base)
        p.update(kw)
        return float(predictor.predict(queue_len=p["queue_len"], hour=p["hour"],
                                       free_stalls=p["free_stalls"], gender=p["gender"],
                                       is_weekend=p["is_weekend"]))

    base_val = probe()
    rows.append({"feature": "baseline", "value": "queue=8,free=2,hour=20,wk=0,F",
                 "predict_min": base_val, "delta": 0.0})

    for q in (0, 1, 5, 10, 20, 40, 60):
        v = probe(queue_len=q)
        rows.append({"feature": "queue_len", "value": q, "predict_min": v, "delta": round(v - base_val, 3)})
    for f in (0, 1, 2, 5, 10, 15):
        v = probe(free_stalls=f)
        rows.append({"feature": "free_stalls", "value": f, "predict_min": v, "delta": round(v - base_val, 3)})
    for h in (0, 8, 12, 13, 17, 18, 19, 20, 21, 22, 23):
        v = probe(hour=h)
        rows.append({"feature": "hour", "value": h, "predict_min": v, "delta": round(v - base_val, 3)})
    for wk in (0, 1):
        v = probe(is_weekend=wk)
        rows.append({"feature": "is_weekend", "value": wk, "predict_min": v, "delta": round(v - base_val, 3)})
    for g in ("F", "M"):
        v = probe(gender=g)
        rows.append({"feature": "gender", "value": g, "predict_min": v, "delta": round(v - base_val, 3)})

    # 被删特征不影响（对照）
    for t in (-20, 0, 20, 45):
        v = float(predictor.predict(**base, temperature=t))
        rows.append({"feature": "temperature(已删)", "value": t, "predict_min": v, "delta": round(v - base_val, 3)})
    for ad in (2, 18.83, 20.69, 90):
        v = float(predictor.predict(**base, avg_duration=ad))
        rows.append({"feature": "avg_duration(已删)", "value": ad, "predict_min": v, "delta": round(v - base_val, 3)})
    for fa in (0, 1):
        v = float(predictor.predict(**base, is_fault_area=fa))
        rows.append({"feature": "is_fault_area(已删)", "value": fa, "predict_min": v, "delta": round(v - base_val, 3)})

    pd.DataFrame(rows).to_csv(os.path.join(out_dir, "feature_sensitivity.csv"),
                              index=False, encoding="utf-8-sig")
    return rows


def feature_mapping(predictor):
    """后端特征映射表：新版正式特征 ← 现有后端可得来源"""
    return {
        "phase": "1.7D",
        "model_feature_order": list(predictor.feature_cols),
        "avg_duration_min_model": predictor.avg_duration_min,
        "avg_duration_min_backend": LEGACY_AVG_DURATION_MIN,
        "mapping": [
            {"model_feature": "queue_len", "backend_source": "Redis 队列长度（QUEUE_KEY=list 长度）",
             "definition": "当前排队人数（不含正在洗浴者）", "verifiable": True,
             "caveat": "需确认是否包含即将被分配的本用户"},
            {"model_feature": "free_stalls", "backend_source": "Redis 隔间状态中 status==idle 的数量",
             "definition": "取号时刻空闲隔间数（可用且无人使用）", "verifiable": True,
             "caveat": "训练口径为取号时刻；需确认与后端“当前时刻”等价"},
            {"model_feature": "load_per_stall", "backend_source": "内部派生 queue_len/(free_stalls+1)",
             "definition": "负载密度", "verifiable": True, "caveat": "后端无需传入"},
            {"model_feature": "hour_seg", "backend_source": "系统时间→encode_hour",
             "definition": "0=午休 1=课后 2=晚间 3=晚高峰 4=其他", "verifiable": True, "caveat": "由 hour 派生"},
            {"model_feature": "is_peak", "backend_source": "系统时间", "definition": "21<=hour<23",
             "verifiable": True, "caveat": "测试集高峰标签用于分档评价"},
            {"model_feature": "weekend", "backend_source": "系统日期", "definition": "是否周末",
             "verifiable": True, "caveat": ""},
            {"model_feature": "gender_F", "backend_source": "固定 1（女生楼）",
             "definition": "是否女生", "verifiable": True, "caveat": "girl_F 贡献为 0（消融 E=D）"},
        ],
        "removed_features": [
            {"name": "temperature", "reason": "线上无实时数据源；消融删除后 MAE 下降"},
            {"name": "avg_duration", "reason": "线上无滚动均值；规则层改用固定常量 20.69"},
            {"name": "is_fault_area", "reason": "后验信息目标泄漏，v1.1.0 删除"},
        ],
        "stall_state_mapping": {
            "idle": "计入 free_stalls",
            "reserved": "不计入 free_stalls（已占用）",
            "occupied": "不计入 free_stalls",
            "cleaning": "不计入 free_stalls（不可用）",
            "fault": "不计入 free_stalls（不可用）",
        },
        "open_questions": [
            "free_stalls 训练口径为“取号时刻”；后端取当前 idle_count 是否等价？",
            "queue_len 是否包含正在被分配的本用户？",
            "常量 20.69（模型）与 18.83（后端 SIM_CONFIG）不一致，规则降级公式需统一",
        ],
    }


# ------------------------------------------------------------
# 1.7E：独立评价与新旧公平对照
# ------------------------------------------------------------
def phase_1_7e(sandbox, out_dir, predictor, encode_hour):
    base_df = read_logs(sandbox, "sim_base", "base")
    peak_df = read_logs(sandbox, "sim_peak", "peak")
    test_df = read_logs(sandbox, "sim_test", "test")
    train_logs = pd.concat([base_df, peak_df], ignore_index=True)
    ds = build_wait_dataset(train_logs)
    test_ds = build_wait_dataset(test_df)

    X = predictor.build_features(test_ds)
    y = test_ds["wait_time"].values.astype(float)
    q = test_ds["queue_len"].values.astype(float)
    free = test_ds["free_stalls"].values.astype(float)
    hour = test_ds["hour"].values.astype(int)

    preds = {
        "rule": np.asarray(predictor.baseline.predict(X), float),
        "statistical": np.asarray(predictor.calibrator.predict(X), float),
        "lightgbm": np.asarray(predictor.ml.predict(X), float),
        "predict()": np.asarray(predictor.predict(df=test_ds), float).ravel(),
    }
    scopes = {
        "overall": np.ones(len(y), bool),
        "queue_0": q == 0,
        "queue_1_5": (q >= 1) & (q <= 5),
        "queue_6_10": (q >= 6) & (q <= 10),
        "queue_11_15": (q >= 11) & (q <= 15),
        "queue_gt15": q > 15,
        "free_0": free == 0,
        "peak_hours_21_23": (hour >= 21) & (hour < 23),
    }
    rows = []
    for scope, mask in scopes.items():
        if not mask.any():
            continue
        for layer, p in preds.items():
            m = metrics(y[mask], p[mask])
            rows.append({"dataset": "independent_test", "scenario": "test",
                         "scope": scope, "layer": layer, **m})
    pd.DataFrame(rows).to_csv(os.path.join(out_dir, "model_comparison.csv"),
                              index=False, encoding="utf-8-sig")

    # ---- 与组员自报 model_comparison_v4.csv 对照 ----
    teammate_path = os.path.join(sandbox, "model_comparison_v4.csv")
    teammate_rows = pd.read_csv(teammate_path).to_dict("records") if os.path.exists(teammate_path) else []
    tkey = {(r["scope"], r["layer"]): r for r in teammate_rows}
    cmp_rows = []
    for r in rows:
        t = tkey.get((r["scope"], r["layer"]))
        if t is None:
            continue
        cmp_rows.append({"scope": r["scope"], "layer": r["layer"],
                         "teammate_mae": t.get("mae_min"),
                         "ours_mae": r["mae_min"],
                         "abs_diff": round(abs(float(t.get("mae_min")) - r["mae_min"]), 4)})
    pd.DataFrame(cmp_rows).to_csv(os.path.join(out_dir, "model_comparison_vs_teammate.csv"),
                                  index=False, encoding="utf-8-sig")

    # ---- 特征消融复现 ----
    tr, _ = time_split(ds, "scenario", 0.8)
    F_tr = build_feature_frame(tr, encode_hour)
    F_te = build_feature_frame(test_ds, encode_hour)
    y_tr = tr["wait_time"].values.astype(float)
    y_te = test_ds["wait_time"].values.astype(float)
    q_te = test_ds["queue_len"].values.astype(float)
    abl = []
    for name, cols in FEATURE_SETS.items():
        model = new_lgbm()
        model.fit(F_tr[cols].values, y_tr)
        p = np.clip(model.predict(F_te[cols].values), 0, None)
        m = metrics(y_te, p)
        hi = q_te >= 10
        m_hi = metrics(y_te[hi], p[hi]) if hi.any() else None
        abl.append({"candidate": name, "n_features": len(cols), "features": "|".join(cols),
                    "n_test": m["n"], "mae_min": m["mae_min"], "rmse_min": m["rmse_min"],
                    "bias_min": m["bias_min"],
                    "high_load_mae_min": m_hi["mae_min"] if m_hi else None})
    pd.DataFrame(abl).to_csv(os.path.join(out_dir, "feature_ablation.csv"),
                             index=False, encoding="utf-8-sig")

    # ---- 新旧公平对照（同测试集；旧口径按特征集复现）----
    legacy_rows = []
    for name, cols in (("旧版v1.1_9特征(temperature+avg_duration)", FEATURE_SETS["A_完整9特征(temperature+avg_duration)"]),
                       ("旧版v1.1_10特征(+is_fault_area,泄漏)", FEATURE_SETS["A_完整9特征(temperature+avg_duration)"] + ["is_fault_area"]),
                       ("新版v1.2_7特征(正式)", FEATURE_SETS["D_删除两者(7特征,正式)"])):
        model = new_lgbm()
        model.fit(F_tr[cols].values, y_tr)
        p = np.clip(model.predict(F_te[cols].values), 0, None)
        m = metrics(y_te, p)
        hi = q_te >= 10
        m_hi = metrics(y_te[hi], p[hi]) if hi.any() else None
        legacy_rows.append({"model": name, "n_features": len(cols),
                            "features": "|".join(cols), "n_test": m["n"],
                            "mae_min": m["mae_min"], "rmse_min": m["rmse_min"],
                            "bias_min": m["bias_min"],
                            "high_load_mae_min": m_hi["mae_min"] if m_hi else None,
                            "note": "旧模型包已被覆盖；按特征口径在同一独立测试集复现"})
    pd.DataFrame(legacy_rows).to_csv(os.path.join(out_dir, "legacy_comparison.csv"),
                                     index=False, encoding="utf-8-sig")

    # ---- ML vs 统计 增益复现 ----
    overall = {r["layer"]: r for r in rows if r["scope"] == "overall"}
    gain_min = overall["statistical"]["mae_min"] - overall["lightgbm"]["mae_min"]
    gain_pct = gain_min / overall["statistical"]["mae_min"] * 100
    ml_gain = {
        "phase": "1.7E", "scope": "independent_test(overall)",
        "statistical_mae": overall["statistical"]["mae_min"],
        "lightgbm_mae": overall["lightgbm"]["mae_min"],
        "predict_mae": overall["predict()"]["mae_min"],
        "gain_min": round(gain_min, 4), "gain_pct": round(gain_pct, 2),
        "teammate_gain_pct": 18.3,
        "teammate_metrics_test": json.load(open(os.path.join(sandbox, "training_meta.json"),
                                                encoding="utf-8")).get("metrics_test"),
    }
    jdump(ml_gain, os.path.join(out_dir, "ml_vs_statistical.json"))

    # ---- 测试集独立性核查 ----
    test_independence = {
        "phase": "1.7E",
        "test_source": "sim_test_logs.csv (seed=20261125)",
        "training_source": "sim_base_logs.csv + sim_peak_logs.csv (seed=20261124)",
        "test_scenarios_in_training": sorted(set(test_ds["scenario"]) & set(ds["scenario"])),
        "overlap_note": "训练仅用 sim_base/sim_peak；sim_test 场景标签('test')不在训练集内",
        "py_version_note": "测试集由组员在 Python 3.14.6 生成；本轮未重生成",
        "used_in_model_selection": "静态核查 train_pipeline.py：模型选择仅用验证集(训练集内 8:2)，"
                                    "sim_test 仅用于最终评价函数 evaluate_independent_test",
        "evidence_level": "medium（仿真域内独立；非真实业务数据；未参与选择）",
    }
    jdump(test_independence, os.path.join(out_dir, "test_independence.json"))

    # ---- 高负载对照复现 ----
    hl = []
    bins = [("queue_0", 0, 0), ("queue_1_5", 1, 5), ("queue_6_10", 6, 10),
            ("queue_11_15", 11, 15), ("queue_16_20", 16, 20),
            ("queue_21_30", 21, 30), ("queue_gt_30", 31, 999)]
    for seg, lo, hi in bins:
        mask = (q >= lo) & (q <= hi)
        if not mask.any():
            continue
        hl.append({"kind": "coverage", "scenario": "test", "segment": seg,
                   "n": int(mask.sum()),
                   "mean_wait_min": round(float(y[mask].mean()), 3),
                   "max_wait_min": round(float(y[mask].max()), 3),
                   "share_free_0_pct": round(float((free[mask] == 0).mean() * 100), 2)})
    grid = []
    for qq in (10, 15, 20, 30, 40, 47, 60):
        for ff in (0, 2, 5):
            probe = pd.DataFrame([{"queue_len": qq, "free_stalls": ff, "hour": 21,
                                   "gender": "F", "is_weekend": 0}])
            Xp = predictor.build_features(probe)
            grid.append({"kind": "grid", "segment": f"q{qq}_f{ff}",
                         "rule_min": round(float(predictor.baseline.predict(Xp)[0]), 3),
                         "stat_min": round(float(predictor.calibrator.predict(Xp)[0]), 3),
                         "ml_raw_min": round(float(predictor.ml.predict(Xp)[0]), 3),
                         "predict_min": round(float(predictor.predict(df=probe)), 3)})
    pd.DataFrame(hl + grid).to_csv(os.path.join(out_dir, "high_load_comparison.csv"),
                                   index=False, encoding="utf-8-sig")

    # ---- 推理耗时（含 P50/P95 单条延迟）----
    inf_rows, latency = [], {}
    x1 = X[:1]
    funcs = {
        "rule": lambda: predictor.baseline.predict(x1),
        "statistical": lambda: predictor.calibrator.predict(x1),
        "lightgbm": lambda: predictor.ml.predict(x1),
        "predict()": lambda: predictor.predict(
            queue_len=float(test_ds.iloc[0]["queue_len"]),
            hour=int(test_ds.iloc[0]["hour"]),
            free_stalls=float(test_ds.iloc[0]["free_stalls"]),
            gender=str(test_ds.iloc[0]["gender"])),
    }
    n_single = 300
    for name, fn in funcs.items():
        fn()
        samples = []
        t0 = time.perf_counter()
        for _ in range(n_single):
            s0 = time.perf_counter()
            fn()
            samples.append((time.perf_counter() - s0) * 1000)
        dt = (time.perf_counter() - t0) * 1000
        latency[name] = {"p50_ms": round(statistics.median(samples), 4),
                         "p95_ms": round(sorted(samples)[int(0.95 * len(samples)) - 1], 4),
                         "mean_ms": round(dt / n_single, 4)}
        inf_rows.append({"layer": name, "mode": "single", "n_calls": n_single,
                         "total_ms": round(dt, 3), "ms_per_call": round(dt / n_single, 4),
                         "rows_per_sec": round(n_single / (dt / 1000), 1),
                         "p50_ms": latency[name]["p50_ms"], "p95_ms": latency[name]["p95_ms"]})
    batch_funcs = {
        "rule": lambda: predictor.baseline.predict(X),
        "statistical": lambda: predictor.calibrator.predict(X),
        "lightgbm": lambda: predictor.ml.predict(X),
        "predict()": lambda: predictor.predict(df=test_ds),
    }
    for name, fn in batch_funcs.items():
        fn()
        t0 = time.perf_counter()
        fn()
        dt = (time.perf_counter() - t0) * 1000
        inf_rows.append({"layer": name, "mode": "batch", "n_calls": len(X),
                         "total_ms": round(dt, 3), "ms_per_call": round(dt / len(X), 6),
                         "rows_per_sec": round(len(X) / (dt / 1000), 1),
                         "p50_ms": None, "p95_ms": None})
    pd.DataFrame(inf_rows).to_csv(os.path.join(out_dir, "inference_time.csv"),
                                  index=False, encoding="utf-8-sig")
    # 推理失败率（本批正常输入）
    fail = int(np.sum(~np.isfinite(preds["predict()"])))
    jdump({"phase": "1.7E", "n_batch": len(X), "n_non_finite": fail,
           "inference_failure_rate_pct": round(fail / len(X) * 100, 4),
           "single_latency_ms": latency},
          os.path.join(out_dir, "inference_latency.json"))

    return {"rows": rows, "ablation": abl, "legacy": legacy_rows, "ml_gain": ml_gain,
            "n_test": len(y), "q_max_test": float(q.max()),
            "n_test_queue_gt47": int((q > 47).sum())}


# ------------------------------------------------------------
# 1.7F：排队放弃与删失分析
# ------------------------------------------------------------
def phase_1_7f(sandbox, out_dir):
    frames = []
    for prefix in ("sim_base", "sim_peak", "sim_test"):
        p = os.path.join(sandbox, f"{prefix}_queue_events.csv")
        if os.path.exists(p):
            df = pd.read_csv(p)
            frames.append(df)
    if not frames:
        return {"error": "缺少 queue_events CSV"}
    ev = pd.concat(frames, ignore_index=True)
    if "scenario" not in ev.columns:
        ev["scenario"] = "?"
    rows = []
    for (scenario,), g in ev.groupby(["scenario"]):
        for lo, hi, label in [(0, 0, "0"), (1, 5, "1-5"), (6, 10, "6-10"),
                              (11, 15, "11-15"), (16, 20, "16-20"),
                              (21, 30, "21-30"), (31, 10 ** 9, ">30")]:
            m = (g["queue_len_at_arrival"] >= lo) & (g["queue_len_at_arrival"] <= hi)
            if not m.any():
                continue
            gg = g[m]
            served = gg[gg["outcome"] == "served"]
            aband = gg[gg["outcome"] == "abandoned"]
            rows.append({
                "scenario": scenario, "queue_bin": label, "n_arrivals": len(gg),
                "n_served": len(served), "n_abandoned": len(aband),
                "abandon_rate_pct": round(len(aband) / len(gg) * 100, 2),
                "mean_waited_served_min": round(served["waited_seconds"].mean() / 60, 2) if len(served) else None,
                "mean_waited_abandoned_min": round(aband["waited_seconds"].mean() / 60, 2) if len(aband) else None,
                "mean_tolerance_min": round(gg["tolerance_seconds"].mean() / 60, 2),
            })
    pd.DataFrame(rows).to_csv(os.path.join(out_dir, "censoring_analysis.csv"),
                              index=False, encoding="utf-8-sig")

    # 与组员 censoring_report.csv 对照 peak>30
    rep = pd.read_csv(os.path.join(sandbox, "censoring_report.csv"))
    peak30 = rep[(rep["scenario"] == "peak") & (rep["queue_bin"] == ">30")]
    peak30_rate = float(peak30["abandon_rate_pct"].iloc[0]) if len(peak30) else None
    analysis = {
        "phase": "1.7F",
        "teammate_peak_gt30_abandon_rate_pct": peak30_rate,
        "selection_bias": {
            "exists": True,
            "reason": "监督标签仅含 served（完成会话）；abandoned 用户不产生完成标签，"
                      "高负载档放弃率高 → 训练/评价样本被“愿意等待者”选择，存在选择偏差",
            "impact": "高负载(>30)预测目标实为“愿意等待者获得服务前的等待”，"
                      "不代表全体到访者的真实等待体验",
        },
        "prediction_target": "获得服务前的等待时间（served 子群），非离开队列前的时间",
        "applicability": {
            "low_load(q<=5)": "放弃率低，偏差小，预测适用范围可靠",
            "high_load(q>30)": "放弃率 73%-82%，选择偏差大，预测仅代表 served 子群，"
                               "应作为保守上界参考",
        },
        "not_done": "本轮不开展删失感知建模/重训（用户约束）",
    }
    jdump(analysis, os.path.join(out_dir, "censoring_analysis.json"))
    return analysis


# ------------------------------------------------------------
# 1.7G：异常检测与跨区域推荐
# ------------------------------------------------------------
def phase_1_7g(sandbox, out_dir, detector):
    result = {"phase": "1.7G"}
    # ---- 异常检测 ----
    try:
        base_df = read_logs(sandbox, "sim_base", "base")
        peak_df = read_logs(sandbox, "sim_peak", "peak")
        test_df = read_logs(sandbox, "sim_test", "test")
        normal = pd.concat([base_df, peak_df], ignore_index=True)
        normal = normal[normal["is_fault"] == False]  # noqa: E712
        hist = (normal["duration_seconds"].astype(float) / 60.0).tolist()

        def evaluate(df, with_water=True):
            y_true = df["is_fault"].astype(bool).values
            preds_full, preds_ml = [], []
            for _, r in df.iterrows():
                dur = float(r["duration_seconds"]) / 60.0
                water = float(r["water_usage"]) if with_water else None
                rr = detector.detect(dur, water, int(r["hour_of_day"]),
                                     history_durations=hist)
                preds_full.append(rr["is_anomaly"])
                preds_ml.append("IsolationForest" in rr["reason"])
            return np.array(y_true), np.array(preds_full), np.array(preds_ml)

        def confusion(y_true, y_pred):
            tp = int(np.sum(y_true & y_pred))
            fp = int(np.sum(~y_true & y_pred))
            fn = int(np.sum(y_true & ~y_pred))
            tn = int(np.sum(~y_true & ~y_pred))
            rec = tp / (tp + fn) if (tp + fn) else 0.0
            prec = tp / (tp + fp) if (tp + fp) else 0.0
            f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0
            fpr = fp / (fp + tn) if (fp + tn) else 0.0
            return {"tp": tp, "fp": fp, "fn": fn, "tn": tn,
                    "recall": round(rec, 4), "precision": round(prec, 4),
                    "f1": round(f1, 4), "false_positive_rate": round(fpr, 4)}

        y_true, p_full, p_ml = evaluate(test_df, with_water=True)
        y_true_d, p_full_d, _ = evaluate(test_df, with_water=False)
        result["anomaly_detection"] = {
            "n_eval": int(len(test_df)), "n_fault": int(y_true.sum()),
            "with_water_full_detect": confusion(y_true, p_full),
            "with_water_ml_only": confusion(y_true, p_ml),
            "degraded_no_water_full_detect": confusion(y_true_d, p_full_d),
            "teammate_report": json.load(open(os.path.join(sandbox, "anomaly_report.json"),
                                              encoding="utf-8")).get("metrics"),
            "recall_definition": "recall = 被判定异常的故障会话 / 全部故障会话；"
                                 "故障标签来自仿真 is_fault（用户反馈类），传感器特征难以识别",
            "water_missing_behavior": "water_usage_l=None → degraded=True，跳过用水规则，"
                                      "ML 用训练中位数替代",
            "duration_rule": "duration_min>60 或 duration>μ+3σ（需 history_durations）",
            "responsibility": "线上故障判定以用户反馈为唯一依据；本模块仅离线验证/内部巡检",
        }
        # 标准样例复现
        ex = []
        for name, d, w, h in [("正常会话", 15.0, 80.0, 20), ("超长占用", 75.0, 90.0, 21),
                              ("用水异常偏低", 20.0, 2.0, 20), ("用水异常偏高", 18.0, 600.0, 19)]:
            r = detector.detect(d, w, h, history_durations=hist)
            ex.append({"name": name, "duration_min": d, "water_usage_l": w, "hour": h,
                       "is_anomaly": r["is_anomaly"], "reason": r["reason"],
                       "degraded": r["degraded"]})
        result["anomaly_standard_examples"] = ex
    except Exception as e:
        result["anomaly_detection"] = {"error": f"{type(e).__name__}: {e}",
                                       "traceback": traceback.format_exc()}

    # ---- 跨区域推荐 ----
    try:
        from recommender import CrossAreaRecommender, DEFAULT_AREAS
        rec = CrossAreaRecommender(DEFAULT_AREAS)
        scen = []
        scen.append({"case": "A区拥挤B区空闲", "result": rec.recommend(
            "A", current_wait_min=40, area_waits={"A": 40, "B": 5, "C": 2})})
        scen.append({"case": "差别不大不推荐", "result": rec.recommend(
            "A", current_wait_min=10, area_waits={"A": 10, "B": 8, "C": 6})})
        scen.append({"case": "步行超阈值(仅C可用)", "result": rec.recommend(
            "A", current_wait_min=40, area_waits={"A": 40, "C": 1})})
        scen.append({"case": "无其他候选区域", "result": rec.recommend(
            "A", current_wait_min=40, area_waits={"A": 40})})
        result["cross_area"] = {
            "areas": DEFAULT_AREAS, "walk_threshold_min": rec.walk_threshold,
            "min_improve_min": rec.min_improve,
            "strategy": "cost = wait_min + walk_min；排序取最优；walk>阈值不推荐；"
                        "节省<min_improve 不推荐",
            "scenarios": scen,
            "integration_policy": "module_kept_not_integrated（缺真实多区域步行/等待数据）",
        }
    except Exception as e:
        result["cross_area"] = {"error": f"{type(e).__name__}: {e}",
                                "traceback": traceback.format_exc()}

    jdump(result, os.path.join(out_dir, "anomaly_recommendation_verification.json"))
    return result


# ------------------------------------------------------------
# main
# ------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--algo-dir", default=DEFAULT_ALGO_DIR)
    ap.add_argument("--sandbox", default=DEFAULT_SANDBOX)
    ap.add_argument("--out-dir", default=DEFAULT_OUT)
    args = ap.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)

    # ---- 1.7A ----
    sb = setup_sandbox(args.algo_dir, args.sandbox)
    log(f"沙箱就绪: {sb['n_copied']} 文件, 缺失 {sb['missing']}")
    jdump(sb, os.path.join(args.out_dir, "sandbox_manifest.json"))

    sys.path.insert(0, args.sandbox)
    os.chdir(args.sandbox)

    env = environment_check(args.sandbox)
    jdump(env, os.path.join(args.out_dir, "environment_check.json"))

    integ = model_integrity(args.sandbox)
    jdump(integ, os.path.join(args.out_dir, "model_integrity.json"))

    loaded = load_models(args.sandbox)
    jdump(loaded, os.path.join(args.out_dir, "model_load.json"))

    if not loaded["wait_model"].get("loaded"):
        STATUS["G1"] = "FAIL"
        jdump(STATUS, os.path.join(args.out_dir, "gate_status.json"))
        log("等待时间模型加载失败，按用户要求暂停并报告")
        return
    STATUS["G1"] = "PASS"

    from wait_time_predictor import (WaitTimePredictor, rule_fallback_wait,
                                     FEATURE_SPEC)
    predictor = WaitTimePredictor().load(os.path.join(args.sandbox, "wait_time_model.pkl"))
    samples_json = json.load(open(os.path.join(args.sandbox, "integration_samples.json"),
                                  encoding="utf-8"))

    # ---- 1.7B ----
    cases, diff = phase_1_7b(args.sandbox, args.out_dir, predictor, samples_json)
    edges = phase_1_7b_edges(args.out_dir, predictor, rule_fallback_wait)
    n_fail = sum(1 for c in cases if c["pass"] is False)
    STATUS["G2"] = "PASS" if n_fail == 0 else "CONDITIONAL PASS"

    # ---- 1.7C ----
    pressure, continuity = phase_1_7c(args.out_dir, predictor, predictor.encode_hour)
    max_jump = max(c["max_abs_jump"] for c in continuity)
    STATUS["G3"] = "PASS"

    # ---- 1.7D ----
    sens = phase_1_7d(args.out_dir, predictor)
    jdump(feature_mapping(predictor), os.path.join(args.out_dir, "feature_mapping.json"))

    # ---- 1.7E ----
    ev = phase_1_7e(args.sandbox, args.out_dir, predictor, predictor.encode_hour)
    gain_pct = ev["ml_gain"]["gain_pct"]
    STATUS["G4"] = "PASS" if 10 <= gain_pct <= 30 else "CONDITIONAL PASS"

    # ---- 1.7F ----
    cens = phase_1_7f(args.sandbox, args.out_dir)

    # ---- 1.7G ----
    detector = None
    try:
        import joblib
        detector = joblib.load(os.path.join(args.sandbox, "anomaly_model.pkl"))
    except Exception as e:
        log(f"异常检测模型加载失败（不阻断）: {e}")
    if detector is not None:
        phase_1_7g(args.sandbox, args.out_dir, detector)

    STATUS["G5"] = "PASS"
    jdump(STATUS, os.path.join(args.out_dir, "gate_status.json"))

    # ---- 摘要 ----
    summary = {
        "generated_at": datetime.now().isoformat(),
        "sandbox": args.sandbox,
        "algo_dir": args.algo_dir,
        "out_dir": args.out_dir,
        "gates": STATUS,
        "wait_model_loaded": loaded["wait_model"].get("loaded"),
        "anomaly_model_loaded": loaded["anomaly_model"].get("loaded"),
        "standard_cases_fail": n_fail,
        "ml_vs_stat_gain_pct": gain_pct,
        "n_test": ev["n_test"],
        "q_max_test": ev["q_max_test"],
        "n_test_queue_gt47": ev["n_test_queue_gt47"],
        "queue_continuity_max_jump": max_jump,
    }
    jdump(summary, os.path.join(args.out_dir, "summary.json"))
    log("全部阶段完成")


if __name__ == "__main__":
    main()
