import contextvars
import hashlib
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from app.core.config import settings

_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def data_dir() -> Path:
    return Path(settings.INGESTION_DATA_DIR)


def resource_dir(resource_id: str) -> Path:
    if not _SAFE_ID.match(resource_id):          # ids become folder names, so block tricks like "../"
        raise ValueError(f"unsafe resource_id: {resource_id!r}")
    path = data_dir() / resource_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def raw_dir(resource_id: str) -> Path:
    path = resource_dir(resource_id) / "raw"
    path.mkdir(exist_ok=True)
    return path


def parsed_path(resource_id: str) -> Path:
    return resource_dir(resource_id) / "parsed.json"


def chunks_path(resource_id: str) -> Path:
    return resource_dir(resource_id) / "chunks.json"


def cache_path(sha: str, parser: str, version: str, variant: str = "default", suffix: str = ".json") -> Path:
    folder = data_dir() / "_cache"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{sha}_{parser}-{version}_{variant}{suffix}"


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):   # read 1 MB at a time, so big files don't fill memory
            h.update(chunk)
    return h.hexdigest()


def write_text_atomic(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)          # all or nothing: a crash never leaves half a file


class Timer:
    """timer = Timer(); with timer("parse"): ...  then timer.seconds -> {"parse": 1.234}

    Inside record_stages() every stage is also kept with its start and end time (ingest_check's measurements)."""
    def __init__(self) -> None:
        self.seconds: dict[str, float] = {}

    @contextmanager
    def __call__(self, stage: str):
        span = _open_span(stage)
        start = time.perf_counter()
        try:
            yield
        except BaseException as error:
            if span is not None:
                span.error = type(error).__name__
            raise
        finally:
            elapsed = time.perf_counter() - start
            self.seconds[stage] = round(self.seconds.get(stage, 0.0) + elapsed, 3)
            _close_span(span, elapsed)


@dataclass
class StageSpan:
    """One timed stage of one run: what record_stages() keeps."""
    stage: str
    parent: str                 # the stage it ran within ("" at the top)
    depth: int
    started: float              # time.time(): when it started and ended, on the clock
    ended: float = 0.0
    seconds: float = 0.0        # time.perf_counter(): how long it took, precisely
    error: str = ""             # the exception that ended it, if one did
    details: dict = field(default_factory=dict)          # note_stage(): counts the stage measured
    warnings: list[str] = field(default_factory=list)    # warnings logged while it ran


# [every span, the spans still open]: set only inside record_stages()
_RECORDING: contextvars.ContextVar[tuple[list[StageSpan], list[StageSpan]] | None] = \
    contextvars.ContextVar("ingestion_stage_recording", default=None)


@contextmanager
def record_stages():
    """with record_stages() as spans: ...  -> every Timer stage that ran inside, in the order they started, with its
    start and end time and the stage it ran within. Outside it nothing is recorded: the app does not use it."""
    spans: list[StageSpan] = []
    token = _RECORDING.set((spans, []))
    try:
        yield spans
    finally:
        _RECORDING.reset(token)


def running_stage() -> StageSpan | None:
    """The innermost stage running now, while recording; None otherwise."""
    recording = _RECORDING.get()
    return recording[1][-1] if recording and recording[1] else None


def note_stage(**details) -> None:
    """Keep counts with the stage running now (formulas: sent=181, read=166). Does nothing when not recording."""
    span = running_stage()
    if span is not None:
        span.details.update(details)


def _open_span(stage: str) -> StageSpan | None:
    recording = _RECORDING.get()
    if recording is None:
        return None
    spans, open_spans = recording
    span = StageSpan(stage, open_spans[-1].stage if open_spans else "", len(open_spans), time.time())
    spans.append(span)
    open_spans.append(span)
    return span


def _close_span(span: StageSpan | None, elapsed: float) -> None:
    if span is None:
        return
    span.ended, span.seconds = time.time(), round(elapsed, 4)
    recording = _RECORDING.get()
    if recording and recording[1] and recording[1][-1] is span:
        recording[1].pop()
