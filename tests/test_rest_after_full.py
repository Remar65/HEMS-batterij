from datetime import datetime, timedelta
from types import SimpleNamespace

from custom_components.hems_batterij.coordinator import HemsCoordinator

T0 = datetime.fromisoformat("2027-01-02T04:40:00+01:00")


def test_rest_starts_when_full_and_ends_after_three_hours():
    fake = SimpleNamespace(_full_since=None)
    rest = HemsCoordinator._rest_until
    assert rest(fake, 9.0, 10.24, T0) is None
    assert rest(fake, 10.2, 10.24, T0) == T0 + timedelta(hours=3)
    # Kleine daling houdt de rust vast, na 3 uur is hij voorbij.
    assert rest(fake, 10.0, 10.24, T0 + timedelta(hours=1)) == T0 + timedelta(hours=3)
    assert rest(fake, 10.2, 10.24, T0 + timedelta(hours=3, minutes=1)) is None
    # Flink gezakt en weer vol: nieuwe rust.
    rest(fake, 9.0, 10.24, T0 + timedelta(hours=5))
    assert rest(fake, 10.24, 10.24, T0 + timedelta(hours=8)) == T0 + timedelta(hours=11)
