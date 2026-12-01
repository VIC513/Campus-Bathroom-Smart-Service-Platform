# Phase 2A 基线影子模式联调报告（含 Phase 1.8 最终补充核查）

> 归属：算法集成 · 阶段：Phase 2A · 日期：2026-12-01
> 冻结基线：分支 `test/algorithm-integration` / 算法来源 `d4f7e41` / 模型 `v1.2.0` / 原业务代码基线 `420160a`
> Phase 1.8 固化：commit `a3ba0380b89a52a05d19ff6b913e36e1787f7384`，标签 `algo-v12-runtime-verified-20261201`
> 结论：**Phase 1.8 补充核查 6/6 通过；Phase 2A 门禁 S1–S8 全部 PASS；系统级验证 61/61 PASS。**

---

## 1. Phase 1.8 补充核查结果

> 本节按**原始门禁定义**重新归类（H1–H7 对应 Phase 1.8 计划书 1.8B–1.8H 七个子任务），
> **不使用重新定义或放宽后的门禁替代原始标准**；每项均以源码/数据为准复核。

| 编号 | 原始定义（对应子任务） | 复核要点 | 结论 | 证据 |
|---|---|---|---|---|
| **H1** | 1.8B 版本迁移与隔离 | 固定提交 `d4f7e41` 提取、SHA-256 一致、旧版原位可恢复、无同名模块冲突 | **PASS** | `algorithms/v1.2.0/` 与来源记录一致；`algorithms/`（基线 `384a360`）原位保留未被加载 |
| **H2** | 1.8C 运行期接口契约统一 | `algo_service` 为唯一入口；契约表 / 后端映射表齐备；旧参数不再作 ML 必要输入 | **PASS（附条件）** | 契约见 `docs/algorithm_runtime_contract.md` §2；**取号时刻特征映射已在本轮 Phase 2A 真实链路验证**（见本报告 §5） |
| **H3** | 1.8D 输入校验与数据契约 | 非法输入显式拒绝；无 NaN→0 / Inf→60 静默替换 | **PASS** | `algo_service.AlgoInputError`；C3 非法特征 → `prediction_status=rejected`（不伪装为正常预测） |
| **H4** | 1.8E 规则降级与预测语义 | 四层语义清晰；降级不依赖 ML 库；算法关闭行为与旧版一致；不伪造截断前值 | **PASS** | `mvp_rule/v12_rule/statistical/ml` 四层；`ALGO_ENABLED=False` 时 `prediction_layer=mvp_rule` |
| **H5** | 1.8F 独立推理进程与 IPC | 生命周期 / 协议 / 超时迟到 / 并发 / stdout-stderr 分离 / 无残留 | **PASS（独立进程非安全沙箱）** | IPC v1.0 逐行 JSON；120 并发 0 超时 0 协议错误；C1/C2/C5 覆盖故障与回收 |
| **H6** | 1.8G 模型版本与可观测性 | 版本三元组、SHA-256、耗时、降级原因 | **PASS** | 日志/响应含 `algorithm_version/source_commit/model_sha256/inference_latency_ms/ipc_latency_ms/fallback_reason` |
| **H7** | 1.8H 独立测试与回归 | 正常 / 异常 / 回归三组 + 额外测试；受保护文件零改动 | **PASS** | Phase 1.8 独立测试 104/104 PASS；受保护文件零改动 |

> **补充核查修正说明**：H2 原为「契约统一」判定，本轮经真实调用链验证后，其遗留条件（取号时刻特征映射）
> 已由 Phase 2A §5 / §7-B 的实测关闭，H2 判定升级为**已闭环**。

### 1.1 MVP 公式「188.33?」源码核验（对应补充核查第 2 项）

**以原始源码为准**：`main.py /predict` 采用**整数秒 + `int()` 截断 + `round(sec/60, 1)`** 口径；
`algo_service._mvp_rule_wait_minutes` 为**精确镜像**（非复用近似值）。

| 输入 (q, f) | 原 MVP `/predict` 实际输出 | `algo_service` 关闭算法时输出 | 一致性 |
|---|---|---|---|
| q=10, f=0 | `188.3` | `188.3` | 一致 |
| q=10, f=2 | `94.2`（`int(10/2*1130)=5650` → `5650/60=94.166…`→`94.2`） | `94.2` | 一致 |
| q=0, f=15 | `0.0` | `0.0` | 一致 |
| q=3, f=0 | `56.5` | `56.5` | 一致 |
| q=7, f=5 | `26.4`（`int(7/5*1130)=1582` → `1582/60=26.366…`→`26.4`） | `26.4` | 一致 |

结论：原始报告中「188.3」为**整数秒截断后**结果；`188.33` 是**未截断的数学值**，不属源码口径。
**算法关闭时输出与旧版逐案完全一致，无回归。**

### 1.2 `scripts/verify_adapter_service.py` 修改核验（对应补充核查第 3 项）

相对基线 `1b0da5f`，该脚本的改动为**对齐 Phase 1.8 语义**，**并非降低测试标准**：

- `188.33` → `188.3`：使断言**更严**（tolerance 由 `0.01` 收紧至 `1e-9`），改为精确比对源码口径；
- `anomaly` / `recommend`：改为反映 **Phase 1.8 未启用**语义（规则层 / `skipped`），而非掩盖失败。

结论：**修改原因为语义对齐 + 断言收紧，不存在通过降低标准或修改预期结果掩盖回归问题的情况。**

### 1.3 120 次并发「耗时 0.015 秒」计时口径（对应补充核查第 4 项）

原始出处为 `results/algorithm_integration_v12/runtime_concurrency.json`，**实际数据为两组、且非 0.015s**：

| 组别 | 请求数 | 实际完成 | 耗时 | 预测层 | 降级/超时 | request_id |
|---|---|---|---|---|---|---|
| `concurrency`（回显 / echo） | 120 | 120 | **0.024 s** | — | 0 超时 / 0 协议错误 | 120 唯一 |
| `concurrency_real`（真实 worker） | 120 | 120 | **0.134 s** | `ml` | `timeouts=0` | 请求/响应严格配对 `mismatch=0` |

- 8 线程 × 每线程 15 次 = 120；最大在途 4。
- 真实 worker：`p50=3.812ms / p95=19.84ms / max=79.531ms`。
- **与单次 IPC 耗时差异解释**：0.024s / 0.134s 是**整批并发墙钟耗时**（含线程调度与排队），
  并非单次 IPC 往返；单次 IPC 往返以 `ipc_latency_ms` 计（毫秒级），冷启动首次约 4 s。

> 结论：报告中「0.015 秒」**非本仓库实测口径**；正确口径为 0.024s（echo）/ 0.134s（real worker）。

### 1.4 全部隔间不可用时的预测与错误语义（对应补充核查第 5 项）

`free_stalls=0`（全部隔间不可用 / 全部占用）时，原 MVP 规则层按「排队人数 × 平均时长」线性外推：

| 输入 (q, f=0) | mvp_rule 输出 | `all_stalls_busy` |
|---|---|---|
| q=0 | `0.0` | True |
| q=5 | `94.2` | True |
| q=20 | `376.7` | True |
| q=50 | `941.7` | True |

- `all_stalls_busy` 与「全部占用」**同义**，**无独立拒绝 / 降级语义**（见 `docs/algorithm_runtime_contract.md` §11 已知限制）。
- 结论：错误语义为**不拒绝、返回保守外推值**；本阶段沿用原 MVC 语义，未新增拒绝路径。

### 1.5 新增文件 / 敏感信息 / 模型完整性 / 受保护文件 / Git 状态（对应补充核查第 6 项）

| 检查项 | 结果 |
|---|---|
| 新增文件（Phase 2A） | `algo_shadow.py`、`scripts/verify_shadow_integration.py`、`results/algorithm_shadow_v12/` |
| 敏感信息扫描 | 无 JWT / 密码 / 用户名 / Redis 凭据写入日志；日志仅记匿名 `prediction_id` + 票号（内部流水号） |
| 模型完整性 | `wait_time_model.pkl`、`anomaly_model.pkl`：`exists=True`、SHA-256 `match=True` |
| 受保护文件 | 前端、`simulator.py`、Redis 数据结构：**零改动** |
| 推理进程残留 | 关闭后 `residual=[]`（无残留 worker） |
| Git 状态 | 见 §14 |

---

## 2. Phase 1.8 固化 commit 与标签

| 项 | 值 |
|---|---|
| Commit message | `feat(algorithm): integrate v1.2.0 runtime adapter and isolated IPC worker` |
| Commit hash | `a3ba0380b89a52a05d19ff6b913e36e1787f7384`（短哈希 `a3ba038`） |
| 检查点标签 | `algo-v12-runtime-verified-20261201`（已存在，**未强制覆盖**） |
| 暂存方式 | 按明确文件清单暂存（**未使用 `git add .`**） |
| 提交内容 | `algo_service.py`、`algo_runtime/`、`algorithms/v1.2.0/`、`scripts/verify_adapter_service.py`、`scripts/verify_algorithm_runtime.py`、`docs/algorithm_phase1_8_report.md`、`docs/algorithm_runtime_contract.md`、`results/algorithm_integration_v12/` |
| 远端操作 | **未执行** push / merge / pull |

---

## 3. main.py 实际修改范围（最小接入）

`git diff --stat`：`main.py` **85 insertions / 3 deletions**；`algo_service.py` **11 insertions**（仅新增 `prewarm_algo_runtime`）。

| 接入点 | 位置 | 修改内容 |
|---|---|---|
| 模块导入 | 顶部 | `try: import algo_shadow`，导入失败**安全降级为禁用影子**，不影响任何原业务路径 |
| Redis 连接 | `r = redis.Redis(...)` | 参数可由 `REDIS_HOST/PORT/DB` 覆盖，**默认值与旧版完全一致**（默认行为不变） |
| §3.1 影子接入 | 新增 | `_shadow_submit_predict` / `_shadow_submit_join` / `_shadow_resolve`（全部 `try/except` 兜底，**影子失败绝不影响返回值**） |
| startup | `startup_event` | `algo_shadow.start()`（off 模式为空操作，不启动进程） |
| shutdown | 新增 `shutdown_event` | `algo_shadow.stop()` 回收线程池与推理子进程 |
| `/predict` | 返回前 | 在同一快照下后台提交影子预测；**返回值不变**（`wait_minutes = round(wait_seconds/60,1)` 提前计算后复用） |
| `/queue`（取号） | 分配/入队前 | 采集快照（在状态变更**之前**，避免读到已变更状态），分配或入队后 `_shadow_submit_join(ticket_id, ...)` |
| `/queue/cancel` | 两处成功分支 | `_shadow_resolve(ticket_id, "cancelled")` |
| `/queue/scan_checkin` | 核销处 | `_shadow_resolve(my_ticket, "served")` |

> 未整体重构现有业务系统；未改动前端展示逻辑；未触碰 `simulator.py` 与 Redis 数据结构。

---

## 4. 影子模式架构

### 4.1 三运行模式

| 模式 | 行为 | 触发条件 |
|---|---|---|
| **off**（默认） | 保持原 MVP 行为，**不启动**任何新版推理进程 | `ALGO_MODE` 未设置且 `ALGO_ENABLED` 未设置 / `false` |
| **shadow** | 原 MVP 结果仍返回前端；新版算法在**后台**执行并写结构化日志 | `ALGO_MODE=shadow` 或 `ALGO_ENABLED=true` |
| **active** | 预留（仅解析，不改变业务路径）；**本阶段禁止对业务开启** | `ALGO_MODE=active` |

配置优先级：**显式 `ALGO_MODE` 优先**，未设置时由既有 `ALGO_ENABLED` 向后兼容推导（`true→shadow / false→off`），
**不产生相互冲突的配置项**。测试时显式启用 `shadow`。

### 4.2 异步接入与非阻塞预热

- **不在 FastAPI 异步事件循环内执行阻塞 IPC**：影子推理统一丢进 `ShadowPredictor` 的**有界后台线程池**（`queue.Queue`）。
- 提交走 `put_nowait`：**队列满即丢弃并计数**（`dropped`），**不阻塞用户取号**，**不无限创建后台任务**。
- 关键参数（环境变量，均有默认值）：`ALGO_SHADOW_WORKERS=2`、`ALGO_SHADOW_QUEUE=64`、
  `ALGO_SHADOW_TIMEOUT_S=5.0`、`ALGO_SHADOW_PENDING_MAX=5000`、`ALGO_SHADOW_STALE_S=1800`、`ALGO_PREWARM=true`。
- **非阻塞预热**：shadow 模式下后台线程调用 `algo_service.prewarm_algo_runtime()` 拉起独立推理进程并加载模型
  （冷启动约 4.35s，实测首次 `total_latency_ms≈4011ms`）。**off 模式不调用，不启动推理进程。**
- **进程回收**：`shutdown_event` → `algo_shadow.stop()` → `algo_service.shutdown_algo_runtime()`，关闭后无残留进程。

---

## 5. 特征映射（真实链路验证）（呼应 §6 要求）

| 算法特征 | 后端来源（真实链路） | 变换 | 本轮验证 |
|---|---|---|---|
| `queue_len` | `/predict` 与 `/queue` 的 `get_queue_length()` | 直接取快照值 | 取号快照在**入队/分配之前**采集 |
| `free_stalls` | `count_by_status("idle")` | 直接取快照值 | 与训练定义一致（idle 计数） |
| `hour` | `datetime.now().hour`（校园本地时区） | `int` | 记录 `features.hour` |
| `is_weekend` / `weekend` | `weekday()>=5` | `int(bool)` | 记录 `features.is_weekend` |
| `gender_F` | 女生版常量 | `const 1.0` | 记录 `features.gender_F=1.0` |
| `load_per_stall` | 派生 | `queue_len/(free_stalls+1)` | **实测 `0.0 = 0/(15+1)` 一致** |

**关键结论（S3）**：
- `queue_len` **包含当前用户**（取号时快照在入队前采集，与 MVP `/predict` 口径一致）；
- `free_stalls` 与训练时刻 `idle` 定义一致；
- 状态映射沿用 `idle/reserved/occupied/cleaning/fault`，仅 `idle` 计入 `free_stalls`；
- 快照为**请求时刻一次性采集**，后台任务**不再重读 Redis**当作原请求时刻特征；
- `data_source` 显式区分 `simulation/test/real`（本轮隔离测试标记 `test`）。
- **无法可靠提供的特征**（如温度）**不伪造**，按契约忽略；未新增虚假数据源。

---

## 6. 结构化预测日志样例

独立可追溯日志：`results/algorithm_shadow_v12/shadow_predictions.jsonl`（244 行 = 217 条预测/结果记录 + 27 条 `dropped` 记录）。
主日志中带 `data_source` 字段的记录 **100% 为 `test`**（隔离测试标记）；`dropped` 记录不含该字段。

**预测记录（prediction）**：

```json
{"record_type": "prediction", "prediction_id": "ec0ee70145c440e9", "correlation_id": "F0001",
 "snapshot_timestamp": "2026-12-01T13:30:48.200", "prediction_trigger": "queue_join",
 "mode": "shadow", "data_source": "test", "queue_len": 0.0, "free_stalls": 15.0,
 "features": {"hour": 13, "is_weekend": 0, "gender_F": 1.0, "load_per_stall": 0.0},
 "mvp_wait_minutes": 0.0, "shadow_wait_minutes": 0.0, "prediction_layer": "ml",
 "prediction_status": "ok", "algorithm_version": "v1.2.0", "source_commit": "d4f7e41",
 "model_sha256": "…", "inference_latency_ms": 3.1, "ipc_latency_ms": 3.9,
 "total_latency_ms": 4.2, "fallback_reason": null, "warnings": [],
 "ts": "2026-12-01T13:30:48.230"}
```

**结果记录（outcome，关联实际等待）**：

```json
{"record_type": "outcome", "prediction_id": "ec0ee70145c440e9", "correlation_id": "F0001",
 "outcome": "served", "label_kind": "full_wait", "prediction_trigger": "queue_join",
 "mvp_wait_minutes": 0.0, "actual_wait_seconds": 0.003, "actual_wait_minutes": 0.0,
 "mode": "shadow", "data_source": "test", "ts": "2026-12-01T13:30:48.359"}
```

- **字段覆盖**：`prediction_id / 匿名关联标识（票号）/ snapshot_timestamp / prediction_trigger / queue_len /
  free_stalls / features / mvp_wait_minutes / shadow_wait_minutes / prediction_layer / algorithm_version /
  source_commit / inference_latency_ms / ipc_latency_ms / fallback_reason / prediction_status / data_source`。
- **不记录** JWT / 密码 / 用户名 / Redis 凭据。
- **写入非阻塞**：独立写锁 + `flush`，不阻塞核心业务流程。
- **标签关联**：仅 **取号时刻（`queue_join`）** 的预测直接用于完整等待评价（`label_kind=full_wait`）；
  其他时刻预测为剩余等待（`residual_wait`），避免标签错配。
- **异常记录**：`cancelled / abandoned / timeout / incomplete` 单独标注，`actual_wait_*` 记为 `null`，**不作 0 等待处理**。
- 本阶段采用**轻量本地 JSONL 日志**，**未新增数据库基础设施**。

---

## 7. 系统级测试结果（隔离环境）

隔离：独立 Redis DB（默认 `SHADOW_TEST_DB=15`，绝不触碰业务 DB 0）+ 独立端口；不修改前端 / `simulator.py` / 业务 Redis。

**总结果：61 / 61 PASS。**

### A. 原业务回归

| 场景 | 结果 |
|---|---|
| 登录 / `/stats` / `/stalls`（15 隔间） | PASS |
| `/predict` 字段完整且用户可见值 == 原 MVP 口径 | PASS（`got=0.0 exp=0.0`） |
| 取号 / 排队 / 隔间预留 | PASS |
| 扫码核销 / 离场释放 | PASS |
| WebSocket `/ws/stalls` 下发快照 | PASS |
| 高峰仿真 | PASS |
| **off 模式未启动推理进程 / 未产生日志** | PASS（`workers=[]`） |

### B. 影子模式

| 场景 | 结果 |
|---|---|
| shadow 已拉起独立推理进程（预热） | PASS（`workers=[10904]`） |
| **用户可见 `/predict` 与原 MVP 完全一致（S4）** | PASS |
| 影子记录与 `/predict` 响应同源（S3） | PASS（`rec=(0.0,15.0) resp=(0,15)`） |
| 影子记录 `mvp_wait_minutes == 用户可见值` | PASS |
| 预测日志字段完整（S2/S6） | PASS（`missing=[]`） |
| 特征映射符合契约 `load_per_stall=(q)/(f+1)`（S3） | PASS |
| 影子选层为 `ml`（真实推理，S2） | PASS |
| 取号→核销产生 `served` 结果记录（S6） | PASS |
| 结果记录可回溯到对应预测记录（S6） | PASS |
| 取消记录标注 `cancelled` 且无等待标签（S6） | PASS |

### C. 故障隔离

| 场景 | 结果 |
|---|---|
| **C1** 算法解释器缺失 → 影子降级 `v12_rule`，核心业务可用（S5） | PASS（`degraded=8/8`，`fallback_reason=process_unavailable`） |
| **C1** 降级不改变用户可见 `/predict`（S4） | PASS |
| **C2** 推理进程被终止 → 核心业务仍可用且影子仍产出预测 | PASS |
| **C2** 服务自恢复（推理进程重新拉起）（S5） | PASS（pids `10904 → 10923`） |
| **C3** 非法特征 → `rejected`（不伪装为正常预测） | PASS（`queue_len=-5` → `invalid_input`） |
| **C4** 队列积压 → 有界丢弃（不无限排队，S7） | PASS（`dropped=37 submitted=3`） |
| **C4** 丢弃事件写入日志（可观测） | PASS |
| **C5** 后端关闭后无残留推理进程（S7） | PASS（`residual=[]`） |

### D. 性能测试（off vs shadow，`/predict`，120 请求/组）

| 指标 | off | shadow |
|---|---|---|
| 样本 / 完成 / 失败 | 120 / 120 / **0** | 120 / 120 / **0** |
| 失败率 | 0.0 | 0.0 |
| P50 | **0.432 ms** | **0.397 ms** |
| P95 | **0.846 ms** | **0.481 ms** |
| mean / max | 0.51 / 1.022 ms | 0.408 / 0.612 ms |
| 影子预测成功率 | — | `shadow_success=69` |
| 降级次数 | — | `shadow_degraded=0` |
| 任务丢弃次数 | — | `shadow_dropped=27` |

**结论**：shadow **未劣化** `/predict`（P50 反向更优，无失败）；样本量 120、条件为隔离本地环境、
**实际完成请求数 120/120**。无任务无限积压（有界丢弃生效）。

### E. 仿真评价

| 负载 | 占用 | free_stalls | queue_len | mvp_wait | shadow_wait | 影子层 | predictions |
|---|---|---|---|---|---|---|---|
| low | 3 | 12 | 0 | 0.0 | 0.0 | `ml` | 11 |
| medium | 8 | 7 | 0 | 0.0 | 0.0 | `ml` | 10 |
| high | 15 | 0 | 0 | 0.0 | 0.8 | `ml` | 10 |

- 有效等待标签：`label_samples=12`，**样本量不足**。
- **不宣称已完成真实业务精度验证**；MAE / RMSE / Bias 均为 0.0，**仅为小样本仿真参考**。
- 已区分成功服务、取消及未完成样本；取消 / 未完成不计入等待标签。

---

## 8. Phase 2A 验收门禁 S1–S8

| 门禁 | 定义 | 结论 | 证据 |
|---|---|---|---|
| **S1** | 原 MVP 核心业务回归通过 | **PASS** | §7-A：登录/状态/取号/排队/预留/核销/离场/WS/高峰全通过 |
| **S2** | FastAPI 与算法调用链正常运行 | **PASS** | shadow 模式影子选层 `ml`，真实推理经 `algo_service→algo_runtime→.venv-algo` |
| **S3** | 特征映射及快照时序正确 | **PASS** | `rec=(0.0,15.0) resp=(0,15)`；`load_per_stall=(q)/(f+1)` 实测一致；取号快照在状态变更前采集 |
| **S4** | 影子模式不改变用户可见预测结果 | **PASS** | off / shadow / C1 降级三种情形下用户可见值均 == 原 MVP 口径 |
| **S5** | 算法故障不影响核心业务 | **PASS** | C1 `process_unavailable` 降级 `v12_rule`；C2 终止后自恢复；业务接口全程可用 |
| **S6** | 预测日志与实际等待标签可追溯 | **PASS** | `served/cancelled/incomplete` 三分支关联；`label_kind` 区分完整/剩余等待 |
| **S7** | 性能开销可控，无任务无限积压或进程残留 | **PASS** | P50 未劣化、0 失败；`dropped=27` 有界；`residual=[]` |
| **S8** | 原有 API 与前端兼容 | **PASS** | 返回结构与字段未变（`wait_minutes` 复用原计算）；未改前端 |

> 全部 8 项 **PASS**，无 CONDITIONAL / FAIL / BLOCKED。

---

## 9. 已知限制

1. **非安全沙箱**：独立推理进程仅做依赖隔离与故障隔离，**非安全沙箱**（受保护文件的强约束依赖部署环境）。
2. **`all_stalls_busy` 无独立语义**：全隔间不可用时仅保守外推，**无独立拒绝 / 降级路径**。
3. **`active` 未启用**：正式启用能力仅预留，**本轮禁止对业务开启**。
4. **冷启动延迟**：首次推理含约 4 s 模型加载；已由后台非阻塞预热缓解，但首条请求仍可能落在预热完成前。
5. **标签样本不足**：仿真有效标签 `n=12`，**未完成真实业务精度验证**。
6. **无持久化关联**：预测↔结果关联仅存内存（`OrderedDict`，`pending_max=5000`），进程重启会丢失未回填项（已由 `incomplete` 兜底）。
7. **单实例**：影子状态为进程内单例，多 worker 部署时各进程独立，需外部汇总日志。
8. **辅助子场景日志含历史 `real` 标记**：主日志（`shadow_predictions.jsonl`）为 100% `test`；
   但 `results/algorithm_shadow_v12/logs/`（`shadow_stale.jsonl` / `fault_noalgo.jsonl`）为**追加式**日志，
   累积了在注入 `ALGO_SHADOW_DATA_SOURCE=test` 之前的**早期运行**记录，故含部分 `data_source=real` 旧记录。
   属日志追加行为，**不影响主结论**；如需纯净证据可清空旧日志后重跑。

---

## 10. 正式启用建议

- **维持 `off` 为默认**，正式业务不开启 `shadow` / `active`。
- 若需灰度：先在**独立环境**以 `ALGO_MODE=shadow` 长期运行，积累足量**取号时刻完整等待标签**后，
  再评估 `MAE/RMSE/Bias`；样本量不足前**不得宣称精度验证通过**。
- 启用前应补：标签样本量、多实例日志汇总、`all_stalls_busy` 业务语义确认、`active` 对用户可见值的影响评审。
- 本阶段**不对实际业务开启 active**。

---

## 11. 组员后续版本增量集成注意事项（Phase 1.9）

1. **保持冻结基线**：本轮算法来源 `d4f7e41`、模型 `v1.2.0`、业务基线 `420160a`；
   组员增量需在**其自身分支**完成并单独评审，**不自动同步、不整体合并** `algorithm` / `backend` 分支。
2. **不破坏运行期契约**：新增/变更特征须同步 `docs/algorithm_runtime_contract.md` 的 `FEATURE_CONTRACT` 与
   `BACKEND_FEATURE_MAPPING`，并保持 `algo_service` 唯一入口。
3. **不破坏影子接入点**：`main.py` 的 §3.1 接入为**最小改动**，组员改动业务逻辑时须保证
   `_shadow_submit_*` / `_shadow_resolve` 的快照采集仍在**状态变更前**，且调用为非阻塞。
4. **不破坏 Redis 数据结构**：不得改变 `queue:female` / `stall:*` / `user:*` 语义；影子关联仅存内存。
5. **模型版本升级**：需更新 `algo_service.ALGO_SOURCE` 版本三元组与 SHA-256 来源记录，并重跑完整性校验。
6. **配置兼容**：新增配置须保留默认行为不变；`ALGO_MODE` / `ALGO_ENABLED` 兼容语义不得破坏。
7. **禁止项**：不得开启 `active`、不得启用异常检测 / 跨区域推荐、不得重构 `simulator.py`、不得操作业务 Redis 数据。

---

## 12. Phase 2A 交付物

| 交付物 | 路径 | 说明 |
|---|---|---|
| 报告 | `docs/algorithm_phase2a_report.md` | 本文件 |
| 验证脚本 | `scripts/verify_shadow_integration.py` | S1–S8 系统级验证（758 行） |
| 影子实现 | `algo_shadow.py` | 影子模式核心（565 行） |
| 结果 | `results/algorithm_shadow_v12/shadow_integration_summary.json` | 61/61 PASS + metrics |
| 结果 | `results/algorithm_shadow_v12/shadow_predictions.jsonl` | 244 行结构化日志（`data_source=test`） |
| 结果 | `results/algorithm_shadow_v12/verify_run.log` | 运行日志 |
| 结果 | `results/algorithm_shadow_v12/logs/*.jsonl` | 故障隔离子场景日志 |
| 业务修改 | `main.py`（85+/3-）、`algo_service.py`（+11） | 最小接入 + 预热函数 |

---

## 13. 结论

- Phase 1.8 补充核查 **6/6 通过**，H1–H7 按**原始定义**全部 PASS（H2 遗留条件已由真实链路验证闭环）。
- Phase 1.8 固化 commit `a3ba038`，标签 `algo-v12-runtime-verified-20261201`。
- Phase 2A 门禁 **S1–S8 全部 PASS**；系统级验证 **61/61 PASS**；
  影子模式不改变用户可见结果、不阻塞取号、故障可隔离、日志可追溯。
- **已完成 Phase 2A，暂停等待人工验收**；未自动提交 Phase 2A、未进入 Phase 1.9 / Phase 3、未 push。

---

## 14. Git 状态

| 项 | 值 |
|---|---|
| 分支 | `test/algorithm-integration` |
| HEAD | `a3ba038`（`feat(algorithm): integrate v1.2.0 runtime adapter and isolated IPC worker`） |
| 已存在标签 | `algo-v12-runtime-verified-20261201`、`algo-v12-verified-20261201`、`algo-phase1-verified-20261124` |
| 工作区（未提交） | `M algo_service.py`、`M main.py`、`?? algo_shadow.py`、`?? scripts/verify_shadow_integration.py`、`?? results/algorithm_shadow_v12/` |
| 远端操作 | 未执行 push / merge / pull |
| 说明 | Phase 2A 变更**保持未提交**，等待人工验收后再决定固化方式 |
