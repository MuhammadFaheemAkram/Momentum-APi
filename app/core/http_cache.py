"""
CONDITIONAL REQUESTS (Phase 4): ETag / If-None-Match -> 304, If-Match -> 412.

Two different jobs, two kinds of entity tags:

1. READS: "has this changed since I last downloaded it?"  (saves bandwidth)
   ------------------------------------------------------------------------
       GET /api/v1/habits                       <- 200, ETag: W/"5d1c...", 4 KB of JSON
       GET /api/v1/habits  If-None-Match: W/"5d1c..."   <- 304 Not Modified, no body

   The tag is a hash of the response BODY. Our reads contain DERIVED data
   (streaks change at midnight with no write at all), so only the body
   itself can say "the same". The server still builds the response; the
   saving is the transfer, and the phone keeps its cached copy.
   W/ = a WEAK tag: "equivalent content", fine for caching, never valid for
   If-Match (RFC 9110 compares If-Match strongly). OkHttp's cache and
   URLSession send If-None-Match by themselves.

2. WRITES: "only if nobody changed it since I read it"  (stops lost updates)
   ------------------------------------------------------------------------
       PUT /api/v1/habits/7c9e...  If-Match: "12"   (the `version` I edited)
           -> 200, ETag: "15"                      it was still 12
           -> 412 PRECONDITION_FAILED, ETag: "14"  someone else saved 14 meanwhile

   The tag is the row's VERSION, a strong tag for the STORED habit. This is
   the fix for Phase 1's lost update (tests/test_habits.py): the tablet's PUT
   based on an old copy is refused instead of silently erasing the phone's
   rename. The tablet then reloads (or, in Phase 5, the sync merges).

   If-Match: *  = "only if it exists" (never create).
   No If-Match  = no check, as before (Swagger, simple clients).

Android analogy: Retrofit `@Header("If-Match") version: String`, and a 412
mapped to "this was changed on another device".
"""

import hashlib
import re
from dataclasses import dataclass, field

from fastapi import Request, Response
from pydantic import BaseModel, TypeAdapter

from app.core.exceptions import AppError


class PreconditionFailedError(AppError):
    """412: the If-Match version is not the current one. ETag header = the current version."""

    status_code = 412
    code = "PRECONDITION_FAILED"

    def __init__(self, current_version: int | None):
        if current_version is None:
            super().__init__("This doesn't exist (any more), so it can't match If-Match.")
        else:
            super().__init__(
                f"This was changed since your copy (now version {current_version}). Reload it and try again."
            )
            self.headers = {"ETag": version_etag(current_version)}


# ------------------------------------------------------------------ writes


def version_etag(version: int) -> str:
    """The strong tag of a stored row: its version, quoted. 12 -> '"12"'."""
    return f'"{version}"'


@dataclass(frozen=True)
class IfMatch:
    """A parsed If-Match header."""

    any: bool = False  # "*"
    versions: frozenset[int] = field(default_factory=frozenset)


STRONG_VERSION_TAG = re.compile(r'^"(\d{1,18})"$')


def parse_if_match(header: str | None) -> IfMatch | None:
    """
    None = no header (no check). '"12"' or '"12", "13"' -> those versions.
    Weak tags (W/"...") and anything malformed match NOTHING: a precondition
    the server can't understand must fail (412), never silently pass.
    """
    if header is None:
        return None
    if header.strip() == "*":
        return IfMatch(any=True)
    versions = set()
    for part in header.split(","):
        match = STRONG_VERSION_TAG.match(part.strip())
        if match:
            versions.add(int(match.group(1)))
    return IfMatch(versions=frozenset(versions))


def check_if_match(if_match: IfMatch | None, current_version: int | None) -> None:
    """current_version None = the row doesn't exist (yet). Raises 412 on a mismatch."""
    if if_match is None:
        return
    if current_version is None:
        raise PreconditionFailedError(None)
    if if_match.any or current_version in if_match.versions:
        return
    raise PreconditionFailedError(current_version)


# ------------------------------------------------------------------ reads


def body_etag(body: bytes) -> str:
    """A weak tag from the body's SHA-256 (20 hex characters are plenty to tell versions apart)."""
    return f'W/"{hashlib.sha256(body).hexdigest()[:20]}"'


def _matches_if_none_match(header: str | None, etag: str) -> bool:
    """If-None-Match uses WEAK comparison: W/"x" and "x" count as the same tag."""
    if header is None:
        return False
    if header.strip() == "*":
        return True
    wanted = etag.removeprefix("W/")
    return any(part.strip().removeprefix("W/") == wanted for part in header.split(","))


def conditional_json(request: Request, data: BaseModel | list | bytes, adapter: TypeAdapter | None = None) -> Response:
    """
    Serialize `data` exactly as FastAPI would (camelCase aliases), tag it,
    and answer 304 if the client already has this exact body.

    The route still declares response_model for the docs; returning a
    Response directly makes FastAPI send these bytes as they are.
    Phase 6: `data` may already BE the JSON bytes (from the read cache).
    """
    if isinstance(data, bytes):
        body = data
    elif isinstance(data, BaseModel):
        body = data.model_dump_json(by_alias=True).encode()
    else:
        body = (adapter or TypeAdapter(list)).dump_json(data, by_alias=True)
    etag = body_etag(body)
    headers = {"ETag": etag, "Cache-Control": "private, no-cache"}  # private: per user; no-cache: revalidate every time
    if _matches_if_none_match(request.headers.get("If-None-Match"), etag):
        return Response(status_code=304, headers=headers)
    return Response(content=body, media_type="application/json", headers=headers)
