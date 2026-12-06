# 验收证据归档来源说明（PROVENANCE）

> 归属：算法集成 · 阶段：Phase 4 最终验收与版本冻结 · 日期：2026-12-06
> 冻结基线：分支 `test/algorithm-integration` · 检查点 `00c3428`（+ P0 修复）
> 本文件说明 `results/final_acceptance/` 下与「测试日志处理」相关的两份归档证据的来源与处理方式。

---

## 1. `shadow_predictions_unexpected_append_20261206.jsonl`

### 1.1 来源与非预期修改说明

- 目标对象：历史实验/影子日志 `results/algorithm_shadow_v12/shadow_predictions.jsonl`。
- 现象：该 tracked 文件一度出现 **+15 行 / 0 删除** 的**非预期修改**（244 行 → 259 行）。
- 来源核对：
  - 追加的 15 行**全部** `mode="active"`、`data_source="real"`；
  - 记录类型：`prediction=13`、`outcome=2`；触发类型：`predict=9`、`queue_join=6`；
  - 时间戳区间：`2026-12-06T20:14:36` ~ `2026-12-06T20:25:40`；
  - 期间正在运行的是 **隔离人工验收环境**（Redis 6390 / 后端 8000 / 前端 5173），因此该追加是**测试服务运行**写入历史文件所致。
- 结论：一次**非预期写入**，不属于该历史实验（`2026-12-01` 的 shadow/test 记录）本身的数据。**不得**将其视为历史实验结果的一部分。

### 1.2 归档与恢复处理

1. 将追加的 15 行原样（逐字节）提取归档为本目录下的
   `shadow_predictions_unexpected_append_20261206.jsonl`，作为本轮人工验收运行期的旁证。
2. 随后**仅对该单文件**执行 `git checkout HEAD -- results/algorithm_shadow_v12/shadow_predictions.jsonl`，
   将历史实验文件**恢复至原始版本**（244 行；已用 SHA-1 校验与 HEAD 一致）。
   - 未使用全局 `restore` / `reset`；未触碰其它文件；**未覆盖、未伪造任何历史实验结果**。

> 说明：归档记录内字段 `data_source="real"` 系当时运行的验收后端未设置 `ALGO_SHADOW_DATA_SOURCE=test` 所致；
> 其真实性质为**测试环境证据**，**不是**真实校园业务数据。此归档仅用于说明「谁在何时写入了什么」，不得并入任何真实评价集。

---

## 2. `manual_acceptance_predictions.json`

### 2.1 来源

- 由本次（2026-12-06）**active 模式人工验收**期间产生的两份运行期预测日志合并归档：
  - `/tmp/bath-final-active.jsonl`（35 条，`mode=active`，内部 `data_source=test`，绝大多数 `prediction_layer=ml`）；
  - `/tmp/bath-final-degraded.jsonl`（1 条，`prediction_layer=v12_rule`、`prediction_status=degraded`、`fallback_reason=process_unavailable`、`model_sha256=null`）。
- 两份 `/tmp` 文件在归档时**均存在**，故据实归档；**未补造任何证据**。

### 2.2 处理方式

- 产物统一标记 **`data_source = "test"`**（文档级），并**逐条原样保留**原始记录，未修改任何字段值。
- `degraded_mode` 段落附 `internal_data_source_note` 说明：其原始记录内 `data_source=real` 系演示后端未设置
  `ALGO_SHADOW_DATA_SOURCE=test` 所致，实为测试环境证据，故统一按 `test` 归类。
- 脱敏：记录仅含 `prediction_id` / `correlation_id`（如 `F0001`）/ 特征快照（`hour,is_weekend,gender_F,load_per_stall`）
  / 预测层 / 延迟 / 模型 SHA，**不含**用户 ID、JWT、Token、账号密码等个人敏感信息，无需额外脱敏。

---

## 3. 安全与合规

- 本目录**不包含** JWT / Token / 真实账号密码 / 缓存 / Redis 持久化文件（RDB/AOF）/ 虚拟环境 / 无关临时文件。
- 业务 Redis **6379** 全程**未停止、未清理、未修改**。
- 隔离测试服务在自动化回归中使用独立端口与独立临时目录，未污染历史实验结果与业务数据。
