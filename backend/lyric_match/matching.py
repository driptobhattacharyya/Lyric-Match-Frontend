"""Lenient-but-not-too-lenient answer matching."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

from rapidfuzz import fuzz, process

FUZZY_THRESHOLD = 85
MIN_LENGTH_RATIO = 0.6

_PARENTHETICAL = re.compile(r"\s*[(\[][^)\]]*[)\]]")
_BRACKETS = re.compile(r"[()\[\]]")
_AMPERSAND = re.compile(r"\s*&\s*")
_APOSTROPHES = re.compile(r"['‘’`]")
_NON_ALNUM = re.compile(r"[^\w\s]|_")
_ARTIST_SEPARATORS = re.compile(r"\s+by\s+|\s+[-–—]\s+", re.IGNORECASE)


def normalize(text: str, keep_brackets: bool = False) -> str:
    """Casefolded, accent-free, punctuation-free form. Bracketed parts are
    dropped unless ``keep_brackets`` (then only the bracket characters go);
    "&" reads as "and"."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = _AMPERSAND.sub(" and ", text.casefold())
    text = (_BRACKETS if keep_brackets else _PARENTHETICAL).sub(" ", text)
    text = _APOSTROPHES.sub("", text)
    text = _NON_ALNUM.sub(" ", text)
    return " ".join(text.split())


_DOUBLED = re.compile(r"([a-z])\1+")


def fold_romanised(text: str) -> str:
    """Collapse common spelling variants of romanised Hindi.

    Applied to already-normalised text: w/v, ph/f, q/k, chh/ch, ee/i, oo/u,
    any doubled letter (aa/a, nn/n, ...) and an optional trailing "h"
    ("Chaand"/"Chand", "Kee"/"Ki", "Pyaar"/"Pyar", "Ishq"/"Ishk", "Hai"/"Haih").
    """
    words = []
    for word in text.split():
        word = word.replace("w", "v").replace("ph", "f").replace("q", "k")
        word = word.replace("chh", "ch").replace("ee", "i").replace("oo", "u")
        word = _DOUBLED.sub(r"\1", word)
        if len(word) > 2 and word.endswith("h"):
            word = word[:-1]
        words.append(word)
    return " ".join(words)


def _candidates(guess: str) -> list[str]:
    """The whole guess, plus the title part before every " by " / " - "
    separator ("Stand by Me by Ben E. King" -> "Stand", "Stand by Me")."""
    result = [guess]
    for match in _ARTIST_SEPARATORS.finditer(guess):
        result.append(guess[: match.start()])
    return result


def title_forms(title: str) -> set[str]:
    """Normalised forms a guess may equal: brackets dropped, or kept as words."""
    return {f for f in (normalize(title), normalize(title, keep_brackets=True)) if f}


def _matches(norm: str, target: str) -> bool:
    if norm == target:
        return True
    if len(norm) < max(2, MIN_LENGTH_RATIO * len(target)):
        return False
    return fuzz.ratio(norm, target) >= FUZZY_THRESHOLD


def _fold_all(forms: Iterable[str]) -> set[str]:
    return {fold_romanised(f) for f in forms}


def is_correct(guess: str, title: str, language: str = "en") -> bool:
    """Whether ``guess`` names ``title`` (no knowledge of other titles).
    Hindi titles also match spelling variants."""
    targets = title_forms(title)
    if not targets:
        return False
    folded = _fold_all(targets) if language == "hi" else set()
    for candidate in _candidates(guess):
        norm = normalize(candidate)
        if not norm:
            continue
        if any(_matches(norm, t) for t in targets):
            return True
        if folded and any(_matches(fold_romanised(norm), t) for t in folded):
            return True
    return False


class TitleIndex:
    """Same-language catalogue titles, so a guess is only accepted for the
    title it is closest to (audit-backend H2): "Lose Yourself" never counts
    for "Love Yourself", and "Stand by Me" never for "Stan"."""

    def __init__(self, titles: Iterable[tuple[str, str]]):
        self._forms: dict[str, dict[str, set[str]]] = {}
        for title, language in titles:
            forms = self._forms.setdefault(language, {})
            for form in title_forms(title):
                forms.setdefault(form, set()).add(title)
                if language == "hi":
                    forms.setdefault(fold_romanised(form), set()).add(title)
        self._choices = {lang: list(forms) for lang, forms in self._forms.items()}

    def _other_title_named(self, norms: list[str], title: str, language: str) -> bool:
        forms = self._forms.get(language, {})
        for norm in norms:
            keys = [norm, fold_romanised(norm)] if language == "hi" else [norm]
            for key in keys:
                owners = forms.get(key, set())
                if owners and title not in owners:
                    return True
        return False

    def _best_is(self, norm: str, title: str, language: str) -> bool:
        """The answer is (one of) the closest catalogue titles to ``norm``."""
        choices = self._choices.get(language)
        if not choices:
            return True
        targets = title_forms(title)
        if language == "hi":
            targets |= _fold_all(targets)
            queries = {norm, fold_romanised(norm)}
        else:
            queries = {norm}
        own = max(fuzz.ratio(q, t) for q in queries for t in targets)
        forms = self._forms[language]
        for query in queries:
            for form, _score, _ in process.extract(
                query, choices, scorer=fuzz.ratio, limit=5, score_cutoff=own + 0.001
            ):
                if title not in forms[form]:
                    return False
        return True

    def is_correct(self, guess: str, title: str, language: str) -> bool:
        if not is_correct(guess, title, language):
            return False
        norms = [n for n in (normalize(c) for c in _candidates(guess)) if n]
        targets = title_forms(title)
        folded = _fold_all(targets) if language == "hi" else set()
        if any(n in targets or (folded and fold_romanised(n) in folded) for n in norms):
            return True  # names the answer exactly
        if self._other_title_named(norms, title, language):
            return False  # names a different song exactly
        return any(
            any(_matches(n, t) for t in targets | folded) and self._best_is(n, title, language)
            for n in norms
        )
