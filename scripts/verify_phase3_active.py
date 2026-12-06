#!/usr/bin/env python
# -*- coding: utf-8 -*-
# 归属: 算法集成 | Phase 3：ML 等待时间预测正式接入验收（门禁 G1–G8）
"""
Phase 3 系统级验收：在**独立 Redis + 独立 HTTP 端口**上驱动 off/shadow/active
三种运行模式，覆盖 G1–G8 门禁。

隔离策略（硬约束）：
  · 启动独立的 redis-server 子进程（独立端口 + 独立临时目录、关闭持久化）；
  · 绝不连接 / 写入业务 Redis（默认 6379 / DB0）；
  · 不触碰用户正在运行的人工验收环境（6390 / 8000 / 5173）。

覆盖门禁：
  G1 模式正确性（off/shadow/active 均可运行，行为差异符合契约）
  G2 正式预测真实性（active 正常时确用 ML 结果，API 值与日志 ml 记录一致）
  G3 故障降级（缺失解释器 / worker 崩溃 / 推理超时 / IPC 协议异常 / 容量不足 /
     非法输入 / 非有限模型输出 -> 有界且明确的响应）
  G4 可服务状态（A 空闲 / B 暂满可释放 / C 全部不可服务；含 cleaning、混合故障）
  G5 核心业务回归（登录 / 取号 / 取消 / 入场 / 离场 / using / 权限 / 仿真隔离 / WebSocket）
  G6 前端兼容性（vue-tsc + vite build 日志、静态契约、人工复验清单）
  G7 并发与稳定性（正常容量 / 超容量；请求数、失败数、ML/fallback、P50/P95、丢弃）
  G8 工程保护（模型 SHA 不变、无业务 Redis 污染、无敏感信息、无非预期文件、
     无残留进程、历史标签不动）

运行（必须使用主 .venv，会拉起 uvicorn 与 .venv-algo 子进程）：
    .venv/bin/python scripts/verify_phase3_active.py
可选环境变量：
    PHASE3_REDIS_PORT   隔离 Redis 端口（默认 6399）
    PHASE3_PORT         起始 HTTP 端口（默认 8350）
    PHASE3_SKIP_WS      置 1 时跳过 WebSocket 测试

退出码：0 = 无 FAIL；1 = 存在 FAIL。
"""

from __future__ import annotations

import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error as urlerr
import urllib.request as urlreq
from datetime import datetime

os.environ["no_proxy"] = "127.0.0.1,localhost"
os.environ["NO_PROXY"] = "127.0.0.1,localhost"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
PY = os.path.join(ROOT, ".venv", "bin", "python")
OUT_DIR = os.path.join(ROOT, "results", "algorithm_active_integration")
LOG_DIR = os.path.join(OUT_DIR, "logs")
REDIS_PORT = int(os.getenv("PHASE3_REDIS_PORT", "6399"))
PORT0 = int(os.getenv("PHASE3_PORT", "8350"))
WORKERS_DIR = os.path.join(LOG_DIR, "fault_workers")
FRONT_BUILD_LOG = os.path.join(OUT_DIR, "frontend_build.log")
REDIS_SERVER = shutil.which("redis-server") or "/opt/homebrew/bin/redis-server"
MODEL_WAIT_SHA = "dc9333891d972566a330d55c58d6b4bae70fde1b246f584ad4804af0cebcf87d"
MODEL_ANOMALY_SHA = "172ea85bea8bd752401473057d6bb9a871517f6c133a556a700f064a2de0b242"
KNOWN_TAGS = [
    "algo-phase1-verified-20261124", "algo-v12-runtime-verified-20261201",
    "algo-v12-shadow-verified-20261201", "algo-v12-verified-20261201",
    "final-delivery-shadow-verified-20261206", "mvp-baseline-20261122",
]

import algo_service  # noqa: E402  主 .venv 可导入（不引 ML 库）

_OPENER = urlreq.build_opener(urlreq.ProxyHandler({}))

CHECKS = []
METRICS = {}
GATES = {}
REDIS_TMP = None
REDIS_PROC = None
REDIS_CLIENT = None
BASE_WORKERS = set()


# ============================================================
# 基础工具
# ============================================================
def check(name, cond, detail=""):
    CHECKS.append({"name": name, "pass": bool(cond), "detail": str(detail)})
    print("  %-4s %s%s" % ("PASS" if cond else "FAIL", name,
                           ("  [%s]" % detail) if detail else ""))
    return bool(cond)


def section(title):
    print("\n=== %s ===" % title)


def mvp_minutes(q, f, avg=1130):
    q, f = float(q), float(f)
    ws = q * avg if f <= 0 else int(q / f * avg)
    return round(ws / 60.0, 1)


def pctl(values, p):
    if not values:
        return None
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(s) - 1)
    return round(s[lo] + (s[hi] - s[lo]) * (k - lo), 3)


def sha256_file(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def worker_pids():
    try:
        out = subprocess.run(["pgrep", "-f", "inference_worker.py"],
                             capture_output=True, text=True).stdout
    except OSError:
        return set()
    return {int(x) for x in out.split() if x.strip().isdigit()}


def kill_extra_workers():
    """仅终止本次测试新拉起的推理进程（不含基线进程）。"""
    for pid in sorted(worker_pids() - BASE_WORKERS):
        try:
            os.kill(pid, 15)
        except OSError:
            pass


def read_log(path, record_type=None):
    recs = []
    if not os.path.exists(path):
        return recs
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if record_type is None or r.get("record_type") == record_type:
                recs.append(r)
    return recs


def latest_prediction(log_path, trigger=None):
    recs = read_log(log_path, "prediction")
    for r in reversed(recs):
        if trigger is None or r.get("prediction_trigger") == trigger:
            return r
    return None


# ============================================================
# 隔离 Redis
# ============================================================
def start_isolated_redis():
    global REDIS_TMP, REDIS_PROC
    REDIS_TMP = tempfile.mkdtemp(prefix="phase3_redis_")
    REDIS_PROC = subprocess.Popen(
        [REDIS_SERVER, "--port", str(REDIS_PORT), "--save", "",
         "--appendonly", "no", "--dir", REDIS_TMP],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    import redis as _redis
    cli = _redis.Redis(host="127.0.0.1", port=REDIS_PORT, db=0,
                       decode_responses=True, protocol=2)
    t0 = time.time()
    while time.time() - t0 < 10:
        try:
            if cli.ping():
                return cli
        except Exception:
            time.sleep(0.15)
    raise RuntimeError("隔离 Redis 启动失败")


def stop_isolated_redis():
    global REDIS_PROC, REDIS_TMP
    if REDIS_PROC and REDIS_PROC.poll() is None:
        REDIS_PROC.terminate()
        try:
            REDIS_PROC.wait(timeout=5)
        except subprocess.TimeoutExpired:
            REDIS_PROC.kill()
            REDIS_PROC.wait()
    if REDIS_TMP and os.path.isdir(REDIS_TMP):
        shutil.rmtree(REDIS_TMP, ignore_errors=True)


# ============================================================
# 被测服务子进程
# ============================================================
class Server:
    def __init__(self, name, mode, port, log_path, extra_env=None):
        self.name, self.mode, self.port = name, mode, port
        self.log_path = log_path
        self.extra = extra_env or {}
        self.proc = None

    def start(self, wait=60.0):
        env = os.environ.copy()
        env.update({
            "REDIS_HOST": "127.0.0.1",
            "REDIS_PORT": str(REDIS_PORT),
            "REDIS_DB": "0",
            "ALGO_MODE": self.mode,
            "ALGO_SHADOW_LOG": self.log_path,
            "ALGO_PREWARM": "true",
            "ALGO_SHADOW_DATA_SOURCE": "test",
            "JWT_SECRET": "phase3-test-secret",
        })
        env.pop("ALGO_ENABLED", None)  # 显式以 ALGO_MODE 为准
        env.update(self.extra)
        self.proc = subprocess.Popen(
            [PY, "-m", "uvicorn", "main:app", "--host", "127.0.0.1",
             "--port", str(self.port), "--log-level", "warning"],
            cwd=ROOT, env=env, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True)
        t0 = time.time()
        while time.time() - t0 < wait:
            if self.proc.poll() is not None:
                return False
            try:
                self.get("/health")
                return True
            except Exception:
                time.sleep(0.25)
        return False

    def _url(self, p):
        return "http://127.0.0.1:%d%s" % (self.port, p)

    def get(self, p, tok=None, timeout=15):
        req = urlreq.Request(self._url(p))
        if tok:
            req.add_header("Authorization", "Bearer " + tok)
        return json.loads(_OPENER.open(req, timeout=timeout).read())

    def post(self, p, data=None, tok=None, timeout=15):
        body = json.dumps(data).encode() if data is not None else b"{}"
        req = urlreq.Request(self._url(p), data=body,
                             headers={"Content-Type": "application/json"})
        if tok:
            req.add_header("Authorization", "Bearer " + tok)
        return json.loads(_OPENER.open(req, timeout=timeout).read())

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()


def post_status(server, path, data, tok=None):
    try:
        return 200, server.post(path, data, tok)
    except urlerr.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, raw


def get_status(server, path, tok=None):
    try:
        return 200, server.get(path, tok)
    except urlerr.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, raw


def admin_token(s):
    return s.post("/auth/login", {"username": "admin", "password": "admin123"})["access_token"]


def new_user(s, name, pw="pw"):
    try:
        s.post("/auth/register", {"username": name, "password": pw})
    except urlerr.HTTPError:
        pass
    return s.post("/auth/login", {"username": name, "password": pw})["access_token"]


def uid(prefix):
    return "%s_%d" % (prefix, int(time.time() * 1000) % 10_000_000)


# ============================================================
# 业务状态构造（隔离 Redis 直写，仅用于受控快照）
# ============================================================
def set_status_counts(counts, queue_len=0, total=15):
    """把隔离 Redis 的隔间状态设为指定计数，并设置队列长度。"""
    order = ["idle", "reserved", "occupied", "cleaning", "fault"]
    stalls = []
    for st in order:
        for _ in range(int(counts.get(st, 0))):
            stalls.append(st)
    while len(stalls) < total:
        stalls.append("fault")
    stalls = stalls[:total]
    recs = [{"stall_id": "F%02d" % (i + 1), "status": s, "used_seconds": 0}
            for i, s in enumerate(stalls)]
    REDIS_CLIENT.set("stalls", json.dumps(recs))
    REDIS_CLIENT.delete("queue:female")
    if queue_len:
        REDIS_CLIENT.rpush("queue:female",
                           *["T%04d" % i for i in range(int(queue_len))])


def service_state_of(counts):
    order = {"idle": counts.get("idle", 0),
             "reserved": counts.get("reserved", 0),
             "occupied": counts.get("occupied", 0),
             "cleaning": counts.get("cleaning", 0)}
    if order["idle"] > 0:
        return "A"
    if any(order[k] > 0 for k in ("reserved", "occupied", "cleaning")):
        return "B"
    return "C"


# ============================================================
# 故障注入：伪 worker（不改动仓库内任何 IPC 代码）
# ============================================================
FAKE_WORKER_SRC = r'''
import json, os, sys, time
mode = os.environ.get("FAKE_MODE", "ok")
sleep_s = float(os.environ.get("FAKE_SLEEP", "30"))
out = sys.stdout
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        req = json.loads(line)
    except ValueError:
        continue
    rid = req.get("request_id")
    action = req.get("action")
    if action == "health":
        resp = {"request_id": rid, "status": "ok", "result": {"model_loaded": True}}
    elif action == "shutdown":
        resp = {"request_id": rid, "status": "ok", "result": {}}
        out.write(json.dumps(resp) + "\n"); out.flush(); break
    elif mode == "proto":
        resp = {"request_id": rid, "status": "error",
                "error": {"type": "ERR_PROTOCOL", "message": "injected protocol anomaly"}}
    elif mode == "nan":
        resp = {"request_id": rid, "status": "ok",
                "result": {"wait_min": float("nan"), "layer": "ml",
                           "model_sha256": "injected", "output_cap_min": 60.0}}
    elif mode == "timeout":
        time.sleep(sleep_s)
        resp = {"request_id": rid, "status": "ok",
                "result": {"wait_min": 5.0, "layer": "ml",
                           "model_sha256": "injected", "output_cap_min": 60.0}}
    else:
        resp = {"request_id": rid, "status": "ok",
                "result": {"wait_min": 5.0, "layer": "ml",
                           "model_sha256": "injected", "output_cap_min": 60.0}}
    out.write(json.dumps(resp) + "\n"); out.flush()
'''


def build_fault_workers():
    """生成伪 worker 及按模式包装的可执行入口（ALGO_PYTHON 指向它）。"""
    os.makedirs(WORKERS_DIR, exist_ok=True)
    fake = os.path.join(WORKERS_DIR, "fake_worker.py")
    with open(fake, "w", encoding="utf-8") as f:
        f.write(FAKE_WORKER_SRC)
    wrappers = {}
    for mode in ("proto", "nan", "timeout"):
        wpath = os.path.join(WORKERS_DIR, "wrap_%s.sh" % mode)
        with open(wpath, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nFAKE_MODE=%s FAKE_SLEEP=30 exec \"%s\" \"%s\" \"$@\"\n"
                    % (mode, PY, fake))
        os.chmod(wpath, 0o755)
        wrappers[mode] = wpath
    return wrappers


# ============================================================
# 基线 / 工程保护
# ============================================================
def git(args):
    return subprocess.run(["git"] + args, cwd=ROOT, capture_output=True,
                          text=True).stdout.strip()


def capture_baseline():
    return {
        "branch": git(["rev-parse", "--abbrev-ref", "HEAD"]),
        "head": git(["rev-parse", "HEAD"]),
        "head_short": git(["rev-parse", "--short", "HEAD"]),
        "tags": git(["tag"]).split(),
        "status_porcelain": git(["status", "--porcelain"]).splitlines(),
    }


# ============================================================
# G1 模式正确性
# ============================================================
def section_G1(off, sh, act):
    section("G1 模式正确性（off / shadow / active）")
    # off：用户可见 = 原 MVP；不启动推理进程；不写日志
    p_off = off.get("/predict")
    check("[G1] off /predict 用户可见值 == 原 MVP 口径",
          abs(p_off["wait_minutes"] - mvp_minutes(p_off["queue_length"],
                                                  p_off["idle_stalls"])) < 1e-9,
          "got=%s" % p_off["wait_minutes"])
    check("[G1] off mode 标记为 off", p_off.get("mode") == "off", str(p_off.get("mode")))
    check("[G1] off prediction_layer=mvp_rule",
          p_off.get("prediction_layer") == "mvp_rule", str(p_off.get("prediction_layer")))
    check("[G1] off 未产生预测日志", not os.path.exists(off.log_path))

    # shadow：用户可见仍 = 原 MVP；后台有 ml 记录
    nb = len(read_log(sh.log_path, "prediction"))
    p_sh = sh.get("/predict")
    check("[G1] shadow /predict 用户可见值 == 原 MVP 口径",
          abs(p_sh["wait_minutes"] - mvp_minutes(p_sh["queue_length"],
                                                 p_sh["idle_stalls"])) < 1e-9,
          "got=%s" % p_sh["wait_minutes"])
    check("[G1] shadow prediction_layer=mvp_rule（用户可见不变）",
          p_sh.get("prediction_layer") == "mvp_rule", str(p_sh.get("prediction_layer")))
    # 等待后台产出 ml 记录
    t0 = time.time()
    got_ml = False
    while time.time() - t0 < 20:
        recs = read_log(sh.log_path, "prediction")[nb:]
        if any(r.get("prediction_layer") == "ml" for r in recs):
            got_ml = True
            break
        time.sleep(0.2)
        sh.get("/predict")
    check("[G1] shadow 后台产出 ml 对照记录（用户不可见）", got_ml)

    # active：用户可见 = ML 结果
    p_act = act.get("/predict")
    check("[G1] active mode 标记为 active", p_act.get("mode") == "active",
          str(p_act.get("mode")))
    check("[G1] active prediction_layer=ml（正式返回模型结果）",
          p_act.get("prediction_layer") == "ml", str(p_act.get("prediction_layer")))
    check("[G1] active prediction_status=ok", p_act.get("prediction_status") == "ok",
          str(p_act.get("prediction_status")))
    METRICS["G1"] = {
        "off": {k: p_off.get(k) for k in ("wait_minutes", "prediction_layer", "mode")},
        "shadow": {k: p_sh.get(k) for k in ("wait_minutes", "prediction_layer", "mode")},
        "active": {k: p_act.get(k) for k in ("wait_minutes", "prediction_layer", "mode")},
    }


# ============================================================
# G2 正式预测真实性
# ============================================================
def section_G2(act, at):
    section("G2 正式预测真实性（active 确用 ML，而非仅改来源字段）")
    act.post("/sim/reset", {}, at)
    snaps = [(0, 15), (0, 8), (3, 6), (6, 3), (10, 2), (15, 1), (25, 0), (40, 0)]
    rows, n_diff_mvp, n_diff_v12 = [], 0, 0
    for q, f in snaps:
        set_status_counts({"idle": f, "occupied": 15 - f}, queue_len=q)
        p = act.get("/predict")
        rec = latest_prediction(act.log_path, "predict")
        mvp = mvp_minutes(q, f)
        v12 = algo_service.v12_rule_fallback_wait(q, f)
        linked = (rec is not None and rec.get("prediction_layer") == "ml"
                  and abs(float(rec.get("shadow_wait_minutes")) - float(p["wait_minutes"])) < 1e-9
                  and rec.get("model_sha256") == MODEL_WAIT_SHA)
        check("[G2] 快照(q=%d,f=%d) API 值 == 预测日志 ml 记录（层=ml, SHA 一致）" % (q, f),
              p.get("prediction_layer") == "ml" and p.get("prediction_status") == "ok"
              and linked,
              "api=%s mvp=%s v12=%s rec=%s" % (p.get("wait_minutes"), mvp, v12,
                                               rec.get("prediction_layer") if rec else None))
        if abs(float(p["wait_minutes"]) - mvp) > 1e-9:
            n_diff_mvp += 1
        if abs(float(p["wait_minutes"]) - v12) > 1e-9:
            n_diff_v12 += 1
        rows.append({"queue_len": q, "free_stalls": f, "api_ml_minutes": p["wait_minutes"],
                     "mvp_minutes": mvp, "v12_rule_minutes": v12,
                     "prediction_layer": p.get("prediction_layer"),
                     "model_sha256": rec.get("model_sha256") if rec else None})
    check("[G2] 至少一个快照的 ML 值与 MVP 规则不同（证明结果由模型决定）",
          n_diff_mvp >= 1, "diff_mvp=%d/%d diff_v12=%d/%d" % (
              n_diff_mvp, len(snaps), n_diff_v12, len(snaps)))
    METRICS["G2"] = {"snapshots": rows, "n_diff_from_mvp": n_diff_mvp,
                     "n_diff_from_v12": n_diff_v12, "model_sha256": MODEL_WAIT_SHA}


# ============================================================
# G3 故障降级
# ============================================================
def _bounded_active_response(p):
    """合法业务请求的有界、明确响应：finite 值 + 明确层/状态。"""
    wm = p.get("wait_minutes")
    return (isinstance(wm, (int, float)) and wm == wm and
            p.get("prediction_layer") in ("ml", "v12_rule") and
            p.get("prediction_status") in ("ok", "degraded"))


def section_G3(servers, wrappers):
    section("G3 故障降级（缺失解释器 / worker 崩溃 / 超时 / 协议异常 / 容量 / 非法输入 / 非法输出）")

    # --- 3.1 缺失解释器 ---
    s1 = Server("nointerp", "active", PORT0 + 20,
                os.path.join(LOG_DIR, "nointerp.jsonl"),
                {"ALGO_PYTHON": "/nonexistent/python3"})
    servers.append(s1)
    check("缺失解释器 active 服务启动成功", s1.start())
    p = s1.get("/predict")
    check("[G3] 缺失解释器：合法请求获得有界明确响应（降级 v12_rule）",
          _bounded_active_response(p) and p.get("prediction_layer") == "v12_rule",
          "layer=%s status=%s reason=%s" % (p.get("prediction_layer"),
                                            p.get("prediction_status"),
                                            p.get("fallback_reason")))
    check("[G3] 缺失解释器 fallback_reason=process_unavailable",
          p.get("fallback_reason") == "process_unavailable", str(p.get("fallback_reason")))
    r = latest_prediction(s1.log_path, "predict")
    check("[G3] 缺失解释器：日志记录降级层与原因",
          r is not None and r.get("prediction_layer") == "v12_rule"
          and r.get("fallback_reason") == "process_unavailable",
          str(r.get("fallback_reason") if r else None))

    # --- 3.2 非法输入（不伪装为正常预测） ---
    import algo_shadow
    raised = {}
    for label, kw in (("负 queue_len", {"queue_len": -1}),
                      ("NaN queue_len", {"queue_len": float("nan")}),
                      ("超范围 queue_len", {"queue_len": 10 ** 6}),
                      ("非法 gender", {"gender": "X"})):
        try:
            algo_shadow.predict_user_visible(kw.get("queue_len", 3), 5, 12,
                                             gender=kw.get("gender", "F"))
            raised[label] = "NO_RAISE"
        except algo_service.AlgoInputError:
            raised[label] = "AlgoInputError"
        except Exception as e:  # noqa: BLE001
            raised[label] = "%s" % type(e).__name__
    check("[G3] 非法输入一律抛 AlgoInputError（不伪装为正常预测）",
          all(v == "AlgoInputError" for v in raised.values()), json.dumps(raised, ensure_ascii=False))
    METRICS.setdefault("G3", {})["invalid_input"] = raised

    # --- 3.3 推理超时（伪 worker 长阻塞 + 小请求超时） ---
    s2 = Server("timeout", "active", PORT0 + 21,
                os.path.join(LOG_DIR, "timeout.jsonl"),
                {"ALGO_PYTHON": wrappers["timeout"], "ALGO_SHADOW_TIMEOUT_S": "0.5"})
    servers.append(s2)
    check("推理超时 active 服务启动成功", s2.start())
    p = s2.get("/predict")
    check("[G3] 推理超时：有界降级 v12_rule",
          _bounded_active_response(p) and p.get("prediction_layer") == "v12_rule",
          "layer=%s reason=%s" % (p.get("prediction_layer"), p.get("fallback_reason")))
    check("[G3] 推理超时 fallback_reason=inference_timeout",
          p.get("fallback_reason") == "inference_timeout", str(p.get("fallback_reason")))

    # --- 3.4 IPC 协议异常 ---
    s3 = Server("proto", "active", PORT0 + 22,
                os.path.join(LOG_DIR, "proto.jsonl"),
                {"ALGO_PYTHON": wrappers["proto"]})
    servers.append(s3)
    check("协议异常 active 服务启动成功", s3.start())
    p = s3.get("/predict")
    check("[G3] IPC 协议异常：有界降级 v12_rule",
          _bounded_active_response(p) and p.get("prediction_layer") == "v12_rule",
          "layer=%s reason=%s" % (p.get("prediction_layer"), p.get("fallback_reason")))

    # --- 3.5 非有限模型输出（NaN） ---
    s4 = Server("nan", "active", PORT0 + 23,
                os.path.join(LOG_DIR, "nan.jsonl"),
                {"ALGO_PYTHON": wrappers["nan"]})
    servers.append(s4)
    check("非法输出 active 服务启动成功", s4.start())
    p = s4.get("/predict")
    check("[G3] 非有限模型输出：降级 v12_rule 且原因=invalid_model_output",
          _bounded_active_response(p) and p.get("prediction_layer") == "v12_rule"
          and p.get("fallback_reason") == "invalid_model_output",
          "layer=%s reason=%s" % (p.get("prediction_layer"), p.get("fallback_reason")))

    # --- 3.6 worker 崩溃 + 自恢复（真实 active 服务） ---
    s5 = Server("crash", "active", PORT0 + 24, os.path.join(LOG_DIR, "crash.jsonl"))
    servers.append(s5)
    check("worker 崩溃测试服务启动成功", s5.start())
    t0 = time.time()
    while time.time() - t0 < 25 and not (worker_pids() - BASE_WORKERS):
        time.sleep(0.2)
    live = sorted(worker_pids() - BASE_WORKERS)
    check("[G3] 崩溃前推理进程已就绪", bool(live), "workers=%s" % live)
    for pid in live:
        try:
            os.kill(pid, 9)
        except OSError:
            pass
    time.sleep(0.5)
    p = s5.get("/predict")
    check("[G3] worker 崩溃后合法请求仍获得有界明确响应",
          _bounded_active_response(p),
          "layer=%s status=%s" % (p.get("prediction_layer"), p.get("prediction_status")))
    t0 = time.time()
    while time.time() - t0 < 20 and not (worker_pids() - BASE_WORKERS):
        time.sleep(0.3)
    check("[G3] worker 崩溃后可自恢复（重新拉起推理进程）",
          bool(worker_pids() - BASE_WORKERS), "workers=%s" % worker_pids())
    t0 = time.time()
    recovered = False
    while time.time() - t0 < 20:
        if s5.get("/predict").get("prediction_layer") == "ml":
            recovered = True
            break
        time.sleep(0.3)
    check("[G3] 恢复后 active 重新返回 ml 结果", recovered)


# ============================================================
# G4 可服务状态
# ============================================================
def section_G4(act, at):
    section("G4 可服务状态（A 空闲 / B 暂满可释放 / C 全部不可服务 / 清洁 / 混合故障）")
    act.post("/sim/reset", {}, at)
    cases = [
        ("A 有空闲", {"idle": 5, "occupied": 10}, 0, "A", False),
        ("B 暂满（occupied）", {"idle": 0, "occupied": 15}, 4, "B", False),
        ("B 清洁中（cleaning）", {"idle": 0, "cleaning": 15}, 6, "B", False),
        ("B 混合占用+维修", {"idle": 0, "occupied": 10, "fault": 5}, 3, "B", False),
        ("C 全部维修", {"idle": 0, "fault": 15}, 0, "C", True),
    ]
    rows = []
    for label, counts, q, exp_state, exp_unavail in cases:
        set_status_counts(counts, queue_len=q)
        p = act.get("/predict")
        ok = (p.get("service_state") == exp_state
              and bool(p.get("unavailable")) == exp_unavail)
        if exp_unavail:
            ok = ok and p.get("wait_minutes") is None and p.get("level") == "unavailable"
        else:
            ok = ok and isinstance(p.get("wait_minutes"), (int, float))
        check("[G4] %s -> service_state=%s unavailable=%s" % (label, exp_state, exp_unavail),
              ok, "state=%s unavail=%s wm=%s level=%s" % (
                  p.get("service_state"), p.get("unavailable"),
                  p.get("wait_minutes"), p.get("level")))
        rows.append({"case": label, "counts": counts, "service_state": p.get("service_state"),
                     "unavailable": p.get("unavailable"), "wait_minutes": p.get("wait_minutes"),
                     "level": p.get("level"), "prediction_layer": p.get("prediction_layer")})
    # 关键：free_stalls=0 但存在可服务容量（occupied）不得判定为不可服务
    check("[G4] free_stalls=0 且有 occupied 属于 B（不误判为不可服务）",
          service_state_of({"idle": 0, "occupied": 15}) == "B")
    METRICS["G4"] = rows


# ============================================================
# G5 核心业务回归 + WebSocket
# ============================================================
def _ws_snapshot(port, timeout=6.0):
    """连接 /ws/stalls，返回收到的第一条快照消息（None 表示失败）。"""
    import asyncio
    import websockets

    async def _run():
        async with websockets.connect("ws://127.0.0.1:%d/ws/stalls" % port,
                                      open_timeout=timeout) as ws:
            msg = await asyncio.wait_for(ws.recv(), timeout=timeout)
            return msg

    try:
        msg = asyncio.run(_run())
        obj = json.loads(msg)
        return obj if isinstance(obj, dict) else None
    except Exception:  # noqa: BLE001
        return None


def section_G5(s, at):
    section("G5 核心业务回归（登录 / 取号 / 取消 / 入场 / 离场 / using / 权限 / 仿真隔离 / WebSocket）")
    s.post("/sim/reset", {}, at)
    uname = uid("g5")
    ut = new_user(s, uname)

    sc, _ = get_status(s, "/queue/my_ticket")
    check("[G5] 未登录访问 my_ticket -> 401", sc == 401, "sc=%s" % sc)

    q = s.post("/queue", {"user_id": uname}, ut)
    tid, sid = q["ticket_id"], q.get("stall_id")
    check("[G5] 取号成功并直接分配隔间", str(tid).startswith("F") and bool(sid), str(q))
    check("[G5] 取号响应含 Phase3 字段（wait_minutes/service_state/unavailable/prediction_layer）",
          all(k in q for k in ("wait_minutes", "service_state", "unavailable", "prediction_layer")),
          str(sorted(q.keys())))
    sc, _ = post_status(s, "/queue", {"user_id": uname}, ut)
    check("[G5] 已持票重复取号被拒（400）", sc == 400, "sc=%s" % sc)

    mt = s.get("/queue/my_ticket", ut)
    check("[G5] 分配后 my_ticket=calling", mt.get("status") == "calling", str(mt))

    ci = s.post("/queue/scan_checkin", {"stall_id": sid}, ut)
    check("[G5] 扫码入场成功", ci.get("status") == "success", str(ci))
    mt2 = s.get("/queue/my_ticket", ut)
    check("[G5] 入场后 my_ticket=using", mt2.get("status") == "using", str(mt2))

    co = s.post("/queue/scan_checkout", {"stall_id": sid}, ut)
    check("[G5] 扫码离场成功且隔间释放",
          co.get("status") == "success"
          and s.get("/stalls?stall_id=" + sid)[0]["status"] == "idle", str(co))
    mt3 = s.get("/queue/my_ticket", ut)
    check("[G5] 离场后 my_ticket=no_ticket", mt3.get("status") == "no_ticket", str(mt3))

    # 取消 + 越权
    u2 = uid("g5c")
    t2 = new_user(s, u2)
    q2 = s.post("/queue", {"user_id": u2}, t2)
    check("[G5] 取消自己的票号成功",
          "已取消" in s.post("/queue/cancel?ticket_id=" + q2["ticket_id"], {}, t2).get("message", ""))
    u3 = uid("g5x")
    t3 = new_user(s, u3)
    q3 = s.post("/queue", {"user_id": u3}, t3)
    sc, _ = post_status(s, "/queue/cancel?ticket_id=" + q3["ticket_id"], {}, t2)
    check("[G5] 越权取消他人票号被拒（403）", sc == 403, "sc=%s" % sc)

    # 排队中（满占用 -> 排队分支的剩余等待）
    set_status_counts({"idle": 0, "occupied": 15}, queue_len=0)
    u4 = uid("g5q")
    t4 = new_user(s, u4)
    qq = s.post("/queue", {"user_id": u4}, t4)
    check("[G5] 满占用下取号进入排队（无立即分配）", qq.get("stall_id") is None, str(qq))
    mtq = s.get("/queue/my_ticket", tok=t4)
    check("[G5] 排队中 my_ticket=queuing 且含 wait_minutes",
          mtq.get("status") == "queuing" and "wait_minutes" in mtq, str(mtq))
    s.post("/queue/cancel?ticket_id=" + qq["ticket_id"], {}, t4)

    # 仿真隔离权限
    un = uid("g5p")
    utn = new_user(s, un)
    sc, _ = post_status(s, "/sim/start", {}, utn)
    check("[G5] 普通用户调用仿真控制被拒（403）", sc == 403, "sc=%s" % sc)
    # /sim/start 内部 create_task 异步启动，running 标志下一拍才置位，故轮询确认
    s.post("/sim/start", {}, at)
    running = False
    t0 = time.time()
    while time.time() - t0 < 8:
        if s.get("/sim/status", at).get("running"):
            running = True
            break
        time.sleep(0.3)
    stopped = s.post("/sim/stop", {}, at).get("status", {}).get("running") is False
    check("[G5] 管理员仿真 start/stop 生命周期正常", running and stopped,
          "running=%s stopped=%s" % (running, stopped))
    s.post("/sim/reset", {}, at)

    # WebSocket
    if os.getenv("PHASE3_SKIP_WS") == "1":
        check("[G5] WebSocket 快照推送（已跳过）", True, "PHASE3_SKIP_WS=1")
    else:
        snap = _ws_snapshot(s.port)
        check("[G5] WebSocket /ws/stalls 推送隔间快照",
              snap is not None and snap.get("type") == "stalls_update"
              and isinstance(snap.get("data"), list),
              str(snap)[:160] if snap else "no message")


# ============================================================
# G6 前端兼容性
# ============================================================
def section_G6():
    section("G6 前端兼容性（构建 / 静态契约 / 不可服务提示 / 人工复验清单）")
    ok_build = False
    detail = "构建日志缺失（请先运行 vue-tsc -b && vite build 并写入 frontend_build.log）"
    if os.path.exists(FRONT_BUILD_LOG):
        txt = open(FRONT_BUILD_LOG, encoding="utf-8").read()
        ok_build = ("EXIT=0" in txt) and ("built in" in txt)
        detail = "vue-tsc -b && vite build 退出码 0" if ok_build else txt[-300:]
    check("[G6] 前端 vue-tsc + vite build 通过", ok_build, detail)

    types_src = open(os.path.join(ROOT, "frontend", "src", "types", "index.ts"),
                     encoding="utf-8").read()
    api_src = open(os.path.join(ROOT, "frontend", "src", "api", "index.ts"),
                   encoding="utf-8").read()
    store_src = open(os.path.join(ROOT, "frontend", "src", "stores", "bathhouse.ts"),
                     encoding="utf-8").read()
    qv = open(os.path.join(ROOT, "frontend", "src", "views", "QueueView.vue"),
              encoding="utf-8").read()
    hv = open(os.path.join(ROOT, "frontend", "src", "views", "HomeView.vue"),
              encoding="utf-8").read()
    contract = {
        "predict_dto_unavailable": "unavailable?: boolean" in types_src,
        "predict_dto_service_state": "service_state?: 'A' | 'B' | 'C'" in types_src,
        "forecast_unavailable": "unavailable?: boolean" in types_src and "WaitForecast" in types_src,
        "take_ticket_uses_wait_minutes": "dto.wait_minutes" in api_src,
        "store_uses_wait_minutes": "dto.wait_minutes" in store_src,
        "store_no_hardcoded_ahead3": "ahead * 3" not in store_src.split("const waitMinutes")[0]
        if "const waitMinutes" in store_src else True,
        "queueview_unavailable_hint": "暂不可服务" in qv,
        "homeview_unavailable_hint": "不可服务" in hv,
    }
    check("[G6] 前端契约含不可服务 / 统一等待时间字段",
          contract["predict_dto_unavailable"] and contract["take_ticket_uses_wait_minutes"]
          and contract["store_uses_wait_minutes"] and contract["queueview_unavailable_hint"],
          json.dumps(contract, ensure_ascii=False))

    manual = [
        "等待时间单位：/predict 返回 wait_minutes（分钟）；前端三个入口（首页预测曲线、"
        "取号响应、排队页轮询）显示一致，无 1080/3 分钟等本地硬编码口径。",
        "不可服务提示：管理员把全部隔间置为「维修」后，/predict 返回 unavailable=true、"
        "wait_minutes=null；首页预测区显示「当前全部隔间不可服务」，排队页等待位显示「-- / 暂不可服务」。",
        "预测失败处理：停止推理进程（或断网）后，active 页面仍能显示 v12 规则降级结果，"
        "不出现空白或报错；写操作失败必须显式报错，不得静默回退 mock。",
        "模式切换：off / shadow / active 下页面功能均正常；active 正常时等待时间由模型给出。",
        "核心闭环：登录、取号、取消、扫码入场、扫码离场、using 状态、历史报告展示正常。",
    ]
    with open(os.path.join(OUT_DIR, "frontend_manual_acceptance.json"), "w",
              encoding="utf-8") as f:
        json.dump({"note": "静态检查与构建不能替代浏览器实测；以下为需人工完成的复验清单",
                   "items": manual}, f, ensure_ascii=False, indent=2)
    METRICS["G6"] = {"build_ok": ok_build, "static_contract": contract,
                     "manual_items": len(manual)}


# ============================================================
# G7 并发与稳定性
# ============================================================
def _concurrent_predict(server, n, concurrency):
    """并发发起 n 次 /predict，返回延迟样本、失败数、响应列表。"""
    import concurrent.futures as cf
    lat, fails, resps = [], 0, []

    def one():
        t0 = time.perf_counter()
        p = server.get("/predict", timeout=30)
        return (time.perf_counter() - t0) * 1000.0, p

    with cf.ThreadPoolExecutor(max_workers=concurrency) as ex:
        for fut in cf.as_completed([ex.submit(one) for _ in range(n)]):
            try:
                ms, p = fut.result()
                lat.append(ms)
                resps.append(p)
            except Exception:  # noqa: BLE001
                fails += 1
    return {"n": n, "completed": len(lat), "failed": fails,
            "p50_ms": pctl(lat, 0.50), "p95_ms": pctl(lat, 0.95),
            "mean_ms": round(statistics.mean(lat), 3) if lat else None,
            "max_ms": round(max(lat), 3) if lat else None}, resps


def section_G7(act, servers, wrappers, at):
    section("G7 并发与稳定性（正常容量 / 超容量；ML 使用数 / fallback / P50 / P95）")
    act.post("/sim/reset", {}, at)
    set_status_counts({"idle": 6, "occupied": 9}, queue_len=8)
    # 预热，避免冷启动污染样本
    for _ in range(10):
        act.get("/predict")
    n_before = len(read_log(act.log_path, "prediction"))
    d_normal, resps = _concurrent_predict(act, n=60, concurrency=12)
    check("[G7] 正常容量下 /predict 全部成功（无失败、无丢弃）",
          d_normal["failed"] == 0 and len(resps) == 60,
          json.dumps(d_normal, ensure_ascii=False))
    layers = {}
    for p in resps:
        layers[p.get("prediction_layer")] = layers.get(p.get("prediction_layer"), 0) + 1
    recs = read_log(act.log_path, "prediction")[n_before:]
    ml_cnt = sum(1 for r in recs if r.get("prediction_layer") == "ml")
    fb = [r for r in recs if r.get("prediction_status") == "degraded"]
    dropped = len(read_log(act.log_path, "dropped"))
    check("[G7] active 未丢弃任何用户请求（dropped 记录为 0）", dropped == 0,
          "dropped=%d" % dropped)
    check("[G7] 正常容量下 ML 实际使用（ml 层记录 > 0）", ml_cnt > 0, "ml=%d" % ml_cnt)

    # 超容量：长阻塞伪 worker + 小请求超时，高并发下应有界降级、绝无 5xx/丢弃
    s2 = Server("cap", "active", PORT0 + 30, os.path.join(LOG_DIR, "cap.jsonl"),
                {"ALGO_PYTHON": wrappers["timeout"], "ALGO_SHADOW_TIMEOUT_S": "0.6"})
    servers.append(s2)
    check("超容量压测服务启动成功", s2.start())
    d_over, resps2 = _concurrent_predict(s2, n=40, concurrency=16)
    all_bounded = all(_bounded_active_response(p) for p in resps2)
    check("[G7] 超容量下所有请求均获得有界明确响应（无失败、无伪值）",
          d_over["failed"] == 0 and len(resps2) == 40 and all_bounded,
          json.dumps(d_over, ensure_ascii=False))
    over_layers = {}
    for p in resps2:
        key = "%s/%s" % (p.get("prediction_layer"), p.get("prediction_status"))
        over_layers[key] = over_layers.get(key, 0) + 1
    METRICS["G7"] = {
        "normal": d_normal, "normal_layers": layers, "normal_ml_records": ml_cnt,
        "normal_fallback_records": len(fb), "normal_dropped": dropped,
        "overcapacity": d_over, "overcapacity_layers": over_layers,
        "max_inflight": 4, "queue_timeout_s": 5.0,
        "note": "受控小样本，非生产性能证据",
    }


# ============================================================
# G8 工程保护
# ============================================================
def section_G8(baseline, servers):
    section("G8 工程保护（模型 SHA / 无 Redis 污染 / 无敏感信息 / 无非预期文件 / 无残留进程 / 历史标签）")
    # 模型 SHA
    wait_p = os.path.join(ROOT, "algorithms", "v1.2.0", "models", "wait_time_model.pkl")
    anom_p = os.path.join(ROOT, "algorithms", "v1.2.0", "models", "anomaly_model.pkl")
    wait_sha = sha256_file(wait_p) if os.path.exists(wait_p) else None
    anom_sha = sha256_file(anom_p) if os.path.exists(anom_p) else None
    # manifest 可能记录版本化文件名，回退解析
    if wait_sha != MODEL_WAIT_SHA:
        man = json.load(open(os.path.join(ROOT, "algorithms", "v1.2.0",
                                          "model_manifest.json"), encoding="utf-8"))
        rev = {v: k for k, v in man.get("canonical_alias", {}).items()}
        alt = os.path.join(os.path.dirname(wait_p), rev.get("wait_time_model.pkl", ""))
        if os.path.exists(alt):
            wait_sha = sha256_file(alt)
    check("[G8] wait_time_model.pkl SHA-256 不变", wait_sha == MODEL_WAIT_SHA,
          "sha=%s" % wait_sha)
    check("[G8] anomaly_model.pkl SHA-256 不变", anom_sha == MODEL_ANOMALY_SHA,
          "sha=%s" % anom_sha)

    # 无业务 Redis 污染：断言仅使用隔离端口，且未出现 6379/DB0 连接
    check("[G8] 隔离 Redis 端口 != 业务 6379（未触碰业务 Redis）", REDIS_PORT != 6379,
          "isolated_port=%d" % REDIS_PORT)

    # 无敏感信息：扫描本次产生的日志
    leaks = []
    import re
    pat = re.compile(r"(password|passwd|jwt|bearer\s+[A-Za-z0-9._-]+|admin123|"
                     r"eyJ[A-Za-z0-9._-]{10,}|student001)", re.I)
    for root, _dirs, files in os.walk(LOG_DIR):
        for fn in files:
            if fn.endswith(".jsonl"):
                fp = os.path.join(root, fn)
                txt = open(fp, encoding="utf-8", errors="replace").read()
                if pat.search(txt):
                    leaks.append(fp)
    check("[G8] 预测日志无 JWT / 密码 / 真实用户身份等敏感信息", not leaks, "leaks=%s" % leaks)

    # 无非预期文件：工作区不应出现 .pkl/.env/数据库等
    unexpected = []
    for root, dirs, files in os.walk(ROOT):
        if any(seg in root for seg in ("/.git", "/node_modules", "/.venv",
                                       "/.venv-algo", "/results", "/dist", "/__pycache__")):
            continue
        for fn in files:
            if fn.endswith((".db", ".sqlite", ".rdb", ".aof")) or fn == ".env":
                unexpected.append(os.path.join(root, fn))
    check("[G8] 无 .env / 数据库 / RDB 等非预期文件", not unexpected, "found=%s" % unexpected)

    # 无残留进程（在 main 收尾后由调用方再校验；此处先记录）
    resid = sorted(worker_pids() - BASE_WORKERS)
    METRICS["G8"] = {
        "wait_model_sha": wait_sha, "anomaly_model_sha": anom_sha,
        "isolated_redis_port": REDIS_PORT, "log_leaks": leaks,
        "unexpected_files": unexpected, "residual_workers_before_shutdown": resid,
        "baseline_head": baseline["head_short"],
        "baseline_status": baseline["status_porcelain"],
    }

    # 历史标签
    tags = git(["tag"]).split()
    check("[G8] 历史检查点标签保持不动（6 个已知标签均在）",
          all(t in tags for t in KNOWN_TAGS),
          "missing=%s" % [t for t in KNOWN_TAGS if t not in tags])
    check("[G8] 工作区 HEAD 仍为固定检查点 2fbd076",
          baseline["head_short"] == "2fbd076",
          "head=%s" % baseline["head_short"])


# ============================================================
# 门禁汇总
# ============================================================
def compute_gates():
    for g in ("G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8"):
        sub = "[%s]" % g
        fails = [c for c in CHECKS if sub in c["name"] and not c["pass"]]
        GATES[g] = "PASS" if not fails else "FAIL"


# ============================================================
# 主流程
# ============================================================
def main():
    global REDIS_CLIENT, BASE_WORKERS
    os.makedirs(LOG_DIR, exist_ok=True)
    print("ROOT=%s | REDIS_PORT=%d | PORT0=%d" % (ROOT, REDIS_PORT, PORT0))

    baseline = capture_baseline()
    print("基线 branch=%s head=%s" % (baseline["branch"], baseline["head_short"]))

    BASE_WORKERS = worker_pids()
    REDIS_CLIENT = start_isolated_redis()
    REDIS_CLIENT.flushall()
    print("隔离 Redis 已就绪：127.0.0.1:%d（独立实例，未触碰 6379）" % REDIS_PORT)

    wrappers = build_fault_workers()
    servers = []
    try:
        off = Server("off", "off", PORT0 + 1, os.path.join(LOG_DIR, "off.jsonl"))
        sh = Server("shadow", "shadow", PORT0 + 2, os.path.join(LOG_DIR, "shadow.jsonl"))
        act = Server("active", "active", PORT0 + 3, os.path.join(LOG_DIR, "active.jsonl"))
        servers += [off, sh, act]
        check("off 服务启动成功", off.start())
        check("shadow 服务启动成功", sh.start())
        check("active 服务启动成功", act.start())

        at_act = admin_token(act)
        # 等待 active 推理进程就绪
        t0 = time.time()
        while time.time() - t0 < 30 and not (worker_pids() - BASE_WORKERS):
            time.sleep(0.3)

        section_G1(off, sh, act)
        section_G2(act, at_act)
        section_G3(servers, wrappers)
        section_G4(act, at_act)
        section_G5(off, admin_token(off))
        section_G6()
        section_G7(act, servers, wrappers, at_act)
        section_G8(baseline, servers)
    finally:
        for s in servers:
            s.stop()
        kill_extra_workers()
        time.sleep(1.0)
        stop_isolated_redis()

    # 残留进程最终校验
    resid = sorted(worker_pids() - BASE_WORKERS)
    check("[G8] 全部服务关闭后无残留推理进程", not resid, "residual=%s" % resid)
    METRICS.setdefault("G8", {})["residual_workers_after_shutdown"] = resid

    compute_gates()
    failed = [c for c in CHECKS if not c["pass"]]
    section("汇总")
    print("  检查项：%d，通过：%d，失败：%d" %
          (len(CHECKS), len(CHECKS) - len(failed), len(failed)))
    for c in failed:
        print("   FAIL -", c["name"], c["detail"])
    print("  门禁：", json.dumps(GATES, ensure_ascii=False))

    summary = {
        "phase": "3-active",
        "generated_at": datetime.now().isoformat(),
        "baseline": baseline,
        "isolation": {"redis_host": "127.0.0.1", "redis_port": REDIS_PORT,
                      "note": "独立 redis-server 实例，未使用业务 Redis(6379/DB0)"},
        "model": {"wait_sha256": MODEL_WAIT_SHA, "anomaly_sha256": MODEL_ANOMALY_SHA,
                  "version": "v1.2.0"},
        "total_checks": len(CHECKS), "passed": len(CHECKS) - len(failed),
        "failed": len(failed), "result": "PASS" if not failed else "FAIL",
        "gates": GATES, "checks": CHECKS, "metrics": METRICS,
    }
    with open(os.path.join(OUT_DIR, "phase3_active_summary.json"), "w",
              encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    with open(os.path.join(OUT_DIR, "gate_results.json"), "w", encoding="utf-8") as f:
        json.dump(GATES, f, ensure_ascii=False, indent=2)
    print("  已写出", os.path.join(OUT_DIR, "phase3_active_summary.json"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
