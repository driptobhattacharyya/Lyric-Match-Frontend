"""A tiny in-memory PostgREST stand-in for httpx2.MockTransport.

It mirrors the semantics the backend relies on: unique constraints (409 /
23505), ``in.(...)`` lists with quoted items, conditional PATCH (only rows that
match every filter are updated, atomically) and the two SQL functions.
"""

from __future__ import annotations

import copy
import json
import re
import threading
import uuid
from datetime import UTC, datetime
from urllib.parse import parse_qsl

import httpx2

_IN_ITEM = re.compile(r'"((?:[^"\\]|\\.)*)"|([^,]+)')


def parse_in_list(value: str) -> list[str]:
    assert value.startswith("in.(") and value.endswith(")"), value
    inner = value[4:-1]
    items = []
    for quoted, bare in _IN_ITEM.findall(inner):
        items.append(re.sub(r"\\(.)", r"\1", quoted) if quoted else bare)
    return items


class FakePostgrest:
    def __init__(self):
        self.snippets: list[dict] = []
        self.scores: list[dict] = []
        self.games: dict[str, dict] = {}
        self.llm_usage: dict[str, int] = {}
        self.requests: list[httpx2.Request] = []
        self.fail: str | None = None  # None | "500" | "network"
        self.lock = threading.Lock()

    @property
    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self.handle)

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        with self.lock:  # one statement at a time, like row locks would give
            return self._handle(request)

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.fail == "network":
            raise httpx2.ConnectError("connection refused", request=request)
        if self.fail == "500":
            return httpx2.Response(500, json={"message": "boom"})
        path = request.url.path.removeprefix("/rest/v1/")
        params = dict(parse_qsl(request.url.query.decode()))
        body = json.loads(request.content) if request.content else None
        route = (request.method, path)
        if route == ("GET", "snippets"):
            if params["song_key"].startswith("in.("):
                keys = set(parse_in_list(params["song_key"]))
            else:
                keys = {params["song_key"].removeprefix("eq.")}
            rows = [r for r in reversed(self.snippets) if r["song_key"] in keys]
            fields = params["select"].split(",")
            return httpx2.Response(
                200, json=[{f: r[f] for f in fields} for r in rows][: int(params["limit"])]
            )
        if route == ("POST", "snippets"):
            assert params["on_conflict"] == "song_key,lyrics_hash"
            if not any(
                r["song_key"] == body["song_key"] and r["lyrics"] == body["lyrics"]
                for r in self.snippets
            ):
                self.snippets.append(body)
            return httpx2.Response(201)
        if route == ("POST", "scores"):
            if any(r["fingerprint"] == body["fingerprint"] for r in self.scores):
                return httpx2.Response(409, json={"code": "23505", "message": "duplicate key"})
            row = {**body, "id": str(uuid.uuid4()), "created_at": datetime.now(UTC).isoformat()}
            self.scores.append(row)
            return httpx2.Response(201, json=[{"id": row["id"]}])
        if route == ("POST", "rpc/score_rank"):
            higher = [
                r
                for r in self.scores
                if r["mode"] == body["p_mode"] and r["score"] > body["p_score"]
            ]
            return httpx2.Response(200, json=1 + len(higher))
        if route == ("POST", "rpc/consume_llm_call"):
            limit = body["p_limit"]
            day = datetime.now(UTC).date().isoformat()
            used = self.llm_usage.get(day, 0)
            if limit <= 0 or used >= limit:
                return httpx2.Response(200, json=False)
            self.llm_usage[day] = used + 1
            return httpx2.Response(200, json=True)
        if route == ("GET", "scores"):
            mode = params["mode"].removeprefix("eq.")
            rows = [r for r in self.scores if r["mode"] == mode]
            if "created_at" in params:
                since = datetime.fromisoformat(params["created_at"].removeprefix("gte."))
                rows = [r for r in rows if datetime.fromisoformat(r["created_at"]) >= since]
            assert params["order"] == "score.desc,created_at.asc"
            rows.sort(key=lambda r: (-r["score"], r["created_at"]))
            fields = params["select"].split(",")
            return httpx2.Response(
                200, json=[{f: r[f] for f in fields} for r in rows][: int(params["limit"])]
            )
        if path == "game_states":
            return self._games(request.method, params, body, request.headers.get("prefer", ""))
        return httpx2.Response(404, json={"message": "no route"})

    def _games(self, method, params, body, prefer) -> httpx2.Response:
        if method == "POST":
            if body["id"] in self.games:
                return httpx2.Response(409, json={"code": "23505", "message": "duplicate key"})
            row = {"version": 0, "created_at": datetime.now(UTC).isoformat(), **body}
            self.games[body["id"]] = copy.deepcopy(row)
            return httpx2.Response(201)
        if method == "DELETE":
            cutoff = datetime.fromisoformat(params["created_at"].removeprefix("lt."))
            for key in [
                k for k, r in self.games.items() if datetime.fromisoformat(r["created_at"]) < cutoff
            ]:
                del self.games[key]
            return httpx2.Response(204)
        game_id = params["id"].removeprefix("eq.")
        row = self.games.get(game_id)
        if method == "GET":
            fields = params["select"].split(",")
            rows = [] if row is None else [{f: copy.deepcopy(row[f]) for f in fields}]
            return httpx2.Response(200, json=rows)
        if method == "PATCH":
            version = int(params["version"].removeprefix("eq."))
            if row is None or row["version"] != version:
                return httpx2.Response(200, json=[])
            row.update(copy.deepcopy(body))
            assert "return=representation" in prefer
            fields = params["select"].split(",")
            return httpx2.Response(200, json=[{f: row[f] for f in fields}])
        return httpx2.Response(405)
