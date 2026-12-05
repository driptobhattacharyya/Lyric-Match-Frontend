"""Print a JSON map songId -> {title, artist} for the e2e answer oracle.

With FAKE_LLM=1 the backend's placeholder lyrics contain the opaque song id,
so the tests can look the right answer up here. The ids are HMACs keyed by
SECRET_KEY, so this must run with the same SECRET_KEY as the backend.

Usage: SECRET_KEY=e2e-secret python helpers/oracle.py   (cwd anywhere)
"""

import json
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2] / "backend"
sys.path.insert(0, str(BACKEND))

from lyric_match.keys import derive_key  # noqa: E402
from lyric_match.songs import Catalogue  # noqa: E402

secret = os.environ.get("SECRET_KEY")
if not secret:
    sys.exit("SECRET_KEY must be set (same value the backend runs with)")

catalogue = Catalogue(derive_key(secret, "song-id"))
oracle = {
    s.id: {"title": s.title, "artist": s.artist, "language": s.language, "pack": s.pack_id}
    for s in catalogue.songs
}
json.dump(oracle, sys.stdout, ensure_ascii=False)
