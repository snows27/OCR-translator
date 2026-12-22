"""Decide when a subtitle line is new and finished, from repeated OCR readings.
Works on the text, not the picture, so a moving game background does not matter."""
import difflib
import re

WORD = re.compile(r"""^["'“‘(\[<-]*([A-Za-z]+(?:['’-][A-Za-z]+)*)[.,!?…:;"'”’)\]>-]*$""")
NUMBER = re.compile(r"^[$#]?\d[\d.,:%]*[.,!?…:;]*$")
SAME = 0.85  # similarity above this = same line, only OCR noise differs


def _good(token: str) -> bool:
    if NUMBER.match(token):
        return True
    m = WORD.match(token)
    if not m:
        return False
    w = m.group(1)
    if re.search(r"[A-Z]{2,}[a-z]", w) or (re.search(r"[a-z][A-Z]", w) and not re.match(r"(Mc|Mac|De|La|O['’])[A-Z]", w)):
        return False  # "HOId", "eaSt": misread letters
    if len(w) == 1:
        return w in "aAIO"
    return bool(re.search(r"[aeiouyAEIOUY]", w)) or w.isupper() or w.lower() in ("mr", "mrs", "dr", "hmm", "shh", "st")


def score(text: str) -> int:
    """Letters in real-looking words minus letters in junk and stray marks."""
    return (sum(len(t) if _good(t) else -len(t) for t in text.split())
            - 2 * len(re.findall(r"(?:^|\s)['(\[<]|['’)\]>](?=\s|$)|[a-z]\. (?=[a-z])", text)))


def clean(text: str) -> str:
    """Drop junk at both ends (bits of background read as letters)."""
    tokens = text.split()
    keep = lambda t: _good(t) or bool(re.fullmatch(r"[-–—.…!?]+", t))
    while tokens and not keep(tokens[0]):
        tokens.pop(0)
    while tokens and not keep(tokens[-1]):
        tokens.pop()
    return " ".join(tokens)


def best(readings) -> str:
    """Pick the most believable reading of one frame; "" when none looks like text."""
    text = max((clean(r) for r in readings), key=score, default="")
    return text if score(text) >= 2 else ""


def ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a.lower(), b.lower(), autojunk=False).ratio()


def letters(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", text)


def grown(old: str, new: str) -> bool:
    """new = old plus more letters at the end (typewriter effect). Stray marks do not count."""
    old, new = letters(old), letters(new)
    return len(new) >= len(old) + 2 and ratio(old, new[:len(old)]) > 0.9


def same_line(a: str, b: str) -> bool:
    if grown(a, b) or re.findall(r"\d+", a) != re.findall(r"\d+", b):
        return False
    return ratio(letters(a), letters(b)) >= SAME


class SubtitleTracker:
    MAX_WAIT = 1.5  # s: noisy reading that never settles -> use the best guess
    GONE = 0.7      # s without text -> subtitle disappeared

    def __init__(self):
        self.shown = ""
        self.group = []         # readings of the line now on screen
        self.since = 0.0        # when the group started
        self.steady = 0.0       # when it last changed or grew
        self.empty_since = None

    def feed(self, readings, now: float, stable: float = 0.3):
        """Returns a new line to translate, "" when the subtitle is gone, or None for no change."""
        text = best(readings)
        if not text:
            if self.empty_since is None:
                self.empty_since = now
            if now - self.empty_since >= self.GONE:
                self.group = []
                if self.shown:
                    self.shown = ""
                    return ""
            return None
        self.empty_since = None

        if self.group and grown(self.group[-1], text):
            self.group, self.steady = [text], now  # still typing; keep self.since
            return None
        if not self.group or ratio(self.group[-1], text) < 0.6:
            self.group, self.since, self.steady = [text], now, now
            return None
        if not same_line(self.group[-1], text):
            self.steady = now
        self.group = (self.group + [text])[-8:]

        settled = now - self.steady >= stable
        if not settled and now - self.since < self.MAX_WAIT:
            return None
        if not settled and self.group[-2:] and grown(self.group[-2], text):
            return None
        # the reading most like all the others wins; ties go to the cleaner one
        line = max(self.group, key=lambda t: sum(ratio(t, o) for o in self.group) / len(self.group)
                   + 0.5 * score(t) / len(t))
        if self.shown and same_line(self.shown, line):
            return None
        self.shown = line
        return line
