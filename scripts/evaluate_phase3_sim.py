#!/usr/bin/env python
# -*- coding: utf-8 -*-
# 归属: 算法集成 | Phase 3 §4.2 受控仿真评价（低 / 中 / 高负载，固定随机种子）
"""
在独立算法环境 .venv-algo 下运行（需要 lightgbm / pandas / numpy）：

    .venv-algo/bin/python scripts/evaluate_phase3_sim.py

目的
    以**可复现的受控离散事件仿真**生成有效等待标签，对**相同预测快照**比较四层：
      · MVP rule        —— 原 main.py /predict 规则（整数秒口径）
      · v1.2.0 rule     —— RuleBasedWaitEstimator（规则降级层）
      · statistical     —— StatisticalCalibrator（统计校正层）
      · ML (LightGBM)   —— 正式模型层

方法（明确、可复现）
  · 固定随机种子（每个负载一个种子）；到达为泊松过程；服务时长 ~ N(1130s, 450s)
    截断到 [300, 2700]s；15 个隔间；FIFO 调度；最大等待容忍 360s。
  · 每个「入队用户」在**入队时刻**采集快照：queue_len = 入队前队列人数，
    free_stalls = 当时空闲隔间数，hour/weekend/gender_F 与生产语义一致。
  · 标签 = 该用户真实等待（被分配到隔间时间 - 入队时间，分钟）。
    未完成等待（超时/放弃）**计入删失**，绝不被记为 0 等待。

重要局限（不得忽略）
  · 本结果为 **data_source=simulation** 的受控仿真数据，**不是真实业务数据**，
    也不是高速演示数据；仅用于层间**相对比较**，不得作为生产精度证据。
  · 仿真生成过程与模型训练数据同源假设不同，绝对 MAE/RMSE 只反映
    「在本仿真负载模型下的相对表现」，不代表真实世界误差。
  · 不重新训练、不替换模型；只读调用已加载的 v1.2.0 模型。

输出：results/algorithm_active_integration/phase3_simulation_eval.json
      results/algorithm_active_integration/phase3_simulation_eval.csv
"""

from __future__ import annotations

import csv
import json
import math
import os
import random
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "algorithms", "v1.2.0"))

OUT_DIR = os.path.join(ROOT, "results", "algorithm_active_integration")

# ---- 仿真参数（与 simulator.SIM_CONFIG 对齐）----
TOTAL_STALLS = 15
MEAN_DURATION_S = 1130.0
STD_DURATION_S = 450.0
MIN_DURATION_S = 300.0
MAX_DURATION_S = 2700.0
MAX_WAIT_TOLERANCE_S = 360.0          # 题 5：最大等待容忍
MVP_AVG_SECONDS = 1130.0              # 原 MVP 口径整数秒
SIM_DT = 1.0
HORIZON_S = 8 * 3600                  # 每场景 8 小时
WARMUP_S = 1800.0                     # 前 30 分钟预热（不计入评价）

# ---- 三个负载场景（固定种子 / 明确参数）----
# rho = 到达率 * 平均服务时长 / 隔间数（系统利用率）
SCENARIOS = {
    "low":  {"rho": 0.5, "hour": 14, "seed": 20260301, "weekend": False},
    "mid":  {"rho": 0.9, "hour": 20, "seed": 20260302, "weekend": False},
    "high": {"rho": 1.3, "hour": 21, "seed": 20260303, "weekend": True},
}


def service_time(rng: random.Random) -> float:
    d = rng.gauss(MEAN_DURATION_S, STD_DURATION_S)
    return min(max(d, MIN_DURATION_S), MAX_DURATION_S)


def poisson(rng: random.Random, lam: float) -> int:
    if lam <= 0:
        return 0
    limit = math.exp(-lam)
    k, p = 0, 1.0
    while True:
        k += 1
        p *= rng.random()
        if p <= limit:
            return k - 1


# ============================================================
# 离散事件仿真（时间步进 dt=1s；FIFO；超时删失）
# ============================================================
def simulate(cfg: dict):
    rng = random.Random(cfg["seed"])
    lam = cfg["rho"] * TOTAL_STALLS / MEAN_DURATION_S     # 到达率（人/秒）
    remaining = [0.0] * TOTAL_STALLS                       # 隔间剩余占用秒
    queue = []                                             # [{"join_t", "snap"}]
    served = []                                            # [{"snap", "wait_min"}]
    censored = 0
    n_arrive = 0
    max_queue = 0
    t = 0.0
    while t < HORIZON_S:
        t += SIM_DT
        # 1) 隔间推进
        for i in range(TOTAL_STALLS):
            if remaining[i] > 0:
                remaining[i] -= SIM_DT
        # 2) 释放 -> FIFO 分配
        for i in range(TOTAL_STALLS):
            if remaining[i] <= 0 and queue:
                u = queue.pop(0)
                wait_min = (t - u["join_t"]) / 60.0
                remaining[i] = service_time(rng)
                if t >= WARMUP_S:
                    served.append({"snap": u["snap"], "wait_min": wait_min})
        # 3) 到达
        for _ in range(poisson(rng, lam * SIM_DT)):
            n_arrive += 1
            idle_now = sum(1 for x in remaining if x <= 0)
            snap = {"queue_len": float(len(queue)),
                    "free_stalls": float(idle_now),
                    "hour": cfg["hour"],
                    "is_weekend": bool(cfg["weekend"])}
            free_idx = next((i for i in range(TOTAL_STALLS) if remaining[i] <= 0), None)
            if free_idx is not None:
                remaining[free_idx] = service_time(rng)
                if t >= WARMUP_S:
                    served.append({"snap": snap, "wait_min": 0.0})
            else:
                queue.append({"join_t": t, "snap": snap})
        # 4) FIFO 队首超时（未完成等待 -> 删失，不记 0）
        while queue and (t - queue[0]["join_t"]) > MAX_WAIT_TOLERANCE_S:
            queue.pop(0)
            if t >= WARMUP_S:
                censored += 1
        max_queue = max(max_queue, len(queue))
    return {"lam": lam, "n_arrive": n_arrive, "served": served,
            "censored": censored, "max_queue": max_queue}


# ============================================================
# 四层预测
# ============================================================
def mvp_rule_min(q: float, f: float) -> float:
    if f <= 0:
        sec = q * MVP_AVG_SECONDS
    else:
        sec = int(q / f * MVP_AVG_SECONDS)
    return round(sec / 60.0, 1)


def v12_rule_min(q: float, f: float, avg_min: float = 20.69) -> float:
    q = min(max(q, 0.0), 1e4)
    f = min(max(f, 0.0), float(TOTAL_STALLS))
    q_eff = max(q - f, 0.0)
    wait = (0.0 if f > 0 else avg_min / (TOTAL_STALLS + 1.0)) \
        + q_eff / TOTAL_STALLS * avg_min
    return round(min(max(wait, 0.0), 60.0), 1)


def predict_layers(pred, snaps):
    import numpy as np
    import pandas as pd
    df = pd.DataFrame([{
        "queue_len": s["queue_len"], "free_stalls": s["free_stalls"],
        "hour": s["hour"], "gender": "F",
        "is_weekend": int(bool(s["is_weekend"])),
    } for s in snaps])
    X = pred.build_features(df)
    rule = np.asarray(pred.baseline.predict(X), dtype=float)
    stat = np.asarray(pred.calibrator.predict(X), dtype=float)
    ml = np.asarray(pred.ml.predict(X), dtype=float)
    mvp = np.asarray([mvp_rule_min(s["queue_len"], s["free_stalls"]) for s in snaps],
                     dtype=float)
    return {"mvp_rule": mvp, "v12_rule": rule, "statistical": stat, "ml": ml}


def metrics(y, p):
    import numpy as np
    y = np.asarray(y, dtype=float)
    p = np.asarray(p, dtype=float)
    n = int(len(y))
    if n == 0:
        return {"n": 0, "mae": None, "rmse": None, "bias": None}
    return {
        "n": n,
        "mae": round(float(np.mean(np.abs(p - y))), 4),
        "rmse": round(float(np.sqrt(np.mean((p - y) ** 2))), 4),
        "bias": round(float(np.mean(p - y)), 4),
    }


def scope_of(q):
    if q == 0:
        return "queue_0"
    if q <= 5:
        return "queue_1_5"
    return "queue_ge6"


def main():
    import wait_time_predictor as W
    try:
        from lightgbm import LGBMRegressor  # noqa: F401
        backend = "LightGBM"
    except ImportError:
        backend = "sklearn-GBDT"

    pred = W.WaitTimePredictor()
    pred.load(os.path.join(ROOT, "algorithms", "v1.2.0", "models", "wait_time_model.pkl"))

    os.makedirs(OUT_DIR, exist_ok=True)
    rows = []
    per_load = {}
    for name, cfg in SCENARIOS.items():
        sim = simulate(cfg)
        served = sim["served"]
        y = [r["wait_min"] for r in served]
        snaps = [r["snap"] for r in served]
        layers = predict_layers(pred, snaps)
        n_total = len(served) + sim["censored"]
        cens_pct = round(100.0 * sim["censored"] / n_total, 2) if n_total else 0.0

        entry = {
            "scenario": name, "rho": cfg["rho"], "hour": cfg["hour"],
            "seed": cfg["seed"], "weekend": cfg["weekend"],
            "arrival_rate_per_s": round(sim["lam"], 6),
            "n_arrivals": sim["n_arrive"],
            "valid_labels": len(served),
            "censored": sim["censored"],
            "censored_pct": cens_pct,
            "max_queue": sim["max_queue"],
            "layers_overall": {}, "layers_by_scope": {},
        }
        for layer, p in layers.items():
            entry["layers_overall"][layer] = metrics(y, p)
            # 按队列长度分层
            scope_rows = {}
            for scope in ("queue_0", "queue_1_5", "queue_ge6"):
                idx = [i for i, s in enumerate(snaps) if scope_of(s["queue_len"]) == scope]
                if not idx:
                    continue
                yy = [y[i] for i in idx]
                pp = [float(p[i]) for i in idx]
                scope_rows[scope] = metrics(yy, pp)
            entry["layers_by_scope"][layer] = scope_rows
        per_load[name] = entry
        print("\n=== 场景 %s (rho=%.1f, hour=%d, seed=%d) ==="
              % (name, cfg["rho"], cfg["hour"], cfg["seed"]))
        print("  到达=%d 有效标签=%d 删失=%d (%.2f%%) 最大队列=%d"
              % (sim["n_arrive"], len(served), sim["censored"], cens_pct, sim["max_queue"]))
        for layer, m in entry["layers_overall"].items():
            if m["n"]:
                print("    %-12s n=%-4d MAE=%-8.4f RMSE=%-8.4f Bias=%+.4f"
                      % (layer, m["n"], m["mae"], m["rmse"], m["bias"]))
        for layer, scopes in entry["layers_by_scope"].items():
            for scope, m in scopes.items():
                rows.append({"scenario": name, "scope": scope, "layer": layer,
                             "n": m["n"], "mae_min": m["mae"], "rmse_min": m["rmse"],
                             "bias_min": m["bias"], "data_source": "simulation"})

    summary = {
        "phase": "3-sim-eval", "generated_at": datetime.now().isoformat(),
        "method": "controlled discrete-event queueing simulation (fixed seed)",
        "data_source": "simulation",
        "disclaimer": ("受控仿真数据，非真实业务数据，亦非高速演示；仅用于层间相对比较，"
                       "不得作为生产精度证据；不重新训练/不替换模型。"),
        "config": {
            "total_stalls": TOTAL_STALLS, "mean_duration_s": MEAN_DURATION_S,
            "std_duration_s": STD_DURATION_S,
            "min_max_duration_s": [MIN_DURATION_S, MAX_DURATION_S],
            "max_wait_tolerance_s": MAX_WAIT_TOLERANCE_S,
            "horizon_s": HORIZON_S, "warmup_s": WARMUP_S, "dt_s": SIM_DT,
            "model_version": "v1.2.0", "ml_backend": backend,
        },
        "scenarios": per_load,
        "by_scope_rows": rows,
    }
    with open(os.path.join(OUT_DIR, "phase3_simulation_eval.json"), "w",
              encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    with open(os.path.join(OUT_DIR, "phase3_simulation_eval.csv"), "w",
              newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["scenario", "scope", "layer", "n",
                                          "mae_min", "rmse_min", "bias_min",
                                          "data_source"])
        w.writeheader()
        for r in rows:
            w.writerow(r)
    print("\n已写出 results/algorithm_active_integration/phase3_simulation_eval.{json,csv}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
