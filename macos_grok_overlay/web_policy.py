"""URL, download, and user-agent decisions that do not need AppKit."""

import os
import platform


_X_AUTH_MARKERS = ("oauth", "login", "authorize", "/i/flow")
# Sign in with Apple leaves grok.com through these hosts. They have to stay
# in the web view so the login redirect can come back.
_APPLE_AUTH_HOSTS = frozenset({
    "appleid.apple.com",
    "idmsa.apple.com",
})


def macos_version_string():
    return platform.mac_ver()[0] or ""


def macos_major_version(version=None):
    if version is None:
        version = macos_version_string()
    head = (version or "").split(".")[0]
    return int(head) if head.isdigit() else 0


def safari_user_agent(macos_version=None):
    """Safari user agent for the major.minor macOS release that is running.

    WebKit's own default agent omits the Safari token, and grok.com treats
    that as an embedded view. Safari still sends Mac OS X 10_15_7 as the
    platform token on current releases, including Golden Gate.
    """
    if macos_version is None:
        macos_version = macos_version_string()
    parts = [part for part in (macos_version or "").split(".") if part.isdigit()]
    if not parts:
        safari_version = "17.0"
    elif len(parts) == 1:
        safari_version = f"{parts[0]}.0"
    else:
        safari_version = f"{parts[0]}.{parts[1]}"
    return (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) "
        f"Version/{safari_version} Safari/605.1.15"
    )


def is_internal_navigation(host, path):
    """True when a navigation should stay inside the overlay web view."""
    host = (host or "").lower()
    path = (path or "").lower()
    if host == "grok.com" or host.endswith(".grok.com"):
        return True
    if host == "accounts.x.ai" or host.endswith(".accounts.x.ai"):
        return True
    if host == "accounts.google.com" or host in _APPLE_AUTH_HOSTS:
        return True
    if host in ("x.com", "twitter.com") or host.endswith(".x.com") or host.endswith(".twitter.com"):
        return any(marker in path for marker in _X_AUTH_MARKERS)
    return False


def is_grok_origin(host):
    host = (host or "").lower()
    return host == "grok.com" or host.endswith(".grok.com")


def always_on_top_enabled(stored):
    """Missing preference stays on. That is how the overlay has always behaved."""
    if stored is None:
        return True
    return bool(stored)


def unique_download_path(directory, filename):
    """Pick a path in `directory` that does not overwrite an existing file."""
    name = os.path.basename(str(filename or "")) or "download"
    path = os.path.join(directory, name)
    stem, suffix = os.path.splitext(path)
    index = 2
    while os.path.exists(path):
        path = f"{stem} {index}{suffix}"
        index += 1
    return path
