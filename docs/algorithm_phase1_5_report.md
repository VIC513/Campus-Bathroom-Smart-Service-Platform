# Phase 1.5 报告：训练数据与模型有效性评估

> 归属：算法集成 | 版本：v1.0 | 日期：2026-11-24
> 对应阶段：Phase 1.5（模型有效性评估）
> 分析对象：`origin/algorithm @ 384a360d781ac9336e4f1aa36f848adcafcfcf7a`（只读）
> 运行环境：`.venv-algo`（Python 3.12.15 / lightgbm 4.7.0）
> 关联交付物：`scripts/evaluate_algorithm_models.py`、`scripts/verify_algorithm_modules.py`、
> `scripts/verify_adapter_service.py`、`results/algorithm_evaluation/*.csv`、
> `docs/algorithm_phase1_report.md`、`docs/algorithm_environment.md`

---

## 0. 结论摘要（TL;DR）

1. **训练标签不存在 `max_wait_seconds=360` 截断**。`wait_seconds` 由仿真离散事件涌现，落库最小值 0、最大值 722 秒。360 秒常量只存在于**本仓库 MVP 的 `simulator.py`（SIM_CONFIG）**，且全仓库无任何读取处（dead config），与算法侧完全无关。
2. 标签存在**右删失（right-censoring）**：用户按各自容忍度（问卷 Q5 加权 ≈500s）超时后「放弃排队」，放弃者不产生 `shower_log`，因此数据集只保留「最终等到隔间」的会话。
3. 发现 **1 处目标泄漏 + 线上不可得特征**：`is_fault_area` 取自「该条会话自身」的 `is_fault`（后验回填）。
4. 发现 **规则层预测异常根因**：`RuleBasedWaitEstimator` 用 `np.clip(free_stalls, 0.5)`，`free_stalls=0` 时相对业务语义放大 **2 倍**，且与自身 docstring / MVP `main.py` 规则均不一致；高负载下可输出 >1000 分钟。
5. **LightGBM 相对统计层增益极小**（验证集 MAE 0.406 vs 0.414，约 2%），相对规则层增益显著（13.531 → 0.406）。
6. **建议重新训练**（先修 `is_fault_area` 泄漏与规则层公式），但**不建议**在修正完成前接入 Phase 2 正式接口。Phase 2 推荐「影子模式」+ 独立推理进程。

---

## 1. 训练数据与标签审查结论（B 部分）

### 1.1 数据来源与口径

- 数据源：`origin/algorithm:bathroom_female_db.dump`（5713200 字节，自定义格式 `PGDMP v1.15-0 / pg 16.15`）。
- 环境无 `pg_restore`/`psql`，故以纯 Python 解析 dump 内部的 zlib 分块 COPY 数据：
  - 分块结构（已破解）：= `[1 字节 flag][4 字节 长度(LE)][4096 字节 zlib 段]`，每块 4101 字节，共 **152 块**；
  - 解出 **23002 条** `shower_logs` 记录，19 字段，时间跨度 `2026-08-02 00:01:03 ~ 2026-10-30 23:58:51`。
- **口径一致性校验**：训练脚本 `training_meta` 记录 `n_train=18401 + n_val=4601 = 23002`，与解析出的行数**完全一致**。
  → 可判定：本报告分析的即训练脚本 `SELECT * FROM shower_logs` 所用的同一份数据（强一致推断；模型文件与数据之间无密码学绑定，无法做更强证明）。

### 1.2 `max_wait_seconds=360` 是否参与训练标签生成 → **否**

| 检查点 | 结论 | 证据 |
| --- | --- | --- |
| `train_pipeline.py` 是否出现 360 | **否** | 全文无 `360` / `max_wait_seconds`；标签直接取 `df['wait_seconds']/60` |
| `origin/algorithm` 的 `simulator.py` 是否含 `max_wait_seconds` | **完全不含** | 该仓库用 `survey_config.MAX_WAIT_TOLERANCE ≈ 500s` 做「排队放弃」机制 |
| 本仓库 MVP `simulator.py` 是否使用 360 | 仅 `SIM_CONFIG` 定义，**无读取处** | 全仓库仅 1 处匹配（定义行） |
| 算法侧是否引用 `SIM_CONFIG` | **否** | `algorithms/` 与训练代码均无引用 |
| 落库标签最大值 | **722 秒** | 若曾被 360 截断，max 不可能为 722 |

**结论：360 秒既未参与数据生成，也未参与清洗或训练，不是训练标签的上界。**

### 1.3 截断发生在哪个阶段 → **无硬截断，存在右删失**

- 标签生成：`wait_seconds = int((assign_time - arrival_time).total_seconds())`，由 DES 仿真时钟真实涌现，**无公式、无 clip**。
- 存在的并非截断，而是**行为性右删失**：
  - `survey_config.py` Q5 排队容忍度分布：`0min 13.73% / ≤5min 39.22% / 5-10min 17.65% / 10-15min 5.88% / 15-30min 23.53%`，加权估算 `MAX_WAIT_TOLERANCE ≈ 500s`；
  - `simulator._pop_servable()`：队首用户若 `(now - arrival) > tol`，调用 `_abandon()` —— **只写一条 `cancelled` 票据，不产生 `shower_log`**。
  - 因此落库数据只覆盖「最终等到隔间」的会话；「等到放弃」的长等待被系统性剔除。

### 1.4 是否存在未截断的原始等待时间 → **是**

- `wait_seconds`：min=0，max=**722**（12.03 分钟）> 360s；≥600s 亦存在 13 条。

### 1.5 训练标签统计（n=23002，标签 = `wait_seconds` 秒）

| 指标 | 秒 | 分钟 |
| --- | --- | --- |
| min | 0 | 0.000 |
| max | 722 | 12.033 |
| mean | 40.622 | 0.677 |
| median | 0 | 0.000 |
| p25 / p50 / p75 | 0 / 0 / 13 | 0.000 / 0.000 / 0.217 |
| p90 / p95 / p99 | 169 / 250 / 405.99 | 2.817 / 4.167 / 6.767 |

比例分布：

| 条件 | 条数 | 占比 |
| --- | --- | --- |
| `wait_seconds == 0` | 16958 | **73.724%** |
| `wait_seconds == 360` | 2 | 0.009% |
| `wait_seconds >= 360` | 373 | 1.622% |
| `wait_seconds > 360` | 371 | 1.613% |
| `wait_seconds >= 600` | 13 | 0.057% |

→ 标签高度**零膨胀**（73.7% 为 0，即到达即可入隔间）。**不存在 360 处的堆积**（360 仅 2 条，为巧合）。

其他关键字段：`queue_length_at_start` max=15 / mean=0.680 / median=0（0 值占 78.4%）；`idle_stalls_at_start` **min=1** / max=15 / mean=4.977 / median=3；`duration_seconds` min=120 / max=5380 / mean=1241.9；`temperature` min=-2.4 / max=30.9 / mean=10.76；`is_fault` 1278 条（5.556%）；`hour_of_day` 峰值 21 时(3841)、22 时(3730)、23 时(3394)。

### 1.6 训练集 / 验证集划分方法

- `WaitTimePredictor.train()`：`train_size = int(len(X) * 0.8)`，`X_tr = X[:n]`，`X_va = X[n:]`。
- 上游 `build_wait_dataset()` 先 `df.sort_values('start_time')`，故 X 为**时间序** →
  **严格时间前缀切分（前 80% 时间训练 / 后 20% 时间验证），无 shuffle**。

### 1.7 泄漏与重复审查

| 项目 | 结论 | 依据 |
| --- | --- | --- |
| 时间泄漏 | 无明显 | 时间前缀切分，验证集全部晚于训练集 |
| 训练/验证重复 | 无 | 索引不重叠（严格前缀） |
| **目标泄漏** | **存在** | `is_fault_area = df['is_fault'].astype(int)` 使用**该条会话自身**的 `is_fault`；`is_fault` 在仿真中是「生成完成后由用户反馈回填」的后验标签（`simulator.generate_log` 中 `'is_fault': False`，由 `_assign_faults` 后置回填） |
| `avg_duration` 泄漏 | 无 | 见 1.8 |

### 1.8 `avg_duration` 滚动统计是否严格使用预测时刻之前的数据 → **是**

```python
df['avg_duration'] = (df.groupby('gender')['duration_min']
    .apply(lambda x: x.shift(1).rolling(100, min_periods=1).mean())
    .reset_index(level=0, drop=True))
df['avg_duration'] = df['avg_duration'].fillna(df['duration_min'].mean())
```

- `shift(1)` 剔除当前行，`rolling(100)` 仅回看至多 100 条同性别历史 → **严格因果，无泄漏**。
- 语义注意：它是**同性别、动态滚动的历史均值**，并非固定常量（见第 4 节代理值风险）。

### 1.9 `is_fault_area` 在实际预测时是否可获得 → **否**

- 训练口径 = 「该条会话自身的 `is_fault`」，而 `is_fault` 由**用户反馈在会话结束后回填**。
- 线上预测发生在「用户取号等待」时刻，此时该会话尚未发生、更无反馈 →
  **该特征在预测时刻不可获得，属泄漏特征**。

### 1.10 `feature_importance` 使用 split 还是 gain → **split（LightGBM 默认）**

`wait_time_predictor.WaitTimePredictor.feature_importance()` 使用 `self.ml.model.feature_importances_`，
即 LightGBM 默认 `importance_type='split'`（实测 `importance_type='split'`，`num_trees=400`）。

| 特征 | split 占比 | gain 占比 |
| --- | --- | --- |
| queue_len | 17.46% | **83.36%** |
| load_per_stall | 2.25% | 6.66% |
| avg_duration | **35.69%** | 4.67% |
| temperature | **30.71%** | 3.03% |
| free_stalls | 4.52% | 1.34% |
| weekend | 3.62% | 0.44% |
| hour_seg | 2.10% | 0.22% |
| is_peak | 2.22% | 0.20% |
| is_fault_area | 1.43% | 0.09% |
| gender_F | 0.00% | 0.00% |

→ **split 与 gain 严重不一致**：split 把 `temperature`/`avg_duration` 排到 30%+，但 gain 显示二者实际增益贡献不足 5%；
`queue_len` 在 gain 口径占 **83%**，才是真正的驱动特征。报告与调优应以 **gain** 为准。

### 1.11 规则层 `free_stalls=0` 的计算公式及异常放大原因

`RuleBasedWaitEstimator.predict`：

```python
free_safe = np.clip(free_stalls, 0.5, None)
wait = queue_len / free_safe * avg_dur
return np.clip(wait, 0, None)
```

- `free_stalls = 0` → `free_safe = 0.5` → **wait = 2 × queue_len × avg_duration**，相对「free=1」放大 **2 倍**。
- **与自身 docstring 矛盾**：docstring 写 `queue_len / (free_stalls + 1) * avg`（free=0 → 1×）。
- **与本仓库 MVP `main.py` `/predict` 不一致**：`main.py` 中 `idle_count == 0 → wait_seconds = queue_len * avg_duration`（1×）。
- **训练集从未出现 free=0**：`idle_stalls_at_start` min=1 →
  - 规则层：free=0 时由 clip 放大 2×；
  - ML 层：free=0 属**外推区**（训练无此样本）。
- 放大叠加高队列：E1 中 `queue_len=50, free_stalls=0` → 规则层 **1883.0 分钟**（31.4 小时），严重违反业务约束。

### 1.12 无法验证的项目（不得视为已验证）

| 项目 | 原因 |
| --- | --- |
| 训练数据**原始生成过程**的分布正确性 | 未运行上游 `data_generator.py` / `simulator.py` 重新生成；仅能验证**已落库**数据的统计 |
| 模型文件与数据集的**密码学绑定** | 仅能证明 `n_train+n_val=23002` 与数据行数一致 + SHA-256 记录来源，无法证明该 dump 精确生成该 pkl |
| 线上**真实标签** | 本项目线上尚无真实等待时间采集，E4 的「验证集」为训练脚本自身时间后 20% 切片，非独立真实集 |
| `is_fault` 回填规则的完整业务逻辑 | 仅能从落库结果验证 1278 条（5.556%），回填算法细节未逐行审计 |

---

## 2. 四组控制变量实验结果（C 部分）

实现：`scripts/evaluate_algorithm_models.py`（`.venv-algo` 运行，镜像 `build_wait_dataset` 口径）。
固定基线：`hour=21`（晚高峰段）、`temperature=20.0℃`、`avg_duration=18.83min`；除被扫描变量外其余固定。
CSV 输出目录：`results/algorithm_evaluation/`。

### E1 队列压力实验（`queue_pressure.csv`，54 行）

`queue_len ∈ [0,1,3,5,10,15,20,30,50]` × `free_stalls ∈ [0,1,2,5,10,15]`；`selected_layer` 全部为 `ml`。

| 观察 | 结论 |
| --- | --- |
| 排队人数增加 | 规则层**线性无界增长**（q=0→0，q=50/free=0→1883.0）；统计层缓慢上升（峰值 q=50→31.774）；ML/predict 温和上升后**饱和** |
| 空闲隔间增加 | 规则层反比下降（free=0 时 2× 放大）；统计层/ML 对 free 基本不敏感 |
| 无空闲隔间（free=0） | ML/predict 数值稳定（q=0→0.3，q=10→5.4，q=50→4.6），**无发散**；规则层发散到 >1000 分钟 |
| 高负载饱和 | ML/predict 在 q≥15 后几乎恒定 ≈4.5~4.7（训练集 `queue_length_at_start` max=15，q>15 全属**外推**） |
| 违反业务约束 | 规则层大量输出 >360 分钟（远超用户容忍度 ≈8.3 分钟），属**明显不合理** |

**只记录不改模型**：ML/predict 收敛于 ≈4.6 分钟；规则层在当前公式下不可直接用于生产。

### E2 温度敏感性实验（`temperature_sensitivity.csv`，21 行）

`temperature ∈ [5,10,15,20,25,30,35]`，低/中/高负载；`delta_vs_20C_min` 为相对固定 20℃ 的预测差。

| 场景 | 5℃ predict | 20℃ predict | 最大偏差 |
| --- | --- | --- | --- |
| low | 0.0 | 0.0 | 0.0 |
| mid | 1.8 | 2.6 | **-0.8** |
| high | 3.7 | 4.6 | **-0.9** |

- 规则层/统计层对温度不敏感（规则公式不含 temperature）。
- ML 层：15℃ 及以上完全持平（2.6 / 4.6）；仅低温（5/10℃）略有下降。
- **固定 20℃ 代理值造成的最大预测差异 ≈ 0.9 分钟**（方向为低温→更低等待，业务上略偏，但幅度小）。
- 注意：本实验衡量的是**预测敏感性**，非真实预测误差。

### E3 平均洗浴时长敏感性实验（`duration_sensitivity.csv`，18 行）

`avg_duration ∈ [10,15,18.83,20,25,30]`，低/中/高负载；基线 18.83。

| 场景 | 10 | 18.83 | 30 | 最大偏差 |
| --- | --- | --- | --- | --- |
| low | 0.0 | 0.0 | 0.0 | 0.0 |
| mid | 3.3 | 2.6 | 2.5 | +0.7 / -0.1 |
| high | 5.0 | 4.6 | 6.8 | **+0.4 / +2.2** |
| high（规则层对照） | 120.0 | 225.96 | 360.0 | 3× 线性 |

- 规则层严格线性放大（high 场景 10→120、30→360）。
- ML/predict 影响中等且有非单调性（high 场景 10→5.0、18.83→4.6、30→6.8），**最大偏差 ≈2.2 分钟**。
- **代理值风险**：训练语义为「同性别滚动 100 条 `shift(1)` 均值」（动态），线上代理值为固定常量 18.83min，**语义不一致**。

### E4 模型对照实验（`model_comparison.csv`，48 行）

**重要前提**：本项目**无独立于训练的真实标签集**。此处「验证集」= 训练脚本时间切分后的后 20%（4601 条，前 18401 训练），**与训练同分布**，因此下列数值**不等于独立真实精度**，仅用于**同分布对照**。不得表述为线上精度指标。

未截断标签（overall，n=4601）：

| 层 | MAE(min) | RMSE(min) | 平均有符号误差(min) |
| --- | --- | --- | --- |
| 规则层 rule | 13.531 | 35.853 | **+13.387** |
| 统计层 statistical | 0.414 | 0.902 | -0.017 |
| LightGBM | **0.406** | 0.909 | -0.014 |
| `predict()` 最终 | 0.404 | 0.909 | -0.016 |

分组（未截断标签）：

| 分组 | n | rule MAE | statistical MAE | lightgbm MAE |
| --- | --- | --- | --- | --- |
| low（queue=0） | 3606 | 0.092 | 0.153 | 0.137 |
| mid（queue 1-5） | 859 | **48.108** | 1.303 | 1.329 |
| high（queue≥6） | 136 | **151.461** | 1.726 | 1.694 |

不同标签口径（overall）：

| 标签口径 | rule MAE | statistical MAE | lightgbm MAE |
| --- | --- | --- | --- |
| untruncated（原始） | 13.531 | 0.414 | 0.406 |
| clipped360（人为截断到 360s 作对照） | 0.774 | 0.390 | 0.381 |
| excl>360（剔除 >360s 样本） | 11.850 | 0.354 | 0.348 |

**结论**：
1. 规则层在 `queue≥1` 时**系统性高估**（mid 高估 48 分钟、high 高估 151 分钟），是整体 MAE 的主因；在 `queue=0` 时表现最好（0.092）。
2. **LightGBM 相对统计层增益极小**（0.406 vs 0.414，约 2%；RMSE 甚至略差 0.909 vs 0.902）。
3. **LightGBM 相对规则层增益显著**（13.531 → 0.406）。
4. 统计层/ML 的有符号误差接近 0（无系统偏差），规则层显著正偏（高估）。
5. 「人为截断到 360s」会让规则层 MAE 表面下降到 0.774 —— 说明**用截断标签评价会掩盖规则层的真实高估**，本报告已区分口径。

### E1-E4 实验限制说明

- E1-E3 为**合成输入下的输出对照**，衡量的是各层对输入变化的**敏感性/趋势**，**不是精度指标**。
- E4 为**训练同分布验证集**上的对照，**不是独立真实精度**；真实精度需待线上采集或独立留出集。

---

## 3. 规则层 / 统计层 / ML 层的优势与局限

| 层 | 优势 | 局限（本阶段实测） |
| --- | --- | --- |
| **规则层** `RuleBasedWaitEstimator` | 可解释、无需训练、`queue=0` 时准确（MAE 0.092） | `clip(free,0.5)` 致 free=0 放大 2×；与 docstring/MVP 不一致；`queue≥1` 系统性高估（mid 48min / high 151min）；高负载输出无界（可达 1883min）；不含温度等真实影响 |
| **统计层** `StatisticalCalibrator` | 整体 MAE 0.414、无系统偏差、按 (时段段×队列段) 捕捉非线性；对温度不敏感（不过拟合噪声）；冷启动有线性回归兜底 | 依赖历史分箱表（`min_samples=10`），样本稀疏格回退全局均值；对 `avg_duration` 变化响应弱（high 场景基本不变）；不利用 free_stalls 等特征 |
| **ML 层** LightGBM | 整体最优（MAE 0.406）；对 queue 温和收敛、数值稳定；综合全特征非线性 | 相对统计层**增益仅约 2%**；`queue>15`、`free=0` 属**外推**（训练无样本）；特征重要性 split/gain 严重不一致（temperature/avg_duration 被 split 高估）；依赖 `is_fault_area` 泄漏特征；黑盒 |

**适配层 `algo_service.predict_wait` 的规则降级**（`_rule_wait_minutes`）镜像的是 **MVP `main.py` 语义（free≤0 → 1×）**，而非算法内部 `RuleBasedWaitEstimator`（free=0 → 2×），因此在 free=0 场景**降级结果比算法规则层更安全**。

---

## 4. 特征代理值风险

| 特征 | 线上来源（`FEATURE_PROVENANCE`） | 训练语义 | 风险等级 | 说明 |
| --- | --- | --- | --- | --- |
| `is_fault_area` | `APPROX: count_by_status('fault')>0` | 该条会话**自身** `is_fault`（后验回填） | **高（泄漏）** | 训练用后验标签，线上不可获得 → 必须修正/移除 |
| `avg_duration` | `PROXY_DEFAULT: 18.83min`（SIM_CONFIG 常量） | 同性别滚动 100 条 `shift(1)` 均值（动态） | **中** | 语义不一致；E3 显示 high 场景最大偏差 ≈2.2min |
| `temperature` | `PROXY_DEFAULT: 20.0℃`（当前无数据源） | 仿真生成的真实气温 | 中 | E2 显示最大偏差 ≈0.9min，幅度小但方向略偏 |
| `queue_len` / `free_stalls` | `REAL`（Redis） | 到达时排队长 / 空闲数 | 低 | 语义一致；但训练分布 `free≥1`、`queue≤15`，线上会越界 |
| `load_per_stall` / `hour_seg` / `is_peak` / `weekend` | `DERIVED/COMPUTED` | 一致 | 低 | 无风险 |
| `gender_F` | `CONST: 1.0` | 本项目固定女生 | 低 | 训练集 `gender_F` 恒为 1，重要性 0% |

---

## 5. 需要算法组修正的问题

**P0（阻断上线）**
1. **规则层公式修正**：`RuleBasedWaitEstimator.predict` 的 `np.clip(free_stalls, 0.5, None)` 与其 docstring（`free_stalls+1`）及业务语义矛盾，free=0 时放大 2×。需统一为 `queue_len / (free_stalls + 1) * avg`（或显式声明 free=0 的口径），并加上合理上界。
2. **移除/重定义 `is_fault_area`**：当前取会话自身 `is_fault`（目标泄漏且线上不可得）。应改为「预测时刻可得的区域故障状态」或从特征集移除后重训。
3. **对齐 `avg_duration` 口径**：训练为动态滚动均值，线上为固定常量。需明确线上取数口径（如最近 N 条真实完成会话的滚动均值）并与训练一致。

**P1（影响质量）**
4. **`predict()` 内潜在 bug**：`mask_global = np.isclose(stat_raw, self.training_meta.get('mae_stat', 0), atol=0.01)` 把**统计预测值**与 **MAE 指标**比较，逻辑错误（应为 `_global_mean`）。当前因走 ML 分支未触发。
5. **外推区补数据**：训练集 `idle_stalls_at_start` min=1（无 free=0）、`queue_length_at_start` max=15，E1/E2/E3 中的 free=0 与 queue>15 全属外推。
6. **特征重要性口径**：文档/报告应统一以 **gain** 表述（split 严重失真）。

**P2（长期）**
7. **右删失建模**：排队放弃者不产生日志，模型只学到「等到的人」的分布。建议补充「放弃」事件或采用删失感知建模（如生存分析）。
8. **LightGBM 增益不足**：相对统计层仅 ~2%，需评估是否值得引入黑盒/部署成本；若重训后增益仍不显著，可优先维持统计层。

---

## 6. 是否需要重新训练模型

**需要，但需遵循前置条件，不可直接重训即上线。**

理由：
1. P0-2（`is_fault_area` 目标泄漏）若不先在训练侧修正，重训出的模型仍会延续泄漏特征，甚至放大；
2. P0-1（规则层公式）会污染统计/ML 的对比结论（规则层 MAE 13.5 主要来自公式错误），修正后方能公平评估；
3. P0-3（`avg_duration` 口径）与 P1-5（外推区）决定模型能否覆盖线上分布；
4. 重训目标：验证修正后 ML 相对统计层是否产生**有意义的增益**（当前 ~2% 不足）。

建议流程（Phase 2 前的算法组任务，本项目不改训练代码）：
修正 P0-1/2/3 + P1-4 → 重新生成/补充数据（补齐 free=0、queue>15）→ 重训 → 产出新 `wait_time_model.pkl` 与新 `training_meta` → 本项目仅需**替换模型文件 + 更新 `ALGO_SOURCE` SHA-256**。

---

## 7. Phase 2 推荐集成方案

**总体建议：默认仍关闭 `ALGO_ENABLED`，先以「影子模式」运行，不改变 `/predict`、`/recommend` 的对外返回。**

1. **影子模式（推荐先行）**
   - `main.py` 现有 `/predict`、`/recommend` 保持**原规则输出不变**；
   - 后台并行调用 `algo_service.predict_wait(...)`，将 ML/统计输出**仅记录日志/落库**（不返回前端），用于积累线上对照。
2. **切换条件（全部满足才考虑正式接入）**
   - 算法组完成 P0 修正并重训，且 ML 在**独立验证集**上显著优于统计层（如 MAE 相对提升 ≥10%）；
   - `temperature` / `avg_duration` 具备真实数据源或明确且经确认的代理口径；
   - 完成影子模式下的线上偏差评估。
3. **集成形态（见第 8 节二选一）**：推荐**独立推理进程**，彻底隔离 LightGBM/libomp 依赖。
4. **接口边界**：本阶段**不接入** `/predict`、`/recommend` 正式返回，也不接入异常检测接口；`algo_service` 保持默认关闭。

---

## 8. 运行环境与适配层审查（D 部分）与部署复现方案

### 8.1 规则回退是否与 `main.py` 一致

| 维度 | `main.py /predict` | `algo_service._rule_wait_minutes` | 一致性 |
| --- | --- | --- | --- |
| 公式 | `idle==0 → queue*avg`；否则 `queue/idle*avg` | `free<=0 → queue*avg`；否则 `queue/free*avg` | **一致** |
| 单位 | 秒（`avg=1130s`），末了 `/60` 取 1 位 | 直接用分钟（`18.8333`），取 2 位 | 语义等价，**仅精度/取整不同** |
| 取整 | 非零分支 `int()` 截断秒 | 四舍五入到 2 位分钟 | 有细微差异 |
| 下界 | 无 | `max(0.0, ...)` | 输入非负时等价 |

→ **公式语义一致**；差异仅在精度与取整。另注意：适配层降级规则**不同于**算法内部 `RuleBasedWaitEstimator`（后者 free=0 放大 2×），降级结果更贴近业务。

### 8.2 降级行为

| 触发 | 返回 | 是否降级 |
| --- | --- | --- |
| `ALGO_ENABLED=false` | `source=rule_fallback(disabled)`, `layer=rule` | 否（未启用） |
| 模型缺失 / 完整性校验失败 | `source=rule_fallback(load_failed)` + `error` | 是（`degraded=true`） |
| 推理异常 | `source=rule_fallback(infer_error)` + `error` | 是 |
| 输入非法 | 抛 `AlgoInputError` | 否（业务错误，不掩盖） |
| 异常检测缺 `water_usage_l` | `source=rule_only` + `degraded=true` | 是 |
| 推荐器未启用 | `skipped=true` | 否（未启用） |

→ **任何模型/依赖故障都不抛 5xx**，始终有确定性降级输出。

### 8.3 两个模型是否独立加载与独立失败

**是**。`_do_load()` 将等待时间模型与异常检测模型拆成两个独立 `try/except`，并各自写入
`_load_state["per_model"]["wait"|"anomaly"] = {loaded, error}`。
→ 异常检测模型加载失败**不影响**等待时间预测（反之亦然）。已由 `scripts/verify_adapter_service.py` 验证。

### 8.4 `ALGO_ENABLED` 默认关闭时的行为

实测（未设置环境变量）：`get_status()` 返回 `enabled=false`、`load_attempted=false`、`load_attempts=0`
→ **完全不加载模型**。各入口走降级/跳过（见 8.2）。符合「默认关闭」要求。

### 8.5 模型加载锁及失败后的重试机制

- **锁**：`_model_lock` + 双重检查锁定（`_ensure_models_loaded`），并发下只加载一次。
- **重试**：失败**不自动无限重试**（`attempted` 置位后不再尝试），避免失败风暴；
  提供**显式** `reload_models()`（清缓存 → 重新「完整性校验 → 反序列化」）用于修复环境后手重试。
  `get_status()` 暴露 `load_attempts` 计数。

### 8.6 完整性校验是否在反序列化之前执行

**是（已加固）**。`_do_load()` 顺序：
1. `verify_model_integrity()` —— 对两模型做 **SHA-256 纯文件校验（不反序列化）**；
2. 校验通过才 `WaitTimePredictor.load()` / `joblib.load()`。

已由 `scripts/verify_adapter_service.py::test_integrity_gate()` 用**翻转 1 字节的篡改副本**验证：
篡改模型**未被加载**，失败原因包含「完整性校验失败」。当前两模型 SHA-256 与 `ALGO_SOURCE` **匹配**。

### 8.7 `.venv-algo` 与未来 FastAPI 运行环境的依赖整合方案

> **关键提醒：独立 venv 中的模型可以运行，不代表主 `.venv` 中的 FastAPI 已经能够调用模型。**

现状：算法依赖（lightgbm/scikit-learn/pandas/scipy）**只装在 `.venv-algo`**；主 `.venv` 仅有
FastAPI/uvicorn/redis/PyJWT/websockets/numpy。因此**主服务当前无法在进程内加载模型**。

可选方案（本阶段**不改主 `.venv`**，仅提方案供 Phase 2 决策）：

| 方案 | 做法 | 优点 | 代价 |
| --- | --- | --- | --- |
| **① 主环境扩容** | 将 `requirements-algo.txt` 并入主 `.venv` | 最省事、无 IPC | Web 进程内存/启动成本上升；需在主环境**重复 libomp 修复** |
| **② 独立推理进程**（**推荐**） | FastAPI 通过本地 HTTP/gRPC 调用 `.venv-algo` 内的算法进程 | 依赖与故障域彻底隔离；主 `.venv` 不引入 LightGBM | 多一跳 IPC 与运维复杂度 |
| **③ 容器化** | 算法与 Web 分别镜像、统一编排 | 环境可复现性最好 | 需要容器运行时与编排 |

推荐 Phase 2：优先 **②**（隔离最彻底，避免在主 `.venv` 重复 Apple Silicon libomp 修补），以 **①** 作为最小改造兜底。
无论哪种，都需先完成下列 libomp 修复。

### 8.8 复现步骤（`.venv-algo`）

```bash
cd /Users/vic/Campus-Bathroom-Smart-Service-Platform

# 1) 用 uv 创建 Python 3.12 独立环境（不污染主 .venv）
uv venv --python 3.12 .venv-algo

# 2) 安装算法依赖（严格对齐 requirements-algo.txt）
uv pip install --python .venv-algo/bin/python -r requirements-algo.txt

# 3) Apple Silicon 的 LightGBM/OpenMP 修复（详见 docs/algorithm_environment.md 第 3 节）
LB=.venv-algo/lib/python3.12/site-packages/lightgbm/lib
cp /path/to/libomp.dylib "$LB/"
install_name_tool -add_rpath @loader_path "$LB/lib_lightgbm.dylib"   # 已存在可忽略
codesign -f -s - "$LB/lib_lightgbm.dylib"

# 4) 自检（应当全部 PASS）
.venv-algo/bin/python -c "import numpy,pandas,sklearn,scipy,lightgbm,joblib; print('deps OK')"
.venv-algo/bin/python algo_service.py                     # status + SHA-256 完整性校验
.venv-algo/bin/python scripts/verify_algorithm_modules.py # 模型/推荐模块单测
.venv-algo/bin/python scripts/verify_adapter_service.py   # 适配层门禁/降级/独立加载

# 5) 重跑评估实验（产出 results/algorithm_evaluation/*.csv）
.venv-algo/bin/python scripts/evaluate_algorithm_models.py --data /private/tmp/shower_logs_full.copy
```

约束：`ALGO_ENABLED` 默认关闭；主 `.venv` 未改动；不涉及 Redis / Key Schema 变更。

---

## 附：本阶段交付物清单

| 文件 | 说明 |
| --- | --- |
| `docs/algorithm_phase1_5_report.md` | 本报告 |
| `scripts/evaluate_algorithm_models.py` | E1-E4 实验脚本（`.venv-algo`） |
| `scripts/verify_algorithm_modules.py` | 模型/推荐模块可重复单测（PASS） |
| `scripts/verify_adapter_service.py` | 适配层门禁/降级/独立加载/重试单测（PASS） |
| `results/algorithm_evaluation/queue_pressure.csv` | E1（54 行） |
| `results/algorithm_evaluation/temperature_sensitivity.csv` | E2（21 行） |
| `results/algorithm_evaluation/duration_sensitivity.csv` | E3（18 行） |
| `results/algorithm_evaluation/model_comparison.csv` | E4（48 行） |
| `requirements-algo.txt` | 算法独立环境依赖清单 |
| `docs/algorithm_environment.md` | 算法运行环境与 Apple Silicon libomp 说明 |
| `docs/algorithm_phase1_report.md` | Phase 1 验证报告 |
