"""Read GTFS-realtime service alerts and match them to a configured departure.

Adapted from upstream v1.1.0 (MIT). Like realtime.py, this module does not
import Home Assistant.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, replace

from google.transit import gtfs_realtime_pb2

from .realtime import (
    TRACKING_SOURCE_SCHEDULE,
    TRACKING_SOURCE_TRANSIT_APP,
    IdIndex,
    effective_trip,
    normalize_prefixed_id,
    same_id,
)

# Whether a removed trip would have served a sensor's route and stop.
_HERE, _ELSEWHERE, _UNKNOWN, _UNSCHEDULED = range(4)


@dataclass(frozen=True)
class AlertSelector:
    """What an alert applies to; every field that is set has to match."""

    route_id: str = ""
    stop_id: str = ""
    direction_id: int | None = None
    agency_id: str = ""
    route_type: int | None = None
    trip_id: str = ""
    trip_start_date: str = ""
    trip_start_time: str = ""

    @property
    def names_place(self) -> bool:
        return bool(self.route_id or self.stop_id or self.names_trip)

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

    def active_until(self, now: dt.datetime) -> int | None:
        """Return when the alert stops being active: 0 if open, None if inactive."""
        if not self.periods:
            return 0
        timestamp = until = now.timestamp()
        # Periods may overlap or follow on from each other, in any order.
        for start, end in sorted(self.periods):
            if start > until:
                break
            if not end:
                return 0
            until = max(until, end)
        return until if until > timestamp else None


@dataclass(frozen=True)
class RemovedTrip:
    """A trip that was cancelled, or that skips some stops.

    It is not a departure, but alerts that explain why have to match it.
    """

    trip_id: str
    route_id: str
    trip_start_date: str
    trip_start_time: str
    # A cancellation may list only some of its stops, or none.
    stop_ids: frozenset[str]
    cancelled: bool
    _direction_id: int | None = None


class RemovedTrips(list):
    """The removed trips in a feed, with every route and trip in it.

    ``trip_runs`` has the start date, start time and direction of each run of a
    trip ID, and ``trip_routes`` the routes that the feed itself says it is on.
    ``route_ids`` has an empty ID if some trip's route is not known.
    """

    def __init__(self):
        super().__init__()
        self.route_ids = set()
        self.trip_runs = IdIndex()
        self.trip_routes = {}


def build_removed_trips(feed, vehicles=None) -> RemovedTrips:
    """Return the trips a TripUpdates feed takes away from riders.

    DELETED trips are left out: GTFS-realtime says not to tell riders about them.
    As for departures, a stop has to be identified by its stop_id. When a trip
    omits its route, other runs of it or the ``vehicles`` index supply that.
    """
    removed = RemovedTrips()
    trip_routes = removed.trip_routes
    for entity in feed.entity:
        if entity.is_deleted or not entity.HasField("trip_update"):
            continue
        for trip in (entity.trip_update.trip, effective_trip(entity.trip_update)):
            if trip.trip_id and trip.route_id:
                trip_routes.setdefault(trip.trip_id, set()).add(trip.route_id)
    for entity in feed.entity:
        if entity.is_deleted or not entity.HasField("trip_update"):
            continue
        trip = effective_trip(entity.trip_update)
        for known in (trip, entity.trip_update.trip):
            direction = known.direction_id if known.HasField("direction_id") else None
            runs = removed.trip_runs.setdefault(known.trip_id, set())
            # A duplicate that does not date its original tells of no run of it.
            if known.start_date or known.trip_id == trip.trip_id:
                runs.add((known.start_date, _padded(known.start_time), direction))
        route_id = trip.route_id
        for known in (trip, entity.trip_update.trip):
            routes = trip_routes.get(known.trip_id, ())
            if not route_id and len(routes) == 1:
                route_id, = routes
        if not route_id and vehicles is not None:
            route_id = vehicles.route_for(entity.trip_update)
        removed.route_ids.add(route_id)
        stops = entity.trip_update.stop_time_update
        cancelled = trip.schedule_relationship == trip.CANCELED
        if trip.schedule_relationship == trip.DELETED:
            continue
        stop_ids = frozenset(
            stop.stop_id
            for stop in stops
            if stop.stop_id
            and (cancelled or stop.schedule_relationship == stop.SKIPPED)
        )
        if cancelled or stop_ids:
            removed.append(
                RemovedTrip(
                    trip.trip_id,
                    route_id,
                    trip.start_date,
                    _padded(trip.start_time),
                    stop_ids,
                    cancelled,
                    trip.direction_id if trip.HasField("direction_id") else None,
                )
            )
    removed.trip_runs.prepare()
    return removed


class AlertSnapshot(list):
    """Alerts with the removed trips to match them with, unless departures have some."""

    def __init__(self, alerts, removed_trips):
        super().__init__(alerts)
        self.removed_trips = removed_trips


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
    stop_trips=None,
    station_trips=None,
    route_types=None,
    route_agencies=None,
    trip_directions=None,
    removed_trips=(),
) -> list[ServiceAlert]:
    """Return the active alerts for a stop, optionally limited to one route.

    ``route_directions`` maps each route the static schedule has at this stop to
    its directions there, or to None when the schedule does not say, and
    ``stop_trips`` maps each trip it has at this stop to its route, as
    ``station_trips`` does for all platforms of the station.
    ``route_types`` and ``route_agencies`` map its routes to their GTFS mode and
    agency, and ``trip_directions`` its trips to their direction.
    ``removed_trips`` come from ``build_removed_trips``.
    """
    stop_ids = {stop_id, station_id} if station_id else {stop_id}
    # Most alerts are for other stops, which is quick to tell.
    active = [
        alert
        for alert in alerts
        if any(not item.stop_id or item.stop_id in stop_ids for item in alert.selectors)
        and alert.active_until(now) is not None
    ]
    if not active:
        return []
    route_directions = _index(route_directions)
    route_agencies = _index(route_agencies)
    route_types = _index(route_types)
    stop_trips = _index(stop_trips)
    station_trips = _index(station_trips)
    trip_directions = _index(trip_directions)
    agencies = set(route_agencies.values())
    # Each trip is the group of reports that providers made about it.
    trips = [(detail._reports or (detail,), _HERE) for detail in departures]

    def scheduled_routes(reports) -> set[str]:
        return {stop_trips.lookup(report.trip_id) for report in reports} - {None}

    def routes_of(reports) -> set[str]:
        """Return a trip's routes, by the schedule's own IDs if it has the trip."""
        # A departure may have a public name for its route, which can be another's ID.
        return scheduled_routes(reports) or routes_in_feed(reports) or {
            report.route_id for report in reports if report.route_id
        }

    def routes_in_feed(reports) -> set[str]:
        return {
            route
            for report in reports
            for route in feed_trip_routes.get(feed_trip_id(report.trip_id), ())
        }

    def directions_of(reports) -> set[int]:
        known = {report._direction_id for report in reports} - {None} or {
            trip_directions.lookup(report.trip_id) for report in reports
        } - {None}
        # Every run of a trip goes the same way.
        return known or {
            direction
            for report in reports
            for _, _, direction in feed_runs(report.trip_id)
        } - {None}

    def serves_route(route: str, directions: set[int]) -> bool | None:
        """Return whether this stop has a route in one of these directions.

        None means that nothing is known about the route here.
        """
        if not any(same_route(known, route) for known in routes):
            return None
        here = directions_here(route)
        return not (directions and here and directions.isdisjoint(here))

    # The agency's own feed, like its schedule, has different IDs for different things.
    feed_routes = getattr(removed_trips, "route_ids", set())
    feed_trips = getattr(removed_trips, "trip_runs", IdIndex())
    feed_trip_routes = getattr(removed_trips, "trip_routes", {})

    def same_route(left: str | None, right: str | None) -> bool:
        return route_directions.same(left, right) and (
            left == right or not {left, right} <= feed_routes
        )

    def same_trip(left: str | None, right: str | None) -> bool:
        return stop_trips.same(left, right) and (
            left == right or not {left, right} <= feed_trips.keys()
        )

    def feed_trip_id(trip_id: str | None) -> str | None:
        """Return the ID that the feed has for a trip, if it has the trip."""
        if not trip_id or trip_id in feed_trips:
            return trip_id
        found = feed_trips.similar(trip_id)
        # The schedule may know that the similar one is another trip.
        if len(found) == 1 and same_trip(trip_id, found[0]):
            return found[0]
        return None

    def feed_runs(trip_id: str | None):
        """Return the runs that the feed has of a trip."""
        return feed_trips.get(feed_trip_id(trip_id), ()) if trip_id else ()

    if route_id:
        routes = {route_id}
    else:
        # A suspended route has alerts but no departures, so also use the schedule.
        routes = {route for reports, _ in trips for route in routes_of(reports)}
        routes.update(route_directions)
    # Trains may use another direction's platform for a while, against the schedule.
    live_directions = [
        (names, directions)
        for reports, _ in trips
        if (directions := directions_of(reports))
        and (names := {route_id} if route_id else routes_of(reports))
    ]

    def directions_here(route: str | None) -> set[int] | None:
        """Return the directions a route has at this stop, or None if not known."""
        here = route_directions.lookup(route)
        return here and here.union(*(
            directions for names, directions in live_directions
            if any(same_route(name, route) for name in names)
        ))

    # A disruption can cancel thousands of trips. Few matter: those that an alert
    # may name, and those that show that another route comes to this stop.
    named_trips = {
        normalize_prefixed_id(item.trip_id)
        for alert in active for item in alert.selectors
        if item.names_trip and (not item.stop_id or item.stop_id in stop_ids)
    }
    for removed in removed_trips:
        if not (
            "" in named_trips
            or stop_id in removed.stop_ids
            or (named_trips and normalize_prefixed_id(removed.trip_id) in named_trips)
        ):
            continue
        route = removed.route_id
        if not route_directions.knows(route):
            route = stop_trips.lookup(removed.trip_id) or route
        if route_id and route and (
            not same_route(route_id, route) or len(route_directions.similar(route)) > 1
        ):
            continue
        trip = replace(removed, route_id=route)
        serves = serves_route(route, directions_of((trip,)))
        place = _place_removed(trip, stop_id, bool(route_id), serves, stop_trips)
        if place != _ELSEWHERE:
            trips.append(((trip,), place))
    if not route_id:
        routes.update(
            route
            for reports, place in trips
            if place == _HERE
            for route in routes_of(reports)
        )
    live_trips = {report.trip_id for reports, _ in trips for report in reports} - {None, ""}
    live_routes = {report.route_id for reports, _ in trips for report in reports} - {None, ""}
    trips_by_id = {}
    for trip in trips:
        for trip_id in {normalize_prefixed_id(report.trip_id) for report in trip[0]}:
            trips_by_id.setdefault(trip_id, []).append(trip)

    def fits_route(
        selector: AlertSelector, route: str | None, directions=None
    ) -> bool:
        """Compare with what the schedule knows about one route at this stop.

        ``directions`` are those of a particular trip, when known.
        """
        agency = route_agencies.lookup(route)
        # Alerts may call an agency something else than the schedule does (New York's
        # subway has "MTASBWY" and "MTA NYCT"). Other exact IDs then outweigh it.
        if selector.agency_id not in agencies and (
            selector.stop_id
            or (selector.route_id and selector.route_id == route)
            or (selector.route_id in live_routes and same_route(selector.route_id, route))
            or (selector.trip_id and stop_trips.knows(selector.trip_id))
            or selector.trip_id in live_trips
        ):
            agency = None
        directions = directions or directions_here(route)
        same_mode = _covers_mode(selector.route_type, route_types.lookup(route))
        # An alert for a whole mode has to be known to concern this route.
        if selector.route_type is not None and not selector.names_place:
            if not same_mode:
                return False
        # Hide others only when the schedule proves that they are not for it.
        return not (
            (selector.agency_id and agency and agency != selector.agency_id)
            or same_mode is False
            or (
                selector.direction_id is not None
                and directions is not None
                and selector.direction_id not in directions
            )
        )

    def trips_at(selector: AlertSelector):
        """Return the scheduled trips at the stop or station an alert names."""
        return stop_trips if selector.stop_id == stop_id else station_trips or stop_trips

    def is_ambiguous_route(selector: AlertSelector) -> bool:
        """Return whether several known routes could be the one an alert means."""
        known = route_directions.similar(selector.route_id)
        if selector.stop_id:
            here = {*trips_at(selector).values(), *route_directions}
            known = [route for route in known if route in here]
        elif (
            not known
            and selector.route_id not in feed_routes
            and selector.route_id != route_id
        ):
            # Without a schedule the feed can still tell that there are several.
            known = [route for route in feed_routes if same_id(route, selector.route_id)]
        return len([route for route in known if fits_route(selector, route)]) > 1

    def similar_trips(selector: AlertSelector) -> list[str]:
        """Return the known trips that could be the one an alert means."""
        found = []
        for trip in stop_trips.similar(selector.trip_id):
            route = stop_trips.get(trip) or stop_trips.others.get(trip)
            if (
                (selector.stop_id and trip not in trips_at(selector))
                or (selector.route_id and route and not same_route(selector.route_id, route))
                or not fits_route(selector, route, {trip_directions.lookup(trip)} - {None})
            ):
                continue
            found.append(trip)
        return found

    def routes_for(selector: AlertSelector, reports) -> set[str]:
        # Departures of a configured route are on it, whatever a provider calls it.
        return {route_id} if route_id else routes_of(reports) or {selector.route_id}

    def fits_trip(selector: AlertSelector, reports) -> bool:
        directions = directions_of(reports)
        return all(
            fits_route(selector, route, directions)
            for route in routes_for(selector, reports)
        )

    def may_come_here(selector: AlertSelector, reports) -> bool:
        """Return whether a trip at this station may use this stop.

        Other platforms may have trips, routes or directions that do not come here.
        """
        for report in reports:
            trip_id = report.trip_id
            if trip_id in station_trips or stop_trips.knows(trip_id):
                scheduled = {trip_id} & station_trips.keys()
            else:
                scheduled = station_trips.similar(trip_id)
            if scheduled and not any(trip in stop_trips for trip in scheduled):
                return False
        trip_routes = routes_for(selector, reports)
        if trip_routes == {""} or not routes:
            return True
        directions = directions_of(reports)
        return any(serves_route(route, directions) for route in trip_routes)

    def is_on_another_route(selector: AlertSelector, reports) -> bool:
        """Return whether the trip is known to be on a route the alert does not name."""
        if not selector.route_id:
            return False
        # Transit may give the public name of a route, which can be another's ID.
        in_feed = routes_in_feed(reports) or feed_routes & {
            report.route_id for report in reports
            if getattr(report, "tracking_source", None)
            not in (TRACKING_SOURCE_TRANSIT_APP, TRACKING_SOURCE_SCHEDULE)
        }
        if selector.route_id in feed_routes and in_feed and selector.route_id not in in_feed:
            return True
        scheduled = scheduled_routes(reports)
        return bool(scheduled) and route_directions.knows(selector.route_id) and not any(
            same_route(selector.route_id, route) for route in scheduled
        )

    def matches_trip(selector: AlertSelector) -> bool:
        """Return whether one trip satisfies the whole selector."""
        candidates = trips
        if selector.trip_id:
            candidates = trips_by_id.get(normalize_prefixed_id(selector.trip_id), ())
        wanted = (
            selector.trip_start_date, selector.trip_start_time, selector.direction_id
        )

        def may_run(trip_id) -> bool:
            """Return whether the feed has a run of this trip that the alert may mean."""
            return any(
                all(
                    one in (None, "") or other in (None, "") or one == other
                    for one, other in zip(wanted, run)
                )
                for run in feed_trips[trip_id]
            )

        # An alert can itself say that a removed trip concerns this sensor, but
        # its route alone does not outweigh a schedule without the trip.
        names_route_here = selector.route_id and (
            route_id or any(same_route(route, selector.route_id) for route in routes)
        )
        found = [
            trip for trip in candidates
            if _is_trip(
                selector,
                trip[0],
                # Departures of a configured route are on it.
                None if route_id else routes_of(trip[0])
                | {report.route_id for report in trip[0] if report.route_id},
                same_route,
                same_trip,
                feed_runs,
            )
            and (route_id or not is_on_another_route(selector, trip[0]))
        ]
        if selector.trip_id:
            found = [
                trip for trip in found
                if any(report.trip_id == selector.trip_id for report in trip[0])
            ] or found
        found = [trip for trip in found if fits_trip(selector, trip[0])]
        # Two agencies' trips can look the same without their prefixes.
        ids = {
            report.trip_id for reports, _ in found for report in reports
            if same_trip(selector.trip_id, report.trip_id)
        }
        if found and selector.trip_id:
            ids.update(similar_trips(selector))
        if selector.trip_id not in ids:
            if len(ids) > 1:
                return False
            # The feed may have several too, but not which of them the rest settles.
            if (
                selector.trip_id
                and not (selector.route_id or selector.stop_id or selector.agency_id)
                and sum(map(may_run, feed_trips.similar(selector.trip_id))) > 1
            ):
                return False
        for reports, place in found:
            if (
                place == _HERE
                or selector.stop_id == stop_id
                or (selector.stop_id and may_come_here(selector, reports))
                or (place == _UNKNOWN and names_route_here)
            ):
                return True
        return False

    def matches(selector: AlertSelector) -> bool:
        if selector.stop_id and selector.stop_id not in stop_ids:
            return False
        if (
            selector.route_id
            and route_id
            and not same_route(route_id, selector.route_id)
        ):
            return False
        if selector.names_trip:
            return matches_trip(selector)
        if selector.route_id and is_ambiguous_route(selector):
            return False
        candidates = routes or {None}
        if selector.route_id and not route_id:
            candidates = {r for r in routes if same_route(r, selector.route_id)}
            # Without a configured route, any route at an affected stop counts. A
            # station's other platforms may have routes that do not come here.
            if not candidates and selector.stop_id == stop_id:
                candidates = {selector.route_id}
        if selector.agency_id and not selector.names_place:
            # A provider's own name for a route here says nothing about its agency.
            candidates = [r for r in candidates if route_agencies.lookup(r)] or candidates
        # One route has to satisfy the whole selector.
        return any(fits_route(selector, route) for route in candidates)

    return [alert for alert in active if any(map(matches, alert.selectors))]


def alert_attributes(alert: ServiceAlert, now: dt.datetime, language: str) -> dict:
    """Serialize an active alert, with texts in ``language`` when available."""
    end = alert.active_until(now)
    until = None
    if end:
        try:
            until = (
                dt.datetime.fromtimestamp(end, dt.timezone.utc)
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
        route_id = entity.route_id or trip.route_id
        mode = entity.route_type if entity.HasField("route_type") else None
        selector = AlertSelector(
            route_id=route_id,
            stop_id=entity.stop_id,
            direction_id=direction,
            route_type=mode,
            agency_id=entity.agency_id,
            trip_id=trip.trip_id,
            trip_start_date=trip.start_date,
            trip_start_time=_padded(trip.start_time),
        )
        # A direction means nothing without a route or stop.
        if selector.names_place or (
            direction is None and (entity.agency_id or mode is not None)
        ):
            yield selector


def _padded(time: str) -> str:
    """Return a GTFS time as HH:MM:SS, as H:MM:SS is valid too."""
    return time and time.zfill(8)


def _index(values) -> IdIndex:
    return values if hasattr(values, "lookup") else IdIndex(values or {})


def _place_removed(removed, stop_id, configured, serves_route, stop_trips) -> int:
    """Return where a removed trip on a sensor's route, if known, belongs.

    ``serves_route`` says whether its route comes to this stop in its direction,
    or None when that is not known.
    """
    if stop_id in removed.stop_ids:
        return _HERE if removed.route_id or not configured else _UNKNOWN
    if not removed.cancelled:
        return _ELSEWHERE
    # The schedule outweighs the trip's own list of stops, if either is known. It
    # cannot tell about a run that does not name its trip.
    if removed.stop_ids or (stop_trips and removed.trip_id):
        return _HERE if stop_trips.lookup(removed.trip_id) else _UNSCHEDULED
    # Only the route is left to tell whether the trip would have come here.
    if serves_route is None:
        return _UNKNOWN
    return _HERE if serves_route else _UNSCHEDULED


def _is_trip(
    selector: AlertSelector,
    reports,
    routes: set[str] | None,
    same_route,
    same_trip,
    feed_runs,
) -> bool:
    """Compare a selector with everything the providers reported about one trip.

    ``routes`` are the IDs that its route is known by, or None not to compare them.
    ``feed_runs`` returns the runs in the trip updates feed, as not every provider of
    departures names the run.
    """
    if selector.trip_id and not any(
        same_trip(selector.trip_id, report.trip_id) for report in reports
    ):
        return False
    # The same trip ID implies the route, which providers may name differently. One
    # that only matches without its prefix could be another agency's trip.
    if (
        routes is not None
        and selector.route_id
        and not (
            selector.trip_id
            and any(selector.trip_id == report.trip_id for report in reports)
        )
    ):
        if (routes or not selector.trip_id) and not any(
            same_route(selector.route_id, route) for route in routes
        ):
            return False
    known = [
        {getattr(report, field) for report in reports} - {None, ""}
        for field in ("trip_start_date", "trip_start_time")
    ]
    known[1] = set(map(_padded, known[1]))
    known[0] = known[0] or {
        getattr(report, "_service_date", None) for report in reports
    } - {None}
    # What no provider says about the run has to come from one run in the feed.
    runs = [
        run[:2]
        for report in reports
        for run in feed_runs(report.trip_id)
        if all(not (values and has) or has in values for values, has in zip(known, run))
    ]
    wanted = (selector.trip_start_date, selector.trip_start_time)

    def is_run(run) -> bool:
        for value, values, has in zip(wanted, known, run):
            values = values or {has} - {""}
            # A trip ID is enough when nothing names the run; without a trip ID
            # the run is all there is, so it has to be known and equal.
            if value and value not in values and (values or not selector.trip_id):
                return False
        return True

    return any(map(is_run, runs or [("", "")]))


def _covers_mode(wanted: int | None, known: int | None) -> bool | None:
    """Return whether a route type includes a route's own, or None if unclear."""
    if wanted is None or known is None:
        return None
    if wanted == known:
        return True
    both_extended = min(wanted, known) >= 100
    if both_extended and wanted // 100 == known // 100:
        # 700 is any bus service; 702 and 704 are different kinds of it.
        if wanted % 100 == 0:
            return True
        return None if known % 100 == 0 else False
    if {wanted, known} == {400, 12}:
        # Monorail is one of the urban railways, but not the only kind.
        return True if wanted == 400 else None
    wanted_mode, known_mode = _basic_mode(wanted), _basic_mode(known)
    if None in (wanted_mode, known_mode):
        return None
    if wanted_mode != known_mode:
        return False
    # Families overlap (401 and 500 are both metro), and a basic type does not
    # say which kind of service a route is: a bus need not be a coach (200), nor a
    # train a suburban one (300).
    if both_extended or wanted in (200, 300) or (
        wanted >= 100 and wanted % 100 and wanted != 405
    ):
        return None
    return True


def _basic_mode(route_type: int | None) -> int | None:
    """Reduce an extended GTFS route type to its basic one, or None if unknown."""
    if route_type is None or 0 <= route_type <= 12:
        return route_type
    if route_type == 405:
        return 12  # Monorail is listed among the urban railways.
    families = {
        1: 2, 2: 3, 3: 2, 4: 1, 5: 1, 6: 1, 7: 3, 8: 11, 9: 0, 10: 4, 12: 4, 13: 6, 14: 7
    }
    # Air, taxi and other services have no basic type.
    known = route_type if 100 <= route_type < 1800 else None
    return families.get(route_type // 100, known)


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
