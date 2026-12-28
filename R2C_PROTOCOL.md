# RID2Caltopo Multi-Zone Coordination Protocol

This document is the authoritative protocol guide for RID2Caltopo instances
coordinating through `r2c-tracker`.

There is only one R2C instance coordination protocol: the authenticated,
organization-scoped websocket at `/<designator>/ws/r2c`. There is no unscoped
coordination or dashboard-refresh websocket.

The current implementation defaults to:

- `R2C_HEARTBEAT_SEC=15`
- `R2C_LEASE_SEC=45`

## Purpose

The tracker is a rendezvous and lease service. It makes RID detection and
reporting predictable when several RID2Caltopo zones are watching the same
CalTopo map, but it does not replace the owner-side RID2Caltopo logic that
writes ordered track state into CalTopo.

The release-critical flow is:

1. zones connect to the same effective coordination map
2. a zone reports the first sighting or confirmation of a drone
3. the tracker assigns exactly one current owner for that map and `remoteId`
4. non-owner zones relay sightings to the current owner
5. the owner writes the canonical reporting output into CalTopo

## Scope and assumptions

- A "zone" is one RID2Caltopo client instance connected to
  `/<designator>/ws/r2c`.
- A zone should present a stable `guid` for its lifetime. Using the same value
  as `zoneId` is acceptable and is the common case.
- Ownership is isolated by the server-derived organization ID plus the effective
  coordination key. The organization ID comes only from the authenticated device
  credential and is never accepted from a client payload. For mapped clients,
  the effective key is the real CalTopo `mapId`. For standalone clients, the tracker either
  adopts a nearby group or assigns a `Standalone_<key>` group.
- Standalone grouping is proximity-based. It ignores incident, op-period,
  profile, and other local RID2Caltopo configuration metadata.
- A mapped instance never changes its coordination key because a standalone
  instance is nearby. Proximity adoption only moves standalone instances.
- The same `remoteId` can legitimately have a different owner on another
  coordination key.
- Mutual-aid deployments may include 10 or more zones and drones. Advisory
  aircraft traffic is therefore spatially filtered and never mesh-forwarded by
  clients.

## Authentication

`/<designator>/ws/r2c` requires the `X-SAR-Token` header. The value must be an
active per-device credential issued through that organization, and its
organization must match the URL designator.

Example request headers:

```http
X-SAR-Token: <organization device credential>
User-Agent: RID2Caltopo/coordination
```

## Message flow

### 1. Zone registration

Client sends:

```json
{
  "type": "hello",
  "mapId": "MAP1",
  "zoneId": "zone-alpha",
  "guid": "zone-alpha",
  "name": "Alpha",
  "lat": 39.1,
  "lng": -121.1,
  "caltopoRttMs": 1800,
  "btrxActive": false
}
```

Server responds:

```json
{
  "type": "hello_ack",
  "serverTime": 1710000000000,
  "mapId": "MAP1",
  "heartbeatSec": 15,
  "leaseSec": 45,
  "idleRecommended": true,
  "idleParkSec": 120,
  "recommendedAppVersionCode": 77,
  "updateUrl": "https://example.org/r2c-update"
}
```

Effects:

- the zone is registered under the effective coordination map
- zone state is mirrored into SQL
- all connected zones on that effective map receive `zone_update`
- the joining zone receives any recent, still-valid `drone_confirmed` events
- optional `btrxActive` records whether this zone currently has an airborne
  BTRX scan session; omitted or non-boolean values are treated as `false`
- BTRX presence is incident-map only. If the effective coordination key is a
  `Standalone_*` proximity group, the tracker stores `btrxActive` as `false`
  even when the client reports `true`
- a joining zone that reports `btrxActive: true` on a real CalTopo incident
  map also receives recent `peer_btrx_lob_digest` messages still held in the
  30-second replay buffer
- `idleRecommended` and `idleParkSec` are advisory; older clients can ignore
  them and newer clients can use them to park without keeping Cloud Run active
- `recommendedAppVersionCode` and `updateUrl` are optional upgrade advisories;
  clients compare only their numeric app `versionCode`

The `mapId` in `hello_ack` is the effective coordination key, which can differ
from the reported `mapId` for standalone clients.

### 2. Standalone coordination map resolution

Mapped clients use their reported CalTopo `mapId`.

Standalone clients are resolved as follows:

1. if no usable client location is available, use `Standalone_<zone-or-guid>`
2. if a nearby online mapped zone is within two miles, adopt that mapped key
3. otherwise, if a nearby online standalone group is within two miles, join it
4. otherwise, use `Standalone_<zone-or-guid>`

Standalone clients can be rehomed on heartbeat. A parked or isolated standalone
client may later adopt a nearby mapped group from live memory or recent
persisted zone state. When this happens, the tracker moves that zone's state,
replays relevant confirmations, and re-evaluates any owner state from the old
group.

### 3. Zone heartbeats

Client sends:

```json
{
  "type": "heartbeat",
  "seq": 17,
  "lat": 39.1,
  "lng": -121.1,
  "caltopoRttMs": 1750,
  "btrxActive": true
}
```

Server responds:

```json
{
  "type": "heartbeat_ack",
  "serverTime": 1710000005000,
  "mapId": "MAP1",
  "zoneId": "zone-alpha",
  "guid": "zone-alpha",
  "leaseSec": 45,
  "ownerLeaseExpireTs": 1710000050000,
  "clientSeq": 17
}
```

Effects:

- zone position, CalTopo RTT, and `lastSeenMs` are refreshed
- optional `btrxActive` updates the zone's in-memory BTRX presence flag;
  omitted or non-boolean values are treated as `false`. The flag is forced
  `false` while the effective coordination key is a `Standalone_*` group
- standalone zones may rehome to a better effective coordination map
- leases are extended for drones owned by this zone's `guid`
- `ownerLeaseExpireTs` reports the furthest lease expiry extended by this
  heartbeat, or `0` if no owner lease was extended
- all connected zones on affected maps receive `zone_update`
- heartbeat-driven `zone_update` is normally throttled to
  `R2C_HEARTBEAT_ZONE_UPDATE_SEC` (60 seconds). A `btrxActive` transition
  (`false` → `true` or `true` → `false`) forces an immediate `zone_update`
- a heartbeat that turns `btrxActive` on also replays recent
  `peer_btrx_lob_digest` messages to that zone

Idle clients may intentionally park their websocket when they have no active
drones, no owner leases, and no queued confirmation events. Parked clients
reconnect immediately before sending a new `first_sighting`, `sighting`,
`drone_lost`, or `drone_confirmed`.

Before closing an idle websocket, newer clients may send:

```json
{
  "type": "idle",
  "reason": "no_active_drones"
}
```

Effects:

- the tracker records the zone as `idle` instead of `online`
- the tracker retains the parked zone state as `idle` while it remains recent
- `btrxActive` is cleared, and any buffered LOB digest from that zone is dropped
- the client may then close the websocket to let Cloud Run stop servicing an
  active request

The `idle` message is backwards-compatible. Older trackers ignore the unknown
message type, and older clients ignore the new `hello_ack` advisory fields.

### 4. First sighting / owner claim

Client sends:

```json
{
  "type": "first_sighting",
  "mapId": "MAP1",
  "remoteId": "RID-123",
  "zoneId": "zone-alpha",
  "guid": "zone-alpha",
  "droneTs": 1710000001000,
  "distanceFromZoneM": 32.5,
  "mappedId": "1SAR7DJ"
}
```

Server broadcasts when ownership is assigned or changed:

```json
{
  "type": "owner_assigned",
  "remoteId": "RID-123",
  "ownerGuid": "zone-alpha",
  "ownerZoneId": "zone-alpha",
  "leaseSeq": 1,
  "leaseExpireTs": 1710000046000
}
```

Ownership is determined independently for each authenticated
`organizationId + effective mapId + remoteId`. The organization ID is an
internal server boundary and is not added to client protocol messages.

When multiple zones claim the same drone, the tracker chooses the better owner
using this ordering:

1. earlier `droneTs`
2. smaller `distanceFromZoneM`
3. non-empty `mappedId`
4. lexical `guid` tie-breaker

That final tie-breaker keeps full ties deterministic.

If the current owner came from an unexpired `drone_confirmed` event,
`first_sighting` does not steal ownership. Once that confirmation-sourced owner
lease expires, a later `first_sighting` can assign a new owner.

### 5. Sighting relay

Client sends ongoing sighting messages:

```json
{
  "type": "sighting",
  "mapId": "MAP1",
  "remoteId": "RID-123",
  "zoneId": "zone-bravo",
  "guid": "zone-bravo",
  "droneTs": 1710000003000,
  "lat": 39.3,
  "lng": -121.3,
  "altM": 120.0
}
```

If the sender is the current owner, the tracker refreshes that owner's lease
and does not echo the sighting.

If the sender is not the current owner, the tracker forwards the payload only to
the connected current owner as:

```json
{
  "type": "relay_sighting",
  "mapId": "MAP1",
  "remoteId": "RID-123",
  "zoneId": "zone-bravo",
  "guid": "zone-bravo",
  "fromZoneId": "zone-bravo",
  "droneTs": 1710000003000,
  "lat": 39.3,
  "lng": -121.3,
  "altM": 120.0
}
```

Notes:

- non-owner `sighting` messages do not refresh the owner lease; they prove drone
  activity, not owner app health
- RID2Caltopo throttles non-owner `sighting` sends per drone, currently to one
  update every three seconds by default
- if the owner zone is disconnected, the relay is skipped
- recent relay breadcrumbs are mirrored into SQL for troubleshooting

### 6. Drone confirmation broadcast and ownership

When an operator presses Save in the Drone Confirmation panel, the Android app
sends:

```json
{
  "type": "drone_confirmed",
  "mapId": "MAP1",
  "remoteId": "RID-123",
  "zoneId": "zone-alpha",
  "guid": "zone-alpha",
  "mappedId": "1SAR7DJ",
  "trackLabel": "1SAR7DJ",
  "org": "mySAR",
  "model": "Mavic 3",
  "ownerName": "Pilot"
}
```

The tracker:

- records and persists the confirmation event
- broadcasts `drone_confirmed` to every online zone on that effective map,
  including the sender
- assigns the confirming zone as the owner
- broadcasts `owner_assigned` for the confirmation-sourced owner

The broadcast event includes tracker-populated fields such as
`confirmedByGuid`, `confirmedAtMs`, and `confirmationEventId`.

Clients treat the `remoteId` as already handled only for the current active
tracker flight, so they dismiss any matching active confirmation panel without
suppressing prompts for later flights.

Confirmation events are retained for replay to late joiners, deduped by remote
ID and event identity, and loaded from persisted state after tracker restart
when the confirming zone is still active. They are forgotten when the owner
sends `drone_lost`, when the confirming zone disconnects, or when the retention
window expires.

### 7. Ownership release and expiry

There are four ways an owner stops owning a drone:

1. the owner sends `drone_lost`
2. the owner stops sending heartbeat or owner-originated sighting updates and
   the lease expires
3. another zone later wins a fresh `first_sighting` comparison
4. a confirmation-sourced owner disconnects, which clears that confirmation and
   emits owner expiry immediately

Explicit release:

```json
{
  "type": "drone_lost",
  "mapId": "MAP1",
  "remoteId": "RID-123",
  "zoneId": "zone-alpha",
  "guid": "zone-alpha"
}
```

Server broadcast:

```json
{
  "type": "owner_expired",
  "remoteId": "RID-123",
  "prevOwnerGuid": "zone-alpha"
}
```

Important behavior:

- only the current owner zone can release ownership with `drone_lost`
- a websocket disconnect marks a zone offline immediately
- normal first-sighting owners are retained until the lease expires
- confirmation-sourced owners are cleared immediately when the confirming zone
  disconnects
- heartbeat is a backup lease signal while an owner is connected but not sending
  accepted owner telemetry; standby clients should park instead of heartbeating
  forever

### 8. Bounded managed-video and recording exchanges

Managed-video control shares this authenticated websocket but does not change
drone ownership. Every durable request has an `expiresAt` deadline and every
request ID is idempotent across reconnect replay.

| Tracker request | R2C response | Unanswered resolution |
| --- | --- | --- |
| `video_stream_request` | preflight answer/result, then `video_stream_decision` | `pending`, `probing`, or `awaiting_approval` becomes `expired` after 60 seconds |
| `video_preflight_offer` | `video_preflight_answer` and `video_preflight_result` | the enclosing video request expires; stored SDP and ICE credentials are deleted |
| `video_media_offer` | `video_media_answer` | the browser stops after its 20-second signaling deadline; the enclosing authorization remains bounded |
| `recording_download_request` | `recording_download_decision` or an authenticated upload | `awaiting_approval` becomes `expired` after 60 seconds |
| `video_thumbnail_preview` | none | the preview lease ends after the supplied bounded `ttlSec` |

An approved video decision starts a separate ten-minute media authorization;
the 60-second human-response deadline is not reused as the playback lifetime.
An approved recording transfer receives a separate 15-minute upload window.
Terminal, expired, declined, unavailable, redirected, and stopped requests are
not replayed after reconnect.

The first authoritative `video_stream_advertisement` after each R2C websocket
connect reconciles the complete device inventory and emits one stream-change
notification even when the preceding 45-second presence lease has not expired.
This is the missed-event repair boundary. Focused browser pages reconcile once
in response; unfocused pages keep no passive tracker connection and reconcile
once when focus returns. No periodic catalog poll is required.

Advertisements, decisions, answers, unavailable reports, and termination
reports receive explicit `*_ack` messages. Cancellation and thumbnail-preview
messages are one-way: their durable terminal state or bounded lease is the
resolution, so an additional acknowledgement would add no authority.

## Zone status broadcasts

## Advisory peer traffic (shadow rollout)

Clients may send a short-lived aircraft position independently of the ownership
protocol:

```json
{
  "type": "traffic_position",
  "remoteId": "1581F6Z9C24BH0036EJL",
  "mappedId": "1SAR7DJ",
  "source": "sei",
  "sourceEpoch": "stream-session-uuid",
  "seq": 42,
  "sampleTs": 1787539200123,
  "lat": 39.1234,
  "lng": -121.1234,
  "altM": 412.5,
  "altSampleTs": 1787539200123,
  "flightEpoch": "per-flight-uuid",
  "altCalibrationState": "locked",
  "mslAltM": 1845.2,
  "mslAltSampleTs": 1787539200123,
  "altCorrectionM": 1432.7,
  "altCalibrationTs": 1787539150000,
  "demSource": "usgs-geotiff-local-1m",
  "demResolutionM": 1.0,
  "padFt": 100.0,
  "headingDeg": 87.0
}
```

The tracker derives the organization, map, and source zone from the authenticated
connection, stamps `receivedTs`, changes the type to `peer_traffic_position`, and
fans the report out to other online zones on that effective map. Reports are held
in memory for at most 30 seconds for reconnect replay; they are not persisted and
never assign or refresh ownership.

Fan-out is spatially bounded: a report is delivered only when the aircraft is
within one statute mile (1,609.344 meters) of the receiving R2C device's latest
reported position. A receiver without a usable position is ineligible. The same
rule applies to reconnect replay. This leaves one aircraft-to-tracker uplink per
source while avoiding incident-wide delivery to distant search segments.

`sourceEpoch + seq` suppresses reordering within a producer session. Receivers
must calculate both source age (`now - sampleTs`) and local receive age. During
the shadow gate, receivers log these values only. A later map gate may display
age-qualified reports, but a stale report must never drive a proximity alert.
`altSampleTs` is evaluated independently because a fresh SEI horizontal position
may carry either a freshly validated SEI relative-up value or the last RID
altitude. The latter must not be treated as a fresh elevation.

### Confirmation-anchored MSL altitude shadow

The R2C device that locally confirms and owns a drone may lock one altitude
correction for that flight while the drone is still on the ground:

```
correctionM = takeoffDemMslM - droneReportedGroundAltM
mslAltM = droneReportedAltM + correctionM
```

For DJI SEI, the clients first validate `relativeUpM` against RID during the
overlap window. Once validated for the current stream epoch, they express it in
the same raw flight datum as the confirmation sample:

```
droneReportedAltM = droneReportedGroundAltM + relativeUpM
mslAltM = takeoffDemMslM + relativeUpM
```

That makes both `sampleTs` and `mslAltSampleTs` fresh from SEI after RID range is
lost. If vertical validation or the flight calibration is unavailable, the
client retains the independent, potentially older RID altitude timestamp and
does not claim a normalized MSL value.

`flightEpoch` identifies that flight independently of the producer/session
`sourceEpoch`. `altCalibrationState` is `unconfirmed`, `pending`, `locked`, or
`unavailable`. Only a `locked` calibration from the tracker-confirmed owner is
allowed to retain `mslAltM`; the tracker strips normalized altitude supplied by
another observer. A new flight requires a new correction. Raw `altM` remains in
the shadow message for diagnosis, and `mslAltSampleTs` remains independent of the
horizontal sample timestamp.

This remains advisory data: neither raw nor normalized peer altitude currently
renders a map aircraft or participates in proximity alerts.

### Adaptive cadence shadow

Clients report their locally configured proximity-alert distance as `padFt`.
The tracker selects a rate from the nearest different aircraft using the more
conservative (larger) PAD for that pair:

| Nearest-aircraft separation | `shadowIntervalMs` |
| --- | ---: |
| up to 5 x PAD | 1000 |
| up to 10 x PAD | 2000 |
| up to 20 x PAD | 4000 |
| up to 40 x PAD | 8000 |
| farther or undiscovered | 16000 |

`incidentPadFt` records the smallest active reported PAD for incident-policy
evaluation, while `shadowSchedulingPadFt` records the conservative pair value
used for cadence. The tracker returns the selected values to the producer as a
`traffic_schedule` message tied to the producer's `remoteId`, `source`,
`sourceEpoch`, and `seq`. A matching client applies `shadowIntervalMs` to later
shadow reports, bounded to 1-16 seconds. A missing, stale-session, or malformed
schedule leaves the safe one-second default in place; 16 seconds is the
far-field discovery pulse. This still changes only advisory transport cadence,
not map display or proximity-alert behavior.

## BTRX line-of-bearing relay

BTRX-equipped zones may share compact lines of bearing so peer tablets can
cross-fix the same `srcId`. The tracker relays validated digests only; it does
not triangulate, classify searchers, persist LOBs, or accept raw BLE addresses.

BTRX coordination is limited to real CalTopo incident maps. `Standalone_*`
proximity groups ignore `btrxActive` and do not accept, store, replay, or fan
out `btrx_lob_digest`. A standalone client that has adopted a nearby mapped
incident key is on that real map and may participate.

`btrxActive` is stored on the live websocket connection only. It is not written
to `r2c_zone_state`. `zone_update.zones[]` reports `btrxActive: true` only when
the zone is online, the connection flag is set, and the effective map is a real
CalTopo incident map. Disconnect and `idle` clear the flag.

Client sends:

```json
{
  "type": "btrx_lob_digest",
  "v": 1,
  "mapId": "MAP1",
  "zoneId": "zone-alpha",
  "guid": "zone-alpha",
  "sourceEpoch": "btrx-session-uuid",
  "seq": 42,
  "sampleTs": 1798412400000,
  "drone": "1sar7DjMtrc4td",
  "lobs": [
    {
      "srcId": 50203,
      "lat": 38.123456,
      "lng": -122.654321,
      "brg": 137.5,
      "hw": 12.0,
      "ts": 1798412398500,
      "rssi": -78,
      "rng": 180,
      "co": 76,
      "cls": 1,
      "tier": 1
    }
  ],
  "ownSrcIds": [1201, 3344]
}
```

| Field | Required | Meaning |
| --- | --- | --- |
| `v` | yes | Schema version `1` |
| `sourceEpoch` | yes | Per-process producer epoch, at most 64 characters |
| `seq` | yes | Monotonic integer within that epoch |
| `sampleTs` | yes | Digest build time in epoch milliseconds; rejected if more than 60 seconds ahead of tracker time |
| `drone` | no | Steering designator, at most 64 characters |
| `lobs` | yes | At most 12 entries; may be empty when only `ownSrcIds` is sent |
| `lobs[].srcId` | yes | Firmware `src_id`, `1..65535` |
| `lobs[].lat`, `lng` | yes | Ray apex |
| `lobs[].brg` | yes | True bearing in `[0, 360)` |
| `lobs[].hw` | yes | Half-width in degrees, `(0, 90]` |
| `lobs[].ts` | yes | Ray time in epoch milliseconds |
| `lobs[].rssi` | no | Last RSSI in dBm, `-127..0` |
| `lobs[].rng` | no | Range in meters, `1..5000` |
| `lobs[].co` | no | Company ID, `0..65535` |
| `lobs[].cls` | no | Device class, `0..6` |
| `lobs[].tier` | no | Sender tier `1` or `2`, advisory only |
| `ownSrcIds` | no | At most 16 confirmed own-aircraft `srcId`s |

The tracker derives organization, effective map, and `fromZoneId` from the
authenticated websocket, ignores client-supplied `zoneId`/`guid`/`mapId` for
routing, stamps `receivedTs`, and fans the digest out as
`peer_btrx_lob_digest`. Invalid LOB entries are dropped individually. The
message is rejected when the envelope is invalid, the sender is not currently
`btrxActive`, or the sender exceeds one accepted digest per 2 seconds.

```json
{
  "type": "peer_btrx_lob_digest",
  "v": 1,
  "mapId": "MAP1",
  "fromZoneId": "zone-alpha",
  "sourceEpoch": "btrx-session-uuid",
  "seq": 42,
  "sampleTs": 1798412400000,
  "receivedTs": 1798412400123,
  "drone": "1sar7DjMtrc4td",
  "lobs": [
    {
      "srcId": 50203,
      "lat": 38.123456,
      "lng": -122.654321,
      "brg": 137.5,
      "hw": 12.0,
      "ts": 1798412398500,
      "rssi": -78,
      "rng": 180,
      "co": 76,
      "cls": 1,
      "tier": 1
    }
  ],
  "ownSrcIds": [1201, 3344]
}
```

Fan-out goes to other online zones on the same organization and effective map
that currently report `btrxActive`. Unlike advisory aircraft traffic, LOB
relay is not spatially filtered: tablets at separate launch sites can be more
than a mile apart. Digests are held in memory for at most 30 seconds for
reconnect and late-join replay, then discarded. `sourceEpoch + seq` suppresses
reordered or duplicate digests from the same producer. Tracker logs record
counts only, never coordinates.

Older trackers ignore the unknown `btrx_lob_digest` type. Clients should send
digests only when a peer in `zone_update` reports `btrxActive`, which older
trackers never emit.

Every zone on a map receives `zone_update` payloads like:

```json
{
  "type": "zone_update",
  "zones": [
    {
      "zoneId": "zone-alpha",
      "guid": "zone-alpha",
      "name": "Alpha",
      "lat": 39.1,
      "lng": -121.1,
      "caltopoRttMs": 1800,
      "lastSeenMs": 1710000005000,
      "online": true,
      "btrxActive": false
    }
  ]
}
```

This is the server's current view of map membership, not a durable audit log.
`btrxActive` is true only while that zone is online, its live connection
currently reports an active BTRX scan, and the effective map is a real CalTopo
incident map. Older clients can ignore the field.

## Persistence model

The tracker mirrors live coordination state into SQL. Every table includes the
server-derived `organization_id`; every replay, update, and delete query uses it
with the effective map key:

- `r2c_zone_state`: active/recent zone presence, reported map, and coordination
  mode
- `r2c_drone_owner_state`: active owner leases
- `r2c_drone_confirmation_state`: recent Drone Confirmation Save events for
  replay and restart continuity
- `r2c_recent_sighting`: recent relayed sightings for debugging

Existing rows created before organization scoping migrate to a dedicated legacy
namespace for controlled data migration. No public coordination endpoint can
read or write that namespace.

Live routing still happens in memory. Persisted state exists so a process
restart does not fully erase recent coordination context.

## Robustness test matrix

To keep releases honest, treat the flow as four separable slices.

### 1. Deterministic ownership

Verify that owner assignment is stable across:

- earlier-vs-later `droneTs`
- equal timestamp but different distance
- equal timestamp and distance but only one zone has `mappedId`
- full ties resolved by lexical `guid`
- same `remoteId` claimed on different maps
- the same `mapId` and `remoteId` used by different organizations
- active confirmation-sourced owner resisting a later `first_sighting`

### 2. Lease continuity

Verify:

- owner heartbeat extends only that owner's leases
- owner-originated `sighting` extends only that owner's lease
- non-owner relayed `sighting` does not extend the owner lease
- disconnect marks zone offline
- normal first-sighting owners expire by lease timeout
- confirmation-sourced owners expire on confirming-zone disconnect
- non-owner `drone_lost` does not clear ownership

### 3. Relay correctness

Verify:

- only non-owner sightings are forwarded
- relay goes only to the current owner
- relay is skipped if the owner is disconnected
- recent sightings are recorded for diagnostics

### 4. Confirmation replay

Verify:

- `drone_confirmed` broadcasts to all online zones on the effective map
- Save-driven confirmation also broadcasts `owner_assigned`
- late joiners receive recent confirmations
- confirmation replay does not cross maps except through standalone rehome
- `drone_lost` and confirming-zone disconnect clear replay state

## Operational guidance for 2-6 zones

For the deployment size this protocol targets, the main failure modes to protect
against are consistency problems:

- two zones claiming the same drone differently
- a stale owner holding a lease after disconnect
- a non-owner accidentally writing to CalTopo
- parked or reconnected clients missing a confirmation
- standalone clients unintentionally sharing or failing to share a coordination
  group

The best release gate is a compact deterministic test suite around those cases
plus this single operator-readable protocol document.
