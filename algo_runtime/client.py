# -*- coding: utf-8 -*-
"""
独立推理进程客户端（Phase 1.8F）。

以 .venv-algo 的 Python 解释器启动常驻推理子进程（inference_worker），并通过
UTF-8 逐行 JSON-over-stdio 与之通信。

职责：
  · 生命周期：延迟启动 / 显式启动、启动超时、模型完整性检查（子进程内做）、
    模型一次性加载、健康检查、重复请求复用、推理超时、子进程退出检测、
    有限次重启 + 指数退避、正常关闭、异常退出资源回收；
  · 迟到响应处理：读取线程按 request_id 配对，超时/迟到响应按 ID 丢弃，
    绝不污染后续请求；
  · 并发：写侧串行（写锁）+ 有界在途请求信号量；明确「排队等待」与
    「请求等待」两级超时语义；
  · 安全：最小化环境变量（不传任何密钥 / JWT / 用户身份 / Redis 凭据），
    显式工作目录，不开放任何网络监听端口。

本模块仅依赖标准库，主 .venv 可直接使用（不引入 LightGBM/sklearn/joblib）。
"""

from __future__ import annotations

import atexit
import logging
import os
import subprocess
import threading
import time
from collections import OrderedDict, deque
from typing import Any, Dict, List, Optional

try:  # 作为包导入：algo_runtime.client
    from .protocol import (
        PROTOCOL_VERSION, ACTION_HEALTH, ACTION_MODEL_INFO, ACTION_PREDICT_WAIT,
        ACTION_SHUTDOWN, STATUS_OK, ERR_INVALID_INPUT, ERR_NOT_LOADED,
        ERR_INFER_FAILED, ERR_PROTOCOL, MAX_LINE_BYTES, encode_message,
        make_request,
    )
except ImportError:  # 直接以脚本/顶层模块方式运行
    from protocol import (  # type: ignore
        PROTOCOL_VERSION, ACTION_HEALTH, ACTION_MODEL_INFO, ACTION_PREDICT_WAIT,
        ACTION_SHUTDOWN, STATUS_OK, ERR_INVALID_INPUT, ERR_NOT_LOADED,
        ERR_INFER_FAILED, ERR_PROTOCOL, MAX_LINE_BYTES, encode_message,
        make_request,
    )

logger = logging.getLogger("algo_runtime.client")

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_HERE)

DEFAULT_WORKER_PATH = os.path.join(_HERE, "inference_worker.py")
DEFAULT_ALGO_DIR = os.path.join(_REPO_ROOT, "algorithms", "v1.2.0")
DEFAULT_PYTHON = os.path.join(_REPO_ROOT, ".venv-algo", "bin", "python")

# 仅透传运行推理所必需的环境变量；其余（含任何密钥/凭据）一律不传给子进程。
_ENV_ALLOWLIST = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR")


# ============================================================
# 异常语义（区分：输入非法 / 运行故障 / 超时 / 不可用）
# ============================================================
class AlgoRuntimeError(Exception):
    """客户端运行期错误基类。"""

    ipc_latency_ms: Optional[float] = None


class AlgoUnavailableError(AlgoRuntimeError):
    """子进程不可用：解释器/脚本缺失、启动失败、运行中退出、重启超限。"""


class AlgoTimeoutError(AlgoRuntimeError):
    """超时：启动超时 / 排队等待超时 / 推理响应超时。"""


class AlgoInferenceError(AlgoRuntimeError):
    """推理失败或协议错误（模型运行故障，属可降级语义）。"""


class AlgoInvalidInputError(AlgoRuntimeError):
    """输入非法（调用方错误，不可伪装为正常预测，不可降级掩盖）。"""


# ============================================================
# 客户端
# ============================================================
def _minimal_env() -> Dict[str, str]:
    env: Dict[str, str] = {}
    for k in _ENV_ALLOWLIST:
        v = os.environ.get(k)
        if v:
            env[k] = v
    env.setdefault("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _write_all(stream, data: bytes) -> None:
    """向（可能为 raw FileIO 的）管道写完全部字节，处理部分写。"""
    view = memoryview(data)
    while view:
        n = stream.write(view)
        if not n:  # None / 0 -> 视为异常
            raise OSError("write 返回 0 字节")
        view = view[n:]


class AlgoInferenceClient:
    """常驻推理子进程客户端（线程安全）。

    超时语义（分两级，避免混淆）：
      · queue_timeout_s —— 获取在途并发名额（信号量）的最长等待时间；
      · request_timeout_s —— 名额到手后，等待该请求响应（含子进程排队）的最长时间；
      · startup_timeout_s —— 启动 + 健康自检（含模型加载）的最长时间。
    """

    def __init__(
        self,
        algo_dir: str = DEFAULT_ALGO_DIR,
        python_executable: Optional[str] = None,
        source_path: Optional[str] = None,
        worker_path: str = DEFAULT_WORKER_PATH,
        cwd: Optional[str] = None,
        startup_timeout_s: float = 30.0,
        request_timeout_s: float = 5.0,
        queue_timeout_s: float = 5.0,
        max_inflight: int = 4,
        max_restarts: int = 3,
        backoff_base_s: float = 0.5,
        backoff_max_s: float = 8.0,
        require_integrity: bool = True,
        stderr_tail: int = 200,
        register_atexit: bool = True,
    ) -> None:
        self.algo_dir = os.path.abspath(algo_dir)
        self.python = python_executable or os.getenv("ALGO_PYTHON") or DEFAULT_PYTHON
        self.source_path = source_path or os.path.join(self.algo_dir, "SOURCE.json")
        self.worker_path = os.path.abspath(worker_path)
        self.cwd = cwd or self.algo_dir

        self.startup_timeout_s = float(startup_timeout_s)
        self.request_timeout_s = float(request_timeout_s)
        self.queue_timeout_s = float(queue_timeout_s)
        self.max_inflight = int(max_inflight)
        self.max_restarts = int(max_restarts)
        self.backoff_base_s = float(backoff_base_s)
        self.backoff_max_s = float(backoff_max_s)
        self.require_integrity = bool(require_integrity)

        self._proc: Optional[subprocess.Popen] = None
        self._reader: Optional[threading.Thread] = None
        self._stderr_reader: Optional[threading.Thread] = None

        self._cond = threading.Condition()
        self._responses: "OrderedDict[str, dict]" = OrderedDict()
        self._protocol_errors = 0
        self._dead = False
        self._ready = False
        self._closed = False

        self._write_lock = threading.Lock()
        self._start_lock = threading.Lock()
        self._id_lock = threading.Lock()
        self._inflight = threading.BoundedSemaphore(self.max_inflight)
        self._id_seq = 0

        self._stderr_lines: "deque[str]" = deque(maxlen=int(stderr_tail))

        # 统计
        self.launch_count = 0           # 本客户端累计启动次数（含首次）
        self.restart_count = 0          # 重启次数（不含首次启动）
        self.total_restarts = 0
        self.total_requests = 0
        self.total_timeouts = 0
        self.last_error: Optional[str] = None

        if register_atexit:
            atexit.register(self.close)

    # ---------------- 内部工具 ----------------
    def _next_id(self) -> str:
        with self._id_lock:
            self._id_seq += 1
            return "req-%06d" % self._id_seq

    def is_alive(self) -> bool:
        proc = self._proc
        return proc is not None and proc.poll() is None and not self._dead

    @property
    def pid(self) -> Optional[int]:
        return self._proc.pid if self._proc is not None else None

    def stderr_tail(self, n: int = 20) -> List[str]:
        return list(self._stderr_lines)[-n:]

    # ---------------- 子进程管理 ----------------
    def _spawn(self) -> None:
        if not os.path.exists(self.python):
            raise AlgoUnavailableError(
                f"算法解释器不存在：{self.python}（.venv-algo 未就绪？）")
        if not os.path.exists(self.worker_path):
            raise AlgoUnavailableError(f"worker 脚本不存在：{self.worker_path}")

        cmd = [self.python, "-u", self.worker_path,
               "--algo-dir", self.algo_dir, "--source", self.source_path]
        if not self.require_integrity:
            cmd.append("--no-integrity")

        try:
            proc = subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, cwd=self.cwd, env=_minimal_env(), bufsize=0)
        except OSError as e:
            raise AlgoUnavailableError(
                f"子进程启动失败：{type(e).__name__}: {e}") from e

        with self._cond:
            self._responses.clear()
            self._dead = False
            self._ready = False
        self._proc = proc
        self.launch_count += 1

        self._reader = threading.Thread(
            target=self._reader_loop, args=(proc,), daemon=True, name="algo-stdout")
        self._stderr_reader = threading.Thread(
            target=self._stderr_loop, args=(proc,), daemon=True, name="algo-stderr")
        self._reader.start()
        self._stderr_reader.start()
        logger.info("已启动推理子进程 pid=%s（第 %d 次）", proc.pid, self.launch_count)

    def _reader_loop(self, proc: subprocess.Popen) -> None:
        """持续读取 stdout，按 request_id 配对响应；EOF 时标记子进程退出。"""
        try:
            for raw in iter(proc.stdout.readline, b""):
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    obj = __import__("json").loads(line)
                except ValueError:
                    self._protocol_errors += 1
                    logger.warning("忽略非协议 stdout 行：%r", line[:80])
                    continue
                rid = obj.get("request_id") if isinstance(obj, dict) else None
                if not isinstance(rid, str) or not rid:
                    self._protocol_errors += 1
                    logger.warning("忽略缺少 request_id 的响应行：%r", line[:80])
                    continue
                with self._cond:
                    self._responses[rid] = obj
                    while len(self._responses) > 256:  # 防止迟到响应堆积
                        self._responses.popitem(last=False)
                    self._cond.notify_all()
        except (OSError, ValueError):
            pass
        finally:
            with self._cond:
                if self._proc is proc:      # 仅当仍是当前子进程时判定退出
                    self._dead = True
                self._cond.notify_all()
            logger.info("推理子进程 stdout 关闭（pid=%s）", proc.pid)

    def _stderr_loop(self, proc: subprocess.Popen) -> None:
        """持续消费 stderr，避免管道写满导致子进程阻塞；保留尾部用于诊断。"""
        try:
            for raw in iter(proc.stderr.readline, b""):
                self._stderr_lines.append(raw.decode("utf-8", "replace").rstrip("\n"))
        except (OSError, ValueError):
            pass

    def _cleanup_process(self) -> None:
        proc = self._proc
        self._proc = None
        self._ready = False
        with self._cond:
            self._dead = True
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        try:
                            proc.wait(timeout=2.0)
                        except subprocess.TimeoutExpired:
                            pass
            finally:
                for s in (proc.stdin, proc.stdout, proc.stderr):
                    try:
                        if s is not None:
                            s.close()
                    except OSError:
                        pass
        me = threading.current_thread()
        for t in (self._reader, self._stderr_reader):
            if t is not None and t is not me and t.is_alive():
                t.join(timeout=1.0)
        self._reader = None
        self._stderr_reader = None

    def _write_line(self, line: str) -> None:
        data = line.encode("utf-8")
        if len(data) > MAX_LINE_BYTES:
            raise AlgoInferenceError(f"请求超过单行上限 {MAX_LINE_BYTES} 字节")
        with self._write_lock:
            proc = self._proc
            if proc is None or proc.poll() is not None:
                raise AlgoUnavailableError("推理子进程不可用（未启动或已退出）")
            try:
                _write_all(proc.stdin, data)
                proc.stdin.flush()
            except (BrokenPipeError, OSError) as e:
                raise AlgoUnavailableError(
                    f"写入子进程失败：{type(e).__name__}: {e}") from e

    def _await(self, rid: str, timeout: float) -> dict:
        """等待指定 request_id 的响应；超时抛 AlgoTimeoutError（迟到响应将被丢弃）。"""
        deadline = time.monotonic() + timeout
        with self._cond:
            while rid not in self._responses:
                if self._dead:
                    raise AlgoUnavailableError("推理子进程已退出")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AlgoTimeoutError(
                        f"推理响应超时（{timeout}s），request_id={rid}")
                self._cond.wait(min(remaining, 0.2))
            return self._responses.pop(rid)

    def _handle_response(self, resp: dict, ipc_ms: float) -> Any:
        status = resp.get("status")
        if status == STATUS_OK:
            result = resp.get("result")
            if isinstance(result, dict):
                result.setdefault("ipc_latency_ms", ipc_ms)
            return result
        err = resp.get("error") or {}
        etype = err.get("type")
        msg = err.get("message", "未知错误")
        if etype == ERR_INVALID_INPUT:
            exc: AlgoRuntimeError = AlgoInvalidInputError(msg)
        elif etype == ERR_NOT_LOADED:
            exc = AlgoUnavailableError(f"模型未加载：{msg}")
        elif etype == ERR_INFER_FAILED:
            exc = AlgoInferenceError(f"推理失败：{msg}")
        else:
            exc = AlgoInferenceError(f"协议错误（{etype}）：{msg}")
        exc.ipc_latency_ms = ipc_ms
        raise exc

    # ---------------- 生命周期 ----------------
    def ensure_started(self, timeout: Optional[float] = None) -> bool:
        """确保子进程已启动、模型已加载；必要时按退避策略重启。"""
        timeout = self.startup_timeout_s if timeout is None else float(timeout)
        with self._start_lock:
            if self._closed:
                raise AlgoUnavailableError("客户端已关闭")
            if self.is_alive() and self._ready:
                return True

            if self.launch_count > 0:  # 重启路径（含首次启动失败后的重试）
                if self.restart_count >= self.max_restarts:
                    raise AlgoUnavailableError(
                        f"推理子进程重启次数超限（max_restarts={self.max_restarts}）")
                backoff = min(self.backoff_base_s * (2 ** self.restart_count),
                              self.backoff_max_s)
                self.restart_count += 1
                self.total_restarts += 1
                if backoff > 0:
                    logger.warning("子进程将重启（第 %d 次），退避 %.2fs",
                                   self.restart_count, backoff)
                    time.sleep(backoff)

            self._cleanup_process()
            self._spawn()

            rid = self._next_id()
            self._write_line(encode_message(make_request(rid, ACTION_HEALTH)) + "\n")
            resp = self._await(rid, timeout)
            if resp.get("status") != STATUS_OK:
                err = resp.get("error") or {}
                raise AlgoUnavailableError(
                    f"子进程启动自检失败：{err.get('message', resp.get('status'))}")
            result = resp.get("result") or {}
            if not result.get("model_loaded", False):
                raise AlgoUnavailableError("子进程健康检查显示模型未加载")
            self._ready = True
            logger.info("推理子进程就绪 pid=%s", self.pid)
            return True

    def request(self, action: str, payload: Optional[dict] = None,
                timeout: Optional[float] = None) -> Any:
        """发送一个请求并等待响应（含在途并发限流）。"""
        if self._closed:
            raise AlgoUnavailableError("客户端已关闭")
        timeout = self.request_timeout_s if timeout is None else float(timeout)

        if not self._inflight.acquire(timeout=self.queue_timeout_s):
            raise AlgoTimeoutError(
                f"并发请求排队超时（max_inflight={self.max_inflight}）")
        try:
            if action != ACTION_SHUTDOWN:
                self.ensure_started()
            rid = self._next_id()
            try:
                line = encode_message(make_request(rid, action, payload)) + "\n"
            except ValueError as e:  # 非有限数值等不允许进入协议
                raise AlgoInvalidInputError(f"请求包含非法数值：{e}") from e
            self._write_line(line)
            t0 = time.monotonic()
            try:
                resp = self._await(rid, timeout)
            except AlgoTimeoutError:
                self.total_timeouts += 1
                raise
            ipc_ms = round((time.monotonic() - t0) * 1000.0, 4)
            self.total_requests += 1
            return self._handle_response(resp, ipc_ms)
        finally:
            self._inflight.release()

    # ---------------- 便捷调用 ----------------
    def health(self, timeout: Optional[float] = None) -> dict:
        return self.request(ACTION_HEALTH, {}, timeout)

    def model_info(self, timeout: Optional[float] = None) -> dict:
        return self.request(ACTION_MODEL_INFO, {}, timeout)

    def predict_wait(self, queue_len, hour, free_stalls=None,
                     gender: str = "F", is_weekend: bool = False,
                     timeout: Optional[float] = None) -> dict:
        payload: Dict[str, Any] = {
            "queue_len": queue_len, "hour": hour,
            "gender": gender, "is_weekend": int(bool(is_weekend)),
        }
        if free_stalls is not None:
            payload["free_stalls"] = free_stalls
        return self.request(ACTION_PREDICT_WAIT, payload, timeout)

    # ---------------- 关闭与统计 ----------------
    def close(self, timeout: float = 2.0) -> None:
        """正常关闭：先 shutdown，再强制回收；幂等。"""
        with self._start_lock:
            if self._closed:
                return
            self._closed = True
            proc = self._proc
            if proc is not None and proc.poll() is None and self._ready:
                try:
                    rid = self._next_id()
                    self._write_line(
                        encode_message(make_request(rid, ACTION_SHUTDOWN)) + "\n")
                    self._await(rid, timeout)
                except Exception as e:  # noqa: BLE001 - 关闭路径尽力而为
                    logger.info("优雅关闭未完成（%s），将强制终止", type(e).__name__)
            self._cleanup_process()
            logger.info("推理客户端已关闭")

    def reopen(self) -> None:
        """允许在 close() 后再次使用（重置关闭标记，不改变重启计数）。"""
        with self._start_lock:
            self._closed = False

    def stats(self) -> Dict[str, Any]:
        return {
            "python": self.python,
            "algo_dir": self.algo_dir,
            "alive": self.is_alive(),
            "pid": self.pid,
            "ready": self._ready,
            "closed": self._closed,
            "launch_count": self.launch_count,
            "restart_count": self.restart_count,
            "total_restarts": self.total_restarts,
            "total_requests": self.total_requests,
            "total_timeouts": self.total_timeouts,
            "protocol_errors": self._protocol_errors,
            "max_inflight": self.max_inflight,
            "request_timeout_s": self.request_timeout_s,
            "queue_timeout_s": self.queue_timeout_s,
            "last_error": self.last_error,
            "stderr_tail": self.stderr_tail(10),
            "protocol_version": PROTOCOL_VERSION,
        }

    def __enter__(self) -> "AlgoInferenceClient":
        self.ensure_started()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
