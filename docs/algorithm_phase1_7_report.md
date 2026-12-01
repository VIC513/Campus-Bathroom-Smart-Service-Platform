# Phase 1.7 报告：新版算法(v1.2.0)独立运行验证与模型验收

> 归属：算法集成 | 版本：v1.0 | 日期：2026-12-01
> 对应阶段：Phase 1.7（新版算法独立运行验证）
> 验证对象：`origin/algorithm @ d4f7e41`（模型版本 v1.2.0）
> 本地集成检查点：`420160a` ｜ 旧版算法基准：`384a360`
> 运行环境：`.venv-algo`（Python 3.12.15 / macOS arm64）
> 沙箱：`/private/tmp/algo_v12_sandbox`（从只读副本 `/private/tmp/algo_v12` 复制）
> 验证脚本：`scripts/verify_algorithm_v12.py` ｜ 结果：`results/algorithm_evaluation_v12/`
> 前置：`docs/algorithm_phase1_6_report.md`（静态审查已通过）

---

## 0. 结论摘要（TL;DR）

1. **跨平台加载门禁通过（G1 PASS）**：在 **Python 3.12.15 / macOS arm64** 上成功反序列化并推理 **Python 3.14.6 / Windows 训练**的 v1.2.0 模型。Phase 1.6 标记为 UNVERIFIED 的**最高风险已实测解除**。
2. **标准样例与契约通过（G2 PASS）**：C1–C8 全部符合预期（C8 为「应被拒绝」），且**逐值等于组员自报** `integration_samples.json`。
3. **规则层与高负载通过（G3 PASS）**：规则层**不再发散**、上限 60 生效；`q=47` 前后**连续无跳变**；高负载趋势合理。附一条业务缺口：**「所有隔间不可用」无独立处理语义**。
4. **评价复现与新旧对照通过（G4 PASS）**：在**同一独立测试集**上，`model_comparison`（8 分档×4 层）与 `feature_ablation`、`legacy_comparison`、`high_load_grid` **与组员文件逐值一致（MAE 绝对差 = 0.0）**；ML 相对统计层增益 **18.28%**（组员 18.3%）。
5. **后端特征兼容性通过（G5 PASS）**：7 特征均可由现有后端派生；**无需新增数据源**；产出了特征映射表，列出 2 项需确认口径。
6. 异常检测与跨区域推荐**独立验证通过**（接口/边界正常），但**维持离线、不接入后端**。
7. **未修改任何受保护文件**：`main.py`/`simulator.py`/`algo_service.py`/`algorithms/`/`requirements.txt` 均无 diff；未 pull/merge/push/commit。
8. **建议：Phase 1.7 验收通过，批准在人工确认后进入 Phase 1.8**（适配层升级），并落实第 8 节的必做项。

---

## 1. Phase 1.7A：环境与模型加载门禁

### 1.1 前置状态（本轮实测）

| 命令 | 输出 | 说明 |
| --- | --- | --- |
| `pwd` | `/Users/vic/Campus-Bathroom-Smart-Service-Platform` | 原项目目录 |
| `git branch --show-current` | `test/algorithm-integration` | 未切分支 |
| `git status --short` | 仅 `?? docs/algorithm_phase1_6_report.md`、`?? scripts/verify_algorithm_v12.py`、`?? results/algorithm_evaluation_v12/` | 无受保护文件改动 |
| `git rev-parse --short HEAD` | `420160a` | 检查点保留 |
| `git rev-parse --short origin/algorithm` | `d4f7e41` | 新版已 fetch |
| 标签 | `algo-phase1-verified-20261124`、`mvp-baseline-20261122` | 保留 |

### 1.2 环境（`environment_check.json`）

- Python **3.12.15**（`/Users/vic/.../.venv-algo/bin/python`），平台 `macOS-27.2.1-arm64-arm-64bit`。
- 依赖：numpy 2.4.6 / pandas 3.0.3 / scikit-learn 1.9.0 / scipy 1.18.1 / lightgbm 4.7.0 / joblib 1.5.3 —— **与 `model_manifest.json` 训练环境逐项一致**（仅解释器 3.14.6→3.12.15 不同）。
- **主 `.venv` 未改动**。

### 1.3 模型完整性（`model_integrity.json`，本轮实测 SHA-256）

| 文件 | 实测 SHA-256 | 大小 | 与 manifest |
| --- | --- | --- | --- |
| `wait_time_model_v1.2.0.pkl` | `dc933389…bcf87d` | 962546 B | ✅ |
| `wait_time_model.pkl`（canonical） | 同上 | 962546 B | ✅（与版本化逐字节相同） |
| `anomaly_model_v1.2.0.pkl` | `172ea85b…0b242` | 1217074 B | ✅ |
| `anomaly_model.pkl`（canonical） | 同上 | 1217074 B | ✅ |

`canonical_equals_versioned = true`。

### 1.4 加载结果（`model_load.json`）——**跨平台门禁（本轮核心）**

**等待时间预测模型：加载成功 ✅**

| 项 | 值 |
| --- | --- |
| 反序列化 | 成功（Python 3.14.6/Windows 训练 → 3.12.15/macOS 推理） |
| `load()` 耗时 | **5.3 ms** |
| 首次推理耗时 | 597 ms（LightGBM 首次 C++ 调用冷启动，其后 ~1 ms） |
| 首次预测 | `queue=10, hour=21, free=0 → 6.8` 分钟 |
| `model_version` | `v1.2.0` |
| `backend` | `LightGBM` |
| `feature_cols` | 7 特征（与 manifest 一致） |
| `default_layer` | `ml` ｜ `is_trained=True` |
| 参数 | `total_stalls=15`、`max_wait_min=60.0`、`avg_duration_min=20.69`、`queue_train_max=47.0` |
| 类模块路径 | `wait_time_predictor.WaitTimePredictor/{RuleBasedWaitEstimator,StatisticalCalibrator,MLWaitModel}` —— **与 manifest `custom_classes` 一致** |

**异常检测模型：加载成功 ✅**（不阻断主流程）

| 项 | 值 |
| --- | --- |
| 反序列化 | 成功（`joblib.load` → `AnomalyDetector`） |
| `load()` 耗时 | 6.08 ms ｜ 首次推理 3.5 ms |
| `is_trained` | True ｜ `_water_median` = 135.7 |
| 首次检测 | `duration=15, water=80, hour=20 → 正常` |

**结论**：Phase 1.6 中标记为 **UNVERIFIED** 的「跨 Python 版本 / 跨平台反序列化」已实测通过，风险降级。

---

## 2. Phase 1.7B：标准样例与接口契约验证

### 2.1 C1–C8（`integration_samples_results.csv`）

| 例 | 输入(摘要) | 预期区间(分) | 实际 | 层 | PASS |
| --- | --- | --- | --- | --- | --- |
| C1 零排队有空闲 | q=0,f=8,h=15 | [0,0.5] | **0.0** | ml | ✅ |
| C2 正常低负载 | q=2,f=5,h=20 | [0,3] | **2.1** | ml | ✅ |
| C3 中等负载 | q=6,f=2,h=20 | [1,7] | **3.2** | ml | ✅ |
| C4 高峰高负载 | q=12,f=0,h=21 | [5,20] | **8.2** | ml | ✅ |
| C5 无空闲隔间 | q=8,f=0,h=21 | [3,15] | **6.1** | ml | ✅ |
| C6 部分隔间故障 | q=5,f=1,h=20,is_fault_area=1 | [1,12] | **3.2** | ml | ✅ |
| C7 特征缺失 | q=6,h=21（缺 free） | [0,25] | **4.8** + warning | ml | ✅ |
| C8 非法输入 | q=6,f=2,h=**25** | （应拒绝） | `ValueError` → rule_fallback | rejected | ✅ |

- C7 正确返回 warning「free_stalls 缺失，按 0（保守）处理」；C8 正确抛 `ValueError`。
- **与组员自报 `integration_samples.json` 逐值一致**（C1–C7 数值完全相同，C8 同为 `rejected`）。
- **说明**：读取的是组员生成的 `integration_samples.json` 中的**输入与预期区间**，实际输出由本轮独立调用产生；**未修改任何预期值**。

### 2.2 边界与契约（`edge_case_results.csv`）

| 用例 | 结果 | 判定 |
| --- | --- | --- |
| 旧参数兼容 | `without=5.3` / `with=5.3`（temperature=40,avg=18.83,is_fault_area=1）→ `identical=true` | ✅ 向后兼容 |
| 被删特征无影响 | temperature∈{-20,0,20,45}、avg∈{2,18.83,20.69,90}、is_fault_area∈{0,1} 输出**全部 5.3** | ✅ 真删 |
| `safe_predict`（已加载） | 返回 5.3，`layer=ml`，无 warning | ✅ |
| `safe_predict`（未加载） | 返回 **8.3**，`layer=rule_fallback`，warning 含 `RuntimeError` | ✅ 降级 |
| `predict`（未加载） | 抛 `RuntimeError: 模型尚未训练` | ✅ |
| `rule_fallback_wait(50,0)` | **60.0**（封顶） | ✅ |
| `rule_fallback_wait(0,5)` | 0.0 | ✅ |
| `rule_fallback_wait(-3,-1)` | **1.3**（截断为 (0,0)→avg/(N+1)=1.29375） | ✅ |
| `rule_fallback_wait(None,None)` | 1.3 | ✅ |
| 缺失 free / queue | 4.8 / 0.0 + warning，不中断 | ✅ |
| 非法 hour(25 / -1) / 非法 queue("abc") | 抛 `ValueError` | ✅ |
| **NaN queue** | → 0.0（`nan_to_num`），**不中断、无 warning** | ⚠ 见下 |
| **Inf queue** | → **60.0**（`posinf=1e3` → clip） | ⚠ 见下 |
| NaN free | → 3.9（按 0 处理） | ⚠ 见下 |
| 负值 queue / free | 截断为 0 + warning | ✅ |
| free>总隔间数 | 截断为 15 + warning | ✅ |

**发现（P2，非阻断）**：`NaN/Inf` 输入**不被 `_validate_single` 拦截**，而是落到 `build_features` 的 `np.nan_to_num`（NaN→0、+Inf→1e3）。表现为「不中断但**无 warning**」，与官方文档 `missing_feature` 的「均写入 warnings」不完全一致。建议 Phase 1.8 在适配层对 `NaN/Inf` 显式判非法或补 warning。

### 2.3 与现有 `algo_service.py` 的行为差异（**本阶段未修改 `algo_service.py`**）

| 维度 | `algo_service.predict_wait`（现有） | 新版 `WaitTimePredictor` |
| --- | --- | --- |
| 非法输入 | `AlgoInputError`（负值/非法 hour 抛错，**不降级**） | hour 抛 `ValueError`；**queue/free 负值截断为 0** |
| NaN/Inf | 未显式处理 | 不中断（nan_to_num），无 warning |
| 规则降级 | `free<=0 → queue*avg`（1×），`avg=18.83` | `free=0 → avg/(N+1)+q_eff/N*avg`，`avg=20.69`，封顶 60 |
| 返回值 | dict（source/layer/degraded…） | float（分钟，1 位小数）/ `predict_detail` dict |

→ 需在 Phase 1.8 统一（见第 8 节）。

---

## 3. Phase 1.7C：规则层与高负载压力测试

数据：`queue_pressure.csv`（14 队列档 × 4 空闲档 × 3 时段档，含合成边界标记）、`queue_continuity.json`、`all_stalls_unavailable.json`、`high_load_comparison.csv`。

### 3.1 关键结论

1. **规则层不再发散**：`rule_min` 在 q≥47、f=0 时为 **60.0**（封顶）；q=40,f=0 → 56.47（未触顶）。旧版同输入可达 1883 分钟。
2. **是否「仅靠封顶掩盖公式问题」**：**否**。规则公式 `(free==0? avg/(N+1):0)+max(q-free,0)/N*avg` 本身线性、无奇异点；封顶仅在 q≳45（f=0）后生效，是**展示上界**而非「掩盖发散」。
3. **高负载趋势合理**：`predict_min` 随 q 单调非降；q=10→30（f=0）时 predict 6.8→13.0；q≥47 后按斜率外推。
4. **q=47 前后无异常跳变**：`queue_continuity.json` 显示 f=0 时 `47→48` 增量 **+1.4**，`48→49` +1.4，`49→50` +1.4 —— **连续**（斜率 = avg/N = 20.69/15 ≈ 1.379）。序列表中 50→60 的 +13.8 是**10 步线性累积**，非跳变。
5. **尾段外推连续**：`predict_preclip = base + max(q_eff−47,0)/15×20.69`，与训练段无缝衔接。
6. **预测无异常下降**：全档单调。
7. **「所有隔间不可用」无独立语义**：模型无故障输入，`free_stalls=0` 与「全忙」等价（`all_stalls_unavailable.json`：q0→0.9、q5→4.2、q20→10.5）。**这是业务缺口**（见第 7 节）。

### 3.2 截断前结果可否获取

`predict()` 内部 `np.clip(base,0,60)` **无独立 API 暴露截断前值**；但可**手动复算**：第三层 `ml_raw = predictor.ml.predict(X)` 可公开获取，外推量 = `max(q_eff−queue_train_max,0)/total_stalls×avg`。脚本已输出 `predict_preclip_min` 列（如 q60_f0：`ml_raw=13.832` + 外推 `17.93` → preclip `31.76` → 展示 `31.8`），**证明截断是可分离、可追溯的**。

### 3.3 高负载网格（与组员 `high_load_report_v3.csv` 逐值一致）

| 段 | rule | stat | ml_raw | predict() |
| --- | --- | --- | --- | --- |
| q47_f0 | 60.0 | 9.212 | 13.832 | 13.8 |
| q60_f0 | 60.0 | 9.212 | 13.832 | **31.8**（外推） |
| q60_f2 | 60.0 | 9.212 | 13.022 | **28.2** |
| q60_f5 | 60.0 | 9.212 | 12.071 | **23.1** |

→ 证实 Phase 1.6 的判断：`q60_*` 的 predict 值来自**尾段外推**（分布外）。

---

## 4. Phase 1.7D：特征敏感性与数据契约

数据：`feature_sensitivity.csv`、`feature_mapping.json`。

### 4.1 敏感性（基线 q=8,f=2,h=20,wk=0,F → 5.1）

| 特征 | 变化范围 | 输出范围 | 结论 |
| --- | --- | --- | --- |
| `queue_len` | 0→60 | 0.0→28.3 | **主导**（与 `feature_importance_gain` queue_len 74.43% 一致） |
| `free_stalls` | 0→15 | 5.9→4.8 | 弱（-0.3） |
| `hour` | 0~23 | 4.6~5.3 | 弱（峰值段 +0.2） |
| `is_weekend` | 0/1 | 5.1/5.1 | 本邻域 0 影响 |
| `gender` | F/M | 5.1/5.1 | **0 影响**（消融 E=D） |
| `temperature`(已删) | -20~45 | 5.1 | **0 影响 ✅** |
| `avg_duration`(已删) | 2~90 | 5.1 | **0 影响 ✅** |
| `is_fault_area`(已删) | 0/1 | 5.1 | **0 影响 ✅** |

### 4.2 特征映射表（`feature_mapping.json` 摘要）

| 模型特征 | 后端来源 | 可验证 | 备注 |
| --- | --- | --- | --- |
| `queue_len` | Redis 队列长度 | ✅ | 需确认是否含本用户 |
| `free_stalls` | 隔间 `status==idle` 数 | ✅ | 训练为「取号时刻」，需确认等价性 |
| `load_per_stall` | 内部派生 `q/(f+1)` | ✅ | 后端不传 |
| `hour_seg`/`is_peak` | 系统时间派生 | ✅ | — |
| `weekend` | 系统日期 | ✅ | — |
| `gender_F` | 固定 1 | ✅ | 重要性 0 |

- **状态映射**：`idle` 计入 `free_stalls`；`reserved/occupied/cleaning/fault` **均不计入**（不可用）。
- **常量口径**：模型 `avg=20.69`（问卷中位数）vs 后端 `SIM_CONFIG avg=18.83`。
- **ML 特征 vs 规则常量**：`avg_duration` 已从 **ML 特征**删除，但**规则层仍用它作为固定常量 20.69**——两者是不同层面的「删除」，勿混淆。
- **训练/推理口径一致性**：7 特征口径一致；**唯一未闭合项**是 `free_stalls` 的「取号时刻 vs 当前时刻」语义。

---

## 5. Phase 1.7E：独立评价与新旧模型公平对照

数据：`model_comparison.csv`、`model_comparison_vs_teammate.csv`、`feature_ablation.csv`、`legacy_comparison.csv`、`high_load_comparison.csv`、`inference_time.csv`、`inference_latency.json`、`ml_vs_statistical.json`、`test_independence.json`。

### 5.1 复现组员结果（同一独立测试集 `sim_test`，n=3292）

**`model_comparison_vs_teammate.csv`：8 分档 × 4 层，MAE 绝对差全部 = 0.0**（完全复现）：

| scope | rule | stat | lightgbm | predict() |
| --- | --- | --- | --- | --- |
| overall | 4.8854 | 1.4069 | **1.1497** | 1.1500 |
| queue_6_10 | 6.3820 | 3.6203 | **2.1716** | 2.1716 |
| queue_11_15 | 11.6949 | 2.8723 | **2.5836** | 2.5854 |
| queue_gt15 | 19.3447 | **2.3319** | 2.6298 | 2.6304 |
| free_0 | 9.7412 | 2.7413 | **2.2923** | 2.2930 |
| peak_21_23 | 8.7184 | 2.4150 | **1.9978** | 1.9982 |

- `feature_ablation.csv` **逐值一致**（A 1.2267 / B 1.2206 / C 1.1548 / **D 1.1497** / E 1.1497 / F 1.1503）。
- `legacy_comparison.csv` **逐值一致**（旧 9 特征 1.2267、旧 10 特征 1.2266、新 7 特征 1.1497）。
- `high_load_comparison.csv` grid 段**逐值一致**。

### 5.2 ML 相对统计层增益

`ml_vs_statistical.json`：overall `stat=1.4069 → ml=1.1497`，**增益 0.2572 分钟（18.28%）**，与组员 18.3% 一致。**复现成功**。

### 5.3 推理耗时与失败率（`inference_time.csv` / `inference_latency.json`）

| 层 | 单条 P50 | 单条 P95 | 单条均值 |
| --- | --- | --- | --- |
| rule | 0.0038 ms | 0.0040 ms | 0.0039 ms |
| statistical | 0.0487 ms | 0.0575 ms | 0.0501 ms |
| lightgbm | 0.216 ms | 0.237 ms | 0.218 ms |
| **predict()** | **0.994 ms** | **1.091 ms** | 1.003 ms |

- 批量 predict()（3292 行）总耗时见 CSV；**推理失败率 0.0%**（无非有限值）。
- **注意**：LightGBM 首次调用有 ~0.5s 冷启动（见 1.4），**确认应在服务启动时预热**。

### 5.4 新旧公平对照的限制（必须披露）

- 身份：`legacy_comparison` 是**按 v1.1 特征口径在同一测试集上重训**的复现，**非旧模型文件实测**（组员 note 已说明旧模型包被覆盖）。本轮**未改动旧模型**，也未找到可用旧 pkl，故无法做「旧文件 vs 新文件」的端到端对照。
- 样本/标签/单位：新旧**完全一致**（同 `sim_test`、同 `wait_seconds/60` 标签、同分钟单位）。
- 旧版额外特征（`temperature`/`avg_duration`/`is_fault_area`）按**原训练定义**构造（滚动均值 `shift(1).rolling(100)`；`temperature` 直取；`is_fault` 直取）。
- **未跨数据集比较** MAE。

### 5.5 测试集独立性（`test_independence.json`）

- 训练=`sim_base`(seed 20261124)+`sim_peak`；测试=`sim_test`(seed 20261125)；**场景标签无交集**。
- 静态核查 `train_pipeline.py`：模型选择仅用训练集内 8:2 验证集；`sim_test` 仅出现在 `evaluate_independent_test`（最终评价）。
- **证据等级：中**（仿真域内独立、未参与选择；但**非真实业务数据**，且测试集由组员在 Python 3.14.6 生成，本轮未重生成）。
- **本测试集最大值 q_max=32，无样本 >47**，故测试集**未触发尾段外推**，`predict()≈ml`（差值 0.0003）。

### 5.6 特征重要性口径

`training_meta.json`：`split`（queue_len 53.21）vs `gain`（queue_len **74.43**、load_per_stall 24.85）。**两者并报**，不把分裂次数解释为因果贡献；`gain` 更能反映预测贡献（queue_len 主导）。

---

## 6. Phase 1.7F：排队放弃与删失分析

数据：`censoring_analysis.csv`（本轮从 6 个仿真 CSV 重算）、`censoring_analysis.json`。

- **复现**：peak `>30` 档放弃率 **73.06%**（与组员 `censoring_report.csv` 一致）。
- **放弃 vs 完成**：`abandoned` 用户不产生完成洗浴日志（无监督标签）；`served`（完成）才进入监督标签。
- **训练/评价仅含 served** → **存在选择偏差**。
- **预测目标**：**「愿意等待者（served）获得服务前的等待时间」**，**非**「所有到访者离开队列前的时间」。
- **适用范围**：低负载（q≤5，放弃率低）可靠；高负载（q>30，放弃率 73%–82%）**仅代表 served 子群，应作保守上界参考**。
- **本轮未开展**删失感知建模/重训（遵守约束）。

---

## 7. Phase 1.7G：异常检测与跨区域推荐

数据：`anomaly_recommendation_verification.json`。

### 7.1 异常检测（独立复现，n_eval=3292，fault=114）

| 指标 | 本轮复现 | 组员报告 |
| --- | --- | --- |
| with_water recall | **0.0175** | 0.0175 ✅ |
| with_water FPR | **0.0107** | 0.0107 ✅ |
| 混淆矩阵 | TP=2, FP=34, FN=112, TN=3144 | — |
| precision / F1 | **0.0556 / 0.0267** | （报告未给） |
| degraded（无用水量）recall / FPR | **0.0088 / 0.0022** | 0.0088 / 0.0022 ✅ |

- **recall 定义**：`被判定异常的故障会话 / 全部故障会话`；故障标签来自仿真 `is_fault`（**用户反馈类故障**，传感器特征难以识别）→ recall 低是**预期**，非缺陷。
- **缺 `water_usage_l`**：`detect(..., water=None)` → `degraded=True`，跳过用水规则，ML 用训练中位数替代。
- **时长规则**：`duration>60min` 或 `duration>μ+3σ`（需 `history_durations`）。
- **职责边界**：线上故障以**用户反馈为唯一依据**；本模块仅离线/巡检。
- **标准样例** 4 例行为正确（正常 / 超长占用 / 用水偏低 / 用水偏高）。

### 7.2 跨区域推荐

- 接口兼容，4 场景行为正确：A 拥挤→推荐 B（省 32 分钟）；差别不大→不推荐；步行超 3 分钟阈值→不推荐；无候选→不推荐。
- 策略：`cost=wait+walk`，取最优；`walk>3min` 或 `节省<5min` 不推荐。
- **维持离线**：`module_kept_not_integrated`（缺真实多区域步行/等待数据）。
- 两者**均不作为等待时间预测模块的强制通过条件**。

---

## 8. 验收门禁（G1–G5）

| 门禁 | 结论 | 证据 | 剩余问题 |
| --- | --- | --- | --- |
| **G1** 等待时间模型完整性及跨平台加载 | **PASS** | `model_load.json`：3.14.6/Win 训练 → 3.12.15/macOS 加载成功，首推 6.8 分钟；SHA-256 与 manifest 一致 | LightGBM 首次调用 ~0.5s 冷启动，需预热 |
| **G2** 标准样例及接口契约 | **PASS** | `integration_samples_results.csv`：C1–C8 全过，逐值等于组员 | NaN/Inf 输入不被拦截、无 warning（P2） |
| **G3** 规则层、高负载及边界行为 | **PASS** | `queue_pressure.csv`/`queue_continuity.json`：无发散、封顶 60、q=47 连续、单调 | 「全部隔间不可用」无独立语义；free=0 有 ~0.9 分钟 ML 底噪 |
| **G4** 模型评价复现及新旧公平对照 | **PASS** | 8 分档×4 层 MAE 绝对差=0.0；消融/新旧/高负载逐值一致；增益 18.28% | 旧版为**特征口径复现**（旧包已覆盖），非旧文件实测 |
| **G5** 现有后端特征兼容性及后续适配可行性 | **PASS** | `feature_mapping.json`：7 特征均可派生，无需新数据源 | `free_stalls` 取号时刻口径、`queue_len` 是否含本用户需确认 |

**无 FAIL / BLOCKED。** 需人工接受的限制（CONDITIONAL 项）：
1. G4 的旧版对照为**特征口径复现**而非旧模型文件实测；
2. 所有指标基于**仿真数据**，非真实业务精度；
3. 高负载预测仅代表 **served 子群**（选择偏差）；
4. `sim_test` 由组员在另一环境生成，**证据等级为中**。

---

## 9. 受保护文件与约束核查

- **未修改**：`main.py`、`simulator.py`、`algo_service.py`、`algorithms/**`、`requirements.txt`、`frontend/**`（`git diff --stat` 为空）。
- **未执行**：`git pull/merge/push/commit`、分支切换、工作区重置、`train_pipeline.py`、修改 pickle。
- **未改动**：主 `.venv`、Redis、`requirements-algo.txt`。
- 新增（未跟踪，未提交）：`docs/algorithm_phase1_6_report.md`、`docs/algorithm_phase1_7_report.md`、`scripts/verify_algorithm_v12.py`、`results/algorithm_evaluation_v12/`。
- 沙箱 `/private/tmp/algo_v12_sandbox` 为临时目录，未污染项目。

---

## 10. 交付物清单

| 文件 | 内容 |
| --- | --- |
| `scripts/verify_algorithm_v12.py` | 独立验证脚本（沙箱加载、1.7A–1.7G，可复现） |
| `results/algorithm_evaluation_v12/environment_check.json` | 环境与依赖 |
| `…/model_integrity.json`、`…/model_load.json` | 完整性、加载结果 |
| `…/integration_samples_results.csv` | C1–C8 |
| `…/edge_case_results.csv` | 边界与契约 |
| `…/queue_pressure.csv`、`…/queue_continuity.json`、`…/all_stalls_unavailable.json` | 压力测试 |
| `…/feature_sensitivity.csv`、`…/feature_mapping.json` | 敏感性与映射 |
| `…/model_comparison.csv`、`…/model_comparison_vs_teammate.csv`、`…/feature_ablation.csv`、`…/legacy_comparison.csv`、`…/high_load_comparison.csv` | 评价与对照 |
| `…/inference_time.csv`、`…/inference_latency.json` | 耗时 |
| `…/ml_vs_statistical.json`、`…/test_independence.json` | 增益与独立性 |
| `…/censoring_analysis.csv`、`…/censoring_analysis.json` | 删失 |
| `…/anomaly_recommendation_verification.json` | 异常检测与推荐 |
| `…/summary.json`、`…/gate_status.json`、`…/sandbox_manifest.json` | 汇总与门禁 |

**复现命令**：
```bash
.venv-algo/bin/python scripts/verify_algorithm_v12.py
```

---

## 11. Phase 1.8 建议（待人工批准）

1. **适配层升级**：统一 `algo_service._rule_wait_minutes` 与 `rule_fallback_wait` 公式（`avg/(N+1)`、封顶 60）；`avg` 18.83→20.69 需产品确认。
2. **更新 `ALGO_SOURCE`**：commit `384a360→d4f7e41`；`wait_time_model.pkl` SHA→`dc933389…`；`anomaly_model.pkl` SHA→`172ea85b…`。
3. **输入校验收口**：在适配层拦截 `NaN/Inf`，与 `_validate_single` 语义对齐（补 warning 或判非法）。
4. **模型预热**：服务启动时执行一次 `predict()`，消除 LightGBM 冷启动。
5. **口径确认**：`free_stalls`（取号时刻 vs 当前）、`queue_len`（是否含本用户）。
6. **部署形态**：沿用「独立推理进程（`.venv-algo`）」，主 `.venv` 不引入 lightgbm。
7. **异常检测/跨区域推荐**：维持离线，不进入 Phase 2。

---

## 12. 与 Phase 1.6 结论的差异修正

| Phase 1.6 静态结论 | Phase 1.7 运行结论 |
| --- | --- |
| 跨 Python 版本反序列化 = **UNVERIFIED** | **实测 PASS**（G1） |
| P1-5 外推区 = PARTIAL | 维持 PARTIAL：`queue_train_max` 47、测试集 q_max 32 未触外推；但 q>47 仍外推 |
| P2-7 删失 = PARTIAL | 维持 PARTIAL：已量化，未建模（本轮确认选择偏差存在） |
| 性能指标「组员自报」 | **已独立复现且逐值一致**（G4） |
