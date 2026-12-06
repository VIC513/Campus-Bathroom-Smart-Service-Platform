# Phase 1.9A 最终交付增量审查报告

- 报告日期：2026-12-06
- 审查阶段：Phase 1.9A 更新增量审查（最终交付前快速审查）
- 审查性质：**只读审查**（未执行 merge / pull / push / cherry-pick / reset，未修改业务代码，未替换模型，未操作业务 Redis）
- 审查范围：algorithm、backend、frontend 三个分支相较 12 月 1 日对照基线的增量
- 对照基线：Phase 1.9A 报告（commit dcda6c3）与 Phase 2A 冻结基线

---

## 1. 当前本地基线

| 项 | 值 | 说明 |
|---|---|---|
| 联调分支 | `test/algorithm-integration` | 与历史基线一致 |
| 上次本地 HEAD | `dcda6c3` | docs(integration): add Phase 1.9A incremental branch review |
| 工作区 | **干净**（`git status` 无输出） | 无未提交/未跟踪文件 |
| 稳定业务检查点 | `5b84d62` | feat(integration): connect v1.2.0 algorithm in shadow mode |
| 运行期架构检查点 | `a3ba038` | v1.2.0 runtime adapter + isolated IPC worker |
| 影子模式稳定标签 | `algo-v12-shadow-verified-20261201` → `5b84d62` | 未移动 |
| 已验证算法来源 | `d4f7e41` | tree `7fdb2418…` |
| 算法版本 | v1.2.0（7 特征） | 未改动 |
| 独立运行测试 | 102/102 PASS | 历史结论，本轮不重复 |
| 系统级测试 | 61/61 PASS | 历史结论，本轮不重复 |

标签清单（`git show-ref --tags`，均未移动）：

```
9b0bc5f…  refs/tags/algo-phase1-verified-20261124
a3ba038…  refs/tags/algo-v12-runtime-verified-20261201
466b0f5…  refs/tags/algo-v12-shadow-verified-20261201   → 5b84d62
d96023f…  refs/tags/algo-v12-verified-20261201
e080d26…  refs/tags/mvp-baseline-20261122
```

**基线核对结论：与历史基线完全一致，无差异，未执行任何 reset / 覆盖。**

---

## 2. 最新远程分支版本（固定 commit）

用户已手动完成 fetch，本轮不重复 fetch。远程跟踪引用实测：

| 分支 | 固定 commit | 提交时间 | 相较 12-01 对照 |
|---|---|---|---|
| origin/algorithm | `a26b495` | 2026-12-04 19:42 | d4f7e41 → a26b495 |
| origin/backend | `6474b2e` | 2026-12-03 18:16 | 15b362a → 6474b2e |
| origin/frontend | `ae36252` | 2026-12-04 10:21 | 13a837c → ae36252 |
| origin/integration | `d04966f` | 2026-11-22 17:47 | 无新增 |
| origin/main | `fda1a6f` | 2026-10-31 00:32 | 无新增 |

线性关系核验（`merge-base --is-ancestor`）：`d4f7e41 ⊆ a26b495`、`15b362a ⊆ 6474b2e`、`13a837c ⊆ ae36252` 均为**是**（无历史被重写 / 强制推送）。

> 提示：远程最新提交不等于组员正式交付版本。本轮的固定 commit 以用户指定为准；如组员另有最终交付 commit，需以人工确认为准。

---

## 3. 相较 12 月 1 日的新增提交

### 3.1 algorithm：`a26b495`（1 个 commit）

- commit：`a26b495` "Add files via upload"
- **`a26b495` 的 tree 与 `d4f7e41` 完全相同**（tree hash 均为 `7fdb24189b7178f72d0d7043c506d8e71af95e6b`），`git diff d4f7e41 a26b495` 为空。
- **结论：算法分支本轮无任何内容变化（空提交）。模型文件、SHA-256、特征定义、输入输出契约、规则回退、训练数据均未变。**

### 3.2 backend：`6474b2e`（1 个 squash commit）

- commit：`6474b2e` feat: 校园浴室智能调度后端演示版（排队闭环、仿真数据与测试）
- 变更规模：9 文件，+3378 / −533

### 3.3 frontend：`ae36252`（6 个 commit）

```
ae36252 fix: 修复会话恢复与预约状态，整理 README 与历史文档归档
6cef627 docs: 同步 v1.5.0 已知问题修复说明
491fd27 fix: 修复已知问题（写操作严格化、JWT 过期、取消归属校验、仿真器启动开关）
d76595f docs: 补充 v1.5.0 交付 commit 信息
6d5a726 feat: 完成 v1.5.0 前端交付与仿真隔离
cded6d4 docs: 新增 v1.4.0 交付说明
```

- 变更规模：26 文件，+1276 / −338（含 docs / pdf / docx 归档）

---

## 4. 新增及修改文件清单

### 4.1 algorithm（无变化）

无文件改动。

### 4.2 backend `15b362a → 6474b2e`

| 文件 | 变化 |
|---|---|
| `main.py` | +146 / −  | 新增 `/queue/checkout`；`scan_checkin` 记录 `start_time`；`get_my_ticket` 增 `using`；admin 接口补 `require_admin`；`trigger_peak` 全量占用+注入 6 张假票；`init_stalls` 增 `water_temp` |
| `simulator.py` | +67 / − | 三条铁律隔离（真实占用不干涉 / 真实报修 30s 自动修复 / 幽灵用户自动进入） |
| `data_generator.py` | +308 / − | 事件驱动仿真，`wait_seconds` 可作真实标签、故障与特征相关 |
| `requirements.txt` | +15 / − | 依赖改为**精确锁定**（fastapi==0.141.1、uvicorn==0.53.0、redis==8.1.0、PyJWT==2.15.1、websockets==17.2、numpy==2.5.3） |
| `shower_logs.csv` | +1748 / − | 训练/仿真日志扩容 |
| `.gitignore` | 改写 | 规则调整 |
| `README.md` | 改写 | 文档 |
| `test_api_full.py` | **新增**（616 行） | 后端全量黑盒 API 测试脚本 |
| `test_results.json` | **新增**（542 行） | 测试结果 |

### 4.3 frontend `13a837c → ae36252`

前端源码（`frontend/src/`）：

| 文件 | 关键变化 |
|---|---|
| `api/index.ts` | 写操作改为 `strictFetch`（失败不回退 mock）；`scanCheckout` → `/queue/scan_checkout` 期望 `CheckoutResultDto`；新增 `getAdminPending`；`getBathhouses` 并行拉 `/stalls`+`/stats` |
| `socket/index.ts` | 同步后端 `used_seconds` / `water_temp` / `is_simulated` |
| `stores/bathhouse.ts` | 预约后本地置 `reserved`；新增 `syncMyTicket`（轮询）；`endUseAt` 返回 `CheckoutResultDto` |
| `stores/user.ts` | 会话恢复 |
| `types/index.ts` | `Stall` 增 `waterTemp/isSimulated`；`StallDto` 增 `water_temp/is_simulated`；`StatsDto` 增 `reserved_stalls/avg_water_temp`；新增 `CheckoutResultDto`、`AdminPendingDto`；`QueueTicket.status` 增 `expired` |
| `utils/bathHistory.ts` | 报告记录增 `durationSeconds` / `valid` |
| `views/QueueView.vue` | 5 秒轮询 `/queue/my_ticket` 替代模拟叫号按钮 |
| `views/ScanView.vue` | 取消 2 分钟最短时长门槛；离场以后端 `duration_seconds`/`is_valid`/`avg_water_temp` 为准（离线兜底本地计时） |
| `views/HomeView.vue` | 展示实时水温（`/stalls`）与真实排队人数（`/stats`） |
| `views/DashboardView.vue` | 实时概览条（水温/排队/空闲） |
| `views/AdminView.vue` | 运营汇总条（`/admin/pending`：排队、待办工单、平均水温） |
| `views/BathReportsView.vue` | 统计仅计有效样本（`valid !== false`） |
| `mock/data.ts` | 翻台率改为稳定估算（与真实接口一致） |

其他：`frontend/package.json` **未改动**（无新增依赖、无构建要求变化）；docs 目录新增 v1.4.0/v1.5.0 交付说明（md/docx/pdf）。

> **重要（见 §6.3）**：frontend 分支**同时携带了一套自用后端**（仓库根 `main.py` + `simulator.py`），其 checkout 契约与后端分支 `6474b2e` **不一致**。

---

## 5. 算法兼容性审查

| 检查项 | 结论 |
|---|---|
| 等待时间预测模型是否更新 | 否（tree 与 d4f7e41 相同） |
| 模型文件 / SHA-256 是否变化 | 否 |
| 特征定义（7 特征）是否变化 | 否 |
| 输入输出接口 / IPC 契约是否变化 | 否 |
| 训练数据 / 模型评价是否变化 | 否（`shower_logs.csv` 扩容属 backend 侧数据生成器，不影响既有模型） |
| 规则回退是否调整 | 否 |
| 异常检测是否完成优化 | 否（见下） |
| 跨区域推荐是否新增可用功能 | 否（见下） |
| 新增运行依赖 | 无 |
| 对 `algo_service.py` / `algo_runtime/` / `algo_shadow.py` 的影响 | **无** |

**结论：算法分支零变化，无需重复 Phase 1.7 / Phase 1.8 验证，当前已验证模型 v1.2.0 直接保留，不做替换。**

### 5.1 异常检测（anomaly_detector.py）

- `integration_samples.json` 的 `anomaly_detection` 指标：含用水量召回 **1.75%**、降级（无用水量）召回 **0.88%**、纯时长规则召回 **0.88%**。
- 模块 docstring 明确：**"线上故障判定必须以用户反馈为唯一依据，本模块仅用于离线验证与内部巡检，暂不接入正式告警接口"**。
- 任何分支均**无 `/anomaly` API 端点**。

### 5.2 跨区域推荐（recommender.py）

- 版本 v1.0.0，`DEFAULT_AREAS` 为演示口径（A/B/C 区 walk_min 写死）。
- 任何分支的 `/recommend` 端点仍是 **MVP 单楼栋启发式**（按空闲隔间数给建议），**未调用 `recommender.py`**。

**§5 判定：异常检测与跨区域推荐均不具备正式接入条件。不得伪造实时数据，不得将离线/演示模块描述为真实业务功能。**

---

## 6. 后端兼容性审查

### 6.1 backend 分支 `6474b2e` 相对本地 main.py 的增量

| 端点 / 组件 | 增量内容 | 与本地影子链路的关系 |
|---|---|---|
| `/queue/checkout`（**新增**） | 离场释放隔间，返回 `used_time_seconds` / `is_valid` | 与本地 `/queue/scan_checkout` **路径不同**；离场发生在"入场回填 served"之后，**不影响**影子标签链路 |
| `/queue/scan_checkin` | 增记 `start_time`、`is_simulated=False`，删除 `assign_time` | 本地已有 `_shadow_resolve(..., "served")`；移植时须保留该回填点 |
| `/queue/my_ticket` | 增 `using` 状态 | 前端 `MyTicketDto.status` **未含 `using`**，前端不会处理该分支（§7） |
| `/queue/cancel` | 增 `is_simulated=False` | 不影响本地 `_shadow_resolve(..., "cancelled")` |
| `/admin/*` | 补 `require_admin` | 安全性增强，建议集成 |
| `/sim/trigger-peak` | 全 15 间占用 + 注入 6 张 `F_SIM_*` 假票 | 演示增强；与 Phase 3 待办"全部占用语义"相关，建议缓议 |
| `/stats` | 增 `reserved_stalls`（**无 `avg_water_temp`**） | 本地 `/stats` 已有 `reserved_stalls` |
| `simulator.py` | 三条铁律隔离 + 幽灵用户 | 数据隔离增强，建议集成 |
| `requirements.txt` | 精确版本锁定 | **风险项**（§12） |
| `data_generator.py` | 训练数据 v2 | 仅影响重训，**不影响现网模型**，可延期 |

### 6.2 影子调用链兼容性（关键结论）

- 本地 `main.py` 影子挂钩点：`/predict`（`submit_prediction`）、`/queue`（`submit_join`，票号关联）、`/queue/cancel`（`resolve("cancelled")`）、`/queue/scan_checkin`（`resolve("served")`）。
- backend 分支与本轮的 frontend 分支 **两者的 `main.py` 均不含任何影子挂钩（grep 计数 = 0）**。
- 因此：**集成新后端不是「合并分支」，而是把后端各改进点以定向补丁方式移植进带影子链路的本地 `main.py`。**
- **关键保证**：所有新端点（`/queue/checkout` 或 `/queue/scan_checkout`）均位于"入场服务"之后，**不新增、不删除影子标签回填点**；算法适配层、预测日志、特征快照、故障隔离能力**全部保留**。
- `is_simulated` 幽灵用户为仿真数据，**不产生影子标签**（影子标签仅在真实用户 `/queue` 取号时以票号关联），**仿真/真实数据隔离不破**。
- `trigger_peak` 注入的 6 张假票为合成数据，仅使影子在该窗口产生 3 条左右预测记录，不破坏链路。

### 6.3 ⚠ 关键冲突：两套后端交付的离场契约互不兼容

| 交付来源 | 离场端点路径 | 返回字段 | `/stats` 是否含 `avg_water_temp` | 水温仿真 / `record_usage` |
|---|---|---|---|---|
| **backend 分支 `6474b2e`** | `POST /queue/checkout` | `used_time_seconds`、`is_valid` | **否** | 无（仅 `init_stalls` 静态 `water_temp=40.0`） |
| **frontend 分支自带后端 `ae36252`** | `POST /queue/scan_checkout` | `duration_seconds`、`is_valid`、`is_simulated`、`avg_water_temp` | **是** | 有（`simulator.py`：`next_water_temp` / `WATER_TEMP_BASE` / `MIN_VALID_USAGE_SECONDS` / `record_usage`） |
| **本地集成 main.py（当前）** | `POST /queue/scan_checkout` | 仅 `message` / `stall_id` / `status`（**无时长**） | 否 | 无 |

- 最终前端 `ae36252` 的 `scanCheckout()` 调用的是 **`/queue/scan_checkout`**，读取 **`duration_seconds` / `is_valid` / `avg_water_temp`**。
- 即：**前端与「frontend 自带后端」一致；与「backend 分支」在路径与字段名上均不一致。**
- 后果：若直接采用 backend 分支，前端不会调用到它的 `/queue/checkout`，离场时长/`is_valid` 将退回前端本地兜底（本地计时 + `>=120s` 判定），**"后端权威时长/有效样本"这一功能失效**。
- `simulator.py` 在两套交付间亦**大幅分叉**（153 插入 / 67 删除）。

**这是一个必须由组员确认的交付歧义（见 §13）。**

### 6.4 依赖与运行环境

- backend `requirements.txt` 精确锁定（fastapi==0.141.1 / uvicorn==0.53.0 / redis==8.1.0 / PyJWT==2.15.1 / websockets==17.2 / numpy==2.5.3）。
- 当前主 `.venv` 为 **Python 3.12.15**；算法推理在独立 `.venv-algo`。若整包安装 `6474b2e` 的 requirements，可能与主 `.venv` 现有版本冲突（如 uvicorn 0.53.0 需校核 3.12 兼容性）。
- **本轮不安装、不替换任何依赖**；仅在集成阶段按需最小升级。

---

## 7. 前端兼容性审查

| 检查项 | 结论 |
|---|---|
| 新增页面 | 无新增 `.vue` 页面；均为既有页面增强 |
| API 请求/响应契约 | 见 §7.1 |
| 等待时间展示 | 沿用 `/predict`；无破坏 |
| 取号与排队 | `QueueView` 改 5 秒轮询 `/queue/my_ticket`；兼容 `queuing`/`calling`/`expired` |
| 扫码流程 | `ScanView` 取消 2 分钟门槛，离场读后端 `duration_seconds`/`is_valid`/`avg_water_temp`（缺省本地兜底） |
| 隔间状态 | WS 同步 `used_seconds`/`water_temp`/`is_simulated` |
| WebSocket | 解析整包/单条/数组三格式，兼容性增强 |
| 高峰仿真展示 | 依托后端 `/sim/trigger-peak` |
| 异常检测 / 跨区域页面 | **不存在专用页面**；「当前推荐」沿用既有 `/recommend` 单楼栋启发式（非跨区域算法） |
| 新增依赖 / 构建要求 | **无**（`package.json` 未改） |
| mock 使用情况 | 读请求失败仍回退 mock；**写请求改为 `strictFetch`，失败即抛错，不再伪造成功** |

### 7.1 前端期望契约 vs 现有后端供给（差异清单）

| 前端调用 | 期望字段 | 本地 main.py 现状 | backend `6474b2e` | 说明 |
|---|---|---|---|---|
| `POST /queue/scan_checkout` | `duration_seconds`、`is_valid`、`avg_water_temp` | 路径存在，**无这些字段** | **无此路径**（是 `/queue/checkout`） | **P0 冲突，需补齐** |
| `GET /stats` | `avg_water_temp?`、`reserved_stalls?` | 有 `reserved_stalls`，**无 `avg_water_temp`** | 有 `reserved_stalls`，**无 `avg_water_temp`** | 前端可兜底（用隔间水温均值→41），非阻塞 |
| `GET /admin/pending` | `queue_length?`、`avg_water_temp?` | **无这两个可选字段** | 无 | 前端可兜底，非阻塞 |
| `GET /queue/my_ticket` | `no_ticket/expired/queuing/calling` | 同左 | 额外返回 `using` | 前端 union **未含 `using`** → 该分支被忽略（潜在小瑕疵） |

### 7.2 mock vs 真实接入

- **已真实接入后端**：登录/注册、隔间状态、取号/排队/取消、扫码入场/离场、报修/清理、管理后台、`/predict`、`/recommend`、`/stats`、`/admin/pending`。
- **仍属 mock / 估算**：非真实楼栋的场景；"翻台率"为**估算值**（前端已明确标注"（估算）"）；跨区域推荐为**单楼栋启发式**；异常检测**无任何前端入口**。

---

## 8. P0 / P1 / P2 / BLOCKED 分类

### P0（最终汇报必须集成）

| # | 变更 | 来源 | 文件 | 与当前系统冲突 | 推荐集成方式 |
|---|---|---|---|---|---|
| P0-1 | 统一离场契约：`/queue/scan_checkout` 返回 `duration_seconds`/`is_valid`/`avg_water_temp` | frontend `ae36252` 自带后端 | 根 `main.py`、`simulator.py` | 本地该端点无时长；backend 分支路径/字段不同 | 将本地 `/queue/scan_checkout` 的响应体补齐为前端期望字段（移植 ae36252 逻辑，保留影子 `scan_checkin` 回填） |
| P0-2 | `scan_checkin` 记录 `checkin_at` 与入场水温 | frontend `ae36252` | 根 `main.py` | 本地未记录 | 在本地 `scan_checkin` 内追加 Redis 键 `stall:*:checkin_at` / `checkin_water_temp` |
| P0-3 | 前端交付本体（`ae36252` 的 `frontend/`） | frontend | `frontend/src/**` | 无（不依赖算法层） | 直接采用前端源码；后端满足 P0-1 即可 |

### P1（有价值、风险可控、建议集成）

| # | 变更 | 来源 | 推荐方式 |
|---|---|---|---|
| P1-1 | simulator 三条铁律隔离 + 幽灵用户 | backend `6474b2e` | 定向移植（与 frontend 自带的 `simulator.py` 合并，解决 §6.3 分叉） |
| P1-2 | `get_my_ticket` 返回 `using` | backend `6474b2e` | 移植；同时前端补 `using` 分支（小改） |
| P1-3 | `/admin/*` 补 `require_admin` | backend `6474b2e` | 直接移植（安全增强） |
| P1-4 | 水温仿真（`next_water_temp`）+ `/stats.avg_water_temp` | frontend `ae36252` | 移植，使 HomeView/DashboardView/AdminView 的真实水温生效 |
| P1-5 | `/stats.reserved_stalls` | 两分支 | 本地已在位，核对即可 |

### P2（非必要，可延期）

| # | 变更 | 来源 | 理由 |
|---|---|---|---|
| P2-1 | `trigger_peak` 全量占用 + 6 张假票 | backend `6474b2e` | 演示增强；与 Phase 3"全部占用语义"待办相关，缓议 |
| P2-2 | `data_generator.py` v2 | backend `6474b2e` | 仅影响重训，现网模型不变 |
| P2-3 | `test_api_full.py` / `test_results.json` | backend `6474b2e` | 测试产物，按需留存 |
| P2-4 | requirements 精确版本锁定 | backend `6474b2e` | 按需最小升级，勿整包安装 |
| P2-5 | docs / pdf / docx 归档 | frontend | 文档，无功能影响 |

### BLOCKED（接口不兼容 / 功能未完成 / 依赖缺失）

| # | 项 | 阻塞原因 |
|---|---|---|
| BLOCKED-1 | 异常检测正式告警接口 | 未实现；模块自述仅离线巡检，召回 ≤1.75%，无 API |
| BLOCKED-2 | 跨区域推荐正式接入 | `recommender.py` 为演示模块，`DEFAULT_AREAS` 写死，未接入任何端点 |
| BLOCKED-3 | **两套后端离场契约二选一** | `6474b2e`（`/queue/checkout`+`used_time_seconds`）与 frontend 自带后端（`/queue/scan_checkout`+`duration_seconds`）不能同时成立，必须先由组员确认权威版本 |

---

## 9. 最终版本组合（推荐）

| 组件 | 推荐版本 | 说明 |
|---|---|---|
| 后端 | **本地集成 main.py + 定向补丁** | 以带影子链路的本地 `main.py`（`dcda6c3`）为骨架，移植 P0-1/2、P1-1~4 |
| 前端 | `ae36252` | 最终前端，写操作严格化 + 实时水温/排队 + 离场契约 |
| 算法 | v1.2.0（`d4f7e41` 冻结） | **不变、不替换** |
| 运行环境 | 主 `.venv`(3.12.15) + `.venv-algo` | 依赖按需最小升级，勿整包覆盖 |

- **必须保留的本地联调成果**：`algo_shadow.py`、`algo_service.prewarm_algo_runtime`、`algo_runtime/` IPC worker、`main.py` 全部 `_shadow_*` 挂钩、Phase 2A 报告与结果。
- **必须解决的冲突**：§6.3 离场契约二选一（BLOCKED-3）；`simulator.py` 分叉合并。
- **最短可行路线**：不改算法 → 补齐离场契约（P0-1/P0-2，参照 `ae36252` 自带后端）→ 接入 `ae36252` 前端 → 定向移植 backend 的隔离/鉴权增强 → 影子回归。

**异常检测 / 跨区域推荐：均不具备正式接入条件**（§5、BLOCKED-1/2）。最终汇报中不得将其描述为已上线的真实业务功能。

---

## 10. 推荐集成顺序

1. **冻结与备份**：确认 `5b84d62` / 标签不动；新建工作分支（如 `integration/final-v1`）承载集成。
2. **修后端离场契约（P0-1/P0-2）**：参照 `ae36252` 自带后端，将本地 `/queue/scan_checkout` 补 `duration_seconds`/`is_valid`/`avg_water_temp`，并在 `scan_checkin` 记录 `checkin_at` 与入场水温。**保留** `_shadow_resolve` 回填点。
3. **接入前端 `ae36252`**：替换 `frontend/`；核对 `/stats`、`/admin/pending` 可选字段。
4. **定向移植 backend P1**：simulator 隔离规则、`get_my_ticket.using`、admin 鉴权、`/stats.avg_water_temp`。
5. **跑最小回归**（§11）：重点 S1–S8 影子门禁 + 新契约用例。
6. **人工审批 → 再进入 Phase 1.9B/2B**（本轮不进入）。

---

## 11. 必要测试范围（最小集，避免重复历史验证）

**需重新验证（因 `main.py`/`simulator.py` 改动）：**

- S1–S8 影子工程门禁（off/shadow 模式、用户可见结果不变、同快照、日志完整、特征映射、故障隔离）——`scripts/verify_shadow_integration.py`。
- 离场契约用例：`POST /queue/scan_checkout` 返回 `duration_seconds`/`is_valid`/`avg_water_temp`；<120s 记 `is_valid=False`。
- `/stats` 含 `reserved_stalls`（及 `avg_water_temp`，若集成 P1-4）。
- `/queue/my_ticket` 的 `using`（若集成 P1-2）+ 前端轮询不回归。
- `/admin/*` 未带 token 返回 401（若集成 P1-3）。
- simulator 隔离：真实占用不被仿真器改写（若集成 P1-1）。
- 前端构建（`npm run build`），**无新增依赖**。

**无需重复（算法零变化）：**

- Phase 1.7 独立运行验证（102/102）。
- Phase 1.8 模型/特征/契约完整验证。
- 模型 SHA-256 比对（tree 未变）。

---

## 12. 预计集成成本及风险

| 维度 | 评估 | 风险 |
|---|---|---|
| 算法 | 极低 | 无（零变化，不动模型） |
| 后端 | 中 | 两套离场契约冲突 + `simulator.py` 分叉需合并；`requirements` 精确锁定与主 `.venv` 兼容性待核 |
| 前端 | 低 | 仅需后端满足 P0-1；`package.json` 未变 |
| 数据隔离 | 中 | 幽灵用户 `is_simulated` 与影子标签隔离必须复测 |
| 回归 | 中 | `main.py` 改动即需重跑 S1–S8 |

**最高风险项：BLOCKED-3（离场契约二选一）。** 若选错版本，前端"后端权威时长/有效样本"静默退化为本地兜底（功能降级但不报错），需通过用例显式断言规避。

---

## 13. 尚需组员确认的问题

1. **（必答）离场端点权威版本**：采用 frontend 自带后端的 `POST /queue/scan_checkout` + `duration_seconds`（与最终前端一致），还是 backend 分支的 `POST /queue/checkout` + `used_time_seconds`？（BLOCKED-3）
2. **`simulator.py` 权威版本**：以 backend `6474b2e` 的"三条铁律隔离"为准，还是 frontend 自带的"水温仿真 + `record_usage`"为准？需合并策略。
3. **`requirements.txt`**：是否可以只做最小升级，避免整包锁定覆盖主 `.venv`？
4. **`/queue/my_ticket` 的 `using`**：前端是否补充该状态分支？（当前 union 未含）
5. **异常检测 / 跨区域推荐**：最终汇报是否需要演示入口？如需要，是否明确标注为"离线/演示"，避免被当作已上线功能？
6. **`trigger_peak` 全量占用 + 假票**：是否纳入最终演示口径（影响"全部占用"语义与 Phase 3 待办）？
7. **是否还有其它交付分支**（如 delivery-v1.4.0 等）需纳入本轮固定审查。

---

## 14. Phase 3 待办继承

保留此前已确认的五项，并结合本轮交付标注状态：

| # | 待办 | 本轮组员交付是否解决 |
|---|---|---|
| 1 | active 模式下的超时及规则回退 | **未解决**（算法零变化） |
| 2 | 全部占用与全部不可服务状态的区分 | **未解决**（`trigger_peak` 仅加剧全占用，无独立语义） |
| 3 | 正式预测请求的有界调度及明确响应 | **未解决**（影子有界丢弃仍在） |
| 4 | 增加可复现仿真评价样本 | **部分缓释**（backend `data_generator.py` v2 可生成更真实标签，但未接入现网、未重训） |
| 5 | 历史日志与本轮实验数据隔离 | **未解决**（追加式日志仍在，需持续分离） |

---

## 附：精简人工审批清单

- [ ] 1. 确认本地基线：分支 `test/algorithm-integration`、HEAD `dcda6c3`、工作区干净、标签未移动。
- [ ] 2. 确认算法分支 `a26b495` 为**空提交**（tree 与 `d4f7e41` 相同）→ 不替换模型、不重复 Phase 1.7/1.8。
- [ ] 3. **裁定离场契约权威版本**（`/queue/scan_checkout`+`duration_seconds` 建议）→ 解 BLOCKED-3。
- [ ] 4. 确认 `simulator.py` 合并策略（隔离规则 + 水温仿真）。
- [ ] 5. 同意依托"本地影子 main.py + 定向补丁"集成，**不整体合并**任一分支。
- [ ] 6. 确认 P0（离场契约、前端接入）为必做；P1 按清单移植；P2 延后。
- [ ] 7. 认可以下结论：**异常检测 / 跨区域推荐不具备正式接入条件**，汇报中不得当作真实功能。
- [ ] 8. 批准最小回归范围（S1–S8 + 离场/`using`/鉴权/隔离用例），不重复历史验证。
- [ ] 9. 确认依赖仅最小升级，不整包覆盖主 `.venv`。
- [ ] 10. 批准后再启动集成；本轮结束暂停，等待人工审批。

---

*本报告为只读审查产物，未修改任何业务代码、未替换模型、未操作业务 Redis、未执行 merge/pull/push/cherry-pick/reset。*
