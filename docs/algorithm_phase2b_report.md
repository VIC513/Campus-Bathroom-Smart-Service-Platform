# Phase 2B 系统回归测试报告（S1–S8 门禁 + 专项 A–F）

> 归属：算法集成 · 阶段：Phase 2B · 日期：2026-12-06
> 冻结基线：分支 `test/algorithm-integration` · 检查点 `5b84d62` · algorithm `a26b495` · backend `6474b2e` · frontend `ae36252` · 模型 `v1.2.0`
> 执行脚本：`scripts/verify_phase2b_regression.py`（隔离环境：独立 `redis-server` 子进程，端口 6399，关闭持久化；HTTP 端口 8300+）
> **结论：80/80 检查项 PASS；门禁 S1–S8 全部 PASS；集成门禁 G2/G3/G4/G7 全部 PASS；无失败明细；无残留进程；未操作业务 Redis。**

---

## 0. 隔离策略（硬约束）

- 测试自行拉起**独立 `redis-server` 子进程**（`--save "" --appendonly no --dir <临时目录>`，端口 `6399`），被测服务经 `REDIS_HOST/REDIS_PORT` 指向该实例；
- **绝不连接 / 写入业务 Redis（6379 / DB0）**；
- 影子日志统一标注 `data_source=test`；被测 HTTP 服务端口 `8301/8304/8302`；
- 测试结束统一 `terminate` 服务与推理进程，并核对无残留。

---

## 1. 汇总与门禁

| 门禁 | 定义 | 结果 |
|---|---|---|
| **S1_mvp_core** | 原 MVP 核心口径不变 | PASS |
| **S2_api_chain** | 影子调用链完整 | PASS |
| **S3_feature_snapshot** | 特征快照同源 | PASS |
| **S4_visible_unchanged** | 用户可见值不变 | PASS |
| **S5_fault_isolation** | 故障隔离与自恢复 | PASS |
| **S6_label_trace** | 标签可回溯 | PASS |
| **S7_perf_stability** | 性能与稳定性 | PASS |
| **S8_api_frontend** | 接口/前端契约一致 | PASS |
| **G2_checkout_contract** | 前后端离场契约一致 | PASS |
| **G3_business_regress** | 核心业务回归 | PASS |
| **G4_sim_auth** | 仿真隔离与管理员鉴权 | PASS |
| **G7_frontend_build** | 前端构建通过 | PASS |

**检查项明细**：共 **80** 项，通过 **80**，失败 **0**。

| 分区 | 项数 | 结果 |
|---|---|---|
| A 核心业务闭环 + 边界 | 18 | 全 PASS |
| B 新离场契约 | 15 | 全 PASS |
| C 前端兼容性 | 3 | 全 PASS |
| D 仿真隔离 | 19 | 全 PASS |
| E 算法影子链路 | 15 | 全 PASS |
| F 性能与稳定性 | 7 | 全 PASS |
| （服务启动） | 3 | 全 PASS |

---

## 2. A. 核心业务闭环（18/18 PASS）

覆盖 **登录 → 取号 → 排队 → 预留 → 扫码入场 → 使用中 → 扫码离场 → 隔间释放 → 再次取号**，以及取消、超时、重复入场、重复离场、非法隔间、越权操作。

关键实测：
- 未登录访问 `/queue/my_ticket` → **401**；取号成功（`F0001`）；分配到隔间后状态 `calling`；
- 持票重复取号 → **400**；扫码入场成功 → 隔间 `occupied` 且 `is_simulated=False`；
- 入场后 `my_ticket` → **`status=using`（新契约）**；
- 重复入场 → **400**；使用中再次取号 → **400**；
- 扫码离场成功 → 隔间释放为 `idle`、`my_ticket` → `no_ticket`；**离场后可再次取号**（`F0002`）；
- 取消自己票号成功且释放隔间；**越权取消他人票号 → 403**；入场不存在隔间 → **404**；离场非本人使用的隔间 → **400**。

> 类别覆盖：**取号 / 排队 / 预留 / 入场 / 使用中 / 离场 / 释放 / 再取号 / 取消 / 重复入场 / 重复离场 / 非法隔间 / 越权**全部命中。

---

## 3. B. 新离场契约（15/15 PASS）

| 检查 | 结果 | 证据 |
|---|---|---|
| 响应字段完整（`duration_seconds/is_valid/is_simulated/avg_water_temp`） | PASS | `missing=[]` |
| `duration_seconds` 为后端权威整数秒 | PASS | `duration=1` |
| 短时长 → `is_valid=False` | PASS | `False` |
| 真实扫码 `is_simulated=False` | PASS | — |
| `avg_water_temp` ∈ 37~45 | PASS | `t=40.8` |
| 后端按入场时间计算时长（篡改 `checkin_at`=200s 前） | PASS | `duration=200` |
| 时长 ≥120s → `is_valid=True` | PASS | `True` |
| `avg_water_temp == (入场读数+当前读数)/2` | PASS | `got=41.0 exp=41.0` |
| 缺失入场记录 → 离场成功且 `is_valid=False` | PASS | `duration=0` |
| 重复离场幂等（不新增使用记录） | PASS | `records 5→6→6` |
| 首次离场写入 1 条真实使用记录 | PASS | `delta=1` |
| 使用记录含 `is_valid/is_simulated=False/duration_seconds` | PASS | — |
| 离场不存在隔间 → 404 | PASS | — |
| 未登录离场 → 401 | PASS | — |
| 旧接口 `/queue/checkout` 不存在（统一状态机） | PASS | `sc=404` |

---

## 4. C. 前端兼容性（3/3 PASS）

- **构建**：`vue-tsc -b && vite build` → `✓ built in 1.79s`，`EXIT=0`（TypeScript 类型检查通过）。
- **静态契约**：`scan_checkout` / `scan_checkin` / `my_ticket` / `queue` 路径 + `CheckoutResultDto` 字段 + `using` 状态 → 全部一致。
- **浏览器实测**：**无浏览器自动化能力，未执行真实页面操作，未将静态检查冒充浏览器实测**。人工验收清单见 `results/algorithm_final_integration/frontend_manual_acceptance.json`（8 项，见 `docs/algorithm_phase1_9b_report.md` §7）。

---

## 5. D. 仿真隔离（19/19 PASS）

真实测试用户与仿真用户并存场景：

- 普通用户调用 `/sim/start|stop|trigger-peak|reset|status` → **全部 403**（管理员鉴权生效）；
- 构造**满占用**（真实用户占满全部空闲隔间）后，排队用户正确进入队列，未被立即分配；
- 管理员 `/sim/start` 成功（轮询确认 `running=True`）；
- **真实用户占用未被仿真覆盖**（仍 `occupied` / `is_simulated=False`），`used_seconds` 由仿真持续累计，**真实用户绑定未被误删**（`user:x:using_stall` / `stall:x:user` 均在）；
- **真实排队票号未被仿真清空**（仍在队列或被合法补位）；
- 仿真占用标记 `is_simulated=True`（幽灵用户，无真实绑定）；
- **使用记录区分 `is_simulated`**（真实 6 / 仿真 0，来源不混淆）；
- 高峰演示 `/sim/trigger-peak` **正常返回**（`occupied=11`）；
- **`stop/reset` 生命周期正常**，重置后队列清空。

> 结论：仿真与真实业务用户**互不干扰**；影子预测与等待时间标签**来源正确**。

---

## 6. E. 算法影子链路（15/15 PASS）

| 检查 | 结果 | 证据 |
|---|---|---|
| `off` 模式未启动任何推理进程（shadow 启动前） | PASS | `workers=[]` |
| `off` 模式 `/predict` 用户可见值 == 原 MVP 口径 | PASS | — |
| `off` 模式未产生影子日志 | PASS | — |
| `shadow` 模式拉起独立推理进程（预热） | PASS | `workers=[7828]` |
| `shadow` 用户可见 `/predict` 与原 MVP **完全一致** | PASS | — |
| 同一快照下生成影子预测记录 | PASS | — |
| 影子快照与 `/predict` 响应**同源**（queue/free 一致） | PASS | `rec=(0.0,15.0) resp=(0,15)` |
| 影子记录 `data_source=test` | PASS | `test` |
| 影子选层为 `ml`（真实推理） | PASS | `ml` |
| 取号→核销产生 `served` 标签且可回溯到预测 | PASS | `label_kind=full_wait` |
| `served` 结果可回溯到对应取号预测 | PASS | — |
| v1.2.0 模型 SHA-256 与 manifest 一致 | PASS | 见下 |
| 推理进程被终止后核心业务仍可用 | PASS | — |
| 终止后 `/predict` 仍正常（不回退前端本地计时） | PASS | — |
| 服务自恢复（推理进程重新拉起） | PASS | `workers=[7836]` |

**模型 SHA-256 核对**（`model_manifest.json` 记录版本化文件名，实际以 canonical 文件名落盘，经 `canonical_alias` 反向解析）：

| 文件（manifest） | 实际文件 | 期望 SHA-256 | 实测 | 一致 |
|---|---|---|---|---|
| `wait_time_model_v1.2.0.pkl` | `wait_time_model.pkl` | `dc933389…cf87d` | 同 | ✅ |
| `anomaly_model_v1.2.0.pkl` | `anomaly_model.pkl` | `172ea85b…e0b242` | 同 | ✅ |

> 结论：**模型及运行契约未发生非预期变化**；`served` 标签关联机制在新版业务（`scan_checkin` 核销）下**保持完整**；worker 异常时主业务正常、可自恢复；日志 `data_source=test` 正确。

---

## 7. F. 性能与稳定性（7/7 PASS）

> **重要声明**：以下为**受控小样本**测试结果（单机、隔离环境），**不足以代表生产性能**，仅用于验证"无无限积压 / 无残留进程 / 影子不劣化主路径"的定性结论。

| 指标 | `off` | `shadow` |
|---|---|---|
| 请求数 / 完成 / 失败 | 120 / 120 / 0 | 120 / 120 / 0 |
| P50 | **0.353 ms** | **0.364 ms** |
| P95 | 0.463 ms | 0.424 ms |
| max | 0.488 ms | 0.512 ms |

- **容量内负载**（30 次 `/predict` < 有界队列上限 64）：**全部处理、零丢弃**（`preds+30 drops+0`）→ 证明无积压；
- **超容量突发**（140 次快速 `/predict`）：触发有界队列背压 → 丢弃 26、完成 149（`preds 83→149` 排空收敛）；
  - `submitted≈175 / completed=149 / dropped=26 / drop_rate=0.1486`；
  - 所有丢弃记录 `queue_size ≤ 64`（**从未超上限**），负载停止后**丢弃数收敛、队列排空**；
  - **fallback 数：0**（无降级，`fallback_reasons={}`）；
- **`shadow` 不显著劣化主路径**（P50 增幅 < 50%）：P50 基本持平；
- **后端关闭后无残留推理进程**：`residual_workers=[]`。

> 说明：F 段开始前**先等待影子运行期就绪**（前序故障注入会重启推理进程并重新加载模型，若不等就绪会把冷启动阻塞计入样本，污染结论）。突发流量下的**丢弃属设计内的背压保护**，非无限积压。

---

## 8. Git diff 与工作区状态

同 `docs/algorithm_phase1_9b_report.md` §10。要点：

- 分支 `test/algorithm-integration`，HEAD `67e0872`，稳定检查点 `5b84d62` 为祖先；标签未移动；
- 工作区 **15 个文件变更**（13 前端 + `main.py` + `simulator.py`），`+800 / -176`；
- 未跟踪：`scripts/verify_phase2b_regression.py`、`results/algorithm_final_integration/`；
- 本轮**未整体 merge、未 pull/push、未自动 cherry-pick、未 reset --hard、未替换模型、未重训练、未全量覆盖运行环境、未操作业务 Redis、未启用 active**；**新增业务代码暂不自动提交**。

---

## 9. 受控测试结果产物

`results/algorithm_final_integration/`：

| 文件 | 内容 |
|---|---|
| `phase2b_regression_summary.json` | 80 项检查 + 门禁 + 指标汇总 |
| `gate_results.json` | S1–S8 + G2/G3/G4/G7 门禁结果 |
| `frontend_build.log` | 前端构建与类型检查日志（`EXIT=0`） |
| `frontend_manual_acceptance.json` | 人工浏览器验收清单（8 项） |
| `phase2b_run.log` | 完整运行日志 |
| `logs/shadow.jsonl` | 隔离影子预测/结果/丢弃结构化日志（`data_source=test`） |

---

## 10. 测试通过率与失败明细

- **通过率：80/80 = 100%**；**失败明细：无**。
- 执行过程中曾出现的 3 类**测试脚本**缺陷已修复（均非业务代码缺陷）：
  1. 模型 SHA 文件名解析：manifest 记录版本化名、实盘为 canonical 名 → 改为 `canonical_alias` **反向**解析；
  2. `off` 模式"无推理进程"检查在 shadow 启动后执行导致误判 → 移至 **shadow 启动前**断言；
  3. 仿真启动 `running` 瞬时断言失败 → 改为**轮询** `/sim/status` 至就绪；
  4. F 段性能样本被前序故障注入的冷启动污染 → 新增**运行期预热**与**容量内/超容量**两段式背压验证。

---

## 11. 尚存风险与人工确认事项

| # | 风险 / 事项 | 处置 |
|---|---|---|
| 1 | 无浏览器实测，前端仅静态核对 + 构建 | 按人工验收清单（8 项）执行 |
| 2 | 性能为受控小样本，非生产证据 | 汇报中明确标注，不得夸大 |
| 3 | 突发下存在设计内丢弃（背压保护） | 属预期；`queue_size` 从未超上限 |
| 4 | P2 项（`trigger_peak` 大规模改造、`data_generator` v2、异常检测/跨区域推荐）延期 | 不影响 P0/P1 交付 |
| 5 | 业务代码未提交 | 等待人工验收后统一固化 |

**下一步**：按 §11 执行边界，**完成 Phase 2B 后暂停**，提交最终验收报告，等待人工审批；**不自动进入 Phase 3、不启用 active 模式**。
