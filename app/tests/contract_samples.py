"""
The calls of the provider contract as the host makes them, and what a provider answers: one sample for every method
(``tests/test_provider_protocol.py`` checks there is one), the failures and their kinds, the exceptions of the contract.
The protocol tests run them through a runner in this process; ``tests/test_provider_peer_runner.py`` through the runner
of another release of the SDK, in a process of its own.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import httpx

from musizeer_sdk.auth import AccountIdentity, AuthFlow, AuthSession
from musizeer_sdk.delegation import DOWNLOADING, DelegationStatus, FileRef
from musizeer_sdk.errors import (
    DelegateHoldsRelease, DownloadDeclined, DownloadDelegated, ProviderRateLimited, RemotePlaylistGone,
)
from musizeer_sdk.identifiers import Identifier
from musizeer_sdk.interfaces import Identity, StorageStreamResult, SyncCandidate, WorkspaceFile
from musizeer_sdk.models import Album, Artist, LibraryItem, Lyrics, Playlist
from services.provider_socket import SANDBOX_WORKSPACE

from tests.conftest import make_track

SESSION = AuthSession(flow=AuthFlow.OAUTH2, headers={"Authorization": "Bearer t"}, params={"k": 1}, extra={"a": [1]})
TRACK = make_track("Song", "Artist", "Album", isrc="ISRC1", provider="p", provider_id="1")
ALBUM = Album(title="Album", artist="Artist", year=2001, tracks=[TRACK], external_ids=[Identifier("mbid", "m")])
ARTIST = Artist(name="Artist", provider="p", provider_id="a")
PLAYLIST = Playlist(name="List", provider="p", provider_id="l", tracks=[TRACK])
SYNC_ID_TRACK = make_track("Synced", provider_id="s1")

# The workspace of the calls that take one is the sandbox's own path: a socket transport rooted at "/" with the
# provider folder "workspace" sends it as it is, so a runner behind a socket receives exactly the sample.
WORKSPACE = SANDBOX_WORKSPACE


@dataclass
class Sample:
    """One call: the arguments the host sends (without the session unless it is
    part of them), and what the provider answers."""

    args: tuple
    result: Any = None
    kwargs: dict = field(default_factory=dict)
    stream: bool = False  # the provider answers with an iterator


WS = WorkspaceFile(workspace=WORKSPACE, name="a.flac")
HELD = DelegateHoldsRelease("p", "h", [TRACK], complete=False, release="R", details=[{"d": 1}], state={"s": 1})
ID_ISRC = Identifier("isrc", "ISRC1")

SAMPLES: dict[str, Sample] = {
    # BaseProvider
    "validate_config": Sample(({"url": "u", "n": 1},), True),
    "test_connection": Sample((SESSION,), "refused"),
    "identify_account": Sample((SESSION,), AccountIdentity("id-1", "Alice")),
    "get_cover_url": Sample(("c1", SESSION), "https://cdn/c1.jpg"),
    # MetadataProvider
    "search_tracks": Sample(("q", SESSION, 5), [TRACK]),
    "search_albums": Sample(("q", SESSION, 5), [ALBUM]),
    "search_artists": Sample(("q", SESSION, 5), [ARTIST]),
    "search_playlists": Sample(("q", SESSION, 5), [PLAYLIST]),
    "get_track": Sample(("1", SESSION), TRACK),
    "get_preview_url": Sample(("1", SESSION), "https://p/1.mp3"),
    "find_by_isrc": Sample(("ISRC1", SESSION), TRACK),
    "find_related_tracks": Sample((TRACK, SESSION, 3), [TRACK]),
    "find_similar_tracks": Sample((TRACK, SESSION, 3), [TRACK]),
    "get_album": Sample(("a", SESSION), ALBUM),
    "get_artist": Sample(("a", SESSION), ARTIST),
    "get_artist_albums": Sample(("a", SESSION, 100), [ALBUM]),
    "get_artist_top_tracks": Sample(("a", SESSION, 10), [TRACK]),
    "get_playlist": Sample(("l", SESSION), PLAYLIST),
    "get_playlist_snapshot": Sample(("l", SESSION), "snap-1"),
    "get_new_releases": Sample((SESSION, 5), [ALBUM]),
    "get_trending_albums": Sample((SESSION, 5), [ALBUM]),
    "get_trending_tracks": Sample((SESSION, 5), [TRACK]),
    "get_trending_artists": Sample((SESSION, 5), [ARTIST]),
    "get_saved_tracks": Sample((SESSION, 50, 100), [TRACK]),
    "iter_saved_tracks": Sample((SESSION, 2), [[TRACK], [TRACK, TRACK]], stream=True),
    "get_saved_albums": Sample((SESSION, 50, 0), [ALBUM]),
    "get_followed_artists": Sample((SESSION, 50, 0), [ARTIST]),
    "get_saved_playlists": Sample((SESSION, 50, 0), [PLAYLIST]),
    "unlike_saved_track": Sample(("1", SESSION), None),
    # LyricsProvider
    "get_lyrics": Sample((TRACK, SESSION), Lyrics(plain="la", source="x")),
    # DownloadProvider
    "supports_identifier": Sample((ID_ISRC,), True),
    "download_by_id": Sample((ID_ISRC, WORKSPACE, SESSION), "song.ogg"),
    "download_fuzzy": Sample((TRACK, WORKSPACE, SESSION), "song.ogg"),
    "dispatch_album": Sample((ALBUM, SESSION), None),
    "search_delegated": Sample((HELD, SESSION), None),
    "poll_delegation": Sample(("h", SESSION), DelegationStatus(state=DOWNLOADING, detail="d")),
    "list_delegated_tracks": Sample(("h", SESSION), [TRACK]),
    "list_delegated_files": Sample(("h", SESSION), [FileRef("/f.flac", True, 1000, 44100, "x")]),
    "delete_file": Sample((FileRef("/f.flac"), SESSION), True),
    "request_rescan": Sample((SESSION,), None),
    "list_import_roots": Sample((SESSION,), ["/music", "/data/Music Library"]),
    "locate_in_import_roots": Sample(("Musizeer Probe 1a2b", SESSION), "/music/Musizeer Probe 1a2b"),
    "delegation_event_handle": Sample(({"event": "done", "job_id": 7, "nested": {"a": [1, None]}},), "7"),
    "register_push_endpoint": Sample(("https://host/hook", SESSION), "created"),
    # StorageProvider
    "store": Sample((WS, "A/b.flac", SESSION), "A/b.flac"),
    "exists": Sample(("A/b.flac", SESSION), True),
    "stream": Sample(("A/b.flac", WORKSPACE, SESSION), StorageStreamResult(
        file=None, url=None, headers={"h": "v"}, chunks=iter([b"ab", b"", b"\x00\xff"]), media_type="audio/flac",
        filename="b.flac", size=4, offset=0,
    ), kwargs={"offset": 0}),
    "delete": Sample(("A/b.flac", SESSION), True),
    "size": Sample(("A/b.flac", SESSION), 4),
    "list_files": Sample(("A/", SESSION), ["A/b.flac", "A/c.flac"], stream=True),
    # SyncProvider
    "trigger_scan": Sample((SESSION,), None),
    "find_candidates": Sample((TRACK, SESSION), [SyncCandidate("s1", SYNC_ID_TRACK)]),
    "get_stream_url": Sample(("s1", SESSION), "http://sync/s1"),
    "like_track": Sample(("s1", SESSION), None),
    "unlike_track": Sample(("s1", SESSION), None),
    "create_playlist": Sample(("Drive", ["s1", "s2"], SESSION), "remote-1"),
    "update_playlist": Sample(("remote-1", "Drive", ["s2"], SESSION), None),
    "delete_playlist": Sample(("remote-1", SESSION), None),
    "list_library": Sample((SESSION,), [LibraryItem(sync_id="s1", path="/a", title="T", artist="A", size=3)]),
    "fetch_partial": Sample(("s1", WORKSPACE, SESSION, 1000), "partial"),
    # IdentificationProvider
    "is_available": Sample((), True),
    "identify": Sample((WS,), Identity(title="T", artist="A", score=0.9, recording_id="rec")),
}


def http_status_error(code: int, headers: dict | None = None) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "https://api.example/x")
    return httpx.HTTPStatusError(f"{code}", request=request, response=httpx.Response(code, request=request, headers=headers))


# (raw exception, the kind the host always gave it, the status its route answers). The
# kind comes from the TYPE where there is one (the same cases as before: httpx errors,
# timeouts), from the TEXT where there is not. A builtin ConnectionError is unreachable by
# its type now (a reset used to depend on its text mentioning "errno").
ERRORS = [
    (http_status_error(502), "upstream_error", 502), (http_status_error(503), "upstream_error", 502), (http_status_error(404), "not_found", 404),
    (http_status_error(401), "auth_failed", 502), (http_status_error(403), "auth_failed", 502), (http_status_error(429), "rate_limited", 503),
    (http_status_error(400), "failed", 502),
    (httpx.ConnectError("[Errno 111] Connection refused"), "unreachable", 503),
    (httpx.ConnectTimeout("slow"), "timeout", 503), (httpx.ReadTimeout("slow"), "timeout", 503),
    (httpx.ReadError("reset"), "unreachable", 503), (httpx.RemoteProtocolError("odd"), "failed", 502),
    (TimeoutError("timed out"), "timeout", 503),
    (ConnectionRefusedError("[Errno 111] Connection refused"), "unreachable", 503),
    (ConnectionResetError("reset"), "unreachable", 503),
    (ValueError("unexpected payload"), "failed", 502), (KeyError("k"), "failed", 502),
    (RuntimeError("Lidarr URL not configured"), "failed", 502),
    (RuntimeError("[Errno -3] Temporary failure in name resolution"), "unreachable", 503),
    (RuntimeError("server returned 503"), "upstream_error", 502), (RuntimeError("took too long: timed out"), "timeout", 503),
    (FileNotFoundError("no such file"), "failed", 502), (OSError("disk"), "failed", 502),
]

CONTRACT_EXCEPTIONS = [
    ProviderRateLimited("quota", retry_after=12), PermissionError("reconnect"), NotImplementedError("no"),
    RemotePlaylistGone("gone"), DownloadDelegated("p", ["d"], handle="h"), DownloadDeclined("p", "code", "why"), HELD,
]
