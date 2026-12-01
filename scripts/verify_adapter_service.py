#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Phase 1/1.5/1.8 可重复运行测试：algo_service 适配层（唯一运行期适配入口）。

覆盖：
  · 模型完整性校验（SHA-256，只读、不反序列化；指向 algorithms/v1.2.0/models）
  · 反序列化前完整性门禁（篡改模型应被拒绝加载）
  · 两个模型独立加载 / 独立失败
  · 单位转换、输入校验（AlgoInputError）
  · ALGO_ENABLED 默认关闭行为（原 MVP 规则，prediction_layer=mvp_rule）
  · allow_model=True 时经独立推理子进程推理与选层（需 .venv-algo）
  · 异常检测 / 跨区域推荐在 Phase 1.8 未启用（规则层 / skipped 语义）
  · 显式重试 reload_models()

运行（必须使用独立算法环境，因 allow_model=True 会拉起 .venv-algo 子进程）：
    .venv-algo/bin/python scripts/verify_adapter_service.py

退出码：0 = 全部通过；1 = 存在失败项。
只读：不写 Redis、不改算法源码、不改主 .venv。
注意：本脚本会在系统临时目录内创建一份“被篡改的模型副本”用于验证门禁，
      不会修改仓库内的真实模型文件。
"""

import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import algo_service as S  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print("  %-5s %s%s" % ("PASS" if cond else "FAIL", name,
                           ("  [%s]" % detail) if detail else ""))
    if not cond:
        FAILS.append(name)


def section(title):
    print("\n=== %s ===" % title)


def test_integrity():
    section("1. 模型完整性校验（SHA-256，只读）")
    integ = S.verify_model_integrity()
    print(json.dumps(integ, ensure_ascii=False, indent=2))
    for name in ("wait_time_model.pkl", "anomaly_model.pkl"):
        check("%s 存在" % name, integ[name]["exists"])
        check("%s SHA-256 与来源记录一致" % name, integ[name]["match"],
              str(integ[name]["sha256"]))


def test_integrity_gate():
    """验证：完整性校验先于反序列化；被篡改的模型不得被加载。"""
    section("2. 反序列化前完整性门禁（篡改副本）")
    tmpdir = tempfile.mkdtemp(prefix="algo_gate_")
    tampered = os.path.join(tmpdir, "wait_time_model.pkl")
    with open(S.WAIT_MODEL_PATH, "rb") as f:
        blob = bytearray(f.read())
    blob[len(blob) // 2] ^= 0xFF  # 翻转 1 字节 -> SHA-256 必然不一致
    with open(tampered, "wb") as f:
        f.write(bytes(blob))

    orig_path = S.WAIT_MODEL_PATH
    try:
        S.WAIT_MODEL_PATH = tampered
        loaded = S.reload_models()
        st = S.get_status()
        w = st["per_model"]["wait"]
        check("篡改模型未被加载", w["loaded"] is False, str(w["error"]))
        check("失败原因含“完整性校验失败”",
              bool(w["error"]) and "完整性校验失败" in w["error"])
        print("  （此时 anomaly 仍应正常加载）anomaly.loaded =",
              st["per_model"]["anomaly"]["loaded"])
    finally:
        S.WAIT_MODEL_PATH = orig_path
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_loading_and_status():
    section("3. 重新加载（恢复）与状态")
    ok = S.reload_models()
    st = S.get_status()
    print(json.dumps(st, ensure_ascii=False, indent=2))
    check("reload_models() 恢复成功", ok is True)
    check("wait 模型已加载", st["per_model"]["wait"]["loaded"] is True)
    check("anomaly 模型已加载", st["per_model"]["anomaly"]["loaded"] is True)
    check("load_attempts >= 2（经历多次尝试）", st["load_attempts"] >= 2,
          str(st["load_attempts"]))
    check("ALGO_ENABLED 默认关闭", S.ALGO_ENABLED is False,
          "env=%r" % os.getenv("ALGO_ENABLED"))


def test_units_and_validation():
    section("4. 单位转换与输入校验")
    check("seconds_to_minutes(1130) == 18.8333", S.seconds_to_minutes(1130) == 18.8333,
          str(S.seconds_to_minutes(1130)))
    for bad, desc in (
        (dict(queue_len=-1, hour=21, free_stalls=1), "queue_len=-1"),
        (dict(queue_len=1, hour=25, free_stalls=1), "hour=25"),
        (dict(queue_len=1, hour=21, free_stalls=1, avg_duration_min=0), "avg_duration=0"),
        (dict(queue_len="x", hour=21, free_stalls=1), "queue_len 非数值"),
    ):
        raised = False
        try:
            S.predict_wait(**bad)
        except S.AlgoInputError:
            raised = True
        check("输入校验拒绝 %s" % desc, raised)


def test_disabled_behavior():
    section("5. ALGO_ENABLED=false 的降级行为（默认）")
    r = S.predict_wait(queue_len=10, hour=21, avg_duration_min=S.DEFAULT_AVG_DURATION_MIN,
                       free_stalls=0, allow_model=False)
    print("  ", json.dumps({k: r[k] for k in
                            ("wait_minutes", "source", "layer", "degraded", "error")},
                           ensure_ascii=False))
    check("source == rule_fallback(disabled)", r["source"] == "rule_fallback(disabled)")
    check("layer == rule", r["layer"] == "rule")
    check("未降级标记 degraded=False", r["degraded"] is False)
    # 规则：精确镜像 main.py /predict —— free=0 -> round((10*1130)/60, 1) = 188.3
    check("规则值 = main.py /predict = 188.3", abs(r["wait_minutes"] - 188.3) < 1e-9,
          str(r["wait_minutes"]))


def test_model_path():
    section("6. allow_model=True 的模型推理")
    r = S.predict_wait(queue_len=10, hour=21, avg_duration_min=S.DEFAULT_AVG_DURATION_MIN,
                       free_stalls=0, temperature=None, allow_model=True)
    print("  ", json.dumps({k: r[k] for k in
                            ("wait_minutes", "source", "layer", "degraded", "error")},
                           ensure_ascii=False))
    check("source == model", r["source"] == "model")
    check("选层为 ml（mae_ml<=mae_stat）", r["layer"] == "ml", str(r["layer"]))
    check("返回模型 SHA-256", bool(r.get("model_sha256")))


def test_anomaly_adapter():
    section("7. 异常检测适配（Phase 1.8 未启用模型：仅时长规则 + 降级标记）")
    r1 = S.detect_anomaly(duration_min=20, water_usage_l=None, hour=21, allow_model=True)
    r2 = S.detect_anomaly(duration_min=75, water_usage_l=None, hour=21, allow_model=True)
    print("  ", json.dumps(r1, ensure_ascii=False))
    print("  ", json.dumps(r2, ensure_ascii=False))
    check("始终 degraded=True（模型未启用）", r1["degraded"] is True)
    check("来源为 rule_only(phase1_8_not_enabled)",
          r1["source"] == "rule_only(phase1_8_not_enabled)", str(r1["source"]))
    check("缺用水量 -> missing_features=['water_usage_l']",
          r1["missing_features"] == ["water_usage_l"])
    check("20min 判为正常（规则层）", r1["is_anomaly"] is False)
    check("75min 判为异常（规则层）", r2["is_anomaly"] is True)

    r3 = S.detect_anomaly(duration_min=20, water_usage_l=80.0, hour=21, allow_model=True)
    print("  ", json.dumps(r3, ensure_ascii=False))
    check("提供用水量仍不启用模型（Phase 1.8 语义）",
          r3["source"] == "rule_only(phase1_8_not_enabled)" and r3["degraded"] is True)
    check("提供用水量 -> missing_features 为空", r3["missing_features"] == [])


def test_recommend_adapter():
    section("8. 推荐适配（Phase 1.8 未启用：一律 skipped）")
    out = S.recommend_area("A", 20, {"A": 20, "B": 5},
                           {"A": {"walk_min": 0, "stalls": 15},
                            "B": {"walk_min": 3, "stalls": 10}},
                           allow_model=False)
    print("  ", json.dumps(out, ensure_ascii=False))
    check("未启用 -> skipped=True", out.get("skipped") is True)
    check("来源为 not_enabled", out.get("source") == "not_enabled", str(out.get("source")))

    out2 = S.recommend_area("A", 40, {"A": 40, "B": 5},
                            {"A": {"walk_min": 0, "stalls": 15},
                             "B": {"walk_min": 3, "stalls": 10}},
                            allow_model=True)
    print("  ", json.dumps(out2, ensure_ascii=False))
    check("即使 allow_model=True 仍未启用 -> skipped=True", out2.get("skipped") is True)


def main():
    print("ROOT =", ROOT)
    test_integrity()
    test_integrity_gate()
    test_loading_and_status()
    test_units_and_validation()
    test_disabled_behavior()
    test_model_path()
    test_anomaly_adapter()
    test_recommend_adapter()
    section("汇总")
    if FAILS:
        print("  结果：FAIL（%d 项）" % len(FAILS))
        for f in FAILS:
            print("   -", f)
        return 1
    print("  结果：PASS（全部通过）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
