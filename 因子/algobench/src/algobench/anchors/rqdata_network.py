"""米筐下载的时段规则与 socket 限速，按 AGENT.md「网络与安全」执行。

交易日 08:50–09:35 不下载；09:35–15:00 限速 5 Mbit/s；收盘后和非交易日不限速。
5 Mbit/s 是 wenjie 和 wangly 的合计上限。同时运行多个下载进程时，由调用方按进程数分摊 rate。
"""
from __future__ import annotations

from datetime import datetime, time as clock_time
import socket
import time
from typing import Callable
from zoneinfo import ZoneInfo

from .rqdata_fetch import _load_rqdata_client

SESSION_RATE_BYTES_PER_SECOND = 625_000  # 5 Mbit/s
# 限住内核接收缓冲，避免整段响应先以线速进入缓冲、绕过限速；256 KiB 在 200 ms 往返下仍可达约 1.3 MB/s。
RECEIVE_BUFFER_BYTES = 256 * 1024
_PROTECTED = (clock_time(8, 50), clock_time(9, 35))
_SESSION = (clock_time(9, 35), clock_time(15))


class DownloadWindowClosed(RuntimeError):
    """交易日早盘保护窗口内不下载。"""


def _beijing(moment: datetime):
    local = moment.astimezone(ZoneInfo("Asia/Shanghai"))
    return local, local.time().replace(tzinfo=None)


def assert_download_window(moment: datetime, *, is_trading_day: Callable) -> None:
    local, clock = _beijing(moment)
    if is_trading_day(local.date()) and _PROTECTED[0] <= clock < _PROTECTED[1]:
        raise DownloadWindowClosed("download protected window: " + local.isoformat())


def session_rate_applies(moment: datetime, *, is_trading_day: Callable) -> bool:
    local, clock = _beijing(moment)
    return bool(is_trading_day(local.date())) and _SESSION[0] <= clock < _SESSION[1]


class SocketBudget:
    """单进程共享的收发节流。

    按实际收发字节推迟下一次收发，平均速率不超过 rate；空闲时不积攒额度。
    throttle() 为假时不等待，也不记欠账。
    """
    def __init__(self, *, rate=SESSION_RATE_BYTES_PER_SECOND, window=lambda: None, throttle=lambda: True,
                 clock=time.monotonic, sleep=time.sleep):
        if rate <= 0:
            raise ValueError("socket rate must be positive")
        self.rate, self.window, self.throttle, self.clock, self.sleep = rate, window, throttle, clock, sleep
        self.bytes = dict(recv=0, send=0)
        self.throttled_bytes = dict(recv=0, send=0)
        self.calls = dict(recv=0, send=0)
        self.wait_seconds = 0.
        self.started = clock()
        self.ready = dict(recv=self.started, send=self.started)
        self.receive_buffers = []

    def reserve(self, direction):
        self.window()
        wait = self.ready[direction] - self.clock()
        if wait > 0 and self.throttle():
            self.sleep(wait)
            self.wait_seconds += wait
            self.window()

    def record(self, direction, size):
        self.bytes[direction] += size
        self.calls[direction] += 1
        if size > 0 and self.throttle():
            self.throttled_bytes[direction] += size
            self.ready[direction] = max(self.ready[direction], self.clock()) + size / self.rate

    def snapshot(self):
        return dict(rate_limit_Bps=self.rate,
                    received_payload_bytes=self.bytes["recv"], sent_payload_bytes=self.bytes["send"],
                    throttled_received_bytes=self.throttled_bytes["recv"],
                    throttled_sent_bytes=self.throttled_bytes["send"],
                    receive_calls=self.calls["recv"], send_calls=self.calls["send"],
                    pacing_wait_seconds=self.wait_seconds, elapsed_seconds=self.clock()-self.started,
                    requested_receive_buffer_bytes=RECEIVE_BUFFER_BYTES,
                    actual_receive_buffer_bytes=sorted(set(self.receive_buffers)))


class PacedSocket:
    def __init__(self, sock, budget):
        self.sock, self.budget = sock, budget
        self._io_refs, self._closed = 0, False
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, RECEIVE_BUFFER_BYTES)
        budget.receive_buffers.append(sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF))

    def __getattr__(self, name):
        return getattr(self.sock, name)

    def recv(self, size, flags=0):
        self.budget.reserve("recv")
        data = self.sock.recv(size, flags)
        self.budget.record("recv", len(data))
        return data

    def recv_into(self, buffer, nbytes=0, flags=0):
        self.budget.reserve("recv")
        count = self.sock.recv_into(buffer, nbytes, flags)
        self.budget.record("recv", count)
        return count

    def send(self, data, flags=0):
        self.budget.reserve("send")
        count = self.sock.send(data, flags)
        self.budget.record("send", count)
        return count

    def sendall(self, data, flags=0):
        data = memoryview(data)
        while data:
            sent = self.send(data, flags)
            if sent == 0:
                raise ConnectionError("socket closed while sending")
            data = data[sent:]

    def makefile(self, *args, **kwargs):
        return socket.socket.makefile(self, *args, **kwargs)

    def close(self):
        self._closed = True
        if self._io_refs == 0:
            self.sock.close()

    def _decref_socketios(self):
        if self._io_refs > 0:
            self._io_refs -= 1
        if self._closed:
            self.close()


def load_paced_client(budget):
    """初始化 rqdatac，并让它之后建立的连接都经过 budget。"""
    import rqdatac.client as module
    from rqdatac.connection import Connection
    original = module._set_sock_factory
    def configure(proxy):
        original(proxy)
        factory = Connection.sock_factory
        def paced(*args, **kwargs):
            budget.window()
            return PacedSocket(factory(*args, **kwargs), budget)
        Connection.set_sock_factory(paced)
    module._set_sock_factory = configure
    try:
        return _load_rqdata_client()
    finally:
        module._set_sock_factory = original
