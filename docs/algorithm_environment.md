# 算法运行环境说明（.venv-algo）

> 归属：算法集成 | 版本：v1.0 | 日期：2026-11-24
> 对应阶段：Phase 1 收尾 / Phase 1.5
> 关联文件：`requirements-algo.txt`、`algo_service.py`、`.gitignore`

---

## 1. 目标与边界

- 本文件记录**算法独立运行环境** `.venv-algo` 的构成、Apple Silicon 兼容问题与复现步骤。
- 该环境仅用于算法模型（等待时间预测 / 异常检测 / 分流推荐）的加载与离线推理。
- **主服务环境 `.venv` 未做任何修改**，继续使用根目录 `requirements.txt`
  （FastAPI / uvicorn / redis / PyJWT / websockets / numpy）。
- 两个环境相互隔离：算法层不引入 Web 依赖，Web 层不引入 LightGBM。

---

## 2. 环境概览

| 项目 | 值 |
| --- | --- |
| 操作系统 | macOS（Apple Silicon，`arm64`） |
| Python | 3.12.15（`uv` 管理，`cpython-3.12-macos-aarch64`） |
| 虚拟环境 | `.venv-algo/`（已加入 `.gitignore`，不入库） |
| 依赖清单 | `requirements-algo.txt` |
| 关键后端 | LightGBM 4.7.0（`compact` wheel，含 `lib_lightgbm.dylib`） |

依赖版本（`uv pip freeze`，完整见 `requirements-algo.txt`）：

```
joblib==1.5.3        lightgbm==4.7.0      narwhals==2.29.0
numpy==2.4.6         pandas==3.0.3        python-dateutil==4.0.0
scikit-learn==1.9.0  scipy==1.18.1        threadpoolctl==3.8.0
tzdata==2026.6
```

版本对齐说明：`origin/algorithm @384a360` 的 `requirements.txt` 记录的训练环境为
Python 3.14.6(Anaconda) + numpy 2.4.6 / pandas 3.0.3 / scikit-learn 1.9.0 /
lightgbm 4.7.0 / joblib 1.5.3。本项目在 Apple Silicon 上以 `uv` 建 Python 3.12.15，
依赖版本保持一致，仅解释器版本不同（模型为 `joblib` 序列化，与解释器小版本解耦）。

---

## 3. Apple Silicon 下的 LightGBM / OpenMP 兼容问题

### 3.1 现象

macOS arm64 上 `import lightgbm` 报错：

```
OSError: dlopen(.../lightgbm/lib/lib_lightgbm.dylib ...):
  Library not loaded: @rpath/libomp.dylib
```

原因：

- LightGBM 依赖 OpenMP 并行运行时（`libomp`），macOS 系统未自带；
- pip 的 `lightgbm` macOS wheel 里 `lib_lightgbm.dylib` 以 `@rpath/libomp.dylib`
  动态引用 libomp，但 wheel **不包含** `libomp.dylib`；
- 机器上没有 Homebrew `libomp`（`brew install libomp` 在本机沙箱环境下失败，且
  不能依赖它），需自行提供 `libomp.dylib`。

### 3.2 修复（当前采用的方案，已验证可用）

思路：把 `libomp.dylib` 放进 LightGBM 的 `lib/` 目录，并让 `@rpath` 能通过
`@loader_path` 解析到同目录的 `libomp.dylib`；修改 Mach-O 后做 adhoc 重签名。

```bash
LB=.venv-algo/lib/python3.12/site-packages/lightgbm/lib

# 1) 提供 libomp.dylib（Homebrew bottle 解包得到，避免现场编译）
#    当前来源：libomp 23.1.6 bottle -> .../libomp/23.1.6/lib/libomp.dylib
cp /path/to/libomp.dylib "$LB/"

# 2) 保证 @loader_path 在 RPATH 中（已存在则跳过；命令会报 already exists，可忽略）
install_name_tool -add_rpath @loader_path "$LB/lib_lightgbm.dylib"

# 3) 修改过 Mach-O 必须 adhoc 重签名，否则 Apple Silicon 拒绝加载
codesign -f -s - "$LB/lib_lightgbm.dylib"
```

校验：

```bash
otool -L "$LB/lib_lightgbm.dylib"   # 应含 @rpath/libomp.dylib
otool -l "$LB/lib_lightgbm.dylib" | grep -A2 LC_RPATH   # 应含 @loader_path
codesign -dv "$LB/lib_lightgbm.dylib" 2>&1 | grep Signature   # Signature=adhoc
.venv-algo/bin/python -c "import lightgbm; print(lightgbm.__version__)"
```

当前状态（已确认）：`LC_RPATH` 含 `/opt/homebrew/opt/libomp/lib`、`/opt/local/lib/libomp`、
`@loader_path`；`lib/` 下同时存在 `libomp.dylib` 与 `lib_lightgbm.dylib`；
签名为 `adhoc`；`import lightgbm` → 4.7.0 成功。

> 工具来源：`install_name_tool` / `codesign` / `otool` 均来自 Xcode Command Line Tools。
> 该修复只作用于 `.venv-algo` 内的 wheel 文件，**不影响系统与主 `.venv`**。

---

## 4. 环境创建与复现步骤

```bash
cd /Users/vic/Campus-Bathroom-Smart-Service-Platform

# 1) 用 uv 创建 Python 3.12 独立环境（不污染主 .venv）
uv venv --python 3.12 .venv-algo

# 2) 安装算法依赖（严格对齐 requirements-algo.txt）
uv pip install --python .venv-algo/bin/python -r requirements-algo.txt

# 3) 完成第 3 节的 libomp 修复（Apple Silicon 必需）

# 4) 自检
.venv-algo/bin/python -c "import numpy,pandas,sklearn,scipy,lightgbm,joblib; print('deps OK')"
.venv-algo/bin/python algo_service.py    # 打印 status + SHA-256 完整性校验
```

---

## 5. 与主服务（FastAPI）环境的整合现状

- 现状：**算法依赖只装在 `.venv-algo`**。主 `.venv` 未安装 lightgbm/scikit-learn/
  pandas，因此主服务当前**不能**在进程内直接加载模型。
- 结论（务必明确）：**“`.venv-algo` 里模型能跑通” ≠ “主 `.venv` 里的 FastAPI 能调用模型”**。
- 可选整合方案（Phase 2 决策项，本阶段不改主 `.venv`）：
  1. **主环境扩容**：把 `requirements-algo.txt` 依赖并入主 `.venv`。最省事，但会
     让 Web 服务进程内存/启动成本上升，且需在主环境重复第 3 节的 libomp 修复。
  2. **独立推理进程**：FastAPI 通过本地 HTTP/gRPC 调用 `.venv-algo` 内的算法进程，
     依赖彻底隔离，故障域隔离；代价是多一跳 IPC 与运维复杂度。
  3. **容器化**：算法与 Web 分别镜像，统一编排。

  推荐：Phase 2 先按“方案 1 + 方案 2 兜底”评估；无论哪种，都需先完成第 3 节 libomp
  修复的可复现脚本化。

---

## 6. 已知限制

- 依赖版本较新（numpy 2.x / pandas 3.x / scikit-learn 1.9），但与训练环境版本**一致**，
  `.venv-algo` 实测两个模型反序列化均**未触发版本告警**（`scripts/verify_algorithm_modules.py`）。
- 本环境不含 GPU / 分布式推理能力；LightGBM 走 CPU 推理。
- `libomp.dylib` 来自 bottle 解包，来源可追溯但非 pip 依赖，重建环境时须重复第 3 节步骤。
