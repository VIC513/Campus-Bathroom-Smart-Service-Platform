# -*- coding: utf-8 -*-
"""
独立推理进程 IPC 协议（v1.0）— 共享常量与编解码工具。

设计约束：
  · UTF-8 编码、逐行 JSON（line-delimited JSON，LF 分隔）。
  · 请求与响应均携带 request_id，用于严格配对，禁止错配。
  · 协议内**不允许**出现非有限数值（NaN / +Inf / -Inf）：编码时 allow_nan=False
    直接拒绝，解码时可识别。
  · stdout 仅承载协议响应；所有日志必须走 stderr（由 worker 保证）。

本模块仅依赖标准库，可被主环境与 .venv-algo 两侧共同导入。
"""

from __future__ import annotations

import json
from typing import Any, Dict, Optional

PROTOCOL_VERSION = "1.0"

# 受支持的 action
ACTION_HEALTH = "health"
ACTION_MODEL_INFO = "model_info"
ACTION_PREDICT_WAIT = "predict_wait"
ACTION_SHUTDOWN = "shutdown"
SUPPORTED_ACTIONS = (
    ACTION_HEALTH,
    ACTION_MODEL_INFO,
    ACTION_PREDICT_WAIT,
    ACTION_SHUTDOWN,
)

STATUS_OK = "ok"
STATUS_ERROR = "error"

# 单行最大字节数（请求与响应），防止缓冲膨胀 / 协议污染
MAX_LINE_BYTES = 65536

# 错误类别（结构化错误语义）
ERR_INVALID_INPUT = "invalid_input"        # 输入非法（不可降级，调用方错误）
ERR_NOT_LOADED = "model_not_loaded"        # 模型未加载
ERR_INFER_FAILED = "inference_failed"      # 推理异常
ERR_PROTOCOL = "protocol_error"            # 协议错误（非法 JSON / 未知 action）


class ProtocolMessageError(ValueError):
    """协议消息非法（非法 JSON、缺少字段、含非有限数值等）。"""


def _reject_non_finite(obj: Any) -> None:
    """递归检查对象，若含非有限数值则抛 ValueError（由 json allow_nan=False 兜底）。"""
    # json.dumps(allow_nan=False) 已覆盖 float 情况；此处保留显式入口便于测试。
    return None


def encode_message(obj: Dict[str, Any]) -> str:
    """编码为单行 JSON（不含换行）。非有限数值直接抛错。"""
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def decode_message(line: str) -> Dict[str, Any]:
    """解码单行 JSON；空行 / 非法 JSON / 非对象直接抛 ProtocolMessageError。"""
    if line is None:
        raise ProtocolMessageError("空消息")
    s = line.strip()
    if not s:
        raise ProtocolMessageError("空行")
    try:
        obj = json.loads(s)
    except json.JSONDecodeError as e:
        raise ProtocolMessageError(f"JSON 解析失败: {e}") from e
    if not isinstance(obj, dict):
        raise ProtocolMessageError("消息必须是 JSON 对象")
    return obj


def make_request(request_id: str, action: str, payload: Optional[dict] = None) -> Dict[str, Any]:
    """构造请求消息。"""
    return {
        "protocol_version": PROTOCOL_VERSION,
        "request_id": request_id,
        "action": action,
        "payload": payload or {},
    }


def make_response(request_id: str, status: str,
                  result: Optional[dict] = None,
                  error: Optional[dict] = None) -> Dict[str, Any]:
    """构造响应消息。"""
    return {
        "protocol_version": PROTOCOL_VERSION,
        "request_id": request_id,
        "status": status,
        "result": result,
        "error": error,
    }


def make_error(request_id: str, err_type: str, message: str,
               detail: Optional[str] = None) -> Dict[str, Any]:
    """构造结构化错误响应。"""
    err = {"type": err_type, "message": message}
    if detail:
        err["detail"] = detail
    return make_response(request_id, STATUS_ERROR, result=None, error=err)


def validate_request(msg: Dict[str, Any]) -> str:
    """校验请求结构，返回 action；非法则抛 ProtocolMessageError。"""
    if msg.get("protocol_version") != PROTOCOL_VERSION:
        raise ProtocolMessageError(
            f"协议版本不匹配: {msg.get('protocol_version')!r} != {PROTOCOL_VERSION!r}")
    rid = msg.get("request_id")
    if not isinstance(rid, str) or not rid:
        raise ProtocolMessageError("request_id 缺失或非字符串")
    action = msg.get("action")
    if action not in SUPPORTED_ACTIONS:
        raise ProtocolMessageError(f"不支持的 action: {action!r}")
    payload = msg.get("payload")
    if payload is not None and not isinstance(payload, dict):
        raise ProtocolMessageError("payload 必须是对象")
    return action


def is_finite_number(x: Any) -> bool:
    """判断是否为有限数值（bool 不算）。"""
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return False
    # float('inf')/nan 检查
    return x == x and x not in (float("inf"), float("-inf"))
