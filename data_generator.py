# -*- coding: utf-8 -*-
"""
校园浴室智能调度系统 —— 历史洗浴数据生成器（训练可用版）

与旧版的区别：
1. 不再是“每条记录独立随机”，而是按天做事件驱动仿真：15 个隔间真实占用、
   到达排队 FIFO、队满离场（balking），因此 queue_length_at_start / wait_seconds /
   idle_stalls_at_start 三列有真实变化，wait_seconds 可以直接当预测标签。
2. 到达量按楼栋规模放大（默认 300 人/天），高峰时段自然出现排队；
   旧版按 15 个隔间推人数，峰值也只有 7 人/小时，永远不会排队。
3. 异常样本与特征相关：水温异常会同时表现为 water_temp 越界 + 时长短；
   花洒堵塞/水压不足表现为单位时间用水量低；另有 1.5% 异常长时样本。
   旧版故障是纯随机标签，Isolation Forest 学不到任何东西。
4. 3% 提前离开样本（60~115 秒），让 is_valid 有区分度；旧版最短时长 300 秒，
   is_valid 恒为 t。
5. stall_id 由仿真分配，同一隔间不会出现时间重叠；旧版随机打隔间号，
   同一隔间同一时刻可能出现两条记录。

输出仍是原来的 18 列，表头与顺序不变，算法同学的读取代码不用改。

用法：
    python data_generator.py
"""

import csv
import heapq
import random
from collections import deque
from datetime import datetime, timedelta

import numpy as np

# ============================================================
# 1. 问卷驱动的参数配置 (基于 66 份真实问卷)
# ============================================================
SURVEY_CONFIG = {
    # 第3题：女生洗澡时长正态分布 (均值 ~18.8分钟, 标准差 ~7.5分钟)
    "female_duration": {"mu": 1130, "sigma": 450, "min": 300, "max": 2700},

    # 第2题：24小时到达概率权重 (根据选项占比换算)
    "hourly_weights": [
        0.00, 0.00, 0.00, 0.00, 0.00, 0.00,  # 00:00 - 05:59
        0.01, 0.01, 0.01, 0.01, 0.01, 0.01,  # 06:00 - 11:59
        0.03, 0.03, 0.02, 0.03, 0.04, 0.08,  # 12:00 - 17:59
        0.15, 0.25, 0.25, 0.15, 0.05, 0.01,  # 18:00 - 23:59
    ],

    # 水温舒适区
    "water_temp_effect": {"comfort_min": 38.0, "comfort_max": 42.0},
}

# 仿真参数
SIM_CONFIG = {
    "stall_count": 15,          # 单楼栋隔间数
    "daily_arrivals": 240,      # 每天到达人数（含最终离场的人）
    "max_queue": 8,            # 队列上限，超过则离场（balking）
    "fault_rate": 0.035,        # 故障样本占比
    "early_leave_rate": 0.03,   # 洗不到 2 分钟就离开
    "long_session_rate": 0.015, # 异常长时（疑似传感器/门锁卡住）
    "outdoor_temp": 8.0,        # 冬季室外温度，低于 10 度加 3 分钟
}


def generate_shower_duration(water_temp: float, outdoor_temp: float = None) -> int:
    """生成洗澡时长：正态分布 + 冬季加成 + 水温异常的短时离开"""
    cfg = SURVEY_CONFIG["female_duration"]
    outdoor_temp = SIM_CONFIG["outdoor_temp"] if outdoor_temp is None else outdoor_temp

    duration = int(np.random.normal(cfg["mu"], cfg["sigma"]))
    if outdoor_temp < 10.0:
        duration += 180
    if water_temp < 38.0 or water_temp > 42.0:
        # 水温不舒适，多数人冲一下就走
        duration = random.randint(180, 480)
    return max(cfg["min"], min(duration, cfg["max"]))


def make_session():
    """生成一次洗浴的完整属性（不含时间与隔间）"""
    is_fault = random.random() < SIM_CONFIG["fault_rate"]
    fault_type = ""
    if is_fault:
        fault_type = random.choices(
            ["水温异常", "门锁损坏", "花洒堵塞", "水压不足"],
            weights=[4, 2, 2, 2],
        )[0]

    if fault_type == "水温异常":
        water_temp = round(
            random.uniform(30.0, 37.0) if random.random() < 0.5 else random.uniform(43.0, 50.0), 1
        )
    else:
        water_temp = round(random.uniform(38.0, 42.0), 1)

    duration = generate_shower_duration(water_temp)
    is_valid = True

    if not is_fault:
        r = random.random()
        if r < SIM_CONFIG["early_leave_rate"]:
            # 提前离开：不满 2 分钟，数据判为无效
            duration = random.randint(60, 115)
            is_valid = False
        elif r < SIM_CONFIG["early_leave_rate"] + SIM_CONFIG["long_session_rate"]:
            # 异常长时：没有报修，但时长明显偏离分布，供 Isolation Forest 学习
            duration = random.randint(2400, 2700)

    flow = random.uniform(4.0, 8.0)
    if fault_type in ("花洒堵塞", "水压不足"):
        flow = random.uniform(1.0, 2.5)
    water_usage = round(duration / 60.0 * flow * random.uniform(0.85, 1.15), 1)

    return {
        "water_temp": water_temp,
        "duration_seconds": duration,
        "water_usage": water_usage,
        "is_valid": "t" if is_valid else "f",
        "is_fault": "t" if is_fault else "f",
        "fault_type": fault_type,
    }


def build_arrivals(day_start: datetime, daily_arrivals: int):
    """按小时权重生成当天的到达时刻（非齐次泊松的简化做法）"""
    weights = SURVEY_CONFIG["hourly_weights"]
    weight_sum = sum(weights)
    events = []
    for hour, weight in enumerate(weights):
        if weight <= 0:
            continue
        lam = daily_arrivals * weight / weight_sum
        count = int(np.random.poisson(lam))
        for _ in range(count):
            events.append(day_start + timedelta(hours=hour, seconds=random.uniform(0, 3600)))
    events.sort()
    return events


def simulate_day(day_start: datetime, events):
    """事件驱动：15 个隔间 + FIFO 队列，返回当天的记录与离场人数"""
    stalls = [(day_start, i + 1) for i in range(SIM_CONFIG["stall_count"])]
    heapq.heapify(stalls)
    waiting = deque()          # (到达时刻, 到达时排队人数, 到达时空闲隔间数)
    records = []
    balked = 0

    def start_session(arrival, stall_no, start_time, queue_len, idle_cnt):
        session = make_session()
        end_time = start_time + timedelta(seconds=session["duration_seconds"])
        records.append({
            "stall_id": f"F{stall_no:02d}",
            "user_id": f"sim_{random.randint(1, 400):05d}",
            "gender": "F",
            "start_time": start_time.strftime("%Y-%m-%d %H:%M:%S"),
            "end_time": end_time.strftime("%Y-%m-%d %H:%M:%S"),
            "duration_seconds": session["duration_seconds"],
            "water_usage": session["water_usage"],
            "hour_of_day": arrival.hour,
            "day_of_week": arrival.weekday(),
            "is_weekend": "t" if arrival.weekday() >= 5 else "f",
            "queue_length_at_start": queue_len,
            "idle_stalls_at_start": idle_cnt,
            "wait_seconds": max(0, int((start_time - arrival).total_seconds())),
            "water_temp": session["water_temp"],
            "is_valid": session["is_valid"],
            "is_fault": session["is_fault"],
            "fault_type": session["fault_type"],
        })
        heapq.heappush(stalls, (end_time, stall_no))

    for arrival in events:
        # 先让已经等到的队首进入刚空出来的隔间
        while waiting and stalls[0][0] <= arrival:
            free_at, stall_no = heapq.heappop(stalls)
            queued = waiting.popleft()
            start_session(queued[0], stall_no, free_at, queued[1], queued[2])

        idle_cnt = sum(1 for free_at, _ in stalls if free_at <= arrival)
        if idle_cnt > 0:
            free_at, stall_no = heapq.heappop(stalls)
            start_session(arrival, stall_no, arrival, len(waiting), idle_cnt)
        elif len(waiting) >= SIM_CONFIG["max_queue"]:
            balked += 1          # 队太长，直接离场，不产生记录
        else:
            waiting.append((arrival, len(waiting), 0))

    # 当天收尾，把还在队列里的人依次安排掉
    while waiting:
        free_at, stall_no = heapq.heappop(stalls)
        queued = waiting.popleft()
        start_session(queued[0], stall_no, free_at, queued[1], queued[2])

    return records, balked


def generate_history_data(filename="shower_logs.csv", days=7):
    """生成过去 N 天的历史洗浴流水"""
    records = []
    balked_total = 0
    base_date = (datetime.now() - timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)

    print(f"开始生成过去 {days} 天的历史数据（{SIM_CONFIG['stall_count']} 个隔间，每天约 {SIM_CONFIG['daily_arrivals']} 人）...")

    for day in range(days):
        day_start = base_date + timedelta(days=day)
        events = build_arrivals(day_start, SIM_CONFIG["daily_arrivals"])
        day_records, balked = simulate_day(day_start, events)
        records.extend(day_records)
        balked_total += balked

    # 按开始时间排序，重新编 id
    records.sort(key=lambda r: r["start_time"])
    for i, row in enumerate(records, start=1):
        row["id"] = i

    fieldnames = [
        "id", "stall_id", "user_id", "gender", "start_time", "end_time",
        "duration_seconds", "water_usage", "hour_of_day", "day_of_week",
        "is_weekend", "queue_length_at_start", "idle_stalls_at_start",
        "wait_seconds", "water_temp", "is_valid", "is_fault", "fault_type",
    ]
    with open(filename, mode="w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(records)

    waits = [r["wait_seconds"] for r in records]
    waited = sum(1 for w in waits if w > 0)
    faults = sum(1 for r in records if r["is_fault"] == "t")
    invalid = sum(1 for r in records if r["is_valid"] == "f")
    print(f"数据生成完毕：{len(records)} 条记录，已保存至 {filename}")
    print(f"  排队过的人数：{waited} ({waited / len(records):.1%})，最长等待 {max(waits) if waits else 0} 秒，"
          f"平均等待 {sum(waits) / len(waits):.0f} 秒")
    print(f"  队满离场：{balked_total} 人；故障样本 {faults} ({faults / len(records):.1%})；"
          f"无效样本 {invalid} ({invalid / len(records):.1%})")


if __name__ == "__main__":
    generate_history_data()
