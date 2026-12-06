# -*- coding: utf-8 -*-
"""
影子模式（Shadow Mode）运行期实现 — Phase 2A
成员：算法集成

定位：
  · 本模块是**影子联调**的唯一实现，业务侧（main.py）只经它提交快照与回填结果；
  · 不改变任何用户可见的预测结果（用户侧始终是原 MVP `/predict` 口径）；
  · 不在 FastAPI 异步事件循环内执行阻塞式 IPC —— 影子推理统一丢进**有界后台线程池**。

运行模式（off / shadow / active）：
  · off     保持原 MVP 行为，**不启动**任何新版推理进程（默认）；
  · shadow  原 MVP 结果仍返回前端，新版算法在后台执行并写入结构化日志；
  · active  模型正常时正式返回 ML 结果（用户可见）；故障时有界降级到 v12_rule。

用户可见预测统一入口（Phase 3）：
  · 业务侧（main.py）只经 `predict_user_visible()` 获取**用户可见等待分钟数**；
  · 同一业务状态快照、同一时间单位（分钟 / 秒）在 /predict、/queue、get_my_ticket
    之间保持一致，避免不同接口各自实现不一致的预测逻辑；
  · 可服务状态 A/B/C 由 `classify_service_state()` 依据真实隔间状态判定，
    **不把 free_stalls=0 简单等同于全部不可服务**。

配置项（与既有 ALGO_ENABLED 向后兼容，避免冲突）：
  · ALGO_MODE          off / shadow / active（显式设置时优先）
  · 未设置 ALGO_MODE 时：由 ALGO_ENABLED 推导（true->shadow, false->off），默认 off
  · ALGO_SHADOW_LOG    预测日志路径（默认 results/algorithm_shadow_v12/shadow_predictions.jsonl）
  · ALGO_SHADOW_WORKERS 后台工作线程数（默认 2）
  · ALGO_SHADOW_QUEUE   后台任务队列上限（默认 64；满则丢弃并计数）
  · ALGO_SHADOW_TIMEOUT_S 单次影子推理请求超时（秒，默认 5.0）
  · ALGO_SHADOW_DATA_SOURCE 数据来源标记 simulation/test/real（默认 real）
  · ALGO_PREWARM        shadow 下是否非阻塞预热（默认 true）

日志只记录**匿名**信息：prediction_id / 票号（系统内部流水号，不含用户身份）/
快照特征 / 数值结果 / 延迟 / 降级原因。**不记录** JWT、密码、用户名、Redis 凭据。
"""

from __future__ import annotations

import json
import logging
import os
import queue
import threading
import time
import uuid
from collections import OrderedDict
from datetime import datetime
from typing import Any, Dict, List, Optional

import algo_service

logger = logging.getLogger("algo_shadow")

_ROOT_DIR = os.path.dirname(os.path.abspath(__file__))

# 与原 MVP `/predict` 完全一致的整数秒口径（见 algo_service._mvp_rule_wait_minutes）。
# 回乘 60 会产生 1129.999… 的浮点误差，这里归一化为整数秒，确保与旧版逐字节一致。
SIM_AVG_DURATION_SECONDS = algo_service.DEFAULT_AVG_DURATION_MIN * 60.0
if abs(SIM_AVG_DURATION_SECONDS - round(SIM_AVG_DURATION_SECONDS)) < 1e-6:
    SIM_AVG_DURATION_SECONDS = float(round(SIM_AVG_DURATION_SECONDS))

MODES = ("off", "shadow", "active")

# 可服务状态分类（Phase 3 §3.4）：
#   A：存在空闲且可服务隔间；
#   B：暂时全部占用，但存在未来可释放的可服务容量（occupied/reserved/cleaning）；
#   C：全部隔间不可服务（无任何可服务容量）。
# 语义约定：idle 立即可用；occupied/reserved 使用中/待核销，会释放；
#          cleaning 清理中，会重新可用；fault 需维修，暂不可服务。
SERVICE_STATE_A = "A"
SERVICE_STATE_B = "B"
SERVICE_STATE_C = "C"
SERVICEABLE_STATUSES = ("idle", "reserved", "occupied", "cleaning")
UNSERVICEABLE_STATUSES = ("fault",)
STALL_STATUSES = ("idle", "reserved", "occupied", "cleaning", "fault")


# ============================================================
# 0. 环境变量读取工具
# ============================================================
def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(float(raw))
    except ValueError:
        logger.warning("环境变量 %s=%r 非法，使用默认 %s", name, raw, default)
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        logger.warning("环境变量 %s=%r 非法，使用默认 %s", name, raw, default)
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def resolve_mode() -> str:
    """解析运行模式；显式 ALGO_MODE 优先，否则由既有 ALGO_ENABLED 向后兼容推导。"""
    raw = os.getenv("ALGO_MODE")
    if raw is not None and raw.strip():
        mode = raw.strip().lower()
        if mode in MODES:
            return mode
        logger.warning("ALGO_MODE=%r 非法（合法值 %s），按未设置处理", raw, MODES)
    # 向后兼容：ALGO_ENABLED=true 语义映射为 shadow（active 本阶段不对业务开启）
    if os.getenv("ALGO_ENABLED") is not None:
        return "shadow" if algo_service.ALGO_ENABLED else "off"
    return "off"


# ============================================================
# 1. 配置
# ============================================================
DEFAULT_LOG_PATH = os.path.join(
    _ROOT_DIR, "results", "algorithm_shadow_v12", "shadow_predictions.jsonl")


class ShadowConfig:
    def __init__(self) -> None:
        self.mode: str = resolve_mode()
        self.log_path: str = os.getenv("ALGO_SHADOW_LOG") or DEFAULT_LOG_PATH
        self.workers: int = max(1, _env_int("ALGO_SHADOW_WORKERS", 2))
        self.max_queue: int = max(1, _env_int("ALGO_SHADOW_QUEUE", 64))
        self.request_timeout_s: float = _env_float("ALGO_SHADOW_TIMEOUT_S", 5.0)
        self.data_source: str = os.getenv("ALGO_SHADOW_DATA_SOURCE", "real")
        self.prewarm: bool = _env_bool("ALGO_PREWARM", True)
        self.pending_max: int = max(1, _env_int("ALGO_SHADOW_PENDING_MAX", 5000))
        self.stale_after_s: float = _env_float("ALGO_SHADOW_STALE_S", 1800.0)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "log_path": self.log_path,
            "workers": self.workers,
            "max_queue": self.max_queue,
            "request_timeout_s": self.request_timeout_s,
            "data_source": self.data_source,
            "prewarm": self.prewarm,
            "pending_max": self.pending_max,
            "stale_after_s": self.stale_after_s,
        }


# ============================================================
# 2. 快照构造（同一业务状态快照，供原 MVP 与新版算法共用）
# ============================================================
def mvp_wait_seconds(queue_len: float, idle_stalls: float,
                     avg_duration_seconds: float = SIM_AVG_DURATION_SECONDS) -> int:
    """原 MVP `/predict` 的整数秒口径（与 main.py 旧实现逐值一致）。"""
    if idle_stalls <= 0:
        wait_seconds = float(queue_len) * float(avg_duration_seconds)
    else:
        wait_seconds = int(float(queue_len) / float(idle_stalls) * float(avg_duration_seconds))
    return int(wait_seconds)


def mvp_wait_minutes(queue_len: float, idle_stalls: float,
                     avg_duration_seconds: float = SIM_AVG_DURATION_SECONDS) -> float:
    """原 MVP `/predict` 口径（整数秒 + int() 截断 + round(sec/60,1)）。"""
    return round(mvp_wait_seconds(queue_len, idle_stalls, avg_duration_seconds) / 60.0, 1)


def count_status_map(stalls: Optional[List[dict]] = None,
                     status_counts: Optional[Dict[str, int]] = None) -> Dict[str, int]:
    """把隔间列表归一为 {idle, reserved, occupied, cleaning, fault} 计数。"""
    counts = {s: 0 for s in STALL_STATUSES}
    if status_counts:
        for k, v in status_counts.items():
            if k in counts:
                counts[k] = int(v)
        return counts
    for s in (stalls or []):
        st = s.get("status")
        if st in counts:
            counts[st] += 1
    return counts


def classify_service_state(status_counts: Dict[str, int]) -> str:
    """依真实隔间状态判定可服务状态 A/B/C（Phase 3 §3.4）。

    不得把 free_stalls（idle）为 0 简单等同于「全部不可服务」：
    idle==0 但仍有 occupied/reserved/cleaning 时属于「暂时全忙、未来可释放」的 B。
    """
    counts = count_status_map(status_counts=status_counts)
    idle = counts.get("idle", 0)
    serviceable = sum(counts.get(s, 0) for s in SERVICEABLE_STATUSES)
    if idle > 0:
        return SERVICE_STATE_A
    if serviceable > 0:
        return SERVICE_STATE_B
    return SERVICE_STATE_C



def build_snapshot(queue_len: float,
                   free_stalls: float,
                   hour: int,
                   is_weekend: Optional[bool] = None,
                   gender: str = "F",
                   extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """构造一次预测所需的业务状态快照（在请求时刻一次性采集，随后不再读 Redis）。"""
    if is_weekend is None:
        is_weekend = datetime.now().weekday() >= 5
    snap: Dict[str, Any] = {
        "queue_len": float(queue_len),
        "free_stalls": float(free_stalls),
        "hour": int(hour),
        "is_weekend": bool(is_weekend),
        "gender": gender,
    }
    if extra:
        snap.update(extra)
    return snap


# ============================================================
# 3. 影子预测器（有界后台线程池 + 结构化日志 + 标签关联）
# ============================================================
class ShadowPredictor:
    def __init__(self, config: Optional[ShadowConfig] = None) -> None:
        self.config = config or ShadowConfig()
        self.mode = self.config.mode
        self._q: "queue.Queue[Optional[dict]]" = queue.Queue(maxsize=self.config.max_queue)
        self._workers: List[threading.Thread] = []
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._started = False
        self._stopping = False
        self._log_fh = None

        # 统计
        self.submitted = 0
        self.completed = 0
        self.failed = 0
        self.dropped = 0
        self.resolved = 0
        self.unavailable = 0
        self._prewarm_state: Dict[str, Any] = {"attempted": False, "ok": None, "error": None}

        # 预测 -> 实际等待 的关联（仅内存，避免污染业务 Redis）
        self._pending: "OrderedDict[str, dict]" = OrderedDict()
        self._pending_lock = threading.Lock()

    # ---------------- 状态 ----------------
    @property
    def enabled(self) -> bool:
        return self.mode in ("shadow", "active")

    # ---------------- 生命周期 ----------------
    def _open_log(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.config.log_path), exist_ok=True)
            self._log_fh = open(self.config.log_path, "a", encoding="utf-8")
        except OSError as e:
            self._log_fh = None
            logger.warning("无法打开影子日志 %s：%s", self.config.log_path, e)

    def _close_log(self) -> None:
        with self._write_lock:
            fh = self._log_fh
            self._log_fh = None
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass

    def start(self) -> bool:
        """启动影子线程池（幂等）。off 模式下什么都不做（不启动任何推理进程）。"""
        if not self.enabled:
            logger.info("影子模式未启用（mode=%s），不启动推理进程", self.mode)
            return False
        if self._started:
            return True
        self._open_log()
        for i in range(self.config.workers):
            t = threading.Thread(target=self._worker_loop, name="shadow-%d" % i, daemon=True)
            t.start()
            self._workers.append(t)
        self._started = True
        logger.info("影子线程池已启动：workers=%d queue=%d log=%s",
                    self.config.workers, self.config.max_queue, self.config.log_path)
        if self.config.prewarm:
            threading.Thread(target=self._prewarm, name="shadow-prewarm", daemon=True).start()
        return True

    def _prewarm(self) -> None:
        """非阻塞预热：在后台线程内拉起独立推理进程并加载模型（冷启动约 4.35s）。"""
        self._prewarm_state["attempted"] = True
        t0 = time.monotonic()
        try:
            algo_service.prewarm_algo_runtime()
            self._prewarm_state["ok"] = True
            self._prewarm_state["error"] = None
        except Exception as e:  # noqa: BLE001 - 预热失败不抛出
            self._prewarm_state["ok"] = False
            self._prewarm_state["error"] = "%s: %s" % (type(e).__name__, e)
            logger.warning("影子预热失败：%s", self._prewarm_state["error"])
        self._prewarm_state["latency_ms"] = round((time.monotonic() - t0) * 1000.0, 1)

    def stop(self) -> None:
        """停止影子线程池并回收独立推理进程（幂等）。"""
        if not self.enabled:
            return
        if self._started:
            self._stopping = True
            for _ in self._workers:
                try:
                    self._q.put_nowait(None)
                except queue.Full:
                    pass
            for t in self._workers:
                t.join(timeout=2.0)
            self._workers.clear()
            self._started = False
        self._close_log()
        try:
            algo_service.shutdown_algo_runtime()
        except Exception as e:  # noqa: BLE001
            logger.warning("关闭推理进程失败：%s: %s", type(e).__name__, e)

    # ---------------- 日志写入 ----------------
    def _write_record(self, rec: Dict[str, Any]) -> None:
        line = json.dumps(rec, ensure_ascii=False)
        with self._write_lock:
            fh = self._log_fh
            if fh is None:
                return
            try:
                fh.write(line + "\n")
                fh.flush()
            except (OSError, ValueError):
                pass

    # ---------------- 提交 ----------------
    def submit_prediction(self,
                          snapshot: Dict[str, Any],
                          trigger: str = "predict",
                          mvp_wait_minutes: Optional[float] = None,
                          correlation_id: Optional[str] = None) -> Optional[str]:
        """提交一次影子预测（**非阻塞**）。

        返回 prediction_id；若模式未启用或队列已满（丢弃）则返回 None。
        """
        if not self.enabled:
            return None
        if not self._started:
            self.start()

        prediction_id = uuid.uuid4().hex[:16]
        mvp_min = (mvp_wait_minutes if mvp_wait_minutes is not None
                   else mvp_wait_minutes_(snapshot))
        job = {
            "prediction_id": prediction_id,
            "correlation_id": correlation_id,
            "trigger": trigger,
            "snapshot": snapshot,
            "mvp_wait_minutes": mvp_min,
            "submitted_at": datetime.now().isoformat(timespec="milliseconds"),
        }
        try:
            self._q.put_nowait(job)
            self.submitted += 1
        except queue.Full:
            self.dropped += 1
            self._write_record({
                "record_type": "dropped",
                "prediction_id": prediction_id,
                "correlation_id": correlation_id,
                "prediction_trigger": trigger,
                "mode": self.mode,
                "reason": "shadow_queue_full",
                "queue_size": self._q.qsize(),
                "ts": datetime.now().isoformat(timespec="milliseconds"),
            })
            return None

        if correlation_id:
            self._register_pending(correlation_id, prediction_id, job)
        return prediction_id

    # ---------------- 工作线程 ----------------
    def _worker_loop(self) -> None:
        while True:
            try:
                job = self._q.get()
            except Exception:  # noqa: BLE001
                continue
            if job is None:  # 停止哨兵
                return
            try:
                self._run_job(job)
            except Exception as e:  # noqa: BLE001 - 工作线程绝不因单条失败而退出
                self.failed += 1
                logger.warning("影子任务异常：%s: %s", type(e).__name__, e)
            finally:
                try:
                    self._q.task_done()
                except ValueError:
                    pass

    # ---------------- 一次有界推理（shadow 与 active 共用，失败语义一致） ----------------
    def _predict_once(self, snap: Dict[str, Any],
                      timeout: Optional[float] = None) -> Dict[str, Any]:
        """执行一次有界推理，返回结构化结果。

        不抛出运行期异常：输入非法 -> status="rejected"（附 input_error）；
        运行故障 -> 适配层已降级为 v12_rule；
        非有限 / 非法模型输出 -> 明确降级到 v12_rule（不伪装为正常预测）。
        """
        out: Dict[str, Any] = {
            "wait_minutes": None, "layer": None, "status": "ok",
            "fallback_reason": None, "model_sha256": None,
            "inference_latency_ms": None, "ipc_latency_ms": None,
            "warnings": [], "input_error": None,
        }
        try:
            res = algo_service.predict_wait(
                queue_len=snap["queue_len"], hour=snap["hour"],
                free_stalls=snap["free_stalls"], gender=snap.get("gender", "F"),
                is_weekend=bool(snap.get("is_weekend", False)),
                allow_model=True,
                timeout=self.config.request_timeout_s if timeout is None else timeout)
            out.update(
                wait_minutes=res.get("wait_minutes"),
                layer=res.get("prediction_layer"),
                status=res.get("prediction_status") or "ok",
                fallback_reason=res.get("fallback_reason"),
                model_sha256=res.get("model_sha256"),
                inference_latency_ms=res.get("inference_latency_ms"),
                ipc_latency_ms=res.get("ipc_latency_ms"),
                warnings=list(res.get("warnings") or []))
        except algo_service.AlgoInputError as e:
            out.update(status="rejected", fallback_reason="invalid_input",
                       warnings=[str(e)], input_error=e)
            return out
        except Exception as e:  # noqa: BLE001 - 适配层理论上只抛 AlgoInputError
            out.update(status="error", fallback_reason="internal_error",
                       warnings=["%s: %s" % (type(e).__name__, e)])
            return out

        wm = out["wait_minutes"]
        if out["status"] == "ok" and (
                isinstance(wm, bool) or not isinstance(wm, (int, float))
                or wm != wm or wm in (float("inf"), float("-inf"))):
            out.update(
                wait_minutes=algo_service.v12_rule_fallback_wait(
                    snap["queue_len"], snap["free_stalls"]),
                layer="v12_rule", status="degraded",
                fallback_reason="invalid_model_output",
                warnings=list(out["warnings"]) + ["模型输出非有限/非法，已降级到 v12 规则"])
        return out

    def _build_prediction_record(self, prediction_id, correlation_id, trigger,
                                 submitted_at, snap, mvp_min, pred,
                                 total_ms=None, extra=None) -> Dict[str, Any]:
        """统一预测日志 schema（shadow 与 active 共用，便于一致评价）。"""
        rec = {
            "record_type": "prediction",
            "prediction_id": prediction_id,
            "correlation_id": correlation_id,
            "snapshot_timestamp": submitted_at,
            "prediction_trigger": trigger,
            "mode": self.mode,
            "data_source": self.config.data_source,
            "queue_len": snap["queue_len"],
            "free_stalls": snap["free_stalls"],
            "features": {
                "hour": snap["hour"],
                "is_weekend": int(bool(snap.get("is_weekend", False))),
                "gender_F": 1.0 if snap.get("gender", "F") == "F" else 0.0,
                "load_per_stall": round(
                    float(snap["queue_len"]) / (float(snap["free_stalls"]) + 1.0), 4),
            },
            "mvp_wait_minutes": mvp_min,
            "shadow_wait_minutes": pred.get("wait_minutes"),
            "prediction_layer": pred.get("layer"),
            "prediction_status": pred.get("status"),
            "algorithm_version": algo_service.ALGO_SOURCE["algorithm_version"],
            "source_commit": algo_service.ALGO_SOURCE["commit_short"],
            "model_sha256": pred.get("model_sha256"),
            "inference_latency_ms": pred.get("inference_latency_ms"),
            "ipc_latency_ms": pred.get("ipc_latency_ms"),
            "total_latency_ms": total_ms,
            "fallback_reason": pred.get("fallback_reason"),
            "warnings": list(pred.get("warnings") or []),
            "ts": datetime.now().isoformat(timespec="milliseconds"),
        }
        if extra:
            rec.update(extra)
        return rec

    def _run_job(self, job: Dict[str, Any]) -> None:
        snap = job["snapshot"]
        t0 = time.monotonic()
        pred = self._predict_once(snap)
        total_ms = round((time.monotonic() - t0) * 1000.0, 3)
        self._write_record(self._build_prediction_record(
            job["prediction_id"], job.get("correlation_id"), job["trigger"],
            job["submitted_at"], snap, job["mvp_wait_minutes"], pred, total_ms))
        if pred["status"] in ("rejected", "error"):
            self.failed += 1
        else:
            self.completed += 1

    # ---------------- active 模式：同步有界推理 ----------------
    def predict_sync(self, snapshot: Dict[str, Any], trigger: str = "predict",
                     mvp_wait_minutes: Optional[float] = None,
                     correlation_id: Optional[str] = None,
                     timeout: Optional[float] = None,
                     record: bool = True) -> Dict[str, Any]:
        """active 模式：同步执行一次有界推理并（可选）写入预测日志。

        运行在 FastAPI 同步端点的线程池内，**不阻塞事件循环**；有界超时 + 明确降级，
        **绝不丢弃用户请求**。`record=False` 用于高频只读轮询（不写日志、不登记关联）。
        """
        if not self._started:
            self.start()
        t0 = time.monotonic()
        pred = self._predict_once(snapshot, timeout=timeout)
        total_ms = round((time.monotonic() - t0) * 1000.0, 3)
        if record:
            prediction_id = uuid.uuid4().hex[:16]
            mvp_min = (mvp_wait_minutes if mvp_wait_minutes is not None
                       else mvp_wait_minutes_(snapshot))
            self.submitted += 1
            self._write_record(self._build_prediction_record(
                prediction_id, correlation_id, trigger,
                datetime.now().isoformat(timespec="milliseconds"),
                snapshot, mvp_min, pred, total_ms))
            if pred["status"] in ("rejected", "error"):
                self.failed += 1
            else:
                self.completed += 1
            if correlation_id:
                self._register_pending(correlation_id, prediction_id, {
                    "trigger": trigger, "snapshot": snapshot,
                    "mvp_wait_minutes": mvp_min})
        return pred

    def log_unavailable(self, snapshot: Dict[str, Any], service_state: str,
                        trigger: str = "predict", correlation_id: Optional[str] = None,
                        mvp_wait_minutes: Optional[float] = None) -> str:
        """记录一条「全部隔间不可服务」预测（**不写伪造的有限等待时间**）。"""
        prediction_id = uuid.uuid4().hex[:16]
        mvp_min = (mvp_wait_minutes if mvp_wait_minutes is not None
                   else mvp_wait_minutes_(snapshot))
        pred = {"wait_minutes": None, "layer": "unavailable", "status": "unavailable",
                "fallback_reason": "all_stalls_unserviceable", "model_sha256": None,
                "inference_latency_ms": None, "ipc_latency_ms": None, "warnings": []}
        self.submitted += 1
        self.unavailable += 1
        self._write_record(self._build_prediction_record(
            prediction_id, correlation_id, trigger,
            datetime.now().isoformat(timespec="milliseconds"),
            snapshot, mvp_min, pred, None, extra={"service_state": service_state}))
        return prediction_id

    # ---------------- 预测 -> 实际等待 关联 ----------------
    def _register_pending(self, correlation_id: str, prediction_id: str,
                          job: Dict[str, Any]) -> None:
        with self._pending_lock:
            self._pending[correlation_id] = {
                "prediction_id": prediction_id,
                "correlation_id": correlation_id,
                "trigger": job["trigger"],
                "join_ts": time.time(),
                "snapshot": job["snapshot"],
                "mvp_wait_minutes": job["mvp_wait_minutes"],
                "label_kind": ("full_wait" if job["trigger"] == "queue_join"
                               else "residual_wait"),
            }
            while len(self._pending) > self.config.pending_max:
                self._pending.popitem(last=False)

    def resolve(self, correlation_id: str, outcome: str,
                actual_wait_seconds: Optional[float] = None) -> Optional[dict]:
        """回填某预测对应的实际结果（取号 -> 核销进入的完整等待）。

        outcome ∈ served / cancelled / abandoned / timeout / incomplete
        仅 outcome == "served" 且提供 actual_wait_seconds 时给出等待标签；
        其余一律单独标注，**不作为 0 等待**处理。
        """
        with self._pending_lock:
            pend = self._pending.pop(correlation_id, None)
        if pend is None:
            return None
        # 成功服务：未显式给出实际等待时，以「取号 -> 核销入场」的间隔作为完整等待
        if outcome == "served" and actual_wait_seconds is None:
            actual_wait_seconds = time.time() - pend["join_ts"]
        has_label = outcome == "served" and actual_wait_seconds is not None
        record = {
            "record_type": "outcome",
            "prediction_id": pend["prediction_id"],
            "correlation_id": correlation_id,
            "outcome": outcome,
            "label_kind": pend["label_kind"],
            "prediction_trigger": pend["trigger"],
            "mvp_wait_minutes": pend["mvp_wait_minutes"],
            "actual_wait_seconds": (round(float(actual_wait_seconds), 3)
                                    if has_label else None),
            "actual_wait_minutes": (round(float(actual_wait_seconds) / 60.0, 3)
                                    if has_label else None),
            "mode": self.mode,
            "data_source": self.config.data_source,
            "ts": datetime.now().isoformat(timespec="milliseconds"),
        }
        self._write_record(record)
        self.resolved += 1
        return record

    def sweep_stale(self, now: Optional[float] = None) -> int:
        """将长期未回填的待关联预测标记为 incomplete（不作为 0 等待）。"""
        now = time.time() if now is None else now
        with self._pending_lock:
            stale = [cid for cid, p in self._pending.items()
                     if now - p["join_ts"] > self.config.stale_after_s]
        for cid in stale:
            self.resolve(cid, "incomplete")
        return len(stale)

    # ---------------- 统计 ----------------
    def stats(self) -> Dict[str, Any]:
        with self._pending_lock:
            pending = len(self._pending)
        return {
            "mode": self.mode,
            "enabled": self.enabled,
            "started": self._started,
            "workers": self.config.workers,
            "max_queue": self.config.max_queue,
            "queue_size": self._q.qsize(),
            "submitted": self.submitted,
            "completed": self.completed,
            "failed": self.failed,
            "dropped": self.dropped,
            "resolved": self.resolved,
            "unavailable": self.unavailable,
            "pending": pending,
            "prewarm": dict(self._prewarm_state),
            "log_path": self.config.log_path,
            "config": self.config.as_dict(),
        }


def mvp_wait_minutes_(snapshot: Dict[str, Any]) -> float:
    """从快照计算原 MVP 预测（供未显式传入时兜底）。"""
    return mvp_wait_minutes(snapshot["queue_len"], snapshot["free_stalls"])


# ============================================================
# 4. 进程内单例与便捷函数（业务侧唯一入口）
# ============================================================
_PREDICTOR: Optional[ShadowPredictor] = None
_PREDICTOR_LOCK = threading.Lock()


def get_predictor() -> ShadowPredictor:
    global _PREDICTOR
    with _PREDICTOR_LOCK:
        if _PREDICTOR is None:
            _PREDICTOR = ShadowPredictor()
        return _PREDICTOR


def mode() -> str:
    return get_predictor().mode


def shadow_enabled() -> bool:
    return get_predictor().enabled


def start() -> bool:
    return get_predictor().start()


def stop() -> None:
    get_predictor().stop()


def submit_prediction(snapshot: Dict[str, Any], trigger: str = "predict",
                      mvp_wait_minutes: Optional[float] = None,
                      correlation_id: Optional[str] = None) -> Optional[str]:
    return get_predictor().submit_prediction(
        snapshot, trigger=trigger, mvp_wait_minutes=mvp_wait_minutes,
        correlation_id=correlation_id)


def resolve(correlation_id: str, outcome: str,
            actual_wait_seconds: Optional[float] = None) -> Optional[dict]:
    return get_predictor().resolve(correlation_id, outcome, actual_wait_seconds)


def stats() -> Dict[str, Any]:
    return get_predictor().stats()


# ============================================================
# 5. 用户可见预测统一入口（Phase 3 §3.2 / §3.4）
# ============================================================
def _user_visible_result(*, wait_minutes, wait_seconds, mode, layer, status,
                         fallback_reason, degraded, service_state, unavailable,
                         model_sha256, latency_ms, data_source,
                         algorithm_version) -> Dict[str, Any]:
    """统一的用户可见预测返回结构（供 /predict、/queue、get_my_ticket 一致消费）。"""
    return {
        "wait_minutes": wait_minutes,        # 分钟；不可服务时为 None（不伪造有限值）
        "wait_seconds": wait_seconds,        # 秒；不可服务时为 None
        "prediction_layer": layer,           # mvp_rule / v12_rule / statistical / ml / unavailable
        "prediction_status": status,         # ok / degraded / unavailable
        "fallback_reason": fallback_reason,
        "degraded": degraded,
        "service_state": service_state,      # A / B / C
        "serviceable": service_state != SERVICE_STATE_C,
        "unavailable": unavailable,          # 仅 active + C 为 True
        "mode": mode,
        "model_sha256": model_sha256,
        "algorithm_version": algorithm_version,
        "data_source": data_source,
        "inference_latency_ms": latency_ms,
    }


def predict_user_visible(queue_len: float, free_stalls: float, hour: int,
                         gender: str = "F", is_weekend: Optional[bool] = None,
                         trigger: str = "predict", correlation_id: Optional[str] = None,
                         status_counts: Optional[Dict[str, int]] = None,
                         record: bool = True) -> Dict[str, Any]:
    """用户可见等待时间预测的**统一入口**（Phase 3 §3.2）。

    · off    : 原 MVP 规则值（不启动 / 不调用推理进程，不写日志）；
    · shadow : 原 MVP 规则值对用户可见，ML 仅后台对照（后台任务可有界丢弃）；
    · active : A/B 状态返回 ML（运行故障有界降级到 v12_rule）；
               C 状态返回**明确不可服务**，绝不返回伪造的有限等待时间。

    `record=False` 用于高频只读轮询（如票号轮询），只计算用户可见值、不写日志、
    不登记标签关联，避免污染评价日志。非法输入一律抛 algo_service.AlgoInputError
    （不伪装为正常预测）。
    """
    predictor = get_predictor()
    mode_ = predictor.mode
    # Phase 3 §3.3：统一入口对所有模式（含 off/shadow）先做输入校验，非法输入一律抛
    # AlgoInputError，绝不伪装为正常预测；与 active 推理路径的校验语义保持一致。
    algo_service.validate_wait_inputs(queue_len, hour, free_stalls, gender=gender,
                                      is_weekend=is_weekend)
    snapshot = build_snapshot(queue_len, free_stalls, hour,
                              is_weekend=is_weekend, gender=gender)
    mvp_min = mvp_wait_minutes(snapshot["queue_len"], snapshot["free_stalls"])
    mvp_sec = mvp_wait_seconds(snapshot["queue_len"], snapshot["free_stalls"])
    if status_counts:
        counts = count_status_map(status_counts=status_counts)
    else:
        counts = {s: 0 for s in STALL_STATUSES}
        counts["idle"] = int(free_stalls)
    service_state = classify_service_state(counts)
    ver = algo_service.ALGO_SOURCE.get("algorithm_version")
    src = predictor.config.data_source

    # ---- off / shadow：用户可见值恒为原 MVP 口径（与 Phase 2B 完全一致）----
    if mode_ in ("off", "shadow"):
        if mode_ == "shadow" and record:
            predictor.submit_prediction(
                snapshot, trigger=trigger, mvp_wait_minutes=mvp_min,
                correlation_id=correlation_id)
            if trigger == "predict":
                predictor.sweep_stale()
        return _user_visible_result(
            wait_minutes=mvp_min, wait_seconds=mvp_sec, mode=mode_, layer="mvp_rule",
            status="ok", fallback_reason=None, degraded=False,
            service_state=service_state, unavailable=False,
            model_sha256=None, latency_ms=None,
            data_source=src, algorithm_version=ver)

    # ---- active ----
    if service_state == SERVICE_STATE_C:
        if record:
            predictor.log_unavailable(snapshot, service_state, trigger=trigger,
                                      correlation_id=correlation_id,
                                      mvp_wait_minutes=mvp_min)
        return _user_visible_result(
            wait_minutes=None, wait_seconds=None, mode=mode_, layer="unavailable",
            status="unavailable", fallback_reason="all_stalls_unserviceable",
            degraded=False, service_state=SERVICE_STATE_C, unavailable=True,
            model_sha256=None, latency_ms=None,
            data_source=src, algorithm_version=ver)

    pred = predictor.predict_sync(snapshot, trigger=trigger, mvp_wait_minutes=mvp_min,
                                  correlation_id=correlation_id, record=record)
    if pred["status"] == "rejected":
        raise (pred.get("input_error") or algo_service.AlgoInputError("非法预测输入"))
    wm = pred.get("wait_minutes")
    if isinstance(wm, (int, float)) and not isinstance(wm, bool):
        wait_sec: Optional[int] = int(round(float(wm) * 60.0))
    else:
        wait_sec = None
    return _user_visible_result(
        wait_minutes=wm, wait_seconds=wait_sec, mode=mode_, layer=pred.get("layer"),
        status=pred.get("status"), fallback_reason=pred.get("fallback_reason"),
        degraded=(pred.get("status") == "degraded"),
        service_state=service_state, unavailable=False,
        model_sha256=pred.get("model_sha256"),
        latency_ms=pred.get("inference_latency_ms"),
        data_source=src, algorithm_version=ver)


if __name__ == "__main__":
    print(json.dumps({"mode": mode(), "stats": stats()}, ensure_ascii=False, indent=2))
