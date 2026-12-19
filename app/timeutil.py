"""Time helpers. Nothing here reads the machine clock: callers pass the world's `virtual_now`."""
import re
from datetime import datetime, timedelta, timezone, tzinfo, date, time

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def _last_sunday(year, month):
    d = date(year, month, 31)
    return d - timedelta(days=(d.weekday() + 1) % 7)


class _Dublin(tzinfo):
    """Fallback for machines without tz data: GMT, IST between the last Sundays of March and October."""

    def utcoffset(self, dt):
        # dt is local wall time here: compare against transitions expressed in local time
        y = dt.year
        start = datetime(y, 3, _last_sunday(y, 3).day, 1)      # 01:00 local GMT
        end = datetime(y, 10, _last_sunday(y, 10).day, 2)      # 02:00 local IST
        n = dt.replace(tzinfo=None)
        return timedelta(hours=1) if start <= n < end else timedelta(0)

    def dst(self, dt):
        return self.utcoffset(dt)

    def tzname(self, dt):
        return "IST" if self.utcoffset(dt) else "GMT"


def get_tz(name):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        return _Dublin()


def parse_dt(value, default_tz):
    """Parse an ISO-ish date/time; naive values are taken in `default_tz`. Returns aware datetime or None."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc).astimezone(default_tz)
    s = str(value).strip()
    if not s:
        return None
    s = s.replace("Z", "+00:00").replace("z", "+00:00")
    s2 = re.sub(r"\s+", "T", s, count=1) if re.match(r"^\d{4}-\d{2}-\d{2}\s+\d", s) else s
    try:
        dt = datetime.fromisoformat(s2)
    except ValueError:
        try:
            dt = datetime.combine(date.fromisoformat(s2[:10]), time(0, 0))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=default_tz)
    return dt


def parse_now(value):
    """virtual_now: naive values are UTC. None when absent."""
    return parse_dt(value, timezone.utc)


def week_label(d):
    iso = d.isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def _parse_cut(s):
    m = re.match(r"\s*([a-z]{3})[a-z]*\s+(\d{1,2}):(\d{2})", str(s).lower())
    if not m or m.group(1) not in DAYS:
        return None
    return DAYS.index(m.group(1)), int(m.group(2)), int(m.group(3))


def box_timing(now_local, delivery_day, cutoff, tz):
    """Which box a change received at `now_local` lands in.

    Returns dict(late, target_date, target_week, closed_date, cutoff_at) or None if unparseable.
    `late` is True when the box that has already passed its cutoff is still waiting to be delivered:
    the change then applies to the following box (target_*)."""
    cut = _parse_cut(cutoff)
    dd = str(delivery_day or "").lower()[:3]
    if cut is None or dd not in DAYS:
        return None
    cd, h, m = cut
    day = now_local.date()
    c_next = None
    for off in range(0, 8):
        d = day + timedelta(days=off)
        if d.weekday() == cd:
            c = datetime.combine(d, time(h, m), tzinfo=tz)
            if c >= now_local:
                c_next = c
                break
    d_next = c_next.date() + timedelta(days=1)
    while d_next.weekday() != DAYS.index(dd):
        d_next += timedelta(days=1)
    d_prev = d_next - timedelta(days=7)
    c_prev = datetime.combine(c_next.date() - timedelta(days=7), time(h, m), tzinfo=tz)
    end_prev = datetime.combine(d_prev, time(23, 59, 59), tzinfo=tz)
    late = c_prev < now_local <= end_prev
    return {"late": late, "target_date": d_next, "target_week": week_label(d_next),
            "closed_date": d_prev, "cutoff_at": c_next if not late else c_prev}
