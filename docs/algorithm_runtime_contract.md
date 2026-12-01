# 算法运行期接口契约与独立推理进程设计（Phase 1.8）

> 归属：算法集成 · 版本：Phase 1.8 · 日期：2026-12-01
> 冻结基线：算法来源 `d4f7e41` / 模型 `v1.2.0` / 原业务代码基线 `420160a` / 分支 `test/algorithm-integration`

本文档定义 Phase 1.8 交付的**运行期契约**：唯一适配入口、输入/输出契约、四层预测语义、
独立推理进程的 IPC 协议与生命周期、规则降级策略、模型版本管理与可观测性、安全与权限，
以及已知限制与 Phase 2 接入方案。

---

## 1. 架构总览

```
业务调用方（main.py，Phase 2 才接入）
        │  （Phase 1.8 暂不接入；main.py 未改动）
        ▼
algo_service.py                      ← 唯一运行期适配入口（主 .venv，无任何 ML 依赖）
        │  predict_wait(...) 返回 wait_minutes + 可观测性字段
        ▼
algo_runtime/client.py               ← 常驻子进程客户端（仅标准库）
        │  UTF-8 逐行 JSON-over-stdio（stdin/stdout）
        ▼
algo_runtime/inference_worker.py     ← 独立推理进程（.venv-algo，Python 3.12.15）
        │  joblib.load（先 SHA-256 校验后反序列化）
        ▼
algorithms/v1.2.0/wait_time_predictor.py + models/*.pkl（规则 / 统计 / LightGBM 三层）
```

要点：
- **主环境（主 `.venv`）不导入 LightGBM / scikit-learn / joblib**；ML 依赖只存在于 `.venv-algo`。
- 新版算法以**文件系统版本目录** `algorithms/v1.2.0/` 存在，仅由子进程加入 `sys.path` 后
  以顶层模块名导入，**不作为常规 Python 包名导入**。
- 旧版 `algorithms/`（基线 `384a360`）源码与模型**原位保留**，运行期不加载，仅用于回归对照与可恢复性验证。
- `algorithms/v1.2.0/contract/integration_contract.py` **仅作离线契约对照**，运行期不加载。

---

## 2. 运行期接口契约（`algo_service.py`）

### 2.1 入口签名

```
predict_wait(queue_len, hour,
             avg_duration_min=DEFAULT_AVG_DURATION_MIN,   # = 1130/60 = 18.8333
             free_stalls=0, temperature=None, is_weekend=False,
             is_fault_area=False, gender="F",
             allow_model=None, timeout=None) -> dict
```

- `allow_model` 默认取 `ALGO_ENABLED`（默认 `False`）。
- 返回：`wait_minutes`（分钟）+ 预测层 + 可观测性字段（见 §2.4）。
- 别名：`predict_wait_detail(...)`。
- 另提供 `detect_anomaly(...)`、`recommend_area(...)`（Phase 1.8 **未启用**，见 §6）。

### 2.2 输入特征契约（`FEATURE_CONTRACT`）

| 字段 | 类型 | 单位 | 范围 | 必填 | 来源 | 缺失处理 | 进入 ML |
|---|---|---|---|---|---|---|---|
| `queue_len` | number | 人 | [0, 10000] | 是 | Redis `llen(queue:female)` | reject | 是 |
| `free_stalls` | number | 个 | [0, 15] | 是 | Redis 中 `status==idle` 的隔间数 | 缺失→0（保守，C7 语义） | 是 |
| `hour` | int | 时 | [0, 23] | 是 | `datetime.now().hour` | reject | 是（派生 hour_seg / is_peak） |
| `gender` | str | - | {F, M} | 否 | 业务上下文（本项目女生版常量） | 默认 F | 是（派生 gender_F） |
| `is_weekend` | bool/0-1 | - | [0, 1] | 否 | `weekday()>=5` | 默认 0 | 是（weekend） |
| `temperature` | number/None | ℃ | - | 否 | 无数据源 | ignored（v1.2.0 起不参与） | 否 |
| `avg_duration` | number/None | 分钟 | >0 | 否 | `SIM_CONFIG`（仅原 MVP 规则层用） | ignored（v1.2.0 ML 不参与） | 否 |
| `is_fault_area` | bool/0-1 | - | [0, 1] | 否 | 无独立数据源 | ignored（v1.2.0 起不参与） | 否 |

> 新版 **ML 特征为 7 个**：`queue_len / free_stalls / load_per_stall / hour_seg / is_peak / weekend / gender_F`。
> `temperature / avg_duration / is_fault_area` 在 v1.2.0 **已从 ML 移除**，仅为兼容旧调用保留，传入即被忽略。

### 2.3 后端特征映射表（`BACKEND_FEATURE_MAPPING`）

| 算法特征 | 后端来源 | 变换 | provenance |
|---|---|---|---|
| `queue_len` | Redis `llen(queue:female)` | `int(direct)` | REAL |
| `free_stalls` | Redis `status==idle` 计数 | `int(direct)` | REAL |
| `hour` | `datetime.now().hour` | `int(direct)` | COMPUTED |
| `hour_seg` | 由 hour 派生 | `encode_hour(hour)`（模型内部） | DERIVED |
| `is_peak` | 由 hour 派生 | `21<=hour<23`（模型内部） | DERIVED |
| `load_per_stall` | 由 queue/free 派生 | `queue_len/(free_stalls+1)`（模型内部） | DERIVED |
| `weekend` | `weekday()>=5` | `int(bool)` | COMPUTED |
| `gender_F` | 女生版常量 | `const 1.0` | CONST |
| `temperature` / `avg_duration` / `is_fault_area` | 无 / 配置 / 无 | 不参与计算 | REMOVED_IN_V1.2.0 |

> **取号时刻的特征映射仍需在 Phase 2 真实调用链中验证**（本轮仅静态映射，未接入 main.py）。

### 2.4 输出契约（可观测性，Phase 1.8G）

| 字段 | 含义 |
|---|---|
| `wait_minutes` | 等待时间（分钟，float） |
| `algorithm_version` | 模型版本（`v1.2.0`） |
| `source_commit` | 算法来源提交（短哈希 `d4f7e41`） |
| `feature_schema_version` | 特征 schema（`v1.2.0.7f`） |
| `prediction_layer` | 四层之一：`mvp_rule` / `v12_rule` / `statistical` / `ml` |
| `prediction_status` | `ok` / `degraded` |
| `model_sha256` | 实际使用的模型 SHA-256 |
| `inference_latency_ms` | 子进程内模型推理耗时 |
| `ipc_latency_ms` | 端到端 IPC 往返耗时 |
| `fallback_reason` | 降级原因（`process_unavailable` / `inference_timeout` / `inference_error` / `runtime_import_error`） |
| `capped` / `cap_min` | 是否触及 60 分钟封顶 / 封顶值 |
| `all_stalls_busy` | `free_stalls<=0` |
| `degraded` | 是否发生降级 |
| `error` | 降级/故障时的错误摘要 |

> **不输出截断前数值**（`uncapped_wait_minutes`）：模型内部已上界截断，截断前数值未经可靠保留，
> 因此**不伪造**（Phase 1.8E 第 8 条）。

### 2.5 错误语义（三类互不混淆）

| 类别 | 触发 | 处理 |
|---|---|---|
| **输入非法** | NaN/±Inf/负数/越界/非法类型/None（必填）/非法组合 | 抛 `AlgoInputError`（**不降级、不伪装为正常预测**） |
| **模型运行故障** | 子进程不可用/超时/推理异常/协议错误 | 降级 `v12_rule`，`degraded=True`，记录 `fallback_reason` |
| **算法关闭** | `ALGO_ENABLED=False`（默认） | 走原 MVP 规则，`prediction_layer=mvp_rule`，行为与 Phase 1 完全一致 |

---

## 3. IPC 协议（`algo_runtime/protocol.py`，PROTOCOL_VERSION = `1.0`）

### 3.1 传输

- UTF-8 编码、**逐行 JSON**（LF 分隔），单行上限 `MAX_LINE_BYTES = 65536`。
- **stdout 仅承载结构化协议响应**；所有日志/诊断输出到 **stderr**；每条响应写后立即 flush。
- 客户端**持续消费 stderr**，避免管道写满导致子进程阻塞。

### 3.2 请求 / 响应结构

请求：
```json
{"protocol_version": "1.0", "request_id": "req-000001", "action": "predict_wait", "payload": {...}}
```
响应：
```json
{"protocol_version": "1.0", "request_id": "req-000001", "status": "ok", "result": {...}, "error": null}
```

- `request_id` 由客户端自增生成；**响应必须与请求 `request_id` 严格配对**，禁止错配。
- 支持 action：`health` / `model_info` / `predict_wait` / `shutdown`。
- `status`：`ok` / `error`；`error` 为结构体 `{"type","message","detail"}`。
- 错误类型：`invalid_input` / `model_not_loaded` / `inference_failed` / `protocol_error`。
- **非有限数值不允许进入协议**：编码时 `json.dumps(allow_nan=False)` 直接拒绝（抛 `ValueError`）。

### 3.3 客户端错误映射

| worker 返回 | 客户端异常（均为 `AlgoRuntimeError` 子类） |
|---|---|
| `invalid_input` | `AlgoInvalidInputError` |
| `model_not_loaded` | `AlgoUnavailableError` |
| `inference_failed` / `protocol_error` | `AlgoInferenceError` |
| 子进程退出 / 启动失败 / 重启超限 | `AlgoUnavailableError` |
| 排队超时 / 响应超时 | `AlgoTimeoutError` |

---

## 4. 进程生命周期设计（`algo_runtime/client.py`）

| 能力 | 实现 |
|---|---|
| 延迟 / 显式启动 | 首次 `predict_wait`/`ensure_started()` 惰性启动 |
| 启动超时 | `startup_timeout_s`（默认 30s，含模型加载 + 健康自检） |
| 模型完整性检查 | 子进程内**先 SHA-256 校验后反序列化**（`require_integrity=True`） |
| 模型一次性加载 | 常驻进程只加载一次，重复请求复用 |
| 健康检查 | 启动后 `health` 自检，要求 `model_loaded=True` |
| 推理超时 | `request_timeout_s`（默认 5s） |
| 子进程退出检测 | 读取线程 EOF → `_dead`，等待方立刻感知 |
| 有限重启 + 退避 | `max_restarts`（默认 3）+ 指数退避 `min(base*2^n, backoff_max)`；超限抛 `AlgoUnavailableError` |
| 正常关闭 | 先 `shutdown` 再强制回收；幂等 |
| 异常退出资源回收 | `terminate`→`kill`，关闭三个管道，join 读取线程，`atexit` 兜底 |

**迟到响应处理**：读取线程按 `request_id` 存入有界缓冲（上限 256，超限丢弃最旧）；
超时请求抛 `AlgoTimeoutError`，其迟到响应按 ID 落入缓冲且**不会被后续请求取用**（严格配对），
从而不污染后续请求；必要时终止并重建子进程。

**并发语义**（单机 MVP 优先正确性）：
- 写侧**串行**（`_write_lock`），保证多调用方不会无序交错读写同一组管道；
- 读侧单线程按 `request_id` 分发；
- **有界在途并发**：`max_inflight`（默认 4），信号量获取等待上限 `queue_timeout_s`；
- 两级超时：`queue_timeout_s`（排队名额）与 `request_timeout_s`（请求响应）语义明确区分；
- 为 Phase 2 的 FastAPI 异步接入预留线程池方案（客户端为线程安全阻塞式，可由 `run_in_executor` 包装），
  **本阶段不修改 `main.py`**。

**安全与权限**：
- 子进程环境变量**最小化**（仅 `PATH/HOME/LANG/LC_*/TMPDIR` + `PYTHON*`），
  **不传递任何项目密钥 / JWT / 用户身份 / Redis 凭据**；
- 显式工作目录（`algo_dir`）；**不开放任何网络监听端口**；
- 模型来源与 SHA-256 校验通过后才允许反序列化；
- 独立进程**不等于安全沙箱**（已在报告中标注为已知限制）。

---

## 5. 规则降级策略与四层预测语义（Phase 1.8E）

| prediction_layer | 触发条件 | 数值来源 | 依赖 ML 库 |
|---|---|---|---|
| `mvp_rule` | 算法关闭（`ALGO_ENABLED=False`，默认） | 原 MVP 公式（镜像 `main.py /predict`） | 否 |
| `v12_rule` | 模型运行故障（不可用/超时/异常） | `v12_rule_fallback_wait`（纯 Python 复刻 v1.2.0 规则） | **否** |
| `statistical` | 独立推理进程内统计校正层被选中 | v1.2.0 统计层 | 是（子进程） |
| `ml` | 独立推理进程内 LightGBM 层被选中 | v1.2.0 LightGBM 层 | 是（子进程） |

- 原 MVP 公式：**精确镜像 `main.py /predict`**——按整数秒计算 `free==0 ? queue*avg_sec : int(queue/free*avg_sec)`，再 `round(sec/60, 1)`；`avg_sec = 1130`（即 `18.8333 min`）。
- v1.2.0 规则回退公式：`q_eff = max(q-f, 0)`；`wait = (f>0 ? 0 : avg/(N+1)) + q_eff/N*avg`，
  `N=15`、`avg=20.69`、封顶 `60`。（`q=50, f=0 → 60.0`，不发散）
- **降级不依赖 LightGBM / sklearn / joblib**：`v12_rule_fallback_wait` 为纯 Python 实现。
- 60 分钟封顶：`capped` 标记；截断前值不伪造。
- **所有隔间不可用（`free_stalls=0`）**：与「全部占用」**同义，无独立拒绝/降级语义**；适配层置 `all_stalls_busy=True`。
  - `ml` 层返回近零底噪（`q=0→0.9`、`q=20→10.5`）；`v12_rule` 返回 `avg/(N+1)+q/N*avg`（`q=20→28.9`）；`mvp_rule` 返回 `q*avg`（显著偏大）。
  - 该状态**无法区分「全部故障」与「全部占用」**，属**已知限制**（见 §8），不作为精确预测。

---

## 6. 异常检测与跨区域推荐（Phase 1.8 未启用）

- `detect_anomaly(...)`：Phase 1.8 **未启用**异常检测模型；仅返回时长维度规则结果，
  恒 `degraded=True`、`source="rule_only(phase1_8_not_enabled)"`，并标注不代表模型判定。
- `recommend_area(...)`：Phase 1.8 **未启用**跨区域推荐；仅做输入校验并返回
  `skipped=True`、`source="not_enabled"`，**不得以伪造多区域数据充当真实推荐结果**。

---

## 7. 模型版本管理与可观测性（Phase 1.8G）

- 版本三元组：`algorithm_version=v1.2.0` / `source_commit=d4f7e41` / `feature_schema_version=v1.2.0.7f`。
- 模型来源证据：`algorithms/v1.2.0/SOURCE.json` 记录每个文件与模型的 SHA-256
  （`wait=dc933389…bcf87d`、`anomaly=172ea85b…0b242`）。
- 运行期每次预测返回 `model_sha256`，可与 `SOURCE.json` 对照，确保“所见即所验”。
- 重算 SHA-256 校验先于任何反序列化（适配层与子进程双侧）。

---

## 8. 已知限制与 Phase 2 接入方案

已知限制：
1. 独立子进程**不是安全沙箱**，仅通过最小化环境变量与显式工作目录降低暴露面。
2. 取号时刻的特征映射（`queue_len`/`free_stalls`/`hour` 的取值时机）**尚未在真实业务调用链验证**。
3. 异常检测与跨区域推荐**未启用**（缺真实用水量 / 多区域数据源）。
4. 单机 MVP：并发上限 `max_inflight=4`，未做多进程/分布式扩展。
5. 统计层与 ML 层的实时选层逻辑位于子进程内，适配层仅透传结果。

Phase 2 接入建议：
- 在 `main.py` 的等待时间计算点改调 `algo_service.predict_wait(...)`，并用 `run_in_executor`
  包装阻塞式客户端，适配 FastAPI 异步；
- 在真实取号/查询链路中核对特征映射，并接入 `prediction_layer`/`degraded` 到接口响应与日志；
- 需要时再开启异常检测（引入真实用水量数据源）与跨区域推荐（引入区域配置 + Redis 多区域状态）。
