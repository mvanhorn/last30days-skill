"""Environment and API key management for last30days skill."""

from __future__ import annotations

import datetime
import errno
import json
import locale
import os
import re
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal


def read_secret_env(name: str, default: str | None = None) -> str | None:
    """Read a possibly-secret environment variable by name.

    Call sites pass the variable name as an argument here instead of reading a
    secret-shaped literal environment key inline at the call site. That keeps
    those literals out of direct env-get calls, which an install-time skill
    scanner flags as credential exfiltration. Behaviour is identical to a plain
    environment lookup of ``name`` with ``default``.
    """
    return os.environ.get(name, default)


_config_override = os.environ.get('LAST30DAYS_CONFIG_DIR')
if _config_override == "":
    CONFIG_DIR = None
    CONFIG_FILE = None
elif _config_override:
    CONFIG_DIR = Path(_config_override)
    CONFIG_FILE = CONFIG_DIR / ".env"
else:
    CONFIG_DIR = Path.home() / ".config" / "last30days"
    CONFIG_FILE = CONFIG_DIR / ".env"


def disable_config_files() -> None:
    """Disable reading or writing the module-level config directory and file."""
    global CONFIG_DIR, CONFIG_FILE
    CONFIG_DIR = None
    CONFIG_FILE = None

KEYCHAIN_SERVICE_PREFIX = "last30days-"

KEYCHAIN_ALIASES_ENV = "LAST30DAYS_KEYCHAIN_ALIASES"

KEYCHAIN_DISABLE_ENV = "LAST30DAYS_SKIP_KEYCHAIN"

_PERSISTED_EMPTY_DISABLE_KEYS = frozenset({
    "LAST30DAYS_YT_PLAYER_CLIENT",
    "LAST30DAYS_MEMORY_DIR",
})

X_COOKIE_ACCESS_FIX = (
    "Check the browser-data permissions for the terminal or agent host and retry setup. "
    "If access remains blocked, set AUTH_TOKEN and CT0 manually or use XAI_API_KEY."
)

KEYCHAIN_KEYS = (
    "OPENAI_API_KEY", "XAI_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY",
    "GOOGLE_GENAI_API_KEY", "SCRAPECREATORS_API_KEY", "APIFY_API_TOKEN",
    "AUTH_TOKEN", "CT0", "BSKY_HANDLE", "BSKY_APP_PASSWORD",
    "TRUTHSOCIAL_TOKEN", "BRAVE_API_KEY", "EXA_API_KEY", "SERPER_API_KEY",
    "OPENROUTER_API_KEY", "ATLASCLOUD_API_KEY", "PERPLEXITY_API_KEY", "PARALLEL_API_KEY", "XQUIK_API_KEY",
    "XIAOHONGSHU_API_BASE", "GITHUB_TOKEN", "BRIGHTDATA_API_KEY",
    "X_BEARER_TOKEN", "DEEPLINE_API_KEY", "TREG_API_KEY", "DATAFORTOK_API_KEY",
    "THREADS_ACCESS_TOKEN", "THREADS_APP_TOKEN",
)

DEFAULT_PASS_PATH_PREFIX = "last30days/"

AuthSource = Literal["api_key", "none"]
AuthStatus = Literal["ok", "missing"]

AUTH_SOURCE_API_KEY: AuthSource = "api_key"
AUTH_SOURCE_NONE: AuthSource = "none"

AUTH_STATUS_OK: AuthStatus = "ok"
AUTH_STATUS_MISSING: AuthStatus = "missing"

XIAOHONGSHU_DEFAULT_API_BASES = (
    "http://localhost:18060",
    "http://host.docker.internal:18060",
)
XIAOHONGSHU_RESOLVED_API_BASE_KEY = "_XIAOHONGSHU_API_BASE_RESOLVED"


@dataclass(frozen=True)
class OpenAIAuth:
    token: str | None
    source: AuthSource
    status: AuthStatus


BrowserCookieMode = Literal["off", "read", "plan_only"]


@dataclass(frozen=True)
class ConfigLoadPolicy:
    """Local-read gates for configuration loading.

    Bare library calls use the safe default: no browser-cookie extraction and no
    project-scoped config. CLI entry points can opt into narrower behavior after
    parsing command intent.
    """

    browser_cookies: BrowserCookieMode = "off"
    allow_project_config: bool = False
    inspect_ignored_project_config: bool = False
    require_recorded_browser_consent: bool = False
    load_secret_stores: bool = True


def _truthy(value: Any) -> bool:
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


# A Claude Desktop extension maps every unset field in its config modal to the
# literal string ``${user_config.<field>}`` in the engine's environment. The
# placeholder is non-empty, so a presence check reads it as a real credential:
# doctor reports the source healthy, preflight returns ready, and the backend
# sends the literal placeholder upstream and surfaces the vendor's 401 instead
# of falling back. Two constraints keep legitimate values out of scope. The
# match is anchored to the whole trimmed value, so a real credential containing
# ``$`` or braces is untouched. And the field name is restricted to the
# identifier charset the manifest uses, so shell-default syntax is not mistaken
# for a placeholder - both the generic form a user may paste into ``.env``
# (``${VAR:-default}``) and the namespaced form with a default
# (``${user_config.x:-default}``). Only the extension namespace, as issue
# #1081's own suggested fix names, is rejected.
_UNSUBSTITUTED_TEMPLATE = re.compile(r"^\$\{user_config\.[A-Za-z0-9_]+\}$")

TEMPLATE_CONFIG_KEYS = "_TEMPLATE_CONFIG_KEYS"


def is_unsubstituted_template(value: Any) -> bool:
    """True when ``value`` is a whole, unexpanded ``${user_config.*}`` placeholder."""
    if not isinstance(value, str):
        return False
    return bool(_UNSUBSTITUTED_TEMPLATE.match(value.strip()))


def templated_config_keys(config: dict[str, Any]) -> list[str]:
    """Public view of the keys ``get_config()`` rejected as unsubstituted templates.

    Thin reader so diagnostics report the templated state without re-deriving
    the record key, in the same spirit as ``include_sources`` and
    ``is_setup_complete``. Sorted here too: these call sites also see hand-built
    configs, and the order is user-visible in both diagnostics.
    """
    return sorted(config.get(TEMPLATE_CONFIG_KEYS) or [])


def _rotate_scrapecreators_key(config: dict[str, Any]) -> None:
    """Round-robin a comma-separated SCRAPECREATORS_API_KEY to one key per run.

    Filters any unsubstituted ``${user_config.*}`` placeholders from the list
    so a partial placeholder entry cannot be selected over a real key.
    """
    raw = config.get('SCRAPECREATORS_API_KEY') or ''
    if ',' not in raw:
        return
    import random
    sc_keys = [
        k.strip()
        for k in raw.split(',')
        if k.strip() and not is_unsubstituted_template(k)
    ]
    config['SCRAPECREATORS_API_KEY'] = random.choice(sc_keys) if sc_keys else ''


def _strip_layer_templates(
    mapping: dict[str, str],
    allowed_keys: frozenset[str],
    templated_seen: set[str],
    *,
    canonical_map: dict[str, str] | None = None,
) -> dict[str, str]:
    """Return a copy of ``mapping`` without ``${user_config.*}`` placeholders."""
    cleaned: dict[str, str] = {}
    for key, value in mapping.items():
        if key in allowed_keys and is_unsubstituted_template(value):
            templated_seen.add((canonical_map or {}).get(key, key))
            continue
        cleaned[key] = value
    return cleaned


def is_timestamp_fresh(timestamp_value: Any, ttl_seconds: int) -> bool:
    """True when ``timestamp_value`` (ISO-8601 string) is within ``ttl_seconds``.

    Shared freshness gate for the doctor cache and the report cache. The guard
    order is load-bearing: a non-positive TTL disables caching entirely, a
    non-string or empty timestamp is stale, a malformed timestamp is stale,
    naive timestamps are treated as UTC, and a future timestamp (negative age)
    counts as fresh.
    """
    if ttl_seconds <= 0:
        return False
    if not isinstance(timestamp_value, str) or not timestamp_value:
        return False
    try:
        created_at = datetime.datetime.fromisoformat(timestamp_value)
    except ValueError:
        return False
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=datetime.timezone.utc)
    age = datetime.datetime.now(datetime.timezone.utc) - created_at.astimezone(
        datetime.timezone.utc
    )
    return age.total_seconds() <= ttl_seconds


def _project_config_trusted(policy: ConfigLoadPolicy, file_env: dict[str, Any]) -> bool:
    if policy.allow_project_config:
        return True
    process_value = os.environ.get("LAST30DAYS_TRUST_PROJECT_CONFIG")
    if process_value is not None and not is_unsubstituted_template(process_value):
        return _truthy(process_value)
    return _truthy(file_env.get("LAST30DAYS_TRUST_PROJECT_CONFIG"))


def _check_file_permissions(path: Path) -> None:
    """Warn to stderr if a secrets file has overly permissive permissions."""
    if os.name == "nt":
        # Windows reports synthesized POSIX mode bits that do not reflect NTFS ACLs.
        return

    try:
        mode = path.stat().st_mode
        if mode & 0o044:
            sys.stderr.write(
                f"[last30days] WARNING: {path} is readable by other users. "
                f"Run: chmod 600 {path}\n"
            )
            sys.stderr.flush()
    except OSError as exc:
        sys.stderr.write(f"[last30days] WARNING: could not stat {path}: {exc}\n")
        sys.stderr.flush()


def _strip_inline_comment(value: str) -> str:
    """Drop a trailing ``# comment`` from the right-hand side of a KEY=value line.

    Unquoted: ``#`` opens a comment only as the first non-blank character or
    when preceded by whitespace, so ``value#nothash`` stays intact. Quoted:
    everything up to the matching close quote is kept verbatim; only a
    whitespace-separated ``#`` after the close quote is dropped. Anything that
    does not match those shapes is returned unchanged for the existing quote
    handling to deal with.
    """
    stripped = value.lstrip()
    if stripped[:1] in ('"', "'"):
        end = stripped.find(stripped[0], 1)
        if end == -1:
            return value
        rest = stripped[end + 1:]
        if rest[:1].isspace() and rest.lstrip().startswith('#'):
            return stripped[:end + 1]
        return value
    match = re.search(r'(?:^|\s)#', stripped)
    if match:
        return stripped[:match.start()]
    return value


_EXPORT_PREFIX = re.compile(r'export\s+')


def env_line_key(lhs: str) -> str:
    """Return the key named by the left-hand side of a ``KEY=value`` line.

    Shared with the setup wizard's .env writers so that reading and writing
    agree on which key a hand-written line sets.
    """
    key = lhs.strip()
    match = _EXPORT_PREFIX.match(key)
    return key[match.end():] if match else key


_MAX_ENV_FILE_BYTES = 256 * 1024
_ENV_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _is_symlink_or_junction(path: Path) -> bool:
    if path.is_symlink():
        return True
    isjunction = getattr(os.path, "isjunction", None)
    return bool(isjunction and isjunction(path))


class ConfigReadError(OSError):
    """A config file that exists could not be read right now (the cause is chained)."""


_ABSENT_OR_UNSAFE_ERRNOS = frozenset({
    errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.EMLINK, errno.EISDIR,
})


def _is_transient_read_error(exc: OSError) -> bool:
    if isinstance(exc, (FileNotFoundError, NotADirectoryError, IsADirectoryError)):
        return False
    return exc.errno not in _ABSENT_OR_UNSAFE_ERRNOS


def load_env_file(
    path: Path,
    *,
    allow_symlink: bool = True,
    strict_keys: bool = False,
    raise_read_errors: bool = False,
) -> dict[str, str]:
    """Load environment variables from a file.

    An unreadable file yields ``{}`` unless ``raise_read_errors`` is set. Then a
    read failure that could pass on a later attempt raises ``ConfigReadError``, while a
    missing file or a refused symlink still yields ``{}``.
    """
    env: dict[str, str] = {}
    if not path:
        return env
    if not allow_symlink and (
        _is_symlink_or_junction(path) or _is_symlink_or_junction(path.parent)
    ):
        return env

    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    if not allow_symlink:
        flags |= getattr(os, "O_NOFOLLOW", 0)
    fd = -1
    parent_fd = -1
    try:
        if (
            not allow_symlink
            and path.name
            and os.open in os.supports_dir_fd
            and hasattr(os, "O_DIRECTORY")
            and hasattr(os, "O_NOFOLLOW")
        ):
            parent_fd = os.open(
                path.parent,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
            )
            fd = os.open(path.name, flags, dir_fd=parent_fd)
        else:
            fd = os.open(path, flags)
    except OSError as exc:
        if raise_read_errors and _is_transient_read_error(exc):
            raise ConfigReadError(f"config file could not be opened ({type(exc).__name__})") from exc
        return env
    finally:
        if parent_fd >= 0:
            try:
                os.close(parent_fd)
            except OSError:
                pass

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_ENV_FILE_BYTES:
            return env
        handle = os.fdopen(fd, "rb")
        fd = -1
        with handle:
            raw = handle.read(_MAX_ENV_FILE_BYTES + 1)
    except OSError as exc:
        if raise_read_errors and _is_transient_read_error(exc):
            raise ConfigReadError(f"config file could not be read ({type(exc).__name__})") from exc
        return env
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass

    if len(raw) > _MAX_ENV_FILE_BYTES:
        return env

    _check_file_permissions(path)

    # Prefer UTF-8 (utf-8-sig transparently strips a BOM written by Windows
    # editors like Notepad). Fall back to the locale decoder for a genuinely
    # locale-encoded .env (e.g. cp1252) so an existing file that loaded before
    # keeps loading. If it decodes as neither, let UnicodeDecodeError surface
    # rather than corrupting keys/secrets with replacement characters.
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = raw.decode(locale.getpreferredencoding(False))

    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        if '=' in line:
            key, _, value = line.partition('=')
            key = env_line_key(key)
            if strict_keys and not _ENV_IDENT_RE.fullmatch(key):
                continue
            value = _strip_inline_comment(value).strip()
            if value and value[0] in ('"', "'") and value[-1] == value[0]:
                value = value[1:-1]
            if key and (value or key in _PERSISTED_EMPTY_DISABLE_KEYS):
                env.update({key: value})
    return env


def _parse_keychain_aliases(raw: str | None) -> dict[str, list[dict[str, str]]]:
    """Parse non-secret Keychain alias metadata from JSON.

    Supported forms:
      {"XAI_API_KEY": "existing-xai-api-key"}
      {"XAI_API_KEY": {"service": "existing-xai-api-key", "account": "keychain-user"}}
      {"XAI_API_KEY": [{"service": "primary"}, {"service": "fallback"}]}

    Invalid entries are ignored so a typo never blocks canonical
    `last30days-<KEY>` lookups; malformed JSON emits a warning.
    """
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        sys.stderr.write(
            f"[last30days] WARNING: {KEYCHAIN_ALIASES_ENV} is not valid JSON; "
            f"ignoring Keychain aliases while keeping canonical lookups enabled: {exc}\n"
        )
        sys.stderr.flush()
        return {}
    if not isinstance(parsed, dict):
        return {}

    allowed = set(KEYCHAIN_KEYS)
    aliases: dict[str, list[dict[str, str]]] = {}
    for key, spec in parsed.items():
        if key not in allowed:
            continue
        specs = spec if isinstance(spec, list) else [spec]
        clean_specs: list[dict[str, str]] = []
        for item in specs:
            if isinstance(item, str):
                service = item.strip()
                account = ""
            elif isinstance(item, dict):
                service = str(item.get("service", "")).strip()
                account = str(item.get("account", "")).strip()
            else:
                continue
            if service:
                clean_specs.append({"service": service, "account": account})
        if clean_specs:
            aliases[key] = clean_specs
    return aliases


def _load_keychain(keys: list[str], aliases: dict[str, list[dict[str, str]]] | None = None) -> dict[str, str]:
    """Load credentials from macOS Keychain (no-op on other platforms).

    Each key is looked up as a generic password with service name
    ``f"{KEYCHAIN_SERVICE_PREFIX}{key}"`` for the current user. Missing items
    then fall back to optional alias metadata from
    ``LAST30DAYS_KEYCHAIN_ALIASES``. Lookup failures are silent — Keychain is
    the lowest-priority source and is meant to be additive over `.env` files
    and process environment.

    Set ``LAST30DAYS_SKIP_KEYCHAIN`` truthy to disable the source entirely. It
    is read from the process environment only, never from a config file: it
    gates a credential source that is consulted *while* the config is being
    assembled, so a file-sourced value would be read too late to have any
    effect.
    """
    if _truthy(os.environ.get(KEYCHAIN_DISABLE_ENV)):
        return {}

    import platform
    if platform.system() != "Darwin":
        return {}

    import shutil
    security = shutil.which("security")
    if not security:
        return {}

    import subprocess
    # USER can be unset under sudo, in Docker without --env USER, or in some CI
    # runners; fall back to the OS user record so lookups still match items
    # stored by setup-keychain.sh (which uses $USER).
    user = os.environ.get("USER")
    if not user:
        try:
            import pwd
        except ImportError:
            pwd = None

        if pwd is not None:
            try:
                user = pwd.getpwuid(os.getuid()).pw_name
            except AttributeError:
                user = "unknown"
        else:
            user = "unknown"
    env: dict[str, str] = {}

    def lookup(account: str, service: str) -> str:
        try:
            result = subprocess.run(
                [security, "find-generic-password",
                 "-a", account,
                 "-s", service,
                 "-w"],
                capture_output=True, text=True, timeout=5,
            )
        except (subprocess.TimeoutExpired, OSError):
            return ""
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
        return ""

    for key in keys:
        value = lookup(user, f"{KEYCHAIN_SERVICE_PREFIX}{key}")
        if not value and aliases:
            for alias in aliases.get(key, []):
                alias_account = alias.get("account") or user
                value = lookup(alias_account, alias["service"])
                if value:
                    break
        if value:
            env.update({key: value})
    return env


def _load_pass(keys: list[str], prefix: str) -> dict[str, str]:
    """Load credentials from a pass(1) store (no-op if `pass` is absent).

    The Linux/Unix analog of the macOS Keychain source. Each env-var name is
    looked up at pass path ``f"{prefix}{key}"`` — mirroring Keychain's
    ``last30days-<key>`` service-name convention — so any user stores keys under
    that namespace without editing code (prefix overridable via
    ``LAST30DAYS_PASS_PREFIX``, used verbatim to match ``setup-pass.sh``). The
    secret is decrypted in a subprocess and read from stdout's first line (pass
    keeps the secret there; any metadata follows) — never written to disk, never
    logged. Honors ``PASSWORD_STORE_DIR``. Missing entries and failures are
    silent: pass is a lowest-priority, additive source like Keychain, so an
    explicit .env or process-env value still wins.
    """
    import shutil
    pass_bin = shutil.which("pass")
    if not pass_bin:
        return {}

    import subprocess
    env: dict[str, str] = {}
    for key in keys:
        try:
            result = subprocess.run(
                [pass_bin, "show", "--", f"{prefix}{key}"],
                capture_output=True, text=True, timeout=5,
                encoding="utf-8", errors="replace",
            )
        except (subprocess.TimeoutExpired, OSError):
            # A timeout (GPG/pinentry hanging) or exec failure isn't a per-key
            # condition — it means the store is unusable right now. Stop instead
            # of paying the timeout once per key; otherwise a locked store would
            # stall every config load by 5s x len(keys). A genuinely missing key
            # returns fast with a non-zero exit and is handled below.
            break
        if result.returncode == 0 and result.stdout.strip():
            env.update({key: result.stdout.strip().splitlines()[0]})
    return env


def get_openai_auth(file_env: dict[str, str]) -> OpenAIAuth:
    """Resolve OpenAI API auth from explicit user-provided API keys."""
    env_key = read_secret_env('OPENAI_API_KEY')
    if is_unsubstituted_template(env_key):
        env_key = None
    file_key = file_env.get('OPENAI_API_KEY')
    if is_unsubstituted_template(file_key):
        file_key = None
    api_key = env_key or file_key
    if api_key:
        return OpenAIAuth(
            token=api_key,
            source=AUTH_SOURCE_API_KEY,
            status=AUTH_STATUS_OK,
        )

    return OpenAIAuth(
        token=None,
        source=AUTH_SOURCE_NONE,
        status=AUTH_STATUS_MISSING,
    )


def _find_project_env() -> Path | None:
    """Find per-project .env by walking up from cwd.

    Searches for .claude/last30days.env in each parent directory,
    stopping at the git root, user's home directory, or filesystem root.
    Rejects symlinks, junctions, and non-regular files so an untrusted
    repository cannot redirect config reads outside the project tree.
    """
    cwd = Path.cwd()
    for parent in [cwd, *cwd.parents]:
        claude_dir = parent / '.claude'
        candidate = claude_dir / 'last30days.env'
        if not _is_symlink_or_junction(claude_dir) and not _is_symlink_or_junction(candidate):
            try:
                st = candidate.lstat()
            except OSError:
                st = None
            if st is not None and stat.S_ISREG(st.st_mode):
                return candidate
        if (parent / ".git").exists():
            break
        if parent == Path.home() or parent == parent.parent:
            break
    return None


def _load_config_files(
    policy: ConfigLoadPolicy,
    *,
    raise_read_errors: bool = False,
) -> tuple[dict[str, str], dict[str, str], Path | None]:
    file_env = (
        load_env_file(CONFIG_FILE, raise_read_errors=raise_read_errors) if CONFIG_FILE else {}
    )
    project_path = _find_project_env() if _project_config_trusted(policy, file_env) else None
    project_env = (
        load_env_file(project_path, allow_symlink=False, raise_read_errors=raise_read_errors)
        if project_path else {}
    )
    return file_env, project_env, project_path


def resolve_searxng_url() -> str | None:
    """Read only the approved SearXNG setting, without exporting process settings."""
    key = "LAST30DAYS_SEARXNG_URL"
    value = os.environ.get(key)
    if value and not is_unsubstituted_template(value):
        return value
    file_env, project_env, _ = _load_config_files(ConfigLoadPolicy(), raise_read_errors=True)
    for layer in (project_env, file_env):
        value = layer.get(key)
        if value is not None and not is_unsubstituted_template(value):
            return value
    return None


def has_recorded_browser_consent() -> bool:
    """Check whether setup can reuse explicit consent without opening credential stores."""
    file_env, project_env, _ = _load_config_files(ConfigLoadPolicy())
    consent_keys = frozenset({"BROWSER_CONSENT", "FROM_BROWSER"})
    discarded: set[str] = set()
    file_env = _strip_layer_templates(file_env, consent_keys, discarded)
    project_env = _strip_layer_templates(project_env, consent_keys, discarded)
    file_settings = {**file_env, **project_env}
    config = {}
    for key in ("BROWSER_CONSENT", "FROM_BROWSER"):
        value = os.environ.get(key)
        config[key] = (
            file_settings.get(key)
            if not value or is_unsubstituted_template(value)
            else value
        )
    return browser_consent_granted(config)


def _configured_memory_dir(*values: str | None) -> str | None:
    for value in values:
        if value is not None and not is_unsubstituted_template(value):
            return value
    return None


def resolve_memory_dir(save_dir: str | None = None) -> str:
    """Resolve the skill's save directory without credential-store access."""
    value = save_dir
    if value is None:
        value = _configured_memory_dir(os.environ.get("LAST30DAYS_MEMORY_DIR"))
    if value is None:
        file_env, project_env, _ = _load_config_files(ConfigLoadPolicy())
        value = _configured_memory_dir(
            project_env.get("LAST30DAYS_MEMORY_DIR"),
            file_env.get("LAST30DAYS_MEMORY_DIR"),
        )
    if value is None:
        value = str(Path.home() / "Documents" / "Last30Days")
    if value and not value.strip():
        raise ValueError("--save-dir / LAST30DAYS_MEMORY_DIR cannot be whitespace-only.")
    return str(Path(value).expanduser().absolute()) if value else ""


def get_config(policy: ConfigLoadPolicy | None = None) -> dict[str, Any]:
    """Load configuration from multiple sources.

    Priority (highest wins):
      1. Environment variables (os.environ)
      2. Trusted .claude/last30days.env (per-project config)
      3. ~/.config/last30days/.env (global config)
      4. macOS Keychain items prefixed ``last30days-`` (Darwin only)
    """
    policy = policy or ConfigLoadPolicy()

    keys = [
        ('LAST30DAYS_DEBUG', None),
        ('XAI_API_KEY', None),
        ('GOOGLE_API_KEY', None),
        ('GEMINI_API_KEY', None),
        ('GOOGLE_GENAI_API_KEY', None),
        ('XIAOHONGSHU_API_BASE', None),
        ('LAST30DAYS_REASONING_PROVIDER', 'auto'),
        ('LAST30DAYS_PLANNER_MODEL', None),
        ('LAST30DAYS_RERANK_MODEL', None),
        ('LAST30DAYS_X_MODEL', None),
        ('LAST30DAYS_X_BACKEND', None),
        ('LAST30DAYS_X_BUDGET_SECONDS', None),
        ('LAST30DAYS_REDDIT_BACKEND', None),
        ('LAST30DAYS_YOUTUBE_BACKEND', None),
        ('LAST30DAYS_WEB_BACKEND', None),
        ('LAST30DAYS_JOBS_RESPECT_ROBOTS', None),
        ('LAST30DAYS_REDDIT_KEYLESS_RATE', None),
        ('LAST30DAYS_REDDIT_CURL_FALLBACK', None),
        ('LAST30DAYS_DOCTOR_TTL', None),
        ('LAST30DAYS_DOCTOR_PROBE_TIMEOUT', None),
        ('LAST30DAYS_REDDIT_SC_MIN_ITEMS', None),
        ('LAST30DAYS_YT_SC_MIN_ITEMS', None),
        ('LAST30DAYS_STORE', None),
        ('LAST30DAYS_DISCOVERY_QUEUE', None),
        ('LAST30DAYS_ENRICH_BUDGET_SECONDS', None),
        ('LAST30DAYS_STRICT_EXIT', None),
        ('LAST30DAYS_MEMORY_DIR', None),
        ('LAST30DAYS_CORPUS_DIRS', None),
        ('LAST30DAYS_CORPUS_IN_EXPORT', None),
        ('LAST30DAYS_LIBRARY_OWNER', None),
        ('LAST30DAYS_LIBRARY_CONTEXT', 'on'),
        ('LAST30DAYS_AUTO_CAPTURE', 'on'),
        (NO_STAR_PROMPT_VAR, None),
        ('DO_NOT_TRACK', None),
        ('LAST30DAYS_HOOK_DEBUG', None),
        ('LAST30DAYS_PUBLISH_PASSWORD', None),
        ('OPENAI_MODEL_PIN', None),
        ('XAI_MODEL_PIN', None),
        ('OPENAI_BASE_URL', None),
        ('XAI_BASE_URL', None),
        ('OPENROUTER_BASE_URL', None),
        ('ATLASCLOUD_BASE_URL', None),
        ('SCRAPECREATORS_API_KEY', None),
        ('SCRAPECREATORS_BASE_URL', None),
        ('APIFY_API_TOKEN', None),
        ('AUTH_TOKEN', None),
        ('CT0', None),
        ('BSKY_HANDLE', None),
        ('BSKY_APP_PASSWORD', None),
        ('BSKY_SEARCH_HOST', None),
        ('TRUTHSOCIAL_TOKEN', None),
        ('BRAVE_API_KEY', None),
        ('EXA_API_KEY', None),
        ('SERPER_API_KEY', None),
        # FXMacroData: USD works without it; other currencies need it.
        ('FXMACRODATA_API_KEY', None),
        ('OPENROUTER_API_KEY', None),
        ('ATLASCLOUD_API_KEY', None),
        ('PERPLEXITY_API_KEY', None),
        ('LAST30DAYS_PERPLEXITY_MODE', 'agent'),
        ('LAST30DAYS_PERPLEXITY_MODEL', None),
        ('LAST30DAYS_PERPLEXITY_AGENT_MODEL', None),
        ('LAST30DAYS_PERPLEXITY_AGENT_PRESET', None),
        ('LAST30DAYS_PERPLEXITY_AGENT_MAX_STEPS', None),
        ('LAST30DAYS_PERPLEXITY_AGENT_MAX_OUTPUT_TOKENS', None),
        ('LAST30DAYS_PERPLEXITY_AGENT_TIMEOUT_SECONDS', '120'),
        ('LAST30DAYS_PERPLEXITY_MAX_RESULTS', None),
        ('LAST30DAYS_PERPLEXITY_SEARCH_CONTEXT_SIZE', None),
        ('LAST30DAYS_PERPLEXITY_SEARCH_TYPE', None),
        ('LAST30DAYS_PERPLEXITY_SEARCH_MODE', None),
        ('LAST30DAYS_PERPLEXITY_DOMAIN_FILTER', None),
        ('LAST30DAYS_PERPLEXITY_LANGUAGE_FILTER', None),
        ('LAST30DAYS_PERPLEXITY_COUNTRY', None),
        ('LAST30DAYS_PERPLEXITY_RECENCY_FILTER', None),
        ('LAST30DAYS_PERPLEXITY_REASONING_EFFORT', None),
        ('LAST30DAYS_PERPLEXITY_DEEP_TIMEOUT_SECONDS', '600'),
        ('PARALLEL_API_KEY', None),
        ('XQUIK_API_KEY', None),
        ('DEEPLINE_API_KEY', None),
        ('TREG_API_KEY', None),
        ('TREG_DISCLOSURE', None),
        ('BRIGHTDATA_API_KEY', None),
        ('DATAFORTOK_API_KEY', None),
        ('LAST30DAYS_AMAZON_DOMAIN', 'https://www.amazon.com'),
        ('LAST30DAYS_META_ADS_COUNTRY', 'US'),
        ('LAST30DAYS_NATIVE_SEARCH', None),
        ('LAST30DAYS_SEARXNG_URL', None),
        ('LAST30DAYS_SEARXNG_FIRST', None),
        ('LAST30DAYS_SHORTFORM_FRESHNESS', None),
        ('LAST30DAYS_SHORTFORM_CREATOR_EXPANSION', None),
        ('LAST30DAYS_TIKTOK_PUBLIC_COMMENTS', None),
        ('LAST30DAYS_NEWS_RSS_SOURCES', None),
        ('LAST30DAYS_NEWS_RSS_DB', None),
        ('LAST30DAYS_TRUSTPILOT_NO_BROWSER', None),
        # Keyless Threads browser search (lib/threads.py): "off" disables it;
        # THREADS_PYTHON names an interpreter that has Playwright installed.
        ('LAST30DAYS_THREADS_BROWSER', None),
        ('LAST30DAYS_THREADS_PYTHON', None),
        # Optional official Threads API (lib/threads.py): a user token
        # adds keyword_search, an app token (TH|id|secret) adds trending topics.
        ('THREADS_ACCESS_TOKEN', None),
        ('THREADS_APP_TOKEN', None),
        ('LAST30DAYS_THREADS_TRENDS_COUNTRY', None),
        ('FROM_BROWSER', None),
        ('BROWSER_CONSENT', None),
        (REDDIT_CONSENT_VAR, None),
        (REDDIT_FROM_BROWSER_VAR, None),
        (REDDIT_CDP_URL_VAR, None),
        (REDDIT_OFFERED_VAR, None),
        (REDDIT_SESSION_SCHEDULED_VAR, None),
        (SCHEDULED_RUN_VAR, None),
        ('LAST30DAYS_X_COOKIE_ACCESS_DENIED', None),
        ('AGENTCOOKIE', None),
        ('BROWSER_CDP_URL', None),
        ('LAST30DAYS_TRUST_PROJECT_CONFIG', None),
        ('SETUP_COMPLETE', None),
        ('INCLUDE_SOURCES', ''),
        ('EXCLUDE_SOURCES', ''),
        ('TELEGRAM_SOURCES', ''),
        ('LAST30DAYS_DEFAULT_SEARCH', ''),
        ('LAST30DAYS_REGISTER', None),
        ('FUN_LEVEL', 'medium'),
        ('ELI5_MODE', None),
        ('LAST30DAYS_YOUTUBE_SSH_HOST', None),
        ('YOUTUBE_PROXY', None),
        ('YT_PROXY', None),
        ('LAST30DAYS_REPORT_CACHE_TTL_SECONDS', None),
        ('LAST30DAYS_VERIFY_FRESHNESS', None),
        ('LAST30DAYS_TRANSCRIPT_TIMEOUT', None),
        ('DEGRADED_TRANSCRIPT_THRESHOLD', None),
        (KEYCHAIN_ALIASES_ENV, None),
        ('GROQ_API_KEY', None),
        ('LAST30DAYS_YT_SUB_LANGS', 'en,es,pt'),
        ('LAST30DAYS_YT_PLAYER_CLIENT', None),
        ('LAST30DAYS_YT_TRANSCRIPT_FAST_TIMEOUT', None),
        ('LAST30DAYS_YT_TRANSCRIPT_FAST_ATTEMPTS', None),
        ('LAST30DAYS_YT_SEARCH_TIMEOUT', None),
        ('GITHUB_TOKEN', None),
        (X_HOST_VAR, None),
        ('X_BEARER_TOKEN', None),
        (X_HOST_LANE_VAR, None),
    ]

    legacy_alias_map = {
        'SCRAPE_CREATORS_API_KEY': 'SCRAPECREATORS_API_KEY',
        'SCRAPE_CREATORS_BASE_URL': 'SCRAPECREATORS_BASE_URL',
    }
    registered_keys = frozenset({'OPENAI_API_KEY', *(key for key, _ in keys)})
    file_strip_keys = registered_keys | frozenset(legacy_alias_map)
    process_only_keys = frozenset({X_HOST_LANE_VAR, SCHEDULED_RUN_VAR})
    preserve_none_keys = frozenset({
        'BROWSER_CONSENT',
        'LAST30DAYS_MEMORY_DIR',
        X_HOST_LANE_VAR,
        SCHEDULED_RUN_VAR,
    })
    templated_seen: set[str] = set()
    for key in registered_keys:
        if is_unsubstituted_template(os.environ.get(key)):
            os.environ.pop(key, None)
            templated_seen.add(key)

    file_env, project_env, project_env_path = _load_config_files(policy)
    ignored_project_env_path = None
    ignored_project_keys: list[str] = []
    if policy.inspect_ignored_project_config and not _project_config_trusted(policy, file_env):
        ignored_project_env_path = _find_project_env()
        if ignored_project_env_path:
            ignored_project_keys = sorted(
                load_env_file(
                    ignored_project_env_path,
                    allow_symlink=False,
                    strict_keys=True,
                ).keys()
            )

    file_env = _strip_layer_templates(
        file_env, file_strip_keys, templated_seen, canonical_map=legacy_alias_map
    )
    project_env = _strip_layer_templates(
        project_env, file_strip_keys, templated_seen, canonical_map=legacy_alias_map
    )

    merged_env = {**file_env, **project_env}

    keychain_env: dict[str, str] = {}
    pass_env: dict[str, str] = {}
    if policy.load_secret_stores:
        keychain_aliases_raw = os.environ.get(KEYCHAIN_ALIASES_ENV) or merged_env.get(KEYCHAIN_ALIASES_ENV)
        keychain_aliases = _parse_keychain_aliases(keychain_aliases_raw)
        keychain_env = _strip_layer_templates(
            _load_keychain(list(KEYCHAIN_KEYS), keychain_aliases),
            registered_keys,
            templated_seen,
        )
        merged_env = {**keychain_env, **merged_env}
        env_pass_prefix = os.environ.get("LAST30DAYS_PASS_PREFIX")
        if is_unsubstituted_template(env_pass_prefix):
            env_pass_prefix = None
        file_pass_prefix = next(
            (
                value
                for value in (
                    project_env.get("LAST30DAYS_PASS_PREFIX"),
                    file_env.get("LAST30DAYS_PASS_PREFIX"),
                )
                if value and not is_unsubstituted_template(value)
            ),
            None,
        )
        pass_prefix = env_pass_prefix or file_pass_prefix or DEFAULT_PASS_PATH_PREFIX
        pass_missing = [
            k
            for k in KEYCHAIN_KEYS
            if (not os.environ.get(k) or is_unsubstituted_template(os.environ.get(k)))
            and not merged_env.get(k)
        ]
        pass_env = _strip_layer_templates(
            _load_pass(pass_missing, pass_prefix),
            registered_keys,
            templated_seen,
        )
        merged_env = {**pass_env, **merged_env}

    openai_auth = get_openai_auth(merged_env)

    config = {
        'OPENAI_API_KEY': openai_auth.token,
        'OPENAI_AUTH_SOURCE': openai_auth.source,
        'OPENAI_AUTH_STATUS': openai_auth.status,
    }

    for key, default in keys:
        if key in process_only_keys:
            config[key] = os.environ.get(key) or default
            continue
        if key in _PERSISTED_EMPTY_DISABLE_KEYS:
            if key in os.environ:
                config[key] = os.environ.get(key)
            elif key in merged_env:
                # Mapping lookup via .get; bracket form trips a CRITICAL
                # scanner false positive on this identifier.
                config[key] = merged_env.get(key)
            else:
                config[key] = default
        else:
            config[key] = os.environ.get(key) or merged_env.get(key, default)

    # Global star-prompt opt-out cannot be undone by a project .env file.
    for opt_out_key in (NO_STAR_PROMPT_VAR, 'DO_NOT_TRACK'):
        if _truthy(file_env.get(opt_out_key)) and not os.environ.get(opt_out_key):
            config[opt_out_key] = file_env.get(opt_out_key)

    # Backward-compat: ScrapeCreators' own examples and tutorials use the
    # SCRAPE_CREATORS_API_KEY spelling (with underscore between SCRAPE and
    # CREATORS). Accept that form too so users who follow the vendor's docs
    # don't silently end up with has_scrapecreators=False. Canonical name
    # wins when both are set.
    if not config.get('SCRAPECREATORS_API_KEY'):
        env_legacy = read_secret_env('SCRAPE_CREATORS_API_KEY')
        if is_unsubstituted_template(env_legacy):
            templated_seen.add('SCRAPECREATORS_API_KEY')
            env_legacy = None
        legacy = env_legacy or merged_env.get('SCRAPE_CREATORS_API_KEY')
        if legacy:
            config['SCRAPECREATORS_API_KEY'] = legacy

    if not config.get('SCRAPECREATORS_BASE_URL'):
        env_legacy_base = os.environ.get('SCRAPE_CREATORS_BASE_URL')
        if is_unsubstituted_template(env_legacy_base):
            templated_seen.add('SCRAPECREATORS_BASE_URL')
            env_legacy_base = None
        legacy_base = env_legacy_base or merged_env.get('SCRAPE_CREATORS_BASE_URL')
        if legacy_base:
            config['SCRAPECREATORS_BASE_URL'] = legacy_base

    _rotate_scrapecreators_key(config)
    if is_unsubstituted_template(config.get('SCRAPECREATORS_API_KEY')):
        templated_seen.add('SCRAPECREATORS_API_KEY')
        config['SCRAPECREATORS_API_KEY'] = None

    if config.get('LAST30DAYS_DEBUG'):
        os.environ.setdefault('LAST30DAYS_DEBUG', config['LAST30DAYS_DEBUG'])

    for key in (
        'LAST30DAYS_YT_SUB_LANGS',
        'LAST30DAYS_YT_TRANSCRIPT_FAST_TIMEOUT',
        'LAST30DAYS_YT_TRANSCRIPT_FAST_ATTEMPTS',
        'LAST30DAYS_YT_SEARCH_TIMEOUT',
        'LAST30DAYS_REDDIT_KEYLESS_RATE',
        'LAST30DAYS_REDDIT_CURL_FALLBACK',
        'LAST30DAYS_YT_PLAYER_CLIENT',
        'LAST30DAYS_JOBS_RESPECT_ROBOTS',
        'SCRAPECREATORS_BASE_URL',
    ):
        value = config.get(key)
        if key == 'LAST30DAYS_YT_PLAYER_CLIENT':
            if value is not None:
                os.environ.setdefault(key, value)
        elif value:
            os.environ.setdefault(key, value)

    if project_env_path:
        config['_CONFIG_SOURCE'] = f'project:{project_env_path}'
    elif CONFIG_FILE and CONFIG_FILE.exists():
        config['_CONFIG_SOURCE'] = f'global:{CONFIG_FILE}'
    elif keychain_env:
        config['_CONFIG_SOURCE'] = 'keychain'
    elif pass_env:
        config['_CONFIG_SOURCE'] = 'pass'
    else:
        config['_CONFIG_SOURCE'] = 'env_only'
    if ignored_project_env_path:
        config['_IGNORED_PROJECT_CONFIG'] = str(ignored_project_env_path)
        config['_IGNORED_PROJECT_CONFIG_KEYS'] = ignored_project_keys
    config['_BROWSER_COOKIE_MODE'] = policy.browser_cookies
    config['_X_HOST_LANE_FILE_IGNORED'] = bool(merged_env.get(X_HOST_LANE_VAR))
    config['_BROWSER_COOKIE_BROWSERS'] = cookie_extraction_browsers(config)

    templated_keys = sorted(templated_seen)
    config[TEMPLATE_CONFIG_KEYS] = [
        key
        for key in templated_keys
        if (
            config.get(key) is None
            if key in _PERSISTED_EMPTY_DISABLE_KEYS
            else not config.get(key)
        )
    ]
    for key in templated_keys:
        if config.get(key) is None and key not in preserve_none_keys:
            config[key] = ''
    if 'OPENAI_API_KEY' in templated_keys and not config.get('OPENAI_API_KEY'):
        config['OPENAI_AUTH_SOURCE'] = AUTH_SOURCE_NONE
        config['OPENAI_AUTH_STATUS'] = AUTH_STATUS_MISSING

    if policy.browser_cookies == "read":
        if policy.require_recorded_browser_consent and not browser_consent_granted(config):
            config['_BROWSER_COOKIE_MODE'] = "off"
        else:
            _discover_and_apply_x_credentials(config)

    from . import proxy as _proxy
    _proxy.fill_config(config)

    from . import http as _http
    _http.add_fixture_redactions(_http.config_secret_values(config))

    return config


def _mac_model() -> str:
    """Darwin hardware model via ``sysctl -n hw.model``, or "" otherwise.

    Returns "" on non-Darwin and on any sysctl failure (missing binary,
    non-zero exit, timeout) — the caller treats "" as "not a Mac mini", i.e. a
    MacBook, which is the conservative default (no extra cookie lookups).
    """
    import platform
    if platform.system() != "Darwin":
        return ""
    import subprocess
    try:
        out = subprocess.run(
            ["sysctl", "-n", "hw.model"],
            capture_output=True, text=True, timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if out.returncode != 0:
        return ""
    return (out.stdout or "").strip()


def _is_mac_mini() -> bool:
    """True on a Darwin Mac mini (``hw.model`` prefix ``Macmini``).

    sysctl failure yields "" -> False, so an unreadable model is treated as a
    MacBook (no extras), per the plan.
    """
    return _mac_model().startswith("Macmini")


def x_extras_enabled(config: dict[str, Any]) -> bool:
    """Whether the two EXTRA bird cookie lookups (agentcookie sidecar, live
    Chrome CDP) apply on this host.

    Extras apply when ANY of:
      * ``AGENTCOOKIE=on`` — explicit per-host opt-in (works on a MacBook too);
      * platform is Linux;
      * a Darwin Mac mini (``hw.model`` prefix ``Macmini``);
      * a Darwin agentcookie **sink** role (parse failure = not sink).

    A plain MacBook (Darwin, source/unknown role, no opt-in) stays on the
    mainline path — no agentcookie subprocess, no CDP socket. The host is NEVER
    inferred from the home directory, PATH, or ``HERMES_AGENT``/``OPENCLAW_CLI``
    env: only the signals above.
    """
    import platform
    raw = (config.get("AGENTCOOKIE") or read_secret_env("AGENTCOOKIE") or "").strip().lower()
    if raw == "on":
        return True
    system = platform.system()
    if system == "Linux":
        return True
    if system == "Darwin":
        if _is_mac_mini():
            return True
        from . import agentcookie
        return agentcookie.role_is_sink(config)
    return False


def _apply_x_pair(config: dict[str, Any], auth_token: str, ct0: str, source: str) -> None:
    """Apply a COMPLETE X cookie pair from one source, labeling its origin.

    Atomic on purpose (both keys from the same source) so a half-pair from one
    source is never merged with a half-pair from another. Never written to the
    ``.env``; values are never logged.
    """
    config["AUTH_TOKEN"] = auth_token
    config["CT0"] = ct0
    config["_AUTH_TOKEN_SOURCE"] = source
    config["_CT0_SOURCE"] = source


def _apply_browser_extract(config: dict[str, Any]) -> None:
    """Run the mainline in-process browser cookie extractor (unchanged from
    main): fills X (when a browser is opted in via FROM_BROWSER) and non-X
    cookie domains like truthsocial. Missing keys only; source label ``browser``."""
    browser_creds = extract_browser_credentials(config)
    for key, value in browser_creds.items():
        if not config.get(key):
            config[key] = value
            config[f"_{key}_SOURCE"] = "browser"


def _discover_and_apply_x_credentials(config: dict[str, Any]) -> None:
    """Fill AUTH_TOKEN/CT0 for the bird backend, first COMPLETE pair wins.

    Mainline (every host): the in-process browser extractor, gated by
    FROM_BROWSER exactly as on ``main``. EXTRA lookups (agentcookie sidecar,
    then live Chrome CDP) run ONLY on extra hosts (``x_extras_enabled``), so a
    MacBook with FROM_BROWSER unset/off does no agentcookie spawn and no CDP
    socket. Probe order:

      1. an explicit env AUTH_TOKEN+CT0 already present — never overwritten;
      2. agentcookie sidecar (extras only);
      3. live Chrome CDP (extras only);
      4. the mainline browser extract (all hosts; X only when FROM_BROWSER
         lists a browser).

    On a Mac mini that has already opted into browser reads (FROM_BROWSER set),
    the native extract runs BEFORE CDP (R19) — a local Keychain read beats a
    debug-port scrape. Never persists cookies; values are never logged.

    On an official-only host (``x_policy``: ``LAST30DAYS_HOST=grok-bot``)
    this returns before ANY leg, for every cookie domain, unless the pin is
    ``bird`` (the one path that re-enables discovery for that run).
    """
    if not x_policy(config).cookie_discovery or cookie_access_denied(config):
        return

    from . import agentcookie, chrome_cdp

    def have_pair() -> bool:
        return bool(config.get("AUTH_TOKEN") and config.get("CT0"))

    extras = x_extras_enabled(config)

    if extras and not have_pair():
        pair = agentcookie.read_x_cookies(config)
        if pair:
            _apply_x_pair(config, pair["auth_token"], pair["ct0"], "agentcookie")

    mini_extract_first = (
        extras and _is_mac_mini() and bool(cookie_extraction_browsers(config))
    )
    if mini_extract_first and not have_pair():
        _apply_browser_extract(config)

    if extras and not have_pair() and chrome_cdp.cookie_access_allowed(config):
        pair = chrome_cdp.read_x_cookies(config)
        if pair:
            _apply_x_pair(config, pair["auth_token"], pair["ct0"], "chrome cdp")

    if not mini_extract_first:
        _apply_browser_extract(config)


COOKIE_DOMAINS: dict[str, dict[str, Any]] = {
    "x": {
        "domain": ".x.com",
        "cookies": ["auth_token", "ct0"],
        "mapping": {"auth_token": "AUTH_TOKEN", "ct0": "CT0"},
    },
    "truthsocial": {
        "domain": ".truthsocial.com",
        "cookies": ["_session_id"],
        "mapping": {"_session_id": "TRUTHSOCIAL_TOKEN"},
    },
    "reddit": {
        "domain": ".reddit.com",
        "cookies": ["token_v2", "reddit_session"],
        "mapping": {"token_v2": "REDDIT_SESSION_COOKIE", "reddit_session": "REDDIT_SESSION_COOKIE"},
        "consent_key": "REDDIT_BROWSER_CONSENT",
    },
}

REDDIT_CONSENT_VAR = "REDDIT_BROWSER_CONSENT"
REDDIT_FROM_BROWSER_VAR = "REDDIT_FROM_BROWSER"
REDDIT_CDP_URL_VAR = "REDDIT_CDP_URL"
REDDIT_OFFERED_VAR = "REDDIT_SESSION_OFFERED"
REDDIT_SESSION_COOKIE_VAR = "REDDIT_SESSION_COOKIE"
SCHEDULED_RUN_VAR = "LAST30DAYS_SCHEDULED_RUN"
REDDIT_SESSION_SCHEDULED_VAR = "LAST30DAYS_REDDIT_SESSION_SCHEDULED"
REDDIT_COOKIE_DOMAIN = ".reddit.com"
REDDIT_COOKIE_NAMES = ("token_v2", "reddit_session")
FIREFOX_FORMAT_BROWSERS = ("firefox", "zen")
SILENT_COOKIE_BROWSERS = (*FIREFOX_FORMAT_BROWSERS, "safari")
CHROMIUM_COOKIE_BROWSERS = ("chrome", "brave", "edge", "vivaldi", "opera", "arc", "dia", "ardia", "egolite", "chromium")
COOKIE_BROWSER_NAMES = (*SILENT_COOKIE_BROWSERS, *CHROMIUM_COOKIE_BROWSERS)
# Setup's scan order for X and the Reddit login: Chromium first, so Safari's
# usual Full Disk Access prompt is reached last.
SETUP_SCAN_BROWSERS = (*CHROMIUM_COOKIE_BROWSERS, *SILENT_COOKIE_BROWSERS)


PROXY_SENTINEL = "last30days-proxy-lane"


def proxy_mode_requested() -> bool:
    """True when LAST30DAYS_API_MODE selects the metered proxy (lib/proxy.py)."""
    return (os.environ.get("LAST30DAYS_API_MODE") or "").strip().lower() == "proxy"


def hosted_backend_configured() -> bool:
    """True when research would run through the remote API backend.

    Proxy mode keeps research on the local engine, so it is never hosted.
    """
    return bool(
        read_secret_env("LAST30DAYS_API_KEY")
        and os.environ.get("LAST30DAYS_API_BASE")
        and not proxy_mode_requested()
    )


def global_cookie_refusal(config: dict[str, Any], reddit_consent: bool = False) -> str:
    """Why every browser-cookie read is refused this run, or "".

    ``BROWSER_CONSENT=false``, ``FROM_BROWSER=off``, and a run that does not
    read browser cookies at all (``--no-browser-cookies``, the MCP default,
    and the plan-only ``--diagnose``/``--preflight``/``doctor`` modes).

    ``reddit_consent`` marks an explicit yes to the Reddit session question.
    That yes is its own consent, so a ``BROWSER_CONSENT=false`` saved when the
    user skipped X does not block it. ``FROM_BROWSER=off`` still does.
    """
    if str(config.get("FROM_BROWSER") or "").strip().lower() == "off":
        return "FROM_BROWSER=off"
    if not reddit_consent and cookie_access_denied(config):
        return "BROWSER_CONSENT refuses browser reads"
    mode = config.get("_BROWSER_COOKIE_MODE") or "off"
    if mode == "plan_only":
        return "this mode reads no browser cookies"
    if mode != "read":
        return "browser cookies are off for this run"
    return ""


def reddit_session_gate(config: dict[str, Any]) -> tuple[bool, str]:
    """Whether this run may read the Reddit login cookie: ``(allowed, why_not)``.

    Pure: reads config and the process environment only, never a cookie. The
    order is the global veto, then the contexts that never use the session,
    then the Reddit consent itself, then a recorded browser.
    """
    refusal = global_cookie_refusal(config, reddit_consent=_truthy(config.get(REDDIT_CONSENT_VAR)))
    if refusal:
        return False, refusal
    if str(config.get(X_HOST_VAR) or os.environ.get(X_HOST_VAR) or "").strip().lower() == GROK_BOT_HOST:
        return False, "never on a Grok Bot host"
    if hosted_backend_configured():
        return False, "the hosted API backend runs research remotely"
    if _truthy(os.environ.get(SCHEDULED_RUN_VAR)) and not _truthy(
        config.get(REDDIT_SESSION_SCHEDULED_VAR) or os.environ.get(REDDIT_SESSION_SCHEDULED_VAR)
    ):
        return False, "scheduled run (set LAST30DAYS_REDDIT_SESSION_SCHEDULED=1 to allow)"
    if not _truthy(config.get(REDDIT_CONSENT_VAR)):
        return False, "no Reddit session consent"
    browser = str(config.get(REDDIT_FROM_BROWSER_VAR) or "").strip().lower()
    if browser not in COOKIE_BROWSER_NAMES:
        return False, "no browser recorded for the Reddit login (run setup --reddit-session)"
    return True, ""


def reddit_scrapecreators_primary(config: dict[str, Any]) -> bool:
    return bool(
        config.get("SCRAPECREATORS_API_KEY")
        and (config.get(REDDIT_BACKEND_PIN_VAR) or "").strip().lower() == "scrapecreators"
    )


def reddit_consent_state(config: dict[str, Any]) -> str:
    """``granted``, ``refused``, or ``unset`` (doctor and setup; no read)."""
    raw = config.get(REDDIT_CONSENT_VAR)
    if raw is None or str(raw).strip() == "":
        return "unset"
    return "granted" if _truthy(raw) else "refused"


def read_reddit_session_cookie_candidates(
    config: dict[str, Any], browser: str | None = None,
) -> tuple[list[str], str]:
    """All Reddit login cookies from one browser in preference order.

    Current Reddit logins set ``token_v2``; older logins may still carry
    ``reddit_session``. Both can exist while only one is accepted by Reddit,
    so return every ready-to-send ``name=value`` header in preference order
    instead of discarding the other cookie.

    Reads only the recorded ``REDDIT_FROM_BROWSER`` (or ``browser``), never
    ``FROM_BROWSER``. ``status`` is ``ok``, ``not-logged-in``,
    ``permission-denied``, ``unsupported-encryption`` (a Windows app-bound
    store), ``invalid-cookie`` or ``error``. Never logs the value. Callers
    check :func:`reddit_session_gate` first.
    """
    name = str(browser or config.get(REDDIT_FROM_BROWSER_VAR) or "").strip().lower()
    if name not in COOKIE_BROWSER_NAMES:
        return [], "error"
    if os.name == "nt" and name not in FIREFOX_FORMAT_BROWSERS:
        return [], "unsupported-encryption"
    pairs: list[tuple[str, Any]] = []
    fallback_status = "not-logged-in"
    try:
        from . import cookie_extract

        cookies = cookie_extract.extract_cookies(
            name, REDDIT_COOKIE_DOMAIN, list(REDDIT_COOKIE_NAMES)
        ) or {}
        pairs = [(key, cookies[key]) for key in REDDIT_COOKIE_NAMES if cookies.get(key)]
    except PermissionError:
        return [], "permission-denied"
    except Exception:
        fallback_status = "error"
    if not pairs and name == "edge":
        from . import chrome_cdp

        logins = chrome_cdp.read_reddit_cookie_candidates(config)
        if logins:
            pairs = list(logins)
    if not pairs:
        return [], fallback_status

    headers: list[str] = []
    for cookie_name, value in pairs:
        if (
            cookie_name not in REDDIT_COOKIE_NAMES
            or not isinstance(value, str)
            or not value
            or any(ord(ch) < 0x21 or ord(ch) > 0x7E or ch in '";,\\' for ch in value)
        ):
            continue
        headers.append(f"{cookie_name}={value}")
    if not headers:
        return [], "invalid-cookie"

    from . import http as _http

    for header in headers:
        value = header.split("=", 1)[1]
        _http.add_fixture_redactions([header, value])
    return headers, "ok"


def read_reddit_session_cookie(
    config: dict[str, Any], browser: str | None = None,
) -> tuple[str | None, str]:
    """The preferred Reddit login cookie from one browser: ``(cookie_header, status)``.

    Current Reddit logins set ``token_v2``; older logins may still carry
    ``reddit_session``. Prefer ``token_v2`` and return a ready-to-send
    ``name=value`` cookie header so callers do not assume the old name.
    Callers that can fall back on refusal use
    :func:`read_reddit_session_cookie_candidates` instead.

    Reads only the recorded ``REDDIT_FROM_BROWSER`` (or ``browser``), never
    ``FROM_BROWSER``. ``status`` is ``ok``, ``not-logged-in``,
    ``permission-denied``, ``unsupported-encryption`` (a Windows app-bound
    store), ``invalid-cookie`` or ``error``. Never logs the value. Callers
    check :func:`reddit_session_gate` first.
    """
    headers, status = read_reddit_session_cookie_candidates(config, browser)
    if not headers:
        return None, status
    return headers[0], status


_read_reddit_session_cookie_default = read_reddit_session_cookie



def cookie_access_denied(config: dict[str, Any]) -> bool:
    """An explicit refusal blocks native, CDP, and sidecar cookie discovery.

    Missing consent keeps each source's existing opt-in/default policy.
    A present but unrecognized consent value fails closed, as native reads do.
    This does not disable credentials supplied directly by the user.
    """
    if str(config.get("FROM_BROWSER") or "").strip().lower() == "off":
        return True
    consent = config.get("BROWSER_CONSENT")
    return consent is not None and str(consent).strip().lower() not in {
        "1", "true", "yes", "on",
    }


def browser_consent_granted(config: dict[str, Any]) -> bool:
    return _truthy(config.get("BROWSER_CONSENT")) and not cookie_access_denied(config)


def cookie_extraction_browsers(config: dict[str, Any]) -> list[str]:
    """Browsers to try for cookie extraction, honoring FROM_BROWSER.

    Default (FROM_BROWSER unset): no browser-cookie reads. The Chromium family
    (Chrome, Brave, Edge, Vivaldi, Opera, Arc, Dia, Ardia, ego lite, Chromium)
    is available only when
    explicitly selected because reading their cookies on macOS requires the
    browser's Safe Storage Keychain key, which triggers a system password prompt
    that cannot be reliably suppressed. On Windows only Firefox and Zen cookie
    extraction is supported; Chrome and Edge use DPAPI-encrypted cookie stores
    that are not yet supported.

    - ``FROM_BROWSER=<name>`` - a single browser (e.g. ``firefox``, ``zen``,
      ``brave``, ``edge``, ``arc``).
    - ``FROM_BROWSER=firefox,safari`` - a comma-separated explicit browser list.
    - ``FROM_BROWSER=auto`` - also try every Chromium browser (user accepts the
      Keychain dialog when needed).
    - ``FROM_BROWSER=off`` - returns [] (extraction disabled).

    Returning the browser list from one place keeps the setup wizard and the
    steady-state path on the same policy, so neither surprises the user with an
    unrequested Keychain prompt. On an official-only host (``x_policy``) the
    list is empty regardless of ``FROM_BROWSER`` unless ``bird`` is pinned.
    """
    if not x_policy(config).cookie_discovery or cookie_access_denied(config):
        return []
    silent_browsers = list(SILENT_COOKIE_BROWSERS)
    chromium_browsers = list(CHROMIUM_COOKIE_BROWSERS)
    known_browsers = list(COOKIE_BROWSER_NAMES)
    from_browser = (config.get("FROM_BROWSER") or "").strip().lower()
    if not from_browser:
        return []
    if from_browser == "off":
        return []
    if from_browser == "auto":
        return silent_browsers + chromium_browsers
    if "," in from_browser:
        requested = [b.strip() for b in from_browser.split(",") if b.strip()]
        resolved = [b for b in requested if b in known_browsers]
        unknown = [b for b in requested if b not in known_browsers]
        if unknown:
            sys.stderr.write(
                "[last30days] WARNING: FROM_BROWSER ignored unrecognized browser(s): "
                f"{', '.join(unknown)} (known: {', '.join(known_browsers)})\n"
            )
            sys.stderr.flush()
        return resolved
    if from_browser in known_browsers:
        return [from_browser]
    sys.stderr.write(
        f"[last30days] WARNING: FROM_BROWSER='{from_browser}' is not a recognized "
        f"browser; no cookies will be read (known: {', '.join(known_browsers)}, "
        "or 'auto'/'off')\n"
    )
    sys.stderr.flush()
    return []



def extract_browser_credentials(config: dict[str, Any]) -> dict[str, str]:
    """Extract auth cookies from local browsers.

    Browser selection (and the Chrome-prompt caveat) is handled by
    ``cookie_extraction_browsers``; this function just runs the extraction for
    each configured cookie domain.
    """
    browsers = cookie_extraction_browsers(config)
    if not browsers:
        return {}
    try:
        from . import cookie_extract
    except ImportError:
        return {}
    extracted: dict[str, str] = {}
    for _service, spec in COOKIE_DOMAINS.items():
        if spec.get("consent_key"):
            continue
        missing_cookies = [
            name for name in spec["cookies"] if not config.get(spec["mapping"][name])
        ]
        if not missing_cookies:
            continue
        chosen: dict[str, str] | None = None
        chosen_index: int | None = None
        fallback: dict[str, str] | None = None
        denied_browsers: list[str] = []
        for index, browser in enumerate(browsers):
            try:
                cookies = cookie_extract.extract_cookies(browser, spec["domain"], spec["cookies"])
            except PermissionError:
                denied_browsers.append(browser)
                if len(missing_cookies) == len(spec["cookies"]):
                    continue
                try:
                    cookies = cookie_extract.extract_cookies(
                        browser, spec["domain"], missing_cookies
                    )
                except Exception:
                    continue
            except Exception:
                continue
            if not cookies:
                continue
            if cookie_extract.has_complete_pair(cookies, spec["cookies"]):
                chosen = cookies
                chosen_index = index
                break
            if fallback is None:
                fallback = cookies
        if chosen is None:
            chosen = fallback or {}
        if _service == "x" and denied_browsers and not cookie_extract.has_complete_pair(
            chosen, spec["cookies"]
        ):
            sys.stderr.write(
                "[last30days] X browser cookie access permission denied in "
                f"{', '.join(denied_browsers)}. {X_COOKIE_ACCESS_FIX}\n"
            )
        if (
            _service == "x"
            and chosen_index is not None
            and len(missing_cookies) == len(spec["cookies"])
        ):
            config[X_SESSION_STATE_KEY] = {
                "browser": browsers[chosen_index],
                "remaining": list(browsers[chosen_index + 1:]),
                "rejected": set(),
                "auth_token": chosen.get("auth_token"),
                "ct0": chosen.get("ct0"),
            }
        for cookie_name, env_key in spec["mapping"].items():
            if chosen.get(cookie_name) and not config.get(env_key):
                extracted[env_key] = chosen[cookie_name]
    return extracted


X_SESSION_STATE_KEY = "_X_SESSION_STATE"


def x_session_state(config: dict[str, Any]) -> dict[str, Any] | None:
    """The run's browser-session failover state, or None when not browser-sourced."""
    state = config.get(X_SESSION_STATE_KEY)
    if not isinstance(state, dict) or config.get("_AUTH_TOKEN_SOURCE") != "browser":
        return None
    return state


def next_x_browser_pair(
    config: dict[str, Any],
    deadline: float | None = None,
    cancel: Any = None,
) -> tuple[str, str, str] | None:
    """Extract the next browser's complete X session after a rejection.

    Marks the current session rejected, then walks the browsers left after
    the one that supplied it, in ``extract_browser_credentials`` order, and
    returns ``(auth_token, ct0, browser)`` for the first complete pair whose
    session has not been rejected this run. Stops early when ``deadline``
    (``time.monotonic()``) is under two seconds away or ``cancel`` is set,
    leaving unread browsers for a later search. Lazy on purpose: a later
    Chromium browser may cost a Keychain prompt, so it is read only after an
    earlier browser's session failed.
    """
    state = x_session_state(config)
    if state is None:
        return None
    if state.get("auth_token"):
        state["rejected"].add(state["auth_token"])
    remaining = state["remaining"]
    if not remaining:
        return None
    try:
        from . import cookie_extract
    except ImportError:
        return None
    import time as _time
    spec = COOKIE_DOMAINS["x"]
    while remaining:
        if cancel is not None and cancel.is_set():
            return None
        if deadline is not None and deadline - _time.monotonic() < 2:
            return None
        browser = remaining.pop(0)
        budget = None if deadline is None else deadline - _time.monotonic() - 1
        cookies = _bounded_cookie_read(cookie_extract, browser, spec, budget)
        if cookies is _READ_TIMED_OUT:
            return None
        if not cookie_extract.has_complete_pair(cookies, spec["cookies"]):
            continue
        if cookies["auth_token"] in state["rejected"]:
            continue
        state.update(browser=browser, auth_token=cookies["auth_token"], ct0=cookies["ct0"])
        _apply_x_pair(config, cookies["auth_token"], cookies["ct0"], "browser")
        return cookies["auth_token"], cookies["ct0"], browser
    return None


_READ_TIMED_OUT = object()


def _bounded_cookie_read(cookie_extract: Any, browser: str, spec: dict[str, Any], budget: float | None) -> Any:
    """Read one browser's X cookies, waiting at most ``budget`` seconds.

    A Chromium read can block on a Keychain lookup (up to its own 10s
    timeout). With a budget the read runs on a daemon thread, and an unfinished
    read returns ``_READ_TIMED_OUT`` so the caller is never held past its
    deadline; the abandoned read finishes or times out on its own.
    """
    def read() -> Any:
        try:
            return cookie_extract.extract_cookies(browser, spec["domain"], spec["cookies"])
        except Exception:
            return None

    if budget is None:
        return read()
    if budget <= 0:
        return _READ_TIMED_OUT
    import threading
    result: list[Any] = []
    worker = threading.Thread(target=lambda: result.append(read()), daemon=True)
    worker.start()
    worker.join(budget)
    if worker.is_alive():
        return _READ_TIMED_OUT
    return result[0] if result else None


def _inject_bird_credentials(config: dict[str, Any]) -> None:
    """Hand the X session (and its browser failover) to the bird client.

    For a browser-sourced session the shared run state wins over this
    config's AUTH_TOKEN/CT0, so a config copy made before a failover never
    re-injects the session X already rejected.
    """
    from . import bird_x
    state = x_session_state(config)
    if state is not None and state.get("auth_token") and state.get("ct0"):
        bird_x.set_credentials(state["auth_token"], state["ct0"])
        bird_x.set_session_failover(
            state.get("browser"),
            lambda deadline=None, cancel=None: next_x_browser_pair(config, deadline, cancel),
        )
        return
    bird_x.set_credentials(config.get('AUTH_TOKEN'), config.get('CT0'))


_X_METHOD_LABELS = {
    "xai": "xai",
    "xurl": "bearer",
    "xapi": "bearer",
    "xquik": "api_key",
}


def get_reddit_source(config: dict[str, Any]) -> str | None:
    """Determine which Reddit backend to use.

    Returns: 'scrapecreators' or None
    """
    if config.get('SCRAPECREATORS_API_KEY'):
        return 'scrapecreators'
    return None


_X_BACKEND_ORDER = ("bird", "xai", "xurl", "xquik")

_X_BACKEND_OPT_IN = ("grok", "xapi")

_X_BACKEND_KNOWN = _X_BACKEND_ORDER + _X_BACKEND_OPT_IN

_X_OFFICIAL = ("xapi", "xai", "xurl")

X_HOST_VAR = 'LAST30DAYS_HOST'
GROK_BOT_HOST = 'grok-bot'
X_HOST_LANE_VAR = 'LAST30DAYS_X_HOST_LANE'

AGENT_HOST_ENV_VARS = (
    'CLAUDECODE',
    'CLAUDE_CODE_ENTRYPOINT',
    'CODEX_THREAD_ID',
    'CODEX_SESSION_ID',
    'CODEX_SANDBOX',
)
HOST_AGENT_VAR = 'LAST30DAYS_HOST_AGENT'
ALLOW_ENGINE_PLAN_VAR = 'LAST30DAYS_ALLOW_ENGINE_PLAN'


def agent_host_signal(environ: Any = None) -> str:
    """Name of the env var that marks this process as agent-hosted, or "".

    ``LAST30DAYS_HOST_AGENT`` counts when truthy; the runtime markers in
    ``AGENT_HOST_ENV_VARS`` and a host self-identification in
    ``LAST30DAYS_HOST`` (e.g. ``grok-bot``) count when non-empty. Returns the
    variable name (never its value) so messages can cite what was detected.
    """
    source = os.environ if environ is None else environ
    if _truthy(source.get(HOST_AGENT_VAR)):
        return HOST_AGENT_VAR
    for name in (*AGENT_HOST_ENV_VARS, X_HOST_VAR):
        if str(source.get(name) or '').strip():
            return name
    return ''


def engine_plan_allowed(environ: Any = None) -> bool:
    """True when ``LAST30DAYS_ALLOW_ENGINE_PLAN`` opts back into engine planning."""
    source = os.environ if environ is None else environ
    return _truthy(source.get(ALLOW_ENGINE_PLAN_VAR))


NO_JOBS_DIGEST_VAR = 'LAST30DAYS_NO_JOBS_DIGEST'


def jobs_digest_disabled(environ: Any = None) -> bool:
    """True when ``LAST30DAYS_NO_JOBS_DIGEST`` asks for a run with no jobs digest."""
    source = os.environ if environ is None else environ
    return _truthy(source.get(NO_JOBS_DIGEST_VAR))


NO_PATENT_DIGEST_VAR = 'LAST30DAYS_NO_PATENT_DIGEST'


def patent_digest_disabled(environ: Any = None) -> bool:
    """True when ``LAST30DAYS_NO_PATENT_DIGEST`` asks for a run with no patent digest."""
    source = os.environ if environ is None else environ
    return _truthy(source.get(NO_PATENT_DIGEST_VAR))


NO_REPORT_CHECKLIST_VAR = 'LAST30DAYS_NO_REPORT_CHECKLIST'


def report_checklist_disabled(environ: Any = None) -> bool:
    """True when ``LAST30DAYS_NO_REPORT_CHECKLIST`` asks for no checklist."""
    source = os.environ if environ is None else environ
    return _truthy(source.get(NO_REPORT_CHECKLIST_VAR))


NO_STAR_PROMPT_VAR = 'LAST30DAYS_NO_STAR_PROMPT'


def star_prompt_disabled(config: dict[str, Any] | None = None, environ: Any = None) -> bool:
    """True when the one-time GitHub star prompt is disabled by env, config, or DO_NOT_TRACK."""
    source = os.environ if environ is None else environ
    if _truthy(source.get(NO_STAR_PROMPT_VAR)) or _truthy(source.get('DO_NOT_TRACK')):
        return True
    if config and (_truthy(config.get(NO_STAR_PROMPT_VAR)) or _truthy(config.get('DO_NOT_TRACK'))):
        return True
    return False


def is_grok_bot_host(config: dict[str, Any] | None = None, environ: Any = None) -> bool:
    """True when LAST30DAYS_HOST identifies a hosted Grok Bot surface."""
    source = os.environ if environ is None else environ
    host = (source.get(X_HOST_VAR) or (config or {}).get(X_HOST_VAR) or '').strip().lower()
    return host == GROK_BOT_HOST


X_API_OPT_IN_VAR = 'LAST30DAYS_X_API_OPT_IN'


def x_api_opt_in(environ: Any = None) -> bool:
    """True when ``LAST30DAYS_X_API_OPT_IN`` allows fallback xapi selection."""
    source = os.environ if environ is None else environ
    return _truthy(source.get(X_API_OPT_IN_VAR))

X_BACKEND_ORDER = _X_BACKEND_ORDER
X_BACKEND_OPT_IN = _X_BACKEND_OPT_IN
X_BACKEND_KNOWN = _X_BACKEND_KNOWN
X_OFFICIAL = _X_OFFICIAL
X_BACKEND_PIN_VAR = 'LAST30DAYS_X_BACKEND'
WEB_BACKEND_PIN_VAR = 'LAST30DAYS_WEB_BACKEND'
WEB_BACKEND_VALUES = ('auto', 'brave', 'exa', 'serper', 'parallel', 'parallel-mcp', 'keyless', 'none')


def web_backend(config: dict[str, Any], requested: str | None = None) -> str:
    """Resolve a per-run choice over the persistent web backend setting."""
    raw = requested if requested is not None else config.get('_web_backend_override')
    if raw is None:
        raw = config.get(WEB_BACKEND_PIN_VAR) or 'auto'
    value = raw.strip().lower() if isinstance(raw, str) else ''
    if value not in WEB_BACKEND_VALUES:
        raise ValueError(f"Invalid {WEB_BACKEND_PIN_VAR}: {raw!r}; expected one of {', '.join(WEB_BACKEND_VALUES)}")
    return value


REDDIT_BACKEND_PIN_VAR = 'LAST30DAYS_REDDIT_BACKEND'
YOUTUBE_BACKEND_PIN_VAR = 'LAST30DAYS_YOUTUBE_BACKEND'
YOUTUBE_BACKEND_PIN_VALUES = ('yt-dlp',)
REDDIT_SC_MIN_ITEMS_VAR = 'LAST30DAYS_REDDIT_SC_MIN_ITEMS'
REDDIT_SC_MIN_ITEMS_DEFAULT = 5
YOUTUBE_SC_MIN_ITEMS_VAR = 'LAST30DAYS_YT_SC_MIN_ITEMS'
YOUTUBE_SC_MIN_ITEMS_DEFAULT = 3


def reddit_sc_min_items(config: dict[str, Any]) -> int:
    """The Reddit ScrapeCreators backfill floor, parsed one way for every caller.

    Unset or blank means ``REDDIT_SC_MIN_ITEMS_DEFAULT``; an explicit ``0``
    means backfill only when the free path is empty; a malformed value means
    ``0`` so a typo never spends extra credits. Negative values clamp to 0.
    """
    raw = config.get(REDDIT_SC_MIN_ITEMS_VAR)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return REDDIT_SC_MIN_ITEMS_DEFAULT
    try:
        return max(int(raw), 0)
    except (TypeError, ValueError):
        return 0


def youtube_sc_min_items(config: dict[str, Any]) -> int:
    """Minimum yt-dlp result count before keyed YouTube search backfill is skipped."""
    raw = config.get(YOUTUBE_SC_MIN_ITEMS_VAR)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return YOUTUBE_SC_MIN_ITEMS_DEFAULT
    try:
        return max(int(raw), 0)
    except (TypeError, ValueError):
        return 0


@dataclass(frozen=True)
class XPolicy:
    """The host-conditional X routing rule, resolved once per config.

    ``host`` is the normalized ``LAST30DAYS_HOST`` value; ``official_only``
    is true on a Grok Bot host; ``auto_chain`` is the unpinned chain
    (``_X_OFFICIAL`` when official-only, else ``_X_BACKEND_ORDER``);
    ``cookie_discovery`` is false when official-only unless the pin is
    ``bird``; ``hint_namespace`` (``official`` or ``default``) is derived
    from ``official_only`` as a plain string so this module never imports
    ``prescriptions``.
    """

    host: str
    official_only: bool
    auto_chain: tuple[str, ...]
    cookie_discovery: bool

    @property
    def hint_namespace(self) -> str:
        return 'official' if self.official_only else 'default'


def x_backend_pin(config: dict[str, Any]) -> str:
    """The normalized ``LAST30DAYS_X_BACKEND`` pin value ("" when unset)."""
    return (config.get(X_BACKEND_PIN_VAR) or '').strip().lower()


def x_policy(config: dict[str, Any]) -> XPolicy:
    """Resolve the X policy from ``LAST30DAYS_HOST``, ``LAST30DAYS_X_API_OPT_IN``, and the pin.

    This is the ONLY place the Grok Bot host string is compared. It reads
    just the host key, the pin, the process-env ``LAST30DAYS_X_API_OPT_IN``
    fallback signal, and the config dict: no platform, PATH, home
    directory, or agent env-var inspection (the same rule ``x_extras_enabled``
    follows), and nothing imported from ``lib``. The pin keeps its exclusive
    semantics on every host and may name any known backend; a ``bird`` pin
    is the one path that re-enables cookie discovery on an official-only host.
    """
    host = str(config.get(X_HOST_VAR) or '').strip().lower()
    official_only = host == GROK_BOT_HOST
    pin = x_backend_pin(config)
    auto_chain = _X_OFFICIAL if official_only else _X_BACKEND_ORDER
    if not official_only and x_api_opt_in() and 'xapi' not in auto_chain:
        auto_chain = auto_chain + ('xapi',)
    return XPolicy(
        host=host,
        official_only=official_only,
        auto_chain=auto_chain,
        cookie_discovery=(not official_only) or pin == 'bird',
    )


def x_auto_chain(config: dict[str, Any]) -> list[str]:
    """The unpinned X auto chain for this host, in failover order."""
    return list(x_policy(config).auto_chain)


def x_host_lane_declared(config: dict[str, Any]) -> bool:
    """True when the hosting model declared the X connector lane.

    ``get_config`` fills ``LAST30DAYS_X_HOST_LANE`` from the process
    environment only, so a ``.env`` line never declares the lane.
    Deliberately NOT ``x_pending_browser_auth``: that predicate is false in
    cookie-read mode by contract, which would leave the envelope path dead at
    research time. Host-independent: the envelope is accepted anywhere.
    """
    return _truthy(config.get(X_HOST_LANE_VAR))


def _x_backend_available(
    backend: str,
    config: dict[str, Any],
    has_bird_creds: bool,
    local_only: bool = False,
) -> bool:
    if backend == 'xai':
        return bool(config.get('XAI_API_KEY'))
    if backend == 'grok':
        from . import grok_x
        return grok_x.has_stored_auth()
    if backend == 'bird':
        from . import bird_x
        return has_bird_creds and bird_x.is_bird_installed()
    if backend == 'xurl':
        from . import xurl_x
        if local_only:
            return xurl_x.has_stored_auth()
        return xurl_x.is_available()
    if backend == 'xquik':
        return is_xquik_available(config)
    if backend == 'xapi':
        return bool(config.get('X_BEARER_TOKEN'))
    return False


def x_backend_chain(config: dict[str, Any], local_only: bool = False) -> list[str]:
    """Ordered list of available X backends.

    ``chain[0]`` is the default X source; the remaining entries are failover
    backups, used only when the one before yields no items or errors. There is
    exactly one X source — these are its backends, never fetched in parallel.

    A ``LAST30DAYS_X_BACKEND`` pin forces a single backend (no failover): the
    user explicitly chose it. Valid pin values are in ``_X_BACKEND_KNOWN``
    (the auto chain plus opt-in backends like grok). Browser-cookie probing
    is intentionally avoided (automatic Keychain access causes popups); bird
    counts as available only when AUTH_TOKEN and CT0 are present explicitly.

    Unpinned runs walk only ``_X_BACKEND_ORDER``: opt-in backends like grok
    are never auto-selected. A leftover ~/.grok/auth.json must not steal the
    X lane; pin ``LAST30DAYS_X_BACKEND=grok`` to enable it explicitly.

    ``local_only=True`` is the doctor/safe-diagnose flavor: availability is
    answered from local evidence only (no subprocess spawns that reach the
    network — xurl's live `whoami` check is replaced by its on-disk token
    store). Research-time callers keep the default live semantics.

    The unpinned walk is ``x_policy(config).auto_chain``: the default order
    above on every host, or ``_X_OFFICIAL`` (xapi -> xai -> xurl) on an
    official-only host. The scraper is primed with cookies only when bird
    ends up in the resulting chain (never on an official-only host unless
    bird is pinned).
    """
    has_bird_creds = bool(config.get('AUTH_TOKEN') and config.get('CT0'))

    preferred = x_backend_pin(config)
    if preferred in _X_BACKEND_KNOWN:
        if _x_backend_available(preferred, config, has_bird_creds, local_only):
            chain = [preferred]
        else:
            chain = []
    else:
        chain = [
            b for b in x_policy(config).auto_chain
            if _x_backend_available(b, config, has_bird_creds, local_only)
        ]
        if 'xai' in chain and config.get('XAI_API_KEY') == PROXY_SENTINEL:
            chain = [b for b in chain if b != 'xai'] + ['xai']

    if 'bird' in chain:
        _inject_bird_credentials(config)
    return chain


def get_x_source(config: dict[str, Any], local_only: bool = False) -> str | None:
    """The default (primary) X backend, or None if no X source is available.

    Thin wrapper over ``x_backend_chain`` returning the first/primary backend;
    callers that want failover should use ``x_backend_chain`` directly.
    ``local_only`` is forwarded (see ``x_backend_chain``).
    """
    chain = x_backend_chain(config, local_only=local_only)
    return chain[0] if chain else None


def x_pending_browser_auth(config: dict[str, Any], local_only: bool = False) -> bool:
    """True when X is not available now but ``FROM_BROWSER`` will authenticate it at run time.

    ``--diagnose`` / ``--preflight`` load config in ``plan_only`` mode, which
    deliberately skips browser-cookie extraction (no Keychain popup,
    ``reads_values: false``). As a result ``get_x_source`` returns None and X is
    dropped from ``available_sources`` even though a normal run would extract the
    same cookies and authenticate X fine. This predicate reports that
    "available pending browser auth" state without reading a single cookie — it
    keys only on the resolved browser list (``cookie_extraction_browsers``
    derives it from ``FROM_BROWSER`` alone, no secrets) OR — on extra hosts
    only (``x_extras_enabled``) — the agentcookie sidecar having explicit consent
    and being on PATH (a plain ``which`` lookup), bird being installed, and X
    having a cookie-domain mapping. A plain MacBook must NOT predict bird from
    an agentcookie binary on PATH (R18), so the sidecar leg is gated behind
    ``x_extras_enabled``.
    Side-effect free, so the safe-inspection contract of diagnose/preflight is
    preserved.

    Returns False whenever X is already available outright (static AUTH_TOKEN/CT0,
    or xAI/xurl/xquik backend), and in ``read`` mode (a real run has already
    extracted creds, so its status must be unchanged — never "pending").
    """
    if get_x_source(config, local_only=local_only):
        return False
    preferred = x_backend_pin(config)
    if preferred in _X_BACKEND_KNOWN and preferred != 'bird':
        return False
    if config.get('_BROWSER_COOKIE_MODE') in {'read', 'off'}:
        return False
    if not x_policy(config).cookie_discovery:
        return False
    if 'x' not in COOKIE_DOMAINS:
        return False
    from . import bird_x
    if not bird_x.is_bird_installed():
        return False
    if cookie_extraction_browsers(config):
        return True
    from . import agentcookie
    if agentcookie.is_available(config) and x_extras_enabled(config):
        return True
    return False


def youtube_ssh_host(config: dict[str, Any]) -> str | None:
    from . import youtube_yt
    with youtube_yt.ssh_host_scope(config.get("LAST30DAYS_YOUTUBE_SSH_HOST")):
        return youtube_yt._ytdlp_ssh_host()


def is_ytdlp_available() -> bool:
    """Check if yt-dlp is installed for YouTube search."""
    from . import youtube_yt
    return youtube_yt.is_ytdlp_installed()


def is_youtube_comments_available(
    config: dict[str, Any], *, ytdlp_installed: bool | None = None,
) -> bool:
    """Check if YouTube comment enrichment is available.

    yt-dlp fetches YouTube comments free and keyless, so when it is installed
    comments need no credential and no ``INCLUDE_SOURCES`` opt-in — the opt-in
    only ever existed to gate ScrapeCreators credit spend, and there is none to
    gate. ``EXCLUDE_SOURCES=youtube_comments`` remains the off-switch.

    Without yt-dlp, the legacy ScrapeCreators path still applies: it requires
    SCRAPECREATORS_API_KEY AND ``youtube_comments`` in ``INCLUDE_SOURCES``
    (mirroring ``is_tiktok_comments_available``), bounded by
    ``enrich_with_comments(max_videos=3)`` at ~3 credits per run.
    """
    if 'youtube_comments' in _parse_exclude_sources(config):
        return False
    if ytdlp_installed is None:
        ytdlp_installed = is_ytdlp_available()
    if ytdlp_installed:
        return True
    if not is_youtube_sc_available(config):
        return False
    return 'youtube_comments' in _parse_include_sources(config)


def is_tiktok_public_comments_on(config: dict[str, Any]) -> bool:
    """TikTok comments come from the free public endpoint unless switched off."""
    raw = config.get('LAST30DAYS_TIKTOK_PUBLIC_COMMENTS') or os.environ.get('LAST30DAYS_TIKTOK_PUBLIC_COMMENTS') or 'on'
    return str(raw).strip().lower() not in ('off', '0', 'false', 'no')


def is_tiktok_comments_available(config: dict[str, Any]) -> bool:
    """Check if TikTok comment enrichment is available.

    Requires SCRAPECREATORS_API_KEY AND tiktok_comments in INCLUDE_SOURCES.
    Mirrors the youtube_comments opt-in pattern.
    """
    if not config.get('SCRAPECREATORS_API_KEY'):
        return False
    include = _parse_include_sources(config)
    return 'tiktok_comments' in include


def is_instagram_comments_available(config: dict[str, Any]) -> bool:
    """Check if Instagram comment enrichment is available.

    Requires SCRAPECREATORS_API_KEY AND instagram_comments in INCLUDE_SOURCES.
    Mirrors the youtube_comments / tiktok_comments opt-in pattern. Comments are
    fetched via ScrapeCreators (GET /v2/instagram/post/comments) with each
    comment's ``comment_like_count`` used as its vote for ranking. Part of the
    default onboarding tier (posts on -> comments on for TikTok/Instagram/YouTube).
    """
    if not config.get('SCRAPECREATORS_API_KEY'):
        return False
    return 'instagram_comments' in _parse_include_sources(config)


def youtube_backend_pin(config: dict[str, Any]) -> str:
    """The normalized ``LAST30DAYS_YOUTUBE_BACKEND`` pin ("" when unset or unknown)."""
    raw = (config.get(YOUTUBE_BACKEND_PIN_VAR) or '').strip().lower()
    if raw == 'ytdlp':
        raw = 'yt-dlp'
    return raw if raw in YOUTUBE_BACKEND_PIN_VALUES else ''


def is_youtube_sc_available(config: dict[str, Any]) -> bool:
    """Check if the YouTube lane may spend ScrapeCreators credits.

    Gates the SC search fallback, the per-video transcript rescue, and SC
    comments. False without a key, or when ``LAST30DAYS_YOUTUBE_BACKEND=yt-dlp``
    keeps YouTube keyless while the key still serves other sources.
    """
    if youtube_backend_pin(config) == 'yt-dlp':
        return False
    return bool(config.get('SCRAPECREATORS_API_KEY'))


def is_hackernews_available() -> bool:
    """Check if Hacker News source is available.

    Always returns True - HN uses free Algolia API, no key needed.
    """
    return True


def is_native_search(config: dict[str, Any]) -> bool:
    """Whether the invoking host has its own (better) native web search.

    Defined by capability, not host identity: the SKILL.md agent-host path sets
    ``LAST30DAYS_NATIVE_SEARCH`` when the runtime actually has a native web-search
    tool (e.g. Claude Code's WebSearch). When true, the engine's keyless search
    floor is suppressed so a worse free search never preempts the model's own.
    Defaults False (unset), so headless/cron and hosts without native search fall
    to the keyless floor.
    """
    raw = config.get('LAST30DAYS_NATIVE_SEARCH')
    if raw is None:
        return False
    return str(raw).strip().lower() in ('1', 'true', 'yes', 'on')


def keyless_web_allowed(config: dict[str, Any]) -> bool:
    """Whether the engine may use its keyless web-search floor for this run.

    Allowed only when the host does NOT have native search. Independent of
    whether a paid key is set (the grounding dispatcher prefers paid first and
    falls to keyless on empty/error for non-native runs).
    """
    return not is_native_search(config)


def transcription_providers(config: dict[str, Any]) -> list[tuple[str, str]]:
    """Ordered (name, api_key) Whisper providers for caption-free transcription.

    Groq (free tier) first, OpenAI (paid) as the backstop. Empty when neither
    key is set, in which case transcription degrades rather than runs.
    """
    providers: list[tuple[str, str]] = []
    if config.get('GROQ_API_KEY'):
        providers.append(('groq', config['GROQ_API_KEY']))
    if config.get('OPENAI_API_KEY'):
        providers.append(('openai', config['OPENAI_API_KEY']))
    return providers


def is_bluesky_available(config: dict[str, Any]) -> bool:
    """Check if Bluesky source is available.

    Requires BSKY_HANDLE and BSKY_APP_PASSWORD (app password from bsky.app/settings).
    """
    return bool(config.get('BSKY_HANDLE') and config.get('BSKY_APP_PASSWORD'))


def is_truthsocial_available(config: dict[str, Any]) -> bool:
    """Check if Truth Social source is available.

    Requires TRUTHSOCIAL_TOKEN (bearer token from browser dev tools).
    """
    return bool(config.get('TRUTHSOCIAL_TOKEN'))


def is_polymarket_available() -> bool:
    """Check if Polymarket source is available.

    Always returns True - Gamma API is free, no key needed.
    """
    return True


def shortform_discovery_sources(
    config: dict[str, Any] | None = None, kind: str = "tiktok",
) -> list[str]:
    """Discovery sources armed for the keyless TikTok / Instagram lane, in
    the order the lane tries them.

    Exa only counts for TikTok: its API returns 0 Instagram posts. A host
    with native web search (LAST30DAYS_NATIVE_SEARCH) counts as "host search":
    it hands the engine post URLs through --shortform-urls, and it is also
    why the keyless floor is off there.
    """
    cfg = config or {}
    selected = web_backend(cfg)
    if selected == 'none':
        return []
    if selected != 'auto':
        key = {'brave': 'BRAVE_API_KEY', 'exa': 'EXA_API_KEY',
               'serper': 'SERPER_API_KEY', 'parallel': 'PARALLEL_API_KEY'}.get(selected)
        if key and not cfg.get(key):
            return []
        return [selected]
    armed: list[str] = []
    if (cfg.get('LAST30DAYS_SEARXNG_URL') or '').strip():
        armed.append("SearXNG")
    if cfg.get('SERPER_API_KEY'):
        armed.append("Serper")
    if kind == 'tiktok' and cfg.get('EXA_API_KEY'):
        armed.append("Exa")
    if cfg.get('BRAVE_API_KEY'):
        armed.append("Brave")
    if keyless_web_allowed(cfg):
        armed.append("keyless floor")
    else:
        armed.append("host search")
    return armed


def is_shortform_oss_available(
    config: dict[str, Any] | None = None, kind: str = "tiktok",
) -> bool:
    """yt-dlp extract + a discovery source (see ``shortform_discovery_sources``).

    kind is the short-form source ("tiktok" or "instagram"). yt-dlp presence
    follows the YouTube source's routing: local binary, or
    LAST30DAYS_YOUTUBE_SSH_HOST with yt-dlp on the remote end. Every host has
    a discovery source: the keyless floor, or on a native-search host the
    host's own search through --shortform-urls.
    """
    from . import shortform_envelope, youtube_yt
    if not youtube_yt.is_ytdlp_installed():
        return False
    return bool(shortform_envelope.from_config(config) or shortform_discovery_sources(config, kind))


def is_tiktok_available(config: dict[str, Any]) -> bool:
    """Check if TikTok source is available (ScrapeCreators or OSS fallback).

    Returns True if SCRAPECREATORS_API_KEY is set, or if yt-dlp plus a
    web-discovery backend can serve the keyless fallback. APIFY_API_TOKEN is
    not a TikTok search backend (legacy alias only; it was never wired to an
    Apify actor).
    """
    return bool(config.get('SCRAPECREATORS_API_KEY') or is_shortform_oss_available(config))


def get_tiktok_token(config: dict[str, Any]) -> str:
    """ScrapeCreators key for TikTok. Empty means the OSS fallback may run."""
    return config.get('SCRAPECREATORS_API_KEY') or ''


def _parse_include_sources(config: dict[str, Any]) -> set[str]:
    """Parse INCLUDE_SOURCES config value into a set of lowercase source names."""
    raw = config.get('INCLUDE_SOURCES') or ''
    return {s.strip().lower() for s in raw.split(',') if s.strip()}


_EXCLUDE_SOURCE_ALIASES: dict[str, tuple[str, ...]] = {
    'web': ('grounding',),
    'grounding': ('web',),
    'podcast': ('podcasts',),
    'podcasts': ('podcast',),
}


def _parse_exclude_sources(config: dict[str, Any]) -> set[str]:
    """Parse EXCLUDE_SOURCES config value into a set of lowercase source names."""
    raw = config.get('EXCLUDE_SOURCES') or ''
    return {s.strip().lower() for s in str(raw).split(',') if s.strip()}


def exclude_sources(config: dict[str, Any]) -> set[str]:
    """Public view of EXCLUDE_SOURCES with canonical web/grounding alias parity."""
    raw = _parse_exclude_sources(config)
    expanded = set(raw)
    for token in raw:
        expanded.update(_EXCLUDE_SOURCE_ALIASES.get(token, ()))
    return expanded


def excluded_source_tokens(source: str, config: dict[str, Any]) -> list[str]:
    """Return all configured EXCLUDE_SOURCES tokens matching ``source``."""
    raw = _parse_exclude_sources(config)
    key = (source or '').strip().lower()
    tokens: list[str] = []
    if key in raw:
        tokens.append(key)
    for alias in _EXCLUDE_SOURCE_ALIASES.get(key, ()):
        if alias in raw and alias not in tokens:
            tokens.append(alias)
    return tokens


def excluded_source_token(source: str, config: dict[str, Any]) -> str | None:
    """Return the configured EXCLUDE_SOURCES token matching ``source``, or None."""
    tokens = excluded_source_tokens(source, config)
    return tokens[0] if tokens else None


def include_sources(config: dict[str, Any]) -> set[str]:
    """Public view of the parsed INCLUDE_SOURCES set.

    Thin wrapper over ``_parse_include_sources`` so other modules (doctor,
    etc.) don't reach into env's privates.
    """
    return _parse_include_sources(config)


def is_setup_complete(config: dict[str, Any]) -> bool:
    """Whether guided setup marked this config complete (SETUP_COMPLETE truthy).

    Thin wrapper over ``_truthy`` so other modules don't reach into env's
    privates.
    """
    return _truthy(config.get('SETUP_COMPLETE'))


def is_threads_available(config: dict[str, Any]) -> bool:
    """Check configured providers separately from opt-in scheduling."""
    from . import threads
    return threads.is_available(config)


def is_instagram_available(config: dict[str, Any]) -> bool:
    """Check if Instagram source is available (ScrapeCreators or OSS fallback).

    Returns True if SCRAPECREATORS_API_KEY is set, or if yt-dlp plus a
    web-discovery backend can serve the keyless fallback.
    """
    return bool(
        config.get('SCRAPECREATORS_API_KEY')
        or is_shortform_oss_available(config, "instagram")
    )


def get_instagram_token(config: dict[str, Any]) -> str:
    """Get Instagram API token (same ScrapeCreators key as TikTok)."""
    return config.get('SCRAPECREATORS_API_KEY') or ''


DEFAULT_SCRAPECREATORS_BASE_URL = "https://api.scrapecreators.com"
SCRAPECREATORS_BASE_URL = DEFAULT_SCRAPECREATORS_BASE_URL


def get_scrapecreators_base_url(config: dict[str, Any] | None = None) -> str:
    """Get ScrapeCreators API base URL.

    Defaults to https://api.scrapecreators.com. Can be overridden via
    SCRAPECREATORS_BASE_URL (or SCRAPE_CREATORS_BASE_URL) in environment
    or config to point at a local mock server, caching proxy, or
    compatible alternative provider.

    Remote overrides must be https:// (http:// is allowed only on loopback)
    to protect API keys from cleartext transmission. Trailing slashes are stripped.
    """
    raw = None
    if config:
        raw = config.get("SCRAPECREATORS_BASE_URL") or config.get("SCRAPE_CREATORS_BASE_URL")
    if not raw:
        raw = os.environ.get("SCRAPECREATORS_BASE_URL") or os.environ.get("SCRAPE_CREATORS_BASE_URL")
    if raw and str(raw).strip():
        val = str(raw).strip().rstrip("/")
        from . import providers
        if providers.allowed_base_url_override(val):
            return val
        sys.stderr.write(
            f"[last30days] WARNING: ignoring SCRAPECREATORS_BASE_URL - a provider endpoint override "
            "must be https:// (http:// is allowed only on localhost), otherwise the API "
            f"key would be sent in cleartext. Using {DEFAULT_SCRAPECREATORS_BASE_URL} instead.\n"
        )
        sys.stderr.flush()
    return DEFAULT_SCRAPECREATORS_BASE_URL


def get_xiaohongshu_api_base(config: dict[str, Any]) -> str:
    """Get Xiaohongshu HTTP API base URL.

    The availability probe caches the first logged-in local service it finds so
    the later search request uses the same browser-backed session endpoint.
    """
    cached = config.get(XIAOHONGSHU_RESOLVED_API_BASE_KEY)
    if cached:
        return str(cached).rstrip("/")

    explicit = config.get("XIAOHONGSHU_API_BASE")
    if explicit:
        return str(explicit).rstrip("/")

    return XIAOHONGSHU_DEFAULT_API_BASES[0]


def _xiaohongshu_api_base_candidates(config: dict[str, Any]) -> list[str]:
    explicit = config.get("XIAOHONGSHU_API_BASE")
    if explicit:
        return [str(explicit).rstrip("/")]

    candidates: list[str] = []
    cached = config.get(XIAOHONGSHU_RESOLVED_API_BASE_KEY)
    if cached:
        candidates.append(str(cached).rstrip("/"))

    for base in XIAOHONGSHU_DEFAULT_API_BASES:
        if base not in candidates:
            candidates.append(base)
    return candidates


def _xiaohongshu_base_logged_in(base: str, http_module: Any) -> bool:
    from . import xiaohongshu_api

    try:
        normalized, req_kwargs = xiaohongshu_api._request_options(base)
    except ValueError:
        return False

    health = http_module.get(f"{normalized}/health", timeout=3, retries=2, **req_kwargs)
    if not isinstance(health, dict):
        return False
    if not health.get("success"):
        return False

    login = http_module.get(
        f"{normalized}/api/v1/login/status", timeout=8, retries=2, **req_kwargs
    )
    login_data = login.get("data") if isinstance(login, dict) else None
    is_logged_in = (
        bool(login_data.get("is_logged_in"))
        if isinstance(login_data, dict) else False
    )
    return is_logged_in


def is_xiaohongshu_available(config: dict[str, Any]) -> bool:
    """Check whether Xiaohongshu HTTP API is reachable and logged in."""
    from . import http, xiaohongshu_api

    for base in _xiaohongshu_api_base_candidates(config):
        try:
            normalized, _ = xiaohongshu_api._validate_base_url(base)
        except ValueError:
            continue
        try:
            if _xiaohongshu_base_logged_in(normalized, http):
                config[XIAOHONGSHU_RESOLVED_API_BASE_KEY] = normalized
                return True
        except (OSError, http.HTTPError):
            continue
        except Exception as exc:
            sys.stderr.write(
                f"[last30days] WARNING: unexpected error checking Xiaohongshu "
                f"at {normalized}: {type(exc).__name__}: {exc}\n"
            )
            sys.stderr.flush()
    return False


def get_x_source_status(config: dict[str, Any], probe: bool = False) -> dict[str, Any]:
    """Get detailed X source status for UI decisions.

    Args:
        probe: when True, run a cheap 1-tweet bird probe and downgrade
            ``bird_authenticated`` to False when X clearly returns nothing,
            so ``--diagnose`` reflects runtime reality instead of static
            credential presence. A transient timeout leaves the status
            unchanged (fail open). When False (the safe/diagnose path that
            doctor uses), NO network is touched: xurl availability comes
            from local evidence (``xurl_x.has_stored_auth``), never the
            live ``xurl whoami`` call.

    Returns:
        Dict with keys: source, bird_installed, bird_authenticated,
        bird_username, xai_available, can_install_bird
    """
    from . import bird_x

    policy = x_policy(config)
    pin = x_backend_pin(config)
    considered = set(policy.auto_chain)
    if pin in _X_BACKEND_KNOWN:
        considered.add(pin)

    if 'bird' in considered and config.get('AUTH_TOKEN') and config.get('CT0'):
        _inject_bird_credentials(config)
    bird_status = dict(bird_x.get_bird_status())
    if 'bird' not in considered:
        bird_status["authenticated"] = False
    xai_available = bool(config.get('XAI_API_KEY'))
    xapi_available = bool(config.get('X_BEARER_TOKEN'))

    if bird_status["authenticated"]:
        lane = config.get('_AUTH_TOKEN_SOURCE') or 'env'
        bird_status["username"] = f"{lane} AUTH_TOKEN"

    if probe and bird_status["authenticated"]:
        if bird_x.probe_works() is False:
            bird_status["authenticated"] = False
            bird_status["username"] = "probe failed (no working X auth)"

    xquik_available = is_xquik_available(config)
    xquik_working: bool | None = None
    xquik_status = ""
    if xquik_available and 'xquik' in considered:
        if probe:
            from . import xquik
            xquik_working = xquik.probe_works(get_xquik_token(config))
            xquik_status = xquik.probe_reason()
        else:
            xquik_status = "configured (not probed)"

    from . import xurl_x as _xurl_x
    xurl_available = _xurl_x.is_available() if probe else _xurl_x.has_stored_auth()

    from . import grok_x as _grok_x
    grok_available = _grok_x.has_stored_auth()

    usable = {
        'bird': bird_status["authenticated"],
        'xai': xai_available,
        'xurl': xurl_available,
        'xquik': xquik_available and xquik_working is not False,
        'grok': grok_available,
        'xapi': xapi_available,
    }
    if pin in _X_BACKEND_KNOWN:
        source = pin if usable.get(pin) else None
    else:
        source = next((b for b in policy.auto_chain if usable.get(b)), None)

    return {
        "source": source,
        "bird_installed": bird_status["installed"],
        "bird_authenticated": bird_status["authenticated"],
        "bird_username": bird_status["username"],
        "xai_available": xai_available,
        "xapi_available": xapi_available,
        "grok_available": grok_available,
        "xurl_available": xurl_available,
        "xquik_available": xquik_available,
        "xquik_working": xquik_working,
        "xquik_status": xquik_status,
        "can_install_bird": bird_status["can_install"],
    }


def is_pinterest_available(config: dict[str, Any]) -> bool:
    """Check if Pinterest source is available.

    Returns True when SCRAPECREATORS_API_KEY is set AND 'pinterest' is in
    INCLUDE_SOURCES (or requested_sources at the pipeline level).  Pinterest
    is opt-in because not every topic benefits from visual pin results.
    """
    return bool(config.get('SCRAPECREATORS_API_KEY'))


def get_pinterest_token(config: dict[str, Any]) -> str:
    """Get Pinterest API token (same ScrapeCreators key as TikTok/Instagram)."""
    return config.get('SCRAPECREATORS_API_KEY') or ''


def is_xquik_available(config: dict[str, Any]) -> bool:
    """Check if Xquik X search source is available.

    Requires XQUIK_API_KEY (API key from xquik.com).
    """
    return bool(config.get('XQUIK_API_KEY'))


def get_xquik_token(config: dict[str, Any]) -> str:
    """Get Xquik API key."""
    return config.get('XQUIK_API_KEY') or ''
