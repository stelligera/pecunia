"""Calendar clock confined to synthetic child servers/fixtures, with no production hooks."""
from contextlib import contextmanager
import datetime as dt
from unittest.mock import patch


@contextmanager
def frozen_clock(day=None):
    if day is None:
        yield
        return
    original_date, original_datetime = dt.date, dt.datetime
    chosen = original_date.fromisoformat(day)
    if chosen.isoformat() != day:
        raise ValueError('Canonical synthetic date required')
    instant = original_datetime(chosen.year, chosen.month, chosen.day, 12, tzinfo=dt.timezone.utc)

    class DateMeta(type):
        def __instancecheck__(cls, instance):
            return isinstance(instance, original_date)

    class DateTimeMeta(type):
        def __instancecheck__(cls, instance):
            return isinstance(instance, original_datetime)

    class FrozenDate(original_date, metaclass=DateMeta):
        @classmethod
        def today(cls):
            return cls(chosen.year, chosen.month, chosen.day)

    class FrozenDateTime(original_datetime, metaclass=DateTimeMeta):
        @classmethod
        def now(cls, tz=None):
            value = instant.astimezone(tz) if tz else instant.replace(tzinfo=None)
            return cls.fromisoformat(value.isoformat())

        @classmethod
        def today(cls):
            return cls.now()

        @classmethod
        def utcnow(cls):
            return cls.now()

    with patch.object(dt, 'date', FrozenDate), patch.object(dt, 'datetime', FrozenDateTime):
        yield
