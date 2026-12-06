
import json, os, sys, time
mode = os.environ.get("FAKE_MODE", "ok")
sleep_s = float(os.environ.get("FAKE_SLEEP", "30"))
out = sys.stdout
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        req = json.loads(line)
    except ValueError:
        continue
    rid = req.get("request_id")
    action = req.get("action")
    if action == "health":
        resp = {"request_id": rid, "status": "ok", "result": {"model_loaded": True}}
    elif action == "shutdown":
        resp = {"request_id": rid, "status": "ok", "result": {}}
        out.write(json.dumps(resp) + "\n"); out.flush(); break
    elif mode == "proto":
        resp = {"request_id": rid, "status": "error",
                "error": {"type": "ERR_PROTOCOL", "message": "injected protocol anomaly"}}
    elif mode == "nan":
        resp = {"request_id": rid, "status": "ok",
                "result": {"wait_min": float("nan"), "layer": "ml",
                           "model_sha256": "injected", "output_cap_min": 60.0}}
    elif mode == "timeout":
        time.sleep(sleep_s)
        resp = {"request_id": rid, "status": "ok",
                "result": {"wait_min": 5.0, "layer": "ml",
                           "model_sha256": "injected", "output_cap_min": 60.0}}
    else:
        resp = {"request_id": rid, "status": "ok",
                "result": {"wait_min": 5.0, "layer": "ml",
                           "model_sha256": "injected", "output_cap_min": 60.0}}
    out.write(json.dumps(resp) + "\n"); out.flush()
