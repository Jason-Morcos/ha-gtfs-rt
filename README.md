# Home Assistant Realtime GTFS

This project contains a new sensor that provides real-time departure data for
local transit systems that provide gtfs feeds.

## Installation (HACS) - Recommended
0. Have [HACS](https://custom-components.github.io/hacs/installation/manual/) installed, this will allow you to easily update
1. Add `https://github.com/Jason-Morcos/ha-gtfs-rt` as a [custom repository](https://custom-components.github.io/hacs/usage/settings/#add-custom-repositories) as Type: Integration
2. Click install under "GTFS-Realtime", restart your instance.

## Installation (Manual)
1. Download this repository as a ZIP (green button, top right) and unzip the archive
2. Copy `/custom_components/gtfs_rt` to your `<config_dir>/custom_components/` directory
   * You will need to create the `custom_components` folder if it does not exist
   * On Hassio the final location will be `/config/custom_components/gtfs_rt`
   * On Hassbian the final location will be `/home/homeassistant/.homeassistant/custom_components/gtfs_rt`

## Configuration

Requires Home Assistant 2026.11 or newer. After installation, add **GTFS-Realtime**
under **Settings → Devices & services → Add integration**. Enter the feed URL and
headers, then add one or more named departures. Leave `route` blank to watch all
routes at a stop. UI feeds support **Reconfigure** for URL/key rotation and
**Configure** for adding or removing departures. Reconfiguration preserves existing
feed, device, and entity identities. Clearing an optional field removes its previous value. YAML-imported feeds remain managed in YAML.

Existing route devices keep grouping configured stops by route. Departures without
a route share a stop device; adding UI support does not migrate existing devices.

### YAML configuration

Add the following to your `configuration.yaml` file:

```yaml
# Example entry for Austin TX

gtfs_rt:
  - name: Austin Metro
    entity_namespace: gtfs_austin
    trip_update_url: 'https://data.texas.gov/download/rmk2-acnw/application%2foctet-stream'
    vehicle_position_url: 'https://data.texas.gov/download/eiei-9rpf/application%2Foctet-stream'
    static_schedule_url: 'https://example.com/google_transit.zip'
    departures:
      - name: Downtown to airport
        unique_id: 3f2f8b2e-8ed2-4d7c-b2a6-9a8f0911b7a9
        route: 100
        stopid: 514
```

```yaml
# Example entry for Seattle WA

gtfs_rt:
  - name: King County Metro
    entity_namespace: gtfs_kingcountymetro
    trip_update_url: 'http://api.pugetsound.onebusaway.org/api/gtfs_realtime/trip-updates-for-agency/1.pb?key=TEST'
    vehicle_position_url: 'http://api.pugetsound.onebusaway.org/api/gtfs_realtime/vehicle-positions-for-agency/1.pb?key=TEST'
    stop_arrivals_url_template: 'https://api.pugetsound.onebusaway.org/api/where/arrivals-and-departures-for-stop/1_{stop_id}.json?key=TEST&minutesBefore=0&minutesAfter=120'
    static_schedule_url: 'https://metro.kingcounty.gov/gtfs/google_transit.zip'
    transit_api_key: !secret transit_api_key
    departures:
      - name: "48 to Uni"
        unique_id: 8af3e2dd-9f0a-4b84-8ec0-109c9d2a7c4f
        route: 100228
        stopid: 36800
        transit_global_stop_id: KCM:12345
        transit_route: 48
```

```yaml
# Example entry for Montreal

- platform: gtfs_rt
  trip_update_url: 'https://api.stm.info/pub/od/gtfs-rt/ic/v2/tripUpdates'
  vehicle_position_url: 'https://api.stm.info/pub/od/gtfs-rt/ic/v2/vehiclePositions'
  apikey: <api key>
  departures:
  - name: "Bus 178"
    unique_id: 4b38ec0f-7b3e-47c2-9ee0-1f6a4c1c7f54
    route: 168
    stopid: 56698 
```

```yaml
# Example entry for NYC

- platform: gtfs_rt
    trip_update_url: 'https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds/nyct%2Fgtfs-bdfm'
    x_api_key: <api key>
    departures:
      - name: "Brooklyn F"
        unique_id: 0b45f0b3-1b02-49c8-96a2-cdcb12183947
        route: 'F'
        stopid: 'F16S'
```

```yaml
# Example entry for Boston

- platform: gtfs_rt
    trip_update_url: 'https://cdn.mbta.com/realtime/TripUpdates.pb'
    vehicle_position_url: 'https://cdn.mbta.com/realtime/VehiclePositions.pb'
    departures:
      - name: "MBTA Red Line Kendall/MIT to Ashmont/Braintree"
        unique_id: 7e8c7d6a-5c9c-46c4-8ab0-2a4b5a1c9a74
        route: 'Red'
        stopid: '70071'
```

Configuration variables:

- **name** (*Optional*): Friendly title for the GTFS feed. Used for the config-entry title and as a prefix for route devices.
- **entity_namespace** (*Optional*): Stable namespace used as the feed identifier during YAML import. Reusing the same value lets existing entities keep their entity IDs after migration. Without it, the feed identifier is derived from the feed settings; when an API key or optional URL changes, the existing YAML entry for the same `trip_update_url` keeps its identifier as long as the match is unambiguous. Set a different namespace for each entry if several share a `trip_update_url`.
- **trip_update_url** (*Required*): Provides bus route etas. See the **Finding Feeds** section at the bottom of the page for more details on how to find these
- **vehicle_position_url** (*Optional*): Provides live bus position tracking on the home assistant map
- **service_alert_url** (*Optional*): The GTFS-realtime Alerts feed. Adds a `Service alerts` attribute to each sensor; see [Service alerts](#service-alerts).
- **stop_arrivals_url_template** (*Optional*): A stop-level arrivals endpoint template with exactly one kind of placeholder, `{stop_id}`; the stop ID is URL-encoded when substituted. When configured, it becomes the primary realtime source and is useful for agencies whose GTFS-RT TripUpdates omit the watched stops.
- **static_schedule_url** (*Optional*): A static GTFS ZIP feed used to validate whether a stop is valid and whether service should currently exist. When configured, the entity stays `unknown` during normal no-service windows, and also stays `unknown` when a valid route/stop pair is missing from a truncated realtime stop list. It becomes `unavailable` when the route/stop is invalid or when the realtime feed itself cannot be fetched.
- **transit_api_key** (*Optional*): Transit app API key. When configured with per-departure `transit_global_stop_id` values, Transit app stop departures are used as the preferred realtime source and GTFS/stop-arrivals remain available as fallback data.
- **headers**(*Optional*): Expects a dictionary. If provided, the dictionary will be sent as headers to every URL configured for this feed, even on different hosts. To use a feed that must not get them, such as another provider's, configure it separately. (e.g. {"Authorization": "mykey"}). If a feed redirects to a different host or port, or from HTTPS to HTTP, every header except `Accept`, `Accept-Language`, and `User-Agent` is dropped so API keys are never sent to another origin; an HTTP-to-HTTPS upgrade on the same host keeps them. If a provider redirects to another host that also needs the key, configure that final URL directly.
- **departures** (*Required*): A list of routes and departure locations to watch
- **unique_id** (*Optional*): A stable entity ID for the entity registry. It must be unique across every GTFS feed and legacy GTFS sensor in the installation.
- **route** (*Optional*): The GTFS route ID. Omit it to include all routes at the stop; the same behavior applies to GTFS-RT, OneBusAway, Transit, and static schedule validation.
- **stopid** (*Required*): The GTFS `stop_id` for the location you want etas for. If only the stop arrivals endpoint needs a prefix, such as `1_`, put it in `stop_arrivals_url_template`
- **transit_global_stop_id** (*Optional*): Transit app global stop id for this departure, such as `AGENCY:12345`.
- **transit_route** (*Optional*): Transit app route label/id for this departure. Defaults to `route` when omitted.

When `static_schedule_url` is configured, each sensor also adds:

- `Service status`
- `Service today`
- `Service expected now`
- `Next scheduled departure`
- `Problem reason`

Schedule validation accepts either `calendar.txt` or `calendar_dates.txt` (or both), uses the feed's `agency_timezone`, and includes previous service days for times after `24:00:00`. When an older feed omits `agency.txt`, validation falls back to Home Assistant's configured timezone. Untimed intermediate stops retain calendar service without inventing a departure time. Static frequency schedules respect their service windows and stop offsets; only `exact_times=1` produces precise scheduled departures. Failed static-feed refreshes report `schedule_lookup_failed` and retry after five minutes; they do not replace the last complete schedule with a partially parsed archive.

Realtime timestamps are compared as UTC instants and displayed in Home Assistant's configured timezone, including across daylight-saving transitions. Canceled GTFS-RT trips, deleted feed entities, skipped stops, and stops marked `NO_DATA` do not create predictions. Expired predictions are omitted between feed refreshes. Missing occupancy and delay stay unknown; an explicitly reported zero delay remains zero.

Each sensor also exposes `Upcoming departures`, a list of up to ten upcoming trips with:

- `due_at`
- `due_in`
- `delay_minutes`
- `occupancy`
- `tracking_source` (`transit_app`, `onebusaway`, `gtfs_rt`, or `schedule`)
- `is_realtime`
- `trip_id` when the upstream realtime source exposes one
- `route_id` when the provider reports it
- `trip_start_date` / `trip_start_time` when GTFS-RT identifies a frequency-service instance
- `latitude` / `longitude` when live vehicle position data is available

### Service alerts

With `service_alert_url` set, each sensor gets a `Service alerts` attribute: a
list of the alerts active now for its stop, route or upcoming trips, or for the
whole agency. It is empty when there are none and `null` while the alerts feed
cannot be loaded. The alerts feed is loaded in the background, so a slow or failed
one never affects departures or availability, and new alerts show on the sensor's
next update. Alerts are not recorded in history. Home Assistant hides all attributes of an
unavailable sensor, so alerts are not shown while the sensor's departures cannot
be loaded. The configured `headers` are sent to this feed too,
even if it is on another host.

Each alert has a `header`, `description`, `url`, `cause`, `effect` (for example
`DETOUR` or `SIGNIFICANT_DELAYS`) and `until`. Any of them can be `null`. Texts
use Home Assistant's language when the agency provides it. For example, in a
Markdown card:

```yaml
type: markdown
content: >
  {% for alert in state_attr('sensor.example_bus', 'Service alerts') or [] %}
  - {{ alert.header }}
  {% endfor %}
```

An alert about one trip is shown while that trip is among the upcoming departures.
If it names the trip only by route and start time, the realtime feed has to give
the start time too.
An alert about a cancelled trip, or a trip that skips your stop, is shown while
the trip updates feed reports that trip as cancelled or skipping it. If a
cancellation does not list its stops, any trip on your route matches, unless
`static_schedule_url` shows which trips serve your stop. Stops have to be
identified by `stop_id`, as for departures.

An alert for your route at other stops only is not shown. Set
`static_schedule_url` as well to match alerts published for a whole station, to
hide alerts for a direction your stop does not serve, and to show route alerts on
a sensor without a `route` while that route has no departures. Alerts for a
whole type of service, such as all buses, appear only when the static schedule
shows that your route is of that type. One that also names a stop is hidden only
when the schedule shows that your routes are of another type. In a feed that covers
several agencies, an alert for one whole agency also needs the static schedule to
be kept off the other agencies' routes.

When the feed is configured under the top-level `gtfs_rt:` key, the integration imports it into a Home Assistant config entry. That allows each route to appear as its own service device, so a line like `372` can group all of your chosen stops under a single device.

Both binary protobuf and GTFS-realtime JSON (camelCase or snake_case) are accepted.
Static ZIP files, HTML pages, empty responses, and debug text report a clear error
instead of appearing to be a healthy empty feed. A valid header-only feed still
represents a successful feed with no predictions. Vehicle-position failures are
reported separately and do not prevent trip updates from working. Frequency-based
trips are matched by trip ID, service date and start time, with ambiguous vehicle
matches left unknown.

Use the config entry's **Download diagnostics** action to inspect route IDs
observed at your configured stops. Diagnostics omit headers, Transit credentials,
and names, and remove URL user information, paths, query strings and fragments. Stop-wide
sensors report the route IDs observed within provider results as well as per-sensor
source errors. A fallback serving one configured route does not mask another
route's failed source; healthy empty primary feeds remain available when an
optional provider fails.

When every departure for a route is removed from that feed configuration, the now-empty route device can be deleted from Home Assistant's device registry. Active route devices remain protected from removal.

If both `trip_update_url` and `stop_arrivals_url_template` are configured, the stop-level arrivals endpoint is used as the primary realtime source and the trip-update feed remains available as a compatibility fallback in the configuration. With `service_alert_url`, the trip-update feed is also read once per refresh while an active alert names a route or trip, to match that alert correctly.

If `transit_api_key` and `transit_global_stop_id` are configured, Transit app stop departures are preferred for those mapped departures. If Transit app refresh fails or is rate limited, the integration keeps using cached Transit data when available and otherwise falls back to the stop-arrivals / GTFS-RT sources.

Transit API requests are batched by Transit global stop id, capped at the API's 100-stop request limit, and internally paced so one feed does not repeatedly refresh inside a one-minute window. HTTP `429` responses honor `Retry-After` when present, capped at one hour. Departures from Transit, OneBusAway, GTFS-RT, and schedule fallbacks are merged by trip id when available, then by a narrow cross-source time window, so duplicate provider reports do not appear as separate adjacent arrivals while same-source close headways remain intact.

Successful Transit batches remain cached when another batch fails, including successful empty results. Deduplication preserves separately indexed visits to the same stop on loop trips.

Because the OneBusAway REST API is a stop-level endpoint and uses API-key throttling, the integration automatically deduplicates repeated stop IDs, warms the cache on startup, then refreshes only one unique stop per update cycle in round-robin order while honoring `Retry-After` (capped at one hour) on HTTP `429` responses. This reduces steady-state request volume for multi-stop feeds without requiring extra YAML tuning. A failed stop does not prevent other stops from warming their caches. Explicit dropoff-only records are omitted, and departure times keep boarding vehicles visible.

The legacy `sensor: - platform: gtfs_rt` format still works, but it will not create route devices and is now considered deprecated.

## Screenshot

![screenshot](https://i.imgur.com/VMcX9aG.png)

## Finding Feeds

[Transit Feeds](https://transitfeeds.com) is a fairly good source for realtime
gtfs feeds. Search for your city, and then look for a feed that is tagged with
'GTFS-RealTime'. There should be an 'official url' in the side bar that you can
use. Routes and stops can be found by clicking on the regular gtfs feed, and
finding the id for the stop you are interested in. Please feel free to message
me or open an issue if you find other good sources.

## Reporting an Issue

Include your Home Assistant version, integration version, expected behavior,
and a small description of the failure. For config-entry installations, download
integration diagnostics from Settings → Devices & services → GTFS-Realtime.
The integration omits credentials and redacts configured URLs in that download.
Review the file before sharing it.

If logs are needed, share the relevant `custom_components.gtfs_rt` errors and
nearby traceback only. Remove credentials, private URLs, personal locations, and
unrelated Home Assistant details before posting. Debug logging can be enabled
for `custom_components.gtfs_rt` while reproducing a problem, then restored to its
previous level.

## Development checks

The integration and its regression tests must work for arbitrary agencies and Home Assistant installations. Keep personal route choices, credentials, display layouts, and household policy in the consuming configuration rather than this repository. Use synthetic agency data for new tests.

Run the standalone tests with the pinned GTFS bindings installed (the suite stubs Home Assistant's entity APIs):

```sh
python -m pip install gtfs-realtime-bindings==3.0.0 requests voluptuous
python -m unittest discover -s tests
```

These tests validate parsing, configuration, and sensor behavior; they do not establish that a particular live provider or physical display is healthy.

Run the real Home Assistant tests separately from the standalone stubs.
List the selected versions, then use a fresh virtual environment with the
Python minor shown for the desired row. Set `CORE` to its exact Core version.

```sh
python scripts/ha_tests.py matrix
python scripts/ha_tests.py install "$CORE"
python -m pytest -q tests_ha --asyncio-mode=auto
```

CI tests the minimum in `hacs.json` and the newest stable patch with a matching
test plugin in each of the three most recent testable release months above
that minimum. If fewer than three months have newer stable Core releases, CI
requires one matching pair per available month. Missing plugins cannot reduce
the required count or bring older versions back into coverage. Discovery
reports releases awaiting a plugin and excludes prereleases and yanked files.
The installer uses Core's Bluetooth and USB requirements because the test
plugin loads those fixtures even for transit tests. The aggregate **Test** check
requires discovery, standalone tests and all selected versions to pass.

The [upstream v1.0.0 review](docs/upstream-v1-review.md) records the adopted changes
and the fork contracts retained from the comparison.
The [upstream v1.1.0 review](docs/upstream-v1.1-review.md) covers the release after it.
