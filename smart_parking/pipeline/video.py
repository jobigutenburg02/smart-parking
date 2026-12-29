"""Open, check and decode recorded videos, using their real timestamps."""

from dataclasses import dataclass
from fractions import Fraction
from hashlib import sha256
from pathlib import Path

import av
import numpy as np

from config import CACHE_DIR, CACHE_LIMIT_BYTES, VIDEO_TYPES

BROWSER_CODECS = {"h264": (".mp4", ".m4v", ".mov"), "vp8": (".webm",),
                  "vp9": (".webm", ".mp4"), "av1": (".webm", ".mp4")}
MAX_BAD_PACKETS = 60
SEEK_AHEAD_SECONDS = 4.0


class VideoError(ValueError):
    """The video cannot be used. The message is safe to show to the user."""


@dataclass(frozen=True)
class VideoInfo:
    path: Path
    name: str
    digest: str
    width: int
    height: int
    fps: float
    duration: float
    codec: str
    pixel_format: str

    @property
    def frame_count(self):
        return max(1, round(self.duration * self.fps))


@dataclass(frozen=True)
class Frame:
    time: float
    image: np.ndarray


def _upright(image, rotation):
    """Apply the rotation phones store as metadata, as browsers do."""
    turns = round((rotation or 0) / 90) % 4
    return np.ascontiguousarray(np.rot90(image, turns)) if turns else image


class FrameReader:
    """Read frames at requested times. Only returned frames are converted."""

    def __init__(self, path):
        try:
            self._container = av.open(str(path))
        except (av.FFmpegError, OSError, ValueError) as error:
            raise VideoError("This file could not be opened as a video. It may be damaged or unsupported.") from error
        if not self._container.streams.video:
            self._container.close()
            raise VideoError("This file has no video track.")
        self._stream = self._container.streams.video[0]
        self._stream.thread_type = "AUTO"
        self._time_base = self._stream.time_base or Fraction(1, 90000)
        self._origin = (self._stream.start_time or 0) * self._time_base
        self.fps = float(self._stream.average_rate or self._stream.guessed_rate or 25)
        self.decoded = 0            # every frame decoded, including after seeks
        self.passed_over = 0        # frames skipped between two requested ones
        self._after_seek = True
        self._last_time = -1.0
        self._frames = self._decode()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self._frames.close()
        self._container.close()

    def _decode(self):
        """Yield decoded frames, skipping damaged packets up to a limit."""
        bad = 0
        packets = self._container.demux(self._stream)
        while True:
            try:
                packet = next(packets, None)
                if packet is None:
                    return
                frames = packet.decode()
                bad = 0
            except av.FFmpegError as error:
                bad += 1
                if bad > MAX_BAD_PACKETS:
                    raise VideoError("The video is damaged and could not be decoded further.") from error
                continue
            yield from frames

    def _seek(self, seconds):
        self._frames.close()
        offset = int((Fraction(max(0.0, seconds)).limit_denominator(100000) + self._origin) / self._time_base)
        self._container.seek(offset, stream=self._stream, backward=True)
        self._frames = self._decode()
        self._last_time = -1.0
        self._after_seek = True

    def read(self, seconds):
        """Return the first frame at or after the given time, or None at the end."""
        if seconds < self._last_time or seconds > max(0, self._last_time) + SEEK_AHEAD_SECONDS:
            self._seek(seconds)
        tolerance = 0.5 / self.fps
        for skipped, frame in enumerate(self._frames):
            self.decoded += 1
            if frame.pts is None:
                time = self._last_time + 1 / self.fps if self._last_time >= 0 else 0.0
            else:
                time = float(frame.pts * self._time_base - self._origin)
            self._last_time = time
            if time + tolerance >= seconds:
                # Frames decoded only to reach a seek point were never candidates.
                self.passed_over += 0 if self._after_seek else skipped
                self._after_seek = False
                image = frame.to_ndarray(format="bgr24")
                return Frame(max(0.0, time), _upright(image, getattr(frame, "rotation", 0)))
        return None

    def duration(self):
        """Return the video length, scanning packets only if it is not stored."""
        if self._stream.duration:
            return float(self._stream.duration * self._time_base)
        if self._container.duration:
            return self._container.duration / av.time_base
        last = max((p.pts for p in self._container.demux(self._stream) if p.pts is not None), default=0)
        self._seek(0)
        return float(last * self._time_base - self._origin) + 1 / self.fps


def probe(path, name=None):
    """Check that a file is a playable video and describe it."""
    path = Path(path)
    if not path.is_file() or path.stat().st_size == 0:
        raise VideoError("The video file is empty or missing.")
    with FrameReader(path) as reader:
        duration = reader.duration()
        first = reader.read(0)
        if first is None:
            raise VideoError("The video contains no readable frames.")
        height, width = first.image.shape[:2]
        context = reader._stream.codec_context
        with path.open("rb") as file:
            digest = sha256()
            for block in iter(lambda: file.read(1 << 20), b""):
                digest.update(block)
        return VideoInfo(path, name or path.name, digest.hexdigest(), width, height,
                         reader.fps, max(duration, 1 / reader.fps), context.name,
                         context.pix_fmt or "")


def _trim_cache(directory, keep):
    files = sorted((f for f in directory.iterdir() if f.is_file() and f != keep),
                   key=lambda f: f.stat().st_mtime, reverse=True)
    used = keep.stat().st_size if keep.exists() else 0
    for file in files:
        used += file.stat().st_size
        if used > CACHE_LIMIT_BYTES:
            file.unlink(missing_ok=True)


def store_upload(data, name, directory=CACHE_DIR):
    """Save an upload under its fingerprint, so it is written only once."""
    suffix = Path(name).suffix.lower()
    if suffix.lstrip(".") not in VIDEO_TYPES:
        raise VideoError(f"{suffix or 'This file type'} is not supported. Use {', '.join(VIDEO_TYPES)}.")
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{sha256(data).hexdigest()}{suffix}"
    if not path.exists():
        path.write_bytes(data)
        _trim_cache(directory, path)
    return path


def plays_in_browser(video):
    suffixes = BROWSER_CODECS.get(video.codec, ())
    return (video.path.suffix.lower() in suffixes
            and (video.codec != "h264" or video.pixel_format in ("yuv420p", "yuvj420p")))


def browser_copy(video, directory=CACHE_DIR, progress=None):
    """Return a file the browser can play, converting once only if needed.

    Inference always reads the original file, so conversion never affects it.
    """
    if plays_in_browser(video):
        return video.path
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{video.digest}.browser.mp4"
    if target.exists():
        return target
    partial = target.with_suffix(".part")
    try:
        with FrameReader(video.path) as reader, av.open(
            str(partial), "w", format="mp4", options={"movflags": "faststart"}
        ) as output:
            stream = output.add_stream("libx264", rate=Fraction(video.fps).limit_denominator(1001))
            stream.width, stream.height = video.width // 2 * 2, video.height // 2 * 2
            stream.pix_fmt = "yuv420p"
            stream.time_base = stream.codec_context.time_base = Fraction(1, 90000)
            stream.options = {"crf": "21", "preset": "veryfast"}
            previous = -1
            while (frame := reader.read(max(0.0, reader._last_time))) is not None:
                picture = av.VideoFrame.from_ndarray(frame.image, format="bgr24")
                picture.pts = max(previous + 1, round(frame.time * 90000))
                picture.time_base = Fraction(1, 90000)
                previous = picture.pts
                for packet in stream.encode(picture):
                    output.mux(packet)
                if progress:
                    progress(min(1.0, frame.time / video.duration))
            for packet in stream.encode():
                output.mux(packet)
        partial.replace(target)
    except av.FFmpegError as error:
        raise VideoError("This video could not be converted for playback.") from error
    finally:
        partial.unlink(missing_ok=True)
    return target


def list_samples(directory):
    directory = Path(directory)
    if not directory.is_dir():
        return []
    return sorted(f for f in directory.iterdir()
                  if f.is_file() and f.suffix.lower().lstrip(".") in VIDEO_TYPES)
