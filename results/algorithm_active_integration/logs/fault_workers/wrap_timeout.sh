#!/bin/sh
FAKE_MODE=timeout FAKE_SLEEP=30 exec "/Users/vic/Campus-Bathroom-Smart-Service-Platform/.venv/bin/python" "/Users/vic/Campus-Bathroom-Smart-Service-Platform/results/algorithm_active_integration/logs/fault_workers/fake_worker.py" "$@"
