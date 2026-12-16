import pytest


def test_video_preparation_retries_transient_failure(monkeypatch):
    from agents.video.line import run_preparation_with_retries

    sleeps = []
    monkeypatch.setattr("agents.video.line.time.sleep", sleeps.append)
    calls = []

    def operation():
        calls.append(True)
        if len(calls) == 1:
            raise RuntimeError("temporary ffmpeg failure")
        return "prepared"

    assert run_preparation_with_retries(operation) == "prepared"
    assert len(calls) == 2
    assert sleeps == [0.5]


def test_video_preparation_stops_after_bounded_attempts(monkeypatch):
    from agents.video.line import run_preparation_with_retries

    monkeypatch.setattr("agents.video.line.time.sleep", lambda _: None)
    calls = []

    def operation():
        calls.append(True)
        raise RuntimeError("persistent failure")

    with pytest.raises(RuntimeError, match="persistent failure"):
        run_preparation_with_retries(operation, attempts=3)
    assert len(calls) == 3


@pytest.mark.parametrize("attempts", [0, 4, True, "2"])
def test_video_preparation_rejects_unbounded_or_invalid_attempts(attempts):
    from agents.video.line import run_preparation_with_retries

    with pytest.raises(ValueError, match="attempts"):
        run_preparation_with_retries(lambda: None, attempts=attempts)


def test_video_preparation_does_not_retry_invalid_input(monkeypatch):
    from agents.video.line import run_preparation_with_retries

    calls = []
    monkeypatch.setattr("agents.video.line.time.sleep", lambda _: None)

    def operation():
        calls.append(True)
        raise ValueError("video exceeds input limit")

    with pytest.raises(ValueError, match="input limit"):
        run_preparation_with_retries(operation)
    assert len(calls) == 1
