#!/usr/bin/env python
# -*- coding: utf-8 -*-
# 归属: 算法集成 | Phase 1.8H：独立推理运行时与运行期适配层验证
"""
Phase 1.8H 独立测试与回归验证（正常 / 异常 / 回归 三组）。

正常组：
  · 主/算法环境隔离（主 .venv 无 ML 库；.venv-algo 有）
  · 冷启动耗时、health、model_info、C1–C8 标准样例
  · 连续 100 次预测、端到端 IPC 耗时、多调用方并发（含请求/响应 ID 一致性）

异常组：
  · 非法输入（NaN/Inf/负数/越界/字符串/None/非法组合）
  · 子进程启动失败、运行中被终止、推理超时与迟到响应
  · stdout 协议污染、stderr 大量输出稳定性、重启退避与限次

回归组：
  · 算法关闭时不启动新版推理进程 + 原 MVP 公式一致性
  · 模型运行故障降级 v12_rule（不依赖 ML 库）
  · 新旧模型分别加载与模块路径核对
  · 多次启动/关闭、无残留子进程

另含：独立于客户端的「原始协议一致性」探测（request_id 严格配对、stdout 纯净）。

推荐用主 .venv 运行（证明主环境不依赖任何 ML 库，推理经 .venv-algo 子进程完成）：
    .venv/bin/python scripts/verify_algorithm_runtime.py
也兼容 .venv-algo。

只读约束：不写 Redis、不改算法源码、不改主 .venv、不监听网络端口、不 pull/merge/push。
结果写入 results/algorithm_integration_v12/。退出码：0 全通过 / 1 有失败。
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import select
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from algo_runtime import protocol as P  # noqa: E402
from algo_runtime import client as C  # noqa: E402
from algo_runtime.client import (  # noqa: E402
    AlgoInferenceClient, AlgoRuntimeError, AlgoUnavailableError,
    AlgoTimeoutError, AlgoInferenceError, AlgoInvalidInputError,
)
import algo_service as S  # noqa: E402

ALGO_DIR = os.path.join(ROOT, "algorithms", "v1.2.0")
LEGACY_DIR = os.path.join(ROOT, "algorithms")
SOURCE = os.path.join(ALGO_DIR, "SOURCE.json")
WORKER = os.path.join(ROOT, "algo_runtime", "inference_worker.py")
ALGO_PY = os.path.join(ROOT, ".venv-algo", "bin", "python")
MAIN_PY = os.path.join(ROOT, ".venv", "bin", "python")
LEGACY_WAIT_MODEL = os.path.join(LEGACY_DIR, "models", "wait_time_model.pkl")
V12_WAIT_MODEL = os.path.join(ALGO_DIR, "models", "wait_time_model.pkl")

# C1–C7 期望区间（来自 algorithms/v1.2.0/contract/integration_contract.py）
C_CASES = [
    ("C1", dict(queue_len=0, free_stalls=8, hour=15), [0.0, 0.5]),
    ("C2", dict(queue_len=2, free_stalls=5, hour=20), [0.0, 3.0]),
    ("C3", dict(queue_len=6, free_stalls=2, hour=20), [1.0, 7.0]),
    ("C4", dict(queue_len=12, free_stalls=0, hour=21), [5.0, 20.0]),
    ("C5", dict(queue_len=8, free_stalls=0, hour=21), [3.0, 15.0]),
    ("C6", dict(queue_len=5, free_stalls=1, hour=20), [1.0, 12.0]),
    ("C7", dict(queue_len=6, hour=21), [0.0, 25.0]),
]

# ------------------------------------------------------------
# 结果收集
# ------------------------------------------------------------
RUN = {
    "meta": {
        "phase": "1.8H",
        "generated_at": datetime.now().isoformat(),
        "python_version": platform.python_version(),
        "python_executable": sys.executable,
        "platform": platform.platform(),
        "root": ROOT,
        "algo_python": ALGO_PY,
        "main_python": MAIN_PY,
    },
    "sections": {},
    "all_checks": [],
}
_CUR = {"name": None}


def section(name):
    _CUR["name"] = name
    RUN["sections"].setdefault(name, {"checks": [], "metrics": {}, "error": None})
    print("\n=== %s ===" % name)


def check(name, cond, detail=""):
    rec = {"name": name, "pass": bool(cond), "detail": str(detail)}
    RUN["sections"][_CUR["name"]]["checks"].append(rec)
    RUN["all_checks"].append(rec)
    print("  %-5s %s%s" % ("PASS" if cond else "FAIL", name,
                           ("  [%s]" % detail) if detail else ""))
    return bool(cond)


def metric(k, v):
    RUN["sections"][_CUR["name"]]["metrics"][k] = v


def guard(fn, *a, **k):
    try:
        fn(*a, **k)
    except Exception as e:  # noqa: BLE001 - 单节失败不应中断整体
        check("SEC 异常:%s" % fn.__name__, False, "%s: %s" % (type(e).__name__, e))
        RUN["sections"][_CUR["name"]]["error"] = "%s: %s" % (type(e).__name__, e)
        traceback.print_exc()


# ------------------------------------------------------------
# 工具
# ------------------------------------------------------------
def probe_import(py, mods):
    """在目标解释器内尝试 import 指定模块；返回 (rc, stdout, stderr)。"""
    code = "import %s" % ", ".join(mods)
    try:
        p = subprocess.run([py, "-c", code], capture_output=True, text=True, timeout=30)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except (OSError, subprocess.SubprocessError) as e:
        return -1, "", "%s: %s" % (type(e).__name__, e)


def residual_worker_pids():
    """返回当前残留的 inference_worker.py 进程命令行列表（无匹配则为空列表）。"""
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,command="],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    pids = []
    for line in out.splitlines():
        s = line.strip()
        if "inference_worker.py" in s:
            pids.append(s)
    return pids


def read_line_timeout(stream, timeout):
    r, _, _ = select.select([stream], [], [], timeout)
    if not r:
        return None
    return stream.readline()


def real_client(**kw):
    kw.setdefault("algo_dir", ALGO_DIR)
    kw.setdefault("source_path", SOURCE)
    kw.setdefault("python_executable", ALGO_PY)
    kw.setdefault("worker_path", WORKER)
    kw.setdefault("register_atexit", False)
    return AlgoInferenceClient(**kw)


# ------------------------------------------------------------
# 假 worker（用于协议污染 / stderr 洪泛 / 超时迟到 / 崩溃 等确定性构造）
# ------------------------------------------------------------
_FAKE_TEMPLATE = r'''# -*- coding: utf-8 -*-
import argparse, json, os, sys, time

MODE = "__MODE__"
PREDS = {"n": 0}

if MODE == "bootfail":   # 启动即退出（用于验证重启退避与限次）
    sys.exit(2)


def out(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def log(m):
    sys.stderr.write("[fake:%s] %s\n" % (MODE, m))
    sys.stderr.flush()


def ok(rid, result):
    out({"protocol_version": "1.0", "request_id": rid, "status": "ok",
         "result": result, "error": None})


ap = argparse.ArgumentParser()
ap.add_argument("--algo-dir", default="")
ap.add_argument("--source", default="")
ap.add_argument("--no-integrity", action="store_true")
ap.parse_known_args()
log("start mode=%s pid=%d" % (MODE, os.getpid()))

for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    try:
        msg = json.loads(line)
    except Exception:
        continue
    rid = msg.get("request_id", "")
    act = msg.get("action")
    if act == "shutdown":
        ok(rid, {"shutdown": True})
        break
    if act == "health":
        if MODE == "pollute":
            sys.stdout.write(">>> NOT JSON <<<\n")
            sys.stdout.flush()
            out({"no_request_id": 1})
        ok(rid, {"status": "healthy", "model_loaded": True, "pid": os.getpid()})
        continue
    if act == "model_info":
        ok(rid, {"algorithm_version": "fake", "source_commit": "fake",
                 "model_sha256": "0" * 64, "feature_cols": []})
        continue
    if act == "predict_wait":
        payload = msg.get("payload") or {}
        if MODE == "crash":
            os._exit(3)
        if MODE == "hang":
            time.sleep(1.0)
        if MODE == "late_once":
            PREDS["n"] += 1
            if PREDS["n"] == 1:
                time.sleep(0.8)
        if MODE == "stderr_flood":
            for i in range(50000):
                sys.stderr.write("noise line %06d ................................\n" % i)
            sys.stderr.flush()
        if MODE == "pollute":
            sys.stdout.write("this is not json\n")
            sys.stdout.flush()
            out({"still_not_a_response": True})
        # echo 模式：把 queue_len 回显到 wait_min，用于验证请求/响应配对
        echo = payload.get("queue_len")
        ok(rid, {"wait_min": echo, "layer": "ml", "model_sha256": "0" * 64,
                 "rid_echo": rid})
        continue
'''

_fake_dir = None


def make_fake_worker(mode):
    global _fake_dir
    if _fake_dir is None:
        _fake_dir = tempfile.mkdtemp(prefix="algo_fake_worker_")
    path = os.path.join(_fake_dir, "fake_worker_%s.py" % mode)
    with open(path, "w", encoding="utf-8") as f:
        f.write(_FAKE_TEMPLATE.replace("__MODE__", mode))
    return path


def fake_client(mode, **kw):
    kw.setdefault("algo_dir", _fake_dir or ROOT)
    kw.setdefault("source_path", os.path.join(ALGO_DIR, "SOURCE.json"))
    kw.setdefault("python_executable", sys.executable)
    kw.setdefault("worker_path", make_fake_worker(mode))
    kw.setdefault("register_atexit", False)
    kw.setdefault("require_integrity", False)
    kw.setdefault("startup_timeout_s", 5.0)
    kw.setdefault("request_timeout_s", 3.0)
    return AlgoInferenceClient(**kw)


# ============================================================
# 组 A：环境与隔离
# ============================================================
def group_environment():
    section("A. 环境与依赖隔离")

    if os.path.exists(MAIN_PY):
        rc, _, err = probe_import(MAIN_PY, ["joblib"])
        check("主 .venv 不能 import joblib（无 ML 依赖）", rc != 0,
              err.splitlines()[-1] if err else "rc=%d" % rc)
        rc2, _, _ = probe_import(MAIN_PY, ["numpy"])
        metric("main_venv_numpy_importable", rc2 == 0)
        check("主 .venv 仍可 import numpy（业务依赖保留）", rc2 == 0)
    else:
        metric("main_venv_present", False)

    rc, _, err = probe_import(ALGO_PY, ["joblib", "lightgbm", "sklearn"])
    check(".venv-algo 可 import joblib/lightgbm/sklearn", rc == 0,
          err.splitlines()[-1] if err else "rc=%d" % rc)

    # 探针：导入 algo_service 后不应引入任何 ML 库
    code = ("import sys, algo_service; "
            "print([m for m in ('lightgbm','sklearn','joblib','scipy') "
            "if m in sys.modules])")
    p = subprocess.run([sys.executable, "-c", code], capture_output=True,
                       text=True, cwd=ROOT, timeout=60)
    leaked = p.stdout.strip()
    check("导入 algo_service 不引入 ML 库", p.returncode == 0 and leaked == "[]",
          "leaked=%s rc=%d" % (leaked, p.returncode))


# ============================================================
# 组 B：正常路径
# ============================================================
def group_normal():
    section("B. 正常路径（客户端 / 协议 / 性能）")
    cli = real_client()
    try:
        # B1 冷启动耗时（含子进程拉起 + 模型加载 + 健康自检）
        t0 = time.perf_counter()
        cli.ensure_started()
        metric("cold_start_ms", round((time.perf_counter() - t0) * 1000.0, 2))
        check("冷启动成功且进程存活", cli.is_alive() and cli.pid, "pid=%s" % cli.pid)

        # B2 health
        h = cli.health()
        check("health.model_loaded=True", h.get("model_loaded") is True, str(h))

        # B3 model_info
        mi = cli.model_info()
        metric("model_info", mi)
        check("algorithm_version=v1.2.0", mi.get("algorithm_version") == "v1.2.0",
              str(mi.get("algorithm_version")))
        check("source_commit 以 d4f7e41 开头",
              str(mi.get("source_commit", "")).startswith("d4f7e41"),
              str(mi.get("source_commit")))
        check("feature_cols 为 7 特征", len(mi.get("feature_cols", [])) == 7,
              str(mi.get("feature_cols")))
        check("output_cap_min == 60", mi.get("output_cap_min") == 60.0,
              str(mi.get("output_cap_min")))
        check("backend == LightGBM", mi.get("backend") == "LightGBM",
              str(mi.get("backend")))

        # B4 C1–C7 + C8
        case_out = []
        for cid, inp, rng in C_CASES:
            d = cli.predict_wait(queue_len=inp["queue_len"], hour=inp["hour"],
                                 free_stalls=inp.get("free_stalls"),
                                 gender="F", is_weekend=0)
            ok = (rng[0] - 1e-9) <= d["wait_min"] <= (rng[1] + 1e-9)
            check("%s 落在期望区间 %s" % (cid, rng), ok, "wait_min=%s" % d["wait_min"])
            check("%s 选层为 ml" % cid, d.get("layer") == "ml", str(d.get("layer")))
            case_out.append({"id": cid, "input": inp, "wait_min": d["wait_min"],
                             "layer": d.get("layer"), "expected_range": rng})
        metric("standard_cases", case_out)

        rejected = False
        try:
            cli.predict_wait(queue_len=6, hour=25, free_stalls=2)
        except AlgoInvalidInputError:
            rejected = True
        check("C8 非法 hour=25 被拒（invalid_input）", rejected)

        # B5 IPC / 推理耗时统计
        ipc, infer = [], []
        for i in range(20):
            d = cli.predict_wait(queue_len=5 + (i % 5), hour=21, free_stalls=1)
            if d.get("ipc_latency_ms") is not None:
                ipc.append(d["ipc_latency_ms"])
            if d.get("inference_latency_ms") is not None:
                infer.append(d["inference_latency_ms"])
        if ipc:
            metric("ipc_latency_ms", {"min": min(ipc), "median": round(statistics.median(ipc), 4), "max": max(ipc)})
        if infer:
            metric("inference_latency_ms", {"min": min(infer), "median": round(statistics.median(infer), 4), "max": max(infer)})
        check("记录到端到端 IPC 耗时", len(ipc) >= 20, "n=%d" % len(ipc))
        check("记录到模型推理耗时", len(infer) >= 20, "n=%d" % len(infer))

        # B6 连续 100 次预测
        t0 = time.perf_counter()
        vals = []
        for i in range(100):
            d = cli.predict_wait(queue_len=6, hour=21, free_stalls=2)
            vals.append(d["wait_min"])
        dt = time.perf_counter() - t0
        metric("seq100_total_s", round(dt, 3))
        metric("seq100_avg_ms", round(dt / 100 * 1000.0, 4))
        check("连续 100 次全部成功且数值稳定",
              len(vals) == 100 and len(set(vals)) == 1, "unique=%s" % sorted(set(vals)))

        # B8 适配层服务级预测（algo_service，经独立子进程）
        S.ALGO_ENABLED = True
        try:
            r = S.predict_wait(queue_len=6, hour=21, free_stalls=2, allow_model=True)
            check("algo_service 预测层为 ml", r["prediction_layer"] == "ml",
                  str(r["prediction_layer"]))
            check("algo_service 透传 model_sha256",
                  r.get("model_sha256", "").startswith("dc933389"),
                  str(r.get("model_sha256"))[:16])
            check("algo_service 未降级", r["degraded"] is False)
        finally:
            S.ALGO_ENABLED = False
            S.shutdown_algo_runtime()
    finally:
        cli.close()


def group_concurrency():
    section("C. 多调用方并发 + 请求/响应 ID 一致性")
    cli = fake_client("echo", max_inflight=4, request_timeout_s=10.0)
    n_threads, per_thread = 8, 15
    results, errors = [], []
    lock = threading.Lock()

    def worker(tid):
        try:
            for i in range(per_thread):
                q = tid * 1000 + i
                d = cli.predict_wait(queue_len=q, hour=21, free_stalls=1)
                with lock:
                    results.append((q, d["wait_min"], d.get("rid_echo")))
        except Exception as e:  # noqa: BLE001
            with lock:
                errors.append("%s: %s" % (type(e).__name__, e))

    try:
        cli.ensure_started()
        t0 = time.perf_counter()
        ts = [threading.Thread(target=worker, args=(t,)) for t in range(n_threads)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        dt = time.perf_counter() - t0
        total = n_threads * per_thread
        metric("concurrency", {"threads": n_threads, "per_thread": per_thread,
                               "total": total, "elapsed_s": round(dt, 3),
                               "max_inflight": 4})
        check("并发无异常", not errors, "; ".join(errors[:3]))
        check("并发请求数完整", len(results) == total, "got=%d" % len(results))
        mism = [(q, w, re_) for (q, w, re_) in results if w != q]
        check("请求/响应严格配对（回显 queue_len 一致）", not mism,
              "mismatch=%d" % len(mism))
        rids = [r[2] for r in results]
        check("每次响应携带唯一 request_id", len(set(rids)) == total and all(rids),
              "unique=%d" % len(set(rids)))
        st = cli.stats()
        check("客户端无超时/协议错误", st["total_timeouts"] == 0 and st["protocol_errors"] == 0,
              str({"timeouts": st["total_timeouts"], "proto_err": st["protocol_errors"]}))
    finally:
        cli.close()

    # 真实 worker（.venv-algo，含实际模型推理）并发：记录端到端耗时分布与降级/超时。
    # 说明：echo 组衡量「协议配对」，本组衡量「真实推理吞吐」，二者口径不同。
    try:
        rcli = real_client(request_timeout_s=30.0, queue_timeout_s=30.0)
        rcli.ensure_started()
        lats, layers = [], []
        rlock = threading.Lock()

        def rworker(tid):
            for i in range(per_thread):
                q = (tid * per_thread + i) % 40
                t0 = time.perf_counter()
                d = rcli.predict_wait(queue_len=q, hour=21, free_stalls=2)
                dt = (time.perf_counter() - t0) * 1000.0
                with rlock:
                    lats.append(dt)
                    layers.append(d.get("layer"))

        t0 = time.perf_counter()
        ts = [threading.Thread(target=rworker, args=(t,)) for t in range(n_threads)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        rdt = time.perf_counter() - t0
        lats.sort()
        st2 = rcli.stats()
        metric("concurrency_real", {
            "threads": n_threads, "per_thread": per_thread, "total": len(lats),
            "elapsed_s": round(rdt, 3),
            "p50_ms": round(lats[len(lats) // 2], 3),
            "p95_ms": round(lats[min(int(len(lats) * 0.95), len(lats) - 1)], 3),
            "max_ms": round(lats[-1], 3),
            "layers": sorted(set(layers)),
            "timeouts": st2["total_timeouts"], "protocol_errors": st2["protocol_errors"],
        })
        rcli.close()
        check("真实 worker 并发全部完成", len(lats) == n_threads * per_thread,
              "got=%d" % len(lats))
        check("真实 worker 并发无降级/超时",
              st2["total_timeouts"] == 0 and st2["protocol_errors"] == 0
              and set(layers) == {"ml"},
              str({"layers": sorted(set(layers)), "timeouts": st2["total_timeouts"]}))
    except Exception as e:  # noqa: BLE001
        check("真实 worker 并发", False, "%s: %s" % (type(e).__name__, e))


def group_protocol_conformance():
    section("D. 原始协议一致性（独立于客户端）")
    env = C._minimal_env()
    proc = subprocess.Popen([ALGO_PY, "-u", WORKER, "--algo-dir", ALGO_DIR,
                             "--source", SOURCE],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, cwd=ALGO_DIR, env=env)
    seen_lines = []

    def rpc(rid, action, payload=None):
        msg = P.make_request(rid, action, payload)
        proc.stdin.write((P.encode_message(msg) + "\n").encode("utf-8"))
        proc.stdin.flush()
        raw = read_line_timeout(proc.stdout, 10.0)
        if raw is None:
            return None
        line = raw.decode("utf-8", "replace").strip()
        seen_lines.append(line)
        try:
            return json.loads(line)
        except ValueError:
            return {"_unparsable": line}

    try:
        r = rpc("raw-A", "health")
        check("health request_id 严格配对", r.get("request_id") == "raw-A", str(r.get("request_id")))
        check("health status=ok", r.get("status") == "ok", str(r.get("status")))
        check("health model_loaded=True",
              (r.get("result") or {}).get("model_loaded") is True)

        r = rpc("raw-B", "model_info")
        check("model_info request_id 严格配对", r.get("request_id") == "raw-B")
        check("model_info algorithm_version=v1.2.0",
              (r.get("result") or {}).get("algorithm_version") == "v1.2.0")

        r = rpc("raw-C", "predict_wait",
                {"queue_len": 12, "hour": 21, "free_stalls": 0, "gender": "F", "is_weekend": 0})
        check("predict_wait request_id 严格配对", r.get("request_id") == "raw-C")
        check("predict_wait 在 C4 期望区间",
              5.0 <= (r.get("result") or {}).get("wait_min", -1) <= 20.0,
              str((r.get("result") or {}).get("wait_min")))

        # 非法输入 -> 结构化错误，语义为 invalid_input
        r = rpc("raw-D", "predict_wait",
                {"queue_len": 6, "hour": 25, "free_stalls": 2})
        check("非法输入返回 status=error", r.get("status") == "error", str(r.get("status")))
        check("非法输入 error.type=invalid_input",
              (r.get("error") or {}).get("type") == "invalid_input",
              str((r.get("error") or {}).get("type")))
        check("非法输入 request_id 仍严格配对", r.get("request_id") == "raw-D")

        # 协议版本错误 -> protocol_error
        bad = {"protocol_version": "9.9", "request_id": "raw-E", "action": "health", "payload": {}}
        proc.stdin.write((P.encode_message(bad) + "\n").encode("utf-8"))
        proc.stdin.flush()
        raw = read_line_timeout(proc.stdout, 10.0)
        line = raw.decode("utf-8", "replace").strip() if raw else ""
        seen_lines.append(line)
        r = json.loads(line) if line else {}
        check("协议版本错误 -> protocol_error",
              (r.get("error") or {}).get("type") == "protocol_error",
              str((r.get("error") or {}).get("type")))

        # 未知 action -> protocol_error
        r = rpc("raw-F", "no_such_action")
        check("未知 action -> protocol_error",
              (r.get("error") or {}).get("type") == "protocol_error",
              str((r.get("error") or {}).get("type")))

        # stdout 纯净性：所有收到的行都必须是合法 JSON 且带 request_id
        pure = True
        for ln in seen_lines:
            try:
                o = json.loads(ln)
                if not isinstance(o, dict) or not o.get("request_id"):
                    pure = False
            except ValueError:
                pure = False
        check("worker stdout 仅含结构化协议行", pure,
              "lines=%d" % len(seen_lines))

        r = rpc("raw-G", "shutdown")
        check("shutdown 响应 ok", r.get("status") == "ok" and (r.get("result") or {}).get("shutdown") is True)
        try:
            proc.wait(timeout=5.0)
            check("shutdown 后 worker 正常退出", proc.poll() == 0, "rc=%s" % proc.poll())
        except subprocess.TimeoutExpired:
            check("shutdown 后 worker 正常退出", False, "timeout")
    finally:
        if proc.poll() is None:
            proc.kill()
        for s in (proc.stdin, proc.stdout, proc.stderr):
            try:
                s.close()
            except Exception:  # noqa: BLE001
                pass


# ============================================================
# 异常组
# ============================================================
def group_invalid_input():
    section("E. 非法输入（客户端 + 适配层）")
    cli = real_client()
    cases = [
        ("NaN queue_len", dict(queue_len=float("nan"), hour=21, free_stalls=1)),
        ("+Inf queue_len", dict(queue_len=float("inf"), hour=21, free_stalls=1)),
        ("负数 queue_len", dict(queue_len=-1, hour=21, free_stalls=1)),
        ("字符串 queue_len", dict(queue_len="x", hour=21, free_stalls=1)),
        ("hour=25 越界", dict(queue_len=1, hour=25, free_stalls=1)),
        ("hour 非整数", dict(queue_len=1, hour=21.5, free_stalls=1)),
    ]
    try:
        for desc, inp in cases:
            raised = False
            try:
                cli.predict_wait(**inp)
            except AlgoInvalidInputError:
                raised = True
            except AlgoRuntimeError as e:  # 其他运行错误视为不合规
                raised = False
                check("客户端拒绝 %s（invalid_input）" % desc, False, type(e).__name__)
                continue
            check("客户端拒绝 %s（invalid_input）" % desc, raised)
    finally:
        cli.close()

    # 适配层：非法输入必须抛 AlgoInputError（不得降级伪装）
    # 注意：free_stalls 超总数等业务边界由适配层负责（客户端仅做有限/非负校验）。
    for desc, inp in (("None queue_len", dict(queue_len=None, hour=21, free_stalls=1)),
                      ("free_stalls 超总数", dict(queue_len=1, hour=21, free_stalls=99)),
                      ("NaN temperature", dict(queue_len=1, hour=21, free_stalls=1, temperature=float("nan"))),
                      ("负数 avg_duration", dict(queue_len=1, hour=21, free_stalls=1, avg_duration_min=-3))):
        raised = False
        try:
            S.predict_wait(**inp)
        except S.AlgoInputError:
            raised = True
        check("适配层拒绝 %s（AlgoInputError）" % desc, raised)


def group_startup_failure():
    section("F. 子进程启动失败")
    cli = AlgoInferenceClient(algo_dir=ALGO_DIR, source_path=SOURCE,
                              python_executable="/nonexistent/python-xyz",
                              worker_path=WORKER, register_atexit=False,
                              startup_timeout_s=3.0)
    raised = None
    try:
        cli.ensure_started()
    except AlgoUnavailableError as e:
        raised = e
    except AlgoRuntimeError as e:
        raised = e
    check("解释器缺失 -> AlgoUnavailableError",
          isinstance(raised, AlgoUnavailableError), type(raised).__name__)
    cli.close()

    cli2 = AlgoInferenceClient(algo_dir=ALGO_DIR, source_path=SOURCE,
                               python_executable=sys.executable,
                               worker_path="/nonexistent/worker_xyz.py",
                               register_atexit=False, startup_timeout_s=3.0)
    raised2 = None
    try:
        cli2.ensure_started()
    except AlgoUnavailableError as e:
        raised2 = e
    check("worker 脚本缺失 -> AlgoUnavailableError",
          isinstance(raised2, AlgoUnavailableError), type(raised2).__name__)
    cli2.close()


def group_kill_and_recover():
    section("G. 运行中被终止 + 服务恢复")
    cli = real_client()
    try:
        cli.ensure_started()
        cli.predict_wait(queue_len=6, hour=21, free_stalls=2)
        pid0 = cli.pid
        cli._proc.kill()          # 模拟运行中被强杀
        try:
            cli._proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.5)           # 等待读取线程置 _dead
        check("被终止后可检测到进程不可用", cli.is_alive() is False, "pid=%s" % pid0)

        d = cli.predict_wait(queue_len=6, hour=21, free_stalls=2)  # 触发重启
        check("服务恢复后可再次预测", d.get("wait_min") is not None,
              "wait_min=%s" % d.get("wait_min"))
        check("恢复后为新进程", cli.pid != pid0 and cli.is_alive(),
              "old=%s new=%s" % (pid0, cli.pid))
        st = cli.stats()
        check("重启计数增加", st["total_restarts"] >= 1, str(st["total_restarts"]))
    finally:
        cli.close()


def group_timeout_late():
    section("H. 推理超时与迟到响应")
    cli = fake_client("late_once", request_timeout_s=0.25, startup_timeout_s=5.0)
    try:
        cli.ensure_started()          # health 即时
        to = None
        try:
            cli.predict_wait(queue_len=111, hour=21, free_stalls=1)
        except AlgoTimeoutError as e:
            to = e
        check("首次预测触发超时", isinstance(to, AlgoTimeoutError))
        check("超时计数记录", cli.stats()["total_timeouts"] >= 1,
              str(cli.stats()["total_timeouts"]))
        time.sleep(1.2)               # 让迟到响应到达并被按 request_id 丢弃
        d = cli.predict_wait(queue_len=222, hour=21, free_stalls=1)
        check("迟到响应不污染后续请求", d.get("wait_min") == 222,
              "wait_min=%s（期望 222，若为 111 则发生错配）" % d.get("wait_min"))
    finally:
        cli.close()


def group_stdout_pollution():
    section("I. stdout 协议污染")
    cli = fake_client("pollute", request_timeout_s=5.0)
    try:
        cli.ensure_started()
        d = cli.predict_wait(queue_len=333, hour=21, free_stalls=1)
        check("污染行被忽略，仍返回正确响应", d.get("wait_min") == 333,
              "wait_min=%s" % d.get("wait_min"))
        check("污染行被计数（protocol_errors>=1）",
              cli.stats()["protocol_errors"] >= 1,
              str(cli.stats()["protocol_errors"]))
    finally:
        cli.close()


def group_stderr_flood():
    section("J. stderr 大量输出稳定性")
    cli = fake_client("stderr_flood", request_timeout_s=15.0)
    try:
        cli.ensure_started()
        t0 = time.perf_counter()
        d = cli.predict_wait(queue_len=444, hour=21, free_stalls=1)
        dt = time.perf_counter() - t0
        metric("stderr_flood_response_s", round(dt, 3))
        check("stderr 洪泛下无死锁，正常响应",
              d.get("wait_min") == 444, "wait_min=%s dt=%.2fs" % (d.get("wait_min"), dt))
        check("stderr 尾部已消费记录", len(cli.stderr_tail(5)) > 0)
    finally:
        cli.close()


def group_crash_and_restart_limit():
    section("K. 子进程崩溃 + 重启退避与限次")
    cli = fake_client("crash", request_timeout_s=3.0, max_restarts=3,
                      backoff_base_s=0.05, backoff_max_s=0.1)
    try:
        cli.ensure_started()
        raised = None
        try:
            cli.predict_wait(queue_len=1, hour=21, free_stalls=1)
        except AlgoUnavailableError as e:
            raised = e
        check("预测中崩溃 -> AlgoUnavailableError",
              isinstance(raised, AlgoUnavailableError), type(raised).__name__)
    finally:
        cli.close()

    cli2 = fake_client("bootfail", startup_timeout_s=1.0, max_restarts=3,
                       backoff_base_s=0.05, backoff_max_s=0.1)
    limited = None
    for _ in range(6):
        try:
            cli2.ensure_started()
        except AlgoUnavailableError as e:
            limited = e
            if "超限" in str(e):
                break
    check("启动持续失败 -> 重启次数超限（有限重试）",
          limited is not None and "超限" in str(limited), str(limited))
    check("未无限重试（launch_count 受限）", 1 <= cli2.launch_count <= 5,
          "launch_count=%d" % cli2.launch_count)
    cli2.close()


# ============================================================
# 回归组
# ============================================================
def group_disabled_no_subprocess():
    section("L. 算法关闭时不启动新版推理进程 + 原 MVP 公式")
    S.shutdown_algo_runtime()
    S.ALGO_ENABLED = False
    r = S.predict_wait(queue_len=10, hour=21, free_stalls=0)
    check("算法关闭 -> prediction_layer=mvp_rule",
          r["prediction_layer"] == "mvp_rule", str(r["prediction_layer"]))
    check("算法关闭 -> 未创建推理客户端", S._algo_client is None)
    check("算法关闭 -> 未降级标记", r["degraded"] is False)
    # 原 MVP 公式：精确对照 main.py /predict（L364-382）——整数秒 + int() 截断 + 1 位小数
    def _mvp_expected(queue_len, free_stalls, avg_seconds=1130):
        if free_stalls <= 0:
            ws = queue_len * avg_seconds
        else:
            ws = int(queue_len / free_stalls * avg_seconds)
        return round(ws / 60.0, 1)

    exp_a = _mvp_expected(10, 0)   # 188.3（非 188.33）
    check("MVP 公式严格等于 main.py /predict(free=0)",
          abs(r["wait_minutes"] - exp_a) < 1e-9,
          "%s vs %s" % (r["wait_minutes"], exp_a))
    r2 = S.predict_wait(queue_len=10, hour=21, free_stalls=2)
    exp_b = _mvp_expected(10, 2)   # 94.2（非 94.17）
    check("MVP 公式严格等于 main.py /predict(free>0)",
          abs(r2["wait_minutes"] - exp_b) < 1e-9,
          "%s vs %s" % (r2["wait_minutes"], exp_b))
    check("算法关闭时 get_status().client.created=False",
          S.get_status()["client"].get("created") is False)


def group_v12_rule_fallback():
    section("M. 模型运行故障降级 v12_rule（不依赖 ML 库）")
    S.shutdown_algo_runtime()
    os.environ["ALGO_PYTHON"] = "/nonexistent/python-xyz"  # 令子进程无法启动
    S.ALGO_ENABLED = True
    try:
        r = S.predict_wait(queue_len=8, hour=21, free_stalls=0)
        check("故障时降级到 v12_rule", r["prediction_layer"] == "v12_rule",
              str(r["prediction_layer"]))
        check("降级标记 degraded=True", r["degraded"] is True)
        check("记录 fallback_reason=process_unavailable",
              r["fallback_reason"] == "process_unavailable", str(r["fallback_reason"]))
        expect = S.v12_rule_fallback_wait(8, 0)
        check("降级数值等于 v12 规则公式", abs(r["wait_minutes"] - expect) < 1e-9,
              "%s vs %s" % (r["wait_minutes"], expect))
        metric("v12_rule_fallback", {"input": {"queue_len": 8, "free_stalls": 0},
                                     "wait_minutes": r["wait_minutes"],
                                     "expected": expect})
        # 公式正确性：q=50,free=0 应封顶 60（不发散）
        check("v12 规则封顶（q=50,free=0 -> 60）",
              abs(S.v12_rule_fallback_wait(50, 0) - 60.0) < 1e-9,
              str(S.v12_rule_fallback_wait(50, 0)))
    finally:
        os.environ.pop("ALGO_PYTHON", None)
        S.shutdown_algo_runtime()
        S.ALGO_ENABLED = False


def group_model_module_paths():
    section("N. 新旧模型分别加载 + 模块路径核对")
    probe = (
        "import json,sys\n"
        "import wait_time_predictor as W\n"
        "p=W.WaitTimePredictor()\n"
        "p.load(sys.argv[1])\n"
        "print('PROBE:'+json.dumps({'file':W.__file__,"
        "'version':getattr(W,'VERSION',None),"
        "'module_cols':list(getattr(W,'FEATURE_COLS',[])),"
        "'loaded_cols':list(getattr(p,'feature_cols',[]))}))\n"
    )

    def run_probe(algo_dir, model_path):
        env = os.environ.copy()
        env["PYTHONPATH"] = algo_dir
        p = subprocess.run([ALGO_PY, "-c", probe, model_path], cwd=algo_dir,
                           env=env, capture_output=True, text=True, timeout=60)
        line = ""
        for ln in p.stdout.splitlines():
            if ln.startswith("PROBE:"):
                line = ln[len("PROBE:"):]
        if not line:
            return {"_error": (p.stderr or "").strip()[-400:]}
        return json.loads(line)

    new = run_probe(ALGO_DIR, V12_WAIT_MODEL)
    old = run_probe(LEGACY_DIR, LEGACY_WAIT_MODEL)
    metric("module_probe_new", new)
    metric("module_probe_legacy", old)

    check("新版模块路径 = algorithms/v1.2.0/wait_time_predictor.py",
          str(new.get("file", "")).endswith("algorithms/v1.2.0/wait_time_predictor.py"),
          str(new.get("file")))
    check("旧版模块路径 = algorithms/wait_time_predictor.py",
          str(old.get("file", "")).endswith("algorithms/wait_time_predictor.py"),
          str(old.get("file")))
    check("新旧模块路径不同（无同名冲突）",
          new.get("file") and old.get("file") and new["file"] != old["file"])
    check("新版模型加载为 7 特征", len(new.get("loaded_cols", [])) == 7,
          str(new.get("loaded_cols")))
    check("旧版模型加载为 10 特征（含 temperature/avg_duration/is_fault_area）",
          len(old.get("loaded_cols", [])) == 10, str(len(old.get("loaded_cols", []))))
    check("新版 VERSION=v1.2.0", new.get("version") == "v1.2.0", str(new.get("version")))


def group_repeated_lifecycle():
    section("O. 多次启动与关闭 + 无残留子进程")
    pids = []
    for i in range(5):
        cli = real_client(startup_timeout_s=30.0)
        cli.ensure_started()
        d = cli.predict_wait(queue_len=6, hour=21, free_stalls=2)
        pids.append(cli.pid)
        ok = d.get("wait_min") is not None
        cli.close()
        check("第 %d 轮 启动-预测-关闭 且进程回收" % (i + 1),
              ok and cli.is_alive() is False, "pid=%s" % cli.pid)
    metric("lifecycle_pids", pids)
    check("5 轮使用 5 个不同子进程", len(set(pids)) == 5, str(pids))

    time.sleep(0.5)
    resid = residual_worker_pids()
    metric("residual_worker_pids", resid)
    check("无残留 inference_worker.py 进程", resid is not None and len(resid) == 0,
          str(resid))


# ============================================================
# 主流程
# ============================================================
def write_results(out_dir):
    os.makedirs(out_dir, exist_ok=True)

    def dump(name, obj):
        with open(os.path.join(out_dir, name), "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2, default=str)

    dump("runtime_environment.json", RUN["sections"].get("A. 环境与依赖隔离", {}))
    dump("runtime_normal.json", {
        "B_client_protocol_perf": RUN["sections"].get("B. 正常路径（客户端 / 协议 / 性能）", {}),
    })
    dump("runtime_concurrency.json", RUN["sections"].get("C. 多调用方并发 + 请求/响应 ID 一致性", {}))
    dump("runtime_protocol_conformance.json", RUN["sections"].get("D. 原始协议一致性（独立于客户端）", {}))
    dump("runtime_error.json", {
        k: v for k, v in RUN["sections"].items()
        if k.startswith(("E.", "F.", "G.", "H.", "I.", "J.", "K."))
    })
    dump("runtime_regression.json", {
        k: v for k, v in RUN["sections"].items()
        if k.startswith(("L.", "M.", "N.", "O."))
    })

    total = len(RUN["all_checks"])
    passed = sum(1 for c in RUN["all_checks"] if c["pass"])
    summary = {
        "phase": "1.8H",
        "generated_at": RUN["meta"]["generated_at"],
        "total_checks": total,
        "passed": passed,
        "failed": total - passed,
        "result": "PASS" if passed == total else "FAIL",
        "metrics": {name: s.get("metrics", {}) for name, s in RUN["sections"].items()},
        "failed_checks": [c for c in RUN["all_checks"] if not c["pass"]],
    }
    dump("runtime_summary.json", summary)
    return summary


def main():
    ap = argparse.ArgumentParser(description="Phase 1.8H 运行时验证")
    ap.add_argument("--out-dir", default=os.path.join(ROOT, "results", "algorithm_integration_v12"))
    args = ap.parse_args()

    print("ROOT =", ROOT)
    print("python =", sys.executable)
    guard(group_environment)
    guard(group_normal)
    guard(group_concurrency)
    guard(group_protocol_conformance)
    guard(group_invalid_input)
    guard(group_startup_failure)
    guard(group_kill_and_recover)
    guard(group_timeout_late)
    guard(group_stdout_pollution)
    guard(group_stderr_flood)
    guard(group_crash_and_restart_limit)
    guard(group_disabled_no_subprocess)
    guard(group_v12_rule_fallback)
    guard(group_model_module_paths)
    guard(group_repeated_lifecycle)

    summary = write_results(args.out_dir)
    print("\n=== 汇总 ===")
    print("  检查项：%d，通过：%d，失败：%d" % (summary["total_checks"],
                                              summary["passed"], summary["failed"]))
    if summary["failed"]:
        for c in summary["failed_checks"]:
            print("   FAIL -", c["name"], c["detail"])
    print("  结果：%s" % summary["result"])
    print("  已写入：%s" % args.out_dir)
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
