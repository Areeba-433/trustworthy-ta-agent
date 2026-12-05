"""chunk_sections(): the shared chunker for structured documents (PDF, DOCX, PPTX and Markdown).

1. Blocks are grouped into sections: a heading, or a change of section_key, starts a new section.
2. A block longer than MAX_CHUNK_TOKENS is cut first (split_to_fit): between sentences, code lines or table rows.
3. Each section's blocks are packed, in order, into chunks of up to `target` tokens. A block is never cut to fill
   a chunk: one that does not fit starts the next chunk.
4. A last chunk under `minimum` tokens joins the chunk before it in the same section, if the two fit the limit.
With join_intros=True (books), a short introduction joins what it introduces, as a chunk of its own it is too small
to answer anything:
- a whole section under `minimum` tokens that is followed by its first subsection joins that subsection, under the
  subsection's heading path ("This chapter covers ..." and the chapter's first section);
- a chunk under `minimum` tokens joins the next chunk of its section, if the two fit the limit ("Here's the
  listing:" and the listing that did not fit next to it).
With share_figures=True (PDF), a figure that ends a chunk is also put at the start of the next chunk of its section
when that chunk starts on the figure's page. A [Figure] or a caption is a few tokens, so it always fits at the end of
the chunk being packed, while the paragraph after it often does not: the break then falls between a screenshot and
the text under it that explains it ("This screenshot shows ..."), and an answer from that text would show the wrong
picture. Which side a figure belongs to differs from document to document (and inside one), so it goes to both.
With name_pieces=True (PDF), the later pieces of a listing cut in pieces start with a line naming the listing,
"// shapes.cpp (continued)", taken from the listing's own first line, so a piece from the middle still says which
program it is part of. A listing whose first line names no file gets no such line.
With join_listings=True (PDF), a code listing that page breaks cut is chunked as one listing: a code block that
comes right after a code block of its section and starts on the next page goes on with it, unless it starts with a
comment naming its file ("// parts.cpp"; in the OOP book that held for 278 of 279 page breaks), or belongs to another
figure. Its parts are joined line to line, so a listing up to the limit stays whole and a longer one is cut between
lines like any long block; but each part stays a block, on its own page, so each piece of the listing cites the pages
of its own lines, not the whole listing's (the OOP book's landlord.cpp runs over pages 857 to 867, and each of its 13
chunks cited all eleven).
Headings add no text: the heading path already travels with every chunk and is embedded with it. A file with
nothing but headings (an outline, a list of topics) would then get no chunk at all, and its upload would fail: there
the headings are the content, so they become one chunk, a heading per line, under the file's title.
Every chunk lists the figures of its blocks (figure_ids), so a figure is never lost between blocks and chunks.
"""
import re
from collections.abc import Callable, Hashable, Iterator

from app.ingestion.chunking.base import Draft, TokenCounter, merge_locations
from app.ingestion.chunking.split import split_to_fit
from app.ingestion.chunking.tokens import count_tokens
from app.ingestion.contract import MAX_CHUNK_TOKENS, Block, Location, ParsedDocument

TARGET_TOKENS = 384         # starting values from the plan; the evaluation questions decide whether they move
MIN_TOKENS = 64
SEPARATOR = "\n\n"          # between the blocks of one chunk
_JOIN_ALLOWANCE = 2         # tokens a separator may add between joined blocks (finish() checks the exact count)
# a listing's first line naming its file: "// shapes.cpp", "# plot.py", "/* sort.c */", "-- query.sql"
_FILE_COMMENT = re.compile(r"[ \t]*(//|#|/\*|--)[ \t]*([\w.-]+\.\w{1,4})\b")


def by_heading_path(block: Block) -> Hashable:
    return tuple(block.heading_path)


def by_slide(block: Block) -> Hashable:
    return block.loc.slide


def chunk_sections(doc: ParsedDocument, *, section_key: Callable[[Block], Hashable] = by_heading_path,
                   target: int = TARGET_TOKENS, minimum: int = MIN_TOKENS,
                   count: TokenCounter = count_tokens, join_intros: bool = False, share_figures: bool = False,
                   name_pieces: bool = False, join_listings: bool = False) -> list[Draft]:
    if doc.quality.status == "failed":
        raise ValueError("a failed document has no blocks to chunk")
    sections = list(_sections(doc.blocks, section_key))
    if join_intros:
        sections = _join_intros(sections, minimum, count)
    drafts: list[Draft] = []
    for section in sections:
        units = _listings(section) if join_listings else [[block] for block in section]
        pieces = [piece for unit in units for piece in _fit(unit, target, count, name_pieces)]
        section_drafts = _pack(pieces, target, count)
        if join_intros:
            _join_small_leads(section_drafts, minimum, count)
        _join_small_tail(section_drafts, minimum, count)
        if share_figures:
            _share_figures(section_drafts, section, count)
        drafts.extend(section_drafts)
    return drafts or _headings_only(doc, target, count)


def _headings_only(doc: ParsedDocument, target: int, count: TokenCounter) -> list[Draft]:
    """The chunk of a file that has headings and nothing else: its headings, one per line, cut like any long block
    when they do not fit. No headings: no chunk."""
    headings = [b for b in doc.blocks if b.kind == "heading"]
    if not headings:
        return []
    text = "\n".join(b.text for b in headings)
    pieces = [text] if count(text) <= MAX_CHUNK_TOKENS else split_to_fit(text, "paragraph", target, count)
    loc = merge_locations([b.loc for b in headings])
    return [Draft(text=piece, heading_path=[doc.title], loc=loc, kinds=["heading"],
                  block_seqs=[b.seq for b in headings]) for piece in pieces]


def _sections(blocks: list[Block], key: Callable[[Block], Hashable]) -> Iterator[list[Block]]:
    section: list[Block] = []
    current: Hashable = object()                  # equal to no real key, so the first block opens a section
    for block in blocks:
        block_key = key(block)
        if block.kind == "heading" or block_key != current:
            if section:
                yield section
            section, current = [], block_key
        if block.kind != "heading":
            section.append(block)
    if section:
        yield section


def _join_intros(sections: list[list[Block]], minimum: int, count: TokenCounter) -> list[list[Block]]:
    """Each section under `minimum` tokens joins the next section when that one is its subsection (its heading path
    goes on from this one's); the joined blocks take the subsection's heading path, which holds both headings.
    Joined sections can join again: a short chapter introduction, then a short section introduction."""
    joined: list[list[Block]] = []
    carried: list[Block] = []
    for section, following in zip(sections, sections[1:] + [[]]):
        path = section[0].heading_path
        section = [block.model_copy(update={"heading_path": path}) for block in carried] + section
        carried = []
        if following and _goes_on(following[0].heading_path, path) \
                and count(SEPARATOR.join(block.text for block in section)) < minimum:
            carried = section
        else:
            joined.append(section)
    return joined


def _goes_on(path: list[str], parent: list[str]) -> bool:
    return len(path) > len(parent) and path[:len(parent)] == parent


# a piece of a chunk: the blocks it holds text of, its text, and where it stands
_Piece = tuple[list[Block], str, Location]


def _listings(section: list[Block]) -> list[list[Block]]:
    """The section's blocks in units: the parts of a listing that page breaks cut make one, any other block its own."""
    units: list[list[Block]] = []
    for block in section:
        if units and _continues_listing(units[-1][-1], block):
            units[-1].append(block)
        else:
            units.append([block])
    return units


def _continues_listing(before: Block, block: Block) -> bool:
    """`block` goes on with the listing `before` ends: code right after it, in its section, on the next page."""
    end = before.loc.page_end or before.loc.page
    return (before.kind == block.kind == "code" and block.seq == before.seq + 1 and end is not None
            and block.loc.page == end + 1 and before.heading_path == block.heading_path
            and before.figure_id == block.figure_id and not _FILE_COMMENT.match(block.text.lstrip()))


def _fit(unit: list[Block], target: int, count: TokenCounter, name_pieces: bool = False) -> list[_Piece]:
    """The unit (a block, or the parts of a listing) in pieces of at most the limit, each with the blocks whose
    lines it holds and their place."""
    text = "\n".join(block.text for block in unit)
    if count(text) <= MAX_CHUNK_TOKENS:
        return [(unit, text, _place(unit))]       # up to the limit, a block or a listing stays whole
    parts = split_to_fit(text, unit[0].kind, target, count)
    holders = _holders(unit, parts) if len(unit) > 1 else [unit] * len(parts)
    label = _continued(text) if name_pieces and unit[0].kind == "code" else None
    texts = parts[:1] + [f"{label}\n{part}" for part in parts[1:]] if label else parts
    return [(held, piece, _place(held)) for held, piece in zip(holders, texts)]


def _place(blocks: list[Block]) -> Location:
    return blocks[0].loc if len(blocks) == 1 else merge_locations([b.loc for b in blocks])


def _holders(unit: list[Block], parts: list[str]) -> list[list[Block]]:
    """For each part of the unit's joined text, the blocks whose lines it holds. A block of blank lines only (no
    part holds a line of it) goes with the part before it."""
    starts, line = [], 0
    for block in unit:                            # the first line of each block in the joined text
        starts.append(line)
        line += block.text.count("\n") + 1
    holders: list[list[Block]] = []
    for first, last in _line_ranges("\n".join(b.text for b in unit), parts):
        holders.append([block for block, start, end in zip(unit, starts, starts[1:] + [line])
                        if start <= last and end > first])
    for n, block in enumerate(unit):
        if not any(block in held for held in holders):
            before = [held for held in holders if held and unit.index(held[0]) <= n]
            (before[-1] if before else holders[0]).append(block)
    return [sorted(held, key=unit.index) for held in holders]


def _line_ranges(text: str, parts: list[str]) -> list[tuple[int, int]]:
    """The (first, last) line of `text`, counted from 0, that each part holds. split_to_fit() keeps the lines in
    order and only drops blank ones, so the lines are walked once, side by side with the parts, as the code chunker
    walks them; a line's text is never searched for ("   }" is on many lines). A line longer than the limit may be
    cut, and then the next part goes on in it."""
    source = text.split("\n")
    i = 0                                         # the next line of `text` to match
    ranges: list[tuple[int, int]] = []
    for part in parts:
        first = last = None
        for piece_line in (line for line in part.split("\n") if line.strip()):
            while i < len(source) - 1 and not source[i].strip():
                i += 1                            # a blank line the split dropped
            j = min(i, len(source) - 1)
            first = j if first is None else first
            last = j
            whole = piece_line == source[j] or source[j].rstrip().endswith(piece_line.rstrip())
            i = j + 1 if whole else j
        here = min(i, len(source) - 1)
        ranges.append((here, here) if first is None or last is None else (first, last))
    return ranges


def _continued(listing: str) -> str | None:
    """The line that starts a later piece of `listing`: "// shapes.cpp (continued)", in the listing's own comment
    style; None when its first line names no file."""
    found = _FILE_COMMENT.match(listing.lstrip("\n").split("\n", 1)[0])
    if found is None:
        return None
    marker, name = found.groups()
    return f"/* {name} (continued) */" if marker == "/*" else f"{marker} {name} (continued)"


def _pack(pieces: list[_Piece], target: int, count: TokenCounter) -> list[Draft]:
    drafts: list[Draft] = []
    current: list[_Piece] = []
    size = 0
    for piece in pieces:
        tokens = count(piece[1])
        if current and size + _JOIN_ALLOWANCE + tokens > target:
            drafts.append(_draft(current))
            current, size = [], 0
        size += tokens + (_JOIN_ALLOWANCE if current else 0)
        current.append(piece)
    if current:
        drafts.append(_draft(current))
    return drafts


def _draft(pieces: list[_Piece]) -> Draft:
    blocks = [block for held, _, _ in pieces for block in held]
    return Draft(
        text=SEPARATOR.join(text for _, text, _ in pieces),
        heading_path=list(blocks[0].heading_path),
        loc=merge_locations([loc for _, _, loc in pieces]),
        kinds=list(dict.fromkeys(b.kind for b in blocks)),        # in order, without repeats
        block_seqs=list(dict.fromkeys(b.seq for b in blocks)),
        figure_ids=list(dict.fromkeys(b.figure_id for b in blocks if b.figure_id)),
    )


def _join_small_leads(drafts: list[Draft], minimum: int, count: TokenCounter) -> None:
    """Each chunk under `minimum` tokens, but the last, joins the chunk after it, if the two fit the limit."""
    n = 0
    while n < len(drafts) - 1:
        if count(drafts[n].text) < minimum:
            joined = _merged(drafts[n], drafts[n + 1])
            if count(joined.text) <= MAX_CHUNK_TOKENS:
                drafts[n:n + 2] = [joined]
                continue
        n += 1


def _join_small_tail(drafts: list[Draft], minimum: int, count: TokenCounter) -> None:
    if len(drafts) < 2 or count(drafts[-1].text) >= minimum:
        return
    joined = _merged(drafts[-2], drafts[-1])
    if count(joined.text) <= MAX_CHUNK_TOKENS:
        drafts[-2:] = [joined]


def _share_figures(drafts: list[Draft], section: list[Block], count: TokenCounter) -> None:
    """A figure that ends a chunk also starts the next chunk of the section when that chunk starts on the figure's
    page, if the two still fit the limit. The figure is every block of it at the end of the chunk: its [Figure], or
    its words and caption. Not when the next chunk starts with the same figure (its words go on there), and not when
    the chunk is nothing but the figure (it already is the figure's own chunk: a slide whose picture holds rows of numbers)."""
    by_seq = {block.seq: block for block in section}
    for n in range(len(drafts) - 1):
        before, after = drafts[n], drafts[n + 1]
        last, first = by_seq[before.block_seqs[-1]], by_seq[after.block_seqs[0]]
        if not last.figure_id or first.figure_id == last.figure_id \
                or first.loc.page is None or first.loc.page != (last.loc.page_end or last.loc.page):
            continue
        shared: list[Block] = []
        for seq in reversed(before.block_seqs):
            if by_seq[seq].figure_id != last.figure_id:
                break
            shared.insert(0, by_seq[seq])
        shared_text = SEPARATOR.join(block.text for block in shared)
        if len(shared) == len(before.block_seqs) or not before.text.endswith(shared_text):
            continue                               # the chunk is only the figure, or holds only a piece of it
        text = shared_text + SEPARATOR + after.text
        if count(text) > MAX_CHUNK_TOKENS:
            continue
        drafts[n + 1] = Draft(text=text, heading_path=after.heading_path,
                              loc=merge_locations([block.loc for block in shared] + [after.loc]),
                              kinds=list(dict.fromkeys([block.kind for block in shared] + after.kinds)),
                              block_seqs=list(dict.fromkeys([block.seq for block in shared] + after.block_seqs)),
                              figure_ids=list(dict.fromkeys([last.figure_id] + after.figure_ids)))


def _merged(before: Draft, after: Draft) -> Draft:
    return Draft(text=before.text + SEPARATOR + after.text, heading_path=before.heading_path,
                 loc=merge_locations([before.loc, after.loc]),
                 kinds=list(dict.fromkeys(before.kinds + after.kinds)),
                 block_seqs=list(dict.fromkeys(before.block_seqs + after.block_seqs)),
                 figure_ids=list(dict.fromkeys(before.figure_ids + after.figure_ids)))
