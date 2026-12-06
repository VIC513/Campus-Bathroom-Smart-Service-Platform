# Phase 1.9B 最终版本集成报告（统一离场契约 · 最新前端接入 · 后端增强定向移植）

> 归属：算法集成 · 阶段：Phase 1.9B · 日期：2026-12-06
> 冻结基线：分支 `test/algorithm-integration` · 稳定检查点 `5b84d62` · algorithm `a26b495` · backend `6474b2e` · frontend `ae36252` · 模型 `v1.2.0`
> 集成前实际 HEAD：`dcda6c3`（审查报告提交后为 `67e0872`）
> 结论：**P0 全部完成（G1/G2/G3/G7 达成）；P1 关键项已安全落地（G4 达成）；P2 按计划延期；未启用 active 模式，未操作业务 Redis。**

---

## 1. 实际集成的来源 commit 与文件

| 模块 | 固定来源 | 集成方式 | 集成文件 |
|---|---|---|---|
| algorithm | `a26b495`（tree == `d4f7e41`） | **不重复迁移**，保留现有 `algorithms/v1.2.0/` 全量架构 | 无代码改动 |
| frontend | `ae36252`（`origin/frontend`） | 以 `ae36252` 为基线，仅叠加本地必要联调补丁 | `frontend/` 13 文件 |
| backend / 后端增强 | `6474b2e` | **定向移植**（不整体合并） | `simulator.py`、`main.py` |

**前端集成后的差异核对**（工作区 vs `origin/frontend` = `ae36252`）：

```
frontend/src/api/index.ts        | 4 ++--
frontend/src/stores/bathhouse.ts | 4 ++++
2 files changed, 6 insertions(+), 2 deletions(-)
```

即：前端 13 个变更文件中，**11 个与 `ae36252` 完全一致**；仅 2 个文件包含本地必要补丁（`using` 状态缺口），其余为 `ae36252` 原生实现。

> `algorithm` 之所以"零改动"：`a26b495` 与 `d4f7e41` 的 tree 完全一致（空提交），故保留既有 v1.2.0 模型 / 特征 / 独立推理环境 / IPC 架构，不重复 Phase 1.7/1.8 全量验证（仅执行必要的模型加载 / 推理 / IPC smoke test）。

### 1.1 本地 `main.py` 的定向改动（相对集成前 HEAD，+105 行）

1. **导入**：`from simulator import (simulator, SIM_CONFIG, record_usage, next_water_temp, WATER_TEMP_BASE, MIN_VALID_USAGE_SECONDS)`。
2. `init_stalls()`：隔间新增 `water_temp`（仿真值，围绕 `WATER_TEMP_BASE=41.0` 小幅波动）与 `is_simulated`。
3. `/stats` 与 `/admin/pending`：补充 `avg_water_temp`、`queue_length`。
4. `get_my_ticket`：新增 **`status="using"`** 分支（已扫码入场、票号已消费时，排队页据此显示"使用中"，避免重复取号）。
5. `cancel_queue`：新增**归属校验**（非本人票号且非管理员 → `403`）。
6. `scan_checkin`：真实扫码入场时记录 **`checkin_at` 与入场水温 `checkin_water_temp`**（`ex=7200`），标记 `is_simulated=False`；核销后 `_shadow_resolve(my_ticket, "served")` 回填影子标签。
7. `scan_checkout`：**权威离场时长计算 + `record_usage` + 返回扩展字段**（详见 §3）。

### 1.2 本地 `simulator.py` 的定向改动（相对集成前 HEAD，+206 行）

- 以 **`ae36252` 自带 `simulator.py`** 为基础（提供 `next_water_temp` / `record_usage` / `MIN_VALID_USAGE_SECONDS`，供离场契约使用）；
- 定向移植 **`6474b2e` 的"仿真隔离"语义**（三条铁律 + 幽灵用户判定，详见 §5）。

---

## 2. 保留、修改及延期的功能

### 2.1 保留（原样不动的算法架构，§7）

`algorithms/v1.2.0/`、`algo_service.py`、`algo_runtime/`、`algo_shadow.py`、模型及 SHA-256、独立推理环境、IPC 协议与 worker 生命周期、`off`/`shadow` 模式、有界任务队列、故障隔离与规则回退、预测特征快照、预测日志与标签关联机制——**全部保留**。

### 2.2 修改（P0 必做）

| 项 | 文件 | 说明 |
|---|---|---|
| 统一离场契约 | `main.py::scan_checkout` | `/queue/scan_checkout` + `duration_seconds` 为权威字段 |
| 入场时间记录 | `main.py::scan_checkin` | `checkin_at` / `checkin_water_temp`（Redis `stall:{id}:checkin_at`） |
| `using` 状态 | `main.py::get_my_ticket` + 前端 2 文件 | 补齐前端实际依赖的 `using` |
| 归属校验 | `main.py::cancel_queue` | 越权取消 → 403 |
| 水温仿真 | `simulator.py`、`main.py` | `next_water_temp` / `record_usage`（**仿真值，非真实传感器**） |
| 仿真隔离 | `simulator.py` | 三条铁律 + 幽灵用户 |
| 前端接入 | `frontend/` | 以 `ae36252` 为基线 |

### 2.3 延期（P2，§6）

| 项 | 处置 | 理由 |
|---|---|---|
| `trigger_peak` 全占用 / 假票机制大规模调整 | **延期** | 非 P0 依赖；保留原有高峰演示功能 |
| `data_generator` v2 | **延期** | 与本轮业务闭环无依赖 |
| `requirements` 全量重新锁定 | **延期** | 运行环境保持不变（模型 SHA 一致，无重训/重装需求） |
| 非必要架构重构 / 性能优化 | **延期** | 遵循"最小必要集成" |
| 异常检测 / 跨区域推荐接入正式业务 | **不接入** | 未具备正式接入条件；不新增伪造生产 API、不伪造实时水流数据、不写死区域数据冒充推荐 |

---

## 3. 离场契约最终定义（G2 权威口径）

**接口**：`POST /queue/scan_checkout`（请求体 `ScanRequest{stall_id}`，需 JWT）。**旧接口 `/queue/checkout` 不保留**（实测返回 `404`），避免维护两套离场状态机。

**响应字段**（以后端实际实现为权威）：

| 字段 | 类型 | 单位 | 语义 |
|---|---|---|---|
| `message` | string | — | 提示文案 |
| `stall_id` | string | — | 隔间号 |
| `status` | string | — | 固定 `"success"` |
| `duration_seconds` | int | 秒 | **后端权威离场时长** = `int(now - checkin_at)`；缺失 `checkin_at` 时回退 `used_seconds` |
| `is_valid` | bool | — | `duration_seconds >= MIN_VALID_USAGE_SECONDS(120)` |
| `is_simulated` | bool | — | 真实扫码固定 `False` |
| `avg_water_temp` | float | ℃ | `(入场读数 + 当前读数)/2`，**仿真水温**（非真实传感器） |

**关键约束落实**：

1. 离场时长**一律由后端权威时间计算**，前端 `ScanView.vue` 直接消费 `checkout.duration_seconds / is_valid / avg_water_temp`，**不接受前端本地计时冒充**。
2. `checkin_at`（`stall:{id}:checkin_at`）是**唯一权威入场时间**；旧字段 `assign_time` 仅保留展示，不参与时长计算，避免两套时间口径不一致。
3. 无 `checkin_at`（如仿真器释放或异常路径）时，`duration_seconds=0 / is_valid=False`，**不伪造有效样本**；仅存在于真实入场记录时才写 `usage:records`。
4. **幂等性**：重复离场不新增使用记录（`usage:records` 长度不变），仅清理残留绑定；隔间已释放时返回成功。
5. **水温口径**：全链路 `water_temp` / `avg_water_temp` 明确为**仿真值**；`is_simulated` 区分真实/仿真来源，仿真绝不冒充真实传感器采集。

**验证（Phase 2B §B，14/14 PASS）**：字段完整性、权威整数秒、短时长 `is_valid=False`、篡改 `checkin_at` 为 200s 前 → `duration>=200 & is_valid=True`、`avg==(入场+当前)/2`、缺失入场记录回退、重复离场幂等、非法请求 `404/401`、旧接口不存在（`404`）。

---

## 4. 冲突解决方案

采用**"本地联调主干 + 定向补丁移植"**，全程未整体合并任何分支。

| 冲突点 | 解决方式 |
|---|---|
| `frontend` 分支自带 `main.py` 与本仓库算法集成 `main.py` | **不整体覆盖**；仅从 `ae36252` 的离场实现与 `6474b2e` 的隔离语义中定向提取逻辑，手工并入本地 `main.py` |
| `simulator.py`：`ae36252`（水温/使用记录）vs `6474b2e`（隔离铁律） | 以 `ae36252` 为骨架，逐项移植 `6474b2e` 隔离语义；**逐条差异审查**后合并，未整体覆盖 |
| 前端 `MyTicketDto.status` 缺 `using` | 在前端本地补丁中为 union 增补 `'using'`，并在 `applyMyTicketDto` 增加 `using` 分支，使票号被核销后不再残留"叫号"态 |
| 离场接口两套实现风险 | **只保留 `/queue/scan_checkout`**，不保留 `/queue/checkout`，杜绝双状态机 |
| 时间字段 `checkin_at` vs `assign_time` | 明确 `checkin_at` 为权威入场时间，`assign_time` 降级为展示 |

---

## 5. 仿真隔离策略（P1，源自 `6474b2e`）

`simulator.py` 主循环落实**三条铁律** + **幽灵用户**判定：

- **铁律 1（真实占用不被覆盖）**：`status==occupied and is_simulated is False` 的真实用户隔间，仿真器**绝不按仿真时长释放**，仅累加 `used_seconds` 供展示；仅当异常超时（`REAL_OCCUPY_FALLBACK_SECONDS=7200`）才兜底释放并落 `is_simulated=False` 记录。
- **铁律 2（真实工单定时修复）**：真实用户报修/清理（带 `fault_time`）由仿真器定时接管修复（`REPAIR_TIME_SECONDS=30`），不影响管理员演示用的批量维修。
- **铁律 3（幽灵假人隔离）**：空闲隔间由仿真器制造**幽灵占用（`is_simulated=True`）**，幽灵用户**不产生真实等待标签**，也不占用真实用户绑定；释放时经 `_clear_user_binding()` 清理绑定，避免"使用中"锁死真实用户。

**隔离要点**：仿真不会覆盖真实占用、不会误删真实队列/用户绑定、幽灵用户不产生错误的真实等待标签；`record_usage` 以 `is_simulated` 区分真实/仿真样本；`/sim/start|stop|trigger-peak|reset|status` 受**管理员鉴权**保护（普通用户一律 `403`）。

**验证（Phase 2B §D，22/22 PASS）**：普通用户越权 `403`；满占用下排队；管理员启动仿真 `running` 置位；真实占用/`used_seconds`/绑定/排队票号均未被仿真破坏；使用记录区分 `is_simulated`；高峰演示正常；`stop/reset` 生命周期与权限正常。

---

## 6. 集成自检（Phase 1.9B 门禁）

| 检查 | 结果 |
|---|---|
| `main.py` / `simulator.py` AST 语法校验 | **PASS** |
| `simulator` 模块导入（`record_usage` / `next_water_temp` 可解析） | **PASS** |
| v1.2.0 模型 SHA-256 与 `model_manifest.json` 一致 | **PASS**（`wait_time_model.pkl`=`dc933389…cf87d`；`anomaly_model.pkl`=`172ea85b…e0b242`） |
| 影子挂钩点保留（`_shadow_submit_predict` / `_shadow_submit_join` / `_shadow_resolve`） | **PASS**（`scan_checkin` → `served`；`cancel_queue` → `cancelled`） |
| 未启用 active 模式（默认 `ALGO_MODE=off`） | **PASS** |
| 未操作业务 Redis（集成自检不触及 6379/DB0） | **PASS** |

---

## 7. 前端构建与浏览器验收情况

- **构建**：`vue-tsc -b && vite build` → `✓ built in 1.79s`，`EXIT=0`（日志：`results/algorithm_final_integration/frontend_build.log`）。**TypeScript 类型检查通过**。
- **静态契约核对**：前端 API 路径（`scan_checkout` / `scan_checkin` / `my_ticket` / `queue`）、`CheckoutResultDto` 字段（`duration_seconds` / `is_valid` / `avg_water_temp`）、`using` 状态均与后端一致。
- **浏览器实测**：本轮**无浏览器自动化能力**，**未将静态检查冒充浏览器实测**。需人工完成的验收清单见 `results/algorithm_final_integration/frontend_manual_acceptance.json`（8 项，摘录）：
  1. 登录/注册（真实 JWT，401 跳登录页）；
  2. 实时隔间状态（`/stalls` + `/ws/stalls`）；
  3. 取号/排队/取消 + 5 秒 `my_ticket` 轮询；
  4. 扫码入场（`/queue/scan_checkin`）；
  5. 使用中与扫码离场（`/queue/scan_checkout`，展示后端权威时长与水温）；
  6. **写操作失败必须显式报错，不得静默回退 mock 冒充成功**；
  7. 水温/等待时间展示；
  8. 历史报告使用后端 `duration_seconds` / `is_valid`。

---

## 8. 影子模式回归结果

详见 `docs/algorithm_phase2b_report.md` §E。摘要：`off` 模式无额外推理进程与日志、用户可见值 == 原 MVP 口径；`shadow` 模式用户可见语义不变、同快照生成影子预测、`data_source=test`、`prediction_layer=ml`、`served` 标签可回溯；模型 SHA 与 manifest 一致；推理进程被终止后主业务正常且可自恢复。**本轮未启用 `active` 模式。**

---

## 9. Phase 3 剩余待办

1. **浏览器实测验收**：按 §7 清单在真实前后端联调环境下逐项人工验证（尤其"写操作失败显式提示 / 不静默回退 mock"）。
2. **前后端联调启动**：以 `vite` proxy（`/api` → `localhost:8000`）启动前端，与本地 `main.py` 对接；确认 `frontend/dist` 之外无遗漏字段。
3. **正式固化**：人工验收通过后统一提交本轮业务代码（§11：暂无自动提交）。
4. **`active` 模式灰度**：需新的审批与独立门禁（含真实流量回放、预测对比、回滚预案），本轮不启动。
5. **P2 项评估**：`trigger_peak` 全占用/假票机制、`data_generator` v2、异常检测与跨区域推荐的**正式接入条件**评估。
6. **部署环境对齐**：`.venv-algo` 独立推理环境与生产运行时的依赖锁定策略。

---

## 10. Git diff 与工作区状态

**分支/基线**：

```
当前分支：test/algorithm-integration
HEAD：67e0872 docs(integration): add final delivery incremental review
历史：dcda6c3 → 5b84d62（稳定业务检查点，为祖先）
稳定标签（未移动）：algo-v12-verified-20261201 / algo-v12-shadow-verified-20261201 /
                    algo-v12-runtime-verified-20261201 / algo-phase1-verified-20261124 /
                    mvp-baseline-20261122
```

**工作区变更（未提交）**：

```
 main.py                                       | 105 +++++++++++++++-
 simulator.py                                  | 206 +++++++++++++++++++-----
 frontend/src/api/index.ts                     | 169 ++++++++++++---------
 frontend/src/stores/bathhouse.ts              |  96 +++++++++++----
 frontend/src/types/index.ts                   |  38 ++++-
 frontend/src/views/*.vue (AdminView/BathReportsView/DashboardView/HomeView/QueueView/ScanView) …
 frontend/src/{mock/data.ts, socket/index.ts, stores/user.ts, utils/bathHistory.ts}
 15 files changed, 800 insertions(+), 176 deletions(-)

未跟踪：
  scripts/verify_phase2b_regression.py
  results/algorithm_final_integration/
```

**提交限制遵守情况**：本轮**未整体 merge、未 pull/push、未自动 cherry-pick、未 reset --hard、未替换模型、未重训、未全量覆盖运行环境、未操作业务 Redis、未启用 active**；新增业务代码**暂不自动提交**，等待人工验收。

---

## 11. 尚存风险及人工确认事项

| # | 风险 / 事项 | 影响 | 处置建议 |
|---|---|---|---|
| 1 | 无浏览器实测，前端交互仅静态核对 | 中 | 人工按 §7 清单验收 |
| 2 | `avg_water_temp` 为**仿真值** | 低 | 汇报中须标注"仿真"，不得表述为真实传感器数据 |
| 3 | 无真实 `checkin_at` 时 `duration=0/is_valid=False` | 低 | 属预期语义；避免当作真实有效样本 |
| 4 | 旧接口 `/queue/checkout` 已移除 | 低 | 若有外部依赖需另行沟通（当前前端未调用） |
| 5 | P2 项（trigger_peak 大规模改造等）延期 | 低 | 不影响 P0 闭环 |

**需人工确认**：① 浏览器端到端验收；② 是否保留 `/queue/checkout` 兼容层（当前判定为不保留）；③ 是否固化本轮 15 个业务文件变更。
