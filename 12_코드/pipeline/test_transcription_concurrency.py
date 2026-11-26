"""Page scheduling tests using deterministic transcription responses; no API calls."""
import copy
import sys
import threading
import time
import unittest
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import transcribe as transcription
from page_requests import AICallFailed, Options, Run


class ChunkConcurrencyTests(unittest.TestCase):
    def preps(self, count):
        return [{'index': i, 'jpeg': b'image', 'quality_flags': ['LOW_CONTRAST'],
                 'tokens_before': 100, 'tokens_after': 50} for i in range(count)]

    def output(self, preps, *, continuation=False):
        start = preps[0]['index']
        block = {'block_id': 'p1-b1', 'page': 1, 'content': 'x = 1\n\n',
                 'bbox': [0.1, 0.2, 0.8, 0.9]}
        result = {'quality_flags': [], 'items': [{'item_label': None if continuation and start else str(start),
                'continues_previous': bool(continuation and start),
                'printed_blocks': [], 'student_blocks': [block]}]}
        return result, {'usage': {'input_tokens': 10, 'output_tokens': 20}, 'tries': 1, 'mode': 'mock'}

    def transcribe(self, client, preps, call):
        with patch.object(transcription, 'SCHEMA', SimpleNamespace(read_text=lambda **k: '{}')), patch.object(
                transcription, 'make_validator', return_value=lambda output: []), patch.object(
                transcription, '_transcribe_chunk', side_effect=call):
            return transcription.transcribe([b'image'] * len(preps), client, preps=preps)

    def test_chunks_overlap_and_continuations_keep_original_page_order_and_bbox(self):
        barrier = threading.Barrier(2)
        def call(preps, *args):
            barrier.wait(timeout=3)
            if preps[0]['index'] == 0:
                time.sleep(0.02)
            return self.output(preps, continuation=True)
        result, _, info = self.transcribe(SimpleNamespace(transcription_concurrency=2), self.preps(6), call)
        self.assertEqual(len(result['items']), 1)
        blocks = result['items'][0]['student_blocks']
        self.assertEqual([b['page'] for b in blocks], list(range(1,7)))
        self.assertEqual([b['block_id'] for b in blocks], [f'p{i}-b1' for i in range(1,7)])
        self.assertEqual(blocks[1]['bbox'], [0.1, 0.2, 0.8, 0.9])
        self.assertEqual(result['quality_flags'], ['LOW_CONTRAST'])
        self.assertEqual((info['calls'], info['usage']['input_tokens'], info['usage']['output_tokens']), (6, 60, 120))

    def test_parallel_and_serial_outputs_match(self):
        preps = self.preps(20)
        call = lambda preps, *args: self.output(preps)
        serial = self.transcribe(SimpleNamespace(transcription_concurrency=1), copy.deepcopy(preps), call)
        parallel = self.transcribe(SimpleNamespace(transcription_concurrency=2), copy.deepcopy(preps), call)
        self.assertEqual(serial[0], parallel[0])
        self.assertEqual(serial[2]['usage'], parallel[2]['usage'])
        self.assertEqual(serial[0]['page_count'], 20)
        self.assertEqual(serial[2]['tokens_image_saved'], 1000)

    def test_job_timing_context_is_forwarded_to_chunk_threads(self):
        context = ContextVar('test_job_context', default=None)
        token = context.set('same-job')
        contexts = []
        def call(preps, *args):
            contexts.append(context.get())
            return self.output(preps)
        try:
            self.transcribe(SimpleNamespace(transcription_concurrency=2), self.preps(6), call)
        finally:
            context.reset(token)
        self.assertEqual(contexts, ['same-job']*6)

    def test_single_page_and_legacy_client(self):
        tr, _, info = self.transcribe(SimpleNamespace(), self.preps(1), lambda preps,*_: self.output(preps))
        self.assertEqual((tr['page_count'], info['calls']), (1, 1))

    def test_concurrency_is_bounded_for_twenty_pages(self):
        lock = threading.Lock()
        active = peak = 0
        def call(preps, *args):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.02)
            with lock:
                active -= 1
            return self.output(preps)
        self.transcribe(SimpleNamespace(transcription_concurrency=2), self.preps(20), call)
        self.assertEqual(peak, 2)

    def test_provider_failure_does_not_return_partial_transcription(self):
        finished = threading.Event()
        lock = threading.Lock()
        def call(preps, *args):
            try:
                if preps[0]['index'] == 0:
                    raise RuntimeError('provider unavailable')
                time.sleep(0.02)
                return self.output(preps)
            finally:
                finished.set()
        with self.assertRaises(RuntimeError):
            self.transcribe(SimpleNamespace(transcription_concurrency=2), self.preps(20), call)
        self.assertTrue(finished.wait(1))

    def test_invalid_concurrency_is_rejected(self):
        for value in (0, 9, True, '2'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.transcribe(SimpleNamespace(transcription_concurrency=value), self.preps(6), lambda *a: None)

    def test_deadline_and_external_cancellation_do_not_publish_or_schedule_more_pages(self):
        release = threading.Event()
        started = threading.Event()
        def blocked(*args):
            started.set()
            run.deadline = time.monotonic() - 1
            release.wait(2)
            return self.output(args[0])
        client = SimpleNamespace(transcription_concurrency=1)
        run = Run(Options())
        try:
            with patch.object(transcription,'_transcribe_chunk',side_effect=blocked) as m, self.assertRaises(AICallFailed):
                transcription.transcribe([b'x']*3, client, preps=self.preps(3), run=run)
            self.assertTrue(started.is_set())
            self.assertEqual(m.call_count, 1)
        finally:
            release.set()
        with patch.object(transcription,'_transcribe_chunk') as m, self.assertRaises(AICallFailed):
            transcription.transcribe([b'x'], client, preps=self.preps(1), run=Run(Options(), release))
        m.assert_not_called()


if __name__ == '__main__':
    unittest.main()
