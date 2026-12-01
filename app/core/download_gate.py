"""
Why the one download gate refuses (``services/downloads.require_ready``): a folder the product needs is not set
(``services.folders.FoldersNotReady``, ADR-0008) or no download provider is running. Nothing is queued, delegated or
recorded while one of them holds, and every entry point answers the same way (409 with the code, ``routes/errors.py``).
"""
from __future__ import annotations

NO_DOWNLOAD_PROVIDER = "no_download_provider"

NO_DOWNLOAD_PROVIDER_MESSAGE = (
    "No download provider is running: nothing could be downloaded, so downloads are blocked until an administrator "
    "installs one (Administration > Providers)."
)


class DownloadsBlocked(Exception):
    """Downloads cannot work: ``error_code`` is stable, ``message`` says what to do, ``detail`` why (shown to an
    administrator only)."""

    def __init__(self, error_code: str, message: str, detail: str = "") -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.detail = detail


class NoDownloadProvider(DownloadsBlocked):
    """The registry has no download provider: every download would fail after it was queued."""

    def __init__(self) -> None:
        super().__init__(NO_DOWNLOAD_PROVIDER, NO_DOWNLOAD_PROVIDER_MESSAGE)
