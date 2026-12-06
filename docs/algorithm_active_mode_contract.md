# Active 模式对外契约（等待时间预测）

> 归属：算法集成 · 阶段：Phase 3 · 日期：2026-12-06
> 冻结基线：分支 `test/algorithm-integration` · 检查点 `2fbd076` · 标签 `final-delivery-shadow-verified-20261206`
> algorithm source `d4f7e41` · 模型 `v1.2.0`
> 适用实现：`algo_shadow.py`（用户可见预测统一入口 `predict_user_visible`）、`main.py`（HTTP 层）
> 说明：本契约仅描述**运行期对外行为**，不改变已冻结的 IPC 协议与独立推理环境（见 `docs/algorithm_runtime_contract.md`）。

---

## 1. 运行模式与配置优先级

| 模式 | 含义 | 是否启动推理 worker | 用户可见等待时间来源 | 是否写预测日志 |
|---|---|---|---|---|
| `off` | 算法关闭（默认） | 否 | 原 MVP 规则（`mvp_rule`） | 否 |
| `shadow` | 影子对照 | 是 | 原 MVP 规则（`mvp_rule`，对用户不变） | 是（后台对照，可有界丢弃） |
| `active` | 正式接入 | 是 | ML（正常）/ v12_rule（故障降级）/ `unavailable`（全部不可服务） | 是 |

**配置优先级（`resolve_mode()`）**：

1. 若显式设置 `ALGO_MODE` ∈ {`off`,`shadow`,`active`} → 采用该值（**最高优先级**）。
2. `ALGO_MODE` 未设置或非法 → 由既有 `ALGO_ENABLED` 向后兼容推导：`true → shadow`，`false → off`。
3. 两者都未设置 → **默认 `off`**。

> 安全约束：导入 `algo_shadow` 或启动主服务**不会**自动启用 active；只有明确配置 `ALGO_MODE=active` 才启正式模型预测。
> 非法 `ALGO_MODE` 值按未设置处理并记录 warning，回落 `ALGO_ENABLED` 推导。

**相关环境变量**：

| 变量 | 取值 | 说明 |
|---|---|---|
| `ALGO_MODE` | `off`/`shadow`/`active` | 运行模式（显式优先） |
| `ALGO_ENABLED` | `true`/`false` | 旧开关；仅当 `ALGO_MODE` 未设置时生效（`true→shadow`） |
| `ALGO_SHADOW_DATA_SOURCE` | `simulation`/`test`/`real` | 预测日志 `data_source` 标记，默认 `real` |
| `ALGO_PYTHON` | 解释器路径 | 独立推理进程解释器（`.venv-algo`），缺失时 active 降级 `process_unavailable` |
| `REDIS_HOST`/`REDIS_PORT`/`REDIS_DB` | — | Redis 连接（默认 `localhost:6379/0`） |

---

## 2. 统一用户可见预测调用链

所有产生/展示等待时间的 HTTP 位置均经由**唯一入口** `algo_shadow.predict_user_visible(...)`，
再经 `main.py::_predict_user_visible(...)` 收敛（`algo_shadow` 导入失败时回落 `_legacy_predict`，即原 MVP 口径）。

```
GET  /predict                 -> _predict_user_visible(trigger="predict",  record=True)
POST /queue   取号即分配分支   -> _predict_user_visible(trigger="queue_join", record=True, correlation_id=ticket_id)
POST /queue   进入排队分支     -> _predict_user_visible(trigger="queue_join", record=True, correlation_id=ticket_id)
GET  /queue/my_ticket 排队中   -> _predict_user_visible(trigger="ticket_poll", record=False)   # 只读，不写日志/不登记
```

**统一性保证**：

- **特征快照同源**：`build_snapshot(queue_len, free_stalls, hour, is_weekend, gender)`；`/queue` 在**分配/入队变更之前**采集 `snap_queue/snap_idle/snap_hour`，避免读到已变更状态。
- **时间单位一致**：对外统一 `wait_minutes`（分钟，1 位小数）；`wait_seconds = round(wait_minutes*60)`。
- **首次 vs 剩余等待区分**：
  - 首次等待（取号响应 `POST /queue`）：`snap_queue` = **此前已在队列的人数**（不含当前用户，避免重复计入）。
  - 剩余等待（`GET /queue/my_ticket`）：传入 `ahead = position - 1`（**不含当前用户**）。
- **不改 FIFO 与权限**：预测仅计算展示值，不写入/重排 `queue:female`，不改变 `reserved/occupied` 状态机与鉴权。
- **高频轮询不污染日志**：`ticket_poll` 以 `record=False` 调用，只算值不写日志、不登记标签。
- **WebSocket `/ws/stalls`**：仅推送隔间快照（`stalls_update`），**不含等待时间预测**，故不进入统一预测链。

---

## 3. HTTP 响应字段契约

### 3.1 `GET /predict`

| 字段 | 类型 | 说明 |
|---|---|---|
| `queue_length` | int | 当前排队人数 |
| `idle_stalls` | int | 当前空闲隔间数 |
| `avg_duration_used` | int | 原 MVP 平均时长（秒，`SIM_CONFIG`） |
| `wait_seconds` | int \| null | 预测等待秒数；不可服务为 `null` |
| `wait_minutes` | float \| null | 预测等待分钟（1 位小数）；不可服务为 `null` |
| `level` | string | `low`(<300s) / `medium`(<900s) / `high` / `unavailable` |
| `current_hour` | int | 服务器当前小时 |
| `service_state` | `"A"`\|`"B"`\|`"C"` \| null | 可服务状态（见 §4） |
| `unavailable` | bool | 仅 active + C 为 `true` |
| `prediction_layer` | string | 见 §5 |
| `prediction_status` | string | `ok` / `degraded` / `unavailable` |
| `fallback_reason` | string \| null | 降级/不可服务原因（见 §5） |
| `mode` | string | `off` / `shadow` / `active` |

### 3.2 `POST /queue`（取号响应，`QueueResponse`）

| 字段 | 类型 | 说明 |
|---|---|---|
| `ticket_id` | string | 票号（如 `F0001`） |
| `position` | int | 排队位置；立即分配为 `0` |
| `estimated_wait` | int | 等待秒数（兼容旧前端）；不可服务为 `0`（**不伪造有限等待**） |
| `stall_id` | string \| null | 立即分配的隔间；排队中为 `null` |
| `wait_minutes` | float \| null | 预测等待分钟（统一口径）；立即分配为 `0.0` |
| `service_state` | `"A"`\|`"B"`\|`"C"` \| null | 可服务状态 |
| `unavailable` | bool | 见 §4 |
| `prediction_layer` | string | 见 §5 |

### 3.3 `GET /queue/my_ticket`

| `status` | 附加字段 | 说明 |
|---|---|---|
| `no_ticket` | `message` | 无票 |
| `expired` | `message` | 超时作废 |
| `using` | `stall_id`, `message` | 使用中 |
| `calling` | `ticket_id`, `stall_id`, `message` | 已叫号（已分配隔间） |
| `queuing` | `ticket_id`, `position`, `wait_minutes`, `service_state`, `unavailable`, `prediction_layer`, `message` | 排队中（剩余等待，`record=False`） |

> 读接口容错：`queuing` 分支若预测抛异常，等待字段置 `null`（**不伪装为正常预测**），接口仍返回排队状态。

---

## 4. 可服务状态契约（A / B / C）

由真实隔间状态计数（`classify_service_state`）判定，**不得**把 `free_stalls=0` 简单等同于全部不可服务。

| 状态 | 判定条件 | `unavailable` | `wait_minutes` | 语义 |
|---|---|---|---|---|
| **A** | 存在 `idle` | `false` | 有限值（可为 0.0） | 有空闲且可服务隔间 |
| **B** | 无 `idle`，但存在 `occupied`/`reserved`/`cleaning` | `false` | 有限值 | 暂时全部占用，但存在未来可释放的可服务容量 |
| **C** | 仅 `fault`（无 idle/occupied/reserved/cleaning） | `true` | `null` | 全部隔间不可服务 |

隔间状态语义：

| 状态 | 含义 | 是否计入未来可服务容量 |
|---|---|---|
| `idle` | 空闲，立即可用 | 是（即时） |
| `reserved` | 已预约待核销 | 是（会释放） |
| `occupied` | 使用中 | 是（会释放） |
| `cleaning` | 清理中 | 是（会重新可用） |
| `fault` | 故障/维修 | 否 |

> **C 状态**：返回明确不可服务（`wait_minutes=null`、`level=unavailable`、`prediction_layer=unavailable`、`fallback_reason=all_stalls_unserviceable`），**不返回伪造有限等待时间**，且不破坏排队业务与状态转换。

---

## 5. 预测层 / 状态 / 降级原因枚举

| `prediction_layer` | 含义 |
|---|---|
| `mvp_rule` | 原 MVP 规则（off/shadow 用户可见值；active 引入前的口径） |
| `v12_rule` | v1.2.0 规则回退（active 运行故障或非法输出时的降级；不依赖 ML 库） |
| `statistical` | 统计校正层（独立推理进程内） |
| `ml` | LightGBM 层（独立推理进程内；active 正常值） |
| `unavailable` | 全部不可服务（仅 active + C） |

| `prediction_status` | 含义 |
|---|---|
| `ok` | 正常（`ml` 或 `mvp_rule`） |
| `degraded` | 运行故障降级到 `v12_rule` |
| `unavailable` | C 状态不可服务 |

| `fallback_reason` | 触发条件 |
|---|---|
| `None` | 正常 |
| `process_unavailable` | 推理进程未启动 / 解释器缺失 / 模型加载失败 |
| `inference_timeout` | 推理超时（超出请求时间预算） |
| `inference_error` | IPC 协议异常 / worker 崩溃期内调用失败 |
| `runtime_import_error` | 运行期导入算法依赖失败 |
| `invalid_model_output` | 模型输出非有限或非法（NaN/Inf/类型错误） |
| `all_stalls_unserviceable` | C 状态全部不可服务 |

> **非法输入**（越界/非数/非法枚举）一律抛 `algo_service.AlgoInputError`（**不降级、不伪装为正常预测**），与运行期故障严格区分：
> - 缺解释器 / 超时 / 崩溃 / 协议异常 / 非有限输出 → **合法请求照常返回**，降级 `v12_rule`。
> - 非法输入 → **拒绝**（调用方收到明确错误），不返回任何预测值。

---

## 6. 故障降级矩阵（active）

| 故障场景 | worker 状态 | 合法请求结果 | `prediction_layer` | `fallback_reason` | `prediction_status` |
|---|---|---|---|---|---|
| 正常 | 就绪 | ML 结果 | `ml` | `None` | `ok` |
| worker 未启动 / 解释器缺失 / 模型加载失败 | 不可用 | 规则回退 | `v12_rule` | `process_unavailable` | `degraded` |
| 推理超时（超时间预算） | 就绪但慢 | 规则回退 | `v12_rule` | `inference_timeout` | `degraded` |
| worker 崩溃（恢复期内） | 崩溃/重启中 | 规则回退或恢复后 ML | `v12_rule`/`ml` | `inference_error`/`None` | `degraded`/`ok` |
| IPC 协议异常 | 不可用 | 规则回退 | `v12_rule` | `inference_error` | `degraded` |
| 并发容量不足（队列满） | 就绪但繁忙 | 有界等待或规则回退 | `v12_rule` | `inference_timeout` | `degraded` |
| 非有限 / 非法模型输出 | 就绪 | 规则回退 | `v12_rule` | `invalid_model_output` | `degraded` |
| 全部隔间不可服务（C） | — | 明确不可服务 | `unavailable` | `all_stalls_unserviceable` | `unavailable` |
| 非法输入 | — | **拒绝**（`AlgoInputError`） | — | — | — |

**有界性与并发（依据运行期测试数据选定，不盲目扩大线程池）**：

| 参数 | 值 | 依据 |
|---|---|---|
| `max_inflight` | 4 | 正常容量下 60 并发 p50≈12ms、p95≈13ms；4 并发足以支撑，超容量时按有界等待/降级兜底 |
| `queue_timeout_s` | 5.0 | 超过即判 `inference_timeout` 降级，保证请求有界返回 |
| `request_timeout_s` | 5.0 | 单请求推理预算 |
| `max_restarts` | 3（指数退避） | worker 崩溃有限重启与自恢复 |

> active **绝不直接丢弃用户请求**：必须返回模型结果、规则降级结果或明确不可服务响应三者之一。
> shadow 允许有界丢弃后台对照任务（用户不可见），此差异为设计预期。

---

## 7. 前端消费约束

- 等待时间统一消费 `wait_minutes`（分钟），**禁止**再使用 `*1080` 等本地硬编码口径。
- 不可服务（`unavailable=true`）时显示明确提示（如「当前全部隔间不可服务」），等待位显示 `--`。
- active 降级（`prediction_status=degraded`）时页面正常展示规则结果，不空白、不报错；**写操作失败必须显式报错，不得静默回退 mock**。
- 模式切换（off/shadow/active）不影响页面功能可用性。
