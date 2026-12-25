"""Load the locked New York rules without relying on the workstation time zone."""

from importlib.resources import files
from zoneinfo import ZoneInfo

import tzdata

from backend.domain.market_time import FxCalendar


def load_fx_calendar() -> FxCalendar:
    """Read the packaged IANA rules or fail rather than silently changing calendars."""
    with files("tzdata.zoneinfo.America").joinpath("New_York").open("rb") as source:
        zone = ZoneInfo.from_file(source, key="America/New_York")
    return FxCalendar(zone, tzdata.IANA_VERSION)
