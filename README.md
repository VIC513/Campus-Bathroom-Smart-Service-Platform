# 校园浴室智能调度系统 · 后端

> 课程小组项目 · 后端模块  
> FastAPI + Redis + WebSocket + JWT，纯软件“数字孪生”实现：没有门磁和水流传感器，用仿真器产生状态，用 Redis 保存实时数据，用 WebSocket 把大盘推给前端。

系统打通了「线上取号 → 线下扫码 → 使用 → 退房 / 报修 → 后台处理」的完整闭环，包含 15 个隔间、单楼栋女生浴室、FIFO 排队和 3 分钟预约超时回收。

## 功能一览

- **用户端**：查询隔间状态、等待预测、前往建议、取号排队、取消排队、扫码核销、退房结算、报修/报清理。
- **管理端**：工单列表、待处理清单、单间完成维修/清理、一键全局维修/清理。
- **仿真器**：基于问卷参数的到达与时长分布，5 秒一个 tick，支持一键晚高峰、启停、重置。
- **实时推送**：`/ws/stalls` 每 5 秒广播全量隔间状态。
- **鉴权**：JWT + 角色隔离（user / admin）。
- **数据**：附带 7 天洗浴流水 `shower_logs.csv`，可直接用于等待预测与异常检测。

## 技术栈

| 组件 | 选型 |
| :--- | :--- |
| Web 框架 | FastAPI 0.141 |
| ASGI 服务器 | uvicorn 0.53 |
| 存储 | Redis（Memurai） |
| 实时通信 | WebSocket |
| 鉴权 | PyJWT（HS256） |
| 数据处理 | numpy |

## 项目结构

```text
xianmufuzhi/
├── main.py                 # API、状态机、鉴权、WebSocket
├── simulator.py            # 后台仿真引擎（5s tick）
├── data_generator.py       # 历史训练数据生成器（事件驱动仿真）
├── shower_logs.csv         # 7 天洗浴流水，约 1500+ 条
├── test_api_full.py        # 90 条后端功能测试
├── test_results.json       # 最近一次测试结果
├── test_ws.py              # WebSocket 推送冒烟测试
├── requirements.txt
├── .gitignore
└── README.md
```

## 快速开始

前置条件：Python 3.10+，本机 Redis 已运行在 `6379`（Windows 可用 Memurai）。

```powershell
# 1. 安装依赖
pip install -r requirements.txt

# 2. 启动服务
python -m uvicorn main:app --port 8000
```

- 接口文档（Swagger）：<http://127.0.0.1:8000/docs>
- 健康检查：<http://127.0.0.1:8000/health>，返回 `redis: ok` 才算正常
- 首次启动会自动初始化 Redis：`stalls`、`feedback`、`ticket_counter`、`ticket_to_stall`

预置账号：

| 角色 | 账号 | 密码 |
| :--- | :--- | :--- |
| 管理员 | `admin` | `admin123` |
| 普通用户 | `user` | `user123` |

> 账号存放在 Redis 中。如果执行过 `FLUSHDB` 或换了机器，需要先注册普通账号；管理员账号建议直接在 Redis 里写入，不要依赖注册接口传 `role`（见「已知限制」）。

## 演示流程

1. `POST /sim/reset` —— 清空队列、票号、工单，15 间恢复空闲。
2. `POST /auth/login`（`user/user123`）—— 拿 token，后续请求带 `Authorization: Bearer <token>`。
3. `POST /queue` —— 取号，直接分到 F01。
4. `GET /queue/my_ticket` —— 返回 `calling`，提示前往 F01。
5. `POST /queue/scan_checkin {"stall_id":"F01"}` —— 核销成功，F01 变红。
6. `GET /queue/my_ticket` —— 返回 `using`，页面切到“使用中”。
7. `POST /queue/checkout` —— 退房，返回本次时长与 `is_valid`，F01 变绿。
8. 展示排队：`POST /sim/trigger-peak`（15 间占满 + 6 人排队），再取号得到 `position=7`；`POST /queue/cancel?ticket_id=...` 可取消。
9. 展示报修：`POST /feedback/fault` → 管理员 `GET /admin/feedback?status=pending` → `POST /admin/fault-done?stall_id=F01`。
10. 展示实时大盘：`POST /sim/start`，每 5 秒推送一次。演示期间不要反复 stop/start（见「已知限制」）。

## 接口文档

登录后统一使用 `Authorization: Bearer <access_token>`。除特别标注外，请求体均为 JSON。

### 认证

| 方法 | 路径 | 说明 |
| :--- | :--- | :--- |
| POST | `/auth/register` | body：`{username, password, role?}` |
| POST | `/auth/login` | 返回 `{access_token, role, username}` |

### 公共查询（免登录）

| 方法 | 路径 | 说明 |
| :--- | :--- | :--- |
| GET | `/` | 服务信息 |
| GET | `/health` | 服务与 Redis 状态 |
| GET | `/stats` | 各状态数量、队列长度、使用率（`occupied+reserved` / 15） |
| GET | `/stalls` | 15 间全量；支持 `?status=idle`、`?stall_id=F01` |
| GET | `/predict` | 预计等待秒数/分钟、拥堵等级 `low/medium/high` |
| GET | `/recommend` | 前往建议 `good/ok/busy` |
| WS | `/ws/stalls` | 隔间状态推送，5 秒一帧 |

### 用户（User Token）

| 方法 | 路径 | 参数 | 说明 |
| :--- | :--- | :--- | :--- |
| POST | `/queue` | body `{user_id}` | 有空闲直接分配并置 `reserved`，否则入队 |
| GET | `/queue/my_ticket` | — | 我的票状态 |
| POST | `/queue/cancel` | **query** `?ticket_id=F0001` | 取消排队或已分配隔间 |
| POST | `/queue/scan_checkin` | body `{stall_id}` | 扫码核销；无票时现场建票 |
| POST | `/queue/checkout` | 无 | 退房，返回 `used_time_seconds`、`is_valid` |
| POST | `/feedback/fault` | body `{stall_id, reason, detail?, user_id}` | 报修 |
| POST | `/feedback/cleaning` | 同上 | 报清理 |

报修原因白名单：`水温异常`、`门锁损坏`、`花洒堵塞`、`水压不足`、`水温调节旋钮损坏`、`无储物架或储物架损坏`、`其他`。  
报清理原因白名单：`有前人留下的垃圾`、`地面严重积水`、`有异味`、`其他`。

### 管理员（Admin Token）

| 方法 | 路径 | 参数 | 说明 |
| :--- | :--- | :--- | :--- |
| GET | `/admin/feedback` | `?type=fault|cleaning&status=pending|done` | 工单列表 |
| GET | `/admin/pending` | — | 待处理隔间与工单数 |
| POST | `/admin/fault-done` | **query** `?stall_id=F01` | 完成维修，恢复 `idle` |
| POST | `/admin/cleaning-done` | **query** `?stall_id=F01` | 完成清理，恢复 `idle` |
| POST | `/admin/maintenance-all` | 无 | 一键全部维修；再调一次全部恢复 |
| POST | `/admin/cleaning-all` | 无 | 一键全部清理；再调一次全部恢复 |

### 仿真控制（Admin Token）

| 方法 | 路径 | 说明 |
| :--- | :--- | :--- |
| POST | `/sim/start` | 启动后台仿真，5 秒一个 tick |
| POST | `/sim/stop` | 停止仿真 |
| GET | `/sim/status` | `running`、累计到达/完成数 |
| POST | `/sim/trigger-peak` | 15 间占满 + 6 个幽灵用户排队 |
| POST | `/sim/reset` | 清空队列、票号、工单，15 间恢复空闲 |

## 状态字典

隔间状态：

| 值 | 含义 | 建议配色 |
| :--- | :--- | :--- |
| `idle` | 空闲，可扫码 | 绿 |
| `reserved` | 已叫号待扫码（3 分钟内有效） | 黄 |
| `occupied` | 使用中 | 红 |
| `cleaning` | 清理中 | 灰 |
| `fault` | 维修中 | 灰 |

用户票状态（`GET /queue/my_ticket`）：

| 值 | 含义 |
| :--- | :--- |
| `no_ticket` | 没有票 |
| `queuing` | 排队中，返回 `position` |
| `calling` | 已分配隔间，等待扫码 |
| `using` | 已扫码，使用中（返回 `start_time`） |
| `expired` | 超时未核销，票已作废（只提示一次） |

WebSocket 推送格式：

```json
{"type": "stalls_update", "data": [{"stall_id": "F01", "status": "occupied", "used_seconds": 35, "water_temp": 40.3}]}
```

## Redis 结构

| Key | 类型 | 内容 |
| :--- | :--- | :--- |
| `stalls` | String(JSON) | 15 间状态数组 |
| `queue:female` | List | 排队票号，FIFO |
| `ticket_to_stall` | String(JSON) | 票号 → 隔间号 |
| `user:{name}:ticket` | String | 用户当前票号，TTL 24h |
| `user:{name}:timeout_flag` | String | 超时提醒标记，5 分钟过期 |
| `feedback` | String(JSON) | 报修/清理工单 |
| `ticket_counter` | String(JSON) | 票号自增计数 |

## 业务规则

- **取号**：有空闲隔间直接分配 `reserved`；没有则入队，`position` 为当前队列长度。
- **扫码**：票号与隔间必须匹配，否则 400 拦截；未取票扫空闲隔间会现场建票。
- **超时**：`reserved` 超过 180 秒未扫码，仿真器回收隔间、清空映射，用户下次查询得到 `expired`。
- **退房**：`occupied` 结算后恢复 `idle`；报修/清理中的隔间保持原状态，等管理员处理。
- **有效数据**：本次时长 ≥ 120 秒，或期间报修/报清理过，`is_valid=true`。
- **仿真器**：真实用户占用的隔间不会被假人抢占；仿真器运行时，真实用户报的故障/清理会在 30 秒后被自动修复（演示参数）。

## 训练数据（`shower_logs.csv`）

```powershell
python data_generator.py
```

生成器按天做事件驱动仿真：15 个隔间真实占用、到达按 24 小时问卷权重（泊松）、FIFO 排队、队满离场（balking）。因此 `queue_length_at_start`、`idle_stalls_at_start`、`wait_seconds` 三列有真实变化，`wait_seconds` 可以直接作为等待预测标签。

默认产出：7 天、约 1500–1600 条、每天约 240 人到达；高峰 18:00–21:00，约 42% 的人排过队，等待 p90 约 8–9 分钟；故障样本约 3%，无效样本约 3%。**脚本会覆盖同名文件**，需要保留旧数据请先备份。

字段（18 列，顺序固定）：

| 列 | 含义 | 用途 |
| :--- | :--- | :--- |
| `id` | 记录序号 | 主键 |
| `stall_id` | 隔间号 F01–F15，由仿真真实分配，同一隔间不会时间重叠 | 分组/可视化 |
| `user_id` | 脱敏用户号（约 400 人池，可重复） | 用户维度分析 |
| `gender` | 固定 `F` | 无区分度，可忽略 |
| `start_time` / `end_time` | 实际开始/结束时间（开始时间已包含排队等待） | 时序切分 |
| `duration_seconds` | 洗浴时长 | 异常检测特征；**不要**用于预测本次等待 |
| `water_usage` | 本次用水量（升） | 异常检测特征（单位时间用水） |
| `hour_of_day` / `day_of_week` / `is_weekend` | 到达时段特征 | 等待预测特征 |
| `queue_length_at_start` | 到达时排队人数 | 等待预测核心特征 |
| `idle_stalls_at_start` | 到达时空闲隔间数 | 等待预测核心特征 |
| `wait_seconds` | 排队等待秒数 | **等待预测标签** |
| `water_temp` | 本次水温 | 异常检测特征 |
| `is_valid` | 时长 ≥120 秒且非提前离开为 `t` | 数据清洗 |
| `is_fault` / `fault_type` | 是否故障 / 故障类型（水温异常、门锁损坏、花洒堵塞、水压不足） | 异常检测标签（可做弱监督） |

建模建议：

- **等待预测（LightGBM）**：特征只用到达时刻可知的列（`hour_of_day`、`day_of_week`、`is_weekend`、`queue_length_at_start`、`idle_stalls_at_start`），标签 `wait_seconds`。不要把 `duration_seconds`、`water_usage`、`water_temp` 喂进去，属于标签泄漏。
- **异常检测（Isolation Forest）**：用 `duration_seconds`、`water_usage`、`water_temp`，或派生“单位时间用水量 = water_usage / (duration_seconds/60)”。水温异常表现为温度越界 + 时长短；花洒堵塞/水压不足表现为单位时间用水 1–2.5 L/min（正常 4–8）。
- **切分**：按 `start_time` 前 5 天训练、后 2 天测试，不要随机打乱。
- **说明**：队满离场的人没有进 CSV（没有可用等待标签），这是有意为之；若要覆盖“所有到达”，需要单独记录并把等待当作截断值处理。

## 测试

`test_api_full.py` 覆盖 90 条用例：基础接口、认证与权限、取号-扫码-退房、排队/取消/越权、仿真与 WebSocket、报修与后台、并发安全。

```powershell
# 终端 1：起一个独立实例，避免影响正在联调的服务
python -m uvicorn main:app --port 8011

# 终端 2
python test_api_full.py http://127.0.0.1:8011
```

最近一次结果：78 通过 / 11 失败 / 1 建议，失败项都对应「已知限制」里的并发、提权、越权等演示外问题。结果明细见 `test_results.json`。

## 已知限制

| 问题 | 影响 | 规避 |
| :--- | :--- | :--- |
| 取号/扫码是“读-改-写”，无锁 | 高并发下可能重复分配、票与隔间对不上 | 演示用 2–3 台设备，前端按钮防抖；根治需 Redis 事务/Lua |
| 注册接口接受 `role` | 可自封管理员 | 演示不暴露注册入口，管理员账号预先写入 |
| JWT 无 `exp`、密钥硬编码 | token 永久有效 | 演示环境可接受，上线前必须改 |
| 3 分钟超时逻辑在仿真器里 | `/sim/stop` 后预约不再自动回收 | 演示保持仿真器运行 |
| `/sim/start` 响应里 `running` 可能先返回 false | 以随后 `/sim/status` 为准 | 只在开场 start 一次，不要 stop 后立刻 start |
| 未配置 CORS | 前端跨端口直连会被浏览器拦截 | 前端 dev server 配 proxy，或同源部署 |
| `cancel` / `fault-done` / `cleaning-done` 用 query 参数 | 发 JSON 会 422 | 按本文档传参 |

## 常见问题

- **`/health` 里 redis 是 error**：Memurai/Redis 没启动，或不在 6379。
- **8000 被占用**：换 `--port 8011`，前端 baseURL 同步改。
- **取号返回 401**：没带 `Authorization`，或 token 不是本服务签发。
- **扫码返回 400“系统为您分配的是 Fxx”**：扫错门，按提示去对应隔间。
- **退房返回 400“您当前没有正在使用的隔间”**：票已被取消或已退过。
- **隔间一直是红色**：报修导致的需管理员 `fault-done`；其他异常直接 `/sim/reset`。