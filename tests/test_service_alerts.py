"""Service alerts: decoding, matching, attributes and failure isolation."""

import datetime as dt
import sys
import types
import unittest
from unittest.mock import Mock, PropertyMock, patch

from google.transit import gtfs_realtime_pb2 as pb
import test_health as health_fixture
import test_sensor as fixture

SENSOR = fixture.sensor_module
ALERTS = sys.modules["custom_components.gtfs_rt.alerts"]
REALTIME = sys.modules["custom_components.gtfs_rt.realtime"]
NOW = dt.datetime(2026, 4, 3, 12, tzinfo=dt.timezone(dt.timedelta(hours=-7)))
ALERT_URL = "https://example.org/alerts?key=private"


def message():
    feed = pb.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    return feed


def add_alert(feed, header="Detour", *, period=None, **selector):
    alert = feed.entity.add(id=str(len(feed.entity))).alert
    if header:
        alert.header_text.translation.add(text=header, language="en")
    if period:
        alert.active_period.add(start=period[0], end=period[1])
    if selector:
        add_selector(alert, **selector)
    return alert


def add_selector(alert, trip=None, **fields):
    entity = alert.informed_entity.add(**fields)
    for key, value in (trip or {}).items():
        setattr(entity.trip, key, value)


def departure(route="R", trip="t", **fields):
    return SENSOR.StopDetails(
        NOW + dt.timedelta(minutes=5), None, None, None, route_id=route, trip_id=trip, **fields
    )


class AlertMatchingTests(unittest.TestCase):
    def headers(self, feed, departures=(), *, stop="S", route="", **context):
        return [
            alert.header[0][1]
            for alert in ALERTS.matching_alerts(
                ALERTS.build_alerts(feed),
                stop_id=stop,
                route_id=route,
                departures=departures,
                now=NOW,
                **context,
            )
        ]

    def assert_match(self, expected, selector, departures=(), **kwargs):
        feed = message()
        add_alert(feed, **selector)
        with self.subTest(selector=selector, **kwargs):
            self.assertEqual(bool(self.headers(feed, departures, **kwargs)), expected)

    def test_every_field_of_one_selector_has_to_match(self):
        both = {"stop_id": "S", "route_id": "R"}
        self.assert_match(True, both, route="R")
        self.assert_match(False, both, route="Q")
        self.assert_match(False, both, route="R", stop="other")
        self.assert_match(True, {"route_id": "R"}, route="R")
        self.assert_match(True, {"stop_id": "S"}, route="Q")
        # Two selectors are alternatives; their fields must not be combined.
        feed = message()
        alert = add_alert(feed, stop_id="S", route_id="Q")
        add_selector(alert, stop_id="other", route_id="R")
        self.assertEqual(self.headers(feed, route="R"), [])
        add_selector(alert, route_id="R")
        self.assertEqual(self.headers(feed, route="R"), ["Detour"])

    def test_configured_route_accepts_agency_prefix_but_not_another_agency(self):
        self.assert_match(True, {"route_id": "1_100"}, route="100")
        self.assert_match(False, {"route_id": "2_100"}, route="1_100")

    def test_stop_wide_sensor(self):
        self.assert_match(True, {"stop_id": "S", "route_id": "R"})
        self.assert_match(True, {"route_id": "R"}, [departure()])
        self.assert_match(False, {"route_id": "Q"}, [departure()])
        # The schedule still knows a suspended route that has no departures.
        self.assert_match(True, {"route_id": "R"}, route_directions={"R": None})

    def test_station_alert_reaches_its_platform(self):
        self.assert_match(True, {"stop_id": "station"}, station_id="station")
        self.assert_match(False, {"stop_id": "station"})
        other_platform = {"stop_id": "station", "route_id": "R"}
        for routes, expected in (({"Q": None}, False), ({"R": None}, True)):
            self.assert_match(
                expected, other_platform, station_id="station", route_directions=routes
            )

    def test_direction_hides_only_what_the_schedule_proves(self):
        selector = {"route_id": "R", "direction_id": 0}
        self.assert_match(True, selector, route="R")
        for directions, expected in (({0}, True), ({1}, False), ({0, 1}, True), (None, True)):
            self.assert_match(
                expected, selector, route="R", route_directions={"R": directions}
            )
        in_trip = {"trip": {"route_id": "R", "direction_id": 0}}
        self.assert_match(False, in_trip, route="R", route_directions={"R": {1}})
        # Only the named route's direction counts at a shared stop.
        self.assert_match(
            False, {"stop_id": "S", **selector}, route_directions={"R": {1}, "Q": {0}}
        )

    def test_trip_selectors(self):
        self.assert_match(True, {"trip": {"trip_id": "t"}}, [departure()])
        self.assert_match(False, {"trip": {"trip_id": "x"}}, [departure()])
        self.assert_match(False, {"trip": {"trip_id": "t"}})
        run = {"trip": {"trip_id": "t", "start_time": "08:00:00"}}
        self.assert_match(True, run, [departure()])
        self.assert_match(True, run, [departure(trip_start_time="08:00:00")])
        self.assert_match(False, run, [departure(trip_start_time="08:10:00")])
        # Without a trip ID an unknown run is no evidence.
        dated = {"trip": {"route_id": "R", "start_date": "20260403"}}
        self.assert_match(False, dated, [departure()], route="R")
        self.assert_match(
            True, dated, [departure(trip_start_date="20260403")], route="R"
        )

    def test_route_and_run_have_to_belong_to_the_same_trip(self):
        run = {"trip": {"route_id": "R", "start_time": "08:00:00"}}
        other = departure("Q", trip_start_time="08:00:00")
        self.assert_match(False, run, [other], route_directions={"R": None})
        self.assert_match(False, run, [other, departure()])
        self.assert_match(True, run, [departure(trip_start_time="08:00:00")])

    def test_provider_route_name_does_not_hide_a_matching_trip(self):
        mapped = departure("provider:7", trip_start_date="20260403")
        trip = {"route_id": "R", "trip_id": "t"}
        self.assert_match(True, {"trip": trip}, [mapped], route="R")
        run = {"route_id": "R", "start_date": "20260403"}
        self.assert_match(True, {"trip": run}, [mapped], route="R")

    def test_unprefixed_trip_id_has_to_be_unambiguous(self):
        alert = {"trip": {"trip_id": "t"}}
        self.assert_match(True, alert, [departure(trip="1_t")])
        self.assert_match(False, alert, [departure(trip="1_t"), departure(trip="2_t")])
        self.assert_match(True, alert, [departure(trip="1_t"), departure(trip="t")])

    def test_direction_of_a_run_is_that_of_its_trip(self):
        run = {"trip": {"route_id": "R", "direction_id": 0, "start_time": "08:00:00"}}
        both = {"route": "R", "route_directions": {"R": {0, 1}}}
        for direction, expected in ((0, True), (1, False), (None, True)):
            trip = departure(trip_start_time="08:00:00", _direction_id=direction)
            self.assert_match(expected, run, [trip], **both)
        trip = departure(trip_start_time="08:00:00")
        self.assert_match(False, run, [trip], trip_directions={"t": 1}, **both)
        self.assert_match(True, run, [trip], trip_directions={"t": 0}, **both)

    def test_cancelled_run_without_a_trip_id_keeps_its_route(self):
        feed = message()
        trip = feed.entity.add(id="x").trip_update.trip
        trip.route_id, trip.start_time = "Q", "08:00:00"
        trip.schedule_relationship = trip.CANCELED
        context = {
            "removed_trips": ALERTS.build_removed_trips(feed),
            "route_directions": {"Q": None},
        }
        for route, expected in (("R", False), ("Q", True)):
            run = {"trip": {"route_id": route, "start_time": "08:00:00"}}
            self.assert_match(expected, run, **context)

    def test_schedule_does_not_hide_a_cancelled_run_without_a_trip_id(self):
        run = {"route_id": "R", "start_date": "20260403", "start_time": "08:00:00"}
        feed = message()
        trip = feed.entity.add(id="x").trip_update.trip
        trip.schedule_relationship = trip.CANCELED
        for field, value in run.items():
            setattr(trip, field, value)
        context = {
            "removed_trips": ALERTS.build_removed_trips(feed),
            "stop_trips": {"z": "R"},
            "route_directions": {"R": None},
        }
        self.assert_match(True, {"trip": run}, route="R", **context)
        self.assert_match(True, {"trip": run}, **context)
        self.assert_match(False, {"trip": run}, route="Q", **context)

    def test_schedule_identifies_a_route_that_a_provider_renames(self):
        context = {
            "stop_trips": {"t": "rail"},
            "route_directions": {"rail": None},
            "route_types": {"rail": 2},
            "route_agencies": {"rail": "B", "bus": "A"},
        }
        renamed = [departure("provider:rail")]
        for extra in ({}, {"trip": {"trip_id": "t"}}):
            for selector, expected in (
                ({"agency_id": "A"}, False),
                ({"agency_id": "B"}, True),
                ({"route_type": 3}, False),
                ({"route_type": 2}, True),
            ):
                self.assert_match(
                    expected, {"stop_id": "S", **selector, **extra}, renamed, **context
                )
        # The alert may use the schedule's route and the provider its own.
        prefixed = [departure("provider:rail", "1_t")]
        for route, expected in (("rail", True), ("Q", False)):
            alert = {"trip": {"trip_id": "t", "route_id": route}}
            self.assert_match(expected, alert, prefixed, **context)

    def test_routes_that_the_schedule_tells_apart_are_not_aliases(self):
        here = ALERTS.IdIndex({"2_R": None}, others=frozenset({"R", "2_R"}))
        bus = [departure("2_R")]
        for wanted, expected in (("R", False), ("2_R", True)):
            alert = {"route_id": wanted}
            self.assert_match(expected, alert, bus, route_directions=here)
            self.assert_match(expected, alert, route_directions=here)
            trip = {"trip": {"route_id": wanted, "start_date": "20260403"}}
            run = [departure("2_R", trip_start_date="20260403")]
            self.assert_match(expected, trip, run, route_directions=here)
        both = ALERTS.IdIndex({"R": None}, others=frozenset({"R", "2_R"}))
        self.assert_match(False, {"route_id": "2_R"}, route="R", route_directions=both)
        self.assert_match(True, {"route_id": "1_R"}, route="R", route_directions=both)

    def test_ambiguous_id_does_not_match_at_each_stop_it_could_mean(self):
        known = frozenset({"1_7", "2_7"})
        cancelled = self.removed(route="", trip="7")
        for here in known:
            trips = ALERTS.IdIndex({here: "R"}, known)
            self.assertIsNone(trips.lookup("7"))
            alert = {"trip": {"trip_id": "7"}}
            for context in (
                {"removed_trips": cancelled},
                {"departures": [departure("R", here)]},
            ):
                self.assert_match(False, alert, stop_trips=trips, **context)
            self.assert_match(
                True, {**alert, "stop_id": "S"}, [departure("R", here)], stop_trips=trips
            )
            routes = ALERTS.IdIndex({here: None}, known)
            self.assert_match(False, {"route_id": "7"}, route_directions=routes)
            agencies = {here: "A", next(iter(known - {here})): "B"}
            for settled in ({"stop_id": "S"}, {"agency_id": "A"}):
                self.assert_match(
                    True,
                    {"route_id": "7", **settled},
                    route_directions=routes,
                    route_agencies=agencies,
                )

    def test_agency_settles_a_trip_only_if_it_runs_one_of_them(self):
        for agency, expected in (("A", False), ("B", True)):
            trips = ALERTS.IdIndex({"1_t": "r"}, {"1_t": "r", "2_t": "q"})
            self.assert_match(
                expected,
                {"agency_id": "A", "trip": {"trip_id": "t"}},
                [departure("r", "1_t")],
                stop_trips=trips,
                route_agencies={"r": "A", "q": agency},
            )

    def test_station_does_not_settle_an_id_for_each_platform(self):
        for elsewhere, expected in (({"2_t": "2_R"}, False), ({}, True)):
            here = {"1_t": "1_R"}
            context = {
                "station_id": "station",
                "stop_trips": ALERTS.IdIndex(here, {**here, "2_t": "2_R"}),
                "station_trips": {**here, **elsewhere},
                "route_directions": ALERTS.IdIndex({"1_R": None}, {"1_R", "2_R"}),
            }
            for route in ("1_R", ""):
                for alert in ({"route_id": "R"}, {"trip": {"trip_id": "t"}}):
                    for stop, match in (("station", expected), ("S", True)):
                        self.assert_match(
                            match,
                            {**alert, "stop_id": stop},
                            [departure("1_R", "1_t")],
                            route=route,
                            **context,
                        )

    def test_agency_alert_needs_a_route_known_to_be_that_agencys(self):
        renamed = [departure("provider:x", "unmapped")]
        for agencies, expected in (({"r": "B"}, False), ({}, True)):
            self.assert_match(
                expected,
                {"agency_id": "A"},
                renamed,
                route_directions={"r": None},
                route_agencies=agencies,
            )

    def test_mode_alert_reaches_a_route_without_an_agency(self):
        for route_type, expected in ((3, True), (2, True), (0, False)):
            self.assert_match(
                expected,
                {"route_type": route_type},
                [],
                route_directions={"bus": None, "rail": None},
                route_agencies={"rail": "B"},
                route_types={"bus": 3, "rail": 2},
            )

    def test_station_alert_keeps_a_trip_to_its_own_platform(self):
        alert = {"stop_id": "station", "trip": {"trip_id": "x"}}
        for station_trips, expected in (
            ({"x": "R", "z": "R"}, False),
            # Another provider's prefix does not make it a different trip.
            ({"1_x": "R", "z": "R"}, False),
            ({"z": "R"}, True),
        ):
            for route in ("R", ""):
                self.assert_match(
                    expected,
                    alert,
                    route=route,
                    station_id="station",
                    removed_trips=self.removed(),
                    stop_trips={"z": "R"},
                    station_trips=station_trips,
                    route_directions={"R": None},
                )

    def test_ambiguous_route_does_not_settle_an_ambiguous_trip(self):
        known = frozenset({"1_R", "2_R"})
        context = {
            "stop_trips": ALERTS.IdIndex(
                {"1_t": "1_R", "2_t": "2_R"}, frozenset({"1_t", "2_t"})
            ),
            "route_agencies": {"1_R": "A", "2_R": "B"},
        }
        trip = {"trip": {"trip_id": "t", "route_id": "R"}}
        for number, agency in (("1", "A"), ("2", "B")):
            route = number + "_R"
            here = {
                "route": route,
                "departures": [departure(route, number + "_t")],
                "route_directions": ALERTS.IdIndex({route: None}, known),
                **context,
            }
            for alert in (trip, {"route_id": "R"}):
                self.assert_match(False, alert, **here)
                self.assert_match(False, {**alert, "stop_id": "S"}, **here)
                for other in ("A", "B"):
                    self.assert_match(
                        other == agency, {**alert, "agency_id": other}, **here
                    )
            exact = {"trip": {"trip_id": number + "_t"}}
            self.assert_match(True, exact, **here)

    def test_station_alert_stays_off_the_platform_of_the_other_direction(self):
        feed = message()
        update = feed.entity.add(id="x").trip_update
        update.trip.trip_id, update.trip.route_id = "x", "R"
        update.trip.schedule_relationship = pb.TripDescriptor.CANCELED
        update.stop_time_update.add(stop_id="T")
        alert = {"stop_id": "station", "trip": {"trip_id": "x"}}
        for here, expected in (({0}, False), ({1}, True), (None, True)):
            for route in ("R", ""):
                self.assert_match(
                    expected,
                    alert,
                    route=route,
                    station_id="station",
                    removed_trips=ALERTS.build_removed_trips(feed),
                    route_directions={"R": here},
                    stop_trips={"z": "R"},
                    trip_directions={"x": 1},
                )

    def test_prefixed_configured_route_accepts_the_same_route_without_a_prefix(self):
        two = ALERTS.IdIndex({"1_7": None}, frozenset({"1_7", "2_7"}))
        one = ALERTS.IdIndex({"1_7": None}, frozenset({"1_7"}))
        both = ALERTS.IdIndex({"1_7": None}, frozenset({"1_7", "7"}))
        for schedule, expected in ((None, True), (one, True), (two, False), (both, False)):
            context = {"route": "1_7", "route_directions": schedule}
            self.assert_match(expected, {"route_id": "7"}, **context)
            self.assert_match(True, {"route_id": "1_7"}, **context)
            self.assert_match(False, {"route_id": "2_7"}, **context)
            self.assert_match(
                expected,
                {"trip": {"trip_id": "x"}},
                removed_trips=self.removed(route="7"),
                **context,
            )
        self.assert_match(
            True, {"route_id": "7", "stop_id": "S"}, route="1_7", route_directions=two
        )
        self.assert_match(
            False,
            {"route_id": "7", "stop_id": "S"},
            route="1_7",
            route_directions=two,
            stop_trips={"a": "1_7", "b": "2_7"},
        )

    def test_exact_trip_on_another_scheduled_route_does_not_match(self):
        context = {
            "stop_trips": {"t": "Q"},
            "route_directions": ALERTS.IdIndex({"Q": None}, frozenset({"Q", "R"})),
        }
        for route, expected in (("R", False), ("Q", True), ("provider:Q", True)):
            alert = {"trip": {"trip_id": "t", "route_id": route}}
            self.assert_match(expected, alert, [departure("Q")], **context)

    def test_run_without_a_trip_id_keeps_to_its_direction(self):
        run = {"route_id": "R", "start_date": "20260403", "start_time": "08:00:00"}
        feed = message()
        trip = feed.entity.add(id="x").trip_update.trip
        trip.schedule_relationship, trip.direction_id = trip.CANCELED, 1
        for field, value in run.items():
            setattr(trip, field, value)
        removed = ALERTS.build_removed_trips(feed)
        for here, expected in (({0}, False), ({1}, True), (None, True)):
            for route in ("R", ""):
                for place in ({}, {"stop_id": "station"}):
                    self.assert_match(
                        expected,
                        {"trip": run, **place},
                        route=route,
                        station_id="station",
                        removed_trips=removed,
                        route_directions={"R": here},
                    )

    def test_agency_that_the_schedule_calls_something_else(self):
        context = {
            "route": "R",
            "route_agencies": {"R": "MTA NYCT"},
            "route_directions": {"R": None},
            "stop_trips": {"t": "R"},
        }
        for selector, expected in (
            ({"route_id": "R"}, True),
            ({"route_id": "R", "stop_id": "S"}, True),
            ({"stop_id": "S"}, True),
            ({"trip": {"trip_id": "t"}}, True),
            # These could belong to an agency that is not in the schedule.
            ({"route_id": "2_R"}, False),
            ({}, False),
        ):
            alert = {**selector, "agency_id": "MTASBWY"}
            self.assert_match(expected, alert, [departure()], **context)
        # Departures may use an ID that only stands for the schedule's.
        alert = {"route_id": "1_R", "agency_id": "MTASBWY"}
        for route in ("R", ""):
            live = {**context, "route": route}
            self.assert_match(True, alert, [departure("1_R")], **live)
            self.assert_match(False, alert, [departure("R")], **live)
        context["route_agencies"] = {"R": "MTA NYCT", "Q": "MTASBWY"}
        alert = {"route_id": "R", "agency_id": "MTASBWY"}
        self.assert_match(False, alert, [departure()], **context)

    def test_agency_does_not_hide_an_upcoming_trip_that_is_not_in_the_schedule(self):
        context = {"route": "R", "route_agencies": {"R": "MTA NYCT"}, "stop_trips": {"t": "R"}}
        for trip, expected in (("extra", True), ("1_extra", False)):
            alert = {"agency_id": "MTASBWY", "trip": {"trip_id": "extra"}}
            self.assert_match(expected, alert, [departure(trip=trip)], **context)

    def test_start_time_may_leave_out_a_leading_zero(self):
        for one, other in (("8:05:00", "08:05:00"), ("08:05:00", "8:05:00")):
            alert = {"trip": {"trip_id": "t", "start_time": one}}
            here = [departure(trip_start_time=other)]
            self.assert_match(True, alert, here, route="R")
            runs = self.feed_with({"trip_id": "t", "start_time": other})
            self.assert_match(True, alert, [departure()], route="R", removed_trips=runs)
            alert["trip"]["start_time"] = "8:15:00"
            self.assert_match(False, alert, here, route="R")

    def test_alerts_for_other_stops_do_not_look_through_the_feed(self):
        class Unread(list):
            def __iter__(self):
                raise AssertionError("not needed")

        self.assert_match(False, {"stop_id": "other"}, removed_trips=Unread([1]))

    def feed_with(self, *trips):
        feed = message()
        for trip in trips:
            row = feed.entity.add(id=str(len(feed.entity))).trip_update.trip
            for key, value in trip.items():
                setattr(row, key, value)
        return ALERTS.build_removed_trips(feed)

    def test_date_and_time_have_to_belong_to_one_run_of_the_feed(self):
        runs = self.feed_with(
            {"trip_id": "t", "start_date": "20260403", "start_time": "08:00:00"},
            {"trip_id": "t", "start_date": "20260404", "start_time": "09:00:00"},
        )
        for date, time, expected in (
            ("20260403", "08:00:00", True),
            ("20260403", "09:00:00", False),
            ("20260404", "", True),
            ("20260405", "", False),
        ):
            run = {"trip_id": "t", "start_date": date, "start_time": time}
            self.assert_match(
                expected, {"trip": run}, [departure()], route="R", removed_trips=runs
            )
        # What a provider does say narrows it down to one of them.
        dated = [departure(trip_start_date="20260403")]
        for time, expected in (("08:00:00", True), ("09:00:00", False)):
            run = {"trip_id": "t", "start_time": time}
            self.assert_match(expected, {"trip": run}, dated, route="R", removed_trips=runs)

    def test_service_date_of_a_stop_arrival_names_its_run(self):
        runs = self.feed_with(
            {"trip_id": "t", "start_date": "20260403"},
            {"trip_id": "t", "start_date": "20260404"},
        )
        midnight = int(NOW.replace(hour=0).timestamp() * 1000)
        for service_date, dates in (
            (midnight, ["20260403"]),
            (None, ["20260403", "20260404"]),
            ("unknown", ["20260403", "20260404"]),
        ):
            arrival = REALTIME.build_onebusaway_stop_details(
                {
                    "tripId": "1_t",
                    "routeId": "1_R",
                    "serviceDate": service_date,
                    "predictedDepartureTime": int(NOW.timestamp() * 1000) + 300000,
                }
            )
            self.assertIsNone(arrival.trip_start_date)
            for date in ("20260403", "20260404"):
                self.assert_match(
                    date in dates,
                    {"trip": {"trip_id": "t", "start_date": date}},
                    [arrival],
                    route="R",
                    removed_trips=runs,
                )

    def test_service_date_is_that_of_the_agencys_time_zone(self):
        for offset in (-10, -7, 0, 9, 13):
            zone = dt.timezone(dt.timedelta(hours=offset))
            midnight = dt.datetime(2026, 4, 3, tzinfo=zone).timestamp()
            arrival = REALTIME.build_onebusaway_stop_details(
                {
                    "tripId": "t",
                    "serviceDate": int(midnight * 1000),
                    "predictedDepartureTime": int(midnight * 1000) + 3600000,
                }
            )
            with self.subTest(offset=offset):
                self.assertEqual(arrival._service_date, "20260403")

    def test_run_of_a_similar_trip_that_the_schedule_tells_apart(self):
        runs = self.feed_with({"trip_id": "7", "start_time": "08:00:00", "direction_id": 1})
        alert = {"trip": {"trip_id": "1_7", "start_time": "08:10:00", "direction_id": 0}}
        for trips, expected in (({"1_7": "R", "7": "R"}, True), ({}, False)):
            self.assert_match(
                expected,
                alert,
                [departure(trip="1_7")],
                route="R",
                stop_trips=trips,
                removed_trips=runs,
            )

    def test_trip_on_another_route_of_the_feed(self):
        feed = self.feed_with({"trip_id": "q", "route_id": "Q"}, {"trip_id": "r", "route_id": "R"})
        for route, expected in (("Q", False), ("R", True), ("renamed", True)):
            alert = {"trip": {"trip_id": "t", "route_id": route}}
            self.assert_match(expected, alert, [departure()], removed_trips=feed)

    def test_feed_supplies_the_direction_of_a_trip(self):
        run = {"trip_id": "t", "route_id": "R"}
        away, unknown = {**run, "direction_id": 1}, run
        for trips, expected in (((away,), False), ((away, unknown), False), ((unknown,), True), ((), True)):
            self.assert_match(
                expected,
                {"trip": {"trip_id": "t", "direction_id": 0}},
                [departure()],
                route="R",
                removed_trips=self.feed_with(*trips),
            )

    def test_similar_ids_in_the_feed_are_ambiguous_without_a_schedule(self):
        first = {"trip_id": "1_t", "route_id": "1_R"}
        second = {"trip_id": "2_t", "route_id": "2_R"}
        here = [departure("1_R", "1_t")]
        for trips, expected in (((first,), True), ((first, second), False)):
            feed = self.feed_with(*trips)
            for selector in ({"route_id": "R"}, {"trip": {"trip_id": "t"}}):
                for route in ("1_R", ""):
                    self.assert_match(
                        expected, selector, here, route=route, removed_trips=feed
                    )
            # The stop, the route or a whole ID settles it.
            for selector in (
                {"route_id": "R", "stop_id": "S"},
                {"route_id": "1_R"},
                {"trip": {"trip_id": "t", "route_id": "1_R"}},
                {"trip": {"trip_id": "1_t"}},
            ):
                self.assert_match(True, selector, here, route="1_R", removed_trips=feed)
        self.assert_match(True, {"route_id": "R"}, here, route="R", removed_trips=feed)
        # So does the date, if only one of them runs then.
        feed = self.feed_with(
            {**first, "start_date": "20260403"}, {**second, "start_date": "20260404"}
        )
        for date, expected in (("20260403", True), ("20260404", False), ("", False)):
            alert = {"trip": {"trip_id": "t", "start_date": date}}
            self.assert_match(expected, alert, here, route="1_R", removed_trips=feed)

    def test_update_without_a_route_does_not_hide_an_alert_for_another_trip(self):
        updates = message()
        trip = updates.entity.add(id="t").trip_update.trip
        trip.trip_id, trip.route_id = "t", "R"
        updates.entity.add(id="x").trip_update.trip.trip_id = "x"
        removed = ALERTS.build_removed_trips(updates)
        for trip_id, expected in (("t", True), ("x", False)):
            selector = {"trip": {"trip_id": trip_id}}
            self.assert_match(expected, selector, [departure()], removed_trips=removed)

    def test_feed_gives_the_route_id_of_a_departure_with_a_public_route_name(self):
        updates = message()
        for trip_id, route in (("t", "R"), ("x", "Q"), ("y", "7")):
            trip = updates.entity.add(id=trip_id).trip_update.trip
            trip.trip_id, trip.route_id = trip_id, route
        removed = ALERTS.build_removed_trips(updates)
        for trip_id in ("t", "1_t"):
            departures = [departure("7", trip_id)]
            for route, expected in (("R", True), ("7", False), ("Q", False)):
                self.assert_match(
                    expected, {"route_id": route}, departures, removed_trips=removed
                )
            self.assert_match(
                True, {"trip": {"trip_id": "t", "route_id": "R"}}, departures,
                removed_trips=removed,
            )
        # A schedule that has the trip outweighs this.
        self.assert_match(
            False, {"route_id": "R"}, [departure("7")], removed_trips=removed,
            stop_trips={"t": "S7"}, route_directions={"S7": None},
        )

    def test_public_route_name_does_not_prove_that_a_trip_is_on_another_route(self):
        updates = message()
        updates.entity.add(id="t").trip_update.trip.trip_id = "t"
        trip = updates.entity.add(id="x").trip_update.trip
        trip.trip_id, trip.route_id = "x", "7"
        other = updates.entity.add(id="y").trip_update.trip
        other.trip_id, other.route_id = "y", "R"
        removed = ALERTS.build_removed_trips(updates)
        # Transit's departures without a live prediction count as scheduled.
        for source in (
            REALTIME.TRACKING_SOURCE_TRANSIT_APP, REALTIME.TRACKING_SOURCE_SCHEDULE
        ):
            self.assert_match(
                True,
                {"trip": {"trip_id": "t", "route_id": "R"}},
                [departure("7", tracking_source=source)],
                removed_trips=removed,
            )

    def test_mass_cancellation_costs_little_unless_an_alert_names_the_trips(self):
        updates = message()
        for index in range(50):
            trip = updates.entity.add(id=str(index)).trip_update.trip
            trip.trip_id, trip.route_id = str(index), f"R{index}"
            trip.schedule_relationship = trip.CANCELED
        removed = ALERTS.build_removed_trips(updates)
        context = {
            "removed_trips": removed, "route_directions": {f"R{i}": None for i in range(50)}
        }
        for selector, placed in (
            ({"agency_id": "A"}, 0),
            ({"trip": {"trip_id": "7"}}, 1),
            ({"trip": {"route_id": "R7", "start_date": "20260403"}}, 50),
        ):
            with patch.object(ALERTS, "_place_removed", wraps=ALERTS._place_removed) as place:
                self.assert_match(placed < 50, selector, **context)
            self.assertEqual(place.call_count, placed)

    def test_departure_from_the_other_directions_platform(self):
        # New York's subway does this during planned work.
        alert = {"stop_id": "P", "route_id": "R", "direction_id": 0}
        context = {"station_id": "P", "route_directions": {"R": {1}, "Q": {1}}}
        for direction, name, expected in ((0, "R", True), (1, "R", False), (0, "Q", False)):
            feed = self.feed_with({"trip_id": "t", "route_id": name, "direction_id": direction})
            for route in {"", name}:
                self.assert_match(
                    expected, alert, [departure(name)], route=route,
                    removed_trips=feed, **context,
                )
        self.assert_match(False, alert, **context)

    def test_undated_original_of_a_duplicate_is_not_a_run(self):
        updates = message()
        trip = updates.entity.add(id="t").trip_update.trip
        trip.trip_id, trip.start_date = "t", "20260403"
        duplicate = updates.entity.add(id="extra").trip_update
        duplicate.trip.trip_id = "t"
        duplicate.trip.schedule_relationship = duplicate.trip.DUPLICATED
        duplicate.trip_properties.trip_id = "extra_t"
        duplicate.trip_properties.start_date = "20260403"
        removed = ALERTS.build_removed_trips(updates)
        for date, expected in (("20260402", False), ("20260403", True)):
            selector = {"trip": {"trip_id": "t", "start_date": date}}
            self.assert_match(expected, selector, [departure()], removed_trips=removed)

    def test_vehicle_that_names_no_run_does_not_supply_a_cancelled_route(self):
        updates = message()
        for time in ("08:00:00", "08:10:00"):
            trip = updates.entity.add(id=time).trip_update.trip
            trip.trip_id, trip.start_time = "f", time
        trip.schedule_relationship = trip.CANCELED
        positions = message()
        vehicle = positions.entity.add(id="v").vehicle
        vehicle.trip.trip_id, vehicle.trip.route_id = "f", "R"
        for times, expected in ((2, ""), (1, "R")):
            feed = message()
            feed.entity.extend(updates.entity[-times:])
            vehicles = SENSOR.PublicTransportData._bind_vehicles(
                feed, SENSOR.VehicleIndex(positions)
            )
            removed, = ALERTS.build_removed_trips(feed, vehicles)
            self.assertEqual(removed.route_id, expected)

    def test_direction_in_the_feed_tells_similar_trips_apart(self):
        updates = message()
        for trip_id, direction in (("1_t", 0), ("2_t", 1)):
            trip = updates.entity.add(id=trip_id).trip_update.trip
            trip.trip_id, trip.direction_id = trip_id, direction
        removed = ALERTS.build_removed_trips(updates)
        departures = [departure(trip="1_t")]
        for selector, expected in (
            ({"trip_id": "t", "direction_id": 0}, True),
            ({"trip_id": "t", "direction_id": 1}, False),
            ({"trip_id": "t"}, False),
        ):
            self.assert_match(
                expected, {"trip": selector}, departures, removed_trips=removed
            )

    def test_other_runs_supply_the_route_of_a_cancelled_run(self):
        feed = message()
        for start, route in (("12:00:00", "R"), ("12:10:00", "")):
            trip = feed.entity.add(id=start).trip_update.trip
            trip.trip_id, trip.start_time, trip.route_id = "F", start, route
        trip.schedule_relationship = trip.CANCELED
        feed.entity[1].trip_update.stop_time_update.add(stop_id="S")
        alert = {"trip": {"trip_id": "F", "start_time": "12:10:00"}}
        for route, expected in (("R", True), ("Q", False)):
            removed = ALERTS.build_removed_trips(feed)
            self.assertEqual(removed.route_ids, {"R"})
            self.assert_match(expected, alert, route=route, removed_trips=removed)

    def test_stops_share_one_index_of_the_other_ids(self):
        others = REALTIME.IdIndex({"1_a": "R", "2_a": "Q", "1_b": "R"})
        stops = [REALTIME.IdIndex({"1_a": "R"}, others), REALTIME.IdIndex({}, others)]
        for stop in stops:
            self.assertCountEqual(stop.similar("a"), ["1_a", "2_a"])
            self.assertEqual(stop.similar("b"), ["1_b"])
            self.assertIs(stop.others, others)
            self.assertLessEqual(len(stop._aliases), 1)

    def test_agency_settles_which_of_two_similar_trips_is_meant(self):
        trips = [departure("a", "1_t"), departure("b", "2_t")]
        context = {
            "stop_trips": {"1_t": "a", "2_t": "b"},
            "route_agencies": {"a": "A", "b": "B"},
        }
        alert = {"trip": {"trip_id": "t"}}
        self.assert_match(True, {**alert, "agency_id": "A"}, trips, **context)
        self.assert_match(False, {**alert, "agency_id": "C"}, trips, **context)
        self.assert_match(False, alert, trips, **context)

    def test_prefixed_trip_on_another_route_does_not_match(self):
        alert = {"trip": {"trip_id": "t", "route_id": "R"}}
        self.assert_match(False, alert, [departure("2_Q", "2_t")])
        self.assert_match(True, alert, [departure("2_R", "2_t")])
        self.assert_match(True, alert, [departure("provider:7", "t")])
        self.assert_match(True, alert, [departure(None, "2_t")])

    def test_merged_report_without_a_run_does_not_hide_a_conflict(self):
        known, unknown = departure(trip_start_time="08:10:00"), departure()
        merged = departure(_reports=(known, unknown))
        for start, expected in (("08:00:00", False), ("08:10:00", True)):
            selector = {"trip": {"trip_id": "t", "start_time": start}}
            self.assert_match(expected, selector, [merged])

    def removed(
        self, *skipped, relationship=pb.TripDescriptor.CANCELED, route="R", trip="x"
    ):
        feed = message()
        update = feed.entity.add(id="x").trip_update
        update.trip.trip_id, update.trip.route_id = trip, route
        update.trip.schedule_relationship = relationship
        for stop in skipped:
            update.stop_time_update.add(
                stop_id=stop,
                schedule_relationship=pb.TripUpdate.StopTimeUpdate.SKIPPED,
            )
        if skipped:
            update.stop_time_update.add(stop_id="kept")
        return ALERTS.build_removed_trips(feed)

    def test_alert_for_a_cancelled_trip(self):
        alert = {"trip": {"trip_id": "x"}}
        cancelled = {"removed_trips": self.removed()}
        self.assert_match(True, alert, route="R", **cancelled)
        self.assert_match(False, alert, route="Q", **cancelled)
        self.assert_match(False, {"trip": {"trip_id": "y"}}, route="R", **cancelled)
        # A stop-wide sensor needs a reason to believe the route comes here.
        self.assert_match(False, alert, **cancelled)
        self.assert_match(True, alert, [departure()], **cancelled)
        # The schedule knows which trips serve the stop, and their route.
        for removed in (cancelled, {"removed_trips": self.removed(route="")}):
            self.assert_match(True, alert, route="R", stop_trips={"x": "R"}, **removed)
            self.assert_match(True, alert, stop_trips={"x": "R"}, **removed)
            self.assert_match(False, alert, route="R", stop_trips={"z": "R"}, **removed)
        deleted = self.removed(relationship=pb.TripDescriptor.DELETED)
        self.assertEqual(deleted, [])

    def test_alert_places_a_cancellation_that_names_only_the_trip(self):
        for route in ("", "R"):
            context = {"removed_trips": self.removed(route=route)}
            trip = {"trip": {"trip_id": "x"}}
            self.assert_match(False, trip, **context)
            self.assert_match(True, {**trip, "stop_id": "S"}, **context)
            self.assert_match(False, {**trip, "stop_id": "other"}, **context)
            self.assert_match(True, {**trip, "route_id": "R"}, route="R", **context)
            self.assert_match(False, {**trip, "route_id": "R"}, route="Q", **context)
            # The alert may know about a trip that the schedule does not have yet.
            self.assert_match(
                True, {**trip, "stop_id": "S"}, stop_trips={"z": "R"}, **context
            )
            # Its route alone is not enough against the schedule.
            self.assert_match(
                False, {**trip, "route_id": "R"}, route="R", stop_trips={"z": "R"}, **context
            )

    def test_station_alert_places_a_trip_that_the_schedule_lacks(self):
        alert = {"stop_id": "station", "trip": {"trip_id": "x"}}
        context = {"station_id": "station", "stop_trips": {"z": "R"}}
        for route, configured, serving, expected in (
            ("", "R", "R", True),
            ("R", "R", "R", True),
            ("", "", "R", True),
            ("R", "", "R", True),
            # The trip's route uses another platform of the station.
            ("Q", "", "R", False),
            ("Q", "R", "R", False),
        ):
            self.assert_match(
                expected,
                alert,
                route=configured,
                removed_trips=self.removed(route=route),
                route_directions={serving: None},
                **context,
            )

    def test_cancelled_trip_id_may_be_prefixed(self):
        feed = message()
        trip = feed.entity.add(id="x").trip_update.trip
        trip.trip_id, trip.schedule_relationship = "1_7", trip.CANCELED
        context = {"route": "R", "removed_trips": ALERTS.build_removed_trips(feed)}
        alert = {"trip": {"trip_id": "1_7"}}
        self.assert_match(True, alert, stop_trips={"7": "R", "17": "R"}, **context)
        self.assert_match(False, alert, stop_trips={"2_7": "R"}, **context)

    def test_cancellation_that_lists_only_other_stops(self):
        feed = message()
        update = feed.entity.add(id="x").trip_update
        update.trip.trip_id, update.trip.route_id = "x", "R"
        update.trip.schedule_relationship = pb.TripDescriptor.CANCELED
        update.stop_time_update.add(stop_id="other")
        context = {"route": "R", "removed_trips": ALERTS.build_removed_trips(feed)}
        alert = {"trip": {"trip_id": "x"}}
        self.assert_match(True, alert, stop_trips={"x": "R"}, **context)
        self.assert_match(False, alert, stop_trips={"z": "R"}, **context)
        with_route = {"trip": {"trip_id": "x", "route_id": "R"}}
        for selector in (alert, with_route, {**alert, "route_id": "R"}):
            self.assert_match(False, selector, **context)
            self.assert_match(True, {**selector, "stop_id": "S"}, **context)
            self.assert_match(True, selector, stop="other", **context)

    def test_alert_for_a_trip_that_skips_the_stop(self):
        alert = {"trip": {"trip_id": "x"}}
        skipping = self.removed("S", relationship=pb.TripDescriptor.SCHEDULED)
        self.assert_match(True, alert, route="R", removed_trips=skipping)
        self.assert_match(True, alert, removed_trips=skipping)
        # The trip updates feed may leave out the route that the alert names.
        no_route = self.removed(
            "S", relationship=pb.TripDescriptor.SCHEDULED, route=""
        )
        with_route = {"trip": {"trip_id": "x", "route_id": "R"}}
        self.assert_match(True, with_route, removed_trips=no_route)
        self.assert_match(True, with_route, route="R", removed_trips=no_route)
        self.assert_match(False, alert, route="R", stop="kept", removed_trips=skipping)

    def test_agency_mode_and_empty_selectors(self):
        self.assert_match(True, {"agency_id": "1"})
        self.assert_match(False, {"agency_id": "1", "route_id": "Q"}, route="R")
        self.assert_match(False, {"agency_id": "1", "route_type": 3})
        self.assert_match(False, {"route_type": 3})
        self.assert_match(False, {})
        self.assert_match(False, {"agency_id": "1", "direction_id": 0})

    def test_agency_alert_stays_off_routes_known_to_be_another_agencys(self):
        agencies = {"route_agencies": {"R": "1", "Q": "2"}}
        for selector in ({"agency_id": "1"}, {"agency_id": "1", "stop_id": "S"}):
            self.assert_match(True, selector, route="R", **agencies)
            self.assert_match(False, selector, route="Q", **agencies)
            self.assert_match(True, selector, route="unknown", **agencies)
            self.assert_match(True, selector, **agencies)
            self.assert_match(
                True, selector, [departure("R"), departure("Q")], **agencies
            )

    def test_one_route_has_to_satisfy_the_whole_selector(self):
        selector = {"stop_id": "S", "agency_id": "A", "route_type": 3}
        context = {
            "route_directions": {"rail": {0}, "bus": {1}},
            "route_agencies": {"rail": "A", "bus": "B"},
            "route_types": {"rail": 2, "bus": 3},
        }
        self.assert_match(False, selector, **context)
        self.assert_match(True, {**selector, "agency_id": "B"}, **context)
        towards = {"stop_id": "S", "agency_id": "B", "direction_id": 0}
        self.assert_match(False, towards, **context)
        self.assert_match(True, {**towards, "direction_id": 1}, **context)
        # For a trip, it is the trip's own route that counts.
        for direction, expected in ((0, False), (1, True)):
            trip = {"trip": {"trip_id": "t", "direction_id": direction}}
            self.assert_match(expected, trip, [departure("bus")], **context)

    def test_whole_mode_needs_a_schedule_that_confirms_it(self):
        known = {"route_types": {"R": 3, "Q": 2}, "route_agencies": {"R": "1", "Q": "1"}}
        for selector in ({"route_type": 3}, {"route_type": 3, "agency_id": "1"}):
            self.assert_match(True, selector, route="R", **known)
            self.assert_match(False, selector, route="Q", **known)
            self.assert_match(False, selector, route="R")
        self.assert_match(False, {"route_type": 9999}, route="R", **known)
        for basic, extended in ((6, 1300), (12, 405), (2, 109), (1100, 1100)):
            self.assert_match(
                True, {"route_type": basic}, route="R", route_types={"R": extended}
            )
        other = {"route_type": 3, "agency_id": "2"}
        self.assert_match(False, other, route="R", **known)

    def test_mode_restricts_a_stop_alert_when_the_schedule_knows_it(self):
        bus = {"stop_id": "S", "route_type": 3}
        for types, expected in (
            ({"R": 3}, True),
            ({"R": 700}, True),
            ({"R": 2}, False),
            ({"R": 9999}, True),
            ({}, True),
        ):
            self.assert_match(expected, bus, route="R", route_types=types)
        types = {"route_types": {"R": 2, "Q": 3}}
        self.assert_match(True, bus, [departure("R"), departure("Q")], **types)
        self.assert_match(False, bus, [departure("R")], **types)
        # Another provider may prefix the route that the schedule knows.
        self.assert_match(False, bus, [departure("1_R")], **types)
        # Naming a route does not drop the other fields.
        self.assert_match(False, {"route_id": "R", "route_type": 3}, route="R", **types)
        self.assert_match(
            False,
            {"route_id": "2_7", "agency_id": "B"},
            route="7",
            route_agencies={"7": "A"},
        )

    def test_extended_modes_are_told_apart(self):
        for wanted, known, whole_mode, at_stop in (
            (702, 702, True, True),
            (702, 704, False, False),
            (700, 704, True, True),
            (400, 405, True, True),
            (3, 702, True, True),
            (700, 3, True, True),
            (405, 12, True, True),
            (702, 2, False, False),
            # The schedule does not say which kind of service the route is.
            (702, 700, False, True),
            (702, 3, False, True),
            (200, 3, False, True),
            (400, 12, True, True),
            (12, 400, False, True),
            (300, 2, False, True),
            (3, 200, True, True),
            (100, 2, True, True),
            (401, 500, False, True),
        ):
            context = {"route": "R", "route_types": {"R": known}}
            self.assert_match(whole_mode, {"route_type": wanted}, **context)
            self.assert_match(
                at_stop, {"route_type": wanted, "stop_id": "S"}, **context
            )

    def test_active_periods_and_deleted_alerts(self):
        ts = int(NOW.timestamp())
        for period, active in (
            ((0, 0), True),
            ((ts, 0), True),
            ((ts - 9, ts + 9), True),
            ((ts + 1, 0), False),
            ((0, ts), False),
        ):
            self.assert_match(active, {"stop_id": "S", "period": period})
        feed = message()
        add_alert(feed, stop_id="S")
        feed.entity[0].is_deleted = True
        self.assertEqual(self.headers(feed), [])


class AlertAttributeTests(unittest.TestCase):
    def attributes(self, alert, language="en"):
        feed = message()
        feed.entity.add(id="a").alert.CopyFrom(alert)
        return ALERTS.alert_attributes(ALERTS.build_alerts(feed)[0], NOW, language)

    def test_fields_and_until(self):
        ts = int(NOW.timestamp())
        alert = add_alert(message(), stop_id="S")
        self.assertEqual(
            self.attributes(alert),
            dict.fromkeys(("description", "url", "cause", "effect", "until"))
            | {"header": "Detour"},
        )
        alert.cause, alert.effect = pb.Alert.CONSTRUCTION, pb.Alert.DETOUR
        alert.active_period.add(start=1, end=2)
        alert.active_period.add(start=3, end=ts + 3600)
        result = self.attributes(alert)
        self.assertEqual((result["cause"], result["effect"]), ("CONSTRUCTION", "DETOUR"))
        self.assertEqual(result["until"], "2026-04-03T13:00:00-07:00")
        # Overlapping and adjoining periods keep it active; a gap ends it.
        alert.active_period.add(start=ts + 3600, end=ts + 7200)
        alert.active_period.add(start=4, end=ts + 60)
        alert.active_period.add(start=ts + 9000, end=0)
        self.assertEqual(self.attributes(alert)["until"], "2026-04-03T14:00:00-07:00")
        alert.active_period.add(start=ts + 7000, end=0)
        self.assertIsNone(self.attributes(alert)["until"])
        del alert.active_period[2:]
        alert.active_period[1].end = 2**63
        self.assertIsNone(self.attributes(alert)["until"])

    def test_language_choice(self):
        alert = add_alert(message(), None, stop_id="S")
        for language, text in (
            ("es", "hola"),
            ("en-html", "<b>hi</b>"),
            ("en-US", "hi"),
            ("", "plain"),
        ):
            alert.header_text.translation.add(language=language, text=text)
        for wanted, text in (("en", "hi"), ("es-MX", "hola"), ("fr", "plain")):
            self.assertEqual(self.attributes(alert, wanted)["header"], text)
        del alert.header_text.translation[1:]
        self.assertEqual(self.attributes(alert, "fr")["header"], "hola")


class AlertSensorTests(unittest.TestCase):
    def setUp(self):
        clock = patch.object(fixture.dt_mod, "now", return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)
        self.trips = message()
        row = self.trips.entity.add(id="t").trip_update
        row.trip.trip_id, row.trip.route_id = "t", "R"
        row.stop_time_update.add(stop_id="S").departure.time = (
            int(NOW.timestamp()) + 300
        )
        self.alerts = message()
        add_alert(self.alerts, stop_id="S")

    def sensor(self, url=ALERT_URL):
        data = SENSOR.PublicTransportData(
            "https://example.org/trips", headers={"x-api-key": "k"}, service_alert_url=url
        )
        sensor = SENSOR.PublicTransportSensor(data, "S", "R", "Example", "id")
        sensor.hass = types.SimpleNamespace(config=types.SimpleNamespace(language="en"))
        return sensor

    def update(self, data, alerts):
        def get(url, **kwargs):
            self.assertEqual(kwargs["headers"]["x-api-key"], "k")
            if url == ALERT_URL:
                if isinstance(alerts, Exception):
                    raise alerts
                return Mock(content=alerts.SerializeToString())
            return Mock(content=self.trips.SerializeToString())

        with patch.object(SENSOR.requests, "get", side_effect=get):
            data.update()
            if data.service_alert_url:
                data.update_alerts()

    def test_similar_ids_in_one_feed_are_different_trips_and_routes(self):
        row = self.trips.entity[0].trip_update
        row.trip.trip_id, row.trip.route_id = "1_t", "1_R"
        elsewhere = self.trips.entity.add(id="other").trip_update
        elsewhere.stop_time_update.add(stop_id="T").departure.time = (
            int(NOW.timestamp()) + 600
        )
        for trip_id, route_id, selector, expected in (
            # Only one of them is in the feed, so the alert means that one.
            ("x", "Q", {"trip": {"trip_id": "t"}}, 1),
            ("x", "Q", {"route_id": "R"}, 1),
            ("t", "Q", {"trip": {"trip_id": "t"}}, 0),
            ("t", "Q", {"trip": {"trip_id": "1_t"}}, 1),
            ("x", "R", {"route_id": "R"}, 0),
            ("x", "R", {"route_id": "1_R"}, 1),
        ):
            elsewhere.trip.trip_id, elsewhere.trip.route_id = trip_id, route_id
            alerts = message()
            add_alert(alerts, **selector)
            for route in ("1_R", ""):
                with self.subTest(trip=trip_id, route=route_id, sel=selector, on=route):
                    sensor = self.sensor()
                    sensor._route = route
                    if not route:
                        sensor.data._monitored_departures = [("", "S")]
                    self.update(sensor.data, alerts)
                    attrs = sensor.extra_state_attributes
                    self.assertEqual(len(attrs["Upcoming departures"]), 1)
                    self.assertEqual(len(attrs["Service alerts"]), expected)

    def test_stop_arrivals_do_not_change_which_alerts_match(self):
        row = self.trips.entity[0].trip_update
        row.trip.trip_id, row.trip.route_id = "1_t", "1_R"
        row.trip.start_date = "20260403"
        other = self.trips.entity.add(id="other").trip_update
        other.trip.trip_id, other.trip.route_id = "x", "R"
        arrivals = {"1_R": {"S": [departure("1_R", "1_t", tracking_source="onebusaway")]}}
        yesterday = {"trip_id": "1_t", "start_date": "20260402"}
        cases = (
            ("1_R", {"route_id": "R"}, 0),
            ("1_R", {"route_id": "1_R"}, 1),
            ("1_R", {"trip": yesterday}, 0),
            ("1_R", {"trip": {**yesterday, "start_date": "20260403"}}, 1),
            ("", {"route_id": "C"}, 1),
        )
        for has_cancellation in (False, True):
            if has_cancellation:
                cancelled = self.trips.entity.add(id="cancelled").trip_update
                cancelled.trip.trip_id, cancelled.trip.route_id = "c", "C"
                cancelled.trip.schedule_relationship = cancelled.trip.CANCELED
                cancelled.stop_time_update.add(stop_id="S")
            for route, selector, expected in cases:
                alerts = message()
                add_alert(alerts, **selector)
                expected = expected and (route != "" or has_cancellation)
                for template in (None, "https://example.org/{stop_id}"):
                    sensor = self.sensor()
                    sensor._route = route
                    data = sensor.data
                    data._stop_arrivals_url_template = template

                    def arrive(data=data):
                        data.info = arrivals

                    with (
                        self.subTest(
                            route=route, sel=selector, arrivals=template, c=has_cancellation
                        ),
                        patch.object(
                            data, "_update_stop_arrival_statuses", side_effect=arrive
                        ),
                    ):
                        self.update(data, alerts)
                        attrs = sensor.extra_state_attributes
                        self.assertEqual(len(attrs["Upcoming departures"]), 1)
                        self.assertEqual(len(attrs["Service alerts"]), int(expected))

    def test_route_that_only_a_vehicle_tells_is_not_a_similar_one(self):
        row = self.trips.entity[0].trip_update
        row.trip.route_id = ""
        other = self.trips.entity.add(id="other").trip_update
        other.trip.trip_id, other.trip.route_id = "x", "R"
        vehicles = message()
        vehicle = vehicles.entity.add(id="v").vehicle
        vehicle.trip.trip_id, vehicle.trip.route_id = "t", "1_R"
        index = SENSOR.VehicleIndex(vehicles)
        for selector, expected in (("R", 0), ("1_R", 1)):
            alerts = message()
            add_alert(alerts, route_id=selector)
            for template in (None, "https://example.org/{stop_id}"):
                sensor = self.sensor()
                sensor._route = "1_R"
                data = sensor.data
                data._vehicle_position_url = "https://example.org/vehicles"
                data._stop_arrivals_url_template = template
                with (
                    self.subTest(selector=selector, arrivals=template),
                    patch.object(
                        data, "_get_vehicle_positions", return_value=({}, index, {})
                    ),
                    patch.object(
                        data, "_update_stop_arrival_statuses", return_value=None
                    ),
                ):
                    self.update(data, alerts)
                    found = sensor.extra_state_attributes["Service alerts"]
                    self.assertEqual(len(found), expected)

    def test_cancellation_survives_recovery_of_stop_arrivals(self):
        trip = self.trips.entity[0].trip_update.trip
        trip.schedule_relationship = trip.CANCELED
        alerts = message()
        add_alert(alerts, "Trip cancelled", trip={"trip_id": "t"})
        sensor = self.sensor()
        data = sensor.data
        data._stop_arrivals_url_template = "https://example.org/{stop_id}"
        with patch.object(data, "_update_stop_arrival_statuses", side_effect=["down", None]):
            self.update(data, alerts)
            # The next departures arrive before the next alerts do.
            data.update()
        self.assertIsNone(data.removed_trips)
        self.assertEqual(len(sensor.extra_state_attributes["Service alerts"]), 1)

    def test_departures_do_not_wait_for_alerts(self):
        for url in (ALERT_URL, None):
            sensor = self.sensor(url)
            sensor.hass.add_job = Mock()
            with patch.object(
                SENSOR.requests,
                "get",
                return_value=Mock(content=self.trips.SerializeToString()),
            ) as get:
                sensor.update()
            self.assertEqual(
                [call.args[0] for call in get.call_args_list], ["https://example.org/trips"]
            )
            self.assertEqual(sensor.native_value, 5)
            jobs = [call.args for call in sensor.hass.add_job.call_args_list]
            self.assertEqual(jobs, [(sensor.data.update_alerts,)] if url else [])

    def test_attribute_and_outage_isolation(self):
        sensor = self.sensor()
        self.update(sensor.data, self.alerts)
        attrs = sensor.extra_state_attributes
        self.assertEqual([a["header"] for a in attrs["Service alerts"]], ["Detour"])
        self.assertIn("Service alerts", sensor._unrecorded_attributes)
        with self.assertLogs(SENSOR._LOGGER, "WARNING") as logs:
            for _ in range(2):
                self.update(sensor.data, OSError(ALERT_URL))
        self.assertEqual(len(logs.output), 1)
        self.assertNotIn("private", logs.output[0])
        attrs = sensor.extra_state_attributes
        self.assertIsNone(attrs["Service alerts"])
        self.assertEqual(len(attrs["Upcoming departures"]), 1)
        self.assertTrue(sensor.data.info)
        self.update(sensor.data, message())
        self.assertIsNone(sensor.data.alert_feed_error)
        self.assertEqual(sensor.extra_state_attributes["Service alerts"], [])

    def test_cancelled_trip_is_explained_but_not_a_departure(self):
        trip = self.trips.entity[0].trip_update.trip
        trip.schedule_relationship = trip.CANCELED
        alerts = message()
        add_alert(alerts, "Trip cancelled", trip={"trip_id": "t"})
        sensor = self.sensor()
        self.update(sensor.data, alerts)
        attrs = sensor.extra_state_attributes
        self.assertEqual(
            [a["header"] for a in attrs["Service alerts"]], ["Trip cancelled"]
        )
        self.assertFalse(sensor.data._has_departures(sensor.data.info))

    def test_cancellations_are_read_when_stop_arrivals_are_the_source(self):
        trip = self.trips.entity[0].trip_update.trip
        trip.schedule_relationship = trip.CANCELED
        sensor = self.sensor()
        data = sensor.data
        data._stop_arrivals_url_template = "https://example.org/{stop_id}"
        about_trip = message()
        add_alert(about_trip, "Trip cancelled", trip={"trip_id": "t"})
        with patch.object(data, "_update_stop_arrival_statuses", return_value=None):
            self.update(data, about_trip)
            found = sensor.extra_state_attributes["Service alerts"]
            self.assertEqual([a["header"] for a in found], ["Trip cancelled"])
            self.assertEqual(data.info, {})
            # The extra request is made only for active alerts that name a trip.
            later = message()
            tomorrow = int(NOW.timestamp()) + 86400
            add_alert(later, period=(tomorrow, 0), trip={"trip_id": "t"})
            for alerts in (self.alerts, later):
                self.update(data, alerts)
                self.assertIsNone(data.removed_trips)
                # Earlier cancellations must not explain an alert that starts later.
                self.assertFalse(data.alerts.removed_trips)
            real = SENSOR.fetch_feed
            with (
                patch.object(
                    SENSOR,
                    "fetch_feed",
                    side_effect=lambda url, headers: real(url, headers)
                    if url == ALERT_URL
                    else (_ for _ in ()).throw(SENSOR.FeedFetchError("down")),
                ),
                self.assertLogs(SENSOR._LOGGER, "WARNING") as logs,
            ):
                self.update(data, about_trip)
                self.update(data, about_trip)
        self.assertEqual(len(logs.output), 1)
        self.assertIsNone(data.last_trip_update_error)
        self.assertEqual(sensor.extra_state_attributes["Service alerts"], [])

    def test_vehicle_supplies_the_route_of_a_trip_that_skips_the_stop(self):
        update = self.trips.entity[0].trip_update
        update.trip.route_id = ""
        update.stop_time_update[0].schedule_relationship = (
            pb.TripUpdate.StopTimeUpdate.SKIPPED
        )
        vehicles = message()
        vehicle = vehicles.entity.add(id="v").vehicle
        vehicle.trip.trip_id, vehicle.trip.route_id = "t", "R"
        alerts = message()
        add_alert(alerts, trip={"trip_id": "t"})
        for route, expected, arrivals in (
            ("R", 1, None), ("Q", 0, None), ("R", 1, "https://example.org/{stop_id}")
        ):
            sensor = self.sensor()
            sensor._route = route
            index = SENSOR.VehicleIndex(vehicles)
            sensor.data._vehicle_position_url = "https://example.org/vehicles"
            sensor.data._stop_arrivals_url_template = arrivals
            with (
                patch.object(
                    sensor.data, "_get_vehicle_positions", return_value=({}, index, {})
                ),
                patch.object(
                    sensor.data, "_update_stop_arrival_statuses", return_value=None
                ),
            ):
                self.update(sensor.data, alerts)
            found = sensor.extra_state_attributes["Service alerts"]
            self.assertEqual(len(found), expected)

    def test_trip_elsewhere_is_not_taken_for_a_similar_one_here(self):
        archive = health_fixture.build_archive(
            {
                "routes.txt": "route_id,route_short_name\nR,1\n",
                "stops.txt": "stop_id\nS\nT\n",
                "trips.txt": "route_id,service_id,trip_id\nR,all,7\nR,all,2_7\n",
                "stop_times.txt": (
                    "trip_id,departure_time,stop_id,stop_sequence\n"
                    "7,08:00:00,T,1\n2_7,08:00:00,S,1\n"
                ),
                "calendar_dates.txt": "service_id,date,exception_type\nall,20260403,1\n",
            }
        )
        validator = health_fixture.StaticScheduleValidator(
            "https://example.org/static", [("R", "S")]
        )
        validator._load_schedule_from_bytes(archive)
        trips = validator.get_stop_trips("S")
        self.assertEqual(trips.lookup("2_7"), "R")
        self.assertIsNone(trips.lookup("7"))
        # Nor does an alert about one concern the other.
        validator._last_refresh = NOW
        for route in ("R", ""):
            sensor = self.sensor()
            sensor._route = route
            sensor.data._schedule_validator = validator
            for trip_id, expected in (("7", 0), ("2_7", 1)):
                alerts = message()
                add_alert(alerts, trip={"trip_id": trip_id})
                sensor.data.alerts = ALERTS.build_alerts(alerts)
                with self.subTest(route=route, trip_id=trip_id):
                    found = sensor._get_service_alerts([departure("R", "2_7")])
                    self.assertEqual(len(found), expected)

    def test_schedule_keeps_another_routes_cancellation_off_a_shared_stop(self):
        archive = health_fixture.build_archive(
            {
                "routes.txt": "route_id,route_short_name\nR,1\nQ,2\n",
                "stops.txt": "stop_id,parent_station\nS,station\nT,station\nU,\n",
                "trips.txt": (
                    "route_id,service_id,trip_id\n"
                    "R,all,r\nQ,all,q\nQ,all,t\nQ,all,2_r\n"
                ),
                "stop_times.txt": (
                    "trip_id,departure_time,stop_id,stop_sequence\n"
                    "r,08:00:00,S,1\nq,08:00:00,S,1\n"
                    "t,08:00:00,T,1\n2_r,08:00:00,U,1\n"
                ),
                "calendar_dates.txt": "service_id,date,exception_type\nall,20260403,1\n",
            }
        )
        sensor = self.sensor()
        validator = health_fixture.StaticScheduleValidator(
            "https://example.org/static", [("R", "S")]
        )
        validator._load_schedule_from_bytes(archive)
        validator._last_refresh = NOW
        sensor.data._schedule_validator = validator
        self.assertEqual(
            validator.get_station_trips("S"), {"r": "R", "q": "Q", "t": "Q"}
        )
        trips = validator.get_stop_trips("S")
        self.assertEqual(trips, {"r": "R", "q": "Q"})
        self.assertEqual(trips.others["2_r"], "Q")
        for trip_id, expected in (("q", 0), ("r", 1)):
            feed = message()
            trip = feed.entity.add(id="x").trip_update.trip
            trip.trip_id, trip.schedule_relationship = trip_id, trip.CANCELED
            sensor.data.removed_trips = ALERTS.build_removed_trips(feed)
            alerts = message()
            add_alert(alerts, stop_id="S", trip={"trip_id": trip_id})
            sensor.data.alerts = ALERTS.build_alerts(alerts)
            with self.subTest(trip_id=trip_id):
                self.assertEqual(len(sensor._get_service_alerts([])), expected)

    def test_refresh_during_a_state_write_is_harmless(self):
        sensor = self.sensor()
        alerts = ALERTS.build_alerts(self.alerts)
        with patch.object(
            type(sensor.data), "alerts", PropertyMock(side_effect=[alerts, None]), create=True
        ):
            self.assertEqual(len(sensor._get_service_alerts([])), 1)

    def test_sole_agency_applies_to_routes_that_leave_it_out(self):
        agency = "agency_id,agency_name,agency_url,agency_timezone\n"
        row = "%s,Example,https://example.org,America/Los_Angeles\n"
        for agencies, expected in (("A",), {"R": "A"}), (("A", "B"), {}):
            archive = health_fixture.build_archive(
                {
                    "agency.txt": agency + "".join(row % name for name in agencies),
                    "routes.txt": "route_id,route_short_name\nR,1\n",
                    "stops.txt": "stop_id\nS\n",
                    "trips.txt": "route_id,service_id,trip_id\nR,all,r\n",
                    "stop_times.txt": (
                        "trip_id,departure_time,stop_id,stop_sequence\nr,08:00:00,S,1\n"
                    ),
                    "calendar_dates.txt": "service_id,date,exception_type\nall,20260403,1\n",
                }
            )
            validator = health_fixture.StaticScheduleValidator(
                "https://example.org/static", [("R", "S")]
            )
            validator._load_schedule_from_bytes(archive)
            self.assertEqual(dict(validator.get_route_agencies()), expected)

    def test_attribute_is_absent_when_not_configured(self):
        sensor = self.sensor(url=None)
        self.update(sensor.data, AssertionError("alerts must not be fetched"))
        self.assertNotIn("Service alerts", sensor.extra_state_attributes)

    def test_static_schedule_supplies_station_and_directions(self):
        archive = health_fixture.build_archive(
            {
                "routes.txt": "route_id,agency_id,route_short_name,route_type\nR,A,1,3\nQ,,2,\n",
                "stops.txt": "stop_id,parent_station\nS,station\nT,\n",
                "trips.txt": (
                    "route_id,service_id,trip_id,direction_id\n"
                    "R,all,r,1\nQ,all,q,\nR,all,back,0\n"
                ),
                "stop_times.txt": (
                    "trip_id,departure_time,stop_id,stop_sequence\n"
                    "r,08:00:00,S,1\nq,08:00:00,S,1\nback,08:00:00,T,1\n"
                ),
                "calendar_dates.txt": "service_id,date,exception_type\nall,20260403,1\n",
            }
        )
        validator = health_fixture.StaticScheduleValidator(
            "https://example.org/static", [("", "S"), ("R", "T")]
        )
        validator._load_schedule_from_bytes(archive)
        # Loading a schedule leaves no slow work for when alerts are shown.
        for index in (
            validator.get_trip_directions(),
            validator.get_trip_directions().others,
            validator.get_route_types(),
            validator.get_route_types().others,
            validator.get_route_agencies(),
            validator.get_stop_trips("S"),
            validator.get_station_trips("S"),
        ):
            self.assertIsNotNone(index._aliases)
        self.assertEqual(validator.get_station("S"), "station")
        self.assertIsNone(validator.get_station("T"))
        self.assertEqual(validator.get_route_directions("S"), {"R": {1}, "Q": None})
        self.assertEqual(validator.get_route_directions("T"), {"R": {0}})
        self.assertEqual(validator.get_route_directions("T").others.keys(), {"R", "Q"})
        self.assertEqual(validator.get_route_agencies(), {"R": "A"})
        self.assertEqual(validator.get_route_types(), {"R": 3})
        self.assertEqual(validator.get_stop_trips("S"), {"r": "R", "q": "Q"})
        sensor = self.sensor()
        self.assertEqual(validator.get_trip_directions(), {"r": 1, "back": 0})
        validator._last_refresh = NOW
        sensor.data._schedule_validator = validator
        alerts = message()
        add_alert(alerts, "Station closed", stop_id="station")
        add_alert(alerts, "Other direction", route_id="R", direction_id=0)
        sensor.data.alerts = ALERTS.build_alerts(alerts)
        found = sensor._get_service_alerts([])
        self.assertEqual([alert["header"] for alert in found], ["Station closed"])
        # Once it has expired, the schedule must not hide live alerts.
        validator._load_error = "OSError"
        self.assertEqual(len(sensor._get_service_alerts([])), 1)
        validator._load_error = None
        # Nor may one that was just loaded, but has no service around this date.
        for days, valid in ((1, True), (2, False), (-1, False)):
            now = NOW + dt.timedelta(days=days)
            self.assertEqual(validator.has_valid_schedule(now), valid)
        validator._load_error = "OSError"
        validator._last_refresh = NOW - dt.timedelta(days=60)
        found = sensor._get_service_alerts([])
        self.assertEqual([alert["header"] for alert in found], ["Other direction"])


if __name__ == "__main__":
    unittest.main()
