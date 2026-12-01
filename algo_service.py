# -*- coding: utf-8 -*-
"""
算法适配层（Algo Adapter Layer）— Phase 1.8 升级版
成员：算法集成

角色定位：
  · 本模块是**唯一运行期适配入口**（业务只经由它调用算法）；
  · algorithms/v1.2.0/contract/integration_contract.py 仅作**离线契约对照**，
    不参与任何运行期加载。

预测分层 prediction_layer（四层互斥，见 Phase 1.8E）：
  1. mvp_rule     原 MVP 规则（算法关闭时使用，数值行为与 Phase 1 完全一致）
  2. v12_rule     新版 v1.2.0 规则回退（ML 不可用时的降级；不依赖任何 ML 库）
  3. statistical  统计校正层（在独立推理进程内）
  4. ml           LightGBM 层（在独立推理进程内）

运行期架构（Phase 1.8F，人工批准 A5）：
  · 主进程（主 .venv）**不导入** LightGBM / scikit-learn / joblib；
  · 新版模型仅在独立推理子进程（.venv-algo）中加载，经 UTF-8 逐行 JSON-over-stdio
    通信（见 algo_runtime/）；
  · 算法来源冻结 d4f7e41 / 模型 v1.2.0，不自动同步远程分支。

错误语义（Phase 1.8E）：
  · 输入非法     -> 抛 AlgoInputError（不降级、不伪装为正常预测）；
  · 模型运行故障 -> 降级到 v12_rule，degraded=True 且记录 fallback_reason；
  · 算法关闭     -> 原 MVP 行为不变。

重要约束：
  - 本模块**不修改** main.py / simulator.py / Redis / 前端 / 排队业务；
  - Phase 1.8 不启用异常检测与跨区域推荐（仅版本化保留源码）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import threading
from typing import Any, Dict, List, Optional

logger = logging.getLogger("algo_service")

# ============================================================
# 0. 开关与路径（集中管理）
# ============================================================
def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


# 主开关：默认关闭。关闭时一律走原 MVP 规则，不启动/不使用任何独立推理进程。
ALGO_ENABLED: bool = _env_flag("ALGO_ENABLED", False)

_ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
_ALGO_RUNTIME_DIR = os.path.join(_ROOT_DIR, "algo_runtime")
# 新版算法：文件系统版本目录（不作为常规 Python 包名导入；仅独立推理进程加入 sys.path）
_V12_DIR = os.path.join(_ROOT_DIR, "algorithms", "v1.2.0")
_V12_SOURCE_PATH = os.path.join(_V12_DIR, "SOURCE.json")
# 旧版算法（Phase 1 基线，384a360）原位保留，运行期不再加载，仅用于回归对照与可恢复性验证
_LEGACY_ALGO_DIR = os.path.join(_ROOT_DIR, "algorithms")
_LEGACY_MODELS_DIR = os.path.join(_LEGACY_ALGO_DIR, "models")

WAIT_MODEL_PATH = os.path.join(_V12_DIR, "models", "wait_time_model.pkl")
ANOMALY_MODEL_PATH = os.path.join(_V12_DIR, "models", "anomaly_model.pkl")


def _load_source_manifest() -> Dict[str, Any]:
    try:
        with open(_V12_SOURCE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as e:  # 仅记录，不中断导入
        logger.warning("读取 SOURCE.json 失败：%s: %s", type(e).__name__, e)
        return {}


_V12_SOURCE: Dict[str, Any] = _load_source_manifest()

# 算法来源标识（冻结基线：算法 d4f7e41 / 模型 v1.2.0）
ALGO_SOURCE = {
    "repo": "origin/algorithm",
    "commit": _V12_SOURCE.get("source", {}).get(
        "commit", "d4f7e415cf21808761dd86f2e86f34d5f3a32d64"),
    "commit_short": _V12_SOURCE.get("source", {}).get("commit_short", "d4f7e41"),
    "algorithm_version": _V12_SOURCE.get("algorithm_version", "v1.2.0"),
    "feature_schema_version": _V12_SOURCE.get("feature_schema_version", "v1.2.0.7f"),
    "modules": ["wait_time_predictor.py", "anomaly_detector.py", "recommender.py"],
    "models": {
        "models/wait_time_model.pkl": _V12_SOURCE.get("models", {}).get(
            "models/wait_time_model.pkl", {}).get("sha256"),
        "models/anomaly_model.pkl": _V12_SOURCE.get("models", {}).get(
            "models/anomaly_model.pkl", {}).get("sha256"),
    },
    "legacy": {
        "commit": "384a360d781ac9336e4f1aa36f848adcafcfcf7a",
        "note": "旧版 algorithms/ 源码与模型原位保留；运行期不再加载，仅回归对照",
    },
}

# ============================================================
# 1. 特征契约与后端映射（Phase 1.8C / 1.8D）
# ============================================================
TOTAL_STALLS = 15          # 与 v1.2.0 total_stalls 一致
MAX_QUEUE_LEN = 10000.0
VALID_GENDERS = ("F", "M")

# v1.2.0 规则层常量（与 wait_time_predictor.rule_fallback_wait 默认值一致）
V12_TOTAL_STALLS = 15
V12_RULE_AVG_DURATION_MIN = float(_V12_SOURCE.get("role_avg_duration_min", 20.69))
V12_MAX_WAIT_MIN = 60.0

# 原 MVP 平均洗浴时长（SIM_CONFIG["avg_duration_seconds"]=1130 -> 分钟）
DEFAULT_AVG_DURATION_MIN: float = 1130 / 60.0

# 运行期输入特征契约：类型 / 单位 / 范围 / 默认 / 来源 / 缺失处理 / 是否进入 ML
FEATURE_CONTRACT: Dict[str, Dict[str, Any]] = {
    "queue_len": {
        "type": "number", "unit": "人", "range": [0, MAX_QUEUE_LEN],
        "required": True, "source": "REAL: redis llen(queue:female)",
        "missing_policy": "reject", "used_in_ml": True,
    },
    "free_stalls": {
        "type": "number", "unit": "个", "range": [0, TOTAL_STALLS],
        "required": True, "source": "REAL: redis 中 status==idle 的隔间数",
        "missing_policy": "missing->0（保守，v1.2.0 C7 语义）", "used_in_ml": True,
    },
    "hour": {
        "type": "int", "unit": "时", "range": [0, 23],
        "required": True, "source": "COMPUTED: datetime.now().hour",
        "missing_policy": "reject", "used_in_ml": True, "derived_ml_features": ["hour_seg", "is_peak"],
    },
    "gender": {
        "type": "str", "range": list(VALID_GENDERS), "required": False, "default": "F",
        "source": "业务上下文（本项目女生版常量）", "missing_policy": "default F",
        "used_in_ml": True, "derived_ml_features": ["gender_F"],
    },
    "is_weekend": {
        "type": "bool|0/1", "range": [0, 1], "required": False, "default": 0,
        "source": "COMPUTED: datetime.now().weekday()>=5", "missing_policy": "default 0",
        "used_in_ml": True, "derived_ml_features": ["weekend"],
    },
    "temperature": {
        "type": "number|None", "unit": "℃", "required": False, "default": None,
        "source": "无数据源", "missing_policy": "ignored（v1.2.0 起不参与计算）",
        "used_in_ml": False, "removed_in": "v1.2.0",
    },
    "avg_duration": {
        "type": "number|None", "unit": "分钟", "required": False, "default": None,
        "source": "SIM_CONFIG.avg_duration_seconds/60（仅原 MVP 规则层使用）",
        "missing_policy": "ignored（v1.2.0 ML 不参与计算）",
        "used_in_ml": False, "removed_in": "v1.2.0",
    },
    "is_fault_area": {
        "type": "bool|0/1", "required": False, "default": 0,
        "source": "无独立数据源", "missing_policy": "ignored（v1.2.0 起不参与计算）",
        "used_in_ml": False, "removed_in": "v1.2.0",
    },
}

# 后端特征映射表（Phase 1.8D）：业务数据 -> 算法特征
BACKEND_FEATURE_MAPPING: List[Dict[str, Any]] = [
    {"algo_feature": "queue_len", "backend_source": "Redis llen(queue:female)",
     "type": "number", "unit": "人", "transform": "int(direct)", "provenance": "REAL",
     "missing_policy": "reject"},
    {"algo_feature": "free_stalls", "backend_source": "Redis 中 status==idle 的隔间数",
     "type": "number", "unit": "个", "transform": "int(direct)", "provenance": "REAL",
     "missing_policy": "missing->0"},
    {"algo_feature": "hour", "backend_source": "datetime.now().hour",
     "type": "int", "unit": "时", "transform": "int(direct)", "provenance": "COMPUTED",
     "missing_policy": "reject"},
    {"algo_feature": "hour_seg", "backend_source": "由 hour 派生",
     "type": "int", "transform": "encode_hour(hour)（v1.2.0 模型内部）",
     "provenance": "DERIVED", "missing_policy": "derived"},
    {"algo_feature": "is_peak", "backend_source": "由 hour 派生",
     "type": "0/1", "transform": "21<=hour<23（v1.2.0 模型内部）",
     "provenance": "DERIVED", "missing_policy": "derived"},
    {"algo_feature": "load_per_stall", "backend_source": "由 queue_len/free_stalls 派生",
     "type": "number", "transform": "queue_len/(free_stalls+1)（v1.2.0 模型内部）",
     "provenance": "DERIVED", "missing_policy": "derived"},
    {"algo_feature": "weekend", "backend_source": "datetime.now().weekday()>=5",
     "type": "0/1", "transform": "int(bool)", "provenance": "COMPUTED",
     "missing_policy": "default 0"},
    {"algo_feature": "gender_F", "backend_source": "本项目女生版常量",
     "type": "0/1", "transform": "const 1.0", "provenance": "CONST",
     "missing_policy": "const"},
    {"algo_feature": "temperature", "backend_source": "无数据源",
     "type": "-", "transform": "不参与计算", "provenance": "REMOVED_IN_V1.2.0",
     "missing_policy": "ignored"},
    {"algo_feature": "avg_duration", "backend_source": "SIM_CONFIG（仅原 MVP 规则层）",
     "type": "number", "transform": "不参与 v1.2.0 计算", "provenance": "REMOVED_IN_V1.2.0",
     "missing_policy": "ignored"},
    {"algo_feature": "is_fault_area", "backend_source": "无独立数据源",
     "type": "0/1", "transform": "不参与计算", "provenance": "REMOVED_IN_V1.2.0",
     "missing_policy": "ignored"},
]


def feature_mapping() -> Dict[str, Any]:
    """返回后端特征映射表与 ML 特征列（供文档 / 联调核对）。"""
    return {
        "backend_feature_mapping": BACKEND_FEATURE_MAPPING,
        "feature_contract": FEATURE_CONTRACT,
        "ml_feature_cols": _V12_SOURCE.get("feature_cols", []),
        "removed_from_ml": _V12_SOURCE.get("removed_from_ml", []),
        "feature_schema_version": ALGO_SOURCE["feature_schema_version"],
    }


# ============================================================
# 2. 输入校验（Phase 1.8D）
# ============================================================
class AlgoInputError(ValueError):
    """输入校验失败（业务错误，不降级、不掩盖、不伪装为正常预测）。"""


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _is_finite(v: float) -> bool:
    return v == v and v not in (float("inf"), float("-inf"))


def validate_wait_inputs(queue_len, hour, free_stalls, gender=None, is_weekend=None,
                         temperature=None, avg_duration_min=None) -> None:
    """校验等待时间预测输入；非法一律抛 AlgoInputError（不做静默归一化）。"""
    # queue_len
    if queue_len is None:
        raise AlgoInputError("queue_len 缺失（必填）")
    if not _is_number(queue_len):
        raise AlgoInputError(f"queue_len 必须为数值，收到 {type(queue_len).__name__}")
    if not _is_finite(float(queue_len)):
        raise AlgoInputError("queue_len 为非有限数值（NaN/Inf），拒绝")
    if queue_len < 0:
        raise AlgoInputError(f"queue_len 不可为负：{queue_len}")
    if queue_len > MAX_QUEUE_LEN:
        raise AlgoInputError(f"queue_len 超出范围：{queue_len} > {MAX_QUEUE_LEN}")

    # free_stalls（缺失 / None 按 0 保守处理，与 v1.2.0 C7 一致）
    if free_stalls is None:
        free_stalls = 0.0
    if not _is_number(free_stalls):
        raise AlgoInputError(f"free_stalls 必须为数值，收到 {type(free_stalls).__name__}")
    if not _is_finite(float(free_stalls)):
        raise AlgoInputError("free_stalls 为非有限数值（NaN/Inf），拒绝")
    if free_stalls < 0:
        raise AlgoInputError(f"free_stalls 不可为负：{free_stalls}")
    if free_stalls > TOTAL_STALLS:
        raise AlgoInputError(f"free_stalls 超出范围：{free_stalls} > {TOTAL_STALLS}（隔间总数）")

    # hour
    if hour is None:
        raise AlgoInputError("hour 缺失（必填）")
    if isinstance(hour, bool) or not isinstance(hour, int):
        raise AlgoInputError(f"hour 必须为 0-23 的整数，收到 {hour!r}")
    if not (0 <= hour <= 23):
        raise AlgoInputError(f"hour 超出范围：{hour}")

    # gender
    if gender is not None:
        if not isinstance(gender, str) or gender not in VALID_GENDERS:
            raise AlgoInputError(f"gender 必须为 {VALID_GENDERS} 之一，收到 {gender!r}")

    # is_weekend
    if is_weekend is not None and not isinstance(is_weekend, bool):
        if not (isinstance(is_weekend, int) and is_weekend in (0, 1)):
            raise AlgoInputError(f"is_weekend 必须为 bool 或 0/1，收到 {is_weekend!r}")

    # temperature（仅校验，不参与 v1.2.0 计算）
    if temperature is not None:
        if not _is_number(temperature):
            raise AlgoInputError("temperature 必须为数值或 None")
        if not _is_finite(float(temperature)):
            raise AlgoInputError("temperature 为非有限数值（NaN/Inf），拒绝")

    # avg_duration_min（仅原 MVP 规则层使用）
    if avg_duration_min is not None:
        if not _is_number(avg_duration_min):
            raise AlgoInputError("avg_duration_min 必须为数值")
        if not _is_finite(float(avg_duration_min)):
            raise AlgoInputError("avg_duration_min 为非有限数值（NaN/Inf），拒绝")
        if avg_duration_min <= 0:
            raise AlgoInputError(f"avg_duration_min 必须为正：{avg_duration_min}")


def seconds_to_minutes(seconds: float) -> float:
    """秒 -> 分钟（四舍五入到 4 位）；负数抛 AlgoInputError。"""
    if seconds is None or isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        raise AlgoInputError(f"seconds 必须为数值，收到 {type(seconds).__name__}")
    if seconds < 0:
        raise AlgoInputError(f"seconds 不可为负：{seconds}")
    return round(float(seconds) / 60.0, 4)


# ============================================================
# 3. 规则层（Phase 1.8E）
# ============================================================
def _mvp_rule_wait_minutes(queue_len: float, free_stalls: float,
                           avg_duration_min: float) -> float:
    """原 MVP 规则（**精确镜像** main.py `/predict`，L364-382）。

    main.py 以整数「秒」计算：free==0 -> queue*avg_seconds；
    否则 int(queue/free*avg_seconds)；再 round(seconds/60, 1) 得分钟。
    此处保持同一口径（含 `int()` 截断与 1 位小数舍入），确保
    ALGO_ENABLED=false 时输出与旧版**完全一致**。
    """
    # avg_duration_min 由 SIM_CONFIG「秒/60」得到，回乘 60 还原整数秒口径，
    # 并对浮点回乘误差归一化，避免 int() 在整数边界上产生 ±1 秒偏差。
    avg_duration_seconds = float(avg_duration_min) * 60.0
    if abs(avg_duration_seconds - round(avg_duration_seconds)) < 1e-6:
        avg_duration_seconds = float(round(avg_duration_seconds))
    if free_stalls <= 0:
        wait_seconds = float(queue_len) * avg_duration_seconds
    else:
        wait_seconds = int(float(queue_len) / float(free_stalls) * avg_duration_seconds)
    return round(wait_seconds / 60.0, 1)


def v12_rule_fallback_wait(queue_len, free_stalls,
                           total_stalls: int = V12_TOTAL_STALLS,
                           avg_duration_min: float = V12_RULE_AVG_DURATION_MIN,
                           max_wait_min: float = V12_MAX_WAIT_MIN) -> float:
    """新版 v1.2.0 规则回退（与 wait_time_predictor.rule_fallback_wait 公式一致）。

    纯 Python 实现，**不依赖**任何 ML 库；用于 ML 不可用时的降级。
    """
    q = min(max(float(queue_len or 0.0), 0.0), 1e4)
    f = min(max(float(free_stalls or 0.0), 0.0), float(total_stalls))
    n = max(int(total_stalls), 1)
    avg = float(avg_duration_min)
    q_eff = max(q - f, 0.0)
    wait = (0.0 if f > 0 else avg / (n + 1.0)) + q_eff / n * avg
    return round(float(min(max(wait, 0.0), float(max_wait_min))), 1)


def _fallback_reason(exc: BaseException) -> str:
    name = type(exc).__name__
    if name == "AlgoTimeoutError":
        return "inference_timeout"
    if name == "AlgoUnavailableError":
        return "process_unavailable"
    if name == "ImportError":
        return "runtime_import_error"
    return "inference_error"


# ============================================================
# 4. 独立推理进程客户端（Phase 1.8F）
# ============================================================
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

try:
    from algo_runtime import client as _client_mod
    from algo_runtime.client import (  # noqa: F401
        AlgoInferenceClient, AlgoRuntimeError, AlgoUnavailableError,
        AlgoTimeoutError, AlgoInferenceError, AlgoInvalidInputError,
    )
    _RUNTIME_IMPORT_ERROR: Optional[str] = None
except ImportError as _e:  # 运行期包缺失时降级（仍可走 v12_rule）
    _client_mod = None
    _RUNTIME_IMPORT_ERROR = f"{type(_e).__name__}: {_e}"
    logger.warning("无法导入 algo_runtime.client：%s", _RUNTIME_IMPORT_ERROR)

    class AlgoRuntimeError(Exception):  # type: ignore[no-redef]
        pass

    class AlgoUnavailableError(AlgoRuntimeError):  # type: ignore[no-redef]
        pass

    class AlgoTimeoutError(AlgoRuntimeError):  # type: ignore[no-redef]
        pass

    class AlgoInferenceError(AlgoRuntimeError):  # type: ignore[no-redef]
        pass

    class AlgoInvalidInputError(AlgoRuntimeError):  # type: ignore[no-redef]
        pass

_client_lock = threading.Lock()
_algo_client = None


def _get_client():
    """获取（惰性创建）常驻推理客户端单例。"""
    global _algo_client
    if _client_mod is None:
        raise AlgoUnavailableError(f"运行期包不可用：{_RUNTIME_IMPORT_ERROR}")
    with _client_lock:
        if _algo_client is None:
            _algo_client = _client_mod.AlgoInferenceClient(
                algo_dir=_V12_DIR, source_path=_V12_SOURCE_PATH)
        return _algo_client


def _client_stats() -> Dict[str, Any]:
    with _client_lock:
        c = _algo_client
    if c is None:
        return {"created": False}
    try:
        s = c.stats()
        s["created"] = True
        return s
    except Exception as e:  # noqa: BLE001 - 状态查询不应抛出
        return {"created": True, "error": f"{type(e).__name__}: {e}"}


def restart_algo_runtime():
    """显式重启独立推理子进程（关闭旧进程后惰性重建）。"""
    global _algo_client
    with _client_lock:
        if _algo_client is not None:
            try:
                _algo_client.close()
            except Exception as e:  # noqa: BLE001
                logger.warning("关闭旧推理客户端失败：%s: %s", type(e).__name__, e)
            _algo_client = None
    return _get_client()


def shutdown_algo_runtime() -> None:
    """关闭独立推理子进程，回收资源（幂等）。"""
    global _algo_client
    with _client_lock:
        c = _algo_client
        _algo_client = None
    if c is not None:
        c.close()


def prewarm_algo_runtime(timeout: Optional[float] = None) -> Dict[str, Any]:
    """预热独立推理子进程（加载模型）。

    **本函数是阻塞的**；"非阻塞预热"由调用方在后台线程中保证（见 algo_shadow）。
    仅用于 shadow 模式，需显式调用；off 模式不得调用（避免启动推理进程）。
    """
    client = _get_client()
    client.ensure_started(timeout=timeout)
    return client.stats()


# ============================================================
# 5. 模型完整性（SHA-256，只读，先于任何反序列化）
# ============================================================
def sha256_file(path: str) -> Optional[str]:
    """计算文件 SHA-256；文件不存在返回 None。"""
    if not os.path.exists(path):
        return None
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_model_integrity() -> Dict[str, Dict[str, Any]]:
    """校验 v1.2.0 模型 SHA-256 是否与 SOURCE.json 记录一致（只读）。"""
    expected = ALGO_SOURCE["models"]
    out: Dict[str, Dict[str, Any]] = {}
    for name, path, key in (
            ("wait_time_model.pkl", WAIT_MODEL_PATH, "models/wait_time_model.pkl"),
            ("anomaly_model.pkl", ANOMALY_MODEL_PATH, "models/anomaly_model.pkl")):
        actual = sha256_file(path)
        exp = expected.get(key)
        out[name] = {
            "path": path,
            "exists": actual is not None,
            "sha256": actual,
            "expected": exp,
            "match": actual is not None and actual == exp,
        }
    return out


_load_lock = threading.Lock()
_load_state: Dict[str, Any] = {
    "attempts": 0,
    "error": None,
    "per_model": {
        "wait": {"loaded": False, "error": None},
        "anomaly": {"loaded": False, "error": None},
    },
}


def _refresh_integrity_state() -> Dict[str, Dict[str, Any]]:
    """依据 SHA-256 重新计算两模型可用状态（不反序列化）。"""
    integ = verify_model_integrity()
    errors: List[str] = []
    for key, name in (("wait", "wait_time_model.pkl"), ("anomaly", "anomaly_model.pkl")):
        info = integ[name]
        if not info["exists"]:
            msg = f"{name} 文件缺失（完整性校验未通过）"
            _load_state["per_model"][key] = {"loaded": False, "error": msg}
            errors.append(msg)
        elif not info["match"]:
            msg = (f"{name} 完整性校验失败: sha256={info['sha256']} "
                   f"!= 期望 {info['expected']}")
            _load_state["per_model"][key] = {"loaded": False, "error": msg}
            errors.append(msg)
        else:
            _load_state["per_model"][key] = {"loaded": True, "error": None}
    _load_state["error"] = "; ".join(errors) if errors else None
    return integ


def load_models() -> bool:
    """触发一次完整性校验；返回等待时间模型是否可用。"""
    return reload_models()


def reload_models() -> bool:
    """重新执行「完整性校验 -> （必要时）重启独立推理子进程」。

    采用显式重试而非自动无限重试，避免文件/环境长期异常导致失败风暴。
    """
    with _load_lock:
        _load_state["attempts"] += 1
        _refresh_integrity_state()
        wait_ok = bool(_load_state["per_model"]["wait"]["loaded"])
    # 算法关闭时不启动新版推理进程（Phase 1.8 约束）
    if wait_ok and ALGO_ENABLED:
        try:
            restart_algo_runtime()
        except Exception as e:  # noqa: BLE001
            logger.warning("重启独立推理子进程失败：%s: %s", type(e).__name__, e)
    return wait_ok


def get_status() -> Dict[str, Any]:
    """当前适配层状态（不触发子进程启动）。"""
    with _load_lock:
        per_model = {k: dict(v) for k, v in _load_state["per_model"].items()}
        error = _load_state["error"]
        attempts = _load_state["attempts"]
    return {
        "enabled": ALGO_ENABLED,
        "runtime": "independent_process",
        "algo_dir": _V12_DIR,
        "legacy_algo_dir": _LEGACY_ALGO_DIR,
        "models_dir": os.path.join(_V12_DIR, "models"),
        "loaded": per_model["wait"]["loaded"],
        "loaded_models": [k for k, v in per_model.items() if v["loaded"]],
        "load_attempted": attempts > 0,
        "load_attempts": attempts,
        "load_error": error,
        "per_model": per_model,
        "source": ALGO_SOURCE,
        "runtime_import_error": _RUNTIME_IMPORT_ERROR,
        "client": _client_stats(),
    }


# ============================================================
# 6. 对外推理入口（Phase 1.8C / 1.8E / 1.8G）
# ============================================================
def predict_wait(queue_len: float,
                 hour: int,
                 avg_duration_min: float = DEFAULT_AVG_DURATION_MIN,
                 free_stalls: float = 0,
                 temperature: Optional[float] = None,
                 is_weekend: bool = False,
                 is_fault_area: bool = False,
                 gender: str = "F",
                 allow_model: Optional[bool] = None,
                 timeout: Optional[float] = None) -> Dict[str, Any]:
    """等待时间预测适配入口（唯一运行期入口）。

    返回：wait_minutes + 预测层（prediction_layer）+ 来源 + 可观测性字段。

    · allow_model 默认取 ALGO_ENABLED；False 时走原 MVP 规则（行为不变）。
    · 输入非法 -> 抛 AlgoInputError（不降级、不伪装）。
    · 模型运行故障 / 超时 / 进程不可用 -> 降级到 v12_rule（degraded=True）。
    · temperature / avg_duration / is_fault_area 仅为兼容旧调用；v1.2.0 不参与 ML。
    """
    validate_wait_inputs(queue_len=queue_len, hour=hour, free_stalls=free_stalls,
                         gender=gender, is_weekend=is_weekend,
                         temperature=temperature, avg_duration_min=avg_duration_min)
    free_stalls = 0.0 if free_stalls is None else float(free_stalls)
    use_model = ALGO_ENABLED if allow_model is None else bool(allow_model)

    result: Dict[str, Any] = {
        "enabled": ALGO_ENABLED,
        "algorithm": "wait_time_predictor",
        "algorithm_version": ALGO_SOURCE["algorithm_version"],
        "source_commit": ALGO_SOURCE["commit_short"],
        "feature_schema_version": ALGO_SOURCE["feature_schema_version"],
        "prediction_layer": None,
        "prediction_status": None,
        "model_sha256": None,
        "inference_latency_ms": None,
        "ipc_latency_ms": None,
        "fallback_reason": None,
        "capped": False,
        "cap_min": V12_MAX_WAIT_MIN,
        "all_stalls_busy": free_stalls <= 0,
        "degraded": False,
        "error": None,
    }

    # ---- 路径 1：算法关闭 -> 原 MVP 规则（行为与 Phase 1 完全一致） ----
    if not use_model:
        result.update(
            wait_minutes=_mvp_rule_wait_minutes(queue_len, free_stalls, avg_duration_min),
            source="rule_fallback(disabled)",
            layer="rule",
            prediction_layer="mvp_rule",
            prediction_status="ok",
        )
        return result

    # ---- 路径 2/3/4：独立推理进程（ml / statistical）----
    try:
        client = _get_client()
        detail = client.predict_wait(
            queue_len=float(queue_len), hour=int(hour), free_stalls=free_stalls,
            gender=gender, is_weekend=bool(is_weekend), timeout=timeout)
    except AlgoInvalidInputError as e:
        # 非法输入不得伪装为正常预测：原样抛出
        raise AlgoInputError(str(e)) from e
    except (AlgoUnavailableError, AlgoTimeoutError, AlgoInferenceError,
            ImportError, AlgoRuntimeError) as e:
        # 模型运行故障 -> 新版规则回退（不依赖 ML 库）
        result.update(
            wait_minutes=v12_rule_fallback_wait(queue_len, free_stalls),
            source="rule_fallback(runtime_unavailable)",
            layer="rule",
            prediction_layer="v12_rule",
            prediction_status="degraded",
            degraded=True,
            error=f"{type(e).__name__}: {e}",
            fallback_reason=_fallback_reason(e),
        )
        return result

    wait_min = float(detail.get("wait_min"))
    layer = detail.get("layer", "ml")
    cap = detail.get("output_cap_min", V12_MAX_WAIT_MIN)
    result.update(
        wait_minutes=wait_min,
        source="model",
        layer=layer,                       # 兼容旧字段：ml / statistical
        prediction_layer=layer,            # 四层词汇：ml / statistical
        prediction_status="ok",
        model_sha256=detail.get("model_sha256") or ALGO_SOURCE["models"]["models/wait_time_model.pkl"],
        inference_latency_ms=detail.get("inference_latency_ms"),
        ipc_latency_ms=detail.get("ipc_latency_ms"),
        capped=bool(cap is not None and wait_min >= float(cap)),
        warnings=detail.get("warnings", []),
    )
    # 注意：模型输出已被算法内部上界截断；截断前数值未经可靠保留，故**不伪造**
    #       （不输出 uncapped_wait_minutes）。
    return result


def predict_wait_detail(queue_len: float, hour: int, **kw) -> Dict[str, Any]:
    """predict_wait 的别名（便于语义清晰的调用点）。"""
    return predict_wait(queue_len=queue_len, hour=hour, **kw)


# ============================================================
# 7. 异常检测 / 跨区域推荐（Phase 1.8 未启用）
# ============================================================
def detect_anomaly(duration_min: float,
                   water_usage_l: Optional[float],
                   hour: int,
                   history_durations_min: Optional[list] = None,
                   allow_model: Optional[bool] = None) -> Dict[str, Any]:
    """异常检测适配入口。

    Phase 1.8 明确**未启用**异常检测模型（anomaly_detector 仅版本化保留源码，
    不作为运行期调用），当前只提供时长维度规则结果，并标记 degraded。
    当前系统亦无真实 water_usage 数据源。
    """
    if not _is_number(duration_min):
        raise AlgoInputError("duration_min 必须为数值")
    if not _is_finite(float(duration_min)):
        raise AlgoInputError("duration_min 为非有限数值（NaN/Inf），拒绝")
    if duration_min < 0:
        raise AlgoInputError(f"duration_min 不可为负：{duration_min}")
    if not isinstance(hour, int) or isinstance(hour, bool) or not (0 <= hour <= 23):
        raise AlgoInputError(f"hour 必须为 0-23 的整数，收到 {hour!r}")
    if water_usage_l is not None:
        if not _is_number(water_usage_l) or not _is_finite(float(water_usage_l)):
            raise AlgoInputError("water_usage_l 必须为有限数值或 None")

    missing = [] if water_usage_l is not None else ["water_usage_l"]
    is_anom = duration_min > 60
    out: Dict[str, Any] = {
        "enabled": ALGO_ENABLED,
        "algorithm": "anomaly_detector",
        "is_anomaly": bool(is_anom),
        "reason": (f"超长占用({duration_min:.0f}min > 60min)" if is_anom
                   else "正常(规则层)"),
        "score": 0.0,
        "missing_features": missing,
        "degraded": True,
        "source": "rule_only(phase1_8_not_enabled)",
        "error": "Phase 1.8 未启用异常检测模型（anomaly_detector 仅版本化保留）",
        "note": "异常检测模型未启用，本结果仅为时长维度规则，不代表模型判定",
    }
    return out


def recommend_area(current_area: str,
                   current_wait_min: float,
                   area_waits: Dict[str, float],
                   areas: Dict[str, Dict[str, Any]],
                   allow_model: Optional[bool] = None) -> Dict[str, Any]:
    """跨区域推荐适配入口。

    Phase 1.8 明确**未启用**跨区域推荐；仅做输入校验并返回未启用语义，
    避免以伪造数据充当真实推荐结果。
    """
    if not isinstance(current_area, str) or not current_area:
        raise AlgoInputError("current_area 必须为非空字符串")
    if not isinstance(area_waits, dict) or not area_waits:
        raise AlgoInputError("area_waits 必须为非空字典 {area_id: 等待分钟}")
    if not isinstance(areas, dict) or not areas:
        raise AlgoInputError("areas 必须为非空字典 {area_id: {walk_min, stalls}}")
    for k, v in area_waits.items():
        if not _is_number(v) or not _is_finite(float(v)):
            raise AlgoInputError(f"area_waits[{k!r}] 必须为有限数值")

    return {
        "enabled": ALGO_ENABLED,
        "algorithm": "recommender",
        "skipped": True,
        "reason": "Phase 1.8 未启用跨区域推荐（recommender 仅版本化保留）",
        "source": "not_enabled",
        "note": "不得以伪造多区域数据充当真实推荐结果",
    }


# ============================================================
# 8. 自检（python -m algo_service / python algo_service.py）
# ============================================================
if __name__ == "__main__":
    print(json.dumps({"status": get_status(),
                      "integrity": verify_model_integrity(),
                      "feature_mapping": feature_mapping()},
                     ensure_ascii=False, indent=2))
