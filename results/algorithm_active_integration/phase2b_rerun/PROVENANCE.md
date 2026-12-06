# Phase 2B 回归重跑结果归档（Phase 4 §2 历史结果保护）

- 归档时间（UTC）：2026-12-06T11:57:52Z
- 归档原因：Phase 3 回归测试（scripts/verify_phase2b_regression.py）覆盖了两个 tracked 结果文件；
  为保护历史、同时保留本次重跑证据，先将本次结果复制到本目录，再将原文件恢复至 2fbd076 历史版本。
- 来源脚本：scripts/verify_phase2b_regression.py（Phase 2B 系统回归，80/80 PASS）
- 归档时工作区 HEAD：2fbd076c01e4ebe2eabaecf24d3e131561d9b884
- 恢复基准：2fbd076（feat(integration): integrate final frontend and backend delivery）
- 归档文件：
  - logs/shadow.jsonl                <- results/algorithm_final_integration/logs/shadow.jsonl（本次重跑产物）
  - phase2b_regression_summary.json  <- results/algorithm_final_integration/phase2b_regression_summary.json（本次重跑产物）
- 说明：本目录仅作证据留存，不代表新的业务结论；Phase 3 正式结论以 docs/algorithm_phase3_report.md 为准。
