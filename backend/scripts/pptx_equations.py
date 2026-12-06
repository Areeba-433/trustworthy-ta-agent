"""Step 0 of the formulas plan: count a deck's equations, in every form a deck can hold them, numbers only.

    python -m scripts.pptx_equations <deck.pptx or a folder of decks> [--sheet <picture.png>]

One row per deck, named by the first 12 characters of its SHA-256 (never its file name), so the output can be
pasted into the PDF Testing Log or a pull request. Columns:
- equation text boxes: text boxes inside mc:AlternateContent holding at least one equation (a14:m), the shapes
  python-pptx and Docling skip, so the audit lists them as "skipped:alternate content (equation)";
- equation only / words + equation: their paragraphs, by whether the paragraph also has words;
- equations: m:oMath elements in those paragraphs;
- equation objects: old Equation Editor or MathType objects (an OLE object whose progId starts "Equation.");
- formula pictures: pictures that look like a line of formula (an estimate, see below), which reach the chunks
  only as a "[Figure]" block;
- other hidden text boxes: text boxes inside mc:AlternateContent with no equation;
- other embedded objects: OLE objects that are not equations.

A formula picture is a picture at most 0.6 inch high, at least three times as wide as high and wider than an icon
(48 points), whose ink (its non-background pixels) covers 2% to 60% of it: a line of symbols on a plain background.
A coloured bar or a full photo is left out. It is an estimate: --sheet writes the counted pictures side by side, to
check by eye. That picture shows slide content, so keep it outside the repo and do not paste it anywhere.
Hidden slides are counted too. The deck is read as a zip; nothing is converted.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import posixpath
import re
import sys
import zipfile
from collections import Counter
from pathlib import Path

from lxml import etree
from PIL import Image, ImageDraw

NS = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    "a14": "http://schemas.microsoft.com/office/drawing/2010/main",
    "m": "http://schemas.openxmlformats.org/officeDocument/2006/math",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
}
SLIDE = re.compile(r"ppt/slides/slide(\d+)\.xml$")
COLUMNS = ["equation text boxes", "equation only", "words + equation", "equations", "equation objects",
           "formula pictures", "other hidden text boxes", "other embedded objects"]
EMU_PER_INCH = 914400
MAX_HEIGHT = 0.6 * EMU_PER_INCH     # a line of formula
MIN_WIDTH = 48 * 12700              # wider than an icon (48 points)
WIDE = 3                            # width at least this many times the height
INK = (0.02, 0.6)                   # share of the picture's pixels that are not background


def count(path: Path) -> tuple[Counter, list[tuple[int, Image.Image]]]:
    """The counts, and each formula picture with its slide number as the deck shows it (for --sheet)."""
    found: Counter = Counter()
    pictures: list[tuple[int, Image.Image]] = []
    with zipfile.ZipFile(path) as package:
        names = set(package.namelist())
        order = _slide_order(package, names)
        for name in sorted((n for n in names if SLIDE.match(n)), key=lambda n: order.get(n, 10_000)):
            root = etree.fromstring(package.read(name))
            for shape in root.xpath("//mc:AlternateContent/mc:Choice//p:sp", namespaces=NS):
                with_math = [p for p in shape.xpath("./p:txBody/a:p", namespaces=NS)
                             if p.xpath("./a14:m", namespaces=NS)]
                if not with_math:
                    found["other hidden text boxes"] += 1
                    continue
                found["equation text boxes"] += 1
                for p in with_math:
                    words = "".join(p.xpath("./a:r//a:t/text()", namespaces=NS)).strip()
                    found["words + equation" if words else "equation only"] += 1
                    found["equations"] += len(p.xpath("./a14:m//m:oMath", namespaces=NS))
            for prog_id in root.xpath("//p:oleObj[not(ancestor::mc:Fallback)]/@progId", namespaces=NS):
                equation = prog_id.lower().startswith("equation.")
                found["equation objects" if equation else "other embedded objects"] += 1
            targets = _targets(package, names, name)
            for pic in root.xpath("//p:pic[not(ancestor::mc:Fallback)]", namespaces=NS):
                image = _formula_picture(pic, package, targets)
                if image is not None:
                    found["formula pictures"] += 1
                    pictures.append((order.get(name, 0), image))
    return found, pictures


def _slide_order(package: zipfile.ZipFile, names: set[str]) -> dict[str, int]:
    """Each slide part's number as the deck shows it (presentation.xml's list), which can differ from its file
    name in a deck that was edited by a program."""
    if "ppt/presentation.xml" not in names:
        return {}
    targets = _targets(package, names, "ppt/presentation.xml")
    root = etree.fromstring(package.read("ppt/presentation.xml"))
    ids = root.findall("p:sldIdLst/p:sldId", NS)
    return {targets.get(s.get(f"{{{NS['r']}}}id"), ""): number for number, s in enumerate(ids, start=1)}


def _targets(package: zipfile.ZipFile, names: set[str], slide: str) -> dict[str, str]:
    """A slide's relationship ids and the package parts they point to."""
    rels = posixpath.join(posixpath.dirname(slide), "_rels", posixpath.basename(slide) + ".rels")
    if rels not in names:
        return {}
    root = etree.fromstring(package.read(rels))
    folder = posixpath.dirname(slide)
    return {r.get("Id"): posixpath.normpath(posixpath.join(folder, r.get("Target", "")))
            for r in root.iterfind("rel:Relationship", NS) if r.get("TargetMode") != "External"}


def _formula_picture(pic, package: zipfile.ZipFile, targets: dict[str, str]) -> Image.Image | None:
    size = pic.find("./p:spPr/a:xfrm/a:ext", NS)
    blip = pic.find(".//a:blip", NS)
    if size is None or blip is None:
        return None
    width, height = int(size.get("cx", "0")), int(size.get("cy", "0"))
    if not (0 < height <= MAX_HEIGHT and width >= WIDE * height and width >= MIN_WIDTH):
        return None
    part = targets.get(blip.get(f"{{{NS['r']}}}embed", ""))
    try:
        image = Image.open(io.BytesIO(package.read(part))).convert("RGBA") if part else None
    except (KeyError, OSError):
        return None                                  # a missing part or a format Pillow cannot open (EMF, WMF)
    return image if image is not None and INK[0] <= _ink(image) <= INK[1] else None


def _ink(image: Image.Image) -> float:
    """Share of pixels that are not background: opaque ones on a see-through picture, else those far from the
    commonest colour (a formula on white, or a plain bar)."""
    small = image.copy()
    small.thumbnail((400, 400))
    alpha = small.getchannel("A").histogram()
    pixels = small.width * small.height
    if sum(alpha[:128]) >= 0.3 * pixels:                                 # a see-through background
        return sum(alpha[128:]) / pixels
    rgb = small.convert("RGB")
    background = max(rgb.getcolors(pixels) or [(0, (255, 255, 255))])[1]
    far = sum(n for n, colour in rgb.getcolors(pixels) or []
              if sum(abs(a - b) for a, b in zip(colour, background)) > 96)
    return far / pixels


def _sheet(pictures: list[tuple[str, int, Image.Image]], out: Path) -> None:
    """The counted formula pictures one under another, each labelled with its deck's hash and slide number."""
    rows = []
    for sha, slide, image in pictures:
        flat = Image.new("RGBA", image.size, (215, 215, 215, 255))   # grey, so white formulas show
        flat.alpha_composite(image)
        if flat.height > 80:
            flat = flat.resize((max(1, flat.width * 80 // flat.height), 80))
        rows.append((f"{sha} s{slide}", flat.convert("RGB")))
    width = max([r[1].width for r in rows] + [200]) + 150
    sheet = Image.new("RGB", (width, sum(r[1].height + 12 for r in rows) + 12), (215, 215, 215))
    draw, y = ImageDraw.Draw(sheet), 6
    for label, image in rows:
        draw.text((4, y + 2), label, fill=(200, 0, 0))
        sheet.paste(image, (146, y))
        y += image.height + 12
    sheet.save(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Equations in PowerPoint decks (numbers only).")
    parser.add_argument("target", type=Path, help="a .pptx file or a folder of them")
    parser.add_argument("--sheet", type=Path, help="write the formula pictures here, to check by eye (keep it "
                                                   "outside the repo)")
    args = parser.parse_args(argv)
    decks = (sorted(p for p in args.target.glob("*.pptx") if not p.name.startswith("~$"))   # PowerPoint's lock file
             if args.target.is_dir() else [args.target])
    if not decks or not all(p.is_file() for p in decks):
        parser.error("give a .pptx file or a folder holding some")
    print("deck         | " + " | ".join(COLUMNS))
    total: Counter = Counter()
    seen: list[tuple[str, int, Image.Image]] = []
    for path in decks:
        sha = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
        try:
            found, pictures = count(path)
        except (zipfile.BadZipFile, etree.XMLSyntaxError) as exc:
            print(f"{sha} | not read ({type(exc).__name__})")
            continue
        total.update(found)
        seen += [(sha, slide, image) for slide, image in pictures]
        print(f"{sha} | " + " | ".join(str(found[c]) for c in COLUMNS))
    print("total        | " + " | ".join(str(total[c]) for c in COLUMNS))
    if args.sheet and seen:
        _sheet(seen, args.sheet)
        print(f"formula pictures written for an eye check: {len(seen)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())