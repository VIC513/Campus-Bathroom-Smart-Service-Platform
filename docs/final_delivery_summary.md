# 最终交付说明（交付总览与汇报口径）

> 归属：算法集成 · 阶段：Phase 4 · 日期：2026-12-06
> 冻结基线：分支 `test/algorithm-integration` · 前置检查点 `2fbd076` · algorithm source `d4f7e41` · 模型 `v1.2.0`
> 固化检查点标签：`algo-v12-active-verified-20261206`（**仅代表自动化工程验收通过**，不代表 active 浏览器人工验收完成）
> 配套文档：`docs/final_system_acceptance_report.md`、`docs/final_demo_runbook.md`、`docs/algorithm_phase3_report.md`、`docs/algorithm_active_mode_contract.md`

---

## 1. 一句话交付结论

**LightGBM 等待时间预测已安全、稳定、可追溯地接入用户可见业务调用链；保留完整的规则降级能力；模型未重训、未替换。**

---

## 2. 交付状态一览

| 维度 | 状态 |
|---|---|
| active 正式预测接入 | 完成（自动化 76/76 PASS，G1–G8 全 PASS） |
| 三模式 off/shadow/active | 完成，默认 `off`，显式 `ALGO_MODE=active` 才启用 |
| 故障降级与不可服务 | 完成（6 类故障降级 + A/B/C 契约） |
| 核心业务回归 | Phase 2B 80/80 PASS（保持） |
| 前端构建 | `vue-tsc -b && vite build` EXIT=0 |
| 模型完整性 | 两模型 SHA-256 不变 |
| 受控仿真评价 | 完成（四层对照，861 有效标签，ML 三档均最优） |
| active 浏览器人工复验 | **待用户完成**（Runbook 已就绪） |

---

## 3. 最终汇报口径（不得夸大）

- **等待时间预测已正式接入业务调用链**：active 模式下 `/predict`、取号响应、`my_ticket` 均返回模型结果，并暴露 `prediction_layer` / `prediction_status` / `fallback_reason` 供追溯。
- **水温及浴室负载来自仿真**：非真实传感器/实测数据。
- **异常检测为离线验证模块，未接入正式告警**。
- **跨区域推荐为演示或待开发模块，未接入真实跨区域业务**。
- **仿真评价不等同于真实校园环境实测**：受控仿真数据（`data_source=simulation`），仅用于层间相对比较，绝对误差不代表真实世界。

---

## 4. 交付物清单

**文档**
- `docs/final_system_acceptance_report.md`（本阶段验收报告，14 项）
- `docs/final_demo_runbook.md`（active 人工复验 Runbook，含可执行命令）
- `docs/final_delivery_summary.md`（本文件）
- `docs/algorithm_phase3_report.md`（Phase 3 详细报告，11 项）
- `docs/algorithm_active_mode_contract.md`（对外契约）

**脚本**
- `scripts/verify_phase3_active.py`（G1–G8 自动化验收）
- `scripts/evaluate_phase3_sim.py`（受控仿真评价）

**结构化结果**
- `results/final_acceptance/phase4_checks.json`（工程检查）
- `results/final_acceptance/phase4_timing.json`（超容量时序核查）
- `results/algorithm_active_integration/phase3_active_summary.json`（76 项明细）
- `results/algorithm_active_integration/gate_results.json`（G1–G8）
- `results/algorithm_active_integration/phase3_simulation_eval.{json,csv}`（四层评价）
- `results/algorithm_active_integration/frontend_manual_acceptance.json`（人工复验清单）
- `results/algorithm_active_integration/phase2b_rerun/`（Phase 2B 重跑归档 + PROVENANCE，历史结果保护）
- `results/algorithm_active_integration/logs/*.jsonl`（active/shadow/各故障场景预测日志）
- `results/algorithm_active_integration/frontend_build.log`（构建，EXIT=0；`*.log` 按 .gitignore 约定不纳入版本控制）

---

## 5. Git 版本与回滚

| 角色 | 标识 |
|---|---|
| 固化检查点标签 | `algo-v12-active-verified-20261206` |
| 回滚点（Phase 3 之前） | `2fbd076` |
| 历史标签 | 6 个，均保持不动 |
| 远端 | 未 push（按边界要求） |

历史结果保护：本轮 Phase 2B 重跑覆盖的两个 tracked 文件已先归档至 `results/algorithm_active_integration/phase2b_rerun/`（含来源与时间），随后**仅这两个文件**用 `git checkout 2fbd076 -- <路径>` 恢复到历史版本；未使用全局 restore/reset。

---

## 6. 运行模式速查

| 模式 | 启动 | 用户可见来源 |
|---|---|---|
| off | `ALGO_MODE=off`（默认） | 原 MVP 规则 |
| shadow | `ALGO_MODE=shadow` | 原 MVP 规则（ML 后台对照） |
| active | `ALGO_MODE=active` | ML（故障降级 v12_rule / 不可服务 unavailable） |

---

## 7. 已知局限（交付即声明）

1. 仿真评价非真实实测；high 负载删失 25.98%，存在幸存偏差。
2. 超容量下 P50≈2.4s（有界降级，受控小样本，非生产性能证据）。
3. worker 崩溃恢复单次≈4.7s（<5s 预算；预热避免常态冷启动阻塞）。
4. 仿真未建模用户主动取消/放弃。
5. 未接入异常检测与跨区域推荐。

---

## 8. 交付后待办（等待人工）

- [ ] 用户按 `docs/final_demo_runbook.md` 完成 active 浏览器人工复验。
- [ ] 通过后由用户明确授权创建「最终人工验收通过」标签。
- [ ] （可选）真实业务标签积累后复评四层精度。
- [ ] （可选）Phase 4 之后按需评估异常检测 / 跨区域推荐接入。
