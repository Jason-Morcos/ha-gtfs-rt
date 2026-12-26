"""Credential-safe GTFS feed decoding, adapted from upstream v1.0.0 (MIT)."""

from __future__ import annotations

from dataclasses import dataclass

import requests
from google.protobuf import json_format
from google.protobuf.message import DecodeError
from google.transit import gtfs_realtime_pb2

from .const import REQUEST_TIMEOUT
from .net import get_with_safe_redirects
from .realtime import effective_trip, valid_position

ACCEPT = "application/x-protobuf, application/octet-stream;q=0.9, */*;q=0.8"


class FeedFetchError(Exception):
    """A feed could not be downloaded; messages never include request data."""


class FeedAuthError(FeedFetchError):
    """The remote server rejected credentials."""


class InvalidFeedError(FeedFetchError):
    """A response was not a GTFS-realtime feed."""


def fetch_feed(url, headers):
    """Download and decode a feed. Call only from an executor."""
    request_headers = dict(headers or {})
    if not any(key.lower() == "accept" for key in request_headers):
        request_headers["Accept"] = ACCEPT
    response = None
    try:
        response = get_with_safe_redirects(
            requests.get, url, headers=request_headers, timeout=REQUEST_TIMEOUT
        )
        response.raise_for_status()
    except Exception as err:
        status = getattr(response, "status_code", None)
        if isinstance(status, int) and status in (401, 403):
            raise FeedAuthError(f"HTTP {status}: check feed credentials") from None
        if isinstance(status, int) and status >= 400:
            raise FeedFetchError(f"HTTP {status}") from None
        raise FeedFetchError(type(err).__name__) from None
    return parse_feed(response.content)


def parse_feed(content: bytes) -> gtfs_realtime_pb2.FeedMessage:
    """Parse a protobuf (or JSON) GTFS-realtime feed."""
    feed = gtfs_realtime_pb2.FeedMessage()
    try:
        feed.ParseFromString(content)
    except DecodeError as err:
        # Only fall back to JSON after binary fails: a binary feed starts with
        # 0x0A ("\n") and can be followed by "{", so sniffing would misfire.
        if content.lstrip()[:1] != b"{":
            raise InvalidFeedError(_describe(content)) from err
        feed = gtfs_realtime_pb2.FeedMessage()
        try:
            json_format.Parse(content, feed, ignore_unknown_fields=True)
        except (json_format.ParseError, UnicodeDecodeError) as json_err:
            raise InvalidFeedError(_describe(content)) from json_err
    if not feed.HasField("header") and not feed.entity:
        raise InvalidFeedError(_describe(content))
    if not feed.HasField("header") or not feed.IsInitialized():
        raise InvalidFeedError("the GTFS-realtime feed is missing required protobuf fields")
    return feed


def _describe(content: bytes) -> str:
    """Explain why a response is not a GTFS-realtime feed."""
    head = content.lstrip()[:64]
    if not head:
        return "the server returned an empty response"
    if head.startswith(b"PK"):
        return (
            "the server returned a ZIP file; this looks like a static GTFS "
            "schedule rather than a GTFS-realtime feed"
        )
    if head.startswith(b"<"):
        return (
            "the server returned an HTML or XML page instead of a feed; "
            "check the URL and credentials"
        )
    if head.startswith(b"{"):
        return "the server returned JSON that is not a GTFS-realtime feed"
    if all(32 <= byte < 127 or byte in b"\t\r\n" for byte in head):
        return (
            "the server returned text instead of binary protobuf; remove any "
            "debug or text-format option from the URL"
        )
    return "the response could not be parsed as a GTFS-realtime feed"


@dataclass(frozen=True)
class VehicleDetails:
    vehicle_id: str | None
    route_id: str
    position: object | None
    occupancy: str | None

    @property
    def is_useful(self):
        """Return whether this says anything about the vehicle itself."""
        return bool(
            self.vehicle_id
            or self.position
            or self.occupancy not in (None, "NO_DATA_AVAILABLE")
        )


class VehicleIndex(dict):
    """Retain the legacy trip map while distinguishing frequency instances."""

    def __init__(self, feed):
        super().__init__()
        self._trip_instances = {}
        self._by_trip_id = {}
        for entity in feed.entity:
            if entity.is_deleted or not entity.HasField("vehicle"):
                continue
            row = entity.vehicle
            occupancy = None
            if row.HasField("occupancy_status"):
                try:
                    occupancy = gtfs_realtime_pb2.VehiclePosition.OccupancyStatus.Name(
                        row.occupancy_status
                    )
                except ValueError:
                    pass
            value = VehicleDetails(
                row.vehicle.id or None,
                row.trip.route_id,
                valid_position(
                    row.position.latitude
                    if row.position.HasField("latitude")
                    else None,
                    row.position.longitude
                    if row.position.HasField("longitude")
                    else None,
                ),
                occupancy,
            )
            if not row.trip.trip_id:
                continue
            key = trip_key(row.trip)
            self._by_trip_id.setdefault(row.trip.trip_id, set()).add((key, value))
        for trip_id, reports in self._by_trip_id.items():
            if len(reports) == 1:
                (_, value), = reports
                if value.vehicle_id:
                    self[trip_id] = value.vehicle_id

    def set_trip_instances(self, trips):
        """Bind the current TripUpdates before lending vehicle enrichment."""
        self._trip_instances = {}
        for trip in trips:
            if trip.trip_id:
                self._trip_instances.setdefault(trip.trip_id, set()).add(trip_key(trip))

    def _reports(self, trip):
        """Return the best evidence about a trip, as (key, vehicle) reports.

        Reports of another run never count. Those that leave something out that
        is known about the run count only when no report has all of it.
        """
        key = trip_key(trip)
        fitting = {
            report for report in self._by_trip_id.get(trip.trip_id, ())
            if not _conflicts(key, report[0])
        }
        return {report for report in fitting if _agrees(key, report[0])} or fitting

    def for_trip(self, trip, vehicle_id=None):
        """Return the vehicle on a trip, preferring the one the trip names."""
        key = trip_key(trip)
        reports = self._reports(trip)
        # The named vehicle wins only if it reports this trip: it may still be
        # finishing another one, or several vehicles may share this trip ID.
        named = {
            report for report in reports
            if vehicle_id and report[1].vehicle_id == vehicle_id
        }
        exact = {report for report in reports if report[0] == key}
        for candidates in (named, exact, reports):
            if len(candidates) == 1:
                (observed_key, value), = candidates
                if not self._is_ambiguous(trip, observed_key):
                    return value
        return None

    def route_for(self, trip_update):
        """Return the route of a trip; a duplicate is on that of its original."""
        for trip in (effective_trip(trip_update), trip_update.trip):
            vehicle = self.for_trip(trip, trip_update.vehicle.id)
            if vehicle and vehicle.route_id:
                return vehicle.route_id
            # The vehicle on the trip may leave the route out, but not another one
            # that reports the same run, such as the one it takes over from.
            routes = {
                value.route_id
                for key, value in self._by_trip_id.get(trip.trip_id, ())
                if value.route_id
                and not _conflicts(trip_key(trip), key)
                and not self._is_ambiguous(trip, key)
            }
            if len(routes) == 1:
                return routes.pop()
        return ""

    def is_unresolved(self, trip, vehicle_id):
        """Return whether only vehicles other than this one report the trip.

        Then the vehicle is known to be elsewhere, unlike when this vehicle
        reports the trip or no report is certain to be about this run.
        """
        reports = self._reports(trip)
        return all(value.vehicle_id != vehicle_id for _, value in reports) and any(
            value.is_useful and not self._is_ambiguous(trip, key)
            for key, value in reports
        )

    def _is_ambiguous(self, trip, observed_key):
        """Return whether a report could belong to several known runs of a trip.

        One incomplete VehiclePosition is not evidence that several known
        frequency/service-day instances share its route, position or occupancy.
        """
        known = self._trip_instances.get(trip.trip_id, set()) | {
            key for key, _ in self._by_trip_id.get(trip.trip_id, ())
        }
        if trip.schedule_relationship == trip.CANCELED:
            # Cancelled runs are not among the instances, which are departures.
            known.add(trip_key(trip))
        compatible = [
            instance for instance in known if not _conflicts(instance, observed_key)
        ]
        return any(
            len({instance[index] for instance in compatible if instance[index]}) > 1
            for index in (1, 2)
        )


def _agrees(expected_key, observed_key):
    """Return whether a report has everything that is known about the trip's run."""
    return all(
        not expected or expected == observed
        for expected, observed in zip(expected_key, observed_key)
    )


def _conflicts(expected_key, observed_key):
    """Return whether two keys name known, different runs of a trip."""
    return any(
        expected and observed and expected != observed
        for expected, observed in zip(expected_key[1:], observed_key[1:])
    )


def trip_key(trip):
    return trip.trip_id, trip.start_date, trip.start_time
