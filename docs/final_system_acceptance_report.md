# 最终系统验收报告

> 归属：算法集成 · 阶段：Phase 4（最终系统验收、版本冻结与交付准备）· 日期：2026-12-06
> 冻结基线：分支 `test/algorithm-integration` · 检查点 `00c3428`（+ P0 修复）· algorithm source `d4f7e41` · 模型 `v1.2.0`
> 最终人工验收标签：`final-delivery-manual-verified-20261206`
> 关联：`docs/algorithm_phase3_report.md`（Phase 3 详细验收）、`docs/algorithm_active_mode_contract.md`（对外契约）、`docs/final_demo_runbook.md`（演示与人工复验 Runbook）
> 结构化结果：`results/final_acceptance/`、`results/algorithm_active_integration/`

---

## 1. 系统最终架构

```
┌──────────────────────────┐        HTTP(/api, /ws)         ┌─────────────────────────────┐
│  Vue 3 + Vite 前端 (5173) │ ───────────────────────────▶  │  FastAPI 后端 main.py (8000) │
│  首页/排队/浴室/报告/管理  │ ◀───────────────────────────  │  - 认证 JWT / 排队 / 隔间     │
└──────────────────────────┘                                │  - WebSocket 广播            │
                                                            │  - _predict_user_visible     │
                                                            └───────────┬─────────────────┘
                                                                        │ 唯一预测入口
                                                            ┌───────────▼─────────────────┐
                                                            │ algo_shadow.predict_user_    │
                                                            │ visible (off/shadow/active)  │
                                                            └───────────┬─────────────────┘
                                                    ┌───────────────────┼────────────────────┐
                                  ┌─────────────────▼───┐      ┌────────▼─────────┐  ┌───────▼────────┐
                                  │ Redis (唯一数据源)   │      │ algo_service.py  │  │ simulator.py   │
                                  │ 队列/隔间/票号/反馈  │      │ 适配层 + 降级     │  │ 水温/使用记录   │
                                  └─────────────────────┘      └────────┬─────────┘  └────────────────┘
                                                                        │ IPC v1.0 (JSON-over-stdio)
                                                            ┌───────────▼─────────────────┐
                                                            │ algo_runtime (独立推理进程)  │
                                                            │ .venv-algo + LightGBM v1.2.0 │
                                                            └─────────────────────────────┘
```

- 主进程（主 `.venv`）**不导入** ML 库（`lightgbm` 不存在）；推理仅在独立 `.venv-algo` 子进程中进行。
- 前端 `vite.config.ts` 将 `/api`、`/ws` 代理到 `http://localhost:8000`。

---

## 2. 模块职责

| 模块 | 职责 | 关键约束 |
|---|---|---|
| 前端（Vue 3 + Vite） | 登录/注册、实时隔间、取号/取消、扫码入场/离场、等待时间与水温展示、历史报告、管理员仿真 | 统一消费 `wait_minutes`（分钟），无本地硬编码口径 |
| 后端 `main.py`（FastAPI） | 认证（JWT）、排队（Redis List FIFO）、隔间状态机、扫码、仿真控制、WebSocket 广播、**用户可见预测统一入口 `_predict_user_visible`** | 单文件后端；同步端点走线程池，不阻塞事件循环 |
| Redis | **唯一数据源**：`queue:female`、隔间快照、票号映射、用户票锁、反馈 | 业务 6379；测试隔离 6399 |
| `simulator.py` | 实时仿真：使用中时长推进、水温（仿真值）、使用记录（`MIN_VALID_USAGE_SECONDS=120`） | `avg_duration_seconds=1130`，`tick_seconds=5`，无倍速 |
| 算法模块 `algo_shadow.py` / `algo_service.py` / `algo_runtime/` | 用户可见预测统一入口、三层预测（rule→statistical→ML）、有界推理与降级、可服务状态判定、预测日志 | 不重构 IPC；模型 v1.2.0 冻结 |

---

## 3. 最终业务闭环

`登录 → 取号（可立即分配 / 进入排队）→ 叫号 → 扫码入场（using）→ 扫码离场（隔间释放 + 写入使用记录）→ 复核 my_ticket=no_ticket → 可再次取号`；
旁路：取消排队、超时作废、越权拒绝、重复取号/入场拒绝、管理员维修/清理/仿真。
（G5 覆盖，全部 PASS；Phase 2B 回归 80/80 PASS。）

---

## 4. ML 预测调用链

所有产生/展示等待时间处收敛到 `algo_shadow.predict_user_visible(...)`：

| 位置 | trigger | record | 语义 |
|---|---|---|---|
| `GET /predict` | `predict` | 是 | 当前队首等待 |
| `POST /queue` 立即分配 | `queue_join` | 是 | 首次等待固定 0.0 |
| `POST /queue` 进入排队 | `queue_join` | 是 | 首次等待（`snap_queue` 不含当前用户） |
| `GET /queue/my_ticket` | `ticket_poll` | 否 | 剩余等待（`ahead=position-1`） |

保证：特征快照同源、单位统一（分钟）、首次/剩余区分且不重复计入、不改 FIFO 与权限。
`WebSocket /ws/stalls` 仅推送隔间快照，不含等待预测。

---

## 5. Off / Shadow / Active 模式

| 模式 | worker | 用户可见值 | 用户可见响应行为 | 日志 |
|---|---|---|---|---|
| `off` | 不启动 | 原 MVP 规则 | 纯规则 | 不写 |
| `shadow` | 启动 | 原 MVP 规则（对用户不变） | 纯规则，ML 后台对照 | 写 |
| `active` | 启动 | ML（正常）/ v12_rule（降级）/ 不可服务 | 正式 ML，故障有界降级 | 写 |

配置优先级：`ALGO_MODE`（显式）→ `ALGO_ENABLED` 推导 → 默认 `off`。导入/启动**不自动启用** active。

---

## 6. 故障降级与不可服务处理

- **降级矩阵**：缺解释器→`process_unavailable`；超时→`inference_timeout`；崩溃/协议异常→`inference_error`；非有限输出→`invalid_model_output`；容量不足→有界排队超时降级；全部不可服务→`unavailable`。合法请求一律返回模型/降级/不可服务之一，**绝不丢弃**。
- **非法输入**：抛 `AlgoInputError`，不降级、不伪装。
- **不可服务 A/B/C**：A 有 idle；B 无 idle 但有 occupied/reserved/cleaning（有限等待）；C 仅 fault（`unavailable=true`，`wait_minutes=null`）。
- **有界性**：`max_inflight=4`、`request_timeout_s=5.0`、`queue_timeout_s=5.0`、`max_restarts=3`（退避）。
（详见 `docs/algorithm_active_mode_contract.md`。）

---

## 7. 四种预测方法实验对照（受控仿真，固定种子）

数据源 `simulation`（**非真实校园实测**，亦非高速演示）；标签=入队到分配到隔间的真实等待（分钟）。

| 场景(ρ) | 有效标签 | 删失(%) | MVP MAE | v12 MAE | stat MAE | **ML MAE** | ML RMSE | ML Bias |
|---|---|---|---|---|---|---|---|---|
| low (0.5) | 201 | 0 (0%) | 0.8823 | 0.0635 | 0.1411 | **0.0483** | 0.2308 | -0.0188 |
| mid (0.9) | 301 | 11 (3.53%) | 7.2391 | 0.4103 | 0.3958 | **0.3273** | 0.7864 | -0.1932 |
| high (1.3) | 359 | 126 (25.98%) | 71.4638 | 3.1445 | 1.8497 | **1.0936** | 1.4528 | 0.0076 |

**ML 相对各基线 MAE 改善比例**：

| 场景 | vs MVP rule | vs v1.2.0 rule | vs statistical |
|---|---|---|---|
| low | 94.5% | 23.9% | 65.8% |
| mid | 95.5% | 20.2% | 17.3% |
| high | 98.5% | 65.2% | 40.9% |

单位：MAE/RMSE/Bias 均为**分钟**。合计有效标签 **861**（远超此前 12 个）。ML 在三档负载均最优、无退化。

**删失说明**：未完成等待（FIFO 队首等待超过 `MAX_WAIT_TOLERANCE_S=360s`）计为**删失**，绝不计为 0 等待；仿真未建模「用户主动取消/放弃」（该场景由运行期日志 `resolve(outcome∈served/cancelled/abandoned/timeout/incomplete)` 单独标注，仅 `served` 提供等待标签）。

---

## 8. 自动化验收结果

| 项 | 结果 |
|---|---|
| `scripts/verify_phase3_active.py` | **76/76 PASS**；门禁 G1–G8 全 PASS |
| `verify_phase2b_regression.py` | **80/80 PASS** |
| `scripts/verify_p0_checkout_flow.py`（P0 离场链路隔离回归，off+active） | **42/42 PASS**（各 21 项） |
| 前端单元测试 `npm run test:unit`（`node --test`） | **20/20 PASS** |
| 前端 `vue-tsc -b && vite build` | EXIT=0（生产构建成功） |
| 模型 SHA | 两模型 SHA 不变 |
| 隔离 | 6399/6391≠6379；无残留进程；无敏感信息；无非预期文件 |

---

## 9. 人工验收结果（最终：52/52 PASS）

- **执行者**：用户本人于浏览器中亲自操作（非代理/自动化脚本）。日期：**2026-12-06**。
- **结果**：**52/52 PASS，无补充缺陷**。`evidence_source=user_manual_acceptance`；结构化记录见 `results/final_acceptance/final_manual_acceptance.json`。

| 阶段 | 名称 | 通过/总数 |
|---|---|---|
| A | 环境启动 | 4/4 PASS |
| B | 基础业务 | 8/8 PASS |
| C | 使用闭环 | 15/15 PASS |
| D | 管理员与仿真 | 6/6 PASS |
| E | ML 算法接入 | 6/6 PASS |
| F | 异常与容错 | 8/8 PASS |
| G | 回滚与恢复 | 5/5 PASS |
| **合计** | | **52/52 PASS** |

### 9.1 P0 缺陷修复与关闭

| 项 | 内容 |
|---|---|
| 缺陷 | 使用完成按钮缺失（使用中页面仅剩「提交报修」，阻断完整业务闭环），列为 P0 |
| 根因 | 取号/预约后后端置隔间为 `reserved`、`my_ticket=calling`（前端显示「使用中」）；旧 `ScanView` 结果卡片仅以本地 `session`（扫码入场后才建立）判定「本人在用」，导致「本人已分配/已使用」的隔间回落至仅报修分支，缺少入场/使用完成操作 |
| 状态区别 | `calling`/`reserved`＝本人**已分配、待扫码入场**；`using`/`occupied`＝本人**已核销、使用中**。二者需分别映射为「入场使用」与「使用完成」按钮 |
| 修复 | 引入后端权威状态 `GET /queue/my_ticket`（`resolveMyOwnership`）为单一事实来源；结果卡片按四分支渲染；使用中面板补「使用完成 + 提交报修」双按钮；新增纯函数 `stallOwnership.ts` 与回归测试 |
| 修复文件 | `frontend/src/views/ScanView.vue`、`frontend/src/utils/stallOwnership.ts`、`frontend/tests/stallOwnership.test.ts`、`frontend/package.json`、`scripts/verify_p0_checkout_flow.py` |
| 关闭 | **已通过用户人工复验，2026-12-06 正式关闭**（`closed_by=user_manual_reverification`） |

> 该缺陷为**前端状态映射/按钮渲染**问题，**非算法接入引入**（对比算法接入前后 `ScanView.vue` 未变）。

---

## 10. Git 版本与回滚检查点

- 分支 `test/algorithm-integration`；最终基线 `00c3428` + P0 修复。
- **最终交付标签**：`final-delivery-manual-verified-20261206`（annotated，指向本次交付提交）。
- 回滚点：`2fbd076`（Phase 3 之前的稳定点，保留不动）。
- 历史标签（含 `algo-*`、`mvp-baseline-*`、`final-delivery-shadow-verified-20261206` 等共 7 个）保持原指向不变，未覆盖、未移动。
- 未 push、未 merge、未删除任何分支（本次仅授权本地冻结）。

---

## 11. 已实现功能与延期功能

**已实现**
- 三种运行模式 off/shadow/active 与 active 正式 ML 预测接入。
- 统一用户可见预测调用链（/predict、取号响应、my_ticket）。
- 完整使用闭环：取号/分配 → 扫码入场（`occupied`/`using`）→ 使用完成（离场）→ 隔间释放，含 P0 按钮渲染修复。
- 有界推理、故障降级、不可服务 A/B/C 契约。
- 预测日志（含特征快照、层、模型 SHA、延迟、data_source）。
- 受控仿真四层评价（MVP/v12/statistical/ML）。
- 前端统一等待时间展示与不可服务提示。

**延期 / 未接入**
- 异常检测：**离线验证模块，未接入正式告警**。
- 跨区域推荐：**演示或待开发模块，未接入真实跨区域业务**。
- 水温、浴室负载：**来自仿真**，非真实传感器实测。
- 真实业务等待标签积累与生产化运行期参数校准（Phase 4 之后）。

---

## 12. 已知局限

- 仿真评价为**受控仿真**结果，**不等同真实校园实测**；high 场景删失 25.98% 存在幸存偏差。
- 超容量下 P50≈2.4s（有界降级，非生产性能证据）；worker 崩溃恢复单次≈4.7s（<5s 预算，预热避免常态冷启动）。
- 仿真未建模用户主动取消/放弃。

---

## 13. 最终演示操作流程（摘要）

详见 `docs/final_demo_runbook.md`。要点：隔离 Redis(6390) → `ALGO_MODE=active` 后端(8000) → 前端(5173) → 管理员高峰仿真 → `/predict` 查看 `prediction_layer` → `/admin/maintenance-all` 演示 C 不可服务 → 故障注入演示 v12_rule 降级 → 恢复 → 停止服务。

---

## 14. 项目启动及关闭命令

```bash
# 隔离 Redis（先创建临时目录，否则 redis-server 因目录不存在而启动失败）
mkdir -p /tmp/campus_bath_p4_redis
redis-server --port 6390 --save "" --appendonly no --dir /tmp/campus_bath_p4_redis --daemonize yes

# 后端（active）
cd /Users/vic/Campus-Bathroom-Smart-Service-Platform
JWT_SECRET="phase4-demo-secret-20261206" REDIS_HOST=127.0.0.1 REDIS_PORT=6390 REDIS_DB=0 \
ALGO_MODE=active ALGO_SHADOW_DATA_SOURCE=test ALGO_PYTHON="$PWD/.venv-algo/bin/python" \
.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8000

# 前端
cd frontend && npm run dev        # http://localhost:5173

# 关闭
#  Ctrl+C 停 uvicorn / vite；redis-cli -p 6390 shutdown nosave；rm -rf /tmp/campus_bath_p4_redis
```
