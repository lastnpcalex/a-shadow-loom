"""Machine request accounting shared by activity charts and daily snapshots."""

from __future__ import annotations

import asyncio
import json
import logging
import calendar
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from exo.metrics import usage_activity_store as store
from exo.metrics import usage_compute

CACHE_TTL_SECONDS = 600.0
REFRESH_SECONDS = 300
DAILY_WINDOW_DAYS = 60

def _midnight(dt: datetime) -> datetime:
    return dt.replace(hour=0, minute=0, second=0, microsecond=0)


def _week_start(dt: datetime) -> datetime:
    """ISO week start: Monday 00:00 local."""
    d = _midnight(dt)
    return d - timedelta(days=d.weekday())


def _shift_months(dt: datetime, months: int) -> datetime:
    m = dt.month - 1 + months
    year = dt.year + m // 12
    month = m % 12 + 1
    day = min(dt.day, calendar.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


def _coverage(counted: int, turns: int) -> str:
    if turns <= 0:
        return "no-activity"
    ratio = counted / turns
    if ratio >= 0.98:
        return "reported"
    if ratio >= 0.5:
        return "partial"
    if ratio > 0:
        return "sparse"
    return "unavailable"


def _pct_change(current: int, previous: int):
    if current is None or previous is None or previous <= 0:
        return None
    return (current - previous) / previous * 100.0


def _period_bounds(now: datetime) -> list[dict]:
    """Current and equivalent-elapsed-previous windows, in local time."""
    midnight = _midnight(now)
    week_start = _week_start(now)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    year_start = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)

    def elapsed(start: datetime) -> timedelta:
        return now - start

    prev_month_start = _shift_months(month_start, -1)
    prev_year_start = _shift_months(year_start, -12)
    prev_week_start = week_start - timedelta(weeks=1)
    prev_day_start = midnight - timedelta(days=1)

    return [
        {
            "key": "rolling_5h",
            "label": "Last 5 hours",
            "start": datetime.fromtimestamp(now.timestamp()-5*3600, now.tzinfo),
            "end": now,
            "prev_start": datetime.fromtimestamp(now.timestamp()-10*3600, now.tzinfo),
            "prev_end": datetime.fromtimestamp(now.timestamp()-5*3600, now.tzinfo),
        },
        {
            "key": "today",
            "label": "Today",
            "start": midnight,
            "end": now,
            "prev_start": prev_day_start,
            "prev_end": prev_day_start + elapsed(midnight),
        },
        {
            "key": "week",
            "label": "This week",
            "start": week_start,
            "end": now,
            "prev_start": prev_week_start,
            "prev_end": prev_week_start + elapsed(week_start),
        },
        {
            "key": "month",
            "label": "This month",
            "start": month_start,
            "end": now,
            "prev_start": prev_month_start,
            "prev_end": min(month_start, _shift_months(now, -1)),
        },
        {
            "key": "year",
            "label": "This year",
            "start": year_start,
            "end": now,
            "prev_start": prev_year_start,
            "prev_end": _shift_months(now, -12),
        },
    ]



INPUT_NOTE = ("Machine-wide request tokens, using the same accounting as Fleet. "
              "Includes registered Looms and CLI sessions, with cached input included. "
              "Native logs identify harnesses; their backend is not inferred. "
              "Saved reports retain their original figures and accounting method; "
              "they are not added to live totals.")


class UsageActivity:
    def __init__(self, clock=None):
        self.clock = clock or time.time
        self._cache = None
        self._lock = asyncio.Lock()
        self._records = []
        self._refreshing = False
        self._background_started = False
        self._refresh_task = None

    def ready_payload(self):
        """Last completed dashboard snapshot, even if a refresh is running."""
        return self._cache[2] if self._cache else None

    @property
    def background_running(self) -> bool:
        return self._background_started

    def _schedule_refresh(self):
        if self._background_started and (self._refresh_task is None or self._refresh_task.done()):
            self._refresh_task = asyncio.create_task(self.refresh())

    async def refresh(self):
        """Build a new snapshot without making readers wait for it."""
        self._refreshing = True
        try:
            await self.snapshot(force=True)
        finally:
            self._refreshing = False

    async def snapshot(self, force=False):
        from exo.core import database as db
        cache = self._cache
        if (not force and cache and cache[0] == db.DB_PATH
                and (self._refreshing
                     or time.monotonic() - cache[1] < CACHE_TTL_SECONDS)):
            return cache[2]
        async with self._lock:
            cache = self._cache
            cache_key = (db.DB_PATH, time.monotonic())
            if (not force and cache and cache[0] == cache_key[0]
                    and (self._refreshing
                         or cache_key[1] - cache[1] < CACHE_TTL_SECONDS)):
                return cache[2]
            # Finish retention before reading this instance from a separate
            # thread/connection. Never scan native logs or hold a writer across
            # the full messages table scan.
            options = await store.retain_usage_detached(db)
            tz = ZoneInfo(options['timezone'])
            now = datetime.fromtimestamp(self.clock(), tz)
            records = await asyncio.to_thread(usage_compute.request_records, now.timestamp(), current_db=db.DB_PATH)
            if await store.catch_up_needed(await db.get_db(), tz, now, options):
                async with db.write_transaction() as conn:
                    await store.catch_up(conn, tz, now, options, records=records)
            periods = {}
            for spec in _period_bounds(now):
                def window(start, end):
                    return store.summarize([r for r in records if start.timestamp() <= r[0] < end.timestamp()])
                current = window(spec['start'], spec['end'])
                previous = window(spec['prev_start'], spec['prev_end'])
                periods[spec['key']] = {
                    **current, 'label': spec['label'], 'start': spec['start'].isoformat(),
                    'end': spec['end'].isoformat(), 'previous': previous,
                    'prev_start': spec['prev_start'].isoformat(), 'prev_end': spec['prev_end'].isoformat(),
                    'change': {key+'_pct': _pct_change(current[key], previous[key]) for key in ('input','output','total')},
                }
            grouped = {}
            for r in records:
                day = datetime.fromtimestamp(r[0], tz).date().isoformat()
                grouped.setdefault(day, []).append(r)
            daily = []
            for offset in reversed(range(DAILY_WINDOW_DAYS)):
                day = (now.date()-timedelta(days=offset)).isoformat()
                daily.append({'day': day, **store.summarize(grouped.get(day, []))})
            all_time = store.summarize(records)
            all_time['first_recorded_turn'] = next((datetime.fromtimestamp(r[0],tz).isoformat()
                for r in sorted(records, key=lambda r:r[0]) if r[2] is not None or r[3] is not None), None)
            elapsed_days = (now.date()-datetime.fromtimestamp(min(r[0] for r in records),tz).date()).days+1 if records else 0
            active_days = len(grouped)
            snapshots = await store.report_history(await db.get_db(), tz)
            payload = {
                'generated_at': now.isoformat(), 'timezone': str(tz),
                'periods': periods, 'daily': daily, 'providers': store.providers(records),
                'all_time': all_time, 'input_semantics': INPUT_NOTE, 'settings': options,
                'averages': {'active_days': active_days, 'calendar_days': elapsed_days,
                    'turns_per_day': len(records)/elapsed_days if elapsed_days else 0,
                    'turns_per_active_day': len(records)/active_days if active_days else 0},
                'snapshots': snapshots,
                'accounting': usage_compute.ACCOUNTING, 'scope': 'machine',
            }
            self._records = records
            self._cache = (*cache_key, payload)
            return payload

    async def live_payload(self, payload):
        """Refresh only today and the last five hours from a bounded read."""
        from exo.core import database as db
        tz = ZoneInfo(payload['timezone'])
        now = datetime.fromtimestamp(self.clock(), tz)
        specs = {spec['key']: spec for spec in _period_bounds(now)}
        earliest = min(specs['today']['prev_start'], specs['rolling_5h']['prev_start'])
        # A turn written since the snapshot is not in usage_activity_footer yet.
        await store.retain_usage_detached(
            db,
            where="created_at >= ?",
            params=(earliest.timestamp(),),
        )
        records = await asyncio.to_thread(
            usage_compute.request_records, now.timestamp(),
            start=earliest.timestamp(), current_db=db.DB_PATH)

        def window(start, end):
            left, right = start.timestamp(), end.timestamp()
            return store.summarize([r for r in records if left <= r[0] < right])

        periods = dict(payload.get('periods') or {})
        for key in ('today', 'rolling_5h'):
            spec = specs[key]
            current = window(spec['start'], spec['end'])
            previous = window(spec['prev_start'], spec['prev_end'])
            periods[key] = {
                **periods.get(key, {}), **current,
                'label': spec['label'],
                'start': spec['start'].isoformat(),
                'end': spec['end'].isoformat(),
                'previous': previous,
                'prev_start': spec['prev_start'].isoformat(),
                'prev_end': spec['prev_end'].isoformat(),
                'change': {field + '_pct': _pct_change(current[field], previous[field])
                           for field in ('input', 'output', 'total')},
            }
        daily = list(payload.get('daily') or [])
        if daily and daily[-1].get('day') == now.date().isoformat():
            daily[-1] = {**daily[-1], **window(specs['today']['start'], specs['today']['end'])}
        return {**payload, 'periods': periods, 'daily': daily,
                'live_generated_at': now.isoformat()}

    async def yesterday(self):
        from exo.core import database as db
        async with self._lock:
            options = await store.retain_usage_detached(db)
            tz = ZoneInfo(options['timezone'])
            now = datetime.fromtimestamp(self.clock(),tz)
            records = await asyncio.to_thread(usage_compute.request_records, now.timestamp(), current_db=db.DB_PATH)
            async with db.write_transaction() as conn:
                result = await store.save_report(conn, now.date()-timedelta(days=1), tz, now, records=records)
            self._cache = None
            self._schedule_refresh()
            return result

    async def chart(self, period='month', start=None, end=None, group='harness', selection='all'):
        from exo.metrics.usage_activity_chart import build_chart
        snapshot = await self.snapshot()
        now = datetime.fromisoformat(snapshot['generated_at']).astimezone(ZoneInfo(snapshot['timezone']))
        result = build_chart(self._records, now,
                             period, start, end, group, selection)
        result['accounting'] = usage_compute.ACCOUNTING
        result['scope'] = 'machine'
        return result

    async def configure(self, data):
        if not isinstance(data,dict) or set(data) != {'timezone','hour','enabled'}:
            raise ValueError('Supply timezone, hour and enabled')
        if type(data['hour']) is not int or not 0 <= data['hour'] <= 23 or type(data['enabled']) is not bool:
            raise ValueError('Hour must be 0–23; enabled must be a boolean')
        if not isinstance(data['timezone'],str):
            raise ValueError('Timezone must be an IANA name')
        try:
            ZoneInfo(data['timezone'])
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError('Unknown IANA timezone') from None
        from exo.core import database as db
        async with self._lock:
            async with db.write_transaction() as conn:
                await store.ensure_schema(conn)
                await conn.execute('INSERT OR REPLACE INTO usage_activity_settings VALUES (1, ?)', (json.dumps(data),))
            self._cache = None
        self._schedule_refresh()
        return data

    async def run(self):
        self._background_started = True
        while True:
            try:
                await self.refresh()
            except Exception:
                logging.getLogger(__name__).exception('Usage Activity refresh failed')
            await asyncio.sleep(REFRESH_SECONDS)


activity = UsageActivity()
router = APIRouter(prefix='/api/usage')


@router.get('/activity')
async def get_activity(refresh: bool = False):
    if refresh:
        activity._schedule_refresh()
    payload = activity.ready_payload()
    if payload is None:
        if activity.background_running:
            return JSONResponse({
                'status': 'warming',
                'generated_at': datetime.now().astimezone().isoformat(),
                'periods': {}, 'daily': [], 'providers': [], 'all_time': {},
                'settings': {}, 'snapshots': [],
                'accounting': usage_compute.ACCOUNTING, 'scope': 'machine',
            }, headers={'Cache-Control': 'no-store'})
        payload = await activity.snapshot()
    try:
        payload = await activity.live_payload(payload)
    except Exception:
        logging.getLogger(__name__).exception('Usage Activity live tail failed')
    # Reports are small and may be created by another request while the heavier
    # period snapshot is cached; keep the picker current without a full rebuild.
    from exo.core import database as db
    conn = await db.get_db()
    payload = {**payload, 'snapshots': await store.report_history(
        conn, ZoneInfo(payload['timezone']))}
    return JSONResponse(payload, headers={'Cache-Control': 'no-store'})


@router.post('/snapshots/yesterday')
async def create_yesterday():
    return await activity.yesterday()


@router.get('/chart')
async def get_chart(period: str = 'month', start: str | None = None, end: str | None = None,
                    group: str = 'harness', selection: str = 'all'):
    try:
        return JSONResponse(await activity.chart(period,start,end,group,selection),headers={'Cache-Control':'no-store'})
    except ValueError as exc:
        raise HTTPException(400,str(exc)) from exc


@router.put('/settings')
async def put_settings(data: dict):
    try:
        return await activity.configure(data)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
