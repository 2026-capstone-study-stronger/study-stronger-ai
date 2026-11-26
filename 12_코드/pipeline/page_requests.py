"""Transcription-only request policy. Evaluation keeps the existing client policy."""
from contextvars import ContextVar
from concurrent.futures import Future, TimeoutError as FutureTimeout
from dataclasses import dataclass
from datetime import timezone
from email.utils import parsedate_to_datetime
import math
import random
import queue
import threading
import time


class AICallFailed(Exception):
    pass


class TransientCall(AICallFailed):
    def __init__(self, reason, retry_after=None):
        super().__init__(reason)
        self.retry_after = retry_after


def retry_delay(attempt, header=None):
    delay = random.uniform(0, min(16, 2 ** attempt))
    if header:
        try:
            seconds = float(header)
        except ValueError:
            try:
                stamp = parsedate_to_datetime(header)
                seconds = stamp.replace(tzinfo=stamp.tzinfo or timezone.utc).timestamp() - time.time()
            except (ValueError, TypeError, OverflowError):
                seconds = 0
        if math.isfinite(seconds):
            delay = max(delay, seconds)
    return delay


@dataclass(frozen=True)
class Options:
    request_seconds: int = 90
    total_seconds: int = 300
    retries: int = 1
    review_pages: int = 2     # zero disables second readings
    review_model: str | None = None
    dpi: int = 150


class Run:
    def __init__(self, options, cancel=None, checkpoint=None):
        self.options = options
        self.deadline = time.monotonic() + options.total_seconds
        self.stop = threading.Event()
        self.cancel = cancel
        self.checkpoint = checkpoint
        self._lock = threading.Lock()
        self._reviews = options.review_pages
        self.image_lock = threading.Lock()
        self.detail_renderer = None
        self._detail_requests = queue.SimpleQueue()

    def remaining(self):
        if self.stop.is_set() or (self.cancel is not None and self.cancel.is_set()):
            raise AICallFailed("transcription cancelled")
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise AICallFailed("transcription deadline exceeded")
        return left

    def wait(self, delay):
        if delay >= self.remaining():
            raise AICallFailed("retry would exceed transcription deadline")
        until = time.monotonic() + delay
        while (left := until - time.monotonic()) > 0:
            self.remaining()
            self.stop.wait(min(left, 0.1))
        self.remaining()

    def reserve_review(self):
        with self._lock:
            if not self._reviews:
                return False
            self._reviews -= 1
            return True

    def detail_source(self, index, original):
        if self.detail_renderer is None:
            return original
        answer = Future()
        self._detail_requests.put((index, answer))
        while not answer.done():
            self.remaining()
            try:
                return answer.result(timeout=.1)
            except FutureTimeout:
                pass
        return answer.result()

    def service_detail_requests(self):
        # Only the submission's producer thread opens MuPDF documents. Never share a Page/Pixmap.
        while True:
            try:
                index, answer = self._detail_requests.get_nowait()
            except queue.Empty:
                return
            self.remaining()
            answer.set_result(self.detail_renderer(index))


# Read by the synchronous transport and by the server's cross-worker slot guard.
active = ContextVar("transcription_request", default=None)  # (Run, optional review model)


def request_remaining():
    state = active.get()
    return state[0].remaining() if state else None
