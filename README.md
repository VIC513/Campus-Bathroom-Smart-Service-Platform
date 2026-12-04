# 校园浴室智能调度系统

面向校园宿舍公共浴室的「数字孪生」调度平台。在无门磁/水流传感器的条件下，通过数据仿真引擎生成逼真的隔间状态与水温数据，打通「线上取号 → 线下扫码 → 使用计时 → 离场报告」的完整闭环，并提供 WebSocket 实时看板、排队叫号、报修工单与数据大盘。

- 后端：FastAPI + Redis + WebSocket + JWT
- 前端：Vue 3 + TypeScript + Vite + Pinia + Vant
- 算法侧预留：使用记录写入 Redis `usage:records`，供模型按 `is_valid` / `is_simulated` 过滤消费

## 一、核心业务闭环

系统采用严格的状态机与超时核销机制：

1. **线上取号（reserved）**：用户取号后系统分配隔间，状态变为 `reserved`（已预约/待核销）；也可在页面上指定隔间预约。
2. **线下扫码（occupied）**：到场扫码，后端校验票号与隔间是否匹配，匹配则变为 `occupied` 并开始计时。
3. **超时作废（expired）**：分配后 3 分钟内未扫码，仿真器自动释放隔间、作废票号，提示重新排队。
4. **扫码离场（idle）**：调用 `/queue/scan_checkout` 释放隔间并写入使用记录；不足 2 分钟的记录标记 `is_valid=false`，不计入统计。
5. **仿真隔离**：仿真器只自动释放 `is_simulated=true` 的占用；真实用户由离场接口结束，超过 2 小时才兜底释放。

隔间状态：`idle` 空闲（绿）、`reserved` 已预约（黄）、`occupied` 使用中（红）、`cleaning` 保洁（灰）、`fault` 维修（灰）。

用户票号状态（`GET /queue/my_ticket`）：`no_ticket` 无票、`queuing` 排队中、`calling` 已叫号、`expired` 超时作废。

## 二、目录结构

```text
.
├─ main.py                  # 后端核心：状态机、排队调度、鉴权、WebSocket、管理接口
├─ simulator.py             # 数据仿真引擎：状态流转、水温波动、使用记录、仿真隔离
├─ test_ws.py               # WebSocket 推送测试客户端
├─ start.bat / start.sh     # 一键启动脚本（默认启动前端，后端需按下方命令启动）
├─ frontend/                # Vue 3 前端工程
│  └─ src/
│     ├─ api/               # HTTP 封装与接口适配（safeFetch / strictFetch）
│     ├─ socket/            # WebSocket 订阅与断线重连
│     ├─ stores/            # Pinia：用户会话、浴室与排队状态
│     ├─ views/             # 10 个路由页面
│     ├─ components/        # 隔间地图、报修弹窗、图表等
│     └─ mock/              # 后端不可用时的读请求兜底数据
└─ docs/                    # 交付说明与历史归档
```

## 三、后端功能模块

### 1. 数据仿真器（simulator.py）

利用 `asyncio` 后台协程每 5 秒执行一次 Tick，遍历所有隔间：

- 基于 66 份校内问卷：女生平均洗浴 18.8 分钟（1130 秒），标准差 450 秒，范围 5～45 分钟。
- 按 24 小时到达概率表生成占用：19:00-23:00 为绝对高峰。
- 空闲隔间按当前时段权重转为占用；占用时长达到正态分布值后恢复空闲。
- 每次状态变化生成水温仿真值，并通过 WebSocket 广播。
- 仿真数据标记 `is_simulated=true`，与真实扫码用户互不干扰。

### 2. 核心 API

**认证**

- `POST /auth/register`：注册（强制 `role=user`，不可伪造管理员）
- `POST /auth/login`：登录获取 JWT，含 `iat` / `exp`（默认 72 小时，可用 `JWT_EXPIRE_HOURS` 调整）

**用户端（需 User Token）**

- `GET /stalls`：隔间快照（含 `status`、`used_seconds`、`water_temp`、`is_simulated`）
- `GET /stats`：全楼统计（含 `queue_length`、`avg_water_temp`、`reserved_stalls`）
- `GET /predict` / `GET /recommend`：等待预测与分流建议
- `POST /queue`：取号；带 `stall_id` 时指定隔间并校验存在性与空闲状态
- `GET /queue/my_ticket`：查询本人票号状态
- `POST /queue/cancel`：取消本人票号（非本人返回 403，管理员可代取消）
- `POST /queue/scan_checkin`：扫码核销，校验归属并消费票号
- `POST /queue/scan_checkout`：扫码离场，返回 `duration_seconds`、`is_valid`、`avg_water_temp`
- `POST /feedback/fault` / `POST /feedback/cleaning`：报修 / 报清理

**管理端（需 Admin Token）**

- `GET /admin/feedback` / `GET /admin/pending`：工单与待办汇总（含排队人数、平均水温）
- `POST /admin/maintenance-all` / `POST /admin/cleaning-all`：一键全局维修 / 清理
- `POST /admin/fault-done` / `POST /admin/cleaning-done`：单点完结工单

**演示与仿真（需 Admin Token）**

- `POST /sim/start` / `POST /sim/stop`：启停仿真器
- `POST /sim/trigger-peak`：强制 15 个隔间全满并注入 6 个 `SIMQ` 演示排队号
- `POST /sim/reset`：清空状态并重置系统

### 3. WebSocket 实时推送

- 端点：`ws://127.0.0.1:8000/ws/stalls`
- 连接建立后立即下发全量快照，格式 `{"type":"stalls_update","data":[...]}`
- 仿真器状态变化、取号、核销、离场、报修、管理端操作均主动推送，前端无需轮询隔间状态。

## 四、前端功能

前端共 10 个路由页面，管理与用户路由完全隔离：

| 路由 | 页面 | 主要能力 |
| --- | --- | --- |
| `/login` | 登录 / 注册 | 学号/手机号 + 密码、图形验证码、离线账号回退 |
| `/` | 首页 | 单楼看板、隔间选位预约、排队取号、报修入口、内嵌数据大盘 |
| `/bathhouse/:id` | 浴室详情 | 分区拓扑、指定隔间预约、等位预测、分流建议、报修 |
| `/queue` | 我的排队 | 票根、前方人数、5 秒轮询叫号、到号震动、取消排队 |
| `/scan` | 扫码使用 | 后置摄像头扫码、入场核销、计时、传感器自动离场、报修联动 |
| `/bath-reports` | 洗澡报告 | 时长/水温统计、习惯标签、近 7 次趋势、无效样本标记 |
| `/dashboard` | 数据大盘 | 用水高峰曲线、分区使用率、翻台率估算 |
| `/profile` | 我的 | 账号信息、常去浴室、报告与大盘入口、退出二次确认 |
| `/admin/login` | 管理员登录 | 独立入口，仅 `role=admin` 可进 |
| `/admin` | 管理后台 | 工单处理、完成维修、一键维修、排队/工单/水温汇总 |

**关键实现**

- **实时状态**：订阅 `/ws/stalls`，断线每 3 秒重连；后端未启动时静默失败，不影响页面。
- **读写分级**：读请求网络错误/5xx 回退 mock；写操作走 `strictFetch`，失败直接报错，绝不伪造成功；4xx 业务错误原样提示。
- **会话与权限**：JWT 存于 `bath_session`，请求拦截器统一附加；401 自动清会话并按角色跳登录页。
- **扫码入场**：先调用 `/queue/scan_checkin` 核销，失败阻止入场；离场调用 `/queue/scan_checkout`，随时可离场。
- **洗澡报告**：按账号存于 localStorage；后端返回 `is_valid=false` 的记录单独标红且不计入统计。
- **离线回退**：后端不可达时登录/注册使用本地离线账号（SHA-256 摘要存储）；管理员入口不做回退。
- **配置化**：楼栋与 WebSocket 地址通过环境变量注入，不硬编码。

## 五、本地启动

前置要求：Node.js 18+、Python 3.10+、Redis / Memurai（默认 `localhost:6379`）。

```powershell
# 1) 确认 Redis 已监听
netstat -ano | findstr :6379

# 2) 启动后端（项目根目录）
.\.venv\Scripts\python.exe -m uvicorn main:app --port 8000

# 3) 启动前端
cd frontend
npm install
npm run dev
```

- 后端文档：`http://127.0.0.1:8000/docs`
- 健康检查：`http://127.0.0.1:8000/health`
- 前端地址：`http://localhost:5173`，`/api` 与 `/ws` 由 Vite 代理到 8000

## 六、演示流程

1. `POST /sim/reset` 重置现场。
2. 管理员登录，按需 `POST /sim/start` 或 `POST /sim/trigger-peak`。
3. 用户登录 → 首页选空闲隔间预约（或全满时排队取号）。
4. 扫码页扫描隔间码 → 入场核销 → 观察计时与实时水温。
5. 点击结束使用 / 等待传感器自动离场 → 在「我的 → 洗澡报告」查看记录。
6. 管理端查看工单、完成维修、演示一键全部维修。
7. 运行 `python test_ws.py` 展示 WebSocket 实时推送。

## 七、配置项（环境变量）

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `JWT_SECRET` | 每次启动随机生成 | 生产必须固定，否则重启后全部 Token 失效 |
| `JWT_EXPIRE_HOURS` | `72` | Token 有效期 |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | 内置演示账号 | 启动时预置管理员，部署前必须覆盖 |
| `SIM_AUTOSTART` | `false` | 是否随服务自动启动仿真器 |
| `USAGE_RECORD_LIMIT` | `1000` | 使用记录保留条数 |
| `VITE_BATHHOUSE_ID` / `VITE_BATHHOUSE_NAME` / `VITE_BATHHOUSE_AREA` | 1 号楼 | 前端楼栋展示配置 |
| `VITE_WS_URL` | 同域推导 | 前后端分域部署时的 WebSocket 地址，HTTPS 页面自动使用 WSS |

## 八、v1.5.0 修复记录

- 水温特征统一为后端仿真值，前端首页、大盘、报告不再硬编码 41℃。
- 取消前端「满 2 分钟才允许离场」限制，由后端返回 `is_valid` 标记无效样本。
- 排队页改为每 5 秒轮询 `/queue/my_ticket`，移除本地模拟叫号按钮。
- 首页排队人数改用 `/stats.queue_length`；管理端接入 `/admin/pending` 汇总。
- 写操作严格化，失败不再回退 mock；JWT 增加 `iat` / `exp`；取消排队增加票号归属校验。
- 仿真器仅释放仿真占用，新增 `SIM_AUTOSTART` / `USAGE_RECORD_LIMIT` 配置。
- 前端刷新后恢复登录账号的 `user_id`，报修记录不再落到默认演示账号。
- 预约后本地隔间状态与后端对齐为 `reserved`。
- 翻台率改为按使用率稳定估算，刷新页面不再跳变。

## 九、已知遗留

- 每日用水高峰曲线仍为前端 mock（后端暂无统计接口）。
- 翻台率为使用率估算值，页面已标注；后端无真实统计。
- 洗澡报告与个人中心历史存于 localStorage，后端暂无按用户查询的历史接口。
- 清洁工单后端已有接口，前端管理端暂未接入。
- 当前为单楼栋实例，多楼栋需后端补充楼栋维度。
- 状态与使用记录以 Redis 为主，关系库持久化留待后续迭代。

## 十、历史文档

- [前端交付说明 v1.5.0](docs/前端交付说明-v1.5.0.md)
- [前端交付说明 v1.4.0](docs/前端交付说明-v1.4.0.md)
- 更早版本与旧交付物见 `docs/archive/`
