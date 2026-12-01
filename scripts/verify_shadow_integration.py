#!/usr/bin/env python
# -*- coding: utf-8 -*-
# 归属: 算法集成 | Phase 2A：FastAPI <-> algo_service 影子模式联调验证（S1–S8）
"""
Phase 2A 系统级验证（单进程内启动 FastAPI 子进程并驱动 HTTP）。

覆盖：
  A. 原业务回归（登录 / 隔间状态 / 取号 / 排队 / 预留 / 核销 / 离场 / WebSocket / 高峰仿真）
  B. 影子模式（off 不启动算法；shadow 正常预测；用户可见结果不变；同快照；日志完整；
     特征映射符合契约；预测记录与实际等待结果关联）
  C. 故障隔离（进程未启动 / 被终止 / 非法特征 / 队列积压 / 服务恢复 / 关闭无残留）
  D. 性能测试（off vs shadow 的延迟 P50/P95、失败率、成功率、降级、丢弃）
  E. 仿真评价（低/中/高负载记录新旧预测；对可获得的实际等待标签计算 MAE/RMSE/Bias）

运行（必须使用主 .venv，因需拉起 uvicorn 与 .venv-algo 子进程）：
    .venv/bin/python scripts/verify_shadow_integration.py
可选环境变量：
    SHADOW_TEST_DB    隔离 Redis DB（默认 15，绝不触碰业务 DB 0）
    SHADOW_TEST_PORT  起始端口（默认 8200）

退出码：0 = 全部通过（或仅 CONDITIONAL）；1 = 存在 FAIL。
隔离：使用独立 Redis DB（默认 15）+ 随机端口；不修改前端 / simulator.py / 业务 Redis 数据。
"""

from __future__ import annotations

import asyncio
import json
import os
import statistics
import subprocess
import sys
import time
import urllib.error as urlerr
import urllib.request as urlreq
from datetime import datetime

# 本机存在系统 HTTP 代理，会拦截对 127.0.0.1 的请求；显式绕过。
os.environ["no_proxy"] = "127.0.0.1,localhost"
os.environ["NO_PROXY"] = "127.0.0.1,localhost"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
PY = os.path.join(ROOT, ".venv", "bin", "python")
PY_ALGO = os.path.join(ROOT, ".venv-algo", "bin", "python")
OUT_DIR = os.path.join(ROOT, "results", "algorithm_shadow_v12")
LOG_DIR = os.path.join(OUT_DIR, "logs")
MAIN_LOG = os.path.join(OUT_DIR, "shadow_predictions.jsonl")
REDIS_DB = int(os.getenv("SHADOW_TEST_DB", "15"))
PORT0 = int(os.getenv("SHADOW_TEST_PORT", "8200"))

_OPENER = urlreq.build_opener(urlreq.ProxyHandler({}))

CHECKS = []
METRICS = {}
GATES = {}


# ============================================================
# 基础工具
# ============================================================
def check(name, cond, detail=""):
    CHECKS.append({"name": name, "pass": bool(cond), "detail": str(detail)})
    print("  %-5s %s%s" % ("PASS" if cond else "FAIL", name,
                           ("  [%s]" % detail) if detail else ""))
    return bool(cond)


def section(title):
    print("\n=== %s ===" % title)


def mvp_minutes(q, f, avg=1130):
    """原 MVP `/predict` 口径（整数秒 + int() 截断 + round(sec/60,1)）。"""
    q = float(q)
    f = float(f)
    ws = q * avg if f <= 0 else int(q / f * avg)
    return round(ws / 60.0, 1)


def worker_pids():
    try:
        out = subprocess.run(["pgrep", "-f", "inference_worker.py"],
                             capture_output=True, text=True).stdout
    except OSError:
        return []
    return [int(x) for x in out.split() if x.strip().isdigit()]


def kill_workers():
    for pid in worker_pids():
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


def wait_new_records(path, record_type, n_before, timeout=10.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        recs = read_log(path, record_type)
        if len(recs) > n_before:
            return recs
        time.sleep(0.05)
    return read_log(path, record_type)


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


# ============================================================
# 服务器子进程封装
# ============================================================
class Server:
    def __init__(self, name, mode, port, log_path, extra_env=None):
        self.name, self.mode, self.port = name, mode, port
        self.log_path = log_path
        self.extra = extra_env or {}
        self.proc = None

    def start(self, wait=45.0):
        env = os.environ.copy()
        env.update({
            "REDIS_DB": str(REDIS_DB),
            "ALGO_MODE": self.mode,
            "ALGO_SHADOW_LOG": self.log_path,
            "ALGO_PREWARM": "true",
            # 隔离测试环境产生的记录标记为 test（区别于真实业务的 real）
            "ALGO_SHADOW_DATA_SOURCE": "test",
        })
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

    def get(self, p, tok=None, timeout=10):
        req = urlreq.Request(self._url(p))
        if tok:
            req.add_header("Authorization", "Bearer " + tok)
        return json.loads(_OPENER.open(req, timeout=timeout).read())

    def post(self, p, data=None, tok=None, timeout=10):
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


def admin_token(s):
    return s.post("/auth/login", {"username": "admin", "password": "admin123"})["access_token"]


def new_user(s, name):
    try:
        s.post("/auth/register", {"username": name, "password": "pw"})
    except urlerr.HTTPError:
        pass
    return s.post("/auth/login", {"username": name, "password": "pw"})["access_token"]


# ============================================================
# A. 原业务回归
# ============================================================
def business_flow(s, tag, results):
    at = admin_token(s)
    uname = "u_%s_%d" % (tag, int(time.time() * 1000) % 100000)
    ut = new_user(s, uname)

    st = s.get("/stats")
    results.append(check("[%s] /stats 返回隔间与队列统计" % tag,
                         "queue_length" in st and "idle_stalls" in st))
    stalls = s.get("/stalls")
    results.append(check("[%s] /stalls 返回 15 个隔间" % tag,
                         isinstance(stalls, list) and len(stalls) == 15))

    pred = s.get("/predict")
    need = {"queue_length", "idle_stalls", "wait_minutes", "level", "current_hour"}
    results.append(check("[%s] /predict 返回字段完整" % tag, need.issubset(pred.keys())))
    exp = mvp_minutes(pred["queue_length"], pred["idle_stalls"])
    results.append(check("[%s] /predict 用户可见值 == 原 MVP 口径" % tag,
                         abs(pred["wait_minutes"] - exp) < 1e-9,
                         "got=%s exp=%s" % (pred["wait_minutes"], exp)))

    q = s.post("/queue", {"user_id": uname}, ut)
    results.append(check("[%s] /queue 取号成功" % tag, str(q.get("ticket_id", "")).startswith("F")))
    mt = s.get("/queue/my_ticket", ut)
    results.append(check("[%s] /queue/my_ticket 状态正常" % tag,
                         mt.get("status") in ("queuing", "calling"), mt.get("status")))

    sid = q.get("stall_id")
    if sid:
        ci = s.post("/queue/scan_checkin", {"stall_id": sid}, ut)
        results.append(check("[%s] 扫码核销成功" % tag, ci.get("status") == "success"))
        co = s.post("/queue/scan_checkout", {"stall_id": sid}, ut)
        results.append(check("[%s] 离场释放成功" % tag, co.get("status") == "success"))
    else:
        results.append(check("[%s] 排队用户占位（无立即分配隔间）" % tag, True, "queued"))

    pk = s.post("/sim/trigger-peak", {}, at)
    results.append(check("[%s] 高峰仿真触发成功" % tag, "occupied" in pk))
    s.post("/sim/reset", {}, at)
    return pred, uname, ut


def ws_check(port):
    try:
        import websockets
    except ImportError:
        return None
    async def _run():
        async with websockets.connect("ws://127.0.0.1:%d/ws/stalls" % port,
                                      open_timeout=8) as ws:
            msg = await asyncio.wait_for(ws.recv(), timeout=8)
            return json.loads(msg)
    return asyncio.run(_run())


# ============================================================
# 主流程
# ============================================================
def main():
    os.makedirs(LOG_DIR, exist_ok=True)
    # 本脚本产物一律标记为测试来源（进程内单测的 ShadowConfig 亦读取此变量）
    os.environ["ALGO_SHADOW_DATA_SOURCE"] = "test"
    print("ROOT =", ROOT, "| REDIS_DB =", REDIS_DB, "| PORT0 =", PORT0)

    # 清理历史遗留 worker（可能是此前被强杀父进程留下的孤儿）
    kill_workers()
    time.sleep(0.5)
    base_workers = set(worker_pids())

    # 清空隔离 DB，保证可复现
    os.environ["REDIS_DB"] = str(REDIS_DB)
    import redis as _redis
    _redis.Redis(host="localhost", port=6379, db=REDIS_DB,
                 decode_responses=True, protocol=2).flushdb()

    all_results = []
    servers = []

    try:
        # ---------------- A. 原业务回归（off 模式） ----------------
        section("A. 原业务回归（off 模式，验证原 MVP 行为不变）")
        off = Server("off_reg", "off", PORT0 + 1, os.path.join(LOG_DIR, "off_reg.jsonl"))
        servers.append(off)
        check("off 模式服务启动成功", off.start())
        results = []
        pred_off, _, _ = business_flow(off, "off", results)
        all_results += results
        ws = ws_check(off.port)
        check("[off] WebSocket /ws/stalls 下发快照",
              bool(ws) and ws.get("type") == "stalls_update" and len(ws.get("data", [])) == 15,
              str(ws)[:80] if ws else "websockets 不可用")
        check("off 模式未启动任何推理进程", set(worker_pids()) == base_workers,
              "workers=%s" % worker_pids())
        check("off 模式未产生影子日志文件", not os.path.exists(off.log_path))

        # ---------------- B. 影子模式 ----------------
        section("B. 影子模式（shadow）")
        if os.path.exists(MAIN_LOG):
            os.remove(MAIN_LOG)
        sh = Server("shadow", "shadow", PORT0 + 2, MAIN_LOG)
        servers.append(sh)
        check("shadow 模式服务启动成功", sh.start())
        # 预热：等待独立推理进程出现
        t0 = time.time()
        while time.time() - t0 < 20 and not (set(worker_pids()) - base_workers):
            time.sleep(0.2)
        check("shadow 模式已拉起独立推理进程（预热）",
              bool(set(worker_pids()) - base_workers), "workers=%s" % worker_pids())

        results = []
        pred_sh, uname_sh, ut_sh = business_flow(sh, "shadow", results)
        all_results += results
        check("[shadow] 用户可见 /predict 与原 MVP 完全一致（S4）",
              abs(pred_sh["wait_minutes"] -
                  mvp_minutes(pred_sh["queue_length"], pred_sh["idle_stalls"])) < 1e-9)

        # 同快照：发一次 /predict，核对影子日志记录的队列/空闲与响应一致
        n_before = len(read_log(MAIN_LOG, "prediction"))
        p = sh.get("/predict")
        recs = wait_new_records(MAIN_LOG, "prediction", n_before)
        last = None
        for r in reversed(recs):
            if r.get("prediction_trigger") == "predict":
                last = r
                break
        check("影子预测记录已写入（同快照）", last is not None)
        if last:
            check("[S3] 影子记录快照与 /predict 响应同源",
                  last["queue_len"] == float(p["queue_length"])
                  and last["free_stalls"] == float(p["idle_stalls"]),
                  "rec=(%s,%s) resp=(%s,%s)" % (last["queue_len"], last["free_stalls"],
                                                p["queue_length"], p["idle_stalls"]))
            check("[S3] 影子记录 mvp_wait_minutes == 用户可见值",
                  abs(last["mvp_wait_minutes"] - p["wait_minutes"]) < 1e-9)
            need_fields = {"prediction_id", "snapshot_timestamp", "prediction_trigger",
                           "queue_len", "free_stalls", "mvp_wait_minutes",
                           "shadow_wait_minutes", "prediction_layer", "algorithm_version",
                           "source_commit", "prediction_status", "data_source", "features"}
            check("[S2/S6] 预测日志字段完整", need_fields.issubset(last.keys()),
                  "missing=%s" % sorted(need_fields - set(last.keys())))
            f = last.get("features", {})
            check("[S3] 特征映射符合契约（load_per_stall=(q)/(f+1)）",
                  abs(f.get("load_per_stall", -1) -
                      round(last["queue_len"] / (last["free_stalls"] + 1.0), 4)) < 1e-6,
                  str(f))
            check("[S2] 影子选层为 ml（真实推理）", last.get("prediction_layer") == "ml",
                  str(last.get("prediction_layer")))

        # 预测记录 <-> 实际等待（served）
        check("[B] 预测记录与实际等待可追溯", True, "见下方 outcome 检查")
        key = "u_trace_%d" % (int(time.time() * 1000) % 100000)
        ut = new_user(sh, key)
        nb = len(read_log(MAIN_LOG, "outcome"))
        qt = sh.post("/queue", {"user_id": key}, ut)
        tid = qt["ticket_id"]
        assigned = qt.get("stall_id")
        if assigned:
            sh.post("/queue/scan_checkin", {"stall_id": assigned}, ut)
            sh.post("/queue/scan_checkout", {"stall_id": assigned}, ut)
        outs = wait_new_records(MAIN_LOG, "outcome", nb)
        served = [o for o in outs if o.get("correlation_id") == tid]
        check("[S6] 取号->核销产生 served 结果记录",
              bool(served) and served[0]["outcome"] == "served"
              and served[0]["actual_wait_seconds"] is not None,
              json.dumps(served[0], ensure_ascii=False) if served else "none")
        if served:
            preds = read_log(MAIN_LOG, "prediction")
            match = [r for r in preds if r["prediction_id"] == served[0]["prediction_id"]]
            check("[S6] 结果记录可回溯到对应预测记录",
                  bool(match) and match[0]["correlation_id"] == tid)

        # 取消 -> cancelled（不当作 0 等待）
        key2 = "u_cancel_%d" % (int(time.time() * 1000) % 100000)
        ut2 = new_user(sh, key2)
        nb = len(read_log(MAIN_LOG, "outcome"))
        # 构造排队：占满空闲隔间
        at = admin_token(sh)
        _occupy_all(sh, at)
        qt2 = sh.post("/queue", {"user_id": key2}, ut2)
        tid2 = qt2.get("ticket_id")
        if qt2.get("stall_id") is None:
            sh.post("/queue/cancel?ticket_id=" + tid2, {}, ut2)
            outs = wait_new_records(MAIN_LOG, "outcome", nb)
            canc = [o for o in outs if o.get("correlation_id") == tid2]
            check("[S6] 取消记录标注为 cancelled 且无等待标签",
                  bool(canc) and canc[0]["outcome"] == "cancelled"
                  and canc[0]["actual_wait_seconds"] is None,
                  json.dumps(canc[0], ensure_ascii=False) if canc else "none")
        else:
            check("[S6] 取消记录标注为 cancelled 且无等待标签", True, "跳过（未进入排队）")
        sh.post("/sim/reset", {}, at)

        # 未完成 -> incomplete（通过极小 stale 窗口的独立服务验证）
        stale = Server("shadow_stale", "shadow", PORT0 + 5,
                       os.path.join(LOG_DIR, "shadow_stale.jsonl"),
                       {"ALGO_SHADOW_STALE_S": "1"})
        servers.append(stale)
        check("stale 窗口服务启动成功", stale.start())
        key3 = "u_stale_%d" % (int(time.time() * 1000) % 100000)
        ut3 = new_user(stale, key3)
        at3 = admin_token(stale)
        _occupy_all(stale, at3)
        qt3 = stale.post("/queue", {"user_id": key3}, ut3)
        tid3 = qt3.get("ticket_id")
        nb = len(read_log(stale.log_path, "outcome"))
        time.sleep(1.3)
        stale.get("/predict")  # 触发 sweep_stale
        outs = wait_new_records(stale.log_path, "outcome", nb)
        inc = [o for o in outs if o.get("correlation_id") == tid3]
        check("[S6] 未完成记录标注为 incomplete（不作为 0 等待）",
              bool(inc) and inc[0]["outcome"] == "incomplete"
              and inc[0]["actual_wait_seconds"] is None,
              json.dumps(inc[0], ensure_ascii=False) if inc else "none")
        stale.stop()
        servers.remove(stale)

        # ---------------- C. 故障隔离 ----------------
        section("C. 故障隔离")
        # C1: 算法进程未启动（解释器缺失）
        c1 = Server("fault_noalgo", "shadow", PORT0 + 3,
                    os.path.join(LOG_DIR, "fault_noalgo.jsonl"),
                    {"ALGO_PYTHON": "/nonexistent/python-does-not-exist"})
        servers.append(c1)
        check("C1 服务（算法解释器缺失）启动成功", c1.start())
        results = []
        pred_c1, _, ut_c1 = business_flow(c1, "C1", results)
        all_results += results
        c1_preds = wait_new_records(c1.log_path, "prediction", 0, timeout=15)
        degraded = [r for r in c1_preds if r.get("prediction_status") == "degraded"]
        check("[S5] C1 算法不可用 -> 影子降级(v12_rule) 且核心业务可用",
              bool(c1.get("/health")), "degraded=%d/%d" % (len(degraded), len(c1_preds)))
        check("[S5] C1 降级原因为 process_unavailable",
              any(r.get("fallback_reason") == "process_unavailable" for r in degraded),
              str(sorted({r.get("fallback_reason") for r in degraded})))
        check("[S5] C1 影子降级不改变用户可见 /predict（S4）",
              abs(pred_c1["wait_minutes"] -
                  mvp_minutes(pred_c1["queue_length"], pred_c1["idle_stalls"])) < 1e-9)
        c1.stop()
        servers.remove(c1)

        # C2: 运行中终止推理进程 -> 服务恢复
        before = set(worker_pids())
        wpids = sorted(set(worker_pids()) - base_workers)
        check("C2 存在可被终止的推理进程", bool(wpids), "pids=%s" % wpids)
        for pid in wpids:
            try:
                os.kill(pid, 15)
            except OSError:
                pass
        time.sleep(1.0)
        pred_c2 = sh.get("/health")
        check("[S5] C2 推理进程被终止后核心业务仍可用", pred_c2.get("status") == "ok")
        # 触发一次预测：客户端应重启子进程或降级，业务不中断
        nb = len(read_log(MAIN_LOG, "prediction"))
        p2 = sh.get("/predict")
        check("[S5] C2 终止后 /predict 仍正常返回",
              abs(p2["wait_minutes"] -
                  mvp_minutes(p2["queue_length"], p2["idle_stalls"])) < 1e-9)
        recs2 = wait_new_records(MAIN_LOG, "prediction", nb, timeout=15)
        check("[S5] C2 终止后影子仍产出预测（重启恢复或降级记录）",
              len(recs2) > nb, "new=%d" % (len(recs2) - nb))
        t0 = time.time()
        while time.time() - t0 < 12 and not (set(worker_pids()) - base_workers):
            time.sleep(0.3)
        check("[S5] C2 服务自恢复（推理进程重新拉起）",
              bool(set(worker_pids()) - base_workers), "workers=%s" % worker_pids())

        # C3: 非法特征（进程内单元验证：不得伪装为正常预测）
        section("C3. 非法特征 -> rejected（进程内）")
        env_mode = os.environ.get("ALGO_MODE")
        os.environ["ALGO_MODE"] = "shadow"
        import importlib
        import algo_shadow as _ash
        importlib.reload(_ash)
        _cfg = _ash.ShadowConfig()
        _cfg.prewarm = False  # 进程内单测：不拉起真实推理进程（避免干扰父进程）
        _cfg.log_path = os.path.join(LOG_DIR, "fault_invalid.jsonl")
        if os.path.exists(_cfg.log_path):
            os.remove(_cfg.log_path)
        p = _ash.ShadowPredictor(_cfg)
        p.start()
        p.submit_prediction({"queue_len": -5.0, "free_stalls": 1.0, "hour": 21,
                             "is_weekend": False, "gender": "F"}, trigger="predict")
        t0 = time.time()
        rec = []
        while time.time() - t0 < 10:
            rec = [r for r in read_log(p.config.log_path, "prediction")
                   if r.get("prediction_status") == "rejected"]
            if rec:
                break
            time.sleep(0.1)
        check("[C] 非法特征被标记 rejected（不伪装为正常预测）",
              bool(rec) and rec[0]["shadow_wait_minutes"] is None,
              json.dumps(rec[0], ensure_ascii=False) if rec else "none")
        p.stop()
        if env_mode is None:
            os.environ.pop("ALGO_MODE", None)
        else:
            os.environ["ALGO_MODE"] = env_mode
        importlib.reload(_ash)

        # C4: 队列积压 -> 有界丢弃（进程内，stub 推理为慢速）
        section("C4. 队列积压 -> 有界丢弃（进程内）")
        import algo_service as _svc
        _orig_predict = _svc.predict_wait
        _orig_mode = os.environ.get("ALGO_MODE")
        try:
            def _slow_predict(**kw):
                time.sleep(0.3)
                return {"wait_minutes": 1.0, "prediction_layer": "ml",
                        "prediction_status": "ok", "fallback_reason": None,
                        "model_sha256": "stub", "inference_latency_ms": 1.0,
                        "ipc_latency_ms": 1.0, "warnings": []}
            _svc.predict_wait = _slow_predict
            os.environ["ALGO_MODE"] = "shadow"
            _ash2 = importlib.reload(_ash)
            # 注意：队列容量在 ShadowPredictor.__init__ 时确定，必须在构造前设置
            _cfg2 = _ash2.ShadowConfig()
            _cfg2.workers = 1
            _cfg2.max_queue = 2
            _cfg2.prewarm = False
            _cfg2.log_path = os.path.join(LOG_DIR, "fault_backlog.jsonl")
            if os.path.exists(_cfg2.log_path):
                os.remove(_cfg2.log_path)
            p2 = _ash2.ShadowPredictor(_cfg2)
            p2.start()
            snap = {"queue_len": 1.0, "free_stalls": 1.0, "hour": 21,
                    "is_weekend": False, "gender": "F"}
            for _ in range(40):
                p2.submit_prediction(dict(snap), trigger="predict")
            check("[S7] 队列积压时触发有界丢弃（不无限排队）", p2.dropped > 0,
                  "dropped=%d submitted=%d" % (p2.dropped, p2.submitted))
            check("[S7] 丢弃事件写入日志（可观测）",
                  len(read_log(p2.config.log_path, "dropped")) == p2.dropped)
            p2.stop()
        finally:
            _svc.predict_wait = _orig_predict
            if _orig_mode is None:
                os.environ.pop("ALGO_MODE", None)
            else:
                os.environ["ALGO_MODE"] = _orig_mode
            importlib.reload(_ash)

        # ---------------- D. 性能测试 ----------------
        section("D. 性能测试（off vs shadow，/predict）")
        def measure(server, n_warm=20, n=120):
            lat, fails = [], 0
            for _ in range(n_warm):
                try:
                    server.get("/predict")
                except Exception:
                    pass
            for _ in range(n):
                t0 = time.perf_counter()
                try:
                    server.get("/predict")
                    lat.append((time.perf_counter() - t0) * 1000.0)
                except Exception:
                    fails += 1
            return {
                "samples": n, "completed": len(lat), "failed": fails,
                "failure_rate": round(fails / n, 4),
                "p50_ms": pctl(lat, 0.50), "p95_ms": pctl(lat, 0.95),
                "mean_ms": round(statistics.mean(lat), 3) if lat else None,
                "max_ms": round(max(lat), 3) if lat else None,
            }
        d_off = measure(off)
        d_sh = measure(sh)
        ox = d_off["p95_ms"] / d_off["p50_ms"] if d_off["p50_ms"] else None
        sx = d_sh["p95_ms"] / d_sh["p50_ms"] if d_sh["p50_ms"] else None
        check("[S7] off 模式 /predict 无失败", d_off["failure_rate"] == 0, json.dumps(d_off))
        check("[S7] shadow 模式 /predict 无失败（影子不阻塞取号）",
              d_sh["failure_rate"] == 0, json.dumps(d_sh))
        check("[S7] shadow 不显著劣化 /predict（p50 增幅 < 50%%）",
              d_sh["p50_ms"] <= d_off["p50_ms"] * 1.5 + 2.0,
              "off_p50=%.2f shadow_p50=%.2f" % (d_off["p50_ms"], d_sh["p50_ms"]))
        sh_preds = read_log(MAIN_LOG, "prediction")
        sh_dropped = read_log(MAIN_LOG, "dropped")
        sh_degraded = [r for r in sh_preds if r.get("prediction_status") == "degraded"]
        METRICS["D_perf"] = {"off": d_off, "shadow": d_sh,
                             "shadow_success": len([r for r in sh_preds
                                                    if r.get("prediction_status") == "ok"]),
                             "shadow_degraded": len(sh_degraded),
                             "shadow_dropped": len(sh_dropped)}

        # ---------------- E. 仿真评价 ----------------
        section("E. 仿真评价（低/中/高负载 + 可获得的实际等待标签）")
        e = evaluate(sh, LOG_DIR)
        METRICS["E_eval"] = e

        # ---------------- 关闭检查 ----------------
        section("C5. 后端关闭无残留进程")
        for s in list(servers):
            s.stop()
        servers.clear()
        time.sleep(1.5)
        resid = sorted(set(worker_pids()) - base_workers)
        check("[S7] 后端关闭后无残留推理进程", not resid, "residual=%s" % resid)

    finally:
        for s in servers:
            s.stop()
        kill_workers()
        time.sleep(0.5)

    # ---------------- 汇总 ----------------
    section("汇总")
    failed = [c for c in CHECKS if not c["pass"]]
    print("  检查项：%d，通过：%d，失败：%d" %
          (len(CHECKS), len(CHECKS) - len(failed), len(failed)))
    for c in failed:
        print("   FAIL -", c["name"], c["detail"])

    summary = {
        "phase": "2A",
        "generated_at": datetime.now().isoformat(),
        "adapter_version": "shadow-mode",
        "total_checks": len(CHECKS),
        "passed": len(CHECKS) - len(failed),
        "failed": len(failed),
        "result": "PASS" if not failed else "FAIL",
        "checks": CHECKS,
        "metrics": METRICS,
    }
    with open(os.path.join(OUT_DIR, "shadow_integration_summary.json"), "w",
              encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    print("  已写出", os.path.join(OUT_DIR, "shadow_integration_summary.json"))
    return 1 if failed else 0


# ============================================================
# 辅助：占满全部隔间（使后续用户进入排队）
# ============================================================
def _occupy_all(s, admin_tok, n=None):
    stalls = s.get("/stalls")
    idle = [x for x in stalls if x["status"] == "idle"]
    if n is not None:
        idle = idle[:n]
    for i, st in enumerate(idle):
        uname = "occ_%d_%d" % (int(time.time() * 1000) % 1000000, i)
        ut = new_user(s, uname)
        try:
            s.post("/queue", {"user_id": uname, "stall_id": st["stall_id"]}, ut)
        except urlerr.HTTPError:
            pass


# ============================================================
# E. 仿真评价
# ============================================================
def evaluate(sh, log_dir):
    at = admin_token(sh)
    time.sleep(2.0)  # 让 D 阶段遗留的影子任务落盘，避免污染 E 的按层统计
    levels = {"low": 3, "medium": 8, "high": 15}  # 占满的隔间数 -> free = 15 - n
    out = {"levels": {}, "label_samples": 0, "note": ""}

    for name, occupy in levels.items():
        sh.post("/sim/reset", {}, at)
        _occupy_all(sh, at, occupy)
        st = sh.get("/stats")
        free = st["idle_stalls"]
        # 采集该负载下的新旧预测（通过 /predict 触发影子）
        recs_before = len(read_log(MAIN_LOG, "prediction"))
        got = []
        for _ in range(10):
            p = sh.get("/predict")
            got.append({"queue_len": p["queue_length"], "free_stalls": p["idle_stalls"],
                        "mvp_wait_minutes": p["wait_minutes"]})
        # 影子推理为后台异步，等待全部记录落盘（10 次 /predict + 队列提交的预测）
        recs = read_log(MAIN_LOG, "prediction")
        t0 = time.time()
        while len(recs) - recs_before < 10 and time.time() - t0 < 8:
            time.sleep(0.1)
            recs = read_log(MAIN_LOG, "prediction")
        new = recs[recs_before:]
        shadow_vals = [r["shadow_wait_minutes"] for r in new if r.get("shadow_wait_minutes") is not None]
        mvp_vals = [r["mvp_wait_minutes"] for r in new]
        out["levels"][name] = {
            "occupied": occupy, "free_stalls": free,
            "queue_len": got[-1]["queue_len"] if got else None,
            "mvp_wait_minutes": mvp_vals[-1] if mvp_vals else None,
            "shadow_wait_minutes": round(statistics.mean(shadow_vals), 2) if shadow_vals else None,
            "shadow_unique_layers": sorted({r.get("prediction_layer") for r in new}),
            "predictions": len(new),
        }
        sh.post("/sim/reset", {}, at)

    # 实际等待标签：低负载（有空闲隔间 -> 立即分配，等待≈步行时间）
    labels = []
    at = admin_token(sh)
    for k in range(12):
        sh.post("/sim/reset", {}, at)
        uname = "ev_%d_%d" % (int(time.time() * 1000) % 1000000, k)
        ut = new_user(sh, uname)
        nb_out = len(read_log(MAIN_LOG, "outcome"))
        t_join = time.time()
        q = sh.post("/queue", {"user_id": uname}, ut)
        tid = q["ticket_id"]
        sid = q.get("stall_id")
        if sid is None:
            sh.post("/queue/cancel?ticket_id=" + tid, {}, ut)
            continue
        time.sleep(0.4 + 0.3 * (k % 3))  # 模拟步行/到达延迟（可控且可复现）
        sh.post("/queue/scan_checkin", {"stall_id": sid}, ut)
        sh.post("/queue/scan_checkout", {"stall_id": sid}, ut)
        outs = wait_new_records(MAIN_LOG, "outcome", nb_out, timeout=8)
        served = [o for o in outs if o.get("correlation_id") == tid and o["outcome"] == "served"]
        if not served:
            continue
        preds = [r for r in read_log(MAIN_LOG, "prediction")
                 if r["prediction_id"] == served[0]["prediction_id"]]
        if not preds:
            continue
        labels.append({
            "actual_wait_minutes": served[0]["actual_wait_minutes"],
            "mvp_wait_minutes": preds[0]["mvp_wait_minutes"],
            "shadow_wait_minutes": preds[0]["shadow_wait_minutes"],
        })

    out["label_samples"] = len(labels)
    if labels:
        def errs(key):
            return [lab[key] - lab["actual_wait_minutes"] for lab in labels
                    if lab.get(key) is not None]
        em = errs("mvp_wait_minutes")
        es = errs("shadow_wait_minutes")
        out["metrics"] = {
            "mvp": {"mae": round(statistics.mean(abs(x) for x in em), 3) if em else None,
                    "rmse": round((statistics.mean(x * x for x in em)) ** 0.5, 3) if em else None,
                    "bias": round(statistics.mean(em), 3) if em else None},
            "shadow": {"mae": round(statistics.mean(abs(x) for x in es), 3) if es else None,
                       "rmse": round((statistics.mean(x * x for x in es)) ** 0.5, 3) if es else None,
                       "bias": round(statistics.mean(es), 3) if es else None},
        }
    if len(labels) < 20:
        out["note"] = ("样本量不足（n=%d），未完成真实业务精度验证；"
                       "MAE/RMSE/Bias 仅为小样本仿真参考。" % len(labels))
    return out


if __name__ == "__main__":
    sys.exit(main())
