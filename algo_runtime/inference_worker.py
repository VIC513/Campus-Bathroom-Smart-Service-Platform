#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
独立推理进程（worker）— 在 .venv-algo（Python 3.12.15）内运行。

职责：
  · 启动时先做**模型完整性校验（SHA-256，纯文件读取）**，通过后才反序列化；
  · 模型一次性加载并常驻；
  · 以 UTF-8 逐行 JSON 协议从 stdin 读取请求，向 stdout 写响应（每条 flush）；
  · 所有日志 / 诊断输出到 stderr（stdout 仅承载协议响应）；
  · 支持 action：health / model_info / predict_wait / shutdown。

协议：见 algo_runtime/protocol.py（PROTOCOL_VERSION=1.0）。

安全与最小权限：
  · 不读取任何项目密钥 / JWT / 用户身份 / Redis 凭据；
  · 模型仅从固定 algo-dir 读取，且校验 SHA-256 后才 joblib.load；
  · 不监听任何网络端口。

该文件**不修改**新版算法内部预测逻辑，仅作为运行外壳。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import traceback

# 让本进程可导入同目录的 protocol 模块
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from protocol import (  # noqa: E402
    PROTOCOL_VERSION, ACTION_HEALTH, ACTION_MODEL_INFO, ACTION_PREDICT_WAIT,
    ACTION_SHUTDOWN, STATUS_OK, ERR_INVALID_INPUT, ERR_NOT_LOADED,
    ERR_INFER_FAILED, ERR_PROTOCOL, decode_message, encode_message,
    make_error, make_response, validate_request, ProtocolMessageError,
)


def log(msg: str) -> None:
    """日志一律写 stderr，避免污染 stdout 协议通道。"""
    sys.stderr.write(f"[inference_worker] {msg}\n")
    sys.stderr.flush()


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Worker:
    def __init__(self, algo_dir: str, source_path: str, require_integrity: bool = True):
        self.algo_dir = os.path.abspath(algo_dir)
        self.source_path = source_path
        self.require_integrity = require_integrity
        self.started_at = time.time()
        self.source = {}
        self.model_version = "unknown"
        self.feature_schema_version = "unknown"
        self.model_sha256 = None
        self.predictor = None
        self.load_error = None
        self.request_count = 0

    # ---------- 启动：完整性校验 -> 反序列化 ----------
    def boot(self) -> None:
        # 1. 读取 SOURCE.json（来源 / 期望 SHA-256）
        try:
            with open(self.source_path, "r", encoding="utf-8") as f:
                self.source = json.load(f)
        except (OSError, ValueError) as e:
            log(f"警告：SOURCE.json 读取失败：{e}")
            self.source = {}

        model_path = os.path.join(self.algo_dir, "models", "wait_time_model.pkl")
        expected = (
            self.source.get("models", {}).get("models/wait_time_model.pkl", {}).get("sha256")
        )

        # 2. 完整性校验（先于反序列化）
        if self.require_integrity:
            if not os.path.exists(model_path):
                raise FileNotFoundError(f"模型文件缺失：{model_path}")
            actual = sha256_file(model_path)
            if expected and actual != expected:
                raise RuntimeError(
                    f"模型 SHA-256 不一致：实际 {actual} != 期望 {expected}")
            self.model_sha256 = actual
            log(f"完整性校验通过 sha256={actual[:16]}…")

        # 3. 反序列化（模块解析：algo_dir 置于 sys.path 首位）
        if self.algo_dir not in sys.path:
            sys.path.insert(0, self.algo_dir)
        import wait_time_predictor as W  # noqa: E402

        p = W.WaitTimePredictor()
        p.load(model_path)
        self.predictor = p
        self.model_version = getattr(p, "model_version", getattr(W, "VERSION", "unknown"))
        self.feature_schema_version = (
            self.source.get("feature_schema_version", f"{self.model_version}.7f"))
        log(f"模型加载完成 version={self.model_version} layer={p.default_layer} "
            f"python={sys.version.split()[0]}")

    # ---------- action 处理 ----------
    def _health(self, payload: dict) -> dict:
        return {
            "status": "healthy",
            "pid": os.getpid(),
            "uptime_s": round(time.time() - self.started_at, 3),
            "model_loaded": self.predictor is not None,
            "protocol_version": PROTOCOL_VERSION,
        }

    def _model_info(self, payload: dict) -> dict:
        p = self.predictor
        if p is None:
            raise RuntimeError("模型未加载")
        meta = getattr(p, "training_meta", {}) or {}
        return {
            "algorithm_version": self.model_version,
            "source_commit": self.source.get("source", {}).get("commit"),
            "feature_schema_version": self.feature_schema_version,
            "model_sha256": self.model_sha256,
            "feature_cols": list(getattr(p, "feature_cols", [])),
            "default_layer": getattr(p, "default_layer", None),
            "total_stalls": getattr(p, "total_stalls", None),
            "avg_duration_min": getattr(p, "avg_duration_min", None),
            "output_cap_min": getattr(p, "max_wait_min", None),
            "queue_train_max": meta.get("queue_train_max"),
            "backend": meta.get("backend"),
            "python_version": sys.version.split()[0],
        }

    def _predict_wait(self, payload: dict) -> dict:
        p = self.predictor
        if p is None:
            # 交由上层转换为 model_not_loaded
            raise _NotLoaded("模型未加载或加载失败")

        q = payload.get("queue_len")
        f = payload.get("free_stalls")
        hour = payload.get("hour")
        gender = payload.get("gender", "F")
        is_weekend = payload.get("is_weekend", 0)

        # 非有限数值 / 负数 / 非法类型 -> invalid_input（不得静默归一化）
        for name, v in (("queue_len", q), ("free_stalls", f)):
            if v is None:
                continue
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise _InvalidInput(f"{name} 必须为数值，收到 {type(v).__name__}")
            if v != v or v in (float("inf"), float("-inf")):
                raise _InvalidInput(f"{name} 为非有限数值（NaN/Inf），拒绝")
            if v < 0:
                raise _InvalidInput(f"{name} 不可为负：{v}")
        if hour is None:
            raise _InvalidInput("hour 缺失")
        if isinstance(hour, bool) or not isinstance(hour, int):
            raise _InvalidInput(f"hour 必须为整数，收到 {hour!r}")
        if not 0 <= hour <= 23:
            raise _InvalidInput(f"hour 超出范围：{hour}")

        t0 = time.perf_counter()
        detail = p.predict_detail(
            queue_len=q, hour=hour, free_stalls=f,
            gender=gender, is_weekend=is_weekend)
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 4)
        detail["model_version"] = self.model_version
        detail["model_sha256"] = self.model_sha256
        detail["output_cap_min"] = getattr(p, "max_wait_min", None)
        detail["inference_latency_ms"] = latency_ms
        return detail

    def dispatch(self, msg: dict) -> dict:
        request_id = msg.get("request_id", "")
        try:
            action = validate_request(msg)
        except ProtocolMessageError as e:
            return make_error(request_id, ERR_PROTOCOL, str(e))

        payload = msg.get("payload") or {}
        try:
            if action == ACTION_HEALTH:
                result = self._health(payload)
            elif action == ACTION_MODEL_INFO:
                result = self._model_info(payload)
            elif action == ACTION_PREDICT_WAIT:
                result = self._predict_wait(payload)
            elif action == ACTION_SHUTDOWN:
                result = {"shutdown": True}
            else:  # pragma: no cover - validate_request 已拦截
                return make_error(request_id, ERR_PROTOCOL, f"不支持的 action: {action}")
        except _InvalidInput as e:
            return make_error(request_id, ERR_INVALID_INPUT, str(e))
        except _NotLoaded as e:
            return make_error(request_id, ERR_NOT_LOADED, str(e))
        except Exception as e:  # 推理内部异常 -> inference_failed（结构化）
            return make_error(request_id, ERR_INFER_FAILED,
                              f"{type(e).__name__}: {e}",
                              detail=traceback.format_exc(limit=3))
        return make_response(request_id, STATUS_OK, result=result)

    # ---------- 主循环 ----------
    def serve(self) -> int:
        log(f"worker 就绪 algo_dir={self.algo_dir} protocol={PROTOCOL_VERSION}")
        for raw in sys.stdin:
            line = raw.rstrip("\n")
            if not line.strip():
                continue
            if len(line.encode("utf-8", errors="ignore")) > 65536:
                resp = make_error("", ERR_PROTOCOL, "请求超过单行大小上限")
                sys.stdout.write(encode_message(resp) + "\n")
                sys.stdout.flush()
                continue
            try:
                msg = decode_message(line)
            except ProtocolMessageError as e:
                resp = make_error("", ERR_PROTOCOL, str(e))
                sys.stdout.write(encode_message(resp) + "\n")
                sys.stdout.flush()
                continue

            self.request_count += 1
            resp = self.dispatch(msg)
            sys.stdout.write(encode_message(resp) + "\n")
            sys.stdout.flush()

            if msg.get("action") == ACTION_SHUTDOWN:
                log("收到 shutdown，正常退出")
                return 0
        log("stdin 关闭，退出")
        return 0


class _InvalidInput(Exception):
    """输入非法（调用方错误），映射为 invalid_input。"""


class _NotLoaded(Exception):
    """模型未加载，映射为 model_not_loaded。"""


def main() -> int:
    parser = argparse.ArgumentParser(description="独立推理进程 (JSON-over-stdio)")
    default_root = os.path.dirname(_HERE)
    parser.add_argument("--algo-dir", default=os.path.join(default_root, "algorithms", "v1.2.0"))
    parser.add_argument("--source", default=None,
                        help="SOURCE.json 路径（默认 <algo-dir>/SOURCE.json）")
    parser.add_argument("--no-integrity", action="store_true",
                        help="跳过 SHA-256 完整性校验（仅供受控测试）")
    args = parser.parse_args()

    source_path = args.source or os.path.join(args.algo_dir, "SOURCE.json")
    worker = Worker(args.algo_dir, source_path, require_integrity=not args.no_integrity)
    try:
        worker.boot()
    except Exception as e:
        log(f"启动失败：{type(e).__name__}: {e}")
        log(traceback.format_exc(limit=5))
        return 2
    return worker.serve()


if __name__ == "__main__":
    sys.exit(main())
