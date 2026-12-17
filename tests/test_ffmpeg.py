import pytest

from app.core import ffmpeg
from app.core.errors import CutFailedError, FileTooLargeError


def test_probe(sample_video):
    mi = ffmpeg.probe(sample_video)
    assert mi.has_video and mi.has_audio
    assert mi.duration == pytest.approx(12, abs=0.2)
    assert mi.height == 240


def test_precise_cut(sample_video, tmp_path):
    out = ffmpeg.cut(sample_video, tmp_path / "clip.mp4", 2.0, 3.5, mode="precise")
    assert out.duration == pytest.approx(3.5, abs=0.1)
    assert out.has_video and out.has_audio


def test_fast_cut(sample_video, tmp_path):
    out = ffmpeg.cut(sample_video, tmp_path / "clip_fast.mp4", 4.0, 4.0, mode="fast")
    assert out.duration == pytest.approx(4.0, abs=1.5)  # kalit kadrga suriladi


def test_cut_scales_down(sample_video, tmp_path):
    out = ffmpeg.cut(sample_video, tmp_path / "small.mp4", 0, 2, mode="precise", max_height=120)
    assert out.height == 120


def test_cut_progress_callback(sample_video, tmp_path):
    seen = []
    ffmpeg.cut(sample_video, tmp_path / "p.mp4", 0, 10, on_progress=seen.append)
    assert seen and max(seen) >= 90


def test_cut_invalid_input(tmp_path):
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"not a video")
    with pytest.raises(CutFailedError):
        ffmpeg.cut(bad, tmp_path / "x.mp4", 0, 1)


def test_compress_to_size(sample_video, tmp_path):
    target = 200 * 1024
    out = ffmpeg.compress_to_size(sample_video, tmp_path / "c.mp4", target, min_video_kbps=20)
    assert out.size <= target


def test_compress_impossible(sample_video, tmp_path):
    with pytest.raises(FileTooLargeError):
        ffmpeg.compress_to_size(sample_video, tmp_path / "c.mp4", 5 * 1024)
