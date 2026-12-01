# Phase 1.8 交付报告：新版算法迁移与运行期适配层升级

> 归属：算法集成 · 日期：2026-12-01 · 分支：`test/algorithm-integration`
> 冻结基线：算法来源 `d4f7e41` / 模型 `v1.2.0` / 旧版算法 `384a360` / 原业务代码基线 `420160a`
> 结论：**Phase 1.8B–H 完成，门禁 H1–H7 全部 PASS（详见 §10）**，暂停待人工验收。
> 运行期契约详见 [algorithm_runtime_contract.md](algorithm_runtime_contract.md)。

---

## 1. 历史成果固化记录（Phase 1.8A）

按人工批准 A3，采用两个独立提交固化历史成果（**未使用 `git add .`**，**未 push**）：

| 提交 | 短哈希 | 完整哈希 | 内容 | 提交信息 |
|---|---|---|---|---|
| Commit 1 | `f26de5a` | `f26de5a1ecc1d0e23097813b62e1ec6a2f8b439c` | `docs/algorithm_phase1_6_report.md` | `docs(algorithm): add Phase 1.6 delivery review report` |
| Commit 2 | `1b0da5f` | `1b0da5f0dfbdbccc29cae539d4857670fb1dec42` | `scripts/verify_algorithm_v12.py`、`docs/algorithm_phase1_7_report.md`、`results/algorithm_evaluation_v12/` | `test(algorithm): add Phase 1.7 independent runtime verification script and results` |

- **当前 HEAD**：`1b0da5f0dfbdbccc29cae539d4857670fb1dec42`
- **检查点标签**：`algo-v12-verified-20261201` → 提交 `1b0da5f`（未覆盖已存在标签，未强制）
- **提交前检查**：staged diff 逐文件确认；无敏感信息；模型文件仅为 Phase 1.7 结果，无密钥/凭据。
- 上述授权仅适用于历史成果固化，**不代表授权自动提交 Phase 1.8 新增代码**。

---

## 2. 新版算法迁移清单（Phase 1.8B）

从**固定提交 `d4f7e41`** 提取（`git show d4f7e41:<path>` 单文件提取，**未合并 algorithm 分支、未从远程 HEAD 获取**）。

**目录**：`algorithms/v1.2.0/`（文件系统版本目录）

| 文件 | SHA-256（与 SOURCE.json 一致） |
|---|---|
| `wait_time_predictor.py` | `f18fd8b872a429db72826a760add15191609f9e62a9e3e51232e0444b70dace0` |
| `anomaly_detector.py` | `fc05ed1ec9b5475b7b083df2f9c1d8ff6edb7410752ae4a6ad9a01d213088272` |
| `recommender.py` | `d8fb3096ec792cf3b844b9060c318a0e4bfa161cab97182f501404bd65801fa9` |
| `model_manifest.json` | `72174a7820d43ed249efe80385f6e7676c6e7578a0719a26fbce417cd726a27f` |
| `contract/integration_contract.py` | `837fbb18a074723bd56d4e1ce6131d3ce0f58af9a58e3791ff2e925495407717` |
| `contract/integration_samples.json` | `032ed5cfe0078db0b7b94b1134f88069449410cd4aefeb6fe77b130df5d97ebc` |
| `SOURCE.json` | 迁移证据（来源提交、逐文件 SHA-256、依赖、冻结说明） |
| `models/wait_time_model.pkl` | `dc9333891d972566a330d55c58d6b4bae70fde1b246f584ad4804af0cebcf87d` |
| `models/anomaly_model.pkl` | `172ea85bea8bd752401473057d6bb9a871517f6c133a556a700f064a2de0b242` |

复核结论：
- 源码与模型 SHA-256 **逐一比对 d4f7e41 blob 一致**；
- `SOURCE.json` 与 `model_manifest.json` 一致（`canonical_alias` 指向 v1.2.0 版本化模型）；
- 模型实际加载的 **Python 模块路径**经独立子进程核对为 `algorithms/v1.2.0/wait_time_predictor.py`（见 §9 N 组）；
- **模型不重复保存**：canonical 与 versioned 在 d4f7e41 中逐字节一致，仅保存一份；
- 旧版 `algorithms/*.py` 与 `algorithms/models/` **原位保留、可独立加载运行**（10 特征模型，见 §9 N 组）；
- `v1.2.0` 仅作文件系统版本目录，**不作为常规 Python 包名导入**；
- 未修改新版算法内部预测逻辑。

---

## 3. 最终目录结构（Phase 1.8 相关）

```
Campus-Bathroom-Smart-Service-Platform/
├── algo_service.py                     # [改] 唯一运行期适配入口（Phase 1.8 升级）
├── algo_runtime/                       # [新] 独立推理运行时（仅标准库）
│   ├── __init__.py
│   ├── protocol.py                     # IPC 协议 v1.0（编解码/校验/常量）
│   ├── client.py                       # 常驻推理子进程客户端（生命周期/并发/超时）
│   └── inference_worker.py             # 独立推理进程（.venv-algo 内运行）
├── algorithms/
│   ├── *.py, models/                   # [保留] 旧版算法（384a360），运行期不加载
│   └── v1.2.0/                         # [新] 版本化新版算法
│       ├── wait_time_predictor.py / anomaly_detector.py / recommender.py
│       ├── SOURCE.json / model_manifest.json
│       ├── contract/                   # 离线契约对照（运行期不加载）
│       └── models/                     # wait_time_model.pkl / anomaly_model.pkl
├── scripts/
│   ├── verify_adapter_service.py       # [改] 适配层回归（对齐 Phase 1.8 语义）
│   └── verify_algorithm_runtime.py     # [新] Phase 1.8H 运行时验证
├── docs/
│   ├── algorithm_runtime_contract.md   # [新] 运行期接口契约与设计
│   └── algorithm_phase1_8_report.md    # [新] 本报告
└── results/algorithm_integration_v12/  # [新] 1.8H 结果 JSON
```

---

## 4. 运行期接口契约

唯一运行期入口 `algo_service.predict_wait(...)`；输入特征契约 8 项、后端映射表 11 项、
输出可观测性字段 15 项、错误语义三类。**新版删除的 `temperature / avg_duration / is_fault_area`
不再作为 ML 必要输入**（仅兼容保留，传入即忽略）。详见 [algorithm_runtime_contract.md](algorithm_runtime_contract.md) §2。

---

## 5. IPC 协议说明

UTF-8 逐行 JSON-over-stdio，`PROTOCOL_VERSION=1.0`；请求含 `protocol_version/request_id/action/payload`，
响应含 `protocol_version/request_id/status/result/error`；支持 `health/model_info/predict_wait/shutdown`；
`request_id` 严格配对；stdout 仅协议、日志走 stderr；每条 flush；持续消费 stderr；
非有限数值禁止进入协议（`allow_nan=False`）；单行上限 65536 字节。
详见 [algorithm_runtime_contract.md](algorithm_runtime_contract.md) §3。

---

## 6. 进程生命周期设计

延迟/显式启动、启动超时、**先 SHA-256 校验后反序列化**、模型一次性常驻、健康自检、
重复请求复用、推理超时、退出检测、有限重启 + 指数退避、正常关闭、异常退出资源回收；
迟到响应按 `request_id` 丢弃不污染后续；写侧串行 + 有界在途并发（`max_inflight=4`）；
最小化环境变量、显式工作目录、不开放网络端口。详见 [algorithm_runtime_contract.md](algorithm_runtime_contract.md) §4。

---

## 7. 规则降级策略

四层互斥：`mvp_rule`（算法关闭）/ `v12_rule`（ML 故障降级，**纯 Python 不依赖 ML 库**）/ `statistical` / `ml`。
- 算法关闭时**原 MVP 行为不变**（`free==0 ? queue*avg : queue/free*avg`，`avg=1130/60`）；
- v1.2.0 规则回退公式 `wait=(f>0?0:avg/(N+1))+max(q-f,0)/N*avg`，`N=15/avg=20.69/封顶60`；
- **非法输入不伪装为正常预测**；**模型运行故障与输入非法采用不同错误语义**；
- **60 分钟封顶记录上限**；截断前值未经可靠保留，**不伪造**（不输出 `uncapped_wait_minutes`）。

---

## 8. 模型版本管理方案

版本三元组 `algorithm_version=v1.2.0` / `source_commit=d4f7e41` / `feature_schema_version=v1.2.0.7f`；
`SOURCE.json` 存证；运行期每次预测返回 `model_sha256` 供核对；重算 SHA-256 先于反序列化（适配层 + 子进程双侧）；
`get_status()` 暴露 `per_model` 加载状态、`load_attempts`、`runtime_import_error`。

---

## 9. 测试结果（正常 / 异常 / 回归）

**主脚本**：`scripts/verify_algorithm_runtime.py`（以主 `.venv` 运行，证明主环境无 ML 依赖）。
**结果**：**104/104 全部 PASS**，输出至 `results/algorithm_integration_v12/`。

| 组 | 覆盖 | 结果 |
|---|---|---|
| A 环境隔离 | 主 .venv 无 joblib；.venv-algo 有 joblib/lightgbm/sklearn；导入 algo_service 不引入 ML 库 | PASS |
| B 正常路径 | 冷启动 **4224 ms**；health/model_info；**C1–C7 = 0.0/2.1/3.2/8.2/6.1/3.2/4.8（layer=ml）**；C8 正确拒绝；**IPC 中位 1.10 ms / 推理中位 0.97 ms**；**连续 100 次 0.107 s（均值 1.07 ms）** 数值稳定；服务级 ml + SHA 透传 | PASS |
| C 并发 | ①echo 组（协议配对）：8 线程 × 15 = **120 请求**，0.024 s，回显 ID 严格配对且唯一；②**真实 worker 组**（真实推理）：120 请求 **0.134 s**、p50 3.81 ms / p95 19.84 ms / max 79.53 ms、全 `ml`、0 超时/协议错误 | PASS |
| D 原始协议一致性 | 独立于客户端探测：request_id 严格配对、`invalid_input`/`protocol_error` 结构化错误、**stdout 仅协议行**、shutdown 正常退出 | PASS |
| E 非法输入 | 客户端拒绝 NaN/±Inf/负数/字符串/越界/非整数；适配层额外拒绝 None/`free_stalls` 超总数/NaN temperature/负 avg | PASS |
| F 启动失败 | 解释器缺失 / worker 缺失 → `AlgoUnavailableError` | PASS |
| G 运行中终止 | 强杀后检测不可用 → 自动重启恢复 → 新进程、重启计数 +1 | PASS |
| H 超时与迟到 | 触发 `AlgoTimeoutError`；迟到响应**不污染**后续请求（回显 222 而非 111） | PASS |
| I stdout 污染 | 污染行被忽略并计数，仍返回正确响应 | PASS |
| J stderr 洪泛 | 5 万行 stderr 下无死锁，0.85 s 内正常响应 | PASS |
| K 崩溃 + 重启限次 | 预测中崩溃 → `AlgoUnavailableError`；持续启动失败 → **重启次数超限（launch_count=4）**，有限重试 | PASS |
| L 算法关闭 | `prediction_layer=mvp_rule`、**未创建推理客户端**、MVP 公式**严格等于 `main.py` `/predict`**（`q=10,f=0 → 188.3`；`q=10,f=2 → 94.2`，含整数秒 + `int()` 截断 + 1 位小数） | PASS |
| M v12 规则降级 | 故障 → `v12_rule`、`degraded=True`、`fallback_reason=process_unavailable`、数值=规则公式（12.3）；`q=50,f=0→60` 封顶 | PASS |
| N 新旧模块路径 | 新版=`algorithms/v1.2.0/wait_time_predictor.py`（7 特征）；旧版=`algorithms/wait_time_predictor.py`（10 特征）；**路径不同无冲突** | PASS |
| O 生命周期 | 5 轮启动-预测-关闭，5 个不同子进程；**无残留 `inference_worker.py`** | PASS |

**附加回归**：`scripts/verify_adapter_service.py`（`.venv-algo`）——完整性校验 + 篡改门禁 +
模型加载/状态 + 单位/校验 + 关闭降级 + 模型路径 + 异常检测/推荐未启用语义，全部 PASS。

### 用户额外 13 项测试对照

| # | 要求 | 覆盖 | 结果 |
|---|---|---|---|
| 1 | 连续 100 次预测 | B（100 次、数值稳定） | PASS |
| 2 | 多调用方并发请求 | C（8 线程 × 15） | PASS |
| 3 | 请求/响应 ID 一致性 | C 回显 + D 原始协议 | PASS |
| 4 | stdout 协议污染 | I + D | PASS |
| 5 | stderr 大量输出稳定性 | J（5 万行） | PASS |
| 6 | 子进程启动失败 | F | PASS |
| 7 | 子进程运行中被终止 | G | PASS |
| 8 | 推理超时及迟到响应 | H | PASS |
| 9 | 服务恢复后再次预测 | G | PASS |
| 10 | 多次启动与关闭 | O（5 轮） | PASS |
| 11 | 无残留子进程检查 | O | PASS |
| 12 | 算法关闭时不启动新版推理进程 | L | PASS |
| 13 | 新旧模型分别加载及模块路径核对 | N | PASS |

> 以上结论均由**实际运行**得出（含实际冷启动/推理/IPC 耗时与稳定运行结果），非仅依据代码结构推断。

---

## 10. 验收门禁 H1–H7 结论

> 按**原始门禁定义**逐项归类（H1–H7 对应 Phase 1.8 计划书 1.8B–1.8H 七个子任务），不使用放宽或替换后的标准。

| 门禁 | 对应原始要求 | 结论 | 证据 |
|---|---|---|---|
| **H1** | 1.8B 版本迁移与隔离（固定提交提取、SHA-256 一致、旧版原位可恢复、无同名模块冲突） | **PASS** | §2 清单；§9-D/N |
| **H2** | 1.8C 运行期接口契约统一（`algo_service` 唯一入口、契约/映射表齐备、旧参数不再作 ML 必要输入） | **PASS**（附条件）：契约已统一；**取号时刻特征映射待 Phase 2A 真实链路验证** | §4；`feature_mapping()` |
| **H3** | 1.8D 输入校验与数据契约（非法拒绝、无 NaN→0 / Inf→60 静默） | **PASS** | §9-E |
| **H4** | 1.8E 规则降级与预测语义（四层清晰、降级不依赖 ML 库、算法关闭行为不变、不伪造截断前值） | **PASS** | §7；§9-L/M |
| **H5** | 1.8F 独立推理进程与 IPC（生命周期/协议/超时迟到/并发/stdout-stderr 分离/无残留） | **PASS**（独立进程非安全沙箱，见 §11） | §5/§6；§9-C/D/F/G/H/I/J/K/O |
| **H6** | 1.8G 模型版本与可观测性（版本三元组、SHA-256、耗时、降级原因） | **PASS** | §8；§9-B |
| **H7** | 1.8H 独立测试与回归（正常/异常/回归三组 + 13 项额外测试、受保护文件零改动） | **PASS** | §9；§12 |

---

## 11. 已知限制与 Phase 2 接入方案

已知限制：
1. 独立子进程**不是安全沙箱**，仅以最小化环境变量 + 显式工作目录降低暴露面；
2. **取号时刻的特征映射尚未在真实业务调用链验证**（本轮 `main.py` 未改动）；
3. 异常检测与跨区域推荐**未启用**（缺真实用水量 / 多区域数据源），仅版本化保留源码；
4. 单机 MVP：`max_inflight=4`，未做多进程/分布式扩展；
5. 统计层与 ML 层的实时选层在子进程内完成，适配层仅透传结果。

Phase 2 接入方案：在 `main.py` 等待时间计算点改调 `algo_service.predict_wait(...)`，
以 `run_in_executor` 包装阻塞式客户端适配 FastAPI 异步；在真实链路核对特征映射；
按需开启异常检测与跨区域推荐。详见 [algorithm_runtime_contract.md](algorithm_runtime_contract.md) §8。

---

## 12. Git 状态与拟提交清单

**受保护文件核查（diff 均为空）**：`main.py`、`simulator.py`、`frontend/`、
`requirements*.txt`、旧版 `algorithms/{anomaly_detector,recommender,wait_time_predictor}.py`、
`algorithms/models/`。**主 `.venv` 与 `.venv-algo` 未被修改**；未安装/升级依赖；未重训模型；
未启用异常检测与跨区域推荐；未执行 pull/merge/push。

**当前工作区（相对 HEAD `1b0da5f`）**：

```
 M algo_service.py
 M scripts/verify_adapter_service.py
?? algo_runtime/
?? algorithms/v1.2.0/
?? docs/algorithm_runtime_contract.md
?? docs/algorithm_phase1_8_report.md
?? results/algorithm_integration_v12/
?? scripts/verify_algorithm_runtime.py
```

**拟提交清单（24 个文件，Phase 1.8 新增/修改；本轮不自动提交，待人工验收）**：

```
algo_service.py
scripts/verify_adapter_service.py
scripts/verify_algorithm_runtime.py
algo_runtime/__init__.py
algo_runtime/protocol.py
algo_runtime/client.py
algo_runtime/inference_worker.py
algorithms/v1.2.0/SOURCE.json
algorithms/v1.2.0/model_manifest.json
algorithms/v1.2.0/wait_time_predictor.py
algorithms/v1.2.0/anomaly_detector.py
algorithms/v1.2.0/recommender.py
algorithms/v1.2.0/contract/integration_contract.py
algorithms/v1.2.0/contract/integration_samples.json
algorithms/v1.2.0/models/wait_time_model.pkl
algorithms/v1.2.0/models/anomaly_model.pkl
docs/algorithm_runtime_contract.md
docs/algorithm_phase1_8_report.md
results/algorithm_integration_v12/runtime_environment.json
results/algorithm_integration_v12/runtime_normal.json
results/algorithm_integration_v12/runtime_concurrency.json
results/algorithm_integration_v12/runtime_protocol_conformance.json
results/algorithm_integration_v12/runtime_error.json
results/algorithm_integration_v12/runtime_regression.json
results/algorithm_integration_v12/runtime_summary.json
```

**检查**：无绝对路径泄漏（源码/脚本均以 `ROOT` 相对定位）；`__pycache__/` 已被 `.gitignore` 忽略；
唯一的大文件为两个模型（962 KB / 1.2 MB，属必要且不重复保存）；未发现密钥/凭据/Token。

---

## 13. 结论与暂停

Phase 1.8B–H 完成，门禁 **H1–H7 全部 PASS**，测试 **104/104 PASS**。

**最终核查修正（2026-12-01）**：补充核查发现原 `mvp_rule` 与 `main.py /predict` 存在**舍入口径差异**（原实现 `round(x,2)`，`main.py` 为整数秒 + `int()` 截断 + `round(x/60,1)`）。已修正 `algo_service._mvp_rule_wait_minutes` 为**精确镜像**，并同步更新 L 组断言（`188.3 / 94.2`）。其余补充核查项（H1–H7 归类、`verify_adapter_service.py` 改动、并发计时口径、隔间全不可用语义、新增文件/敏感信息/模型完整性/Git）结论见 Phase 2A 报告 §1。

遵守全部保护约束（未改 `main.py`/`simulator.py`/前端/业务 Redis/主 `.venv`，未装依赖，未重训，
未启用异常检测与推荐，未 pull/merge/push，未自动提交 Phase 1.8 代码，未进入 Phase 2）。
**现暂停，等待人工验收。**
