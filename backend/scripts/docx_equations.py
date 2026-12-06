"""Count a Word file's equations: python -m scripts.docx_equations FILE.docx [FILE.docx | FOLDER ...]

A folder means every .docx inside it, subfolders included."""
import sys
import zipfile
from pathlib import Path

from lxml import etree

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
M = "http://schemas.openxmlformats.org/officeDocument/2006/math"
O = "urn:schemas-microsoft-com:office:office"
P, OMATH, T, ALIGN = f"{{{W}}}p", f"{{{M}}}oMath", f"{{{W}}}t", f"{{{W}}}vertAlign"


def own(paragraph, tag):
    """Elements whose nearest paragraph is this one (not one in a text box inside it)."""
    return [e for e in paragraph.iter(tag) if next(e.iterancestors(P)) is paragraph]


def count(path: Path) -> dict[str, int]:
    with zipfile.ZipFile(path) as package:
        root = etree.fromstring(package.read("word/document.xml"))
        pictures = sum(n.lower().endswith((".wmf", ".emf")) for n in package.namelist())
    found = {"display": 0, "inline": 0, "inline with sup/sub": 0}
    for paragraph in root.iter(P):
        maths = [m for m in own(paragraph, OMATH) if not any(True for _ in m.iterancestors(OMATH))]
        if not maths:
            continue
        words = "".join(t.text or "" for t in own(paragraph, T)).strip()
        found["inline" if words else "display"] += len(maths)
        if words and own(paragraph, ALIGN):
            found["inline with sup/sub"] += 1
    progs = [p.lower() for p in root.xpath("//o:OLEObject/@ProgID", namespaces={"o": O})]
    found["equation objects"] = sum(p.startswith("equation.") for p in progs)  # Equation.3, Equation.DSMT4
    found["wmf/emf pictures"] = pictures
    return found


def files(names: list[str]) -> list[Path]:
    found = []
    for name in names:
        path = Path(name)
        if path.is_dir():
            found += sorted(p for p in path.rglob("*.docx") if not p.name.startswith("~$"))   # ~$ = Word's lock files
        else:
            found.append(path)
    return found


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    for path in files(sys.argv[1:]):
        if not path.exists():
            print(path, "not found: check the path")
            continue
        try:
            print(path.name, count(path))
        except (zipfile.BadZipFile, KeyError, etree.XMLSyntaxError) as error:   # broken or not a Word file
            print(path.name, f"cannot read: {type(error).__name__}")
