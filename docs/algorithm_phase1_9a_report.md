# Phase 1.9A 多分支增量审查报告

> 归属：算法集成 · 阶段：Phase 1.9A · 日期：2026-12-01
> 冻结基线：分支 `test/algorithm-integration` / 算法来源 `d4f7e41` / 模型 `v1.2.0` / 原业务代码基线 `420160a`
> 本轮性质：**只读增量审查**（`git fetch` + 只读比对 + 生成报告），未执行 merge / pull / push / cherry-pick / 代码修改。
> 结论：**远程自上次已知版本无任何新增提交；当前分支已包含除 algorithm 外的全部远程分支最新提交；算法分支仍停在冻结基线 `d4f7e41`。无待集成增量。**

---

## 1. Phase 2A 固化记录

| 项 | 值 |
|---|---|
| Commit message | `feat(integration): connect v1.2.0 algorithm in shadow mode` |
| Commit hash | `5b84d62ee8bc9a0ddede88a2a0d7d2ed98e9a34a`（短哈希 `5b84d62`） |
| 父提交 | `a3ba038`（Phase 1.8 固化） |
| 检查点标签 | `algo-v12-shadow-verified-20261201` → `5b84d62`（标签此前不存在，**未强制覆盖**） |
| 暂存方式 | 按明确清单逐文件暂存（**未使用 `git add .`**） |
| 提交内容（13 文件 / +2614 −3） | `algo_service.py`、`main.py`、`algo_shadow.py`、`scripts/verify_shadow_integration.py`、`docs/algorithm_phase2a_report.md`、`results/algorithm_shadow_v12/`（含 `logs/` 与 `logs/historical/`） |
| 远端操作 | **未执行** push / merge / pull |

**提交前检查结果**：

| 检查项 | 结果 |
|---|---|
| 实际 Git diff | 仅含 Phase 2A 成果，无越界文件（未触碰 `simulator.py`/`frontend/`/`data_generator.py`） |
| `main.py` 修改范围 | 85 insertions / 3 deletions（最小接入：导入、Redis 可配置、§3.1 接入、startup/shutdown、`/predict`、`/queue`、`/queue/cancel`、`/scan_checkin`） |
| `algo_service.py` 修改范围 | +11（仅新增 `prewarm_algo_runtime`） |
| 新增 `algo_shadow.py` | 565 行；无绝对路径、无敏感信息 |
| 测试脚本 / 报告 / 结果 | `scripts/verify_shadow_integration.py`（758 行）、报告、`results/algorithm_shadow_v12/` 齐备 |
| 敏感信息及绝对路径 | 无（扫描无 `/Users/`、无 JWT / 密码 / 密钥 / 凭据） |
| 运行日志用户信息 | 日志仅含匿名字段：`prediction_id`、`correlation_id`（系统内部票号 Fxxxx，不含用户身份）、快照特征、数值结果、延迟；**无用户名 / 邮箱 / token** |
| 临时文件 / 缓存 / DB 文件 | 无（无 `*.pyc`、`__pycache__`、`*.rdb`、`.DS_Store`、`*.tmp`） |

### 1.1 历史日志与本轮实验数据的分离

`git fetch` 前发现：辅助子场景日志（`logs/shadow_stale.jsonl`、`logs/fault_noalgo.jsonl`）为**追加式**写入，
累积了**早期运行**（注入 `ALGO_SHADOW_DATA_SOURCE=test` 之前）的 `real` 标记记录。已按 `data_source` 物理分离：

| 文件 | 本轮（`test`） | 历史（`real`，已移出） |
|---|---|---|
| `logs/shadow_stale.jsonl` | 32 条（16 prediction + 16 outcome，全部 incomplete） | 96 条 → `logs/historical/shadow_stale_pre_20261201.jsonl` |
| `logs/fault_noalgo.jsonl` | 2 条（prediction，degraded） | 6 条 → `logs/historical/fault_noalgo_pre_20261201.jsonl` |
| `logs/fault_backlog.jsonl` | 40 条（3 prediction + 37 dropped；每次运行前清空） | 无 |
| `logs/fault_invalid.jsonl` | 1 条（rejected） | 无 |
| `logs/shadow_predictions.jsonl`（主日志） | 244 条（202 prediction + 27 dropped + 15 outcome，**100% `test`**） | 无 |

结论：主日志为**本轮受控仿真评价**的唯一依据，**已 100% 为 `test`**；历史 `real` 记录已隔离保存，**不混入本轮评价**。

### 1.2 dropped=27 补录（总任务数 / 丢弃率 / 场景 / 原因）

| 项 | 值 |
|---|---|
| **测试场景** | D 性能测试阶段：对 `shadow` 模式 `/predict` 连续快速发起（20 次预热 + 120 次测量），每次 `/predict` **非阻塞**提交一个影子预测任务；另有 B 阶段业务流提交 |
| **线程池配置** | `ALGO_SHADOW_WORKERS=2`、`ALGO_SHADOW_QUEUE=64`（有界队列） |
| **总任务数（D 阶段捕获窗口）** | `submitted = 69 (ok) + 27 (dropped) = 96` |
| **丢弃率（D 阶段）** | **27 / 96 = 28.13%** |
| **总任务数（主日志全程）** | `prediction = 202 + dropped = 27 = 229` |
| **丢弃率（全程）** | **27 / 229 = 11.79%** |
| **丢弃原因** | 全部为 `shadow_queue_full`（队列满，`put_nowait` 立即失败并计数） |
| **触发点** | 全部为 `prediction_trigger = predict`（无 `queue_join` 被丢弃） |
| **结论** | 有界丢弃策略生效，**无任务无限积压**；丢弃不阻塞用户取号，用户可见 `/predict` 全程无失败 |

> 说明：D 阶段窗口较早、并发密集，故丢弃率（28.13%）高于全程统计（11.79%）；两者差异源于统计窗口不同，非数据不一致。

---

## 2. `git fetch` 执行记录

```bash
git fetch origin --verbose --progress
```

- 本机存在系统 HTTP 代理（`HTTP_PROXY=http://127.0.0.1:7893`，当前未运行），首次 fetch 因代理不可达失败；
  已通过**仅对本次命令**临时绕过代理（`env -u HTTP_PROXY -u HTTPS_PROXY ... NO_PROXY="*"`）完成 fetch，**未修改任何 git 配置**。
- 结果：远程全部分支均为 `= [最新]`（**无新增提交**），仅更新远程跟踪引用，**未合并 / 未覆盖工作区**。

| 远程分支 | 引用 |
|---|---|
| `origin/algorithm` | `d4f7e41` |
| `origin/backend` | `15b362a` |
| `origin/frontend` | `13a837c` |
| `origin/integration` | `d04966f` |
| `origin/main` | `fda1a6f` |
| `origin/delivery-v1.4.0`（附带发现） | `cded6d4` |

---

## 3. 各远程分支版本盘点

| 分支 | 最新 commit | 提交时间 | 提交说明 | 与当前 HEAD 关系 | 相对上次已知版本 |
|---|---|---|---|---|---|
| `origin/algorithm` | `d4f7e41` | 2026-11-24 20:18:32 | Add files via upload | **未合并**（Phase 1.8B 以**文件级**提取 v1.2.0）；`==` 冻结基线 | **无新增** |
| `origin/backend` | `15b362a` | 2026-11-20 22:42:49 | feat(backend): 修复P0级路由与常量Bug，重构数据生成脚本 v1.0 | **已包含**（ancestor of HEAD） | **无新增** |
| `origin/frontend` | `13a837c` | 2026-11-20 20:48:12 | 核销后释放票号并新增离场接口，首页接入 WebSocket | **已包含**（ancestor of HEAD） | **无新增** |
| `origin/integration` | `d04966f` | 2026-11-22 17:47:13 | Merge origin/integration | **已包含**（ancestor of HEAD） | **无新增** |
| `origin/main` | `fda1a6f` | 2026-10-31 00:32:37 | 后端项目新增扫码核销功能 | **已包含**（merge-base） | **无新增** |
| `origin/delivery-v1.4.0` | `cded6d4` | 2026-11-20 20:49:30 | docs: 新增 v1.4.0 交付说明 | **未合并**（仅 1 个 docs 文件） | **无新增** |

**当前分支祖先校验**（`git merge-base --is-ancestor`）：

```
origin/backend      : IS ancestor of HEAD
origin/frontend     : IS ancestor of HEAD
origin/integration  : IS ancestor of HEAD
origin/main         : IS ancestor of HEAD
origin/algorithm    : NOT ancestor of HEAD  （文件级提取，等效集成）
origin/delivery-v1.4.0 : NOT ancestor of HEAD  （仅文档）
```

> **重要提示**：远程最新提交**不等于**组员正式交付版本。以上仅为远程推送的最新 commit，
> 是否为组员正式交付需由组员确认（见 §12）。

---

## 4. 增量提交及文件清单

**相对上次已知版本，各分支无新增提交**，故待集成清单为空。以下为各分支最新提交的**内容概要**（均已包含在当前分支）：

| 来源 | commit | 关键文件 | 说明 |
|---|---|---|---|
| `origin/backend` | `15b362a` | `main.py`(+30)、`simulator.py`(51)、`data_generator.py`(163)、`BACKEND_README.md`、`shower_logs.csv` | 修复 P0 路由与常量 Bug；重构数据生成脚本 |
| `origin/frontend` | `13a837c` | `main.py`(+144)、`frontend/src/api/index.ts`、`socket/index.ts`、`views/HomeView.vue`、`views/ScanView.vue`、`stores/bathhouse.ts`、`simulator.py`(+7) | 核销后释放票号、新增离场接口、首页接入 WebSocket |
| `origin/integration` | `d04966f` | `frontend/src/api/*`、`docs/前端交付说明-*.md/.pdf`、`README.md` | 前端联调交付文档与接口对齐 |
| `origin/algorithm` | `d4f7e41` | `algorithms/v1.2.0/*`（模型 + 预测器 + 契约 + SOURCE.json） | 冻结的算法来源（已文件级提取） |
| `origin/delivery-v1.4.0` | `cded6d4` | `运维交付说明-v1.4.0.md`(+123) | 仅交付文档 |

**本分支 Phase 工作改动文件**（`420160a..HEAD`，用于界定修改边界）：
仅 `algo_service.py`、`main.py`、`algo_shadow.py`、`algo_runtime/*`、`algorithms/v1.2.0/*`、
`scripts/verify_*.py`、`docs/algorithm_*.md`、`results/algorithm_*`。
**未触碰** `simulator.py`、`frontend/`、`data_generator.py`。

---

## 5. 算法兼容性审查（对照基线 `d4f7e41`）

**结论：`origin/algorithm` 最新 commit `==` `d4f7e41` `==` 冻结基线，无任何新增提交；
现有 v1.2.0 运行期适配层与 IPC worker 无需调整。**

| 审查维度 | 结论 |
|---|---|
| 等待时间预测逻辑 | 无变更（无新提交） |
| 模型文件及 SHA-256 | 无变更；`algorithms/v1.2.0/models/*.pkl` 完整性 `match=True` |
| 模型版本 | 仍为 `v1.2.0` |
| 输入 / 输出契约 | 无变更（契约见 `docs/algorithm_runtime_contract.md`） |
| 特征定义 | 无变更（7 特征） |
| 训练数据 | 无变更 |
| 规则回退 | 无变更（`mvp_rule/v12_rule/statistical/ml` 四层） |
| 异常检测 / 跨区域推荐 | 仍为**未启用**（Phase 1.8 语义） |
| 新增依赖 | 无 |

> 本轮**未自动替换模型**，未改动冻结算法来源。

---

## 6. 后端兼容性审查

**结论：`origin/backend` 最新 commit `15b362a` 已是当前 HEAD 的祖先（经 `e080d26` 合并），
无新增提交；对 Phase 2A 已验证调用链、特征映射与标签关联无新增影响。**

| 审查维度 | 结论 |
|---|---|
| API 路由及响应结构 | `15b362a` 的 P0 路由修复**已包含**；Phase 2A 的 `/predict`、`/queue`、`/queue/cancel`、`/scan_checkin`、`/scan_checkout` 均在此基线上验证 |
| Redis 数据结构 | 未变更（`queue:female`、`stall:*`、`user:*` 语义保持） |
| 用户认证 | 未变更（JWT 逻辑未受影响） |
| 排队 / 取号 | Phase 2A 取号快照在**入队/分配前**采集，语义正确 |
| 隔间状态 | `idle/reserved/occupied/cleaning/fault` 映射不变 |
| 预留 / 核销 / 离场 | `_shadow_resolve("served"/"cancelled")` 接入点稳定 |
| simulator | 本分支**未改动** `simulator.py`；后端 `15b362a` 的 `simulator.py` 改动已包含 |
| WebSocket | 未变更 |
| 预测接口 / 数据快照 | Phase 2A 已验证：`/predict` 返回结构与用户可见值不变 |
| 启动 / 关闭生命周期 | Phase 2A 已接入 `startup`/`shutdown`，无残留进程 |

---

## 7. 前端兼容性审查

**结论：`origin/frontend` 最新 commit `13a837c` 已是当前 HEAD 的祖先（经 `556170f` 合并），
无新增提交；未发现影响最终汇报的新增功能或 Bug 修复。**

| 审查维度 | 结论 |
|---|---|
| API 调用契约 | 与本分支后端一致（`/predict` 返回字段未变，S8 PASS） |
| 等待时间展示 | 用户可见 `wait_minutes` 口径与原 MVP 完全一致（S4 PASS），前端无需改动 |
| 隔间状态 | WebSocket `/ws/stalls` 快照结构未变 |
| 扫码流程 | `13a837c` 的「核销释放票号 + 离场接口」**已包含** |
| WebSocket | `13a837c` 的首页实时状态接入**已包含** |
| 高峰场景展示 | 本分支未改动前端，无重复集成 |

---

## 8. 增量变更分类（P0 / P1 / P2 / BLOCKED）

> 分类对象为「相对当前分支**尚未集成**的远程增量」。经审查，**待集成增量为空**，故所有 P0/P1 均已在位。

| 项 | 来源 | 分类 | 兼容性 | 修改范围 | 集成成本 | 回归风险 | 所需测试 | 依赖组员交付 |
|---|---|---|---|---|---|---|---|---|
| v1.2.0 算法运行期适配 + IPC worker | `origin/algorithm@d4f7e41` | **已在位（P0 已满足）** | 兼容 | 已集成 | — | — | Phase 2A A–E | 否 |
| 后端 P0 路由/常量修复 + 数据生成重构 | `origin/backend@15b362a` | **已在位（P0 已满足）** | 兼容 | 已集成 | — | — | A 业务回归 | 否 |
| 前端核销释放票号 / 离场接口 / WS | `origin/frontend@13a837c` | **已在位（P1 已满足）** | 兼容 | 已集成 | — | — | B 影子 + S8 | 否 |
| 集成联调交付文档 | `origin/integration@d04966f` | **已在位** | 兼容 | 已集成 | — | — | 无 | 否 |
| v1.4.0 交付说明（仅文档） | `origin/delivery-v1.4.0@cded6d4` | **P2**（可选，可延期） | 兼容 | 1 个 docs 文件 | 低 | 无（纯文档） | 无 | 否 |

- **P0**：无待集成项（现有版本已满足）。
- **P1**：无待集成项。
- **P2**：`origin/delivery-v1.4.0` 交付文档（可选纳入汇报材料）。
- **BLOCKED**：无。

---

## 9. 推荐最终版本组合

| 组件 | 推荐版本 | 说明 |
|---|---|---|
| 集成基线 | `test/algorithm-integration@5b84d62` | 已含 backend + frontend + integration + main + algorithm v1.2.0 |
| 算法来源 | `d4f7e41`（v1.2.0） | 冻结 |
| 后端 | `origin/backend@15b362a` | 已包含 |
| 前端 | `origin/frontend@13a837c` | 已包含 |
| 运行模式 | `ALGO_MODE=off`（默认） | 汇报演示需要时可临时 `shadow` |
| 交付文档（可选） | `origin/delivery-v1.4.0@cded6d4` | 仅文档，P2 |

**推荐**：以当前 `5b84d62` 作为最终汇报版本，**无需额外合并**。

---

## 10. 选择性集成方案

因无待集成增量，本阶段**无需任何 cherry-pick / merge**。若后续需要：

1. **纳入交付文档（可选）**：单独取出 `origin/delivery-v1.4.0` 的 `运维交付说明-v1.4.0.md`（纯文档，零回归风险）。
2. **若组员后续推送新提交**：先 `git fetch` → 逐 commit 审查（按 §5–§7 维度）→ 分类 → 在**独立分支**验证后再决定是否集成，**禁止整体合并** `algorithm`/`backend` 分支。
3. **原则**：最终汇报优先稳定性，**不要求所有远程新增提交都进入最终版本**。

---

## 11. Phase 2B 回归测试范围

在任何增量集成后（或在最终版本冻结时）重跑：

| 范围 | 内容 |
|---|---|
| A 原业务回归 | 登录 / 隔间状态 / 取号 / 排队 / 预留 / 核销 / 离场 / WebSocket / 高峰仿真 |
| B 影子模式 | off 不启动算法；shadow 正常预测；用户可见结果不变；同快照；日志完整；特征映射；标签关联 |
| C 故障隔离 | 进程未启动 / 被终止 / 推理超时 / 非法特征 / 队列积压 / 服务恢复 / 关闭无残留 |
| D 性能 | off vs shadow 的 P50/P95 / 失败率 / 成功率 / 降级 / 丢弃（含样本量与测试条件） |
| E 仿真评价 | 低 / 中 / 高负载；有有效标签时算 MAE/RMSE/Bias；样本不足不得宣称精度验证 |
| 工具 | `scripts/verify_shadow_integration.py`（61 项 + S1–S8 门禁） |

---

## 12. Phase 3 正式启用方案（仅方案，不实际启用 active）

Phase 3 前置待办（`active` 模式上线前必须解决或验证）：

1. **区分「全部占用」与「全部不可服务」**：当前 `all_stalls_busy` 与「全部占用」同义，需独立语义与拒绝/降级策略。
2. **active 模式下的预测超时与规则回退**：明确超时阈值、回退层与用户可见语义。
3. **用户可见预测结果的单位与显示兼容性**：分钟口径、取整规则、前端展示一致性。
4. **off/shadow/active 三模式切换**：切换的原子性与配置兼容（保持 `ALGO_MODE`/`ALGO_ENABLED` 双兼容）。
5. **模型冷启动与未就绪处理**：冷启动约 4 s，需明确预热完成前的请求语义。
6. **P50/P95 API 延迟**：设定可接受阈值与监控。
7. **可复现的低 / 中 / 高负载仿真评价**：足量标签、可复现脚本。
8. **取消 / 超时 / 放弃 / 未完成样本的独立标注**：避免标签错配（当前已通过 `outcome` 区分）。
9. **一键关闭算法及回滚能力**：`ALGO_MODE=off` 即时回滚 + 进程回收验证。

**建议路径**：`off` →（长期灰度）`shadow` 积累足量**取号时刻完整等待标签** → 评估精度 → 再评审 `active`。

### 12.1 Phase 3 待办清单（本轮确认）

| # | 待办事项 | 说明 |
|---|---|---|
| 1 | **active 模式下的超时及规则回退** | 明确超时阈值、回退层（`v12_rule`/`mvp_rule`）与用户可见语义 |
| 2 | **全部占用与全部不可服务状态的区分** | 当前 `all_stalls_busy` 与「全部占用」同义，需独立预测/拒绝语义 |
| 3 | **影子任务丢弃率及正式预测任务处理策略** | 本轮 shadow 有界丢弃率 28.13%（D 窗口）/ 11.79%（全程）；active 需明确正式预测任务（不可丢弃）的排队/超时/降级策略 |
| 4 | **仿真评价样本量不足** | 有效等待标签仅 12 条，未完成真实业务精度验证；需足量取号时刻标签后再评估 MAE/RMSE/Bias |
| 5 | **历史日志与本轮实验数据隔离** | 追加式日志混入早期 `real` 记录；须保证受控评价仅用本轮 `test` 数据（本轮已物理分离，需机制化） |

---

## 13. 尚需组员确认的问题

1. `origin/backend@15b362a`、`origin/frontend@13a837c` 是否为**正式交付版本**（而非开发中间态推送）？
2. `origin/algorithm` 是否将**冻结在 `d4f7e41` / v1.2.0**，抑或近期会有新模型/新特征提交需重新审查？
3. `origin/delivery-v1.4.0` 的交付文档是否为最终汇报需纳入版本？
4. 后端 `simulator.py`（`15b362a` 改动）与训练时刻的仿真参数是否一致，供 Phase 3 精度评价对齐？
5. Phase 3 所需的「全部不可服务」状态定义与用户可见语义由哪方确定？

---

## 14. 执行边界确认

本轮**仅执行**：Phase 2A 成果固化（提交 + 标签）、`git fetch`、只读增量审查、生成本报告。
**未执行**：`git pull` / `git merge` / `git push` / cherry-pick / 替换算法模型 / 修改业务代码 /
操作业务 Redis / 启用 `active` / 进入 Phase 1.9B 或 Phase 3。

**完成后暂停，等待人工审批。**
