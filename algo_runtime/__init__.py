# -*- coding: utf-8 -*-
"""
算法独立推理运行期包（Phase 1.8F）。

仅包含标准库实现，可被主 .venv 与 .venv-algo 两侧导入：

  · protocol.py          — IPC 协议（UTF-8 逐行 JSON-over-stdio）共享常量与编解码
  · inference_worker.py  — 独立推理进程（在 .venv-algo 内运行，被 Popen 启动）
  · client.py            — 常驻子进程客户端（生命周期 / 并发 / 超时 / 重启退避）

本包不引入 LightGBM / scikit-learn / joblib 等 ML 依赖。
"""
