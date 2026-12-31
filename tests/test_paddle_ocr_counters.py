"""Aggregate PaddleOCR read counters: every attempt lands in exactly one outcome, fallbacks are visible, no page text is logged."""

import logging
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image
from rq.worker import BaseWorker

from app import worker
from app.modules import paddle_ocr


def box(x: int) -> list[list[int]]:
    return [[x, 10], [x + 20, 10], [x + 20, 30], [x, 30]]


IMAGE = Image.new("RGB", (200, 100), "white")
# RapidOCR 3.x output: one text per line, and per line its words as (word, score, quadrilateral).
GOOD = SimpleNamespace(txts=("SECRET",), word_results=((("SECRET", 0.9, box(0)),),))
INVALID = SimpleNamespace(txts=("SECRET",), word_results=((("SECRET", float("nan"), box(0)),),))
EMPTY = SimpleNamespace(txts=None, word_results=(("", 1.0, None),))


@pytest.fixture(autouse=True)
def clean():
    paddle_ocr._engine.cache_clear()
    paddle_ocr.reset_counters()
    yield
    # _engine may still be monkeypatched here (fixture teardown runs before monkeypatch undo).
    paddle_ocr.reset_counters()


def engine_returning(output) -> Mock:
    return Mock(return_value=output)


def test_each_outcome_is_counted_once(monkeypatch):
    outcomes = [
        engine_returning(GOOD),
        engine_returning(EMPTY),
        engine_returning(INVALID),
        Mock(side_effect=RuntimeError("SECRET")),
        None,
    ]
    for engine in outcomes:
        monkeypatch.setattr(paddle_ocr, "_engine", lambda engine=engine: engine)
        paddle_ocr.read(IMAGE)
    assert paddle_ocr.counters() == {
        "attempted": 5,
        "successful": 1,
        "empty": 1,
        "failed": 2,
        "unavailable": 1,
        "fallback_share": 0.8,
    }


def test_missing_package_counts_as_unavailable_not_success(monkeypatch):
    monkeypatch.setattr(paddle_ocr, "version", Mock(side_effect=ImportError("SECRET")))
    assert paddle_ocr.read(IMAGE) == ()
    assert paddle_ocr.read(IMAGE) == ()
    c = paddle_ocr.counters()
    assert (c["attempted"], c["unavailable"], c["successful"], c["fallback_share"]) == (
        2,
        2,
        0,
        1.0,
    )


def test_no_reads_means_zero_share_and_reset_clears():
    assert paddle_ocr.counters()["fallback_share"] == 0.0
    paddle_ocr._counts["successful"] += 3
    paddle_ocr.reset_counters()
    assert paddle_ocr.counters()["attempted"] == 0


def test_summary_line_is_counts_only(monkeypatch, caplog):
    monkeypatch.setattr(paddle_ocr, "SUMMARY_EVERY", 2)
    monkeypatch.setattr(paddle_ocr, "_engine", lambda: engine_returning(GOOD))
    with caplog.at_level(logging.INFO, logger=paddle_ocr.__name__):
        paddle_ocr.read(IMAGE)
        assert "PaddleOCR reads" not in caplog.text
        assert paddle_ocr.read(IMAGE)[0][0] == "SECRET"
    assert (
        "attempted=2 successful=2 empty=0 failed=0 unavailable=0 fallback_share=0.000"
        in caplog.text
    )
    assert "SECRET" not in caplog.text

def test_log_summary_is_silent_without_reads_and_counts_only_with_them(monkeypatch, caplog):
    with caplog.at_level(logging.INFO, logger=paddle_ocr.__name__):
        paddle_ocr.log_summary("job batchdoc-1")
        assert caplog.text == ""
        monkeypatch.setattr(paddle_ocr, "_engine", lambda: engine_returning(GOOD))
        paddle_ocr.read(IMAGE)
        paddle_ocr.log_summary("job batchdoc-1")
    assert "PaddleOCR reads (job batchdoc-1): attempted=1 successful=1" in caplog.text
    assert "SECRET" not in caplog.text


@pytest.mark.parametrize("worker_class", [worker.PaddleCountsWorker, worker.PaddleCountsSimpleWorker])
@pytest.mark.parametrize("fails", [False, True])
def test_worker_logs_one_jobs_reads_per_job(monkeypatch, caplog, worker_class, fails):
    """A forked child loses its counters on exit, so the worker logs them per job: earlier reads (another job, or the
    parent) are not counted, and a job that raises still gets its line."""
    monkeypatch.setattr(paddle_ocr, "_engine", lambda: engine_returning(GOOD))
    paddle_ocr.read(IMAGE)  # before the job: must not be in the job's line

    def perform_job(self, job, queue, execution):
        paddle_ocr.read(IMAGE)
        monkeypatch.setattr(paddle_ocr, "_engine", lambda: None)
        paddle_ocr.read(IMAGE)
        if fails:
            raise RuntimeError("job failed")
        return True

    monkeypatch.setattr(BaseWorker, "perform_job", perform_job)
    w = object.__new__(worker_class)  # no Redis needed: only perform_job is exercised
    job = Mock(id="batchdoc-7")
    with caplog.at_level(logging.INFO, logger=paddle_ocr.__name__):
        if fails:
            with pytest.raises(RuntimeError):
                w.perform_job(job, Mock(), Mock())
        else:
            assert w.perform_job(job, Mock(), Mock()) is True
    assert (
        "PaddleOCR reads (job batchdoc-7): attempted=2 successful=1 empty=0 failed=0 unavailable=1 fallback_share=0.500"
        in caplog.text
    )


def test_worker_classes_keep_their_own_execution():
    # Worker forks, SimpleWorker does not (Windows): the counting mixin must not swap one for the other.
    from rq import SimpleWorker, Worker

    assert worker.PaddleCountsWorker.execute_job is Worker.execute_job
    assert worker.PaddleCountsSimpleWorker.execute_job is SimpleWorker.execute_job
