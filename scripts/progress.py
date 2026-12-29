"""Report fixed operation labels while commands are running."""

from threading import Event, Thread
from time import monotonic, strftime


def report(message):
    print(f"{strftime('%H:%M:%S')} {message}", flush=True)


class Stage:
    def __init__(self, label, *, interval=30):
        self.label = label
        self.interval = interval
        self.stopped = Event()

    def __enter__(self):
        self.started = monotonic()
        report(f"[начало] {self.label}")
        self.worker = Thread(target=self.report_wait, daemon=True)
        self.worker.start()

    def report_wait(self):
        while not self.stopped.wait(self.interval):
            elapsed = int(monotonic() - self.started)
            report(f"[ожидание] {self.label} ({elapsed} с)")

    def __exit__(self, exc_type, exc, traceback):
        self.stopped.set()
        self.worker.join()
        status = "готово" if exc_type is None else "ошибка"
        elapsed = int(monotonic() - self.started)
        report(f"[{status}] {self.label} ({elapsed} с)")
