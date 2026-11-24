# Phase 1 验证报告：算法独立运行验证与适配层基础建设

> 归属：算法集成
> 版本：v1.0
> 日期：2026-11-24
> 分支：`test/algorithm-integration`（基线提交 `556170f419046fbed63c39d8b50f355578fd2d27`）
> 算法来源：`origin/algorithm` @ `384a360d781ac9336e4f1aa36f848adcafcfcf7a`
> 关联：`algo_service.py`、`algorithms/`、`requirements-algo.txt`、`docs/algorithm_environment.md`

本报告记录 Phase 1（算法独立运行验证与适配层基础建设）的验证过程与结论。
Phase 1 **不接入**正式业务接口（`/predict` / `/recommend` / 异常检测接口均未改动）。

---

## 1. 阶段目标与范围

| 目标 | 是否达成 |
| --- | --- |
| 在 Mac Apple Silicon 环境独立跑通两个模型 | ✅ |
| 建立不污染主 `.venv` 的算法独立环境 | ✅ |
| 建立受控的算法适配层（默认关闭） | ✅ |
| 不破坏现有 MVP（`main.py` / `simulator.py` / 前端 / Redis） | ✅ |
| 不合并、不推送、不重新训练 | ✅ |

范围内：算法文件迁移、独立依赖环境、模型加载与独立推理、适配层基础实现。
范围外：正式 API 接入、模型重训、Redis / 前端改动、业务逻辑改动。

---

## 2. 版本保护与工作区状态

- 分支从 `test/frontend-integration`（HEAD `556170f`）派生为 `test/algorithm-integration`。
- **未** merge `origin/algorithm`，**未** push，**未**改动 `main` / `integration`。
- Phase 1 结束时的 `git status --porcelain`：

```
 M .gitignore            # 仅新增一行 .venv-algo/
?? algo_service.py
?? algorithms/
```

- `git diff --stat HEAD -- main.py simulator.py frontend/ requirements.txt` → **无任何差异**。
- `git fsck --full` → 仅有 3 个悬空 tree（`1b4d78bf`、`4e3e99a8`、`864713d6`），无缺失 / 损坏对象，仓库完整。
- 未使用工具或命令访问 / 恢复回收站中的对象。

---

## 3. 算法文件迁移与来源追溯

从 `origin/algorithm @384a360` 提取，**保留原始实现，未做任何改写**；
`queue_manager.py` 未迁移，`simulator.py` 未替换，未引入 PostgreSQL。

### 3.1 文件 SHA-256

| 文件 | SHA-256 |
| --- | --- |
| `algorithms/wait_time_predictor.py` | `dc0aa4d03838d8eb3f8fe6d5031d8b79a0cb0d6181ab8fb28edf2afe38b2b75c` |
| `algorithms/anomaly_detector.py` | `3384efcaf1abca7e62d8e2a71b47e929398cbac0779b97c3ba08b83caef3429b` |
| `algorithms/recommender.py` | `dfd82c6455a54e6bbbf03d76f85e4328bf1ebd89207a12f3fcafb2e1a21117f7` |
| `algorithms/models/wait_time_model.pkl` | `3d4cacd54ab7968691224650707070f1090ce1b4dcb8405261630078e179dec9` |
| `algorithms/models/anomaly_model.pkl` | `cc4a7b67dadd14dbb3b40d441456d4b64cdc80dcbefcf2045763ec555b81e95a` |

上述 SHA-256 同时固化在 `algo_service.ALGO_SOURCE`，并作为运行期完整性校验的期望值；
`.venv-algo` 实测两个模型文件均 `match=True`。

### 3.2 pickle 路径兼容

两个 `.pkl` 由 `joblib` 序列化，反序列化时按 `__module__` 顶层名
（`wait_time_predictor` / `anomaly_detector`）导入，
因此 `algorithms/` 目录与模块名**不可重命名**，且必须在 `sys.path` 中。
适配层用 `ensure_algo_on_sys_path()`（幂等、加锁）保证。

---

## 4. 独立依赖环境 `.venv-algo`

- 使用 `uv` 创建 Python 3.12.15 独立环境；**主 `.venv` 未变更**。
- 依赖清单固化于 `requirements-algo.txt`（10 项），版本对齐 `origin/algorithm` 训练环境。
- 已加入 `.gitignore`（`.venv-algo/`）。
- Apple Silicon 兼容：LightGBM 依赖 `libomp`，采用「bottle 解包 libomp + `install_name_tool` 补 `@loader_path` + adhoc 重签名」修复；详见 `docs/algorithm_environment.md` 第 3 节。
- `.venv-algo` **不含** FastAPI / uvicorn / redis / PyJWT —— 算法层与 Web 层依赖隔离。

---

## 5. 模型加载与独立推理

### 5.1 等待时间模型（`wait_time_model.pkl`）

```
feature_cols 与源码 FEATURE_COLS 一致 : True
is_trained = True ; use_ml = True
ml.backend = LightGBM
training_meta = {"n_train": 18401, "n_val": 4601,
                 "mae_rule": 13.531, "mae_stat": 0.414,
                 "mae_ml": 0.406, "backend": "LightGBM"}
feature_importance(split) = {queue_len: 17.46, free_stalls: 4.52, load_per_stall: 2.25,
                             hour_seg: 2.10, temperature: 30.71, avg_duration: 35.69,
                             is_peak: 2.22, is_fault_area: 1.43, weekend: 3.62,
                             gender_F: 0.0}
按 training_meta 推导的实际预测层 = LightGBM（mae_ml 0.406 ≤ mae_stat 0.414）
```

### 5.2 异常检测模型（`anomaly_model.pkl`）

`is_trained=True`，`max_duration_min=60`，`sigma_k=3.0`，`IsolationForest(contamination=0.01)`。
规则层 + 3σ + IsolationForest 三层均可用；未训练时规则层仍生效。

### 5.3 跨区域推荐（`recommender.py`，纯计算无模型）

`CrossAreaRecommender(walk_threshold_min=3, min_improve_min=5.0)`；
`cost = wait + walk`，5 个场景断言全部通过。

---

## 6. 三层预测对比与边界测试

场景（`avg_duration≈18.8` 分钟）：

| 场景 | ML | Stat | Rule | predict() |
| --- | --- | --- | --- | --- |
| 零排队(非高峰) | 0.15 | 0.15 | 0.00 | 0.0 |
| 无空闲隔间(高峰, q=10) | 4.09 | 4.52 | **376.00** | 4.10 |
| 高峰-周五(q=12, free=1) | 3.16 | 4.52 | 225.60 | 3.20 |
| 非高峰-午后(q=3) | 2.23 | 2.01 | 9.40 | 2.20 |
| 周末-晚间(q=6) | 2.45 | 3.91 | 37.60 | 2.40 |
| 故障区域-高峰 | 3.39 | 4.52 | 75.20 | 3.40 |

- 输出合法性：全部场景输出有限、非负、单位=分钟。
- 边界输入：负数排队 → `0.0`；温度 `None` → 兜底 20℃ → `3.0`；`free_stalls=0` → `3.0`（无 NaN / 负值）。
- 未训练模型：`predict()` 抛 `RuntimeError: 模型尚未训练`。

> **观察（Phase 1 时点仅记录）**：规则层在高排队时严重高估（q=10/free=0 → 376 分钟），
> 明显违反业务约束；该问题在 Phase 1.5 的 E1 实验中被量化，详见 Phase 1.5 报告。

---

## 7. `algo_service` 适配层设计

| 能力 | 实现 |
| --- | --- |
| 模型路径集中管理 | 模块级常量 `WAIT_MODEL_PATH` / `ANOMALY_MODEL_PATH` |
| 并发安全加载 | `_model_lock` 双重检查锁，单次加载 |
| 输入校验 | `AlgoInputError`（校验失败**不降级、不掩盖**） |
| 单位转换 | `seconds_to_minutes()`（秒 ↔ 分钟，负数拒绝） |
| 来源标识 | `ALGO_SOURCE`（repo / commit / 模型 SHA-256）+ `FEATURE_PROVENANCE` |
| 可控降级 | 模型缺失 / 加载失败 / 推理异常 → 规则降级并置 `degraded=True` |
| 主开关 | `ALGO_ENABLED`，**默认 False**（关闭时一律走规则，不加载模型） |
| 异常粒度 | 不捕获宽泛 `Exception`，按 `ImportError/OSError/RuntimeError/ValueError/KeyError` 分类 |

**未正式接入**：`main.py` 未 import `algo_service`，`/predict`、`/recommend` 与异常检测接口未改动。

---

## 8. 对现有 MVP 的影响

- `main.py` / `simulator.py` / `frontend/` / `requirements.txt` 均**零改动**（§2 已用 diff 证明）。
- Redis 数据与 Key Schema 未改动。
- 因 `ALGO_ENABLED` 默认关闭且无人调用，算法层对运行中的 MVP **零副作用**。
- 新增文件仅位于 `algorithms/`、`algo_service.py`、`docs/`、`requirements-algo.txt`。

---

## 9. 已知缺口与风险（Phase 1 时点）

1. **模型业务有效性未验证**：`temperature` / `avg_duration` / `is_fault_area` 在适配层为代理值 / 近似值，与训练语义存在差异。
2. **运行期完整性校验未在反序列化前执行**：Phase 1 的 `_do_load()` 先 `joblib.load` 后无门禁
   （Phase 1.5 已加固：校验先于反序列化）。
3. **两模型未独立加载**：Phase 1 的 `_do_load()` 用单个 try 块，异常检测加载失败会连带等待时间模型不可用
   （Phase 1.5 已改为独立加载 / 独立失败）。
4. **规则层公式三处不一致**：`main.py`（除 `idle_count`）、`algo_service._rule_wait_minutes`（除 `free_stalls`）、
   算法源码 `RuleBasedWaitEstimator`（`clip(free_stalls, 0.5)` → `free=0` 时放大 2 倍）。
5. **环境未融合**：`.venv-algo` 内模型可跑通 ≠ 主 `.venv` 的 FastAPI 能调用模型。

---

## 10. Phase 1 结论

- 工程运行验证：**通过**（两模型均成功加载，LightGBM 实际推理成功，适配层基础建设完成，MVP 未被破坏）。
- 模型业务有效性：**未通过**（训练标签 / 特征语义 / 规则层行为存在疑点）——据此未批准 Phase 2 正式 API 接入，
  转入 Phase 1.5 模型有效性评估。

---

## 附：Phase 1.5 对本报告的影响

Phase 1.5 按验收要求完成了收尾与加固，以下内容在 Phase 1.5 中修订，以 Phase 1.5 报告为准：

- **第 9 节第 2、3 条缺口已修复**：`_do_load()` 改为「SHA-256 完整性校验 → 反序列化」门禁，
  且两个模型独立加载 / 独立失败，并新增显式重试 `reload_models()`。
  `algo_service.py` 当前 SHA-256 = `96e18ab643e9b4faa0375314787f5c58b5972e30622cbc943771ebad0b554080`。
- 可重复测试脚本：`scripts/verify_algorithm_modules.py`、`scripts/verify_adapter_service.py`（均 PASS）。
- 训练数据与标签审查、控制变量实验结论见 `docs/algorithm_phase1_5_report.md`。
