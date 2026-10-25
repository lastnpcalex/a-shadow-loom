"""Zero-generation quota readers for installed Claude and AGY.

Active collectors use native zero-turn commands; the CLIs own authentication.
Legacy HTTP helpers remain for isolated diagnostics only.
No secrets or provider error bodies
are returned, logged, or saved by this module.
"""
import asyncio
from datetime import datetime
from email.utils import parsedate_to_datetime
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys
import time

import httpx


class QuotaReadError(RuntimeError):
    """Fixed, safe diagnostic suitable for display in the monitor."""

    def __init__(self, message, *, retry_seconds=60, throttled=False):
        super().__init__(message)
        self.retry_seconds = retry_seconds
        self.throttled = throttled


def quota_retry_after(value):
    """Honor numeric or HTTP-date cooldowns; invalid/zero values keep a floor."""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        try:
            seconds = parsedate_to_datetime(value).timestamp() - time.time()
        except (TypeError, ValueError, OverflowError, OSError, AttributeError):
            return 300
    return max(300, math.ceil(seconds)) if math.isfinite(seconds) else 300


def finite(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def timestamp(value):
    numeric = finite(value)
    if numeric is not None:
        return numeric if numeric > 0 else None
    if isinstance(value, str):
        try:
            date = datetime.fromisoformat(value.replace('Z', '+00:00'))
            return date.timestamp() if date.tzinfo else None
        except (ValueError, OverflowError, OSError):
            pass
    return None


def credential_json(path):
    try:
        with path.open('rb') as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError()
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError()
        return data
    except (OSError, ValueError):
        raise QuotaReadError('Local CLI OAuth credentials are missing or unreadable.') from None


def antigravity_keyring():
    """Read AGY's current Windows login; never enumerate or modify credentials."""
    if sys.platform != 'win32':
        return None
    import ctypes
    from ctypes import wintypes

    class Credential(ctypes.Structure):
        _fields_ = [('Flags', wintypes.DWORD), ('Type', wintypes.DWORD),
                    ('TargetName', wintypes.LPWSTR), ('Comment', wintypes.LPWSTR),
                    ('LastWritten', wintypes.FILETIME), ('CredentialBlobSize', wintypes.DWORD),
                    ('CredentialBlob', ctypes.POINTER(ctypes.c_byte)), ('Persist', wintypes.DWORD),
                    ('AttributeCount', wintypes.DWORD), ('Attributes', ctypes.c_void_p),
                    ('TargetAlias', wintypes.LPWSTR), ('UserName', wintypes.LPWSTR)]

    api = ctypes.WinDLL('Advapi32.dll', use_last_error=True)
    api.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                             ctypes.POINTER(ctypes.POINTER(Credential))]
    api.CredReadW.restype = wintypes.BOOL
    api.CredFree.argtypes = [ctypes.c_void_p]
    api.CredFree.restype = None
    record = ctypes.POINTER(Credential)()
    if not api.CredReadW('gemini:antigravity', 1, 0, ctypes.byref(record)):
        if ctypes.get_last_error() == 1168:  # No entry: older CLI file storage.
            return None
        raise QuotaReadError('Antigravity native credential store is unavailable to this process.')
    try:
        if not 0 < record.contents.CredentialBlobSize <= 65536:
            raise ValueError()
        data = json.loads(ctypes.string_at(record.contents.CredentialBlob,
                                          record.contents.CredentialBlobSize))
        if not isinstance(data, dict):
            raise ValueError()
        return data
    except (ValueError, UnicodeError):
        raise QuotaReadError('Antigravity native login is unreadable. Sign in with the provider CLI.') from None
    finally:
        api.CredFree(record)


def antigravity_profile():
    profile = antigravity_keyring()
    if profile is None:
        home = Path(os.environ.get('USERPROFILE') or Path.home())
        profile = credential_json(home / '.gemini' / 'antigravity-cli' / 'antigravity-oauth-token')
    return profile


def token_value(data, field):
    token = data.get(field) if isinstance(data, dict) else None
    if not isinstance(token, str) or not token.strip() or '\n' in token or '\r' in token:
        raise QuotaReadError('Local CLI OAuth access token is unavailable. Sign in with the provider CLI.', retry_seconds=300)
    return token


def access_token(provider):
    home = Path(os.environ.get('USERPROFILE') or Path.home())
    if provider == 'claude':
        override = os.environ.get('CLAUDE_CONFIG_DIR', '').strip()
        root = Path(override).expanduser() if override else home / '.claude'
        data = credential_json(root / '.credentials.json').get('claudeAiOauth', {})
        return token_value(data, 'accessToken')
    else:
        return token_value(antigravity_profile().get('token', {}), 'access_token')


async def renew_antigravity_login():
    """Let the native, zero-turn model-list command renew its own saved login."""
    from exo.providers.gemini_client import _find_agy_exe, cancel_gemini
    proc = None
    try:
        async with asyncio.timeout(8):
            kwargs = {'creationflags': 0x08000000 | 0x00000200} if sys.platform == 'win32' else {}
            proc = await asyncio.create_subprocess_exec(
                _find_agy_exe(), 'models', stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL, **kwargs)
            if await proc.wait() != 0:
                raise QuotaReadError('Antigravity CLI could not renew its login. Sign in with the provider CLI.', retry_seconds=300)
    except (OSError, TimeoutError):
        raise QuotaReadError('Antigravity CLI login renewal is unavailable.', retry_seconds=300) from None
    finally:
        if proc is not None:
            await cancel_gemini(proc)


async def antigravity_access_token():
    profile = antigravity_profile()
    data = profile.get('token', {})
    token = token_value(data, 'access_token')
    expires = timestamp(data.get('expiry'))
    if expires is not None and expires <= time.time() + 60:
        if not isinstance(data.get('refresh_token'), str) or not data['refresh_token'].strip():
            raise QuotaReadError('Antigravity CLI login expired. Sign in with the provider CLI.', retry_seconds=300)
        await renew_antigravity_login()
        profile = antigravity_profile()
        data = profile.get('token', {})
        token = token_value(data, 'access_token')
        expires = timestamp(data.get('expiry'))
        if expires is not None and expires <= time.time():
            raise QuotaReadError('Antigravity CLI login is still expired after renewal.', retry_seconds=300)
    return token


async def request_json(client, method, url, token, *, provider):
    headers = {'Authorization': 'Bearer ' + token, 'Accept': 'application/json',
               'User-Agent': 'claude-code' if provider == 'claude' else 'antigravity'}
    if provider == 'claude':
        headers['anthropic-beta'] = 'oauth-2025-04-20'
    try:
        async with client.stream(method, url, headers=headers, **({'json': {}} if method == 'POST' else {})) as response:
            if response.status_code in (401, 403):
                raise QuotaReadError('CLI OAuth access was rejected or expired. Refresh the provider CLI login.', retry_seconds=300)
            if response.status_code == 429:
                raise QuotaReadError('Quota service throttled this check; waiting before retrying.',
                                     retry_seconds=quota_retry_after(response.headers.get('retry-after')),
                                     throttled=True)
            if response.status_code != 200:
                raise QuotaReadError('Provider quota endpoint is unavailable.')
            raw = bytearray()
            async for chunk in response.aiter_bytes():
                raw.extend(chunk)
                if len(raw) > 1024 * 1024:
                    raise QuotaReadError('Provider quota response exceeded the size limit.')
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise QuotaReadError('Provider returned an invalid quota response.')
            return data
    except (httpx.HTTPError, ValueError):
        raise QuotaReadError('Provider quota request failed or returned invalid data.') from None


async def read_legacy_claude_quota():
    token = access_token('claude')
    async with asyncio.timeout(15), httpx.AsyncClient(timeout=8, follow_redirects=False, trust_env=False) as client:
        return await request_json(client, 'GET', 'https://api.anthropic.com/api/oauth/usage', token, provider='claude')


def claude_usage_cache():
    """Read only account-bound quota fields, preserving the CLI observation time.

    Reuse the CLI's shared cache instead of launching a short-lived process when
    /usage itself would use that cache (and might abandon an init-time refresh).
    Never read, rotate, or rewrite credentials here.
    """
    home = Path(os.environ.get('USERPROFILE') or Path.home())
    override = os.environ.get('CLAUDE_CONFIG_DIR', '').strip()
    path = Path(override).expanduser() / '.claude.json' if override else home / '.claude.json'
    try:
        with path.open('rb') as stream:
            raw = stream.read(4 * 1024 * 1024 + 1)
        if len(raw) > 4 * 1024 * 1024:
            return None
        config = json.loads(raw)
        cache = config.get('cachedUsageUtilization')
        account = config.get('oauthAccount')
        if not isinstance(cache, dict) or not isinstance(account, dict):
            return None
        identity = account.get('accountUuid')
        if not isinstance(identity, str) or not identity or cache.get('accountUuid') != identity:
            return None
        observed_ms = finite(cache.get('fetchedAtMs'))
        if observed_ms is None or observed_ms <= 0 or not 0 <= time.time() - observed_ms / 1000 < 300:
            return None
        data = cache.get('utilization')
        if not isinstance(data, dict) or not claude_quota_windows(data):
            return None
        # Return an allowlist, never the surrounding CLI configuration.
        keys = ('five_hour', 'seven_day', 'seven_day_sonnet', 'seven_day_opus',
                'seven_day_oauth_apps', 'extra_usage')
        return {**{key: {field: item[field] for field in ('utilization', 'resets_at', 'is_enabled') if field in item}
                   for key in keys if isinstance(item := data.get(key), dict)},
                '_observed_at': observed_ms / 1000}
    except (OSError, ValueError, TypeError, AttributeError):
        return None


async def read_claude_quota():
    """Native /usage owns renewal and fetching, with no inference or auth writes by Loom."""
    cached = claude_usage_cache()
    if cached is not None:
        return cached
    from exo.providers.claude_client import cancel_claude
    exe = shutil.which('claude')
    if not exe:
        raise QuotaReadError('Claude Code is unavailable; quota checks will retry automatically.', retry_seconds=300)

    async def command(*args):
        proc = None
        try:
            kwargs = {'creationflags': 0x08000000 | 0x00000200} if sys.platform == 'win32' else {}
            proc = await asyncio.create_subprocess_exec(
                exe, *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, **kwargs)
            raw = bytearray()
            while chunk := await proc.stdout.read(65536):
                raw.extend(chunk)
                if len(raw) > 1024 * 1024:
                    raise QuotaReadError('Native Claude quota response exceeded the size limit.', retry_seconds=300)
            if await proc.wait() != 0:
                raise QuotaReadError('Native Claude quota check failed; retrying automatically.', retry_seconds=300)
            return raw
        finally:
            if proc is not None:
                await cancel_claude(proc)

    try:
        async with asyncio.timeout(20):
            # This installed release was verified to dispatch /usage locally.
            # Never send a slash prompt to an older/unknown CLI.
            version = (await command('--version')).decode('utf-8').strip()
            match = re.fullmatch(r'(\d+)\.(\d+)\.(\d+) \(Claude Code\)', version)
            if not match or tuple(map(int, match.groups())) < (2, 1, 301):
                raise QuotaReadError('Claude Code 2.1.301 or newer is required for zero-turn quota reporting.', retry_seconds=300)
            report = json.loads(await command(
                '-p', '/usage', '--output-format', 'json', '--no-session-persistence',
                '--strict-mcp-config', '--mcp-config', '{"mcpServers":{}}',
                '--settings', '{"disableAllHooks":true}', '--setting-sources', ''))
            if (not isinstance(report, dict) or report.get('type') != 'result'
                    or report.get('subtype') != 'success' or report.get('is_error') is not False
                    or report.get('local_command') != 'usage' or finite(report.get('num_turns')) != 0
                    or finite(report.get('total_cost_usd')) != 0 or report.get('modelUsage') != {}):
                raise ValueError()
            usage = report.get('usage')
            required = ('input_tokens', 'output_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens')
            if not isinstance(usage, dict) or any(finite(usage.get(key)) != 0 for key in required):
                raise ValueError()
            cached = claude_usage_cache()
            if cached is None:
                raise QuotaReadError('Claude has no fresh account quota observation; retrying automatically.', retry_seconds=300)
            return cached
    except (OSError, TimeoutError, ValueError, UnicodeError):
        raise QuotaReadError('Native Claude quota reporting is unavailable; retrying automatically.', retry_seconds=300) from None


def claude_quota_windows(data):
    result = []
    for key, label, minutes in (('five_hour', '5-hour', 300), ('seven_day', 'Weekly', 10080),
                                ('seven_day_sonnet', 'Weekly Sonnet', 10080), ('seven_day_opus', 'Weekly Opus', 10080),
                                ('seven_day_oauth_apps', 'Weekly OAuth apps', 10080), ('extra_usage', 'Extra usage', None)):
        item = data.get(key)
        if not isinstance(item, dict) or (key == 'extra_usage' and item.get('is_enabled') is not True):
            continue
        used = finite(item.get('utilization'))
        if used is not None and 0 <= used <= 100:
            result.append({'label': label, 'used_percent': used, 'resets_at': timestamp(item.get('resets_at')),
                           'window_minutes': minutes})
    return result


async def read_legacy_antigravity_quota():
    # These are the installed CLI's Cloud Code hosts, not configurable destinations.
    async with asyncio.timeout(15), httpx.AsyncClient(timeout=6, follow_redirects=False, trust_env=False) as client:
        token = await antigravity_access_token()
        for base in ('https://cloudcode-pa.googleapis.com', 'https://daily-cloudcode-pa.googleapis.com'):
            try:
                data = await request_json(client, 'POST', base + '/v1internal:retrieveUserQuotaSummary',
                                          token, provider='antigravity')
                if antigravity_quota_windows(data):
                    return data
            except QuotaReadError as exc:
                # Authentication and throttling are not reasons to hit another host.
                if 'rejected' in str(exc) or 'throttled' in str(exc):
                    raise
        raise QuotaReadError('Antigravity quota summary is unavailable.')


async def read_antigravity_quota():
    """Use the native quota command; legacy HTTP reports different allowances."""
    from exo.providers.gemini_client import _find_agy_exe, cancel_gemini
    exe = _find_agy_exe()

    async def command(*args):
        proc = None
        try:
            kwargs = {'creationflags': 0x08000000 | 0x00000200} if sys.platform == 'win32' else {}
            proc = await asyncio.create_subprocess_exec(
                exe, *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, **kwargs)
            raw = bytearray()
            while chunk := await proc.stdout.read(65536):
                raw.extend(chunk)
                if len(raw) > 1024 * 1024:
                    raise QuotaReadError('Native Antigravity quota response exceeded the size limit.')
            if await proc.wait() != 0:
                raise QuotaReadError('Native Antigravity quota command failed. Check the CLI login.', retry_seconds=300)
            return raw
        finally:
            if proc is not None:
                await cancel_gemini(proc)

    try:
        async with asyncio.timeout(15):
            # Older CLIs may send /usage to a model. Never invoke it without
            # confirming a version that handles this command natively.
            version = (await command('--version')).decode('utf-8').strip()
            match = re.fullmatch(r'v?(\d+)\.(\d+)\.(\d+)(?:[-+][\w.-]+)?', version)
            if not match or tuple(map(int, match.groups())) < (1, 4, 0):
                raise QuotaReadError('Antigravity 1.4.0 or newer is required for zero-turn quota reporting.', retry_seconds=300)
            data = json.loads(await command('-p', '/usage', '--output-format', 'json'))
            if (not isinstance(data, dict) or data.get('status') != 'SUCCESS' or data.get('error')
                    or data.get('num_turns') != 0 or data.get('conversation_id')):
                raise ValueError()
            usage = data.get('usage')
            if not isinstance(usage, dict) or any(finite(value) != 0 for value in usage.values()):
                raise ValueError()
            native = data.get('command')
            if not isinstance(native, dict) or native.get('name') != 'usage' or not isinstance(native.get('data'), dict):
                raise ValueError()
            groups = native['data'].get('groups')
            if not isinstance(groups, list):
                raise ValueError()
            projected = {'groups': [
                {'displayName': group.get('name'), 'buckets': [
                    {'bucketId': bucket.get('id'), 'window': bucket.get('window'),
                     'remainingFraction': bucket.get('remaining_fraction'),
                     'resetTime': bucket.get('reset_time'), 'disabled': bucket.get('disabled')}
                    for bucket in (group.get('buckets') or [])[:20] if isinstance(bucket, dict)]}
                for group in groups[:20] if isinstance(group, dict) and isinstance(group.get('buckets'), list)]}
            if not antigravity_quota_windows(projected):
                raise ValueError()
            return projected
    except (OSError, TimeoutError, ValueError, UnicodeError):
        raise QuotaReadError('Native Antigravity quota reporting is unavailable; capacity is unknown.') from None


def antigravity_quota_windows(data):
    # The summary identifies both windows explicitly. A reset countdown cannot
    # identify a window: even a weekly bucket can reset less than five hours away.
    if 'groups' in data:
        groups = data.get('groups')
        if not isinstance(groups, list):
            return []
        result, seen = [], set()
        buckets_by_id = {
            'gemini-5h': ('google', 'Gemini Models', '5h', '5-hour', 300),
            'gemini-weekly': ('google', 'Gemini Models', 'weekly', 'Weekly', 10080),
            '3p-5h': ('third_party', 'Claude and GPT models', '5h', '5-hour', 300),
            '3p-weekly': ('third_party', 'Claude and GPT models', 'weekly', 'Weekly', 10080),
        }
        for group in groups[:20]:
            buckets = group.get('buckets') if isinstance(group, dict) else None
            if not isinstance(buckets, list):
                continue
            for bucket in buckets[:20]:
                if not isinstance(bucket, dict):
                    continue
                if bucket.get('disabled') is True:
                    continue
                bucket_id = bucket.get('bucketId')
                spec = buckets_by_id.get(bucket_id) if isinstance(bucket_id, str) else None
                if not isinstance(bucket_id, str) or not bucket_id.strip() or len(bucket_id) > 100 or bucket_id in seen:
                    continue
                # New model pools (including Argon) must remain visible. Use
                # explicit window identity, never infer duration from reset time.
                period = bucket.get('window')
                if spec is None:
                    if period not in ('5h', 'weekly'):
                        continue
                    suffix = '-' + period
                    pool = bucket_id[:-len(suffix)] if bucket_id.endswith(suffix) else bucket_id
                    pool = 'provider:' + pool
                    label = group.get('displayName')
                    label = label.strip()[:100] if isinstance(label, str) and label.strip() else bucket_id
                    duration, minutes = ('5-hour', 300) if period == '5h' else ('Weekly', 10080)
                else:
                    pool, label, period, duration, minutes = spec
                fraction = finite(bucket.get('remainingFraction'))
                if bucket.get('window') != period or fraction is None or not 0 <= fraction <= 1:
                    continue
                seen.add(bucket_id)
                result.append({'label': f'{label}: {duration}', 'pool': pool,
                               **({'pool_label': label} if spec is None else {}),
                               'used_percent': round((1 - fraction) * 100, 4),
                               'resets_at': timestamp(bucket.get('resetTime')), 'window_minutes': minutes})
        return sorted(result, key=lambda row: (row['pool'], row['window_minutes']))
    # Compatibility with prior observations; these carry no window identity.
    models = data.get('models')
    if not isinstance(models, dict):
        return []
    result = []
    seen = set()
    for key, item in list(models.items())[:200]:
        if not isinstance(item, dict) or item.get('isInternal') is True:
            continue
        label = item.get('displayName')
        quota = item.get('quotaInfo')
        if not isinstance(label, str) or not label.strip() or not isinstance(quota, dict):
            continue
        fraction = finite(quota.get('remainingFraction'))
        if fraction is None or not 0 <= fraction <= 1:
            continue
        used, reset = round((1 - fraction) * 100, 4), timestamp(quota.get('resetTime'))
        identity = (label, used, reset)
        if identity not in seen:
            seen.add(identity)
            result.append({'label': label[:100], 'used_percent': used, 'resets_at': reset, 'window_minutes': None})
    return result
