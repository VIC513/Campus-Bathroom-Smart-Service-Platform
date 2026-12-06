# 最终演示 Runbook（active 模式浏览器人工复验）

> 归属：算法集成 · 阶段：Phase 4 · 日期：2026-12-06
> 冻结基线：分支 `test/algorithm-integration` · 本阶段检查点见 `docs/final_delivery_summary.md`
> 目标：在**隔离环境**（独立 Redis 端口，不触碰业务 Redis 6379）完成 active 模式的浏览器人工复验。
> 说明：本 Runbook 命令均基于当前项目实际配置（`main.py` / `algo_shadow.py` / `algo_runtime/` / `frontend/vite.config.ts`）核对，未使用未经核实的环境变量或接口。

前置约定（下称 `$ROOT`）：**每打开一个新终端，先执行下面两行**，否则后续命令中的 `$ROOT` 为空、`cd "$ROOT"` 会失败。

```bash
export ROOT=/Users/vic/Campus-Bathroom-Smart-Service-Platform
cd "$ROOT"
```

> 下文每个新开终端/独立命令块若用到 `$ROOT`，均须先完成上述 `export`（或改用绝对路径）。
> 各步骤命令块内已按此约定补上 `cd "$ROOT"`。

---

## 0. 环境现状与安全前提

- 隔离 Redis 端口：**6390**；后端：**8000**；前端：**5173**。
- `frontend/vite.config.ts` 的 `/api` 与 `/ws` 代理**硬编码指向 `http://localhost:8000`**，故后端必须监听 8000（用 `REDIS_PORT=6390` 指向隔离 Redis 即可隔离数据）。
- **业务 Redis（6379）只读不动**：本 Runbook 全程不向 6379 写入。
- `JWT_SECRET`：主服务未配置时**每次启动随机生成**，旧登录 Token 会失效。演示请**固定** `JWT_SECRET`（见步骤 3），登录后如遇 401，重新登录即可。
- 默认管理员账号：`admin` / `admin123`（来自 `main.py` 默认值，可用 `ADMIN_USERNAME`/`ADMIN_PASSWORD` 覆盖）。
- 状态机与 not-serviceable 相关管理员接口：`/admin/maintenance-all`、`/admin/cleaning-all`、`/admin/fault-done`、`/admin/cleaning-done`、`/stalls`。
- 仿真接口（需管理员）：`/sim/start`、`/sim/stop`、`/sim/status`、`/sim/trigger-peak`、`/sim/reset`。

---

## 1. 安全停止原有 off 模式后端（若在运行）

```bash
# 查看是否有旧后端
pgrep -fl "uvicorn main:app" || echo "无旧后端在运行"

# 若有，记录其 PID 后温和停止（示例：假设 PID 为 12345）
# kill 12345
```

> 不要动 Redis：业务 6379 保持运行；若你之前启动过隔离 6390 实例，按步骤 2 决定保留或重置。

---

## 2. 保留或安全重置隔离 Redis（6390）

```bash
# 若 6390 已在运行可直接复用；否则新建（关闭持久化，纯内存，退出即清空）
# 注意：必须先创建 --dir 指定的临时目录，否则 redis-server 因目录不存在而启动失败
mkdir -p /tmp/campus_bath_p4_redis

redis-server --port 6390 --save "" --appendonly no \
  --dir /tmp/campus_bath_p4_redis --daemonize yes

# 连通性
redis-cli -p 6390 ping            # 期望：PONG

# 如需清空隔离库确保干净（仅作用于 6390，不动 6379）
redis-cli -p 6390 -n 0 flushdb
```

> `--save "" --appendonly no` 保证隔离实例不落盘、不产生 RDB/AOF；`--dir` 指向临时目录。

---

## 3. 以 active 模式启动后端（8000）

```bash
cd "$ROOT"

JWT_SECRET="phase4-demo-secret-20261206" \
REDIS_HOST=127.0.0.1 REDIS_PORT=6390 REDIS_DB=0 \
ALGO_MODE=active \
ALGO_SHADOW_DATA_SOURCE=test \
ALGO_PYTHON="$ROOT/.venv-algo/bin/python" \
ALGO_SHADOW_LOG="$ROOT/results/final_acceptance/active_demo.jsonl" \
.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

关键变量（均已在源码核对）：

| 变量 | 作用 |
|---|---|
| `ALGO_MODE=active` | 正式启用 ML 预测（显式优先，默认 `off`） |
| `ALGO_PYTHON` | 独立推理解释器（`.venv-algo`，含 lightgbm 4.7.0） |
| `ALGO_SHADOW_DATA_SOURCE=test` | 预测日志标记为测试数据（避免混入真实评价） |
| `ALGO_SHADOW_LOG` | 预测日志落盘路径（本演示写入 `results/final_acceptance/`） |
| `REDIS_PORT=6390` | 指向隔离 Redis，不触碰 6379 |
| `JWT_SECRET` | 固定密钥，避免重启后登录失效 |

---

## 4. 确认 worker 启动与预热状态

后端启动日志应出现推理子进程就绪信息（`algo_runtime` 打印 `推理子进程就绪 pid=...`）。

```bash
# 确认独立推理进程已拉起（应为 .venv-algo 的 python 运行 inference_worker.py）
pgrep -fl "inference_worker.py" || echo "worker 未启动（active 异常时请检查 ALGO_PYTHON）"

# 触发一次预测，确认返回预测来源（level=ml 说明 worker 与模型已就绪）
curl -s "http://localhost:8000/predict" | python3 -m json.tool | grep -E "prediction_layer|prediction_status|mode|wait_minutes|service_state|unavailable"
```

> 预热由 `ALGO_PREWARM`（默认 true）在启动时后台完成，避免约 4 秒冷启动阻塞首个用户请求。

---

## 5. 确认前端访问地址

```bash
cd "$ROOT/frontend"
npm run dev            # vite，端口 5173（host: true 允许局域网访问）
```

浏览器访问：**http://localhost:5173**。前端经 `/api`、`/ws` 代理到 8000。

---

## 6. 管理员高峰仿真操作

```bash
# 取管理员 Token（注意：与后端 JWT_SECRET 一致）
TOKEN=$(curl -s -X POST http://localhost:8000/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"admin123","role":"admin"}' \
  | python3 -c "import sys,json;print(json.load(sys.stdin)['access_token'])")

AUTH="Authorization: Bearer $TOKEN"

# 启动仿真（后台实时推进，无倍速开关）
curl -s -X POST http://localhost:8000/sim/start  -H "$AUTH"
# 查看状态
curl -s http://localhost:8000/sim/status -H "$AUTH" | python3 -m json.tool
# 一键触发晚高峰（约 80% 隔间置为占用），制造排队
curl -s -X POST http://localhost:8000/sim/trigger-peak -H "$AUTH"
# 停止 / 复位
curl -s -X POST http://localhost:8000/sim/stop  -H "$AUTH"
curl -s -X POST http://localhost:8000/sim/reset -H "$AUTH"
```

浏览器中：登录管理员 → 管理页可查看实时隔间、排队人数、触发高峰。

---

## 7. 查看真实 API 预测结果及预测来源

```bash
# 当前等待时间预测（含来源可观测字段）—— /predict 返回单个 JSON，可直接 json.tool
curl -s http://localhost:8000/predict | python3 -m json.tool

# 关注：prediction_layer=ml（正常）/ v12_rule（降级）/ unavailable（全不可服务）
#       prediction_status=ok / degraded / unavailable
#       fallback_reason、mode=active、service_state=A/B/C、unavailable、wait_minutes

# 查看预测日志（该文件是 JSONL：每行一个独立 JSON 对象）。
# 注意：不能对多行 JSONL 直接 `python3 -m json.tool`（会报 Extra data），必须逐行解析：
tail -n 3 "$ROOT/results/final_acceptance/active_demo.jsonl" | python3 -c '
import sys, json
for line in sys.stdin:
    line = line.strip()
    if line:
        print(json.dumps(json.loads(line), ensure_ascii=False, indent=2))'
```

> 多个不同负载快照的对照（低/中/高队列）见 `docs/algorithm_phase3_report.md` §6（G2 表）。

---

## 8. 测试全部不可服务状态（C）

```bash
# 一键把全部隔间置为「维修」 -> service_state=C
curl -s -X POST http://localhost:8000/admin/maintenance-all -H "$AUTH" | python3 -m json.tool
curl -s http://localhost:8000/predict | python3 -m json.tool
# 期望：unavailable=true、wait_minutes=null、prediction_layer=unavailable、level=unavailable

# 恢复：再次调用同一接口切回 idle
curl -s -X POST http://localhost:8000/admin/maintenance-all -H "$AUTH"
```

浏览器预期：首页预测区显示「当前全部隔间不可服务」；排队页等待位显示 `--`。

> 对照：把全部隔间置为「清理」`/admin/cleaning-all` 属于 **B**（会释放），仍返回有限等待，`unavailable=false`。

---

## 9. 安全演示模型故障与规则降级

在不影响主业务的前提下制造降级（任选一种）：

```bash
# 方式 A：模拟推理进程不可用 —— 用不存在的解释器另起一个演示后端（独立端口 8001）
#   （不干扰 8000 的演示；用于观察 process_unavailable 降级）
#
# 隔离要点：8001 若与 8000 共用同一 Redis 库（同为 6390/DB0），两进程会读写同一份
#   隔间/队列状态，甚至各自驱动仿真器，产生状态互相干扰。故 8001 必须使用独立
#   的 REDIS_DB（此处 DB=1）。新库启动时后端会自动初始化 15 个空闲隔间（redis_init），
#   故 /predict 仍能正常判定 service_state 并给出降级结果。
export ROOT=/Users/vic/Campus-Bathroom-Smart-Service-Platform
cd "$ROOT"
JWT_SECRET="phase4-demo-secret-20261206" \
REDIS_HOST=127.0.0.1 REDIS_PORT=6390 REDIS_DB=1 \
ALGO_MODE=active ALGO_SHADOW_DATA_SOURCE=test \
ALGO_PYTHON="/nonexistent/python" \
ALGO_SHADOW_LOG="$ROOT/results/final_acceptance/degraded_demo.jsonl" \
.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8001
# 另开终端：
curl -s http://localhost:8001/predict | python3 -m json.tool
# 期望：prediction_layer=v12_rule、prediction_status=degraded、fallback_reason=process_unavailable
#       仍返回有限等待时间（合法请求有界降级，不丢请求）

# 方式 B：演示推理超时 —— 用极小时间预算启动（同样加 REDIS_DB=1 以便与 8000 隔离）
ALGO_SHADOW_TIMEOUT_S=0.001  # 加到上面启动命令的环境变量中
# 期望：fallback_reason=inference_timeout、layer=v12_rule
```

浏览器预期（对演示后端对应的前端）：页面仍展示规则降级结果，不空白、不报错。

> 关闭演示后端：记录其 PID 后 `kill <PID>`。生产/评审演示建议用**方式 A**（不中断 8000 主演示）。

---

## 10. 恢复正常模型服务

```bash
# 结束降级演示后端（8001）后，8000 的 active 后端不受影响，normally 返回 ml。
curl -s http://localhost:8000/predict | python3 -m json.tool
# 期望：prediction_layer=ml、prediction_status=ok、fallback_reason=null
```

---

## 11. 停止测试服务

```bash
# 前端：在运行 npm run dev 的终端 Ctrl+C
# 后端：在运行 uvicorn 的终端 Ctrl+C（或记录 PID 后 kill）
# 停止隔离 Redis（仅 6390，不动 6379）
redis-cli -p 6390 shutdown nosave 2>/dev/null || echo "6390 已停止或未运行"

# 清理演示用隔离数据目录
rm -rf /tmp/campus_bath_p4_redis

# 核对无残留
pgrep -fl "uvicorn main:app|inference_worker.py|redis-server.*6390" || echo "无残留"
pgrep -fl "redis-server.*6379" && echo "业务 Redis 6379 保持运行（预期）"
```

---

## 12. 切换回 off / shadow 的方法

只需改变后端启动命令中的 `ALGO_MODE`，其余**隔离相关变量必须一并保留**——否则后端会连到业务 Redis **6379**（危险）。

```bash
export ROOT=/Users/vic/Campus-Bathroom-Smart-Service-Platform
cd "$ROOT"

# 公共隔离环境（每次启动都必须带上：Redis 隔离 + 固定密钥 + 独立解释器 + 测试数据源）
COMMON_ENV='JWT_SECRET=phase4-demo-secret-20261206 REDIS_HOST=127.0.0.1 REDIS_PORT=6390 REDIS_DB=0 ALGO_SHADOW_DATA_SOURCE=test ALGO_PYTHON='"$ROOT"'/.venv-algo/bin/python'

# off（默认，不启动 worker，纯规则）
env $COMMON_ENV ALGO_MODE=off    .venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8000

# shadow（用户可见仍为规则，ML 后台对照写日志）
env $COMMON_ENV ALGO_MODE=shadow .venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8000

# active（正式 ML）
env $COMMON_ENV ALGO_MODE=active .venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

> 反例（**不要**这样写）：`ALGO_MODE=off .venv/bin/python -m uvicorn main:app ...` —— 缺 `REDIS_PORT=6390` 等隔离变量会默认连业务 Redis 6379，可能污染真实数据。

> 兼容：若未设置 `ALGO_MODE`，则由旧开关推导（`ALGO_ENABLED=true → shadow`，`false → off`）；默认 `off`。
> 故障即时回退：把 `ALGO_MODE` 改回 `off` 并重启后端，即完全回退到原规则行为（也可通过停止 worker 触发 `v12_rule` 降级，无需重启）。

---

## 附：与自动化验收的关系

- 自动化：`scripts/verify_phase3_active.py`（76/76 PASS，G1–G8）——**工程接入验收**。
- 本地隔离回归：`scripts/verify_p0_checkout_flow.py`（off/active 各 21 项，**42/42 PASS**）——P0 离场链路回归。
- 前端单测：`cd frontend && npm run test:unit`（`node --test`，**20/20 PASS**）。
- 本 Runbook 描述的 **active 模式浏览器人工复验**已由用户于 **2026-12-06** 亲自完成：**52/52 PASS，无补充缺陷**，P0「使用完成按钮缺失」正式关闭。
  - 结构化记录：`results/final_acceptance/final_manual_acceptance.json`（`evidence_source=user_manual_acceptance`）。
