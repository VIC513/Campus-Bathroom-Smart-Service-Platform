# Phase 3 报告：机器学习等待时间预测正式接入（active 模式）

> 归属：算法集成 · 阶段：Phase 3 · 日期：2026-12-06
> 冻结基线：分支 `test/algorithm-integration` · 检查点 `2fbd076` · 标签 `final-delivery-shadow-verified-20261206`
> algorithm source `d4f7e41`（与 `a26b495` tree 一致）· 模型 `v1.2.0`
> 执行脚本：`scripts/verify_phase3_active.py`（隔离环境：独立 `redis-server` 子进程端口 `6399`；HTTP 端口 `8350+`）
> 评价脚本：`scripts/evaluate_phase3_sim.py`（独立 `.venv-algo`，固定随机种子）
> **结论：`verify_phase3_active.py` 76/76 检查项 PASS；门禁 G1–G8 全部 PASS；Phase 2B 回归 80/80 PASS；无残留进程；模型 SHA 不变；未操作业务 Redis。**
> 前置人工验收：用户已亲自完成浏览器人工验收 **9/9 PASS**（登录与注册 / 实时隔间状态 / 取号与取消 / 扫码入场 / 扫码离场 / 网络异常与恢复 / 等待时间与水温 / 历史使用报告 / 管理员高峰仿真），该结果由用户实际操作提供，非自动化替代。

---

## 1. 实际修改范围及原因

本轮以**最小必要改动**完成 active 接入，未重构已冻结的 IPC 协议（v1.0，UTF-8 逐行 JSON-over-stdio）与独立推理环境（`.venv-algo`）。

`git diff --stat`（相对 `2fbd076`，仅代码与前端契约）：

| 文件 | 变更 | 原因 |
|---|---|---|
| `algo_shadow.py` | +359/-… | 新增用户可见预测统一入口 `predict_user_visible`；新增可服务状态判定 `classify_service_state`；active 有界推理与降级；全模式输入校验 |
| `main.py` | +184 | 新增 `_predict_user_visible` 收敛入口；`/predict`、`/queue`、`get_my_ticket` 改走统一入口并暴露可观测字段 |
| `frontend/src/api/index.ts` | 22 行 | 预测 DTO 增补 `unavailable`/`service_state`/`prediction_layer` 字段类型 |
| `frontend/src/types/index.ts` | 33 行 | 同上类型定义 |
| `frontend/src/stores/bathhouse.ts` | 15 行 | 统一消费 `wait_minutes`，移除本地硬编码等待口径 |
| `frontend/src/views/HomeView.vue` | 12 行 | 首页不可服务提示 |
| `frontend/src/views/QueueView.vue` | 5 行 | 排队页不可服务提示（等待位显示 `--`） |

新增（未纳入版本管理，Phase 3 交付物，**不自动提交**）：

- `scripts/verify_phase3_active.py`（G1–G8 验收）
- `scripts/evaluate_phase3_sim.py`（受控仿真评价）
- `results/algorithm_active_integration/`（全部结果与日志）

**未改动**：`algo_service.py`（沿用既有 `validate_wait_inputs` / `_mvp_rule_wait_minutes` / `v12_rule_fallback_wait` / `_fallback_reason`）、`algo_runtime/`（IPC 协议冻结）、`algorithms/v1.2.0/wait_time_predictor.py`（模型与算法未改）、`simulator.py`、排队/权限业务逻辑、历史标签。**未重训、未替换模型**。

---

## 2. 正式预测调用链

所有产生或展示等待时间的位置收敛到**唯一入口** `algo_shadow.predict_user_visible(...)`（`main.py::_predict_user_visible` 代理；导入失败时回落 `_legacy_predict`=原 MVP 口径）：

| 位置 | 触发 | record | 快照语义 |
|---|---|---|---|
| `GET /predict` | `trigger="predict"` | 是 | `queue_len`=当前队列，`free_stalls`=当前 idle |
| `POST /queue` 取号即分配 | `trigger="queue_join"` | 是 | 变更前快照；立即分配 → 首次等待固定 `0.0` |
| `POST /queue` 进入排队 | `trigger="queue_join"` | 是 | `snap_queue`=此前已在队列人数（不含当前用户） |
| `GET /queue/my_ticket` 排队中 | `trigger="ticket_poll"` | 否 | `ahead=position-1`（不含当前用户） |

**一致性保证**：特征快照同源 `build_snapshot(...)`；单位统一 `wait_minutes`（分钟）/`wait_seconds=round(minutes*60)`；首次等待与剩余等待明确区分且不重复计入当前用户；不改 FIFO 调度与权限；高频轮询 `record=False` 不写日志。WebSocket `/ws/stalls` 仅推送隔间快照、不含等待预测，故不入链。

（完整字段契约见 `docs/algorithm_active_mode_contract.md`。）

---

## 3. 三种运行模式的行为差异

| 模式 | worker | 用户可见值 | `prediction_layer` | 日志 | 请求丢弃语义 |
|---|---|---|---|---|---|
| `off` | 不启动 | 原 MVP 规则 | `mvp_rule` | 不写 | — |
| `shadow` | 启动 | 原 MVP 规则（对用户不变） | `mvp_rule` | 写后台对照 | 后台任务**可有界丢弃** |
| `active` | 启动 | ML（正常）/ v12_rule（降级）/ 不可服务 | `ml`/`v12_rule`/`unavailable` | 写 | **不丢弃用户请求**，必返回模型/降级/不可服务 |

配置优先级：`ALGO_MODE`（显式）→ 未设置时由 `ALGO_ENABLED` 推导（`true→shadow`）→ 默认 `off`。**默认安全**：导入或启动不自动启用 active。

---

## 4. 不可服务状态契约

| 状态 | 判定 | `unavailable` | `wait_minutes` | 语义 |
|---|---|---|---|---|
| **A** | 存在 `idle` | `false` | 有限值 | 有空闲且可服务 |
| **B** | 无 `idle`，但有 `occupied`/`reserved`/`cleaning` | `false` | 有限值 | 暂全占用，有未来可释放容量 |
| **C** | 仅 `fault` | `true` | `null` | 全部不可服务 |

**不得**把 `free_stalls=0` 等同于全部不可服务。C 状态返回 `prediction_layer=unavailable`、`fallback_reason=all_stalls_unserviceable`，`level=unavailable`，不返回伪造有限等待；前端按 `unavailable` 提示；不破坏排队与状态转换。状态定义与隔间语义详见契约文档 §4。

---

## 5. 故障降级策略

有界推理：`max_inflight=4`、`queue_timeout_s=5.0`、`request_timeout_s=5.0`、`max_restarts=3`（指数退避）。选择依据：正常容量实测 p50≈12ms、p95≈13ms，4 并发足够且不盲目扩大线程池；超预算即判超时降级，保证请求有界返回、不阻塞 FastAPI 事件循环。

| 场景 | 合法请求结果 | `fallback_reason` |
|---|---|---|
| worker 未启动 / 解释器缺失 / 模型加载失败 | 降级 `v12_rule` | `process_unavailable` |
| 推理超时 | 降级 `v12_rule` | `inference_timeout` |
| worker 崩溃（恢复期） | 降级或恢复后 ML | `inference_error`/`None` |
| IPC 协议异常 | 降级 `v12_rule` | `inference_error` |
| 并发容量不足 | 有界等待或降级 | `inference_timeout` |
| 非有限/非法模型输出 | 降级 `v12_rule` | `invalid_model_output` |
| 全部不可服务（C） | 明确不可服务 | `all_stalls_unserviceable` |
| **非法输入** | **拒绝（`AlgoInputError`）** | — |

> 运行期故障 → 合法请求照常返回（降级）；非法输入 → 明确拒绝，**不伪装为正常预测**。两语义严格区分。

生命周期：后台预热（避免约 4 秒历史冷启动阻塞首请求）、健康检查、有限重启与退避、故障自恢复、请求超时、关闭回收；模型不可用时主业务仍能启动运行。

---

## 6. G1–G8 实际验收结果

`verify_phase3_active.py` 共 **76** 检查项，通过 **76**，失败 **0**。`results/algorithm_active_integration/gate_results.json`：

| 门禁 | 定义 | 结果 |
|---|---|---|
| G1 | 模式正确性 | **PASS** |
| G2 | 正式预测真实性 | **PASS** |
| G3 | 故障降级 | **PASS** |
| G4 | 可服务状态 | **PASS** |
| G5 | 核心业务回归 | **PASS** |
| G6 | 前端兼容性 | **PASS** |
| G7 | 并发与稳定性 | **PASS** |
| G8 | 工程保护 | **PASS** |

**G1 模式正确性**：off/shadow `prediction_layer=mvp_rule`、`mode` 标记正确、off 不写日志；shadow 后台产出 ml 对照且用户可见值不变；active `prediction_layer=ml`、`prediction_status=ok`。

**G2 正式预测真实性**（API 值 == 日志 ml 记录，层=`ml`、SHA 一致，8 组快照）：

| queue_len | free_stalls | API(ML) | MVP rule | v12 rule |
|---|---|---|---|---|
| 0 | 15 | 0.0 | 0.0 | 0.0 |
| 0 | 8 | 0.0 | 0.0 | 0.0 |
| 3 | 6 | 2.5 | 9.4 | 0.0 |
| 6 | 3 | 2.9 | 37.7 | 4.1 |
| 10 | 2 | 6.3 | 94.2 | 11.0 |
| **15** | **1** | **8.6** | **282.5** | 19.3 |
| 25 | 0 | 11.9 | 470.8 | 35.8 |
| 40 | 0 | 12.0 | 753.3 | 56.5 |

6/8 快照 ML ≠ MVP、6/8 ≠ v12，证明结果**由模型决定**而非仅改来源字段。

**G3 故障降级**：缺失解释器→`process_unavailable`；推理超时→`inference_timeout`；协议异常→`inference_error`；非有限输出→`invalid_model_output`；worker 崩溃→合法请求仍 `ml`、可自恢复（重新拉起并恢复 ML）；并发容量不足→有界降级。非法输入（负/NaN/超范围/非法 gender）**全部** `AlgoInputError`。

**G4 可服务状态**：A（idle=5,occ=10）→`A`/`unavailable=false`/`wm=0.0`；B（occ=15）→`B`/`wm=3.1`；B（cleaning=15）→`B`/`wm=3.2`；B（occ=10,fault=5）→`B`/`wm=3.0`；C（fault=15）→`C`/`unavailable=true`/`wm=null`。**`free_stalls=0` 且有 occupied 正确判为 B**。

**G5 核心业务回归**：未登录 `my_ticket`→401；取号即分配到 `F01` 且响应含 Phase3 字段；重复取号→400；分配后 `calling`；扫码入场→`using`；扫码离场→隔间释放、`no_ticket`；取消自己成功、越权取消→403；满占用取号进入排队（`B`）；普通用户调仿真控制→403；管理员仿真 start/stop 生命周期正常；WebSocket `/ws/stalls` 推送快照。

**G6 前端兼容性**：`vue-tsc -b && vite build` 退出码 0（`✓ built in 1.76s`）；静态契约 8 项全 `true`（DTO `unavailable`/`service_state`、forecast `unavailable`、取号与 store 用 `wait_minutes`、store 无硬编码 `ahead3`、两页不可服务提示）。人工复验清单见 §9。

**G7 并发与稳定性**：见 §7。

**G8 工程保护**：两模型 SHA 不变；隔离 Redis `6399 ≠ 6379`；日志无敏感信息（`leaks=[]`）；无 `.env`/数据库/RDB 等非预期文件；6 个历史标签均在；HEAD 仍 `2fbd076`；服务关闭后无残留推理进程。

---

## 7. 并发性能数据

> 受控小样本，**非生产性能证据**。

**正常容量（active，worker 就绪）**：

| 指标 | 值 |
|---|---|
| 请求总数 / 完成 | 60 / 60 |
| 失败 / 丢弃 | 0 / 0 |
| ML 实际使用 | 60（100%） |
| fallback | 0 |
| P50 / P95 | **12.0 ms / 12.6 ms**（mean 11.5 ms, max 14.3 ms） |

**超容量压测（并发超 `max_inflight=4`）**：

| 指标 | 值 |
|---|---|
| 请求总数 / 完成 | 40 / 40 |
| 失败 / 5xx | 0 |
| 预测层分布 | `v12_rule/degraded` 40（100%） |
| P50 / P95 | **2422.2 ms / 2432.5 ms**（mean 2063.7 ms, max 2436.8 ms） |

超容量下所有请求均获**有界且明确**响应（全部按预算降级 `v12_rule`），无失败、无 5xx、无伪值、无丢弃。P50 接近 5s 预算上限说明并发容量外的请求按预算排队至降级，符合设计。

---

## 8. 受控仿真评价结果及局限

**方法**：`scripts/evaluate_phase3_sim.py`，独立 `.venv-algo`，固定随机种子离散事件排队仿真（泊松到达 + 高斯服务时长 + FIFO，前 30 分钟预热不计，超时删失**不计 0**）。参数：`total_stalls=15`、`mean_duration_s=1130`、`std=450`、`clamp∈[300,2700]`、`max_wait_tolerance_s=360`、`horizon=8h`、`dt=1s`。

**场景（固定种子）**：low `ρ=0.5,hour=14,seed=20260301`；mid `ρ=0.9,hour=20,seed=20260302`；high `ρ=1.3,hour=21,weekend,seed=20260303`。

**四层对照（同一有效等待标签）**：

| 场景 | 到达/有效/删失(%) | 最大队列 | MVP MAE | v12 MAE | stat MAE | **ML MAE** | stat RMSE | **ML RMSE** | **ML Bias** |
|---|---|---|---|---|---|---|---|---|---|
| low | 218/201/0 (0%) | 3 | 0.8823 | 0.0635 | 0.1411 | **0.0483** | 0.2932 | **0.2308** | -0.0188 |
| mid | 333/301/11 (3.53%) | 7 | 7.2391 | 0.4103 | 0.3958 | **0.3273** | 0.8642 | **0.7864** | -0.1932 |
| high | 517/359/126 (25.98%) | 14 | 71.4638 | 3.1445 | 1.8497 | **1.0936** | 2.4351 | **1.4528** | 0.0076 |

**合计有效标签 861 个**（远超此前仅 12 个有效标签的问题）；删失（未完成等待）比例 0% / 3.53% / 25.98%，删失样本**未计入 0**。

**结论**：ML 在低/中/高全部负载下 MAE 最低，无退化；MVP 规则在高负载显著高估（Bias≈+71 min），v12 规则已大幅改善，ML 进一步最优。ML 在 `queue_ge6` 段（high，n=94）Bias≈+1.47 仍偏正但 MAE=1.52 最小，属可接受范围。

**局限**：

- 数据源为**受控仿真**（`data_source=simulation`），**非真实业务数据、亦非高速演示**，仅用于层间**相对比较**，不得作为生产精度证据。
- high 场景删失比例 25.98%，有效标签存在**幸存偏差**（快速离场者更易被观测），`queue_ge6` 段样本仅 94。
- mid 的 `queue_ge6` 仅 1 个样本，结论不具统计意义。
- 未混入高速演示数据；未伪造标签、未重复计数。
- 本评价**不重新训练、不替换模型**；若后续真实标签充足，应另行复评。

---

## 9. 前端人工复验清单

> 静态检查与构建（G6）**不能替代浏览器实测**；以下需人工完成。前端自动化能力缺失，未冒充实际浏览器测试。

1. **等待时间单位**：`/predict` 返回 `wait_minutes`（分钟）；首页预测曲线、取号响应、排队页轮询三处显示一致，无 `1080/3 分钟`等本地硬编码口径。
2. **不可服务提示**：管理员将全部隔间置「维修」后，`/predict` 返回 `unavailable=true`、`wait_minutes=null`；首页预测区显示「当前全部隔间不可服务」，排队页等待位显示 `-- / 暂不可服务`。
3. **预测失败处理**：停止推理进程（或断网）后，active 页面仍显示 v12 规则降级结果，不空白、不报错；写操作失败必须显式报错，不得静默回退 mock。
4. **模式切换**：off/shadow/active 下页面功能均正常；active 正常时等待时间由模型给出。
5. **核心闭环**：登录、取号、取消、扫码入场、扫码离场、`using` 状态、历史报告展示正常。

（对应 `results/algorithm_active_integration/frontend_manual_acceptance.json`。）

---

## 10. Git 工作区状态

- 分支 `test/algorithm-integration`；HEAD `2fbd076c01e4ebe2eabaecf24d3e131561d9b884`（`2fbd076`）；标签 `final-delivery-shadow-verified-20261206`。
- `git status --porcelain`：

```
 M algo_shadow.py
 M frontend/src/api/index.ts
 M frontend/src/stores/bathhouse.ts
 M frontend/src/types/index.ts
 M frontend/src/views/HomeView.vue
 M frontend/src/views/QueueView.vue
 M main.py
 M results/algorithm_final_integration/logs/shadow.jsonl
 M results/algorithm_final_integration/phase2b_regression_summary.json
?? results/algorithm_active_integration/
?? scripts/evaluate_phase3_sim.py
?? scripts/verify_phase3_active.py
```

- **待人工确认的副作用**：`results/algorithm_final_integration/logs/shadow.jsonl` 与 `phase2b_regression_summary.json` 为**运行 Phase 2B 回归脚本时覆盖**的 tracked 文件（非 Phase 3 业务修改）。如需恢复基线可执行 `git checkout -- results/algorithm_final_integration/logs/shadow.jsonl results/algorithm_final_integration/phase2b_regression_summary.json`（**未自动执行**，等待人工决定）。
- Phase 3 新增代码/脚本/结果**均未自动提交**；未 `git push`；历史标签未改动；模型 SHA 未变。

---

## 11. Phase 4 剩余事项

1. **人工审批本报告**：确认 active 接入验收通过后，决定是否将由 `phase2b` 回归覆写的两个 tracked 结果文件恢复基线，以及是否提交 Phase 3 新增代码。
2. **前端浏览器人工复验**：按 §9 清单在真实浏览器完成（含不可服务与降级演示）。
3. **真实业务标签积累后复评**：当前仅受控仿真标签（861）；待 `data_source=real` 标签充足后，用相同脚本对 MVP/v12/statistical/ML 复评，替换仿真结论。
4. **异常检测与跨区域推荐**：本轮**未接入正式业务**（仅版本化保留源码），Phase 4 视需求另行评估，不得强行接入。
5. **生产化运行期配置校准**：`max_inflight`/超时/重启退避当前依据受控小样本选定，Phase 4 若有生产负载数据可再校准（不盲目扩大）。
6. **监控与告警**：将 `fallback_reason` 分布、降级率、推理延迟纳入运行期可观测看板。

---

## 附：证据文件

- `results/algorithm_active_integration/phase3_active_summary.json`（76 项明细 + metrics）
- `results/algorithm_active_integration/gate_results.json`（G1–G8）
- `results/algorithm_active_integration/phase3_simulation_eval.json` / `.csv`（四层评价）
- `results/algorithm_active_integration/frontend_manual_acceptance.json`（人工复验清单）
- `results/algorithm_active_integration/frontend_build.log`（vue-tsc + vite build，EXIT=0）
- `results/algorithm_active_integration/phase3_run.log`（验收运行日志）
- `results/algorithm_active_integration/logs/*.jsonl`（active / shadow / 各故障场景预测日志）
- `docs/algorithm_active_mode_contract.md`（对外契约）
