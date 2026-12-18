PASSWORD_PROTECTED = "This PDF is password-protected. Please upload an unlocked copy."
TYPE_MISMATCH = "This file's content doesn't match its extension. Please upload the original file."
TOO_LARGE = "This file is larger than the upload limit. Please split it into smaller files."
UNREADABLE = "We couldn't read this file. Check that it opens normally, then upload it again."
NO_TEXT_FILE = "No readable text was found in this file."
PARTIAL = "Part of this file could not be read, so some content may be missing."
GARBLED = "Some text in this file looks garbled; answers from it may be less reliable."
INTERNAL = "Something went wrong while reading this file. Please try again later."
INTERRUPTED = "Processing this file was interrupted (the server restarted). Please try again."
SCANNED_PDF = "This PDF looks like a scan: most of its pages are pictures, not text. Please upload the digital version."
GARBLED_PDF = "The text in most pages of this PDF can't be read correctly. Please upload another copy of the file."
DRAWN_TEXT_PDF = ("The text in this PDF is drawn as shapes, not stored as text, so it can't be read (this can happen "
                  "with \"Print to PDF\"). Please upload the original file or a PDF that keeps its text.")
AUDIO_TOO_LONG = "This recording is too long. Please split it into parts under 3 hours."
NO_SPEECH = "No speech was found in this recording."
AUDIO_LONG = "This is a long recording, so processing it takes a while."
def format_ranges(nums: list[int]) -> str:
    """[3, 7, 8, 9] -> '3, 7 to 9'"""
    groups: list[list[int]] = []
    for n in sorted(set(nums)):
        if groups and n == groups[-1][-1] + 1:
            groups[-1].append(n)
        else:
            groups.append([n])
    return ", ".join(str(g[0]) if len(g) == 1 else f"{g[0]} to {g[-1]}" for g in groups)


def hard_to_read(pages: list[int]) -> str:
    if len(set(pages)) == 1:
        return f"Page {pages[0]} was hard to read; answers from it may be less reliable."
    return f"Pages {format_ranges(pages)} were hard to read; answers from them may be less reliable."


def mostly_pictures(unit_name: str, units: list[int], total: int) -> str:
    """unit_name is plural, like "Pages". For a file most of whose pages hold their text only in pictures."""
    return (f"{len(set(units))} of {total} {unit_name.lower()} ({format_ranges(units)}) are pictures with no readable "
            f"text, so questions about them can't be answered yet.")


def hidden_units(unit_name: str, units: list[int]) -> str:
    """unit_name is plural, like "Slides". Hidden content is left out, so the TA never answers from it."""
    if len(set(units)) == 1:
        return (f"{unit_name.removesuffix('s')} {units[0]} is hidden, so it was left out. Unhide it and upload the "
                f"file again if students should get answers from it.")
    return (f"{unit_name} {format_ranges(units)} are hidden, so they were left out. Unhide them and upload the file "
            f"again if students should get answers from them.")


def no_text_units(unit_name: str, units: list[int]) -> str:
    """unit_name is plural, like "Pages" or "Slides"."""
    if len(set(units)) == 1:
        return f"{unit_name.removesuffix('s')} {units[0]} has no readable text (it may be a picture only)."
    return f"{unit_name} {format_ranges(units)} have no readable text (they may be pictures only)."


def formulas_not_read(not_read: int, sent: int) -> str:
    """Display formulas with stacked parts (fractions, sums) the formula reader could not read: they keep the PDF's
    text. Nothing is missing, so this is a note."""
    if not_read == 1:
        return "1 formula with fractions or sums could not be read exactly; answers about it may be less precise."
    return (f"{not_read} of {sent} formulas with fractions or sums could not be read exactly; answers about them may "
            "be less precise.")


def old_equations(count: int) -> str:
    """Word files only: equations made with Equation Editor 3.0 or MathType are embedded objects, not Word equations,
    so their content is not read and questions about them can't be answered. The teacher can convert them."""
    which, it, them = ("1 equation was", "it", "it") if count == 1 else (f"{count} equations were", "they", "them")
    return (f"{which} made with an old equation editor (Equation Editor 3.0 or MathType), so {it} can't be read and "
            f"questions about {them} can't be answered. Retype {them} with Insert > Equation in Word (or convert "
            f"{them} in MathType), then upload the file again.")
