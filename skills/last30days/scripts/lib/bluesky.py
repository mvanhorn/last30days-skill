"""Bluesky search via AT Protocol (requires app password).

Uses bsky.social for auth and api.bsky.app for post search (the canonical
authenticated AppView). The previous default `public.api.bsky.app` is the
unauthenticated public mirror, which BunnyCDN now blocks for searchPosts
regardless of auth header (verified 2026-05-04). Override the search host
via BSKY_SEARCH_HOST env var if Bluesky migrates infrastructure again.

Requires BSKY_HANDLE and BSKY_APP_PASSWORD env vars. App passwords are
19-char xxxx-xxxx-xxxx-xxxx; generate at bsky.app/settings/app-passwords.
The createSession endpoint accepts main-account passwords too, but they're
bad hygiene (no scope, can't revoke individually).
"""

import hashlib
import math
import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode, urlsplit

from . import auth_safety, dates, http, log, public_host

BSKY_SESSION_URL = "https://bsky.social/xrpc/com.atproto.server.createSession"
BSKY_REFRESH_URL = "https://bsky.social/xrpc/com.atproto.server.refreshSession"
_DEFAULT_BSKY_SEARCH_HOST = "api.bsky.app"
_BSKY_HOST_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)
_BSKY_DISALLOWED_SUFFIXES = (".localhost", ".local", ".internal", ".localdomain", ".home.arpa")
_BSKY_TRUSTED_HOSTS = frozenset({"bsky.app", "bsky.social"})
_BSKY_TRUSTED_SUFFIXES = (".bsky.app", ".bsky.social")


def _is_trusted_bsky_host(host: str) -> bool:
    """Return True when ``host`` is a Bluesky domain safe for bsky.social JWTs."""
    normalized = (host or "").strip().lower()
    return normalized in _BSKY_TRUSTED_HOSTS or normalized.endswith(_BSKY_TRUSTED_SUFFIXES)


def _validate_search_host(raw: Any) -> Optional[str]:
    """Validate and normalize a BSKY_SEARCH_HOST override to a bare public FQDN."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        return None
    if text.lower().startswith("https://"):
        text = text[len("https://"):]
    if text.endswith("/"):
        text = text[:-1]
    if not text or not text.isascii():
        return None
    if any(ch in text for ch in "/\\@?#:[]%"):
        return None
    try:
        parts = urlsplit(f"https://{text}")
        port = parts.port
    except ValueError:
        return None
    if (
        parts.scheme != "https"
        or parts.username is not None
        or parts.password is not None
        or port is not None
        or parts.path != ""
        or parts.query != ""
        or parts.fragment != ""
    ):
        return None
    host = (parts.hostname or "").lower()
    if not host or len(host) > 253 or parts.netloc.lower() != host:
        return None
    if not _BSKY_HOST_RE.fullmatch(host):
        return None
    if host == "localhost" or host.endswith(_BSKY_DISALLOWED_SUFFIXES):
        return None
    if public_host._parse_ip_literal(host) is not None or host.rsplit(".", 1)[-1].isdigit():
        return None
    if not public_host.is_public_address_syntax(f"https://{host}"):
        return None
    return host


def _bsky_search_redirect_guard(expected_host: str):
    """Allow redirects only over HTTPS to the exact validated search host."""
    target_host = expected_host.lower()

    def _guard(newurl: str) -> bool:
        if not isinstance(newurl, str) or not newurl or newurl != newurl.strip():
            return False
        if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in newurl):
            return False
        if not public_host.is_public_address_syntax(newurl):
            return False
        try:
            parts = urlsplit(newurl)
            port = parts.port
        except ValueError:
            return False
        return (
            parts.scheme.lower() == "https"
            and parts.username is None
            and parts.password is None
            and "\\" not in parts.netloc
            and port in (None, 443)
            and (parts.hostname or "").lower() == target_host
        )

    return _guard


def _resolve_search_url(config: Optional[Dict[str, Any]] = None) -> str:
    """Resolve the Bluesky search URL with BSKY_SEARCH_HOST override.

    Default is api.bsky.app. Override via BSKY_SEARCH_HOST in shell env or
    .env file. The project's env.py loads .env into config but not into
    os.environ, so check both — same hybrid pattern as last30days.py for
    LAST30DAYS_STORE.

    Strictly validates user-supplied host values as bare public FQDNs:
    rejects non-HTTPS schemes, embedded paths, queries, fragments, userinfo,
    ports, whitespace/control chars, IP literals, and localhost/private hosts.
    On invalid input we log a warning and fall back to the default.
    """
    config = config or {}
    raw = (
        os.environ.get("BSKY_SEARCH_HOST")
        or config.get("BSKY_SEARCH_HOST")
        or _DEFAULT_BSKY_SEARCH_HOST
    )
    host = _validate_search_host(raw)
    if not host:
        if raw != _DEFAULT_BSKY_SEARCH_HOST:
            _log(
                f"BSKY_SEARCH_HOST is not a valid public hostname; "
                f"falling back to {_DEFAULT_BSKY_SEARCH_HOST}"
            )
        host = _DEFAULT_BSKY_SEARCH_HOST
    return f"https://{host}/xrpc/app.bsky.feed.searchPosts"


_APP_PASSWORD_RE = re.compile(r"^[a-z0-9]{4}-[a-z0-9]{4}-[a-z0-9]{4}-[a-z0-9]{4}$")


def _validate_app_password_format(value) -> bool:
    """Return True if value matches Bluesky's 19-char app-password format.

    False for non-strings (None, int, list) so callers passing config dict
    values directly don't crash. Detect-but-not-gate: the createSession
    endpoint also accepts main-account passwords, so failing this check is
    a hygiene smell, not a hard error.
    """
    if not isinstance(value, str):
        return False
    return bool(_APP_PASSWORD_RE.fullmatch(value))


DEPTH_CONFIG = {
    "quick": 15,
    "default": 30,
    "deep": 60,
}

@dataclass
class _SessionEntry:
    access_token: str
    refresh_token: Optional[str]
    created_at: float


@dataclass
class _InflightAuth:
    event: threading.Event
    token: Optional[str] = None
    error_msg: Optional[str] = "Bluesky authentication failed (unknown error)"
    error_status: Optional[int] = None
    did_reauth: bool = False


_session_lock = threading.Lock()
_session_cache: Dict[tuple[str, str], _SessionEntry] = {}
_inflight_auth: Dict[tuple[str, str], _InflightAuth] = {}
_cache_generation: int = 0
_TOKEN_MAX_AGE_SECONDS = 5400  # 90 minutes (conservative, tokens last ~2 hours)


def _log(msg: str):
    log.source_log("Bluesky", msg, tty_only=False)


def _wait_for_inflight_auth(
    inflight: _InflightAuth,
    *,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> bool:
    if deadline is None and cancel is None:
        inflight.event.wait()
        return True
    while not inflight.event.is_set():
        if cancel is not None and cancel.is_set():
            return False
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            step = min(0.1, remaining)
        else:
            step = 0.1
        if inflight.event.wait(step):
            return True
    return True


def _credential_key(handle: str, app_password: str) -> tuple[str, str]:
    digest = hashlib.sha256(app_password.encode("utf-8")).hexdigest()
    return (handle, digest)


def _evict_session(
    cred_key: tuple[str, str],
    *,
    expected_token: Optional[str] = None,
) -> None:
    with _session_lock:
        entry = _session_cache.get(cred_key)
        if entry is None:
            return
        if expected_token is None or entry.access_token == expected_token:
            _session_cache.pop(cred_key, None)


def _execute_create_session_request(
    handle: str,
    app_password: str,
    cred_key: tuple[str, str],
    generation: int,
    *,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> tuple[Optional[str], Optional[str], Optional[int]]:
    if (cancel is not None and cancel.is_set()) or (
        deadline is not None and time.monotonic() >= deadline
    ):
        return None, "Bluesky session creation cancelled or deadline exceeded", None
    req_kwargs: Dict[str, Any] = {
        "json_data": {"identifier": handle, "password": app_password},
        "timeout": 15,
    }
    if deadline is not None:
        req_kwargs["deadline_monotonic"] = deadline
    if cancel is not None:
        req_kwargs["cancel"] = cancel
    try:
        response = http.request(
            "POST",
            BSKY_SESSION_URL,
            **req_kwargs,
        )
        token = response.get("accessJwt") if isinstance(response, dict) else None
        if token:
            with _session_lock:
                if _cache_generation == generation:
                    _session_cache[cred_key] = _SessionEntry(
                        access_token=token,
                        refresh_token=response.get("refreshJwt"),
                        created_at=time.monotonic(),
                    )
            _log("Session created successfully")
            return token, None, None
        error_msg = "No accessJwt in session response"
        _log(error_msg)
        return None, error_msg, None
    except http.HTTPError as e:
        if e.status_code == 403 and e.body and "cloudflare" in e.body.lower():
            error_msg = "Cloudflare blocked the request (403 Forbidden). This is a network-level block, not an auth issue. Try a different network or VPN."
        elif e.status_code == 401:
            error_msg = "Invalid credentials (401 Unauthorized). Check BSKY_HANDLE and BSKY_APP_PASSWORD."
        else:
            safe_err = auth_safety.scrub_secrets(str(e), (app_password,))
            error_msg = f"Session request failed: {safe_err}"
        _log(f"Session creation failed: {error_msg}")
        return None, error_msg, e.status_code
    except Exception as e:
        safe_err = auth_safety.scrub_secrets(str(e), (app_password,))
        error_msg = f"Session request failed: {type(e).__name__}: {safe_err}"
        _log(f"Session creation failed: {error_msg}")
        return None, error_msg, None


def _execute_refresh_request(
    refresh_jwt: Optional[str],
    *,
    cred_key: Optional[tuple[str, str]] = None,
    generation: Optional[int] = None,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> tuple[Optional[str], Optional[str], Optional[int]]:
    clean_refresh, token_err = auth_safety.normalize_header_token(refresh_jwt)
    if token_err:
        error_msg = f"Bluesky session refresh failed: {token_err}"
        _log(f"Session refresh failed: {error_msg}")
        return None, error_msg, None
    if not clean_refresh:
        return None, "No Bluesky refresh token is available", None
    if (cancel is not None and cancel.is_set()) or (
        deadline is not None and time.monotonic() >= deadline
    ):
        return None, "Bluesky session refresh cancelled or deadline exceeded", None

    req_kwargs: Dict[str, Any] = {
        "headers": {"Authorization": f"Bearer {clean_refresh}"},
        "timeout": 15,
        "retries": 0,
    }
    if deadline is not None:
        req_kwargs["deadline_monotonic"] = deadline
    if cancel is not None:
        req_kwargs["cancel"] = cancel
    try:
        response = http.request(
            "POST",
            BSKY_REFRESH_URL,
            **req_kwargs,
        )
        token = response.get("accessJwt") if isinstance(response, dict) else None
        if not token:
            return None, "No accessJwt in refresh session response", None
        new_refresh = response.get("refreshJwt") or clean_refresh
        if cred_key is not None:
            with _session_lock:
                if generation is None or _cache_generation == generation:
                    _session_cache[cred_key] = _SessionEntry(
                        access_token=token,
                        refresh_token=new_refresh,
                        created_at=time.monotonic(),
                    )
        return token, None, None
    except http.HTTPError as e:
        error_msg = (
            "Bluesky refresh token is invalid (401/400)"
            if e.status_code in (400, 401)
            else f"Bluesky session refresh failed (HTTP {e.status_code})"
        )
        _log(f"Session refresh failed: {error_msg}")
        return None, error_msg, e.status_code
    except Exception as e:
        error_msg = f"Bluesky session refresh failed: {type(e).__name__}"
        _log(f"Session refresh failed: {error_msg}")
        return None, error_msg, None


def _create_session(
    handle: str,
    app_password: str,
    *,
    force_new: bool = False,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> tuple[Optional[str], Optional[str], Optional[int]]:
    """Create or reuse a cached AT Protocol session for ``(handle, app_password)``.

    Shares a unified per-account singleflight slot with 401 recovery so login
    and refresh never run concurrently for the same account and concurrent
    callers share both success and failure outcomes.

    Returns:
        ``(access_token, error_msg, error_status)`` tuple.
    """
    if (cancel is not None and cancel.is_set()) or (
        deadline is not None and time.monotonic() >= deadline
    ):
        return None, "Bluesky session creation cancelled or deadline exceeded", None
    cred_key = _credential_key(handle, app_password)
    expired_cached = False
    with _session_lock:
        generation = _cache_generation
        existing = _inflight_auth.get(cred_key)
        if existing is not None:
            inflight = existing
            is_leader = False
        else:
            entry = _session_cache.get(cred_key)
            if not force_new and entry is not None:
                if time.monotonic() - entry.created_at < _TOKEN_MAX_AGE_SECONDS:
                    return entry.access_token, None, None
            if entry is not None:
                expired_cached = not force_new
                _session_cache.pop(cred_key, None)
            inflight = _InflightAuth(event=threading.Event())
            _inflight_auth[cred_key] = inflight
            is_leader = True

    if not is_leader:
        if deadline is not None or cancel is not None:
            if not _wait_for_inflight_auth(inflight, deadline=deadline, cancel=cancel):
                return None, "Bluesky session creation cancelled or deadline exceeded", None
        else:
            _wait_for_inflight_auth(inflight)
        return inflight.token, inflight.error_msg, inflight.error_status

    token: Optional[str] = None
    error_msg: Optional[str] = "Bluesky session creation failed (unknown error)"
    error_status: Optional[int] = None
    try:
        if expired_cached:
            _log("Session token expired, re-authenticating")
        exec_kwargs: Dict[str, Any] = {}
        if deadline is not None:
            exec_kwargs["deadline"] = deadline
        if cancel is not None:
            exec_kwargs["cancel"] = cancel
        token, error_msg, error_status = _execute_create_session_request(
            handle, app_password, cred_key, generation, **exec_kwargs,
        )
        return token, error_msg, error_status
    except BaseException as exc:
        token = None
        error_msg = f"Session request failed: {type(exc).__name__}"
        error_status = None
        raise
    finally:
        inflight.token = token
        inflight.error_msg = error_msg
        inflight.error_status = error_status
        inflight.did_reauth = True
        with _session_lock:
            if _inflight_auth.get(cred_key) is inflight:
                _inflight_auth.pop(cred_key, None)
        inflight.event.set()


def _recover_session(
    handle: str,
    app_password: str,
    cred_key: tuple[str, str],
    failed_token: str,
    *,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> tuple[Optional[str], Optional[str], bool]:
    """Refresh or re-authenticate once after a 401 via the unified auth slot.

    Returns ``(new_token, error_msg, did_reauth)``. Because login and recovery
    share ``_inflight_auth[cred_key]``, a slow refresh can never run
    concurrently with or overwrite a newer login for the same account.
    """
    if (cancel is not None and cancel.is_set()) or (
        deadline is not None and time.monotonic() >= deadline
    ):
        return None, "Bluesky session refresh cancelled or deadline exceeded", False
    with _session_lock:
        generation = _cache_generation
        entry = _session_cache.get(cred_key)
        if (
            entry is not None
            and entry.access_token != failed_token
            and time.monotonic() - entry.created_at < _TOKEN_MAX_AGE_SECONDS
        ):
            return entry.access_token, None, False
        existing = _inflight_auth.get(cred_key)
        if existing is not None:
            inflight = existing
            is_leader = False
        else:
            inflight = _InflightAuth(event=threading.Event())
            _inflight_auth[cred_key] = inflight
            refresh_jwt = entry.refresh_token if entry is not None else None
            is_leader = True

    if not is_leader:
        if deadline is not None or cancel is not None:
            if not _wait_for_inflight_auth(inflight, deadline=deadline, cancel=cancel):
                return None, "Bluesky session refresh cancelled or deadline exceeded", False
        else:
            _wait_for_inflight_auth(inflight)
        if inflight.token and inflight.token != failed_token:
            return inflight.token, None, inflight.did_reauth
        with _session_lock:
            entry = _session_cache.get(cred_key)
            if (
                entry is not None
                and entry.access_token != failed_token
                and time.monotonic() - entry.created_at < _TOKEN_MAX_AGE_SECONDS
            ):
                return entry.access_token, None, inflight.did_reauth
        if inflight.token is not None:
            return inflight.token, None, inflight.did_reauth
        return (
            None,
            inflight.error_msg or "Bluesky session refresh failed (unknown error)",
            inflight.did_reauth,
        )

    token: Optional[str] = None
    error_msg: Optional[str] = "Bluesky session refresh failed (unknown error)"
    error_status: Optional[int] = None
    did_reauth = False
    exec_kwargs: Dict[str, Any] = {}
    if deadline is not None:
        exec_kwargs["deadline"] = deadline
    if cancel is not None:
        exec_kwargs["cancel"] = cancel
    try:
        _log("Session expired; refreshing access token and retrying once")
        if refresh_jwt:
            refreshed_token, refresh_error, refresh_status = _execute_refresh_request(
                refresh_jwt, cred_key=cred_key, generation=generation, **exec_kwargs,
            )
            if refreshed_token:
                token, error_msg, error_status, did_reauth = refreshed_token, None, None, False
                return token, error_msg, did_reauth
            if refresh_status not in (400, 401):
                token, error_msg, error_status, did_reauth = None, refresh_error, refresh_status, False
                return token, error_msg, did_reauth

        _log("Refresh token missing or rejected; recreating session once")
        did_reauth = True
        with _session_lock:
            if _cache_generation == generation:
                _session_cache.pop(cred_key, None)
        new_token, create_error, create_status = _execute_create_session_request(
            handle, app_password, cred_key, generation, **exec_kwargs,
        )
        if not new_token:
            token = None
            error_msg = create_error or "Bluesky session creation failed (unknown error)"
            error_status = create_status
            return token, error_msg, did_reauth
        token, error_msg, error_status = new_token, None, None
        return token, error_msg, did_reauth
    except BaseException as exc:
        token = None
        error_msg = f"Bluesky session refresh failed: {type(exc).__name__}"
        error_status = None
        raise
    finally:
        inflight.token = token
        inflight.error_msg = error_msg
        inflight.error_status = error_status
        inflight.did_reauth = did_reauth
        with _session_lock:
            if _inflight_auth.get(cred_key) is inflight:
                _inflight_auth.pop(cred_key, None)
        inflight.event.set()


def _reset_session_cache() -> None:
    global _cache_generation
    with _session_lock:
        _session_cache.clear()
        _inflight_auth.clear()
        _cache_generation += 1


def _extract_core_subject(topic: str) -> str:
    """Extract core subject from verbose query for Bluesky search."""
    from .query import SOCIAL_NOISE, extract_core_subject
    return extract_core_subject(topic, noise=SOCIAL_NOISE)


def _parse_date(item: Dict[str, Any]) -> Optional[str]:
    """Return the UTC day of the first valid Bluesky timestamp."""
    return dates.iso_day(item.get("indexedAt")) or dates.iso_day(item.get("createdAt"))


def _exclusive_until_date(to_date: str) -> str:
    """Convert the inclusive pipeline end date to an RFC3339 exclusive bound."""
    try:
        value = datetime.strptime(to_date, "%Y-%m-%d") + timedelta(days=1)
        return value.strftime("%Y-%m-%dT00:00:00Z")
    except ValueError:
        return to_date


def _inclusive_since_date(from_date: str) -> str:
    """Convert the inclusive pipeline start date to an RFC3339 lower bound."""
    try:
        return datetime.strptime(from_date, "%Y-%m-%d").strftime("%Y-%m-%dT00:00:00Z")
    except ValueError:
        return from_date


def search_bluesky(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    config: Optional[Dict[str, Any]] = None,
    *,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Search Bluesky via AT Protocol API.

    Args:
        topic: Search topic
        from_date: Start date (YYYY-MM-DD)
        to_date: End date (YYYY-MM-DD)
        depth: 'quick', 'default', or 'deep'
        config: Config dict with BSKY_HANDLE and BSKY_APP_PASSWORD

    Returns:
        Dict with 'posts' list from AT Protocol response.
    """
    config = config or {}
    handle = config.get("BSKY_HANDLE", "")
    app_password = config.get("BSKY_APP_PASSWORD", "")

    if not handle or not app_password:
        return {"posts": [], "error": "Bluesky credentials not configured"}
    if (cancel is not None and cancel.is_set()) or (
        deadline is not None and time.monotonic() >= deadline
    ):
        return {"posts": [], "error": "Bluesky search cancelled or deadline exceeded"}

    if not _validate_app_password_format(app_password):
        _log(
            "BSKY_APP_PASSWORD does not look like an app password "
            "(expected xxxx-xxxx-xxxx-xxxx, 19 chars). It may be a main "
            "account password — those work but are bad hygiene. Generate "
            "an app password at https://bsky.app/settings/app-passwords"
        )

    count = DEPTH_CONFIG.get(depth, DEPTH_CONFIG["default"])
    core_topic = _extract_core_subject(topic)

    _log(f"Searching for '{core_topic}' (depth={depth}, limit={count})")

    params = {
        "q": core_topic,
        "limit": str(min(count, 100)),
        "sort": "top",
        "since": _inclusive_since_date(from_date),
        "until": _exclusive_until_date(to_date),
    }
    search_base_url = _resolve_search_url(config)
    search_host = (urlsplit(search_base_url).hostname or _DEFAULT_BSKY_SEARCH_HOST).lower()
    trusted_host = _is_trusted_bsky_host(search_host)
    redirect_guard = _bsky_search_redirect_guard(search_host)
    url = f"{search_base_url}?{urlencode(params)}"

    def _search_with_token(token: Optional[str]) -> tuple[Optional[Dict[str, Any]], Optional[str]]:
        if (cancel is not None and cancel.is_set()) or (
            deadline is not None and time.monotonic() >= deadline
        ):
            return None, "Bluesky search cancelled or deadline exceeded"
        req_kwargs: Dict[str, Any] = {
            "timeout": 30,
            "redirect_guard": redirect_guard,
        }
        if deadline is not None:
            req_kwargs["deadline_monotonic"] = deadline
        if cancel is not None:
            req_kwargs["cancel"] = cancel
        clean_token: Optional[str] = None
        if token is not None:
            clean_token, token_err = auth_safety.normalize_header_token(token)
            if token_err or not clean_token:
                err_msg = token_err or "Invalid token format"
                _log(f"Search failed: {err_msg}")
                return None, f"Bluesky search failed: {err_msg}"
            req_kwargs["headers"] = {"Authorization": f"Bearer {clean_token}"}
        if not trusted_host:
            req_kwargs["public_only"] = True
        try:
            response = http.request("GET", url, **req_kwargs)
            return response, None
        except http.HTTPError as e:
            safe_err = auth_safety.scrub_secrets(str(e), (token, clean_token, app_password))
            _log(f"Search failed: {safe_err}")
            if e.status_code == 401:
                if token is None:
                    return None, (
                        f"Bluesky search host {search_host!r} rejected unauthenticated search (401); "
                        "bsky.social Bearer tokens are only sent to *.bsky.app / *.bsky.social hosts"
                    )
                return None, "refresh"
            if e.status_code == 403 and e.body and "cloudflare" in e.body.lower():
                return None, "Bluesky search blocked by Cloudflare (403). This is a network-level block - try a different network or VPN."
            return None, f"Bluesky search failed: {safe_err}"
        except Exception as e:
            safe_err = auth_safety.scrub_secrets(str(e), (token, clean_token, app_password))
            _log(f"Search failed: {type(e).__name__}: {safe_err}")
            return None, f"Bluesky search failed: {type(e).__name__}: {safe_err}"

    auth_kwargs: Dict[str, Any] = {}
    if deadline is not None:
        auth_kwargs["deadline"] = deadline
    if cancel is not None:
        auth_kwargs["cancel"] = cancel

    used_token: Optional[str] = None
    if not trusted_host:
        _log(f"Withholding bsky.social Bearer token from non-Bluesky search host {search_host!r}")
        response, error_msg = _search_with_token(None)
    else:
        token, create_err, _create_status = _create_session(handle, app_password, **auth_kwargs)
        if not token:
            response, error_msg = None, create_err or "Bluesky session creation failed (unknown error)"
        else:
            used_token = token
            response, error_msg = _search_with_token(token)

    if error_msg == "refresh" and used_token is not None:
        cred_key = _credential_key(handle, app_password)
        recovered_token, recover_err, did_reauth = _recover_session(
            handle, app_password, cred_key, used_token, **auth_kwargs,
        )
        if recovered_token:
            response, error_msg = _search_with_token(recovered_token)
            if error_msg == "refresh":
                _evict_session(cred_key, expected_token=recovered_token)
                if did_reauth:
                    error_msg = (
                        "Bluesky session remained unauthorized after refresh and re-authentication; "
                        "check credentials or app password"
                    )
                else:
                    error_msg = (
                        "Bluesky session remained unauthorized after token refresh; "
                        "check credentials or app password"
                    )
        else:
            response, error_msg = None, recover_err or "Bluesky session refresh failed (unknown error)"
    if error_msg:
        return {"posts": [], "error": error_msg}
    if response is None:
        return {"posts": [], "error": "Bluesky search failed (unknown error)"}

    if not isinstance(response, dict):
        return {"posts": [], "error": "Bluesky returned unexpected non-object response"}
    raw_posts = response.get("posts")
    posts = raw_posts if isinstance(raw_posts, list) else []
    _log(f"Found {len(posts)} posts")
    return {**response, "posts": posts}


def _post_count(value: Any) -> int:
    return value if type(value) is int and value > 0 else 0


def parse_bluesky_response(response: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Parse AT Protocol response into normalized item dicts.

    Returns:
        List of item dicts ready for normalization.
    """
    if not isinstance(response, dict):
        return []
    posts = response.get("posts")
    if not isinstance(posts, list):
        return []
    items = []

    for post in posts:
        if not isinstance(post, dict):
            continue
        record = post.get("record")
        if not isinstance(record, dict):
            record = {}
        text = record.get("text")
        if not isinstance(text, str):
            text = ""

        author = post.get("author")
        if not isinstance(author, dict):
            author = {}
        handle = author.get("handle")
        if not isinstance(handle, str):
            handle = ""
        display_name = author.get("displayName")
        if not isinstance(display_name, str) or not display_name:
            display_name = handle

        # URI format: at://did:plc:xxx/app.bsky.feed.post/rkey
        uri = post.get("uri") or ""
        rkey = uri.rsplit("/", 1)[-1] if isinstance(uri, str) else ""
        url = f"https://bsky.app/profile/{handle}/post/{rkey}" if handle and rkey else ""

        likes = _post_count(post.get("likeCount"))
        reposts = _post_count(post.get("repostCount"))
        replies = _post_count(post.get("replyCount"))
        quotes = _post_count(post.get("quoteCount"))

        date_str = _parse_date(post) or _parse_date(record)

        # Relevance: position-based (AT Protocol sorts by relevance with sort=top)
        rank_score = max(0.3, 1.0 - (len(items) * 0.02))
        engagement_boost = min(0.2, math.log1p(likes + reposts) / 40)
        relevance = min(1.0, rank_score * 0.7 + engagement_boost + 0.1)

        items.append({
            "handle": handle,
            "display_name": display_name,
            "text": text,
            "url": url,
            "date": date_str,
            "engagement": {
                "likes": likes,
                "reposts": reposts,
                "replies": replies,
                "quotes": quotes,
            },
            "relevance": round(relevance, 2),
            "why_relevant": f"Bluesky: @{handle}: {text[:60]}" if text else f"Bluesky: {handle}",
        })

    return items
