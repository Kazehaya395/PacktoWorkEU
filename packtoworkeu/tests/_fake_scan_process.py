"""Thread-backed IPC stub for coordinator UI tests, never a real scan.

Tests using this helper exercise the coordinator receiver and UI state, not
process termination; real owned-process behavior has separate tests.
"""
import queue
import threading


class Receiver:
    def __init__(self, messages):
        self.messages = messages
        self.cached = None
    def poll(self, timeout=0):
        if self.cached is not None:
            return True
        try:
            self.cached = self.messages.get(timeout=max(0, timeout))
            return True
        except queue.Empty:
            return False
    def recv(self):
        if self.cached is not None:
            item, self.cached = self.cached, None
            return item
        return self.messages.get_nowait()
    def close(self):
        pass


class Sender:
    def __init__(self, messages): self.messages = messages
    def send(self, value): self.messages.put(value)
    def close(self): pass


class FakeProcess:
    pid = None  # terminate_tree must never target this test process
    def __init__(self, fake_run, args):
        self.fake_run, self.args = fake_run, args
        self.thread = None
        self.exitcode = None
    def start(self):
        def work():
            sender, cancel, pause, options = self.args
            sender.send(('ready', False))
            try:
                result = self.fake_run(cancel_event=cancel, pause_event=pause,
                    progress=lambda line: sender.send(('progress', line)), **options)
                sender.send(('summary', result))
            finally:
                self.exitcode = 0
        self.thread = threading.Thread(target=work, daemon=True)
        self.thread.start()
    def is_alive(self): return bool(self.thread and self.thread.is_alive())
    def join(self, timeout=None):
        if self.thread: self.thread.join(timeout)


class FakeContext:
    def __init__(self, fake_run): self.fake_run = fake_run
    def Pipe(self, duplex=False):
        messages = queue.Queue()
        return Receiver(messages), Sender(messages)
    def Process(self, target, args, name=None):
        return FakeProcess(self.fake_run, args)


def install(coordinator, fake_run):
    coordinator._context = FakeContext(fake_run)
