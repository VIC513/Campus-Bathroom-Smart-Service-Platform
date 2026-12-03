# -*- coding: utf-8 -*-
"""
校园浴室智能调度系统 —— 后端全量功能测试脚本（黑盒 API + 白盒状态注入）

用法：
    python test_api_full.py                    # 默认 http://127.0.0.1:8011
    python test_api_full.py http://127.0.0.1:8000

说明：
    - 依赖：requests 不需要；仅用标准库 urllib，另需 websockets / redis / PyJWT。
    - 脚本会调用 /sim/reset 重置业务数据，并创建 test_* 测试账号，结束时自动清理。
    - 超时 / 自动补位等依赖仿真器 5s tick 的用例，用轮询等待，最长 30s。
"""

import asyncio
import json
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import jwt
import redis as redis_lib
import websockets

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8011").rstrip("/")
WS_URL = BASE.replace("http", "ws", 1) + "/ws/stalls"
R = redis_lib.Redis(host="localhost", port=6379, decode_responses=True)

RESULTS = []
SECTION = ""


def section(title):
    global SECTION
    SECTION = title
    print(f"\n---------- {title} ----------")


def case(name, ok, detail="", warn=False):
    status = "WARN" if warn else ("PASS" if ok else "FAIL")
    RESULTS.append({"section": SECTION, "name": name, "status": status, "detail": str(detail)})
    print(f"[{status}] {name}" + (f"  |  {detail}" if detail else ""))
    return ok


def call(method, path, token=None, body=None, params=None, timeout=15):
    url = BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = raw
        return e.code, parsed
    except Exception as e:  # 连接失败等
        return -1, str(e)


def stall_of(stall_id):
    code, data = call("GET", "/stalls", params={"stall_id": stall_id})
    return data[0] if code == 200 and isinstance(data, list) else None


def wait_until(fn, timeout=30, interval=1.0):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if fn():
                return True
        except Exception:
            pass
        time.sleep(interval)
    return False


def login(username, password):
    return call("POST", "/auth/login", body={"username": username, "password": password})


def ensure_account(username, password, role):
    """优先用 README 预置账号登录；失败则注册一个测试账号。"""
    code, body = login(username, password)
    if code == 200:
        return body["access_token"], username, True
    reg_name = "test_" + username
    call("POST", "/auth/register", body={"username": reg_name, "password": password, "role": role})
    code, body = login(reg_name, password)
    return (body["access_token"] if code == 200 else None), reg_name, False


# ============================================================
# 0. 登录 + 环境重置
# ============================================================
section("0. 登录与环境准备")
admin_token, admin_name, admin_seeded = ensure_account("admin", "admin123", "admin")
case("管理员账号可登录（README: admin/admin123）", admin_token is not None,
     "使用预置账号" if admin_seeded else "预置账号登录失败，已改用 test_admin")

user_token, user_name, user_seeded = ensure_account("user", "user123", "user")
case("普通用户账号可登录（README: user/user123）", user_token is not None,
     "使用预置账号" if user_seeded else "预置账号登录失败，已改用 test_user")

if not admin_token:
    print("无法获得管理员 token，终止测试")
    sys.exit(1)

code, body = call("POST", "/sim/reset", token=admin_token)
case("POST /sim/reset 重置成功", code == 200, f"{code} {body}")

# ============================================================
# 1. 基础接口
# ============================================================
section("1. 基础接口")
code, body = call("GET", "/")
case("GET / 返回服务信息", code == 200 and "校园浴室" in body.get("message", ""), code)

code, body = call("GET", "/health")
case("GET /health Redis 正常", code == 200 and body.get("status") == "ok" and body.get("redis") == "ok", body)

try:
    with urllib.request.urlopen(BASE + "/docs", timeout=10) as resp:
        docs_code, docs_html = resp.status, resp.read().decode()
except Exception as exc:
    docs_code, docs_html = -1, str(exc)
case("GET /docs Swagger 文档可访问", docs_code == 200 and "swagger" in docs_html.lower(), docs_code)

code, body = call("GET", "/stats")
case("重置后 15 个隔间全部空闲",
     code == 200 and body["total_stalls"] == 15 and body["idle_stalls"] == 15
     and body["occupied_stalls"] == 0 and body["queue_length"] == 0,
     f"idle={body.get('idle_stalls')} occ={body.get('occupied_stalls')} queue={body.get('queue_length')}")

code, body = call("GET", "/stalls")
case("GET /stalls 返回 15 条且字段完整",
     code == 200 and len(body) == 15 and all(k in body[0] for k in ("stall_id", "status", "used_seconds", "water_temp")),
     len(body) if isinstance(body, list) else body)

code, body = call("GET", "/stalls", params={"status": "idle"})
case("GET /stalls?status=idle 过滤正确", code == 200 and len(body) == 15, len(body))

code, body = call("GET", "/stalls", params={"stall_id": "F01"})
case("GET /stalls?stall_id=F01 精确查询", code == 200 and len(body) == 1 and body[0]["stall_id"] == "F01", code)

code, body = call("GET", "/stalls", params={"stall_id": "F99"})
case("GET /stalls 不存在的隔间返回 404", code == 404, code)

code, body = call("GET", "/predict")
case("GET /predict 空载等待为 0 且 low",
     code == 200 and body["wait_seconds"] == 0 and body["level"] == "low", body)

code, body = call("GET", "/recommend")
case("GET /recommend 空闲充足返回 good", code == 200 and body["level"] == "good", body)

# ============================================================
# 2. 认证与权限
# ============================================================
section("2. 认证与权限")
ts = int(time.time())
tmp_user = f"test_dup_{ts}"

code, body = call("POST", "/auth/register", body={"username": tmp_user, "password": "pw123456"})
case("注册新用户成功", code == 200, body)
code, body = call("POST", "/auth/register", body={"username": tmp_user, "password": "pw123456"})
case("重复注册返回 400", code == 400, body)

code, body = call("POST", "/auth/register", body={"username": "x"})
case("注册缺字段返回 422", code == 422, code)

code, body = login(admin_name, "wrong-password")
case("错误密码登录返回 400", code == 400, body)
code, body = login("no_such_user_9999", "whatever")
case("不存在账号登录返回 400", code == 400, body)

code, body = call("POST", "/queue", body={"user_id": "u1"})
case("未登录取号返回 401", code == 401, code)
code, body = call("POST", "/queue", body={"user_id": "u1"}, token="fake.jwt.token")
case("伪造 token 返回 401", code == 401, code)

code, body = call("GET", "/admin/pending", token=user_token)
case("普通用户访问管理接口返回 403", code == 403, code)
code, body = call("GET", "/admin/pending")
case("未登录访问管理接口被拒绝", code in (401, 403), f"{code}（语义上应为 401，实际 403，属不规范但不可绕过）")

# 提权检测：注册时 role 由前端提交
esc_user = f"test_esc_{ts}"
code, body = call("POST", "/auth/register", body={"username": esc_user, "password": "pw123456", "role": "admin"})
esc_token = None
if code == 200:
    code2, body2 = login(esc_user, "pw123456")
    esc_token = body2.get("access_token") if code2 == 200 else None
code, body = call("GET", "/admin/pending", token=esc_token) if esc_token else (-1, "no token")
case("注册接口不应允许自选 admin 角色（提权）", code == 403,
     f"register={esc_user} 后访问 /admin/pending 得到 {code}（实际已获得管理员权限）")

# JWT 无过期时间
try:
    payload = jwt.decode(user_token, options={"verify_signature": False})
except Exception as e:
    payload = {"error": str(e)}
case("JWT 含过期时间 exp", "exp" in payload, f"payload={payload}")

# ============================================================
# 3. 取号 → 扫码 → 退房 主流程
# ============================================================
section("3. 取号-扫码-退房主流程")
call("POST", "/sim/reset", token=admin_token)

code, body = call("POST", "/queue", body={"user_id": user_name}, token=user_token)
ticket = body.get("ticket_id") if isinstance(body, dict) else None
case("有闲置隔间时取号直接分配隔间",
     code == 200 and body.get("stall_id") == "F01" and body.get("position") == 0 and ticket == "F0001",
     body)

code, stats = call("GET", "/stats")
case("取号后 stats 显示 reserved=1", code == 200 and stats["reserved_stalls"] == 1, stats)

code, body = call("GET", "/queue/my_ticket", token=user_token)
case("my_ticket 返回 calling + 隔间号",
     code == 200 and body["status"] == "calling" and body["stall_id"] == "F01", body)

code, body = call("POST", "/queue", body={"user_id": user_name}, token=user_token)
case("重复取号被拒绝（400）", code == 400, body)

code, body = call("POST", "/queue/scan_checkin", body={"stall_id": "F02"}, token=user_token)
case("扫错隔间被拒绝并提示正确隔间",
     code == 400 and "F01" in str(body.get("detail", "")), body)

code, body = call("POST", "/queue/scan_checkin", body={"stall_id": "F01"}, token=user_token)
case("扫正确隔间核销成功", code == 200 and body.get("status") == "success", body)
st = stall_of("F01")
case("核销后隔间变为 occupied 且记录 start_time",
     st is not None and st["status"] == "occupied" and "start_time" in st,
     st and {k: st.get(k) for k in ("status", "is_simulated", "start_time")})

code, body = call("GET", "/queue/my_ticket", token=user_token)
case("使用中 my_ticket 状态应为 using/occupied", body.get("status") in ("using", "occupied"),
     f"实际 status={body.get('status')}")

# 白盒注入：把开始时间改成 200 秒前，验证 >=120s 才算有效洗浴
stalls_raw = json.loads(R.get("stalls"))
for s in stalls_raw:
    if s["stall_id"] == "F01":
        s["start_time"] = time.time() - 200
R.set("stalls", json.dumps(stalls_raw))

code, body = call("POST", "/queue/checkout", token=user_token)
case("退房成功并返回时长/有效性",
     code == 200 and 195 <= body.get("used_time_seconds", 0) <= 210 and body.get("is_valid") is True,
     body)
case("退房后隔间恢复 idle", (stall_of("F01") or {}).get("status") == "idle", (stall_of("F01") or {}).get("status"))

code, body = call("POST", "/queue/checkout", token=user_token)
case("无票退房返回 400", code == 400, body)
code, body = call("GET", "/queue/my_ticket", token=user_token)
case("退房后 my_ticket 为 no_ticket", body.get("status") == "no_ticket", body)

# 线下扫码两条路径
code, body = call("POST", "/queue/scan_checkin", body={"stall_id": "F03"}, token=user_token)
case("未取票扫码空闲隔间，自动分配并占用", code == 200 and (stall_of("F03") or {}).get("status") == "occupied", body)

code, body = call("POST", "/queue/scan_checkin", body={"stall_id": "F99"}, token=user_token)
case("扫不存在的隔间返回 404", code == 404, code)

other_token = None
call("POST", "/auth/register", body={"username": f"test_o_{ts}", "password": "pw123456"})
c2, b2 = login(f"test_o_{ts}", "pw123456")
other_token = b2.get("access_token") if c2 == 200 else None
code, body = call("POST", "/queue/scan_checkin", body={"stall_id": "F03"}, token=other_token)
case("无票扫已被占用的隔间被拒绝", code == 400 and "占用" in str(body.get("detail", "")), body)

code, body = call("POST", "/queue/checkout", token=user_token)
case("线下扫码用户可正常退房", code == 200, body)

# ============================================================
# 4. 排队 / 取消 / 越权
# ============================================================
section("4. 排队与取消")
call("POST", "/sim/reset", token=admin_token)
call("POST", "/sim/trigger-peak", token=admin_token)

code, body = call("GET", "/stats")
case("trigger-peak 后 15 占用 + 6 人排队",
     code == 200 and body["occupied_stalls"] == 15 and body["queue_length"] == 6, body)

code, body = call("POST", "/queue", body={"user_id": user_name}, token=user_token)
case("满员时取号进入队列 position=7",
     code == 200 and body.get("position") == 7 and body.get("stall_id") is None, body)
my_ticket = body.get("ticket_id")

code, body = call("GET", "/queue/my_ticket", token=user_token)
case("排队中 my_ticket 返回 queuing + 名次",
     code == 200 and body["status"] == "queuing" and body["position"] == 7, body)

code, body = call("POST", "/queue/cancel", params={"ticket_id": my_ticket}, token=user_token)
case("取消排队成功并释放票号", code == 200, body)
code, body = call("GET", "/stats")
case("取消后队列长度回到 6", body.get("queue_length") == 6, body.get("queue_length"))

code, body = call("POST", "/queue/cancel", params={"ticket_id": "F9999"}, token=user_token)
case("取消不存在的票返回 404", code == 404, code)

code, body = call("POST", "/queue/cancel", body={"ticket_id": my_ticket}, token=user_token)
case("cancel 支持 JSON body 传 ticket_id（联调友好性）", code == 200,
     f"实际返回 {code}（接口只接受 query 参数）", warn=True)

# 排队中扫码占空闲隔间（状态机漏洞）：先排队，再释放一个空闲隔间
call("POST", "/queue", body={"user_id": user_name}, token=user_token)
code, mine = call("GET", "/queue/my_ticket", token=user_token)
case("前置条件：用户处于排队中", mine.get("status") == "queuing", mine)

stalls_raw = json.loads(R.get("stalls"))
for s in stalls_raw:
    if s["stall_id"] == "F15":
        s["status"] = "idle"
        s["is_simulated"] = False
        s.pop("assign_time", None)
R.set("stalls", json.dumps(stalls_raw))

code, body = call("POST", "/queue/scan_checkin", body={"stall_id": "F15"}, token=user_token)
scan_ok = code == 200
code2, body2 = call("POST", "/queue/checkout", token=user_token)
case("排队中的票扫空闲隔间应被拒绝（应先叫号）", not scan_ok,
     f"实际扫码 {code}，随后退房 {code2}：隔间被占用但票未绑定，无法退房" if code2 != 200 else f"扫码 {code}")

# 越权取消：B 取消 A 的票（放在最后，避免污染前面用例）
call("POST", "/queue", body={"user_id": user_name}, token=user_token)
code, body = call("GET", "/queue/my_ticket", token=user_token)
victim_ticket = body.get("ticket_id")
code, body = call("POST", "/queue/cancel", params={"ticket_id": victim_ticket}, token=other_token)
case("他人票号不可被越权取消", code in (403, 404),
     f"用户 B 用 A 的票号取消，实际返回 {code}（越权成功）")

# ============================================================
# 5. 仿真器：WebSocket / 自动补位 / 预约超时
# ============================================================
section("5. 仿真器：WebSocket / 自动补位 / 预约超时")
call("POST", "/sim/reset", token=admin_token)
code, body = call("POST", "/sim/start", token=admin_token)
case("POST /sim/start 启动仿真", code == 200 and body.get("status", {}).get("running") is True, body)

code, body = call("GET", "/sim/status", token=admin_token)
case("GET /sim/status 返回运行中", code == 200 and body.get("running") is True, body)


async def ws_probe(timeout=15):
    async with websockets.connect(WS_URL, open_timeout=5) as ws:
        raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
        return json.loads(raw)


try:
    msg = asyncio.run(ws_probe())
    ok = msg.get("type") == "stalls_update" and len(msg.get("data", [])) == 15
    case("WebSocket 收到 stalls_update 推送（15 条）", ok, f"type={msg.get('type')} n={len(msg.get('data', []))}")
except Exception as e:
    case("WebSocket 收到 stalls_update 推送（15 条）", False, repr(e))

# 自动补位：队列里只留真实用户票，制造一个即将结束的仿真占用
call("POST", "/sim/reset", token=admin_token)
call("POST", "/sim/trigger-peak", token=admin_token)
code, body = call("POST", "/queue", body={"user_id": user_name}, token=user_token)
real_ticket = body.get("ticket_id")
R.delete("queue:female")
R.rpush("queue:female", real_ticket)
stalls_raw = json.loads(R.get("stalls"))
for s in stalls_raw:
    if s["stall_id"] == "F07":
        s["status"] = "occupied"
        s["is_simulated"] = True
        s["used_seconds"] = 99999
R.set("stalls", json.dumps(stalls_raw))

assigned = wait_until(lambda: (stall_of("F07") or {}).get("status") == "reserved")
tmap = json.loads(R.get("ticket_to_stall") or "{}")
case("仿真器自动把空闲隔间分配给队首真实用户",
     assigned and tmap.get(real_ticket) == "F07",
     f"F07 status={(stall_of('F07') or {}).get('status')}, ticket_map={tmap}")
code, body = call("GET", "/queue/my_ticket", token=user_token)
case("补位后 my_ticket 显示叫号", body.get("status") == "calling", body)

# 预约超时：把 assign_time 回拨 181 秒
stalls_raw = json.loads(R.get("stalls"))
for s in stalls_raw:
    if s["stall_id"] == "F07":
        s["assign_time"] = time.time() - 181
R.set("stalls", json.dumps(stalls_raw))
reclaimed = wait_until(lambda: (stall_of("F07") or {}).get("status") == "idle")
case("预订超过 180s 未扫码，隔间被回收", reclaimed, (stall_of("F07") or {}).get("status"))
case("超时后票号映射被清理", real_ticket not in json.loads(R.get("ticket_to_stall") or "{}"),
     json.loads(R.get("ticket_to_stall") or "{}"))
code, body = call("GET", "/queue/my_ticket", token=user_token)
case("超时用户首次查询返回 expired 提示", body.get("status") == "expired", body)
code, body = call("GET", "/queue/my_ticket", token=user_token)
case("过期提示只弹一次，再次查询为 no_ticket", body.get("status") == "no_ticket", body)

code, body = call("GET", "/sim/status", token=admin_token)
case("仿真器统计在运行中累积", body.get("total_arrivals", 0) > 0, body)

call("POST", "/sim/stop", token=admin_token)
time.sleep(6)
code, body = call("GET", "/sim/status", token=admin_token)
case("POST /sim/stop 停止仿真", code == 200 and body.get("running") is False, body)
call("POST", "/sim/reset", token=admin_token)

# ============================================================
# 6. 报修 / 报清理 / 管理员处理
# ============================================================
section("6. 报修与后台处理")
code, body = call("POST", "/feedback/fault",
                  body={"stall_id": "F05", "reason": "不存在的理由", "user_id": user_name}, token=user_token)
case("非法报修原因返回 400", code == 400, body)

code, body = call("POST", "/feedback/fault",
                  body={"stall_id": "F99", "reason": "水温异常", "user_id": user_name}, token=user_token)
case("不存在的隔间报修返回 404", code == 404, code)

code, body = call("POST", "/feedback/fault",
                  body={"stall_id": "F05", "reason": "水温异常", "detail": "水一直是凉的", "user_id": "spoofed_id"},
                  token=user_token)
case("报修成功且隔间变 fault",
     code == 200 and (stall_of("F05") or {}).get("status") == "fault", body)

code, body = call("GET", "/admin/feedback", params={"type": "fault", "status": "pending"}, token=admin_token)
last = body[-1] if isinstance(body, list) and body else {}
case("后台可查询待处理报修", code == 200 and len(body) >= 1, f"pending={len(body) if isinstance(body, list) else body}")
case("报修记录的 user_id 应取自登录身份而非请求体", last.get("user_id") == user_name,
     f"实际记录 user_id={last.get('user_id')}（伪造为 spoofed_id 也被接受）")
case("报修记录 is_test 字段应反映真实来源", last.get("is_test") is not True,
     f"实际 is_test={last.get('is_test')}（固定写死为 True）")

code, body = call("POST", "/admin/fault-done", params={"stall_id": "F05"}, token=admin_token)
case("管理员完成维修后隔间恢复 idle",
     code == 200 and (stall_of("F05") or {}).get("status") == "idle", body)
code, body = call("POST", "/admin/fault-done", params={"stall_id": "F05"}, token=admin_token)
case("对非 fault 隔间重复完成维修返回 400", code == 400, body)

code, body = call("POST", "/feedback/cleaning",
                  body={"stall_id": "F06", "reason": "有异味", "user_id": user_name}, token=user_token)
case("报清理成功且隔间变 cleaning",
     code == 200 and (stall_of("F06") or {}).get("status") == "cleaning", body)
code, body = call("POST", "/feedback/cleaning",
                  body={"stall_id": "F06", "reason": "乱写", "user_id": user_name}, token=user_token)
case("非法清理原因返回 400", code == 400, body)
code, body = call("POST", "/admin/cleaning-done", params={"stall_id": "F06"}, token=admin_token)
case("管理员完成清理后隔间恢复 idle", code == 200 and (stall_of("F06") or {}).get("status") == "idle", body)

code, body = call("GET", "/admin/pending", token=admin_token)
case("GET /admin/pending 结构正确",
     code == 200 and all(k in body for k in ("fault_stalls", "cleaning_stalls", "pending_feedbacks")), body)

# 使用中报修导致无法退房
call("POST", "/sim/reset", token=admin_token)
call("POST", "/queue", body={"user_id": user_name}, token=user_token)
call("POST", "/queue/scan_checkin", body={"stall_id": "F01"}, token=user_token)
call("POST", "/feedback/fault", body={"stall_id": "F01", "reason": "花洒堵塞", "user_id": user_name}, token=user_token)
code, body = call("POST", "/queue/checkout", token=user_token)
case("使用中报修后仍可正常退房", code == 200,
     f"{code} {body}")
call("POST", "/admin/fault-done", params={"stall_id": "F01"}, token=admin_token)

# 全局切换
code, body = call("POST", "/admin/maintenance-all", token=admin_token)
n_fault = sum(1 for s in json.loads(R.get("stalls")) if s["status"] == "fault")
case("一键维修：全部 15 间进入 fault", code == 200 and body.get("action") == "start" and n_fault == 15,
     f"action={body.get('action')} fault={n_fault}")
code, body = call("POST", "/admin/maintenance-all", token=admin_token)
n_idle = sum(1 for s in json.loads(R.get("stalls")) if s["status"] == "idle")
case("再次一键维修：全部恢复 idle", code == 200 and body.get("action") == "end" and n_idle == 15,
     f"action={body.get('action')} idle={n_idle}")

code, body = call("POST", "/admin/cleaning-all", token=admin_token)
n_clean = sum(1 for s in json.loads(R.get("stalls")) if s["status"] == "cleaning")
case("一键清理：全部 15 间进入 cleaning", body.get("action") == "start" and n_clean == 15,
     f"action={body.get('action')} cleaning={n_clean}")
code, body = call("POST", "/admin/cleaning-all", token=admin_token)
case("再次一键清理：全部恢复 idle", body.get("action") == "end", body)

code, body = call("GET", "/stats")
case("维护/清理状态不计入使用率", body["usage_rate"] == 0.0, body)

# ============================================================
# 7. 仿真控制接口
# ============================================================
section("7. 仿真控制接口")
call("POST", "/sim/reset", token=admin_token)
code, body = call("POST", "/sim/trigger-peak", token=admin_token)
case("trigger-peak 返回 15 占用 + 6 排队",
     code == 200 and body.get("occupied") == 15 and body.get("queue_length") == 6, body)
code, body = call("GET", "/stats")
case("trigger-peak 后使用率 100%", body["usage_rate"] == 1.0, body)
code, body = call("POST", "/sim/trigger-peak", token=admin_token)
case("重复 trigger-peak 不叠加队列（仍为 6）", (call("GET", "/stats")[1])["queue_length"] == 6,
     (call("GET", "/stats")[1])["queue_length"])
code, body = call("POST", "/sim/start", token=admin_token)
case("停止后再次启动仿真", code == 200 and body.get("status", {}).get("running") is True, body)
code, body = call("POST", "/sim/stop", token=admin_token)
time.sleep(6)
case("仿真停止状态同步", call("GET", "/sim/status", token=admin_token)[1].get("running") is False, "")
call("POST", "/sim/reset", token=admin_token)

# ============================================================
# 8. 并发
# ============================================================
section("8. 并发安全")
# 8.1 同一用户并发取号
call("POST", "/sim/reset", token=admin_token)
dup_results = []
lock = threading.Lock()
barrier = threading.Barrier(10)


def dup_worker():
    barrier.wait()
    c, b = call("POST", "/queue", body={"user_id": user_name}, token=user_token)
    with lock:
        dup_results.append((c, b))


threads = [threading.Thread(target=dup_worker) for _ in range(10)]
for t in threads:
    t.start()
for t in threads:
    t.join()

ok_n = sum(1 for c, _ in dup_results if c == 200)
case("同一用户并发 10 次取号，只应成功 1 次", ok_n == 1, f"实际成功 {ok_n} 次")

# 8.2 20 个不同用户并发抢 15 个隔间
call("POST", "/sim/reset", token=admin_token)
cc_tokens = []
for i in range(1, 21):
    uname = f"test_cc_{ts}_{i:02d}"
    call("POST", "/auth/register", body={"username": uname, "password": "pw123456"})
    c, b = login(uname, "pw123456")
    if c == 200:
        cc_tokens.append(b["access_token"])

cc_results = []
lock2 = threading.Lock()
barrier2 = threading.Barrier(len(cc_tokens))


def cc_worker(tok):
    barrier2.wait()
    c, b = call("POST", "/queue", body={"user_id": "cc"}, token=tok)
    with lock2:
        cc_results.append((c, b))


threads = [threading.Thread(target=cc_worker, args=(t,)) for t in cc_tokens]
for t in threads:
    t.start()
for t in threads:
    t.join()

ok_res = [b for c, b in cc_results if c == 200]
assigned = [b["stall_id"] for b in ok_res if b.get("stall_id")]
queued = [b for b in ok_res if not b.get("stall_id")]
stats = call("GET", "/stats")[1]
case("20 人并发只有 15 人分到隔间",
     len(assigned) == 15 and len(queued) == 5,
     f"分配={len(assigned)} 排队={len(queued)} 失败={len(cc_results) - len(ok_res)}")
case("并发分配无重复隔间", len(set(assigned)) == len(assigned),
     f"重复隔间={[x for x in set(assigned) if assigned.count(x) > 1]}")
case("Redis 队列长度与排队响应一致", stats["queue_length"] == len(queued),
     f"queue={stats['queue_length']} 响应={len(queued)}")
case("occupied+reserved 不超过 15", stats["occupied_stalls"] + stats["reserved_stalls"] <= 15,
     f"occ={stats['occupied_stalls']} res={stats['reserved_stalls']}")

# ============================================================
# 9. 清理
# ============================================================
section("9. 环境清理")
call("POST", "/sim/stop", token=admin_token)
time.sleep(6)
call("POST", "/sim/reset", token=admin_token)
for pat in ("user:test_*", "user:test_*:ticket", "user:test_*:timeout_flag"):
    keys = R.keys(pat)
    if keys:
        R.delete(*keys)
code, body = call("GET", "/stats")
case("清理后系统回到 15 空闲", body["idle_stalls"] == 15 and body["queue_length"] == 0, body)

# ============================================================
# 汇总
# ============================================================
total = len(RESULTS)
passed = sum(1 for x in RESULTS if x["status"] == "PASS")
warned = sum(1 for x in RESULTS if x["status"] == "WARN")
failed = sum(1 for x in RESULTS if x["status"] == "FAIL")
print("\n" + "=" * 70)
print(f"总计 {total} 项：PASS {passed} / WARN {warned} / FAIL {failed}")
print("=" * 70)
for x in RESULTS:
    if x["status"] == "FAIL":
        print(f"FAIL  [{x['section']}] {x['name']}  |  {x['detail']}")
with open("test_results.json", "w", encoding="utf-8") as f:
    json.dump(RESULTS, f, ensure_ascii=False, indent=2)
print("详细结果已写入 test_results.json")