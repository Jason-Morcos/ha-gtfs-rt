# Upstream v1.1.0 review

Reviewed 2026-12-26 against fork base `20a7311` and upstream release commit
`63b4126`, covering every upstream commit since the
[v1.0.0 review](upstream-v1-review.md).

Sources: [v1.1.0 changelog](https://github.com/zacs/ha-gtfs-rt/blob/v1.1.0/CHANGELOG.md)
and upstream PRs #43 to #48.

## Decisions

| Upstream change | Fork decision |
| --- | --- |
| Use the vehicle reported on a trip when it disagrees with the vehicle the trip update names (#43) | **Adopted.** The fork had the same defect and could show another trip's position and occupancy. A named vehicle still wins when it reports this trip, and is still used when no vehicle does. Unlike upstream, a named vehicle on a known different run (start date or time) of the same trip ID does not win. |
| Direction filter (#43) | Not adopted. OneBusAway and Transit departures carry no mapped GTFS direction, so the filter would silently drop them. Direction-specific stop IDs cover the supported setups. |
| Per-car occupancy and percentages (#43) | Not adopted. The live agency feed checked publishes neither. |
| Service alerts (#21) | **Adopted, adapted.** `service_alert_url` adds a `Service alerts` attribute. Unlike upstream, it also matches merged OneBusAway and Transit departures, follows Home Assistant's language, reports a failed feed as `null` instead of an empty list, and stays out of recorder history. |
| Times for delay-only feeds from the static schedule (#36) | Not adopted. The live agency feed checked publishes times for every prediction. The fork's `static_schedule_url` validates service and does not create departures. |
| Install Home Assistant's own dependency pins in CI (#44) | Already covered by `scripts/ha_tests.py`, which takes transport dependencies from the selected Core. |

The fork also moves to `gtfs-realtime-bindings` 3.0.0, which upstream has not.
It requires protobuf 7.34 or newer, which Home Assistant ships since 2026.10. The
minimum is 2026.11, the first release with a matching official test plugin.

Regression coverage is in `tests/test_upstream_learnings.py`
and `tests/test_service_alerts.py`. This records source
and test evidence only, not a release or installation.
