"""网页终端会话：SSH（伪终端里运行 ssh / sshpass）与串口控制台。

输出写入环形缓冲（按字节偏移编号），网页用 SSE 从某个偏移开始接收，断线重连不丢内容；
输入、窗口大小通过 HTTP 提交。会话在网页关闭后保留，直到用户断开或进程退出（之后 10 分钟清理）。
"""

from __future__ import annotations

import fcntl
import itertools
import logging
import os
import pty
import select
import shutil
import signal
import struct
import termios
import threading
import time
import warnings

from .base import InstrumentError

LOG = logging.getLogger("term")
BUF_MAX = 512 * 1024
MAX_SESSIONS = 6
_ids = itertools.count(1)


class TermSession:
    def __init__(self, kind: str, title: str):
        self.id = f"t{next(_ids)}"
        self.kind, self.title = kind, title
        self.fd = -1
        self.pid = 0
        self.buf = bytearray()
        self.base = 0                      # buf[0] 对应的绝对偏移
        self.cond = threading.Condition()
        self.alive = False
        self.exit_text = ""
        self.created = time.time()
        self.ended = None
        self._thread = None

    # -- 启动 -------------------------------------------------------------
    def start_pty(self, argv: list, env: dict):
        with warnings.catch_warnings():           # 子进程立即 exec，不受多线程 fork 的影响
            warnings.simplefilter("ignore", DeprecationWarning)
            pid, fd = pty.fork()
        if pid == 0:                                   # 子进程
            try:
                os.execvpe(argv[0], argv, env)
            except OSError as exc:
                os.write(2, f"无法启动 {argv[0]}：{exc}\r\n".encode())
            os._exit(127)
        self.pid, self.fd = pid, fd
        self._begin()

    def start_serial(self, path: str, baud: int):
        speed = getattr(termios, f"B{int(baud)}", None)
        if speed is None:
            raise InstrumentError(f"不支持的波特率 {baud}", "bad_request")
        try:
            fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except OSError as exc:
            raise InstrumentError(f"打开 {path} 失败：{exc.strerror}"
                                  + ("（当前用户需要加入 dialout 组）" if exc.errno == 13 else ""), "connect_failed") from exc
        try:
            a = termios.tcgetattr(fd)
            a[0] = 0                                              # iflag
            a[1] = 0                                              # oflag
            a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL   # cflag：8N1，无流控
            a[3] = 0                                              # lflag：原始模式
            a[4] = a[5] = speed
            a[6][termios.VMIN] = 0
            a[6][termios.VTIME] = 0
            termios.tcsetattr(fd, termios.TCSANOW, a)
            termios.tcflush(fd, termios.TCIOFLUSH)
        except termios.error as exc:
            os.close(fd)
            raise InstrumentError(f"配置串口失败：{exc}", "connect_failed") from exc
        self.fd = fd
        self._begin()

    def _begin(self):
        self.alive = True
        self._thread = threading.Thread(target=self._reader, name=f"term-{self.id}", daemon=True)
        self._thread.start()

    # -- 读写 -------------------------------------------------------------
    def _append(self, data: bytes):
        with self.cond:
            self.buf += data
            if len(self.buf) > BUF_MAX:
                cut = len(self.buf) - BUF_MAX
                del self.buf[:cut]
                self.base += cut
            self.cond.notify_all()

    def _reader(self):
        try:
            while self.alive:
                try:
                    r, _, _ = select.select([self.fd], [], [], 0.5)
                except (OSError, ValueError):
                    break
                if not r:
                    if self.pid and self._reap():
                        break
                    continue
                try:
                    data = os.read(self.fd, 65536)
                except BlockingIOError:
                    continue
                except OSError:                       # 伪终端另一端关闭（EIO）
                    break
                if not data:
                    if self.kind == "serial":
                        time.sleep(0.05)              # 串口偶尔返回空读
                        continue
                    break
                self._append(data)
        finally:
            self._finish()

    def _reap(self) -> bool:
        try:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
        except ChildProcessError:
            return True
        if pid == 0:
            return False
        code = os.waitstatus_to_exitcode(status)
        self.exit_text = f"进程已退出（{code}）"
        self.pid = 0
        return True

    def _finish(self):
        if self.pid:
            for _ in range(20):
                if self._reap():
                    break
                time.sleep(0.05)
        if not self.exit_text:
            self.exit_text = "连接已关闭"
        fd, self.fd = self.fd, -1
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        with self.cond:
            self.alive = False
            self.ended = time.time()
            self.cond.notify_all()

    def read_since(self, offset: int, timeout: float = 15.0):
        """→ (新偏移, 数据, 仍在运行)。offset 早于缓冲起点时从缓冲起点开始。"""
        with self.cond:
            end = self.base + len(self.buf)
            if offset >= end and self.alive:
                self.cond.wait(timeout)
                end = self.base + len(self.buf)
            start = max(offset, self.base)
            data = bytes(self.buf[start - self.base:]) if start < end else b""
            return end, data, self.alive

    def write(self, data: bytes):
        if not self.alive or self.fd < 0:
            raise InstrumentError("终端已断开", "offline")
        view = memoryview(data)
        deadline = time.monotonic() + 3
        while view:
            try:
                n = os.write(self.fd, view)
                view = view[n:]
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise InstrumentError("终端写入超时", "timeout") from None
                time.sleep(0.01)
            except OSError as exc:
                raise InstrumentError(f"写入失败：{exc}", "io_error") from exc

    def resize(self, cols: int, rows: int):
        if self.kind != "ssh" or self.fd < 0:
            return
        cols, rows = max(20, min(int(cols), 500)), max(5, min(int(rows), 200))
        try:
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        except OSError:
            pass

    def close(self):
        if self.pid:
            try:
                os.kill(self.pid, signal.SIGHUP)
            except ProcessLookupError:
                pass
        self.alive = False
        if self.kind == "serial" or not self.pid:
            self._finish()
        elif self._thread is not None:
            self._thread.join(2.0)
            if self.pid:
                try:
                    os.kill(self.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                self._finish()

    def info(self) -> dict:
        return {"id": self.id, "kind": self.kind, "title": self.title, "alive": self.alive,
                "exit": self.exit_text if not self.alive else "", "created": self.created}


class TermManager:
    def __init__(self):
        self.sessions: dict[str, TermSession] = {}
        self.lock = threading.Lock()

    def _gc(self):
        now = time.time()
        for sid, s in list(self.sessions.items()):
            if not s.alive and s.ended and now - s.ended > 600:
                del self.sessions[sid]

    def _add(self, s: TermSession) -> TermSession:
        with self.lock:
            self._gc()
            if sum(1 for x in self.sessions.values() if x.alive) >= MAX_SESSIONS:
                raise InstrumentError(f"同时最多 {MAX_SESSIONS} 个终端，请先关闭不用的", "busy")
            self.sessions[s.id] = s
        return s

    def open_ssh(self, host: str, user: str, password: str = "", port: int = 22,
                 cols: int = 100, rows: int = 30) -> TermSession:
        if not shutil.which("ssh"):
            raise InstrumentError("电脑上没有 ssh 命令（请安装 openssh-clients）", "unsupported")
        if not host or any(c in host for c in " ;&|`$'\"\\") or host.startswith("-"):
            raise InstrumentError("主机地址无效", "bad_request")
        if not user or any(c in user for c in " ;&|`$'\"\\@") or user.startswith("-"):
            raise InstrumentError("用户名无效", "bad_request")
        argv = ["ssh", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
                "-o", "LogLevel=ERROR", "-o", "ServerAliveInterval=15", "-o", "ConnectTimeout=8",
                "-p", str(int(port)), f"{user}@{host}"]
        env = {k: v for k, v in os.environ.items() if k not in ("SSH_ASKPASS", "DISPLAY", "SSHPASS")}
        env.update(TERM="xterm-256color", COLORTERM="truecolor", LANG=env.get("LANG") or "C.UTF-8")
        auto = bool(password) and shutil.which("sshpass")
        if auto:
            argv = ["sshpass", "-e", "ssh", "-o", "PubkeyAuthentication=no"] + argv[1:]
            env["SSHPASS"] = password
        s = TermSession("ssh", f"SSH {user}@{host}")
        self._add(s)
        s.start_pty(argv, env)
        s.resize(cols, rows)
        if password and not auto:
            s._append("（电脑上没有 sshpass，请在提示时手动输入密码）\r\n".encode())
        return s

    def open_serial(self, path: str, baud: int = 115200) -> TermSession:
        if not path.startswith("/dev/"):
            raise InstrumentError("串口路径应形如 /dev/ttyACM0", "bad_request")
        s = TermSession("serial", f"串口 {path} @ {baud}")
        s.start_serial(path, baud)
        self._add(s)
        return s

    def get(self, sid: str) -> TermSession:
        s = self.sessions.get(sid)
        if s is None:
            raise InstrumentError("终端会话不存在（可能已清理）", "not_found")
        return s

    def close(self, sid: str):
        self.get(sid).close()

    def list(self) -> list:
        with self.lock:
            self._gc()
            return [s.info() for s in self.sessions.values()]

    def shutdown(self):
        for s in list(self.sessions.values()):
            try:
                s.close()
            except Exception:  # noqa: BLE001
                LOG.exception("关闭终端失败")


manager = TermManager()
