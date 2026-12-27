"""单个领题者。只有不写入库或网站的计算能放到旁边等，收到提问就放弃这一步。"""
import http.client
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import Future
from contextlib import contextmanager


POLL = 1.0
_local = threading.local()


class Interrupted(Exception):
    """前台已领到问题。不能按模型出错或整理失败处理。"""


class _Step:
    def __init__(self):
        self.lock = threading.Lock()
        self.cancelled = False
        self.stop = None
        self.done = threading.Event()
        self.answer = Future()

    def compute(self, work, args):
        _local.step = self
        try:
            self.answer.set_result(work(*args))
        except BaseException as error:
            self.answer.set_exception(error)
        finally:
            del _local.step
            self.done.set()

    def cancel(self):
        with self.lock:
            self.cancelled = True
            if self.stop:
                try:
                    self.stop()
                except OSError:
                    pass  # 对端已关。迟到的计算结果仍作废。


@contextmanager
def interrupt_with(stop):
    """只打断这次计算自己的连接或子进程。移除回调后绝不再使用该句柄。"""
    step = getattr(_local, 'step', None)
    if not step:
        yield
        return
    with step.lock:
        if step.cancelled:
            stop()
            raise Interrupted()
        step.stop = stop
    try:
        yield
    finally:
        with step.lock:
            step.stop = None


@contextmanager
def open_model(request, timeout):
    """本机后台请求先登记连接再发正文，首包之前也能让出槽。前台仍走原来的连接。"""
    parsed = urllib.parse.urlsplit(request.full_url)
    if not getattr(_local, 'step', None) or parsed.hostname not in ('localhost', '127.0.0.1', '::1'):
        with urllib.request.urlopen(request, timeout=timeout) as response:
            yield response
        return
    client = http.client.HTTPSConnection if parsed.scheme == 'https' else http.client.HTTPConnection
    conn = client(parsed.hostname, parsed.port, timeout=timeout)
    try:
        conn.connect()
        # HTTP/1.0 或 Connection: close 时 getresponse 会把 socket 从 conn 移交给响应。
        sock = conn.sock
        with interrupt_with(lambda: sock.shutdown(socket.SHUT_RDWR)):
            conn.request(request.get_method(), request.selector, request.data, dict(request.header_items()))
            with conn.getresponse() as response:
                if response.status >= 300:
                    raise urllib.error.HTTPError(request.full_url, response.status, response.reason, response.headers, None)
                yield response
    finally:
        conn.close()


class Questions:
    def __init__(self, call, say, interval, once):
        self.call, self.say, self.interval, self.once = call, say, interval, once
        self.pending = self.retiring = None
        self.check_at = time.monotonic() + POLL

    def next(self):
        if self.pending is not None:
            item, self.pending = self.pending, None
            return item
        item = self.call('POST', '/asks/next', dict(vault=1))['data']['next']
        self.check_at = time.monotonic() + POLL
        return item

    def check(self):
        if self.once or time.monotonic() < self.check_at:
            return
        try:
            self.pending = self.next()
        except Exception as error:
            if getattr(error, 'exit_code', None) not in (4, 5):
                raise
            self.say(f'暂时查不到新问题：{error}')
            self.check_at = time.monotonic() + self.interval
            return
        if self.pending is not None:
            # 领题比取用后台结果优先，即使轮询过程中模型已答完。
            raise Interrupted()

    def run(self, work, *args):
        """只把耗时的抽取或单次推理交给线程。领题、校验、写入和重试都在原循环。"""
        if self.once:
            return work(*args)
        self.check()  # 连着几次短操作也共用一个轮询时钟。
        step = _Step()
        threading.Thread(target=step.compute, args=(work, args), daemon=True).start()
        try:
            while not step.done.wait(max(0, self.check_at - time.monotonic())):
                self.check()
            return step.answer.result()
        finally:
            if not step.done.is_set():
                step.cancel()
                self.retiring = step.done

    def ready(self):
        """旧计算尚在收尾时只领前台问题，不积累被放弃的后台线程。"""
        return self.retiring is None or self.retiring.is_set()
