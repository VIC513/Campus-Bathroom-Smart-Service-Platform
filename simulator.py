"""
数据仿真器（Simulator）
基于问卷数据，模拟浴室隔间状态变化
使用 Redis 存储隔间状态 + WebSocket 回调推送 + 自动补位叫号
成员1：后端 Lead & DevOps
"""

import random
import asyncio
import json
import os
import time
from datetime import datetime


# ============================================================
# 1. 仿真参数（基于问卷统计结果）
# ============================================================

SIM_CONFIG = {
    # 题 3：洗澡时长分布（秒）
    "avg_duration_seconds": 1130,    # 问卷加权平均：18.8 分钟
    "std_seconds": 450,              # 标准差约 7.5 分钟
    "min_duration": 300,             # 最短 5 分钟
    "max_duration": 2700,            # 最长 45 分钟

    # 题 2：24 小时到达概率权重（总和 = 1.0）
    "hourly_weights": [
        0.00, 0.00, 0.00, 0.00, 0.00, 0.00,  # 00-05
        0.01, 0.01, 0.01, 0.01, 0.01, 0.01,  # 06-11
        0.02, 0.03, 0.02, 0.03, 0.03, 0.05,  # 12-17
        0.15, 0.15, 0.21, 0.15, 0.05, 0.05,  # 18-23
    ],

    # 题 5：最大等待容忍（秒）
    "max_wait_seconds": 360,

    # 题 6：跨区推荐接受率（暂不用，多楼栋时再用）
    "accept_recommendation_rate": 0.75,

    # 仿真运行参数
    "tick_seconds": 5,
    "idle_to_occupied_prob": 0.1,
}


# ============================================================
# 1.1 水温仿真与使用记录
# ============================================================

# 水温基准：只模拟「水温」这一项，不再引入环境温度
WATER_TEMP_BASE = 41.0
# 有效使用时长门槛：不足 2 分钟的记录由后端标记 is_valid=False，交给算法端过滤
MIN_VALID_USAGE_SECONDS = 120
# Redis List：算法端可直接消费的使用记录
USAGE_RECORDS_KEY = "usage:records"
# 记录保留上限可通过环境变量调整，避免长期运行时无界增长
USAGE_RECORD_LIMIT = max(100, int(os.getenv("USAGE_RECORD_LIMIT", "1000")))


def next_water_temp(prev=None) -> float:
    """模拟水温传感器：围绕基准值小幅波动，并向基准回归，限制在 37~45℃。"""
    base = prev if isinstance(prev, (int, float)) else WATER_TEMP_BASE
    value = base * 0.7 + WATER_TEMP_BASE * 0.3 + random.uniform(-0.25, 0.25)
    return round(max(37.0, min(45.0, value)), 1)


def record_usage(
    redis_client,
    *,
    stall_id: str,
    user_id: str,
    start_at: float,
    end_at: float,
    is_simulated: bool,
    water_temp: float,
) -> dict:
    """
    写入一条使用记录：
    - duration_seconds：实际使用时长；
    - is_valid：不足 MIN_VALID_USAGE_SECONDS 的记录标记为 False；
    - is_simulated：区分仿真器生成的数据与用户真实扫码产生的数据。
    """
    duration = max(0, int(end_at - start_at))
    record = {
        "stall_id": stall_id,
        "user_id": user_id,
        "start_at": round(start_at, 3),
        "end_at": round(end_at, 3),
        "duration_seconds": duration,
        "is_valid": duration >= MIN_VALID_USAGE_SECONDS,
        "is_simulated": is_simulated,
        "water_temp": round(water_temp, 1),
        "recorded_at": datetime.now().isoformat(),
    }
    try:
        redis_client.rpush(USAGE_RECORDS_KEY, json.dumps(record))
        redis_client.ltrim(USAGE_RECORDS_KEY, -USAGE_RECORD_LIMIT, -1)
    except Exception:
        # 记录写入失败不能影响主流程
        pass
    return record


# ============================================================
# 2. 仿真器
# ============================================================

class Simulator:
    def __init__(self):
        self.running = False
        self.r = None
        self.task = None
        self.total_arrivals = 0
        self.total_completed = 0
        self.on_update = None        # WebSocket 回调

    def attach_redis(self, redis_client):
        """绑定 Redis 客户端"""
        self.r = redis_client

    def set_update_callback(self, callback):
        """设置状态变化回调（用于 WebSocket 推送）"""
        self.on_update = callback

    def generate_duration(self) -> int:
        """生成一个洗澡时长（秒）"""
        cfg = SIM_CONFIG
        d = int(random.gauss(cfg["avg_duration_seconds"], cfg["std_seconds"]))
        return max(cfg["min_duration"], min(d, cfg["max_duration"]))

    def get_hourly_prob(self) -> float:
        """根据当前小时，返回该小时的到达概率"""
        hour = datetime.now().hour
        weight = SIM_CONFIG["hourly_weights"][hour]
        return weight * SIM_CONFIG["idle_to_occupied_prob"] * 10

    async def run(self):
        """仿真主循环"""
        self.running = True
        print(f"[仿真器] 已启动 {datetime.now()}")

        while self.running:
            if self.r is None:
                await asyncio.sleep(SIM_CONFIG["tick_seconds"])
                continue

            try:
                raw = self.r.get("stalls")
                if raw is None:
                    await asyncio.sleep(SIM_CONFIG["tick_seconds"])
                    continue
                stalls = json.loads(raw)
                prob = self.get_hourly_prob()

                now_ts = time.time()

                # 1. 随机产生洗澡的人 / 已有的人洗完
                for s in stalls:
                    # 水温持续小幅波动（模拟供水温度传感器读数）
                    s["water_temp"] = next_water_temp(s.get("water_temp"))

                    if s["status"] == "idle":
                        if random.random() < prob:
                            s["status"] = "occupied"
                            s["used_seconds"] = 0
                            s["is_simulated"] = True
                            self.total_arrivals += 1
                    elif s["status"] == "occupied":
                        s["used_seconds"] += SIM_CONFIG["tick_seconds"]
                        is_simulated = s.get("is_simulated", True)
                        if is_simulated and s["used_seconds"] >= self.generate_duration():
                            # 先落一条仿真使用记录（is_valid 供算法端过滤）
                            record_usage(
                                self.r,
                                stall_id=s["stall_id"],
                                user_id="simulator",
                                start_at=now_ts - s["used_seconds"],
                                end_at=now_ts,
                                is_simulated=True,
                                water_temp=s.get("water_temp", WATER_TEMP_BASE),
                            )
                            s["status"] = "idle"
                            s["used_seconds"] = 0
                            self.total_completed += 1
                            # 仿真自动释放时同步清理使用者绑定：
                            # 否则真实扫码用户会被“使用中”锁住，无法再次取号/离场
                            user_key = f"stall:{s['stall_id']}:user"
                            username = self.r.get(user_key)
                            if username:
                                self.r.delete(f"user:{username}:using_stall")
                                self.r.delete(user_key)
                        elif not is_simulated and s["used_seconds"] >= 7200:
                            # 仿真隔离：真实用户占用不按仿真时长释放，仅在超过 2 小时时兜底
                            record_usage(
                                self.r,
                                stall_id=s["stall_id"],
                                user_id="unknown",
                                start_at=now_ts - s["used_seconds"],
                                end_at=now_ts,
                                is_simulated=False,
                                water_temp=s.get("water_temp", WATER_TEMP_BASE),
                            )
                            s["status"] = "idle"
                            s["used_seconds"] = 0
                            user_key = f"stall:{s['stall_id']}:user"
                            username = self.r.get(user_key)
                            if username:
                                self.r.delete(f"user:{username}:using_stall")
                                self.r.delete(user_key)

               # ========================================================
                # 2. 【超时释放】检查有没有人预约了(reserved)但3分钟没来扫码
                # ========================================================
                for s in stalls:
                    if s["status"] == "reserved" and "assign_time" in s:
                        if time.time() - s["assign_time"] > 180: # 180秒 = 3分钟
                            print(f"[超时释放] 隔间 {s['stall_id']} 预约超时，已回收！")
                            s["status"] = "idle"
                            s["is_simulated"] = True
                            del s["assign_time"]
                            
                            # 清理映射表，并给超时用户留案底
                            ticket_map = json.loads(self.r.get("ticket_to_stall") or "{}")
                            for t_id, st_id in list(ticket_map.items()):
                                if st_id == s["stall_id"]:
                                    del ticket_map[t_id]
                                    self.r.set("ticket_to_stall", json.dumps(ticket_map))
                                    
                                    # 找到该票号对应的用户，删掉他的票，并打上超时标记
                                    keys = self.r.keys("user:*:ticket")
                                    for k in keys:
                                        if self.r.get(k) == t_id:
                                            self.r.delete(k)
                                            username = k.split(":")[1]
                                            self.r.set(f"user:{username}:timeout_flag", "true", ex=300) # 案底保留5分钟
                                    break
                # ========================================================
                # 3. 【自动补位】有空闲隔间且队列有人，自动叫号分配
                # ========================================================
                idle_stalls = [s for s in stalls if s["status"] == "idle"]
                while idle_stalls:
                    ticket_id = self.r.lpop("queue:female")
                    if not ticket_id:
                        break
                    
                    stall = idle_stalls.pop(0)
                    # 这里补位也是分配给用户，状态变成 reserved（等待他来扫码）
                    stall["status"] = "reserved"
                    stall["used_seconds"] = 0
                    stall["assign_time"] = now_ts
                    # SIMQ 开头的是 /sim/trigger-peak 注入的演示排队号，其余视为真实用户
                    stall["is_simulated"] = str(ticket_id).startswith("SIMQ")
                    
                    ticket_map = json.loads(self.r.get("ticket_to_stall") or "{}")
                    ticket_map[ticket_id] = stall["stall_id"]
                    self.r.set("ticket_to_stall", json.dumps(ticket_map))

                # 写回 Redis
                self.r.set("stalls", json.dumps(stalls))

                # 通过 WebSocket 推送给前端
                if self.on_update:
                    await self.on_update(stalls)

            except Exception as e:
                print(f"[仿真器] 出错：{e}")

            await asyncio.sleep(SIM_CONFIG["tick_seconds"])

        print(f"[仿真器] 已停止 {datetime.now()}")
    def start(self):
        if not self.running:
            self.task = asyncio.create_task(self.run())

    def stop(self):
        self.running = False

    def status(self):
        return {
            "running": self.running,
            "total_arrivals": self.total_arrivals,
            "total_completed": self.total_completed,
        }


# 全局单例
simulator = Simulator()