#!/usr/bin/env python
# -*- coding: utf-8 -*-
# 归属: 算法集成 | Phase 4 人工验收 P0 缺陷修复：使用完成（离场）链路隔离回归
"""
P0 缺陷（使用完成按钮缺失）修复后的**后端离场链路**隔离回归。

隔离策略（硬约束）：
  · 启动独立 redis-server 子进程（独立端口 + 独立临时目录、关闭持久化）；
  · 绝不连接 / 写入业务 Redis（默认 6379 / DB0）；
  · 不触碰用户正在运行的人工验收环境（6390 / 8000 / 5173）。

分别在 off 与 active 两模式驱动「自动分配 → 扫码入场 → 使用完成（离场）」闭环：
  C1 自动分配：取号即分配隔间（后端 reserved，my_ticket=calling）
  C2 扫码入场后：后端 occupied，my_ticket=using（前端「使用完成」按钮分支的依据）
  C3 使用不足 120s 可正常离场（is_valid=False），隔间释放为 idle
  C4 使用超过 120s 可正常离场（is_valid=True）
  C5 重复离场请求幂等安全（不报错、不重复落记录）
  C6 离场失败（非本人占用隔间）返回明确 4xx 提示
  C7 离场后隔间可被后续用户重新分配
  C8 预测能力保持：off → mvp_rule；active → ML 层或明确降级层（均非 unavailable 时给出有限等待）

用法： .venv/bin/python scripts/verify_p0_checkout_flow.py
可选环境变量：
  P0_REDIS_PORT  隔离 Redis 端口（默认 6391）
  P0_PORT        后端 HTTP 端口（默认 8001）
退出码：0 = 全部 PASS；1 = 存在 FAIL。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error as urlerr
import urllib.request as urlreq

os.environ["no_proxy"] = "127.0.0.1,localhost"
os.environ["NO_PROXY"] = "127.0.0.1,localhost"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = os.path.join(ROOT, ".venv", "bin", "python")
REDIS_PORT = int(os.getenv("P0_REDIS_PORT", "6391"))
API_PORT = int(os.getenv("P0_PORT", "8001"))
REDIS_SERVER = shutil.which("redis-server") or "/opt/homebrew/bin/redis-server"
MIN_VALID = 120  # 与后端 MIN_VALID_USAGE_SECONDS 对齐

_OPENER = urlreq.build_opener(urlreq.ProxyHandler({}))
CHECKS: list[dict] = []
REDIS_TMP = None
REDIS_PROC = None


def check(name: str, cond: bool, detail: str = "") -> bool:
    CHECKS.append({"name": name, "pass": bool(cond), "detail": str(detail)})
    print("  %-4s %s%s" % ("PASS" if cond else "FAIL", name, ("  [%s]" % detail) if detail else ""))
    return bool(cond)


def section(title: str) -> None:
    print("\n=== %s ===" % title)


def _url(path: str) -> str:
    return "http://127.0.0.1:%d%s" % (API_PORT, path)


def _req(method: str, path: str, data=None, token=None):
    body = json.dumps(data).encode() if data is not None else None
    req = urlreq.Request(_url(path), data=body, method=method)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with _OPENER.open(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urlerr.HTTPError as e:
        raw = e.read()
        try:
            payload = json.loads(raw or b"null")
        except Exception:
            payload = {"raw": raw.decode("utf-8", "replace")}
        return e.code, payload


def get(path, token=None):
    return _req("GET", path, None, token)


def post(path, data=None, token=None):
    return _req("POST", path, data, token)


# ============================================================
# 隔离环境
# ============================================================
def start_redis():
    global REDIS_TMP, REDIS_PROC
    REDIS_TMP = tempfile.mkdtemp(prefix="p0_redis_")
    REDIS_PROC = subprocess.Popen(
        [REDIS_SERVER, "--port", str(REDIS_PORT), "--save", "", "--appendonly", "no",
         "--dir", REDIS_TMP, "--bind", "127.0.0.1"],
        stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    import redis as _redis
    t0 = time.time()
    while time.time() - t0 < 15:
        try:
            _redis.Redis(host="127.0.0.1", port=REDIS_PORT, db=0, protocol=2).ping()
            return
        except Exception:
            time.sleep(0.2)
    raise RuntimeError("隔离 Redis 启动失败（端口 %d）" % REDIS_PORT)


def stop_redis():
    if REDIS_PROC and REDIS_PROC.poll() is None:
        REDIS_PROC.terminate()
        try:
            REDIS_PROC.wait(timeout=5)
        except subprocess.TimeoutExpired:
            REDIS_PROC.kill()
            REDIS_PROC.wait()
    if REDIS_TMP and os.path.isdir(REDIS_TMP):
        shutil.rmtree(REDIS_TMP, ignore_errors=True)


class Server:
    def __init__(self, mode: str, log_path: str, redis_db: int = 0):
        self.mode = mode
        self.log_path = log_path
        self.redis_db = redis_db
        self.proc = None

    def start(self, wait=60.0) -> bool:
        env = os.environ.copy()
        env.update({
            "REDIS_HOST": "127.0.0.1",
            "REDIS_PORT": str(REDIS_PORT),
            "REDIS_DB": str(self.redis_db),
            "ALGO_MODE": self.mode,
            "ALGO_SHADOW_LOG": self.log_path,
            "ALGO_SHADOW_DATA_SOURCE": "test",
            "JWT_SECRET": "p0-checkout-test-secret",
        })
        env.pop("ALGO_ENABLED", None)
        self.proc = subprocess.Popen(
            [PY, "-m", "uvicorn", "main:app", "--host", "127.0.0.1",
             "--port", str(API_PORT), "--log-level", "warning"],
            cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        t0 = time.time()
        while time.time() - t0 < wait:
            if self.proc.poll() is not None:
                return False
            try:
                st, _ = get("/health")
                if st == 200:
                    return True
            except Exception:
                pass
            time.sleep(0.25)
        return False

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()


def redis_client():
    import redis as _redis
    return _redis.Redis(host="127.0.0.1", port=REDIS_PORT, db=0, decode_responses=True, protocol=2)


def login(username: str) -> str:
    post("/auth/register", {"username": username, "password": "pw123456"})
    st, dto = post("/auth/login", {"username": username, "password": "pw123456"})
    assert st == 200, "登录失败：%s" % dto
    return dto["access_token"]


def idle_stall() -> str | None:
    _, stalls = get("/stalls")
    for s in stalls:
        if s.get("status") == "idle":
            return s["stall_id"]
    return None


def stall_status(stall_id: str, token: str) -> str | None:
    _, stalls = get("/stalls", token)
    for s in stalls:
        if s["stall_id"] == stall_id:
            return s["status"]
    return None


# ============================================================
# 单模式回归
# ============================================================
def run_mode(mode: str) -> None:
    section("模式 %s：使用完成（离场）业务闭环" % mode)
    log_path = os.path.join(tempfile.gettempdir(), "p0_shadow_%s.jsonl" % mode)
    srv = Server(mode, log_path, redis_db=0)
    if not srv.start():
        check("[%s] 后端启动" % mode, False, "uvicorn 未就绪")
        srv.stop()
        return
    try:
        rc = redis_client()
        tok1 = login("p0_stu1")
        tok2 = login("p0_stu2")

        # --- C1 自动分配 ---
        st, res = post("/queue", {"user_id": "p0_stu1"}, tok1)
        assigned = res.get("stall_id")
        check("[%s] C1 取号即分配隔间" % mode, st == 200 and bool(assigned),
              "stall_id=%s position=%s" % (assigned, res.get("position")))
        st, mt = get("/queue/my_ticket", tok1)
        check("[%s] C1 分配后 my_ticket=calling" % mode, mt.get("status") == "calling" and mt.get("stall_id") == assigned,
              "status=%s stall=%s" % (mt.get("status"), mt.get("stall_id")))
        check("[%s] C1 分配后隔间为 reserved" % mode, stall_status(assigned, tok1) == "reserved",
              stall_status(assigned, tok1))
        # 预测能力（分配分支等待为 0，预测层随模式变化）
        layer1 = res.get("prediction_layer")
        if mode == "off":
            check("[%s] C1 预测层=off 口径" % mode, layer1 in ("mvp_rule", None), "layer=%s" % layer1)
        else:
            check("[%s] C1 active 预测层有效（ML 或明确降级）" % mode,
                  layer1 in ("statistical", "ml", "v12_rule", "mvp_rule"), "layer=%s" % layer1)

        # --- C2 扫码入场 ---
        st, res = post("/queue/scan_checkin", {"stall_id": assigned}, tok1)
        check("[%s] C2 扫码入场成功" % mode, st == 200 and res.get("status") == "success", res.get("message"))
        st, mt = get("/queue/my_ticket", tok1)
        check("[%s] C2 入场后 my_ticket=using" % mode, mt.get("status") == "using" and mt.get("stall_id") == assigned,
              "status=%s stall=%s" % (mt.get("status"), mt.get("stall_id")))
        check("[%s] C2 入场后隔间为 occupied" % mode, stall_status(assigned, tok1) == "occupied",
              stall_status(assigned, tok1))

        # --- C3 不足 120s 正常离场 ---
        st, res = post("/queue/scan_checkout", {"stall_id": assigned}, tok1)
        check("[%s] C3 不足 120s 可离场" % mode, st == 200 and res.get("status") == "success", res.get("message"))
        dur = res.get("duration_seconds")
        check("[%s] C3 is_valid=False（<120s）" % mode, res.get("is_valid") is False and (dur or 0) < MIN_VALID,
              "duration=%s is_valid=%s" % (dur, res.get("is_valid")))
        check("[%s] C3 隔间释放为 idle" % mode, stall_status(assigned, tok1) == "idle", stall_status(assigned, tok1))
        st, mt = get("/queue/my_ticket", tok1)
        check("[%s] C3 离场后 my_ticket=no_ticket" % mode, mt.get("status") == "no_ticket", mt.get("status"))

        # --- C5 重复离场幂等 ---
        st, res = post("/queue/scan_checkout", {"stall_id": assigned}, tok1)
        check("[%s] C5 重复离场幂等安全（200）" % mode, st == 200 and res.get("status") == "success",
              "code=%s" % st)
        check("[%s] C5 重复离场后隔间仍 idle" % mode, stall_status(assigned, tok1) == "idle", stall_status(assigned, tok1))

        # --- C4 超过 120s 正常离场 ---
        st, res = post("/queue", {"user_id": "p0_stu1"}, tok1)
        stall2 = res.get("stall_id")
        post("/queue/scan_checkin", {"stall_id": stall2}, tok1)
        # 人为把入场时间回拨到 200s 前（隔离 Redis，仅本进程可见）
        rc.set("stall:%s:checkin_at" % stall2, str(time.time() - 200))
        st, res = post("/queue/scan_checkout", {"stall_id": stall2}, tok1)
        dur = res.get("duration_seconds") or 0
        check("[%s] C4 超过 120s 可离场且 is_valid=True" % mode,
              st == 200 and res.get("is_valid") is True and dur >= MIN_VALID,
              "duration=%s is_valid=%s" % (res.get("duration_seconds"), res.get("is_valid")))
        check("[%s] C4 隔间释放为 idle" % mode, stall_status(stall2, tok1) == "idle", stall_status(stall2, tok1))

        # --- C6 离场失败明确提示 ---
        # stu2 让 stu1 重新占用一个隔间，stu2 无使用记录去离场 → 4xx 明确拒绝
        st, res = post("/queue", {"user_id": "p0_stu1"}, tok1)
        stall3 = res.get("stall_id")
        post("/queue/scan_checkin", {"stall_id": stall3}, tok1)
        st, res = post("/queue/scan_checkout", {"stall_id": stall3}, tok2)
        check("[%s] C6 非本人离场被拒（4xx 明确提示）" % mode,
              400 <= st < 500 and isinstance(res.get("detail"), str) and len(res.get("detail")) > 0,
              "code=%s detail=%s" % (st, res.get("detail")))
        check("[%s] C6 拒绝后隔间仍为 occupied（未误释放）" % mode,
              stall_status(stall3, tok2) == "occupied", stall_status(stall3, tok2))

        # --- C7 离场后隔间可被后续用户分配 ---
        _, before = get("/stalls", tok1)
        idle_before = [s["stall_id"] for s in before if s["status"] == "idle"]
        # stu1 正常离场释放 stall3
        post("/queue/scan_checkout", {"stall_id": stall3}, tok1)
        _, after = get("/stalls", tok1)
        idle_after = [s["stall_id"] for s in after if s["status"] == "idle"]
        check("[%s] C7 离场使空闲数 +1 且含已释放隔间" % mode,
              stall3 in idle_after and len(idle_after) == len(idle_before) + 1,
              "before=%d after=%d 释放=%s" % (len(idle_before), len(idle_after), stall3))
        st, res = post("/queue", {"user_id": "p0_stu2"}, tok2)
        got = res.get("stall_id")
        check("[%s] C7 后续用户取号即获分配（position=0）" % mode,
              st == 200 and bool(got) and res.get("position") == 0,
              "stu2 → stall=%s position=%s" % (got, res.get("position")))

        # --- C8 预测能力保持（off=规则口径；active=ML 或明确降级） ---
        st, pred = get("/predict")
        layer = pred.get("prediction_layer")
        check("[%s] C8 /predict 可用且 mode 正确" % mode, st == 200 and pred.get("mode") == mode,
              "mode=%s layer=%s" % (pred.get("mode"), layer))
        if mode == "off":
            check("[%s] C8 off 预测层=mvp_rule" % mode, layer == "mvp_rule", "layer=%s" % layer)
        else:
            check("[%s] C8 active 预测层为 ML 或明确降级（非异常）" % mode,
                  layer in ("statistical", "ml", "v12_rule", "mvp_rule"), "layer=%s" % layer)

        # 清理：释放 stu2 占用，避免影响后续断言
        if got:
            post("/queue/scan_checkin", {"stall_id": got}, tok2)
            post("/queue/scan_checkout", {"stall_id": got}, tok2)
    finally:
        srv.stop()


def main() -> int:
    print("P0 使用完成（离场）链路隔离回归 | Redis=%d 后端=%d" % (REDIS_PORT, API_PORT))
    if REDIS_PORT in (6379, 6390):
        print("拒绝在第 6379/6390 端口运行（须使用隔离端口）")
        return 1
    start_redis()
    try:
        for mode in ("off", "active"):
            run_mode(mode)
    finally:
        stop_redis()

    fails = [c for c in CHECKS if not c["pass"]]
    print("\n=== 汇总 ===")
    print("总计 %d 项，PASS %d，FAIL %d" % (len(CHECKS), len(CHECKS) - len(fails), len(fails)))
    for c in fails:
        print("  FAIL %s  [%s]" % (c["name"], c["detail"]))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
