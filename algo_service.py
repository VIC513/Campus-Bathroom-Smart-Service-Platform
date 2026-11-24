# -*- coding: utf-8 -*-
"""
算法适配层（Algo Adapter Layer）— Phase 1 基础实现
成员：算法集成

职责：
  1. 集中管理 pickle 模块路径兼容（algorithms/ 必须在 sys.path 中，保证反序列化时
     可导入原始顶层模块名 wait_time_predictor / anomaly_detector）。
  2. 懒加载 + 线程安全缓存两个模型（避免并发重复加载）。
  3. 特征输入校验、单位转换（秒 <-> 分钟）。
  4. 模型推理与算法来源标识。
  5. 加载失败 / 推理失败时的可控降级（回退到规则实现，不抛 5xx）。
  6. ALGO_ENABLED 主开关，默认关闭。

重要约束：
  - 本模块**不修改** main.py / simulator.py / Redis / 前端 / 排队业务；Phase 1 不接入
    正式业务接口。
  - temperature / avg_duration / is_fault_area 的默认值与代理值均显式标注来源
    （见 FEATURE_PROVENANCE），未经算法组确认前不得用于正式业务预测。
  - 不做宽泛异常捕获：仅捕获明确的模型/依赖类异常，输入校验错误直接抛出。
"""

from __future__ import annotations

import hashlib
import logging
import os
import sys
import threading
from typing import Any, Dict, Optional

logger = logging.getLogger("algo_service")

# ============================================================
# 0. 开关与路径（集中管理）
# ============================================================
def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")

# 主开关：默认关闭。关闭时一律走规则降级，不加载/不使用任何模型。
ALGO_ENABLED: bool = _env_flag("ALGO_ENABLED", False)

_ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
_ALGO_DIR = os.path.join(_ROOT_DIR, "algorithms")          # 算法源码目录（顶层模块名）
_MODELS_DIR = os.path.join(_ALGO_DIR, "models")            # 模型目录
WAIT_MODEL_PATH = os.path.join(_MODELS_DIR, "wait_time_model.pkl")
ANOMALY_MODEL_PATH = os.path.join(_MODELS_DIR, "anomaly_model.pkl")

# 算法来源标识（来自 origin/algorithm @ 384a360）
ALGO_SOURCE = {
    "repo": "origin/algorithm",
    "commit": "384a360d781ac9336e4f1aa36f848adcafcfcf7a",
    "modules": ["wait_time_predictor.py", "anomaly_detector.py", "recommender.py"],
    "models": {
        "wait_time_model.pkl": "3d4cacd54ab7968691224650707070f1090ce1b4dcb8405261630078e179dec9",
        "anomaly_model.pkl": "cc4a7b67dadd14dbb3b40d441456d4b64cdc80dcbefcf2045763ec555b81e95a",
    },
}

# 特征来源标记：区分「真实数据 / 计算得出 / 默认配置值 / 代理值(近似) / 常量」
FEATURE_PROVENANCE: Dict[str, str] = {
    "queue_len": "REAL: redis llen(queue:female)",
    "free_stalls": "REAL: redis 中 status==idle 的隔间数",
    "load_per_stall": "DERIVED: queue_len/(free_stalls+1)",
    "hour_seg": "COMPUTED: encode_hour(datetime.now().hour)",
    "is_peak": "COMPUTED: 21<=hour<23",
    "weekend": "COMPUTED: datetime.now().weekday()>=5",
    "gender_F": "CONST: 1.0（本项目女生版）",
    "temperature": "PROXY_DEFAULT: 20.0℃（当前无数据源；与 build_features 兜底一致）",
    "avg_duration": "PROXY_DEFAULT: SIM_CONFIG.avg_duration_seconds/60=18.83min"
                    "（训练原始语义为同性别滚动100条 shift(1) 均值，语义不一致，待确认）",
    "is_fault_area": "APPROX: count_by_status('fault')>0"
                     "（训练原始语义为该条会话自身 is_fault，语义有差异，待确认）",
}

DEFAULT_TEMPERATURE_C: float = 20.0
# SIM_CONFIG["avg_duration_seconds"] = 1130（问卷加权平均）-> 分钟
DEFAULT_AVG_DURATION_MIN: float = 1130 / 60.0


class AlgoInputError(ValueError):
    """输入校验失败（业务错误，不降级、不掩盖）。"""


# ============================================================
# 1. pickle 模块路径兼容（集中管理）
# ============================================================
_path_lock = threading.Lock()


def ensure_algo_on_sys_path() -> None:
    """保证 algorithms/ 在 sys.path 首位，使 pickle 顶层模块名可导入。幂等、线程安全。"""
    with _path_lock:
        if _ALGO_DIR not in sys.path:
            sys.path.insert(0, _ALGO_DIR)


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
    """校验模型文件 SHA-256 是否与记录的来源一致（只读，不加载模型）。"""
    expected = ALGO_SOURCE["models"]
    out: Dict[str, Dict[str, Any]] = {}
    for name, path in (("wait_time_model.pkl", WAIT_MODEL_PATH),
                       ("anomaly_model.pkl", ANOMALY_MODEL_PATH)):
        actual = sha256_file(path)
        out[name] = {
            "path": path,
            "exists": actual is not None,
            "sha256": actual,
            "expected": expected.get(name),
            "match": actual == expected.get(name),
        }
    return out


# ============================================================
# 2. 模型懒加载 + 缓存（线程安全，避免并发重复加载）
# ============================================================
_model_lock = threading.Lock()
_models: Dict[str, Any] = {}
_load_state: Dict[str, Any] = {
    "attempted": False,
    "attempts": 0,
    "error": None,
    # 两个模型独立状态：任一失败不影响另一个
    "per_model": {
        "wait": {"loaded": False, "error": None},
        "anomaly": {"loaded": False, "error": None},
    },
}


def _classify_load_error(model_name: str, e: BaseException) -> str:
    """按异常类型归类加载失败原因（不使用宽泛异常）。"""
    if isinstance(e, (ImportError, ModuleNotFoundError)):
        return f"{model_name}依赖缺失: {type(e).__name__}: {e}"
    if isinstance(e, OSError):
        return f"{model_name}文件/动态库错误: {type(e).__name__}: {e}"
    return f"{model_name}反序列化错误: {type(e).__name__}: {e}"


def _do_load() -> None:
    """实际加载逻辑；仅在持锁时调用。

    加载门禁顺序（重要）：
      1. 先执行**运行期完整性校验**（SHA-256，纯文件读取，不做任何反序列化）；
      2. 校验通过后才允许 joblib / WaitTimePredictor.load 反序列化；
      3. 两个模型**互相独立**加载与失败，异常检测模型失败不影响等待时间预测。
    """
    ensure_algo_on_sys_path()
    integrity = verify_model_integrity()
    errors: list = []

    # ---------- 等待时间模型（独立） ----------
    info = integrity["wait_time_model.pkl"]
    _models.pop("wait", None)
    _load_state["per_model"]["wait"] = {"loaded": False, "error": None}
    if not info["exists"]:
        msg = "wait_time_model.pkl 文件缺失（完整性校验未通过）"
        errors.append(msg)
        _load_state["per_model"]["wait"]["error"] = msg
    elif not info["match"]:
        msg = (f"wait_time_model.pkl 完整性校验失败: sha256={info['sha256']} "
               f"!= 期望 {info['expected']}")
        errors.append(msg)
        _load_state["per_model"]["wait"]["error"] = msg
    else:
        try:
            import wait_time_predictor as W
            wait = W.WaitTimePredictor()
            wait.load(WAIT_MODEL_PATH)
            _models["wait"] = wait
            _load_state["per_model"]["wait"] = {"loaded": True, "error": None}
        except (ImportError, ModuleNotFoundError, OSError,
                RuntimeError, ValueError, KeyError) as e:
            msg = _classify_load_error("等待时间模型", e)
            errors.append(msg)
            _load_state["per_model"]["wait"] = {"loaded": False, "error": msg}
            logger.warning("等待时间模型加载失败：%s", msg)

    # ---------- 异常检测模型（独立） ----------
    info = integrity["anomaly_model.pkl"]
    _models.pop("anomaly", None)
    _load_state["per_model"]["anomaly"] = {"loaded": False, "error": None}
    if not info["exists"]:
        msg = "anomaly_model.pkl 文件缺失（完整性校验未通过）"
        errors.append(msg)
        _load_state["per_model"]["anomaly"]["error"] = msg
    elif not info["match"]:
        msg = (f"anomaly_model.pkl 完整性校验失败: sha256={info['sha256']} "
               f"!= 期望 {info['expected']}")
        errors.append(msg)
        _load_state["per_model"]["anomaly"]["error"] = msg
    else:
        try:
            import joblib  # noqa: F401
            _models["anomaly"] = joblib.load(ANOMALY_MODEL_PATH)
            _load_state["per_model"]["anomaly"] = {"loaded": True, "error": None}
        except (ImportError, ModuleNotFoundError, OSError,
                RuntimeError, ValueError, KeyError) as e:
            msg = _classify_load_error("异常检测模型", e)
            errors.append(msg)
            _load_state["per_model"]["anomaly"] = {"loaded": False, "error": msg}
            logger.warning("异常检测模型加载失败：%s", msg)

    _load_state["error"] = "; ".join(errors) if errors else None
    if _models:
        logger.info("算法模型加载完成：loaded=%s", sorted(_models.keys()))


def _ensure_models_loaded() -> None:
    """双重检查锁定：并发下只加载一次。"""
    if _load_state["attempted"]:
        return
    with _model_lock:
        if _load_state["attempted"]:
            return
        _load_state["attempts"] += 1
        _do_load()
        _load_state["attempted"] = True


def load_models() -> bool:
    """显式触发加载，返回是否有任一模型可用。"""
    _ensure_models_loaded()
    return bool(_models)


def reload_models() -> bool:
    """显式重试：清空缓存并重新执行「完整性校验 -> 反序列化」。

    采用「显式重试」而非自动无限重试，避免依赖/文件长期缺失时产生失败风暴；
    典型场景：修正环境变量、修复 libomp、重新部署模型文件后调用一次。
    """
    with _model_lock:
        _models.clear()
        _load_state["attempted"] = False
        _load_state["attempts"] += 1
        _do_load()
        _load_state["attempted"] = True
    return bool(_models)


def get_status() -> Dict[str, Any]:
    """当前适配层状态（不触发模型加载；返回加载尝试次数与两模型独立状态）。"""
    return {
        "enabled": ALGO_ENABLED,
        "algo_dir": _ALGO_DIR,
        "models_dir": _MODELS_DIR,
        "loaded": bool(_models),
        "loaded_models": sorted(_models.keys()),
        "load_attempted": _load_state["attempted"],
        "load_attempts": _load_state["attempts"],
        "load_error": _load_state["error"],
        "per_model": _load_state["per_model"],
        "source": ALGO_SOURCE,
    }


# ============================================================
# 3. 输入校验与单位转换
# ============================================================
def seconds_to_minutes(seconds: float) -> float:
    """秒 -> 分钟（四舍五入到 4 位）；负数抛 AlgoInputError。"""
    if seconds is None or (isinstance(seconds, bool)) or not isinstance(seconds, (int, float)):
        raise AlgoInputError(f"seconds 必须为数值，收到 {type(seconds).__name__}")
    if seconds < 0:
        raise AlgoInputError(f"seconds 不可为负：{seconds}")
    return round(float(seconds) / 60.0, 4)


def _validate_wait_inputs(queue_len, hour, temperature, avg_duration_min,
                          free_stalls) -> None:
    if not isinstance(queue_len, (int, float)) or isinstance(queue_len, bool):
        raise AlgoInputError("queue_len 必须为数值")
    if not isinstance(free_stalls, (int, float)) or isinstance(free_stalls, bool):
        raise AlgoInputError("free_stalls 必须为数值")
    if not isinstance(hour, int) or isinstance(hour, bool):
        raise AlgoInputError("hour 必须为 0-23 的整数")
    if not (0 <= hour <= 23):
        raise AlgoInputError(f"hour 超出范围：{hour}")
    if queue_len < 0:
        raise AlgoInputError(f"queue_len 不可为负：{queue_len}")
    if free_stalls < 0:
        raise AlgoInputError(f"free_stalls 不可为负：{free_stalls}")
    if temperature is not None and not isinstance(temperature, (int, float)):
        raise AlgoInputError("temperature 必须为数值或 None")
    if not isinstance(avg_duration_min, (int, float)) or isinstance(avg_duration_min, bool):
        raise AlgoInputError("avg_duration_min 必须为数值")
    if avg_duration_min <= 0:
        raise AlgoInputError(f"avg_duration_min 必须为正：{avg_duration_min}")


# ============================================================
# 4. 规则降级实现（镜像现有 /predict 规则，仅用于降级）
# ============================================================
def _rule_wait_minutes(queue_len: float, free_stalls: float,
                       avg_duration_min: float) -> float:
    if free_stalls <= 0:
        wait = queue_len * avg_duration_min
    else:
        wait = queue_len / free_stalls * avg_duration_min
    return max(0.0, round(float(wait), 2))


def _selected_layer(predictor) -> str:
    """依据 training_meta 复现 WaitTimePredictor.predict 的选层逻辑。"""
    meta = getattr(predictor, "training_meta", {}) or {}
    if (getattr(predictor, "use_ml", False)
            and meta.get("mae_ml") is not None
            and meta.get("mae_stat") is not None
            and meta["mae_ml"] <= meta["mae_stat"]):
        return "ml"
    return "statistical"


# ============================================================
# 5. 对外推理入口（默认走降级；ALGO_ENABLED=true 才用模型）
# ============================================================
def predict_wait(queue_len: float,
                 hour: int,
                 avg_duration_min: float = DEFAULT_AVG_DURATION_MIN,
                 free_stalls: float = 0,
                 temperature: Optional[float] = None,
                 is_weekend: bool = False,
                 is_fault_area: bool = False,
                 allow_model: Optional[bool] = None) -> Dict[str, Any]:
    """
    等待时间预测适配入口。返回分钟数 + 来源标识 + 降级状态。
    - allow_model 默认取 ALGO_ENABLED；为 False 时直接走规则降级。
    - 输入非法 -> 抛 AlgoInputError（不降级、不掩盖）。
    - 模型加载/推理失败 -> 返回降级结果（degraded=True, error=...）。
    """
    _validate_wait_inputs(queue_len, hour, temperature, avg_duration_min, free_stalls)
    use_model = ALGO_ENABLED if allow_model is None else bool(allow_model)

    temp_used = DEFAULT_TEMPERATURE_C if temperature is None else float(temperature)
    features = {
        "queue_len": float(queue_len),
        "free_stalls": float(free_stalls),
        "hour": int(hour),
        "temperature": temp_used,
        "avg_duration": float(avg_duration_min),
        "is_weekend": int(bool(is_weekend)),
        "is_fault_area": int(bool(is_fault_area)),
        "gender": "F",
    }
    result: Dict[str, Any] = {
        "enabled": ALGO_ENABLED,
        "algorithm": "wait_time_predictor",
        "features_used": features,
        "provenance": dict(FEATURE_PROVENANCE),
        "degraded": False,
        "error": None,
    }

    if not use_model:
        result.update(
            wait_minutes=_rule_wait_minutes(queue_len, free_stalls, avg_duration_min),
            source="rule_fallback(disabled)",
            layer="rule",
        )
        return result

    _ensure_models_loaded()
    predictor = _models.get("wait")
    if predictor is None:
        result.update(
            wait_minutes=_rule_wait_minutes(queue_len, free_stalls, avg_duration_min),
            source="rule_fallback(load_failed)",
            layer="rule",
            degraded=True,
            error=_load_state["per_model"]["wait"]["error"],
        )
        return result

    try:
        wait_min = predictor.predict(
            queue_len=float(queue_len), hour=int(hour), temperature=temp_used,
            avg_duration=float(avg_duration_min), free_stalls=float(free_stalls),
            gender="F", is_weekend=bool(is_weekend), is_fault_area=bool(is_fault_area),
        )
        result.update(
            wait_minutes=float(wait_min),
            source="model",
            layer=_selected_layer(predictor),
            model_sha256=ALGO_SOURCE["models"]["wait_time_model.pkl"],
            training_meta=dict(getattr(predictor, "training_meta", {}) or {}),
        )
        return result
    except (ValueError, KeyError, RuntimeError, TypeError) as e:
        # 推理失败 -> 可控降级（显式记录，不掩盖）
        logger.warning("等待时间推理失败，降级到规则：%s: %s", type(e).__name__, e)
        result.update(
            wait_minutes=_rule_wait_minutes(queue_len, free_stalls, avg_duration_min),
            source="rule_fallback(infer_error)",
            layer="rule",
            degraded=True,
            error=f"{type(e).__name__}: {e}",
        )
        return result


def detect_anomaly(duration_min: float,
                   water_usage_l: Optional[float],
                   hour: int,
                   history_durations_min: Optional[list] = None,
                   allow_model: Optional[bool] = None) -> Dict[str, Any]:
    """
    异常检测适配入口。
    注意：当前系统**没有真实 water_usage 数据源**；water_usage_l 为 None 时不做
    用水量相关判定（避免误报“阀门故障”），并在结果中标记 missing_features。
    """
    if not isinstance(duration_min, (int, float)) or isinstance(duration_min, bool):
        raise AlgoInputError("duration_min 必须为数值")
    if duration_min < 0:
        raise AlgoInputError(f"duration_min 不可为负：{duration_min}")
    if not isinstance(hour, int) or not (0 <= hour <= 23):
        raise AlgoInputError(f"hour 必须为 0-23 的整数，收到 {hour!r}")
    if water_usage_l is not None and (not isinstance(water_usage_l, (int, float))
                                      or isinstance(water_usage_l, bool)):
        raise AlgoInputError("water_usage_l 必须为数值或 None")

    use_model = ALGO_ENABLED if allow_model is None else bool(allow_model)
    missing = [] if water_usage_l is not None else ["water_usage_l"]

    def _rule_only() -> Dict[str, Any]:
        # 仅时长维度规则（用水量缺失时不判用水异常）
        is_anom = duration_min > 60
        return {
            "enabled": ALGO_ENABLED,
            "algorithm": "anomaly_detector",
            "is_anomaly": bool(is_anom),
            "reason": f"超长占用({duration_min:.0f}min > 60min)" if is_anom else "正常(规则层)",
            "score": 0.0,
            "missing_features": missing,
            "degraded": False,
            "source": "rule_only",
        }

    # 用水量缺失时：只走时长规则，不调用模型（模型依赖 water_usage 维度）
    if water_usage_l is None or not use_model:
        out = _rule_only()
        if water_usage_l is None:
            out["degraded"] = True
            out["error"] = "缺少真实 water_usage_l，已降级为仅时长规则"
        return out

    _ensure_models_loaded()
    detector = _models.get("anomaly")
    if detector is None:
        out = _rule_only()
        out.update(source="rule_only(load_failed)", degraded=True,
                   error=_load_state["per_model"]["anomaly"]["error"])
        return out
    try:
        r = detector.detect(duration_min=float(duration_min),
                            water_usage_l=float(water_usage_l),
                            hour=int(hour),
                            history_durations=history_durations_min)
        r.update(enabled=ALGO_ENABLED, algorithm="anomaly_detector",
                 missing_features=missing, degraded=False, source="model")
        return r
    except (ValueError, KeyError, RuntimeError, TypeError) as e:
        logger.warning("异常检测推理失败，降级：%s: %s", type(e).__name__, e)
        out = _rule_only()
        out.update(source="rule_only(infer_error)", degraded=True, error=f"{type(e).__name__}: {e}")
        return out


def recommend_area(current_area: str,
                   current_wait_min: float,
                   area_waits: Dict[str, float],
                   areas: Dict[str, Dict[str, Any]],
                   allow_model: Optional[bool] = None) -> Dict[str, Any]:
    """
    跨区域推荐适配入口（纯计算，无模型）。
    注意：当前系统**无真实多区域数据**，调用方不得以伪造数据充当真实推荐结果。
    """
    if not isinstance(current_area, str) or not current_area:
        raise AlgoInputError("current_area 必须为非空字符串")
    if not isinstance(area_waits, dict) or not area_waits:
        raise AlgoInputError("area_waits 必须为非空字典 {area_id: 等待分钟}")
    if not isinstance(areas, dict) or not areas:
        raise AlgoInputError("areas 必须为非空字典 {area_id: {walk_min, stalls}}")
    for k, v in area_waits.items():
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            raise AlgoInputError(f"area_waits[{k!r}] 必须为数值")

    use_model = ALGO_ENABLED if allow_model is None else bool(allow_model)
    if not use_model:
        return {"enabled": ALGO_ENABLED, "algorithm": "recommender",
                "skipped": True, "reason": "ALGO_ENABLED=false，推荐器未启用",
                "source": "disabled"}

    ensure_algo_on_sys_path()
    try:
        import recommender as REC
    except (ImportError, ModuleNotFoundError) as e:
        return {"enabled": ALGO_ENABLED, "algorithm": "recommender",
                "skipped": True, "reason": f"导入失败: {e}", "source": "import_failed"}
    try:
        rec = REC.CrossAreaRecommender(areas)
        out = rec.recommend(current_area, float(current_wait_min), dict(area_waits))
        out.update(enabled=ALGO_ENABLED, algorithm="recommender", source="model")
        return out
    except (ValueError, KeyError, TypeError) as e:
        logger.warning("推荐器推理失败：%s: %s", type(e).__name__, e)
        return {"enabled": ALGO_ENABLED, "algorithm": "recommender",
                "skipped": True, "reason": f"{type(e).__name__}: {e}", "source": "error"}


# ============================================================
# 6. 自检（python -m algo_service 或 python algo_service.py）
# ============================================================
if __name__ == "__main__":
    import json
    print(json.dumps({"status": get_status(),
                      "integrity": verify_model_integrity()},
                     ensure_ascii=False, indent=2))
