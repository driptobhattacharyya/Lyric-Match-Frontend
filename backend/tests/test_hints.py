import pytest
from conftest import FIXTURE_CATALOG

from lyric_match.hints import hide_title, letters_hint, title_mask
from lyric_match.songs import read_catalog

RAW_SONGS = [
    (e["title"], e["artist"]) for r in read_catalog(FIXTURE_CATALOG)[1] for e in r.entries
] + [("Shake It Off", "x"), ("Don't Start Now", "x"), ("Pal", "x"), ("Tum Hi Ho", "x")]


def revealed(mask):
    return {i for i, ch in enumerate(mask) if ch != "_"}


def test_title_mask():
    assert title_mask("Shake It Off") == "_____ __ ___"
    assert title_mask("Don't Start Now") == "___'_ _____ ___"
    assert title_mask("Anti-Hero") == "____-____"


def test_level_one_reveals_first_letters():
    assert letters_hint("Shake It Off", "tok", 1) == "S____ I_ O__"
    assert letters_hint("Don't Start Now", "tok", 1) == "D__'_ S____ N__"


@pytest.mark.parametrize(("title", "_artist"), RAW_SONGS)
def test_levels_are_supersets_and_never_reveal_everything(title, _artist):
    masks = [letters_hint(title, "some-token", level) for level in (1, 2, 3)]
    sets = [revealed(m) for m in masks]
    assert sets[0] <= sets[1] <= sets[2]
    assert "_" in masks[2]
    for mask in masks:
        assert len(mask) == len(title)
        assert all(m == "_" or m == t for m, t in zip(mask, title, strict=True))


def test_deterministic_per_token_and_fractions():
    title = "Something Just Like This"
    letters = sum(ch.isalnum() for ch in title)
    assert letters_hint(title, "t1", 2) == letters_hint(title, "t1", 2)
    l2 = revealed(letters_hint(title, "t1", 2)) - {i for i, c in enumerate(title) if c == " "}
    l3 = revealed(letters_hint(title, "t1", 3)) - {i for i, c in enumerate(title) if c == " "}
    assert len(l2) == round(0.4 * letters)
    assert len(l3) == round(0.6 * letters)


@pytest.mark.parametrize("title", ["T.N.T.", "Y.M.C.A.", "D-I-V-O-R-C-E", "Roar", "Try", "7 Rings"])
def test_every_level_adds_a_letter_but_never_all(title):
    """audit-backend M6: level 1 never shows the whole title, and each level
    shows at least one more character while one is still hidden."""
    letters = sum(ch.isalnum() for ch in title)
    counts = [len(revealed(letters_hint(title, "seed", level))) for level in (1, 2, 3)]
    counts = [c - (len(title) - letters) for c in counts]  # punctuation is always shown
    assert counts[-1] < letters
    for before, after in zip(counts, counts[1:], strict=False):
        assert after == letters - 1 or after > before


def test_curly_apostrophe_is_inside_a_word():
    assert letters_hint("Don’t Stop", "tok", 1) == "D__’_ S___"


def test_real_catalogue_hint_levels():
    from lyric_match.config import DEFAULT_CATALOG_DIR

    _, reports = read_catalog(DEFAULT_CATALOG_DIR)
    for title in {e["title"] for r in reports for e in r.entries}:
        letters = {i for i, ch in enumerate(title) if ch.isalnum()}
        shown = [revealed(letters_hint(title, "seed", level)) & letters for level in (1, 2, 3)]
        assert len(shown[2]) < len(letters), title
        for before, after in zip(shown, shown[1:], strict=False):
            assert before < after or len(after) == len(letters) - 1, title


@pytest.mark.parametrize(
    ("lyrics", "title", "expected"),
    [
        ("we got bad blood\nmad love", "Bad Blood", "we got ___ _____\nmad love"),
        ("I SHAKE it-off", "Shake It Off", "I _____ __-___"),
        ("all the single ladies", "Single Ladies (Put a Ring on It)", "all the ______ ______"),
        ("badblood and unbad blood", "Bad Blood", "badblood and unbad blood"),
        ("try and try again", "Try", "try and try again"),
        ("tum hi ho\nmeri aashiqui", "Tum Hi Ho", "___ __ __\nmeri aashiqui"),
    ],
)
def test_hide_title(lyrics, title, expected):
    assert hide_title(lyrics, title) == expected
