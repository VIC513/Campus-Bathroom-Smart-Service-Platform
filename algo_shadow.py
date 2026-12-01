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
  · active  预留，Phase 2A **禁止**对实际业务开启（仅解析，不改变业务路径）。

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

# 与原 MVP `/predict` 完全一致的整数秒口径（见 algo_service._mvp_rule_wait_minutes）
SIM_AVG_DURATION_SECONDS = algo_service.DEFAULT_AVG_DURATION_MIN * 60.0

MODES = ("off", "shadow", "active")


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
def mvp_wait_minutes(queue_len: float, idle_stalls: float,
                     avg_duration_seconds: float = SIM_AVG_DURATION_SECONDS) -> float:
    """原 MVP `/predict` 口径（整数秒 + int() 截断 + round(sec/60,1)）。"""
    if idle_stalls <= 0:
        wait_seconds = float(queue_len) * float(avg_duration_seconds)
    else:
        wait_seconds = int(float(queue_len) / float(idle_stalls) * float(avg_duration_seconds))
    return round(wait_seconds / 60.0, 1)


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

    def _run_job(self, job: Dict[str, Any]) -> None:
        snap = job["snapshot"]
        t0 = time.monotonic()
        shadow_min: Optional[float] = None
        layer: Optional[str] = None
        status = "ok"
        fallback_reason: Optional[str] = None
        model_sha: Optional[str] = None
        inf_ms: Optional[float] = None
        ipc_ms: Optional[float] = None
        warnings: List[str] = []
        try:
            res = algo_service.predict_wait(
                queue_len=snap["queue_len"], hour=snap["hour"],
                free_stalls=snap["free_stalls"], gender=snap.get("gender", "F"),
                is_weekend=bool(snap.get("is_weekend", False)),
                allow_model=True, timeout=self.config.request_timeout_s)
            shadow_min = res.get("wait_minutes")
            layer = res.get("prediction_layer")
            status = res.get("prediction_status") or "ok"
            fallback_reason = res.get("fallback_reason")
            model_sha = res.get("model_sha256")
            inf_ms = res.get("inference_latency_ms")
            ipc_ms = res.get("ipc_latency_ms")
            warnings = list(res.get("warnings") or [])
        except algo_service.AlgoInputError as e:
            status = "rejected"
            fallback_reason = "invalid_input"
            warnings = [str(e)]
        except Exception as e:  # noqa: BLE001 - 兜底：适配层理论上不会抛非 AlgoInputError
            status = "error"
            fallback_reason = "shadow_internal_error"
            warnings = ["%s: %s" % (type(e).__name__, e)]

        total_ms = round((time.monotonic() - t0) * 1000.0, 3)
        record = {
            "record_type": "prediction",
            "prediction_id": job["prediction_id"],
            "correlation_id": job.get("correlation_id"),
            "snapshot_timestamp": job["submitted_at"],
            "prediction_trigger": job["trigger"],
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
            "mvp_wait_minutes": job["mvp_wait_minutes"],
            "shadow_wait_minutes": shadow_min,
            "prediction_layer": layer,
            "prediction_status": status,
            "algorithm_version": algo_service.ALGO_SOURCE["algorithm_version"],
            "source_commit": algo_service.ALGO_SOURCE["commit_short"],
            "model_sha256": model_sha,
            "inference_latency_ms": inf_ms,
            "ipc_latency_ms": ipc_ms,
            "total_latency_ms": total_ms,
            "fallback_reason": fallback_reason,
            "warnings": warnings,
            "ts": datetime.now().isoformat(timespec="milliseconds"),
        }
        self._write_record(record)
        if status in ("rejected", "error"):
            self.failed += 1
        else:
            self.completed += 1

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


if __name__ == "__main__":
    print(json.dumps({"mode": mode(), "stats": stats()}, ensure_ascii=False, indent=2))
