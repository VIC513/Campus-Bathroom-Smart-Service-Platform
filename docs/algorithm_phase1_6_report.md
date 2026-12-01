# Phase 1.6 报告：新版算法交付审查（v1.2.0）

> 归属：算法集成 | 版本：v1.0 | 日期：2026-12-01
> 对应阶段：Phase 1.6（新版算法交付审查）
> 审查对象：`origin/algorithm @ d4f7e41`（只读，模型版本 v1.2.0）
> 上游基线：`384a360`（旧版算法）｜本地集成检查点：`420160a`
> 运行环境：`.venv-algo`（Python 3.12.15 / macOS arm64）
> 关联交付物：`docs/algorithm_phase1_report.md`、`docs/algorithm_phase1_5_report.md`、
> `docs/algorithm_environment.md`、`algo_service.py`、`requirements-algo.txt`

---

## 0. 结论摘要（TL;DR）

1. **前置检查全部通过**：工作目录、分支、HEAD、`origin/algorithm`、标签、工作区均与预期一致；上一轮成果完整保留；无被覆盖的未提交修改。
2. 新版算法以 **7 特征轻量模型** 替代旧版 9/10 特征模型，针对 Phase 1.5 的 **P0-1/P0-2/P0-3、P1-4/P1-6、P2-8 全部 RESOLVED**；**P1-5 与 P2-7 为 PARTIAL**。
3. 两组模型 SHA-256 实测与 `model_manifest.json`/README **完全一致**，canonical 与版本化文件字节相同。
4. **关键风险转入 Phase 1.7**：新版模型在 **Python 3.14.6（Anaconda/Windows）** 上训练，本机为 **Python 3.12.15（macOS arm64）**；依赖版本号一致（numpy 2.4.6 / pandas 3.0.3 / sklearn 1.9.0 / lightgbm 4.7.0 / joblib 1.5.3），但**跨解释器反序列化未验证**（本阶段按约束不反序列化），标记 **UNVERIFIED**。
5. 新版算法自带与我们不同的 `main.py` / `simulator.py` / 前端，**不得整体合并**，只能按清单挑选算法相关文件（见第 8 节）。
6. **所有性能指标均来自仿真数据、且为算法组自报**；本轮未执行新版算法代码，性能数字**未独立复现**，仅作静态审查与文件级校验。
7. **建议：Phase 1.6 审查通过，批准进入 Phase 1.7 独立验证。** Phase 1.7 的**首要门禁**是「跨 Python 版本加载新版 pkl」。

---

## 1. Git 状态及新版算法交付概况

### 1.1 前置检查结果（本轮实际执行）

| 命令 | 输出 | 预期 | 结论 |
| --- | --- | --- | --- |
| `pwd` | `/Users/vic/Campus-Bathroom-Smart-Service-Platform` | 原项目目录 | ✅ 一致 |
| `git branch --show-current` | `test/algorithm-integration` | 同左 | ✅ 一致 |
| `git status --short` | （空） | 无未提交修改 | ✅ 一致 |
| `git rev-parse --short HEAD` | `420160a` | 上一轮检查点 | ✅ 一致 |
| `git rev-parse --short origin/algorithm` | `d4f7e41` | 新版算法提交 | ✅ 一致 |
| `git log -5 --oneline` | `420160a …` 起 | — | ✅ 分支历史正常 |
| `git tag` | `algo-phase1-verified-20261124`、`mvp-baseline-20261122` | 标签保留 | ✅ 一致 |

- 上一轮集成检查点 `420160a` 与旧版算法基准 `384a360` 均为**本地 commit**（`git log -1` 可解析）。
- Phase 1.5 的报告与实验成果完整保留：`docs/algorithm_phase1_5_report.md`、
  `scripts/evaluate_algorithm_models.py`、`scripts/verify_adapter_service.py`、
  `scripts/verify_algorithm_modules.py`、`results/algorithm_evaluation/*.csv` 均在。
- **未执行** 任何 `git pull` / `git merge` / `git push` / 分支切换 / 工作区重置。

### 1.2 新版交付概况

- 提交：`d4f7e41`（作者 `blank2199`，时间 `2026-11-24 20:18:32 +0800`，`Add files via upload`）。
- 相对上游基准 `384a360`：**28 个文件变更（+89847 / -324）**。

变更清单（`git diff --name-status 384a360 d4f7e41`）：

| 状态 | 文件 | 类别 |
| --- | --- | --- |
| M | `wait_time_predictor.py` | 核心算法 |
| M | `anomaly_detector.py` | 核心算法 |
| M | `recommender.py` | 核心算法 |
| M | `train_pipeline.py` | 训练脚本 |
| M | `simulator.py` | 仿真器 |
| M | `wait_time_model.pkl` | 模型（canonical，覆盖旧包） |
| M | `anomaly_model.pkl` | 模型（canonical，覆盖旧包） |
| A | `wait_time_model_v1.2.0.pkl` | 模型（版本化） |
| A | `anomaly_model_v1.2.0.pkl` | 模型（版本化） |
| A | `integration_contract.py` | 接口契约 |
| A | `integration_samples.json` | 契约样例产物 |
| A | `evaluate_algorithm_models.py` | 独立评估脚本 |
| A | `model_manifest.json`、`training_meta.json` | 模型清单 / 训练元信息 |
| A | `feature_ablation.csv`、`model_comparison_v4.csv`、`legacy_comparison.csv` | 评价报告 |
| A | `high_load_report_v3.csv`、`censoring_report.csv`、`anomaly_report.json`、`inference_time.csv` | 评价报告 |
| A | `README_上传说明.md` | 上传说明 |
| A | `sim_base/peak/test_logs.csv` + `*_queue_events.csv`（6 个） | 仿真数据 |

- `queue_manager.py` 与 `integration_demo.py` 在 `384a360` 中**已存在**、本轮**未变更**（`git cat-file -e 384a360:queue_manager.py` 命中）。
- 提取方式：`git archive d4f7e41 | tar -x -C /private/tmp/algo_v12`（独立临时目录，**未覆盖**现有项目文件）。

---

## 2. 新旧算法架构对照

| 维度 | 旧版（v1.1，`384a360` 侧 / 本仓库 `algorithms/`） | 新版（v1.2.0，`d4f7e41`） |
| --- | --- | --- |
| 正式特征 | 9 特征（`queue_len/free_stalls/load_per_stall/hour_seg/is_peak/weekend/gender_F` + `temperature` + `avg_duration`），另可含泄漏 `is_fault_area`（10 特征） | **7 特征**（`queue_len/free_stalls/load_per_stall/hour_seg/is_peak/weekend/gender_F`） |
| 规则层公式 | `wait = queue/clip(free,0.5,·)*avg`（free=0 时**放大 2×**，可发散到 1883 分钟） | `wait = (free==0 ? avg/(N+1) : 0) + max(queue-free,0)/N*avg`，`avg=20.69` 常量，**封顶 60 分钟** |
| 统计层 | 按 (时段段 × 队列段) 查表，硬编码列索引 | 同思路，**改为按特征列名取列**，冷启动线性回归兜底 |
| ML 层 | LightGBM 400 树 | LightGBM 400 树（超参不变） |
| 选层逻辑 | `predict()` 内含 `mask_global` 逻辑（与 MAE 值比较，逻辑错误） | `predict()` **移除该逻辑**，按 `default_layer` 选层；`default_layer` 由 `ml_gain>=0.02` 决定 |
| 外推 | 无显式外推（q>15 直接饱和） | **尾段按排队论斜率外推并封顶**：`excess=max(q_eff-queue_train_max,0)`，`+= excess/N*avg` |
| 输入校验 | 无 | `_validate_single`：hour 必填 0~23（越界抛 `ValueError`）；queue/free 缺失按 0；free>N 截断；gender 非 M/F 按 F |
| 降级入口 | 无 | `rule_fallback_wait()`、`safe_predict()`（`layer='rule_fallback'`） |
| 特征重要性 | 仅 split | `feature_importance(kind='split'|'gain')` |
| 独立测试 | 无独立场景（仅训练内 8:2 验证） | **独立测试场景** `sim_test`（seed 20261125，未参与训练） |
| 接口契约 | `algo_service.py`（我们侧）| 新增 `integration_contract.py` + `integration_samples.json`（机器可读） |

**总体判断**：v1.2.0 是**针对 Phase 1.5 问题清单的定点修正版**，架构方向与我们的适配层一致（三层 + 可降级），并新增了机器可读契约与独立测试集，集成风险整体下降。

---

## 3. P0/P1 优化要求完成情况（逐项取证）

> 判定基于**静态审查**（源码 + 交付报告文件）。带「组员报告」标注的数字为算法组自报，本轮**未独立复现**。

### P0-1 规则层预测发散（free=0 放大 2× / 无界）—— **RESOLVED**

- **证据（源码）**：`wait_time_predictor.py` 中 `RuleBasedWaitEstimator.predict` 与 `rule_fallback_wait` 改为
  `residual = where(free>0, 0.0, avg/(N+1))`、`wait = residual + q_eff/N*avg`、`np.clip(wait, 0, max_wait_min)`（`max_wait_min=60`）。
  旧实现 `np.clip(free_stalls, 0.5)` 已删除。
- **证据（数据）**：`high_load_report_v3.csv` grid 段 `q47_f0/q47_f2/q60_f0/q60_f2/q60_f5` 的 `rule_min` 均为 **60.0**（封顶生效）。
- **证据（自述）**：`integration_samples.json → integration_policy.rule_baseline.no_divergence` 记录 `q=50, free=0 → 60.0`。
- **残留**：规则层在测试集仍**系统性高估**（组员报告 `metrics_test.rule` MAE=4.8854、bias=+4.7922），因为规则未建模放弃排队——但已**不再发散**（上界 60）。此残留由 ML 层承担，属预期设计。

### P0-2 移除/重定义 `is_fault_area`（目标泄漏）—— **RESOLVED**

- **证据（源码）**：`FEATURE_COLS` 为 7 项，**不含** `is_fault_area`；`WaitTimePredictor` 文档头注明「v1.1.0 删除 is_fault_area」；`predict()` 保留同名参数但**忽略**。
- **证据（消融）**：`feature_ablation.csv` F 行「加入 is_fault_area」MAE=**1.1503**，正式 D 行（不含）MAE=**1.1497** → 移除后**不降反升**。
- **证据（新旧对照）**：`legacy_comparison.csv` 10 特征（含泄漏）MAE=1.2266 vs 7 特征 MAE=1.1497。
- **注**：`train_pipeline.build_wait_dataset` 仍保留 `is_fault` 列（后验），但仅用于 **F 消融组**，不进入正式特征。

### P0-3 对齐 `avg_duration` 口径（训练滚动均值 vs 线上常量）—— **RESOLVED**

- **证据（源码）**：`avg_duration` 已移出 `FEATURE_COLS`；`DEFAULT_AVG_DURATION_MIN=20.69` 为固定常量，规则层与 `rule_fallback_wait` 均用之，`MLWaitModel` 不再依赖该列；`FEATURE_SPEC.avg_duration.used_in_model=False`。
- **结论**：训练/推理口径不一致的**根因（把动态滚动均值当特征）已消除**——不再使用该特征，规则层改用固定常量。

### P1-4 `predict()` 内 `mask_global` 逻辑 bug —— **RESOLVED**

- **证据（源码）**：新版 `predict()` 已重写，**不存在** `np.isclose(stat_raw, training_meta['mae_stat'], …)`；选层改为 `if self.default_layer=='ml' and self.ml is not None: base = ml.predict(X) else: base = calibrator.predict(X)`。
- 旧 bug 逻辑在当前源码中已无法定位（属已删除代码）。

### P1-5 外推区补数据（训练无 free=0、queue>15）—— **PARTIAL**

- **改善证据**：
  - `training_meta.queue_train_max = 47.0`（旧版 =15）→ 训练覆盖的队列上界**大幅提高**。
  - `FEATURE_SPEC.free_stalls` 记录 `train_range=[0,15]` 且 note「训练数据已修正为『到达/取号时刻』口径，**排队用户为 0**」；`high_load_report_v3.csv` coverage 段 `queue≥1` 各档 `share_free_0_pct=100.0` → **free=0 已进入训练数据**。
  - `integration_policy.high_load.strategy`：超过 `queue_train_max` 的部分按排队论斜率外推并封顶 60 分钟。
- **残留**：`sim_test` 仍出现 `queue_gt_30`（n=2）等外推样本；高负载网格 `q60_*` 的 `predict_min`（31.8 / 28.2 / 23.1）由尾段外推产生，属**分布外**。故判 **PARTIAL**（外推区缩小并被显式约束，但未完全消除）。

### P1-6 特征重要性口径（split 失真）—— **RESOLVED**

- **证据（源码）**：`feature_importance(kind='split'|'gain')`，LightGBM 经 `booster_.feature_importance(importance_type=...)` 获取。
- **证据（数据）**：`training_meta.json` 同时记录 `feature_importance_split`（queue_len 53.21）与 `feature_importance_gain`（queue_len **74.43**、load_per_stall 24.85），两种口径可对照。

### P2-7 右删失建模（放弃排队）—— **PARTIAL**

- **证据（源码）**：`simulator._abandon` 只写 `cancelled` 票据、**不产生洗浴日志**；`train_pipeline.censoring_report` 将 `outcome='abandoned'` 单独统计；`high_load_report_v3.csv` coverage 段 note「放弃者不产生完成标签」。
- **证据（数据）**：`censoring_report.csv` 量化放弃率：peak `>30` 档 **73.06%**、test `>30` 档 **81.82%**，并给出 `mean_tolerance_min`（≈7.5–9 分钟）与完成/放弃者的平均等待。
- **判定**：**已量化与显式记录，但未采用裁失感知建模**（无生存分析/放弃事件监督）。相对 Phase 1.5 的「未处理」，本轮为**明确改进但仍未闭合** → PARTIAL。

### P2-8 LightGBM 增益不足（相对统计层 ~2%）—— **RESOLVED**

- **证据（组员报告）**：
  - 验证集：ML MAE **0.7028** vs 统计 **0.8574** → 增益 **0.1546 分钟（≈18%）**（`training_meta.ml_gain_vs_stat_min=0.1546`）。
  - 独立测试：ML **1.1497** vs 统计 **1.4069** → 增益 **0.2572 分钟（≈18.3%）**（`metrics_test`）。
- 相对旧版 ~2%，增益已**显著且有实际意义**（>10% 的经验阈值）。

### 其它 Phase 1.5 关注点

| 项 | 结论 | 证据 |
| --- | --- | --- |
| 异常检测变化 | **未改善 / 暂不接入** | `anomaly_report.json`：含用水量 recall=**0.0175**、FPR=0.0107；`integration_policy`=`offline_only`。README 亦述「离线故障召回约 1.75%，本轮不接入告警接口」 |
| 跨区域推荐变化 | **保留、暂不接入** | `recommender.py` 已修改，但 `integration_policy.cross_area_recommendation`=`module_kept_not_integrated`，理由「缺真实多区域步行时间与等待数据」 |
| 训练/验证/测试集独立性 | **结构上独立（仿真域内）** | 训练=`sim_base+sim_peak` **每场景内 8:2 时间切分**（`_time_split`/`train(group_col)`）；测试=`sim_test` 独立场景（seed 20261125，`n=3292`）。**三者同为仿真数据，非真实业务数据** |

---

## 4. 训练数据与模型评价分析

### 4.1 数据规模核对（本轮实测）

| 文件 | 数据行数（不含表头） | 用途 | 与元信息核对 |
| --- | --- | --- | --- |
| `sim_base_logs.csv` | 22873 | 训练（日常） | base 训练 18298 + 验证 4575 = **22873** ✅ |
| `sim_peak_logs.csv` | 8479 | 训练（压力） | peak 训练 6783 + 验证 1696 = **8479** ✅ |
| `sim_test_logs.csv` | 3292 | 独立测试 | `independent_test.n=3292` ✅ |
| `sim_base_queue_events.csv` | 27000 | 排队事件（含放弃） | 到达 27000 − 完成 22873 = 4127 放弃 |
| `sim_peak_queue_events.csv` | 18000 | 排队事件 | 到达 18000 − 完成 8479 = 9521 放弃（≈52.9%） |
| `sim_test_queue_events.csv` | 6000 | 排队事件 | 到达 6000 − 完成 3292 = 2708 放弃（≈45.1%） |

- 训练总样本 `n_train+n_val = 25081+6271 = 31352 = 22873+8479`，**与数据行数完全一致**。
- 结论：**数据规模自洽**，`training_meta` 与 CSV 行数可交叉验证。

### 4.2 模型评价方法评估

- **划分**：训练集在**每个场景内**按时间 8:2 切分（前 80% 训练 / 后 20% 验证）用于统计层拟合与默认层选择；**最终性能在独立测试场景 `sim_test` 上汇报**，避免用参与选层的验证集自证。→ 方法论上**显著优于 Phase 1.5**（旧版无独立测试集）。
- **标签**：`wait_seconds` 由 DES 涌现、`int((assign_time-arrival_time).total_seconds())`，**未截断**；放弃者不进入监督标签。
- **指标**：MAE / RMSE / bias（有符号误差），并分场景、分队列档、分 free 档、分高峰段评价（`model_comparison_v4.csv`，33 行）。

**独立测试集指标（组员报告，`model_comparison_v4.csv` / `metrics_test`）：**

| scope | n | rule MAE | statistical MAE | lightgbm MAE | predict() MAE |
| --- | --- | --- | --- | --- | --- |
| overall | 3292 | 4.8854 | 1.4069 | **1.1497** | 1.1500 |
| queue_0 | 1685 | 0.0318 | 0.0874 | 0.0269 | 0.0266 |
| queue_1_5 | 301 | 2.4048 | 1.8419 | 1.8248 | 1.8264 |
| queue_6_10 | 485 | 6.3820 | 3.6203 | **2.1716** | 2.1716 |
| queue_11_15 | 480 | 11.6949 | 2.8723 | 2.5836 | 2.5854 |
| queue_gt15 | 341 | 19.3447 | **2.3319** | 2.6298 | 2.6304 |
| free_0 | 1651 | 9.7412 | 2.7413 | 2.2923 | 2.2930 |
| peak_hours_21_23 | 1708 | 8.7184 | 2.4150 | 1.9978 | 1.9982 |

- ML 在 overall、queue_6_10、queue_11_15、free_0、peak 均优于统计层；**仅在 queue_gt15 档统计层略优**（2.3319 vs 2.6298）——该档样本仅 341，且部分属外推区。
- **重要前提（务必保留）**：以上均为**仿真数据**上的指标，**不能表述为真实业务精度**。真实业务精度需 Phase 2 影子模式或线上采集。

### 4.3 特征消融与新旧对照（组员报告）

- `feature_ablation.csv`（同划分、同测试集 n=3292）：A(9特征) 1.2267 / B(删 temp) 1.2206 / C(删 avg) 1.1548 / **D(7特征,正式) 1.1497** / E(再删 gender_F) 1.1497 / F(加 is_fault_area) 1.1503。
  → 正式选择 **D（7 特征）**；`gender_F` 贡献为 0（E 与 D 相同）。
- `legacy_comparison.csv`：旧 v1.1 9 特征 **1.2267**、旧 10 特征（含泄漏）**1.2266** vs 新 v1.2 7 特征 **1.1497**（提升 ≈0.077 分钟）。
  → **注**：该文件 note 明示「旧版模型包已被覆盖，此处按 v1.1 特征口径在同一数据上复现」——即**旧模型已被 `wait_time_model.pkl` 覆盖**，新旧对照是「特征口径复现」而非「旧模型文件实测」。

---

## 5. 新旧接口契约对照

### 5.1 职责关系

| 文件 | 归属 | 职责 |
| --- | --- | --- |
| `integration_contract.py`（`d4f7e41` 新增） | 算法组 | **契约定义与验收 oracle**：输出 `integration_samples.json`（接口参数契约、8 类标准样例及预期区间、SHA-256、指标、兼容性/降级自检）。**离线生成、非运行期服务**。 |
| `algo_service.py`（本仓库，Phase 1） | 我们 | **运行期适配层**：`ALGO_ENABLED` 开关、SHA-256 完整性门禁、懒加载+线程安全缓存、两模型独立加载、输入校验与单位转换、可控降级。 |

- **功能重叠**：调用预测、规则降级、特征口径说明。
- **互补**：契约提供「标准样例 + 预期区间」，可作为 Phase 1.7 的**验收对照**；适配层提供「运行期门禁 + 降级」，是正式集成入口。
- **建议**：保留 `algo_service.py` 为**唯一运行期适配层**；将 `integration_contract.standard_cases()` 与 `integration_samples.json` 作为 Phase 1.7 验收 oracle；**统一两者的规则降级公式**（见 5.3）。

### 5.2 接口签名对照

| 维度 | `algo_service.predict_wait` | `WaitTimePredictor.predict`（v1.2.0） |
| --- | --- | --- |
| 入参 | `queue_len, hour, avg_duration_min, free_stalls, temperature, is_weekend, is_fault_area, allow_model` | `queue_len, hour, temperature=None, avg_duration=None, free_stalls=None, gender='F', is_weekend=False, is_fault_area=False, df=None` |
| 返回 | dict（含 `wait_minutes/source/layer/degraded/error/features_used/training_meta`） | `float`（分钟，1 位小数）；`predict_detail()` 返回 dict |
| 单位 | 分钟（内部秒↔分转换） | 分钟 |
| 旧参数 | 仍传 `temperature/avg_duration/is_fault_area` | **接受但忽略**（`compatibility_check.identical=true` 实测：传/不传结果一致） |
| 校验 | `AlgoInputError`（负值/非法 hour 直接抛，不降级） | 非法 hour→`ValueError`；queue/free 负值**截断为 0 并 warning** |
| 降级 | 完整性失败/推理异常→规则降级（`degraded=true`） | `safe_predict()`→`rule_fallback_wait()`（`layer='rule_fallback'`） |

**结论**：新 `predict()` 的签名**向后兼容**我们的调用方式（旧参数被忽略），`algo_service` 无需改签名即可调用新模型。

### 5.3 需重点对齐的差异

1. **规则降级公式不一致**：
   - `algo_service._rule_wait_minutes`：`free<=0 → queue*avg`（1×），否则 `queue/free*avg`；
   - 新 `rule_fallback_wait`：`free=0 → avg/(N+1) + q_eff/N*avg`，封顶 60。
   → 同一 free=0 输入两者**输出不同**，Phase 1.8 必须统一。
2. **`avg` 取值不同**：适配层默认 `18.83`（SIM_CONFIG），新算法固定 `20.69`。
3. **校验语义不同**：适配层对负值抛错；新算法截断为 0。
4. **门禁**：`algo_service` 有 SHA-256 门禁与 `ALGO_ENABLED` 开关；契约无运行期门禁（它假定模型可用）。

---

## 6. 模型版本与依赖风险

### 6.1 版本与完整性（本轮实测）

| 文件 | 实测 SHA-256（`shasum -a 256`） | 大小 | 与 manifest/README |
| --- | --- | --- | --- |
| `wait_time_model_v1.2.0.pkl` | `dc9333891d972566a330d55c58d6b4bae70fde1b246f584ad4804af0cebcf87d` | 962546 B | ✅ 完全一致 |
| `wait_time_model.pkl`（canonical） | 同上 | 同 | ✅ 与版本化文件字节相同 |
| `anomaly_model_v1.2.0.pkl` | `172ea85bea8bd752401473057d6bb9a871517f6c133a556a700f064a2de0b242` | 1217074 B | ✅ 完全一致 |
| `anomaly_model.pkl`（canonical） | 同上 | 同 | ✅ 与版本化文件字节相同 |

- **本阶段未反序列化模型、未执行新版算法代码**（遵守约束）。
- `model_manifest.json`：`algorithm_version=v1.2.0`、`serialization=joblib(pickle)`、`custom_classes=[wait_time_predictor.WaitTimePredictor / RuleBasedWaitEstimator / StatisticalCalibrator / MLWaitModel, anomaly_detector.AnomalyDetector]`。

### 6.2 依赖与跨环境风险

| 项 | 训练侧（组员） | 验证侧（本项目 `.venv-algo`） | 风险 |
| --- | --- | --- | --- |
| Python | **3.14.6**（Anaconda，Windows-11） | **3.12.15**（uv，macOS arm64） | **高（UNVERIFIED）**：pkl 跨解释器加载未验证 |
| numpy | 2.4.6 | 2.4.6 | 低（一致） |
| pandas | 3.0.3 | 3.0.3 | 低（一致） |
| scikit-learn | 1.9.0 | 1.9.0 | 低（一致） |
| lightgbm | 4.7.0 | 4.7.0 | 低（一致，仍需 libomp 修复） |
| joblib | 1.5.3 | 1.5.3 | 低（一致） |

- **判断**：依赖**版本号完全一致**，仅**解释器小版本不同**。pickle 协议（3.8+ 为 5）可被 3.12 读取，理论上可加载；但 joblib 反序列化含 LightGBM C++ booster，**必须实测**。→ 标 **UNVERIFIED**，作为 Phase 1.7 首要门禁。
- **adapter 必须同步更新**（否则完整性门禁会拒绝新模型）：`algo_service.ALGO_SOURCE` 当前为
  `commit=384a360`、`wait_time_model.pkl=3d4cacd5…`、`anomaly_model.pkl=cc4a7b67…`；需改为
  `commit=d4f7e41`、`wait_time_model.pkl=dc933389…`、`anomaly_model.pkl=172ea85b…`。
- 新版 `requirements.txt` 额外含 `psycopg2-binary`、`redis`；本项目 **CSV 优先、不引入 PostgreSQL**，无需安装。

---

## 7. 现有后端的数据兼容性

对比 `main.py /predict`（现行规则）与 `algo_service.FEATURE_PROVENANCE`（现有适配层特征来源）：

| 新版正式特征 | 现有后端可得性 | 来源（现行） | 兼容性 |
| --- | --- | --- | --- |
| `queue_len` | ✅ 可得 | Redis 队列长度 | 一致 |
| `free_stalls` | ✅ 可得 | Redis `status==idle` 隔间数 | **需核对口径**（见下） |
| `hour_seg` / `is_peak` | ✅ 派生 | 系统时间 | 一致 |
| `weekend` | ✅ 派生 | 系统日期 | 一致 |
| `gender_F` | ✅ 常量 1 | 女生楼固定 | 一致 |
| `load_per_stall` | ✅ 派生 | `queue_len/(free_stalls+1)` | 一致 |
| `temperature` | ❌ **不再需要** | — | **简化（利好）** |
| `avg_duration` | ❌ **不再需要** | — | **简化（利好）** |
| `is_fault_area` | ❌ **不再需要** | — | **消除泄漏（利好）** |

- **关键利好**：v1.2.0 移除了 3 个「线上不可得/代理」特征，**Phase 1.5 的代理值风险（第 4 节）基本消除**，后端**无需新增数据源**。
- **唯一需核对项**：`free_stalls` 训练口径改为「**取号时刻**空闲数；排队用户记为 0」（`FEATURE_SPEC.free_stalls.note`）。现行 `main.py` 取当前 `idle_count`，需确认取号时刻与当前时刻是否等价、排队用户是否也应记 0。
- **单位**：接口为分钟；Redis/系统内秒级值需 `÷60`（`algo_service.seconds_to_minutes` 已处理）。

---

## 8. 文件迁移分类清单（Phase 1.8 参考）

> 本轮**不迁移**，仅给出分类建议。原则：只挑算法相关文件，保护现有稳定 MVP。

### 8.1 建议迁移（算法核心 / 供适配层使用，须 Phase 1.7 验证通过后）

| 目标位置 | 来源（`d4f7e41`） | 动作 | 备注 |
| --- | --- | --- | --- |
| `algorithms/wait_time_predictor.py` | `wait_time_predictor.py` | **替换**（v1.1→v1.2.0） | 模块名不可改（pickle 依据顶层名） |
| `algorithms/anomaly_detector.py` | `anomaly_detector.py` | **替换** | — |
| `algorithms/recommender.py` | `recommender.py` | **替换** | — |
| `algorithms/models/wait_time_model.pkl` | `wait_time_model.pkl` | **替换**（SHA→dc933389） | canonical 路径不变 |
| `algorithms/models/anomaly_model.pkl` | `anomaly_model.pkl` | **替换**（SHA→172ea85b） | canonical 路径不变 |
| `algorithms/models/`（可选） | `wait_time_model_v1.2.0.pkl` / `anomaly_model_v1.2.0.pkl` | 新增版本化副本 | 便于版本管理 |
| `algorithms/integration_contract.py`（可选） | `integration_contract.py` | 新增 | 作契约与验收 oracle |
| `docs/` 或 `results/`（参考区） | `training_meta.json`、`model_manifest.json`、`feature_ablation.csv`、`model_comparison_v4.csv`、`legacy_comparison.csv`、`censoring_report.csv`、`high_load_report_v3.csv`、`anomaly_report.json`、`inference_time.csv`、`integration_samples.json`、`README_上传说明.md` | 归档参考 | 评价证据与契约 |

### 8.2 禁止迁移（保护 MVP，避免覆盖/冲突）

| 文件/目录 | 原因 |
| --- | --- |
| `main.py` | 算法分支自带一份，与本仓库**不同**；约束禁止修改 |
| `simulator.py` | 同上；约束禁止修改 |
| `queue_manager.py` | 与 `main.py` 业务/Redis 逻辑**重叠**，可能冲突（虽为旧文件未变更，不进 `algorithms/`） |
| `frontend/**` | 前端；约束禁止修改 |
| `requirements.txt`（算法侧） | 含 `psycopg2-binary/redis`；本项目不需要 |
| `README.md` / `DELIVERY.md` / `LICENSE` / `config.json` / `create_tables.py` / `data_generator.py` / `survey_config.py` / `start.sh` / `start.bat` / `autostart.vbs` / `test_ws.py` / `.env.example` / `.gitignore` | 非算法核心或会覆盖现有配置 |
| `sim_*_logs.csv` / `sim_*_queue_events.csv` | 体积大；训练/测试数据不入业务仓库（或放 `data/` 并 gitignore） |
| `bathroom_female_db.dump` / `.sql` / `*.docx` / `*.png` | 大二进制 / 文档，不入库 |

---

## 9. 尚需算法组员确认的问题

1. **`free_stalls` 线上口径**：训练改为「取号时刻空闲数，排队用户=0」。现行 `main.py` 取当前 `idle_count` 是否等价？排队用户是否也应显式记 0？
2. **固定常量 `avg=20.69` 的来源**：问卷中位数是否覆盖各楼栋/季节？是否允许后端通过构造参数覆盖？若后续接真实滚动均值，训练是否需重跑？
3. **规则层上界 60 分钟**：用户容忍度约 8 分钟，60 分钟上界对前端展示是否友好？是否需要更小展示上界？
4. **跨 Python 版本加载**：Python 3.14 训练 → 3.12 推理的 pkl 加载若失败，重训流程/降级方案是否明确？
5. **异常检测**：离线召回仅 1.75%，是否确认本轮**完全不接入**、后续是否继续投入？
6. **尾段外推公式**：`excess/N*avg` 在 `q>47` 的适用性与上界是否经业务确认？
7. **真实精度验收标准**：Phase 2 影子模式的通过阈值（如 MAE 上限、相对规则层提升）由谁定义？

---

## 10. Phase 1.7 具体执行方案（待批准）

**前置**：本报告通过人工验收后启动；全程**_不**修改主 `.venv`、`main.py`、`simulator.py`、Redis、前端；**不**执行新版训练脚本。

1. **独立验证环境**：复用 `.venv-algo`（Python 3.12.15）或另建 `.venv-algo-v12`；不动主 `.venv`。
2. **来源与完整性复验**：对 `d4f7e41` 两模型重算 SHA-256，与 `model_manifest.json` 比对（本轮已静态比对；运行期再验一次）。
3. **加载门禁（首要）**：跨 Python 版本反序列化 `wait_time_model.pkl` / `anomaly_model.pkl`；记录 backend、`feature_cols`、`default_layer`、`training_meta`。**失败即阻断并回报**。
4. **标准样例**：消费 `integration_samples.json` 的 8 类样例（C1–C8），比对 `actual_wait_min` 与 `expected_range_min`；C8 验证 `ValueError → rule_fallback`。
5. **契约自检**：复现 `compatibility_check`（旧参数一致）与 `fallback_check`（降级）。
6. **重跑压力/敏感性实验**：将 `evaluate_algorithm_models.py` 迁移到 `scripts/`，在新环境运行，输出到 `results/algorithm_evaluation_v12/`（**不覆盖** Phase 1.5 旧结果）。
7. **新旧公平对照**：在**同一测试集**（`sim_test`）比较 v1.1 与 v1.2；因旧 canonical 已被覆盖，需保留旧 pkl 或按 `legacy_comparison.csv` 口径复现并注明。
8. **异常检测 / 推荐验证**：加载并跑标准样例，确认降级与策略。
9. **边界**：篡改副本（完整性失败）、缺失特征（warning 不中断）、非法输入（抛错/截断）。
10. **产出**：`docs/algorithm_phase1_7_report.md` + `results/algorithm_evaluation_v12/*`；**保留**旧模型与旧结果；**任一不通过即回退并报告差异**。

**门禁清单（全部通过方进入 Phase 1.8）**：
- [ ] 跨解释器加载成功
- [ ] SHA-256 与 manifest 一致
- [ ] 8 类样例输出落在预期区间
- [ ] 降级/兼容自检复现
- [ ] 新旧对照结论可解释

---

## 11. 后续整体开发计划是否需要调整

**总体路线合理，无需大改**；建议以下微调：

1. **Phase 1.7 增列「跨 Python 版本反序列化」为首要门禁**（本次新增的最高风险点）。
2. **Phase 1.8 必做项**：统一 `algo_service._rule_wait_minutes` 与 `predictor.rule_fallback_wait` 公式；更新 `ALGO_SOURCE`（commit + 两个 SHA-256）；版本化模型文件管理。
3. **异常检测与跨区域推荐**：维持**不进入 Phase 2**（`integration_policy` 已明确 `offline_only` / `module_kept_not_integrated`）。
4. **Phase 2 影子模式**：接入前需先定义「仿真→真实精度差距」的可接受阈值；影子模式自身风险低（不影响用户可见输出），**可作为真实数据采集的起点**。
5. **数据与二进制**：`sim_*.csv`、`bathroom_female_db.*`、`*.docx`、`*.png` **不入库**（体积/合规），仅保留必要参考件。

---

## 附：本轮交付物与限制

| 项 | 说明 |
| --- | --- |
| 本报告 | `docs/algorithm_phase1_6_report.md` |
| 临时提取 | `/private/tmp/algo_v12/`（`git archive d4f7e41` 解压，独立目录，未覆盖现有文件） |
| 模型 SHA-256 实测 | 与 manifest/README 完全一致（第 6.1 节） |
| 数据规模核对 | 训练/测试行数与 `training_meta` 完全一致（第 4.1 节） |

**本轮限制（务必知悉）**：
- 未反序列化任何新版模型、未执行新版算法代码；**性能指标均为算法组自报**，未独立复现。
- 未运行训练脚本；未合并/拉取/推送分支；未修改 `main.py`/`simulator.py`/前端/Redis/主 `.venv`。
- 结论中的 `RESOLVED/PARTIAL` 基于**静态审查**；最终可信度由 Phase 1.7 独立验证确认。
