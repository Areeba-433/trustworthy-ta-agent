"""citation(): how an answer cites a chunk, the same in ingest_check's preview, the search index and the quiz."""
from app.ingestion.contract import Chunk


def citation(chunk: Chunk) -> str:
    """How an answer would cite the chunk: 'pp. 4–5', 'slide 3', '12:40–14:05', 'lines 10–24' or its headings."""
    loc = chunk.loc
    if loc.page is not None:
        return f"pp. {loc.page}–{loc.page_end}" if loc.page_end else f"p. {loc.page}"
    if loc.slide is not None:
        return f"slide {loc.slide}"
    if loc.t_start is not None:
        return f"{_clock(loc.t_start)}–{_clock(loc.t_end if loc.t_end is not None else loc.t_start)}"
    if loc.line_start is not None:
        end = loc.line_end if loc.line_end is not None else loc.line_start
        return f"lines {loc.line_start}–{end}" if end != loc.line_start else f"line {loc.line_start}"
    return " > ".join(chunk.heading_path[1:]) or chunk.heading_path[0]     # DOCX: the heading path is the citation


def _clock(seconds: float) -> str:
    minutes, secs = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"
