"""Dates, cutoffs and weeks. Everything is computed from the world's clock, never the machine's."""
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from . import config

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def tzinfo(name=None):
    try:
        return ZoneInfo(name or config.TZ)
    except Exception:  # unknown zone name in a record
        return ZoneInfo(config.TZ)


def parse_dt(value, default_tz=None):
    """ISO-ish string -> aware datetime (naive values are read in default_tz, UTC when none)."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        s = str(value).strip().replace("Z", "+00:00").replace("z", "+00:00")
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            try:
                dt = datetime.combine(date.fromisoformat(s[:10]), time(0, 0))
            except ValueError:
                return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=default_tz or timezone.utc)
    return dt


def local(dt):
    return dt.astimezone(tzinfo())


def week_label(d):
    iso = d.isocalendar()
    return "%d-W%02d" % (iso[0], iso[1])


def week_monday(year, week):
    return date.fromisocalendar(year, week, 1)


def day_key(value):
    """'Tuesday' / 'TUE' / 'tue' -> 'tue' (None when it is not a delivery day we know)."""
    if not isinstance(value, str):
        return None
    k = value.strip().lower()[:3]
    return k if k in config.CUTOFFS else None


def cutoffs_for(rules):
    return config.CUTOFFS_OLD if rules == config.RULES_OLD else config.CUTOFFS


def cutoff_for(delivery_date, key, rules=None):
    """Packing cutoff (aware, Irish time) of the box delivered on delivery_date."""
    table = cutoffs_for(rules)
    spec = table[key]
    if key == "thu" and table is config.CUTOFFS and delivery_date - timedelta(days=2) < date.fromisoformat(
            config.THU_NEW_EFFECTIVE_FROM):
        spec = config.CUTOFFS_OLD[key]  # a box whose cutoff fell before the change keeps the old cutoff
    wd_name, hhmm = spec.split()
    idx = DAYS.index(wd_name[:3])
    hh, mm = (int(x) for x in hhmm.split(":"))
    d = delivery_date
    while d.weekday() != idx:
        d -= timedelta(days=1)
    return datetime.combine(d, time(hh, mm), tzinfo=tzinfo())


def is_late(now, cutoff):
    now = local(now).replace(second=0, microsecond=0)
    return now >= cutoff if config.CUTOFF_MINUTE_IS_LATE else now > cutoff


def pick_box(now, key, named_date=None, rules=None):
    """The box a change applies to.

    -> (delivery_date, late): late is True when the first candidate box had already closed, so the
    change applies to a later box. A named date names the box (its week); with no date it is the
    next box. Gives (None, True) when nothing sensible is found.
    """
    now_l = local(now)
    widx = DAYS.index(key)
    if named_date is None:
        d = now_l.date()
        while d.weekday() != widx:
            d += timedelta(days=1)
    else:
        d = named_date - timedelta(days=named_date.weekday()) + timedelta(days=widx)
    late = False
    for _ in range(60):
        if not is_late(now, cutoff_for(d, key, rules)):
            return d, late
        late = True
        d += timedelta(days=7 * config.LATE_APPLIES_TO_WEEKS_LATER)
    return None, True
