"""Read GTFS-realtime service alerts and match them to a configured departure.

Adapted from upstream v1.1.0 (MIT). Like realtime.py, this module does not
import Home Assistant.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from google.transit import gtfs_realtime_pb2

from .realtime import has_numeric_prefix, normalize_prefixed_id, route_id_matches


@dataclass(frozen=True)
class AlertSelector:
    """What an alert applies to; every field that is set has to match."""

    route_id: str = ""
    stop_id: str = ""
    direction_id: int | None = None
    trip_id: str = ""
    trip_start_date: str = ""
    trip_start_time: str = ""

    @property
    def names_trip(self) -> bool:
        return bool(self.trip_id or self.trip_start_date or self.trip_start_time)


@dataclass(frozen=True)
class ServiceAlert:
    """A service alert with every published translation, as (language, text)."""

    header: tuple[tuple[str, str], ...]
    description: tuple[tuple[str, str], ...]
    url: tuple[tuple[str, str], ...]
    cause: str | None
    effect: str | None
    periods: tuple[tuple[int, int], ...]
    selectors: frozenset[AlertSelector]

    def active_period(self, now: dt.datetime) -> tuple[int, int] | None:
        """Return the (start, end) that includes now; 0 means unbounded."""
        if not self.periods:
            return 0, 0
        timestamp = now.timestamp()
        for start, end in self.periods:
            if start <= timestamp and (not end or timestamp < end):
                return start, end
        return None


def build_alerts(feed) -> list[ServiceAlert]:
    """Decode the alerts in a feed. Activity is evaluated when they are shown."""
    alerts = []
    for entity in feed.entity:
        if entity.is_deleted or not entity.HasField("alert"):
            continue
        alert = entity.alert
        selectors = frozenset(_selectors(alert.informed_entity))
        if not selectors:
            continue
        alerts.append(
            ServiceAlert(
                header=_translations(alert.header_text),
                description=_translations(alert.description_text),
                url=_translations(alert.url),
                cause=_enum_name(alert, "cause", gtfs_realtime_pb2.Alert.Cause),
                effect=_enum_name(alert, "effect", gtfs_realtime_pb2.Alert.Effect),
                periods=tuple((p.start, p.end) for p in alert.active_period),
                selectors=selectors,
            )
        )
    return alerts


def matching_alerts(
    alerts,
    *,
    stop_id: str,
    route_id: str,
    departures,
    now: dt.datetime,
    station_id: str | None = None,
    route_directions=None,
) -> list[ServiceAlert]:
    """Return the active alerts for a stop, optionally limited to one route.

    ``route_directions`` maps each route the static schedule has at this stop to
    its directions there, or to None when the schedule does not say.
    """
    route_directions = route_directions or {}
    stop_ids = {stop_id, station_id} if station_id else {stop_id}
    reports = [
        report for detail in departures for report in (detail._reports or (detail,))
    ]
    if route_id:
        routes = {route_id}
    else:
        # A suspended route has alerts but no departures, so also use the schedule.
        routes = {report.route_id for report in reports if report.route_id}
        routes.update(route_directions)

    def matches(selector: AlertSelector) -> bool:
        if selector.stop_id and selector.stop_id not in stop_ids:
            return False
        if selector.route_id:
            if route_id:
                if not route_id_matches(route_id, selector.route_id):
                    return False
            # Without a configured route, any route at an affected stop counts.
            elif not selector.stop_id and not any(
                _same_id(route, selector.route_id) for route in routes
            ):
                return False
        if selector.names_trip and not any(
            _is_trip(selector, report) for report in reports
        ):
            return False
        if selector.direction_id is None:
            return True
        directions = [
            known
            for route, known in route_directions.items()
            if (not route_id or route == route_id)
            and (not selector.route_id or _same_id(route, selector.route_id))
        ]
        # Hide another direction's alert only when the schedule proves it.
        return (
            not directions
            or None in directions
            or any(selector.direction_id in known for known in directions)
        )

    return [
        alert
        for alert in alerts
        if alert.active_period(now) is not None and any(map(matches, alert.selectors))
    ]


def alert_attributes(alert: ServiceAlert, now: dt.datetime, language: str) -> dict:
    """Serialize an active alert, with texts in ``language`` when available."""
    period = alert.active_period(now)
    until = None
    if period and period[1]:
        try:
            until = (
                dt.datetime.fromtimestamp(period[1], dt.timezone.utc)
                .astimezone(now.tzinfo)
                .isoformat()
            )
        except (ValueError, OverflowError, OSError):
            pass  # Some feeds use a far-future sentinel for "until further notice".
    return {
        "header": _best_text(alert.header, language),
        "description": _best_text(alert.description, language),
        "url": _best_text(alert.url, language),
        "cause": alert.cause,
        "effect": alert.effect,
        "until": until,
    }


def _selectors(entities):
    for entity in entities:
        trip = entity.trip
        direction = None
        if entity.HasField("direction_id"):
            direction = entity.direction_id
        elif trip.HasField("direction_id"):
            direction = trip.direction_id
        selector = AlertSelector(
            route_id=entity.route_id or trip.route_id,
            stop_id=entity.stop_id,
            direction_id=direction,
            trip_id=trip.trip_id,
            trip_start_date=trip.start_date,
            trip_start_time=trip.start_time,
        )
        # One that only names a mode (all buses) could be about anything here;
        # one that only names an agency applies to every departure.
        if selector != AlertSelector() or (
            entity.agency_id and not entity.HasField("route_type")
        ):
            yield selector


def _is_trip(selector: AlertSelector, report) -> bool:
    if selector.trip_id and not _same_id(selector.trip_id, report.trip_id):
        return False
    for wanted, observed in (
        (selector.trip_start_date, report.trip_start_date),
        (selector.trip_start_time, report.trip_start_time),
    ):
        # A trip ID is enough when the provider omits the run; without a trip
        # ID the run is all there is, so it has to be known and equal.
        if wanted and wanted != observed and (observed or not selector.trip_id):
            return False
    return True


def _same_id(left: str | None, right: str | None) -> bool:
    """Compare IDs across providers, one of which may add an agency prefix."""
    if not left or not right:
        return False
    if left == right:
        return True
    if has_numeric_prefix(left) and has_numeric_prefix(right):
        return False
    return normalize_prefixed_id(left) == normalize_prefixed_id(right)


def _enum_name(alert, field: str, enum) -> str | None:
    if not alert.HasField(field):
        return None
    try:
        return enum.Name(getattr(alert, field))
    except ValueError:
        return None


def _translations(text) -> tuple[tuple[str, str], ...]:
    return tuple((item.language, item.text) for item in text.translation if item.text)


def _best_text(translations, language: str) -> str | None:
    """Prefer the same language, then an untagged text, then the first one."""
    # NYC adds an HTML version of each text, tagged "en-html".
    plain = [
        item for item in translations if not item[0].lower().endswith("-html")
    ] or translations
    if not plain:
        return None
    wanted = language.lower()

    def rank(item):
        tag = item[0].lower()
        if tag == wanted:
            return 0
        if tag and tag.split("-")[0] == wanted.split("-")[0]:
            return 1
        return 3 if tag else 2

    return min(plain, key=rank)[1]
