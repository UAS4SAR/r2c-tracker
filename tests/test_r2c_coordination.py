from runtime_io import WebSocketWriter
import asyncio
import json
import math
import pathlib
import re
import types
import unittest
from datetime import datetime, timezone
from typing import Optional

UTC = timezone.utc


def load_coordination_classes():
    main_path = pathlib.Path(__file__).resolve().parents[1] / "main.py"
    source = main_path.read_text()
    start = source.index("class R2CZoneConnection:")
    end = source.index("\nr2c_hub = R2CCoordinationHub()")
    snippet = source[start:end]
    manager_broadcasts = []

    logger = types.SimpleNamespace(
        info=lambda *args, **kwargs: None,
        debug=lambda *args, **kwargs: None,
        warning=lambda *args, **kwargs: None,
        exception=lambda *args, **kwargs: None,
    )

    async def _broadcast(*args, **kwargs):
        manager_broadcasts.append((args, kwargs))

    manager = types.SimpleNamespace(broadcast=_broadcast)

    class FakeVideoIceServerProvider:
        async def get_ice_servers(self, custom_identifier=""):
            self.custom_identifier = custom_identifier
            return [{
                "urls": ["turns:turn.example.test:443?transport=tcp"],
                "username": "short-lived-user",
                "credential": "short-lived-password",
            }]

    namespace = {
        "asyncio": asyncio,
        "WebSocketWriter": WebSocketWriter,
        "json": json,
        "math": math,
        "re": re,
        "Optional": Optional,
        "UTC": UTC,
        "datetime": datetime,
        "WebSocket": type("WebSocket", (), {}),
        "LEGACY_COORDINATION_ORGANIZATION_ID": "legacy",
        "logger": logger,
        "manager": manager,
        "video_ice_server_provider": FakeVideoIceServerProvider(),
        "R2C_HEARTBEAT_SEC": 15,
        "R2C_LEASE_SEC": 45,
        "R2C_HEARTBEAT_ZONE_UPDATE_SEC": 60,
        "R2C_IDLE_PARK_SEC": 30,
        "R2C_RECOMMENDED_APP_VERSION_CODE": 77,
        "R2C_UPDATE_URL": "https://example.org/r2c",
        "R2C_RECOMMENDED_IOS_APP_BUILD_NUMBER": 12,
        "R2C_IOS_UPDATE_URL": "https://example.org/r2c-ios",
        "R2C_SWEEP_SEC": 15,
        "control_plane_store": None,
    }
    exec(snippet, namespace)
    return namespace["R2CZoneConnection"], namespace["R2CCoordinationHub"], manager_broadcasts


_, BaseHub, MANAGER_BROADCASTS = load_coordination_classes()
R2C_LEASE_SEC = 45


def load_token_helpers():
    main_path = pathlib.Path(__file__).resolve().parents[1] / "main.py"
    source = main_path.read_text()
    start = source.index("def _mask_token(")
    end = source.index("\nR2C_SWEEP_SEC =")
    snippet = source[start:end]
    namespace = {
        "Optional": Optional,
    }
    exec(snippet, namespace)
    return namespace["_normalize_tracker_token"]


normalize_tracker_token = load_token_helpers()


class FakeWebSocket:
    def __init__(self):
        self.accepted = False
        self.sent_texts = []

    async def accept(self):
        self.accepted = True

    async def send_text(self, text: str):
        self.sent_texts.append(text)


class LegacyScopedDict(dict):
    def __init__(self, key_kind):
        super().__init__()
        self.key_kind = key_kind

    def _key(self, key):
        if self.key_kind == "map" and isinstance(key, str):
            return ("legacy", key)
        if self.key_kind == "owner" and isinstance(key, tuple) and len(key) == 2:
            return ("legacy", *key)
        return key

    def __getitem__(self, key):
        return super().__getitem__(self._key(key))

    def get(self, key, default=None):
        return super().get(self._key(key), default)

    def __contains__(self, key):
        return super().__contains__(self._key(key))


class TestHub(BaseHub):
    def __init__(self, confirmation_store=None, zone_store=None):
        super().__init__()
        self._zones_by_map = LegacyScopedDict("map")
        self._owners = LegacyScopedDict("owner")
        self._confirmed_drones_by_map = LegacyScopedDict("map")
        self.zone_state_updates = []
        self.zone_state_deletes = []
        self.owner_state_updates = []
        self.owner_state_deletes = []
        self.persisted_mapped_map_id = None
        self.confirmation_store = confirmation_store if confirmation_store is not None else {}
        self.zone_store = zone_store if zone_store is not None else {}

    async def _load_state(self):
        return

    async def _upsert_zone_state(self, *args, **kwargs):
        self.zone_state_updates.append((args[1:], kwargs))
        if len(args) >= 12:
            _, map_id, zone_id, guid, name, lat, lng, caltopo_rtt_ms, online, last_seen_ms, reported_map_id, coordination_mode = args[:12]
            connection_state = args[12] if len(args) >= 13 else ("online" if online else "disconnected")
            app_version = args[13] if len(args) >= 14 else ""
            app_version_code = args[14] if len(args) >= 15 else 0
            self.zone_store[(map_id, zone_id)] = {
                "mapId": map_id,
                "zoneId": zone_id,
                "guid": guid,
                "name": name,
                "appVersion": app_version,
                "appVersionCode": app_version_code,
                "lat": lat,
                "lng": lng,
                "caltopoRttMs": caltopo_rtt_ms,
                "online": online,
                "lastSeenMs": last_seen_ms,
                "reportedMapId": reported_map_id,
                "coordinationMode": coordination_mode,
                "connectionState": connection_state,
            }
        return

    async def _delete_zone_state(self, *args, **kwargs):
        self.zone_state_deletes.append((args[1:], kwargs))
        if len(args) >= 3:
            self.zone_store.pop((args[1], args[2]), None)
        return

    async def _delete_stale_zones(self, *args, **kwargs):
        return

    async def _upsert_owner_state(self, *args, **kwargs):
        self.owner_state_updates.append((args[1:], kwargs))
        return

    async def _delete_owner_state(self, *args, **kwargs):
        self.owner_state_deletes.append((args[1:], kwargs))
        return

    async def _upsert_confirmation_state(self, organization_id, map_id, event, confirmed_at_ms):
        stored = dict(event)
        stored["confirmedAtMs"] = confirmed_at_ms
        self.confirmation_store[(map_id, event["remoteId"])] = stored

    async def _persist_claim_state(self, organization_id, map_id, event, confirmed_at_ms, owner):
        await self._upsert_confirmation_state(organization_id, map_id, event, confirmed_at_ms)
        await self._upsert_owner_state(organization_id, map_id, event["remoteId"], owner)
        return True

    async def _delete_confirmation_state(self, organization_id, map_id, remote_id):
        self.confirmation_store.pop((map_id, remote_id), None)

    async def _delete_confirmation_state_for_zone(self, organization_id, map_id, guid, zone_id):
        for (stored_map_id, remote_id), event in list(self.confirmation_store.items()):
            confirmed_by_guid = event.get("confirmedByGuid") or event.get("guid") or ""
            event_zone_id = event.get("zoneId") or ""
            if stored_map_id == map_id and ((guid and confirmed_by_guid == guid) or (zone_id and event_zone_id == zone_id)):
                self.confirmation_store.pop((stored_map_id, remote_id), None)

    async def _load_recent_confirmation_events(self, organization_id, map_id, now_ms):
        cutoff_ms = now_ms - self.CONFIRMATION_RETENTION_MS
        recent_zone_cutoff_ms = now_ms - (R2C_LEASE_SEC * 1000)
        active_zone_keys = set()
        for (stored_map_id, _), zone in self.zone_store.items():
            if stored_map_id != map_id or not zone.get("online"):
                continue
            if int(zone.get("lastSeenMs", 0) or 0) < recent_zone_cutoff_ms:
                continue
            active_zone_keys.add(zone.get("zoneId") or "")
            active_zone_keys.add(zone.get("guid") or "")
        return [
            dict(event)
            for (stored_map_id, _), event in self.confirmation_store.items()
            if stored_map_id == map_id and int(event.get("confirmedAtMs", 0) or 0) >= cutoff_ms
            and any(
                key and key in active_zone_keys
                for key in (
                    event.get("confirmedByGuid") or "",
                    event.get("guid") or "",
                    event.get("zoneId") or "",
                )
            )
        ]

    async def _record_sighting(self, *args, **kwargs):
        return

    async def _resolve_persisted_mapped_coordination_map_id(self, *args, **kwargs):
        return self.persisted_mapped_map_id


class R2CCoordinationHubTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        MANAGER_BROADCASTS.clear()
        self.hub = TestHub()
        self.ws_alpha = FakeWebSocket()
        self.ws_bravo = FakeWebSocket()
        await self.hub.connect(self.ws_alpha)
        await self.hub.connect(self.ws_bravo)
        await self.hub.handle_message(self.ws_alpha, {
            "type": "hello",
            "mapId": "MAP1",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "name": "Alpha",
            "appVersion": "1.5.5(77)",
            "appVersionCode": 77,
            "lat": 39.1,
            "lng": -121.1
        })
        await self.hub.handle_message(self.ws_bravo, {
            "type": "hello",
            "mapId": "MAP1",
            "zoneId": "zone-bravo",
            "guid": "zone-bravo",
            "name": "Bravo",
            "appVersion": "1.5.4(76)",
            "appVersionCode": 76,
            "lat": 39.2,
            "lng": -121.2
        })

    async def test_media_offer_includes_short_lived_ice_servers(self):
        self.hub._connections_by_device_credential_id["device-1"] = (
            types.SimpleNamespace(websocket=self.ws_alpha)
        )
        exchange = types.SimpleNamespace(
            request_id="request-1",
            organization_id="organization-1",
            device_credential_id="device-1",
            stream_session_id="stream-1",
            browser_offer_sdp="v=0\r\n",
            expires_at=datetime(2026, 7, 31, 22, 0, tzinfo=UTC),
        )

        delivered = await self.hub.send_video_media_offer(exchange)

        self.assertTrue(delivered)
        payload = json.loads(self.ws_alpha.sent_texts[-1])
        self.assertEqual("video_media_offer", payload["type"])
        self.assertEqual("request-1", payload["requestId"])
        self.assertEqual(
            "turns:turn.example.test:443?transport=tcp",
            payload["iceServers"][0]["urls"][0],
        )
        self.assertEqual(
            "short-lived-password",
            payload["iceServers"][0]["credential"],
        )
        self.assertEqual(
            "organization:organization-1",
            self.hub.send_video_media_offer.__globals__[
                "video_ice_server_provider"
            ].custom_identifier,
        )

    async def test_video_stream_request_is_delivered_to_online_tablet(self):
        self.hub._connections_by_device_credential_id["device-1"] = (
            types.SimpleNamespace(websocket=self.ws_alpha)
        )
        expires_at = datetime(2026, 7, 31, 22, 0, tzinfo=UTC)

        delivered = await self.hub.send_video_stream_request(
            device_credential_id="device-1",
            request_id="request-1",
            requester_email="viewer@example.test",
            stream_session_id="stream-1",
            incident_name="Training",
            drone_designator="NCS1",
            source_width=1920,
            source_height=1080,
            source_fps=30.0,
            source_bitrate_bps=4_000_000,
            source_codec="h264",
            remote_control_enabled=False,
            expires_at=expires_at,
        )

        self.assertTrue(delivered)
        payload = json.loads(self.ws_alpha.sent_texts[-1])
        self.assertEqual("video_stream_request", payload["type"])
        self.assertEqual("request-1", payload["requestId"])
        self.assertEqual("stream-1", payload["streamSessionId"])
        self.assertEqual("viewer@example.test", payload["requesterEmail"])
        self.assertTrue(payload["consentRequired"])
        self.assertEqual(expires_at.isoformat(), payload["expiresAt"])

    async def test_thumbnail_preview_lease_is_bounded_and_device_scoped(self):
        self.hub._connections_by_device_credential_id["device-1"] = (
            types.SimpleNamespace(websocket=self.ws_alpha)
        )

        delivered = await self.hub.send_video_thumbnail_preview(
            device_credential_id="device-1",
            ttl_seconds=300,
        )

        self.assertTrue(delivered)
        payload = json.loads(self.ws_alpha.sent_texts[-1])
        self.assertEqual("video_thumbnail_preview", payload["type"])
        self.assertEqual(60, payload["ttlSec"])
        self.assertFalse(await self.hub.send_video_thumbnail_preview(
            device_credential_id="device-2",
            ttl_seconds=25,
        ))

    async def test_device_reconnect_close_restores_still_live_connection(self):
        credential = types.SimpleNamespace(id="device-1")
        original = FakeWebSocket()
        replacement = FakeWebSocket()
        await self.hub.connect(original, credential)
        await self.hub.connect(replacement, credential)

        await self.hub.disconnect(replacement)

        self.assertIs(
            original,
            self.hub._connections_by_device_credential_id[
                "device-1"
            ].websocket,
        )

    async def test_same_map_and_remote_id_are_isolated_by_organization(self):
        hub = TestHub()
        org_a_socket = FakeWebSocket()
        org_b_socket = FakeWebSocket()
        await hub.connect(
            org_a_socket,
            types.SimpleNamespace(id="device-a", organization_id="org-a"),
        )
        await hub.connect(
            org_b_socket,
            types.SimpleNamespace(id="device-b", organization_id="org-b"),
        )
        for websocket, zone_id in (
            (org_a_socket, "zone-a"),
            (org_b_socket, "zone-b"),
        ):
            await hub.handle_message(websocket, {
                "type": "hello",
                "mapId": "SHARED-MAP",
                "zoneId": zone_id,
                "guid": zone_id,
                "name": zone_id,
                "lat": 39.1,
                "lng": -121.1,
            })

        org_a_socket.sent_texts.clear()
        org_b_socket.sent_texts.clear()
        await hub.broadcast_zone_update("org-a", "SHARED-MAP")
        await hub.broadcast_zone_update("org-b", "SHARED-MAP")
        org_a_zones = json.loads(org_a_socket.sent_texts[-1])["zones"]
        org_b_zones = json.loads(org_b_socket.sent_texts[-1])["zones"]
        self.assertEqual(["zone-a"], [zone["zoneId"] for zone in org_a_zones])
        self.assertEqual(["zone-b"], [zone["zoneId"] for zone in org_b_zones])

        for websocket, zone_id, drone_ts in (
            (org_a_socket, "zone-a", 2000),
            (org_b_socket, "zone-b", 1000),
        ):
            await hub.handle_message(websocket, {
                "type": "first_sighting",
                "mapId": "SHARED-MAP",
                "remoteId": "SHARED-RID",
                "zoneId": zone_id,
                "guid": zone_id,
                "droneTs": drone_ts,
                "distanceFromZoneM": 10.0,
            })
        self.assertEqual(
            "zone-a",
            hub._owners[("org-a", "SHARED-MAP", "SHARED-RID")]["owner_guid"],
        )
        self.assertEqual(
            "zone-b",
            hub._owners[("org-b", "SHARED-MAP", "SHARED-RID")]["owner_guid"],
        )

    async def test_standalone_proximity_does_not_cross_organizations(self):
        hub = TestHub()
        sockets = []
        for organization_id, zone_id in (("org-a", "zone-a"), ("org-b", "zone-b")):
            websocket = FakeWebSocket()
            sockets.append(websocket)
            await hub.connect(
                websocket,
                types.SimpleNamespace(
                    id=f"device-{zone_id}",
                    organization_id=organization_id,
                ),
            )
            await hub.handle_message(websocket, {
                "type": "hello",
                "mapId": "",
                "zoneId": zone_id,
                "guid": zone_id,
                "lat": 39.15306,
                "lng": -121.13296,
            })

        self.assertEqual("Standalone_zone-a", hub._connections[sockets[0]].map_id)
        self.assertEqual("Standalone_zone-b", hub._connections[sockets[1]].map_id)

    async def test_video_delivery_finds_orphaned_live_device_connection(self):
        credential = types.SimpleNamespace(id="device-1")
        websocket = FakeWebSocket()
        await self.hub.connect(websocket, credential)
        self.hub._connections_by_device_credential_id.pop("device-1")
        exchange = types.SimpleNamespace(
            request_id="request-1",
            organization_id="organization-1",
            device_credential_id="device-1",
            browser_offer_sdp="v=0\r\n",
            expires_at=datetime(2026, 7, 31, 22, 0, tzinfo=UTC),
        )

        delivered = await self.hub.send_video_preflight_offer(exchange)

        self.assertTrue(delivered)
        self.assertEqual(
            "video_preflight_offer",
            json.loads(websocket.sent_texts[-1])["type"],
        )

    async def test_first_sighting_prefers_earlier_detection_then_distance(self):
        await self.hub.handle_message(self.ws_bravo, {
            "type": "first_sighting",
            "mapId": "MAP1",
            "remoteId": "DRONE1",
            "zoneId": "zone-bravo",
            "guid": "zone-bravo",
            "droneTs": 2000,
            "distanceFromZoneM": 25.0,
            "mappedId": ""
        })
        await self.hub.handle_message(self.ws_alpha, {
            "type": "first_sighting",
            "mapId": "MAP1",
            "remoteId": "DRONE1",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "droneTs": 1000,
            "distanceFromZoneM": 100.0,
            "mappedId": ""
        })

        owner = self.hub._owners[("MAP1", "DRONE1")]
        self.assertEqual("zone-alpha", owner["owner_guid"])

    async def test_nearby_standalone_instances_share_coordination_group(self):
        self.ws_alpha.sent_texts.clear()
        self.ws_bravo.sent_texts.clear()

        await self.hub.handle_message(self.ws_alpha, {
            "type": "hello",
            "mapId": "",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "name": "Alpha",
            "lat": 39.15306,
            "lng": -121.13296,
        })
        await self.hub.handle_message(self.ws_bravo, {
            "type": "hello",
            "mapId": "profile:home-default:incident:Training:op:1",
            "zoneId": "zone-bravo",
            "guid": "zone-bravo",
            "name": "Bravo",
            "lat": 39.15307,
            "lng": -121.13298,
        })

        alpha_map_id = self.hub._connections[self.ws_alpha].map_id
        bravo_map_id = self.hub._connections[self.ws_bravo].map_id
        self.assertEqual(alpha_map_id, bravo_map_id)
        self.assertTrue(alpha_map_id.startswith("Standalone_"))
        self.assertNotIn("Training", alpha_map_id)
        self.assertEqual("standalone", self.hub._connections[self.ws_alpha].coordination_mode)

        await self.hub.handle_message(self.ws_alpha, {
            "type": "first_sighting",
            "mapId": "",
            "remoteId": "RID-STANDALONE",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "droneTs": 2000,
            "distanceFromZoneM": 25.0,
            "mappedId": "",
        })
        await self.hub.handle_message(self.ws_bravo, {
            "type": "first_sighting",
            "mapId": "profile:home-default:incident:Other:op:9",
            "remoteId": "RID-STANDALONE",
            "zoneId": "zone-bravo",
            "guid": "zone-bravo",
            "droneTs": 1000,
            "distanceFromZoneM": 40.0,
            "mappedId": "",
        })

        owner = self.hub._owners[(alpha_map_id, "RID-STANDALONE")]
        self.assertEqual("zone-bravo", owner["owner_guid"])

    async def test_nearby_standalone_instance_joins_real_map_group(self):
        ws_charlie = FakeWebSocket()
        await self.hub.connect(ws_charlie)

        await self.hub.handle_message(ws_charlie, {
            "type": "hello",
            "mapId": "",
            "zoneId": "zone-charlie",
            "guid": "zone-charlie",
            "name": "Charlie",
            "lat": 39.1001,
            "lng": -121.1001,
        })

        self.assertEqual("MAP1", self.hub._connections[ws_charlie].map_id)
        self.assertEqual("standalone", self.hub._connections[ws_charlie].coordination_mode)
        self.assertEqual("map", self.hub._connections[self.ws_alpha].coordination_mode)

        await self.hub.handle_message(self.ws_alpha, {
            "type": "first_sighting",
            "mapId": "MAP1",
            "remoteId": "RID-FORGOT-MAP",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "droneTs": 2000,
            "distanceFromZoneM": 50.0,
            "mappedId": "",
        })
        await self.hub.handle_message(ws_charlie, {
            "type": "first_sighting",
            "mapId": "",
            "remoteId": "RID-FORGOT-MAP",
            "zoneId": "zone-charlie",
            "guid": "zone-charlie",
            "droneTs": 1000,
            "distanceFromZoneM": 75.0,
            "mappedId": "",
        })

        self.assertEqual("zone-charlie", self.hub._owners[("MAP1", "RID-FORGOT-MAP")]["owner_guid"])

    async def test_standalone_rehomes_to_map_when_mapped_peer_appears_later(self):
        ws_charlie = FakeWebSocket()
        await self.hub.connect(ws_charlie)

        await self.hub.handle_message(ws_charlie, {
            "type": "hello",
            "mapId": "",
            "zoneId": "zone-charlie",
            "guid": "zone-charlie",
            "name": "Charlie",
            "lat": 40.0,
            "lng": -122.0,
        })
        standalone_map_id = self.hub._connections[ws_charlie].map_id
        self.assertTrue(standalone_map_id.startswith("Standalone_"))

        await self.hub.handle_message(self.ws_alpha, {
            "type": "hello",
            "mapId": "MAP-LATE",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "name": "Alpha",
            "lat": 40.0001,
            "lng": -122.0001,
        })
        await self.hub.handle_message(ws_charlie, {
            "type": "heartbeat",
            "seq": 2,
            "lat": 40.0002,
            "lng": -122.0002,
        })

        self.assertEqual("MAP-LATE", self.hub._connections[ws_charlie].map_id)
        self.assertNotIn(standalone_map_id, self.hub._zones_by_map)
        self.assertIn(((standalone_map_id, "zone-charlie"), {}), self.hub.zone_state_deletes)
        self.assertIn("zone-charlie", self.hub._zones_by_map["MAP-LATE"])

    async def test_standalone_rehomes_to_persisted_map_anchor(self):
        ws_charlie = FakeWebSocket()
        await self.hub.connect(ws_charlie)

        await self.hub.handle_message(ws_charlie, {
            "type": "hello",
            "mapId": "",
            "zoneId": "zone-charlie",
            "guid": "zone-charlie",
            "name": "Charlie",
            "lat": 39.15307,
            "lng": -121.13294,
        })
        standalone_map_id = self.hub._connections[ws_charlie].map_id
        self.hub.persisted_mapped_map_id = "4J0LF02"

        await self.hub.handle_message(ws_charlie, {
            "type": "heartbeat",
            "seq": 3,
            "lat": 39.15307,
            "lng": -121.13294,
        })

        self.assertEqual("4J0LF02", self.hub._connections[ws_charlie].map_id)
        self.assertIn(((standalone_map_id, "zone-charlie"), {}), self.hub.zone_state_deletes)

    async def test_drone_confirmed_broadcasts_to_all_zones_on_map(self):
        self.ws_alpha.sent_texts.clear()
        self.ws_bravo.sent_texts.clear()

        await self.hub.handle_message(self.ws_alpha, {
            "type": "drone_confirmed",
            "mapId": "MAP1",
            "remoteId": "RID-CONFIRM",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "mappedId": "1SAR7DJ",
            "trackLabel": "1SAR7DJ",
            "org": "NCSSAR",
            "model": "Mavic 3",
            "ownerName": "Pilot"
        })

        for ws in (self.ws_alpha, self.ws_bravo):
            messages = [json.loads(text) for text in ws.sent_texts]
            confirmed = [msg for msg in messages if msg.get("type") == "drone_confirmed"]
            self.assertEqual(1, len(confirmed))
            self.assertEqual("RID-CONFIRM", confirmed[0]["remoteId"])
            self.assertEqual("1SAR7DJ", confirmed[0]["mappedId"])
            self.assertEqual("zone-alpha", confirmed[0]["confirmedByGuid"])

    async def test_drone_confirmed_assigns_owner(self):
        self.ws_alpha.sent_texts.clear()
        self.ws_bravo.sent_texts.clear()

        await self.hub.handle_message(self.ws_bravo, {
            "type": "drone_confirmed",
            "mapId": "MAP1",
            "remoteId": "RID-SAVE-OWNER",
            "zoneId": "zone-bravo",
            "guid": "zone-bravo",
            "mappedId": "1SAR7DJ",
            "trackLabel": "1SAR7DJ",
        })

        owner = self.hub._owners[("MAP1", "RID-SAVE-OWNER")]
        self.assertEqual("zone-bravo", owner["owner_guid"])
        self.assertEqual("zone-bravo", owner["owner_zone_id"])
        self.assertEqual("1SAR7DJ", owner["mapped_id"])
        self.assertEqual(1, owner["lease_seq"])

        for ws in (self.ws_alpha, self.ws_bravo):
            messages = [json.loads(text) for text in ws.sent_texts]
            confirmed = [msg for msg in messages if msg.get("type") == "drone_confirmed"]
            assigned = [msg for msg in messages if msg.get("type") == "owner_assigned"]
            self.assertEqual(1, len(confirmed))
            self.assertEqual(1, len(assigned))
            self.assertEqual("RID-SAVE-OWNER", assigned[0]["remoteId"])
            self.assertEqual("zone-bravo", assigned[0]["ownerGuid"])
            self.assertEqual("zone-bravo", assigned[0]["ownerZoneId"])

    async def test_claim_transfer_requires_current_owner_acknowledgement(self):
        first = {"type": "drone_confirmed", "remoteId": "RID-CLAIM", "ownerName": "1SAR7"}
        await self.hub.handle_message(self.ws_alpha, first)
        prior = self.hub._confirmed_drones_by_map["MAP1"]["RID-CLAIM"]
        self.ws_bravo.sent_texts.clear()
        await self.hub.handle_message(self.ws_bravo, {**first, "ownerName": "1SAR8"})
        conflict = next(json.loads(text) for text in self.ws_bravo.sent_texts
                        if json.loads(text).get("type") == "drone_claim_conflict")
        self.assertEqual("1SAR7", conflict["claim"]["ownerName"])
        self.assertEqual("zone-alpha", self.hub._owners[("MAP1", "RID-CLAIM")]["owner_guid"])
        await self.hub.handle_message(self.ws_bravo, {**first, "ownerName": "1SAR8",
            "replaceConfirmedBy": "zone-alpha", "replaceConfirmedAtMs": prior["confirmedAtMs"]})
        self.assertEqual("zone-bravo", self.hub._owners[("MAP1", "RID-CLAIM")]["owner_guid"])
        self.ws_alpha.sent_texts.clear()
        await self.hub.handle_message(self.ws_alpha, {**first, "replaceConfirmedBy": "zone-alpha",
            "replaceConfirmedAtMs": prior["confirmedAtMs"]})
        self.assertTrue(any(json.loads(text).get("type") == "drone_claim_conflict" for text in self.ws_alpha.sent_texts))
        self.assertEqual("zone-bravo", self.hub._owners[("MAP1", "RID-CLAIM")]["owner_guid"])

    async def test_simultaneous_first_claims_require_one_claimant_to_review(self):
        await asyncio.gather(
            self.hub.handle_message(self.ws_alpha, {
                "type": "drone_confirmed", "remoteId": "RID-RACE", "ownerName": "1SAR7"}),
            self.hub.handle_message(self.ws_bravo, {
                "type": "drone_confirmed", "remoteId": "RID-RACE", "ownerName": "1SAR8"}),
        )
        owner = self.hub._owners[("MAP1", "RID-RACE")]["owner_guid"]
        loser = self.ws_bravo if owner == "zone-alpha" else self.ws_alpha
        conflicts = [json.loads(text) for text in loser.sent_texts
                     if json.loads(text).get("type") == "drone_claim_conflict"]
        self.assertEqual(1, len(conflicts))
        self.assertEqual(owner, conflicts[0]["claim"]["confirmedByGuid"])

    async def test_new_connection_waits_for_state_recovery(self):
        hub = TestHub()
        recovery_ready = asyncio.Event()
        hub._load_task = asyncio.create_task(recovery_ready.wait())
        socket = FakeWebSocket()
        connection = asyncio.create_task(hub.connect(socket))
        await asyncio.sleep(0)
        self.assertFalse(socket.accepted)
        recovery_ready.set()
        await connection
        self.assertTrue(socket.accepted)

    async def test_failed_claim_persistence_does_not_grant_ownership(self):
        async def fail(*_args, **_kwargs):
            raise RuntimeError("database offline")
        self.hub._persist_claim_state = fail
        self.ws_alpha.sent_texts.clear()
        await self.hub.handle_message(self.ws_alpha, {
            "type": "drone_confirmed", "remoteId": "RID-FAIL", "ownerName": "1SAR7"})
        self.assertNotIn(("MAP1", "RID-FAIL"), self.hub._owners)
        self.assertTrue(any(json.loads(text).get("type") == "drone_claim_unavailable"
                            for text in self.ws_alpha.sent_texts))
        self.assertFalse(any(json.loads(text).get("type") == "drone_confirmed"
                             for text in self.ws_alpha.sent_texts))

    async def test_drone_confirmed_overrides_first_sighting_owner(self):
        await self.hub.handle_message(self.ws_alpha, {
            "type": "first_sighting",
            "mapId": "MAP1",
            "remoteId": "RID-SAVE-OVERRIDE",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "droneTs": 1000,
            "distanceFromZoneM": 10.0,
            "mappedId": "",
        })

        await self.hub.handle_message(self.ws_bravo, {
            "type": "drone_confirmed",
            "mapId": "MAP1",
            "remoteId": "RID-SAVE-OVERRIDE",
            "zoneId": "zone-bravo",
            "guid": "zone-bravo",
            "mappedId": "1SAR7DJ",
            "trackLabel": "1SAR7DJ",
        })

        owner = self.hub._owners[("MAP1", "RID-SAVE-OVERRIDE")]
        self.assertEqual("zone-bravo", owner["owner_guid"])
        self.assertEqual("zone-bravo", owner["owner_zone_id"])
        self.assertEqual(2, owner["lease_seq"])

    async def test_first_sighting_does_not_steal_confirmed_owner(self):
        await self.hub.handle_message(self.ws_alpha, {
            "type": "first_sighting",
            "mapId": "MAP1",
            "remoteId": "RID-SAVE-PROTECTED",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "droneTs": 2000,
            "distanceFromZoneM": 50.0,
            "mappedId": "",
        })
        await self.hub.handle_message(self.ws_bravo, {
            "type": "drone_confirmed",
            "mapId": "MAP1",
            "remoteId": "RID-SAVE-PROTECTED",
            "zoneId": "zone-bravo",
            "guid": "zone-bravo",
            "mappedId": "1SAR7DJ",
            "trackLabel": "1SAR7DJ",
        })
        self.ws_alpha.sent_texts.clear()
        self.ws_bravo.sent_texts.clear()

        await self.hub.handle_message(self.ws_alpha, {
            "type": "first_sighting",
            "mapId": "MAP1",
            "remoteId": "RID-SAVE-PROTECTED",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "droneTs": 1000,
            "distanceFromZoneM": 1.0,
            "mappedId": "1SAR7DJ",
        })

        owner = self.hub._owners[("MAP1", "RID-SAVE-PROTECTED")]
        self.assertEqual("zone-bravo", owner["owner_guid"])
        self.assertEqual("zone-bravo", owner["owner_zone_id"])
        self.assertEqual(2, owner["lease_seq"])
        for ws in (self.ws_alpha, self.ws_bravo):
            messages = [json.loads(text) for text in ws.sent_texts]
            assigned = [msg for msg in messages if msg.get("type") == "owner_assigned"]
            self.assertEqual([], assigned)

    async def test_drone_lost_clears_confirmed_owner(self):
        await self.hub.handle_message(self.ws_bravo, {
            "type": "drone_confirmed",
            "mapId": "MAP1",
            "remoteId": "RID-SAVE-LOST",
            "zoneId": "zone-bravo",
            "guid": "zone-bravo",
            "mappedId": "1SAR7DJ",
            "trackLabel": "1SAR7DJ",
        })
        self.assertIn("RID-SAVE-LOST", self.hub._confirmed_drones_by_map.get("MAP1", {}))

        await self.hub.handle_message(self.ws_bravo, {
            "type": "drone_lost",
            "mapId": "MAP1",
            "remoteId": "RID-SAVE-LOST",
            "zoneId": "zone-bravo",
            "guid": "zone-bravo",
        })

        self.assertNotIn(("MAP1", "RID-SAVE-LOST"), self.hub._owners)
        self.assertNotIn("RID-SAVE-LOST", self.hub._confirmed_drones_by_map.get("MAP1", {}))
        self.assertNotIn(("MAP1", "RID-SAVE-LOST"), self.hub.confirmation_store)
        self.assertEqual("MAP1", self.hub.owner_state_deletes[-1][0][0])
        self.assertEqual("RID-SAVE-LOST", self.hub.owner_state_deletes[-1][0][1])

    async def test_drone_confirmed_broadcasts_repeated_remote_id_as_new_event(self):
        self.ws_alpha.sent_texts.clear()
        self.ws_bravo.sent_texts.clear()

        payload = {
            "type": "drone_confirmed",
            "mapId": "MAP1",
            "remoteId": "RID-CONFIRM",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "mappedId": "1SAR7DJ",
            "trackLabel": "1SAR7DJ",
            "org": "NCSSAR",
            "model": "Mavic 3",
            "ownerName": "Pilot"
        }

        await self.hub.handle_message(self.ws_alpha, payload)
        await self.hub.handle_message(self.ws_alpha, dict(payload, ownerName="Pilot 2"))

        for ws in (self.ws_alpha, self.ws_bravo):
            messages = [json.loads(text) for text in ws.sent_texts]
            confirmed = [msg for msg in messages if msg.get("type") == "drone_confirmed"]
            self.assertEqual(2, len(confirmed))
            self.assertEqual(["Pilot", "Pilot 2"], [msg["ownerName"] for msg in confirmed])

    async def test_drone_confirmed_replays_to_late_zone_on_same_map(self):
        await self.hub.handle_message(self.ws_alpha, {
            "type": "drone_confirmed",
            "mapId": "MAP1",
            "remoteId": "RID-LATE",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "mappedId": "1SAR7DJ",
            "trackLabel": "1SAR7DJ",
            "org": "NCSSAR",
            "model": "Mavic 3",
            "ownerName": "Pilot"
        })

        ws_charlie = FakeWebSocket()
        await self.hub.connect(ws_charlie)
        await self.hub.handle_message(ws_charlie, {
            "type": "hello",
            "mapId": "MAP1",
            "zoneId": "zone-charlie",
            "guid": "zone-charlie",
            "name": "Charlie",
            "lat": 39.3,
            "lng": -121.3,
        })

        messages = [json.loads(text) for text in ws_charlie.sent_texts]
        confirmed = [msg for msg in messages if msg.get("type") == "drone_confirmed"]
        self.assertEqual(1, len(confirmed))
        self.assertEqual("RID-LATE", confirmed[0]["remoteId"])
        self.assertEqual("1SAR7DJ", confirmed[0]["mappedId"])

    async def test_drone_confirmed_does_not_replay_after_owner_drone_lost(self):
        shared_confirmations = {}
        hub = TestHub(shared_confirmations, {})
        ws_alpha = FakeWebSocket()
        ws_bravo = FakeWebSocket()
        await hub.connect(ws_alpha)
        await hub.connect(ws_bravo)
        await hub.handle_message(ws_alpha, {
            "type": "hello",
            "mapId": "MAP1",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "name": "Alpha",
            "lat": 39.1,
            "lng": -121.1,
        })
        await hub.handle_message(ws_alpha, {
            "type": "first_sighting",
            "mapId": "MAP1",
            "remoteId": "RID-ENDS",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "droneTs": 1710000001000,
            "distanceFromZoneM": 10.0,
        })
        await hub.handle_message(ws_alpha, {
            "type": "drone_confirmed",
            "mapId": "MAP1",
            "remoteId": "RID-ENDS",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "mappedId": "1SAR7DJ",
            "trackLabel": "1SAR7DJ",
        })
        await hub.handle_message(ws_alpha, {
            "type": "drone_lost",
            "mapId": "MAP1",
            "remoteId": "RID-ENDS",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
        })
        await hub.handle_message(ws_bravo, {
            "type": "hello",
            "mapId": "MAP1",
            "zoneId": "zone-bravo",
            "guid": "zone-bravo",
            "name": "Bravo",
            "lat": 39.2,
            "lng": -121.2,
        })

        messages = [json.loads(text) for text in ws_bravo.sent_texts]
        confirmed = [msg for msg in messages if msg.get("type") == "drone_confirmed"]
        self.assertEqual([], confirmed)
        self.assertNotIn(("MAP1", "RID-ENDS"), shared_confirmations)

    async def test_drone_confirmed_replays_across_hub_instances_on_hello(self):
        shared_confirmations = {}
        shared_zones = {}
        hub_a = TestHub(shared_confirmations, shared_zones)
        hub_b = TestHub(shared_confirmations, shared_zones)
        ws_alpha = FakeWebSocket()
        ws_bravo = FakeWebSocket()
        await hub_a.connect(ws_alpha)
        await hub_b.connect(ws_bravo)
        await hub_a.handle_message(ws_alpha, {
            "type": "hello",
            "mapId": "MAP1",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "name": "Alpha",
            "lat": 39.1,
            "lng": -121.1,
        })
        await hub_b.handle_message(ws_bravo, {
            "type": "hello",
            "mapId": "MAP1",
            "zoneId": "zone-bravo",
            "guid": "zone-bravo",
            "name": "Bravo",
            "lat": 39.2,
            "lng": -121.2,
        })
        ws_bravo.sent_texts.clear()

        await hub_a.handle_message(ws_alpha, {
            "type": "drone_confirmed",
            "mapId": "MAP1",
            "remoteId": "RID-CROSS-INSTANCE",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "mappedId": "1SAR7DJ",
            "trackLabel": "1SAR7DJ",
            "org": "NCSSAR",
            "model": "Mavic 3",
            "ownerName": "Pilot"
        })
        ws_bravo_reconnect = FakeWebSocket()
        await hub_b.connect(ws_bravo_reconnect)
        await hub_b.handle_message(ws_bravo_reconnect, {
            "type": "hello",
            "mapId": "MAP1",
            "zoneId": "zone-bravo-reconnect",
            "guid": "zone-bravo-reconnect",
            "name": "Bravo",
            "lat": 39.2,
            "lng": -121.2,
        })

        messages = [json.loads(text) for text in ws_bravo_reconnect.sent_texts]
        confirmed = [msg for msg in messages if msg.get("type") == "drone_confirmed"]
        self.assertEqual(1, len(confirmed))
        self.assertEqual("RID-CROSS-INSTANCE", confirmed[0]["remoteId"])
        self.assertEqual("1SAR7DJ", confirmed[0]["mappedId"])

    async def test_drone_confirmed_does_not_replay_after_confirming_zone_disconnects(self):
        shared_confirmations = {}
        shared_zones = {}
        hub_a = TestHub(shared_confirmations, shared_zones)
        hub_b = TestHub(shared_confirmations, shared_zones)
        ws_alpha = FakeWebSocket()
        await hub_a.connect(ws_alpha)
        await hub_a.handle_message(ws_alpha, {
            "type": "hello",
            "mapId": "MAP1",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "name": "Alpha",
            "lat": 39.1,
            "lng": -121.1,
        })
        await hub_a.handle_message(ws_alpha, {
            "type": "drone_confirmed",
            "mapId": "MAP1",
            "remoteId": "RID-STALE-CONFIRMATION",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "mappedId": "1SAR7DJ",
            "trackLabel": "1SAR7DJ",
        })

        await hub_a.disconnect(ws_alpha)

        ws_bravo = FakeWebSocket()
        await hub_b.connect(ws_bravo)
        await hub_b.handle_message(ws_bravo, {
            "type": "hello",
            "mapId": "MAP1",
            "zoneId": "zone-bravo",
            "guid": "zone-bravo",
            "name": "Bravo",
            "lat": 39.2,
            "lng": -121.2,
        })

        messages = [json.loads(text) for text in ws_bravo.sent_texts]
        confirmed = [msg for msg in messages if msg.get("type") == "drone_confirmed"]
        self.assertEqual([], confirmed)
        self.assertNotIn(("MAP1", "RID-STALE-CONFIRMATION"), shared_confirmations)

    async def test_drone_confirmed_replays_when_standalone_zone_rehomes(self):
        ws_charlie = FakeWebSocket()
        await self.hub.connect(ws_charlie)

        await self.hub.handle_message(ws_charlie, {
            "type": "hello",
            "mapId": "",
            "zoneId": "zone-charlie",
            "guid": "zone-charlie",
            "name": "Charlie",
            "lat": 40.0,
            "lng": -122.0,
        })
        standalone_map_id = self.hub._connections[ws_charlie].map_id
        await self.hub.handle_message(ws_charlie, {
            "type": "drone_confirmed",
            "mapId": "",
            "remoteId": "RID-REHOME",
            "zoneId": "zone-charlie",
            "guid": "zone-charlie",
            "mappedId": "1SAR7DJ",
            "trackLabel": "1SAR7DJ",
            "org": "NCSSAR",
            "model": "Mavic 3",
            "ownerName": "Pilot"
        })
        self.ws_alpha.sent_texts.clear()
        ws_charlie.sent_texts.clear()

        await self.hub.handle_message(self.ws_alpha, {
            "type": "hello",
            "mapId": "MAP-LATE",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "name": "Alpha",
            "lat": 40.0001,
            "lng": -122.0001,
        })
        await self.hub.handle_message(ws_charlie, {
            "type": "heartbeat",
            "seq": 2,
            "lat": 40.0002,
            "lng": -122.0002,
        })

        self.assertEqual("MAP-LATE", self.hub._connections[ws_charlie].map_id)
        self.assertNotIn(standalone_map_id, self.hub._zones_by_map)
        alpha_messages = [json.loads(text) for text in self.ws_alpha.sent_texts]
        alpha_confirmed = [msg for msg in alpha_messages if msg.get("type") == "drone_confirmed"]
        self.assertEqual(1, len(alpha_confirmed))
        self.assertEqual("RID-REHOME", alpha_confirmed[0]["remoteId"])

    async def test_sighting_relay_goes_to_current_owner(self):
        await self.hub.handle_message(self.ws_alpha, {
            "type": "first_sighting",
            "mapId": "MAP1",
            "remoteId": "DRONE2",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "droneTs": 1000,
            "distanceFromZoneM": 10.0,
            "mappedId": "1sar7Dj"
        })

        before = len(self.ws_alpha.sent_texts)
        await self.hub.handle_message(self.ws_bravo, {
            "type": "sighting",
            "mapId": "MAP1",
            "remoteId": "DRONE2",
            "zoneId": "zone-bravo",
            "guid": "zone-bravo",
            "droneTs": 1234,
            "lat": 39.3,
            "lng": -121.3,
            "altM": 120.0
        })

        self.assertTrue(any("relay_sighting" in text for text in self.ws_alpha.sent_texts[before:]))

    async def test_peer_traffic_broadcasts_to_other_zone_without_ownership(self):
        now_ms = int(datetime.now(tz=UTC).timestamp() * 1000)
        bravo = self.hub._connections[self.ws_bravo]
        bravo.lat = 39.2505
        bravo.lng = -121.2505
        alpha_before = len(self.ws_alpha.sent_texts)
        bravo_before = len(self.ws_bravo.sent_texts)

        await self.hub.handle_message(self.ws_alpha, {
            "type": "traffic_position",
            "remoteId": "DRONE-TRAFFIC",
            "mappedId": "1SAR7DJ",
            "source": "sei",
            "sourceEpoch": "stream-epoch-1",
            "seq": 7,
            "sampleTs": now_ms - 1800,
            "lat": 39.25,
            "lng": -121.25,
            "altM": 140.0,
            "altSampleTs": now_ms - 9_000,
        })

        sender_messages = [json.loads(text) for text in self.ws_alpha.sent_texts[alpha_before:]]
        schedule = next(item for item in sender_messages if item.get("type") == "traffic_schedule")
        self.assertEqual("DRONE-TRAFFIC", schedule["remoteId"])
        self.assertEqual("stream-epoch-1", schedule["sourceEpoch"])
        self.assertEqual(16_000, schedule["shadowIntervalMs"])
        messages = [json.loads(text) for text in self.ws_bravo.sent_texts[bravo_before:]]
        traffic = [item for item in messages if item.get("type") == "peer_traffic_position"]
        self.assertEqual(1, len(traffic))
        self.assertEqual("zone-alpha", traffic[0]["fromZoneId"])
        self.assertEqual("sei", traffic[0]["source"])
        self.assertEqual(7, traffic[0]["seq"])
        self.assertEqual(now_ms - 9_000, traffic[0]["altSampleTs"])
        self.assertIn("receivedTs", traffic[0])
        self.assertNotIn(("MAP1", "DRONE-TRAFFIC"), self.hub._owners)

    def test_peer_traffic_shadow_rate_bands(self):
        pad_ft = 100.0
        pad_m = pad_ft * 0.3048
        self.assertEqual(1_000, self.hub._shadow_traffic_interval_ms(5 * pad_m, pad_ft))
        self.assertEqual(2_000, self.hub._shadow_traffic_interval_ms(10 * pad_m, pad_ft))
        self.assertEqual(4_000, self.hub._shadow_traffic_interval_ms(20 * pad_m, pad_ft))
        self.assertEqual(8_000, self.hub._shadow_traffic_interval_ms(40 * pad_m, pad_ft))
        self.assertEqual(16_000, self.hub._shadow_traffic_interval_ms(41 * pad_m, pad_ft))
        self.assertEqual(16_000, self.hub._shadow_traffic_interval_ms(None, pad_ft))

    async def test_peer_traffic_locked_msl_requires_confirmed_owner(self):
        now_ms = int(datetime.now(tz=UTC).timestamp() * 1000)
        bravo = self.hub._connections[self.ws_bravo]
        bravo.lat = 39.2505
        bravo.lng = -121.2505
        await self.hub.handle_message(self.ws_alpha, {
            "type": "drone_confirmed",
            "remoteId": "DRONE-MSL",
            "mappedId": "1SAR7DJ",
        })
        before = len(self.ws_bravo.sent_texts)
        await self.hub.handle_message(self.ws_alpha, {
            "type": "traffic_position",
            "remoteId": "DRONE-MSL",
            "mappedId": "1SAR7DJ",
            "source": "sei",
            "sourceEpoch": "stream-epoch-1",
            "flightEpoch": "flight-epoch-1",
            "seq": 1,
            "sampleTs": now_ms,
            "lat": 39.25,
            "lng": -121.25,
            "altM": 140.0,
            "altSampleTs": now_ms - 500,
            "altCalibrationState": "locked",
            "mslAltM": 151.5,
            "mslAltSampleTs": now_ms - 500,
            "altCorrectionM": 11.5,
            "altCalibrationTs": now_ms - 1_000,
            "demSource": "usgs-geotiff-local-1m",
            "demResolutionM": 1.0,
        })
        messages = [json.loads(text) for text in self.ws_bravo.sent_texts[before:]]
        traffic = next(item for item in messages if item.get("type") == "peer_traffic_position")
        self.assertEqual("locked", traffic["altCalibrationState"])
        self.assertEqual(151.5, traffic["mslAltM"])
        self.assertEqual("flight-epoch-1", traffic["flightEpoch"])

        alpha = self.hub._connections[self.ws_alpha]
        alpha.lat = 39.25
        alpha.lng = -121.25
        alpha_before = len(self.ws_alpha.sent_texts)
        await self.hub.handle_message(self.ws_bravo, {
            "type": "traffic_position",
            "remoteId": "DRONE-MSL",
            "source": "rid",
            "sourceEpoch": "other-observer",
            "flightEpoch": "other-flight",
            "seq": 1,
            "sampleTs": now_ms,
            "lat": 39.2505,
            "lng": -121.2505,
            "altCalibrationState": "locked",
            "mslAltM": 999.0,
            "mslAltSampleTs": now_ms,
        })
        messages = [json.loads(text) for text in self.ws_alpha.sent_texts[alpha_before:]]
        traffic = next(item for item in messages if item.get("type") == "peer_traffic_position")
        self.assertEqual("unavailable", traffic["altCalibrationState"])
        self.assertNotIn("mslAltM", traffic)

    async def test_peer_traffic_reports_shadow_pair_interval_and_incident_min_pad(self):
        now_ms = int(datetime.now(tz=UTC).timestamp() * 1000)
        bravo = self.hub._connections[self.ws_bravo]
        bravo.lat = 39.2505
        bravo.lng = -121.2505
        alpha = self.hub._connections[self.ws_alpha]
        alpha.lat = 39.25
        alpha.lng = -121.25
        await self.hub.handle_message(self.ws_alpha, {
            "type": "traffic_position",
            "remoteId": "DRONE-A",
            "source": "rid",
            "sourceEpoch": "alpha",
            "seq": 1,
            "sampleTs": now_ms,
            "lat": 39.25,
            "lng": -121.25,
            "padFt": 100.0,
        })
        before = len(self.ws_alpha.sent_texts)
        await self.hub.handle_message(self.ws_bravo, {
            "type": "traffic_position",
            "remoteId": "DRONE-B",
            "source": "rid",
            "sourceEpoch": "bravo",
            "seq": 1,
            "sampleTs": now_ms,
            "lat": 39.2505,
            "lng": -121.2505,
            "padFt": 80.0,
        })
        messages = [json.loads(text) for text in self.ws_alpha.sent_texts[before:]]
        traffic = next(item for item in messages if item.get("type") == "peer_traffic_position")
        self.assertEqual(1_000, traffic["shadowIntervalMs"])
        self.assertEqual(80.0, traffic["incidentPadFt"])
        self.assertEqual(100.0, traffic["shadowSchedulingPadFt"])
        schedules = [
            json.loads(text) for text in self.ws_bravo.sent_texts
            if json.loads(text).get("type") == "traffic_schedule"
        ]
        self.assertEqual(1_000, schedules[-1]["shadowIntervalMs"])
        self.assertEqual(80.0, schedules[-1]["incidentPadFt"])
        self.assertEqual(100.0, schedules[-1]["shadowSchedulingPadFt"])

    async def test_peer_traffic_does_not_fan_out_beyond_one_mile(self):
        now_ms = int(datetime.now(tz=UTC).timestamp() * 1000)
        before = len(self.ws_bravo.sent_texts)
        await self.hub.handle_message(self.ws_alpha, {
            "type": "traffic_position",
            "remoteId": "DRONE-DISTANT",
            "source": "rid",
            "sourceEpoch": "rid-session-1",
            "seq": 1,
            "sampleTs": now_ms,
            "lat": 39.1,
            "lng": -121.1,
        })
        self.assertEqual(before, len(self.ws_bravo.sent_texts))

    async def test_peer_traffic_rejects_duplicate_sequence_in_same_epoch(self):
        now_ms = int(datetime.now(tz=UTC).timestamp() * 1000)
        payload = {
            "type": "traffic_position",
            "remoteId": "DRONE-TRAFFIC",
            "source": "rid",
            "sourceEpoch": "rid-session-1",
            "seq": 3,
            "sampleTs": now_ms,
            "lat": 39.25,
            "lng": -121.25,
        }
        await self.hub.handle_message(self.ws_alpha, payload)
        before = len(self.ws_bravo.sent_texts)
        duplicate = dict(payload)
        duplicate["lat"] = 40.0
        await self.hub.handle_message(self.ws_alpha, duplicate)
        self.assertEqual(before, len(self.ws_bravo.sent_texts))

    async def test_peer_traffic_replay_is_bounded_by_receive_age(self):
        now_ms = int(datetime.now(tz=UTC).timestamp() * 1000)
        await self.hub.handle_message(self.ws_alpha, {
            "type": "traffic_position",
            "remoteId": "DRONE-FRESH",
            "source": "sei",
            "sourceEpoch": "stream-epoch-1",
            "seq": 1,
            "sampleTs": now_ms,
            "lat": 39.25,
            "lng": -121.25,
        })
        scope = self.hub._scope_key("legacy", "MAP1")
        stored = next(iter(self.hub._peer_traffic_by_map[scope].values()))
        stored["receivedTs"] = now_ms - self.hub.PEER_TRAFFIC_RETENTION_MS - 1
        bravo = self.hub._connections[self.ws_bravo]
        bravo.lat = 39.2505
        bravo.lng = -121.2505
        self.ws_bravo.sent_texts.clear()
        await self.hub._send_recent_peer_traffic(self.ws_bravo, "legacy", "MAP1", now_ms)
        self.assertEqual([], self.ws_bravo.sent_texts)

    async def test_peer_traffic_replay_uses_same_one_mile_radius(self):
        now_ms = int(datetime.now(tz=UTC).timestamp() * 1000)
        await self.hub.handle_message(self.ws_alpha, {
            "type": "traffic_position",
            "remoteId": "DRONE-REPLAY",
            "source": "sei",
            "sourceEpoch": "stream-epoch-1",
            "seq": 1,
            "sampleTs": now_ms,
            "lat": 39.25,
            "lng": -121.25,
        })
        bravo = self.hub._connections[self.ws_bravo]
        self.ws_bravo.sent_texts.clear()
        bravo.lat = 39.2505
        bravo.lng = -121.2505
        await self.hub._send_recent_peer_traffic(self.ws_bravo, "legacy", "MAP1", now_ms)
        self.assertEqual(1, len(self.ws_bravo.sent_texts))

        self.ws_bravo.sent_texts.clear()
        bravo.lat = 39.2
        bravo.lng = -121.2
        await self.hub._send_recent_peer_traffic(self.ws_bravo, "legacy", "MAP1", now_ms)
        self.assertEqual([], self.ws_bravo.sent_texts)

    async def test_sighting_from_owner_is_not_relayed_back_to_owner(self):
        await self.hub.handle_message(self.ws_alpha, {
            "type": "first_sighting",
            "mapId": "MAP1",
            "remoteId": "DRONE2",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "droneTs": 1000,
            "distanceFromZoneM": 10.0,
            "mappedId": "1sar7Dj"
        })

        before = len(self.ws_alpha.sent_texts)
        await self.hub.handle_message(self.ws_alpha, {
            "type": "sighting",
            "mapId": "MAP1",
            "remoteId": "DRONE2",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "droneTs": 1234,
            "lat": 39.3,
            "lng": -121.3,
            "altM": 120.0
        })

        self.assertFalse(any("relay_sighting" in text for text in self.ws_alpha.sent_texts[before:]))

    async def test_sighting_from_owner_refreshes_owner_lease(self):
        await self.hub.handle_message(self.ws_alpha, {
            "type": "first_sighting",
            "mapId": "MAP1",
            "remoteId": "DRONE2",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "droneTs": 1000,
            "distanceFromZoneM": 10.0,
            "mappedId": "1sar7Dj"
        })
        owner = self.hub._owners[("MAP1", "DRONE2")]
        owner["lease_expire_ms"] = 1
        before_messages = len(self.ws_alpha.sent_texts)
        before_updates = len(self.hub.owner_state_updates)

        await self.hub.handle_message(self.ws_alpha, {
            "type": "sighting",
            "mapId": "MAP1",
            "remoteId": "DRONE2",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "droneTs": 1234,
            "lat": 39.3,
            "lng": -121.3,
            "altM": 120.0
        })

        self.assertGreater(owner["lease_expire_ms"], 1)
        self.assertEqual(before_messages, len(self.ws_alpha.sent_texts))
        self.assertEqual(before_updates + 1, len(self.hub.owner_state_updates))

    async def test_sighting_from_non_owner_does_not_refresh_owner_lease(self):
        await self.hub.handle_message(self.ws_alpha, {
            "type": "first_sighting",
            "mapId": "MAP1",
            "remoteId": "DRONE2",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "droneTs": 1000,
            "distanceFromZoneM": 10.0,
            "mappedId": "1sar7Dj"
        })
        owner = self.hub._owners[("MAP1", "DRONE2")]
        owner["lease_expire_ms"] = 1

        await self.hub.handle_message(self.ws_bravo, {
            "type": "sighting",
            "mapId": "MAP1",
            "remoteId": "DRONE2",
            "zoneId": "zone-bravo",
            "guid": "zone-bravo",
            "droneTs": 1234,
            "lat": 39.3,
            "lng": -121.3,
            "altM": 120.0
        })

        self.assertEqual(1, owner["lease_expire_ms"])
        self.assertTrue(any("relay_sighting" in text for text in self.ws_alpha.sent_texts))

    async def test_expire_stale_entries_expires_owner_without_heartbeat(self):
        await self.hub.handle_message(self.ws_alpha, {
            "type": "first_sighting",
            "mapId": "MAP1",
            "remoteId": "DRONE3",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "droneTs": 1000,
            "distanceFromZoneM": 10.0,
            "mappedId": "1sar7Dj"
        })

        await self.hub.handle_message(self.ws_alpha, {
            "type": "drone_confirmed",
            "mapId": "MAP1",
            "remoteId": "DRONE3",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "mappedId": "1SAR7DJ",
            "trackLabel": "1SAR7DJ",
        })
        self.assertIn("DRONE3", self.hub._confirmed_drones_by_map.get("MAP1", {}))

        owner = self.hub._owners[("MAP1", "DRONE3")]
        owner["lease_expire_ms"] = 1
        alpha_conn = self.hub._zones_by_map["MAP1"]["zone-alpha"]
        alpha_conn.websocket = None
        alpha_conn.last_seen_ms = 1

        await self.hub.expire_stale_entries()

        self.assertNotIn(("MAP1", "DRONE3"), self.hub._owners)
        self.assertNotIn("DRONE3", self.hub._confirmed_drones_by_map.get("MAP1", {}))

    async def test_disconnect_marks_zone_offline_without_immediate_owner_expiry(self):
        await self.hub.handle_message(self.ws_alpha, {
            "type": "first_sighting",
            "mapId": "MAP1",
            "remoteId": "DRONE4",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "droneTs": 1000,
            "distanceFromZoneM": 10.0,
            "mappedId": "1sar7Dj"
        })

        await self.hub.disconnect(self.ws_alpha)

        self.assertIn("zone-alpha", self.hub._zones_by_map["MAP1"])
        self.assertIsNone(self.hub._zones_by_map["MAP1"]["zone-alpha"].websocket)
        self.assertIn(("MAP1", "DRONE4"), self.hub._owners)
        self.assertTrue(any(call[0][7] is False for call in self.hub.zone_state_updates if len(call[0]) >= 8))

    async def test_disconnected_owner_lease_survives_until_expiry_sweep(self):
        await self.hub.handle_message(self.ws_alpha, {
            "type": "first_sighting",
            "mapId": "MAP1",
            "remoteId": "RID-DISCONNECT-LEASE",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "droneTs": 1000,
            "distanceFromZoneM": 10.0,
            "mappedId": "1sar7Dj"
        })
        original_owner = dict(self.hub._owners[("MAP1", "RID-DISCONNECT-LEASE")])

        await self.hub.disconnect(self.ws_alpha)
        await self.hub.expire_stale_entries()

        self.assertEqual(original_owner, self.hub._owners[("MAP1", "RID-DISCONNECT-LEASE")])
        self.assertEqual([], [
            call for call in self.hub.owner_state_deletes
            if call[0][:2] == ("MAP1", "RID-DISCONNECT-LEASE")
        ])

        self.hub._owners[("MAP1", "RID-DISCONNECT-LEASE")]["lease_expire_ms"] = 1
        await self.hub.expire_stale_entries()

        self.assertNotIn(("MAP1", "RID-DISCONNECT-LEASE"), self.hub._owners)
        self.assertTrue(any(
            call[0][:2] == ("MAP1", "RID-DISCONNECT-LEASE")
            for call in self.hub.owner_state_deletes
        ))

    async def test_sighting_to_disconnected_owner_is_not_relayed(self):
        await self.hub.handle_message(self.ws_alpha, {
            "type": "first_sighting",
            "mapId": "MAP1",
            "remoteId": "DRONE5",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "droneTs": 1000,
            "distanceFromZoneM": 10.0,
            "mappedId": "1sar7Dj"
        })
        await self.hub.disconnect(self.ws_alpha)

        before = len(self.ws_alpha.sent_texts)
        await self.hub.handle_message(self.ws_bravo, {
            "type": "sighting",
            "mapId": "MAP1",
            "remoteId": "DRONE5",
            "zoneId": "zone-bravo",
            "guid": "zone-bravo",
            "droneTs": 1234,
            "lat": 39.3,
            "lng": -121.3,
            "altM": 120.0
        })

        self.assertEqual(before, len(self.ws_alpha.sent_texts))

    async def test_non_owner_heartbeat_does_not_extend_disconnected_owner_lease(self):
        await self.hub.handle_message(self.ws_alpha, {
            "type": "first_sighting",
            "mapId": "MAP1",
            "remoteId": "RID-NONOWNER-HEARTBEAT",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "droneTs": 1000,
            "distanceFromZoneM": 10.0,
            "mappedId": "1sar7Dj"
        })
        owner = self.hub._owners[("MAP1", "RID-NONOWNER-HEARTBEAT")]
        original_expire_ms = owner["lease_expire_ms"]
        await self.hub.disconnect(self.ws_alpha)

        before = len(self.ws_bravo.sent_texts)
        await self.hub.handle_message(self.ws_bravo, {
            "type": "heartbeat",
            "seq": 77,
            "lat": 39.22,
            "lng": -121.22,
        })

        self.assertEqual(original_expire_ms, owner["lease_expire_ms"])
        ack = json.loads(self.ws_bravo.sent_texts[before])
        self.assertEqual("heartbeat_ack", ack["type"])
        self.assertEqual(0, ack["ownerLeaseExpireTs"])

    async def test_reconnect_replays_active_confirmation_but_not_expired_owner(self):
        await self.hub.handle_message(self.ws_alpha, {
            "type": "drone_confirmed",
            "mapId": "MAP1",
            "remoteId": "RID-VALID-REPLAY",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "mappedId": "1SAR7DJ",
            "trackLabel": "1SAR7DJ",
        })
        await self.hub.handle_message(self.ws_alpha, {
            "type": "drone_confirmed",
            "mapId": "MAP1",
            "remoteId": "RID-EXPIRED-REPLAY",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "mappedId": "1SAR8DJ",
            "trackLabel": "1SAR8DJ",
        })
        self.hub._owners[("MAP1", "RID-EXPIRED-REPLAY")]["lease_expire_ms"] = 1
        await self.hub.expire_stale_entries()

        ws_alpha_reconnect = FakeWebSocket()
        await self.hub.connect(ws_alpha_reconnect)
        await self.hub.handle_message(ws_alpha_reconnect, {
            "type": "hello",
            "mapId": "MAP1",
            "zoneId": "zone-alpha-reconnect",
            "guid": "zone-alpha-reconnect",
            "name": "Alpha Reconnect",
            "lat": 39.1,
            "lng": -121.1,
        })

        messages = [json.loads(text) for text in ws_alpha_reconnect.sent_texts]
        confirmed_remote_ids = [
            message["remoteId"]
            for message in messages
            if message.get("type") == "drone_confirmed"
        ]
        self.assertEqual(["RID-VALID-REPLAY"], confirmed_remote_ids)

    async def test_missing_caltopo_rtt_defaults_to_unknown_value(self):
        ws_charlie = FakeWebSocket()
        await self.hub.connect(ws_charlie)
        await self.hub.handle_message(ws_charlie, {
            "type": "hello",
            "mapId": "MAP1",
            "zoneId": "zone-charlie",
            "guid": "zone-charlie",
            "name": "Charlie",
            "lat": 39.3,
            "lng": -121.3
        })

        conn = self.hub._zones_by_map["MAP1"]["zone-charlie"]
        self.assertEqual(0, conn.caltopo_rtt_ms)

    async def test_hello_sends_ack_with_timing_parameters(self):
        ack = json.loads(self.ws_alpha.sent_texts[0])

        self.assertEqual("hello_ack", ack["type"])
        self.assertEqual(15, ack["heartbeatSec"])
        self.assertEqual(45, ack["leaseSec"])
        self.assertTrue(ack["idleRecommended"])
        self.assertEqual(30, ack["idleParkSec"])
        self.assertTrue(ack["standbyRecommended"])
        self.assertEqual(30, ack["standbyParkSec"])
        self.assertEqual(77, ack["recommendedAppVersionCode"])
        self.assertEqual("https://example.org/r2c", ack["updateUrl"])

    async def test_authenticated_hello_uses_and_returns_canonical_device_name(self):
        class FakeControlPlaneStore:
            async def assign_operational_device_name(self, *, credential_id, device_model):
                self.assignment = (credential_id, device_model)
                return "Mike D.'s iPad Pro"

            async def get_organization_config_version_ms(self, organization_id):
                return 1234

        store = FakeControlPlaneStore()
        method_globals = BaseHub._handle_hello.__globals__
        prior_store = method_globals["control_plane_store"]
        method_globals["control_plane_store"] = store
        try:
            websocket = FakeWebSocket()
            credential = types.SimpleNamespace(
                id="device-1",
                organization_id="org-1",
                device_name="iPad",
            )
            await self.hub.connect(websocket, device_credential=credential)
            await self.hub.handle_message(websocket, {
                "type": "hello",
                "mapId": "MAP1",
                "zoneId": "zone-mike",
                "guid": "zone-mike",
                "name": "iPad",
                "deviceModel": "iPad Pro",
                "lat": 39.3,
                "lng": -121.3,
            })
        finally:
            method_globals["control_plane_store"] = prior_store

        ack = json.loads(websocket.sent_texts[0])
        self.assertEqual("Mike D.'s iPad Pro", ack["canonicalDeviceName"])
        self.assertEqual(("device-1", "iPad Pro"), store.assignment)
        self.assertEqual(
            "Mike D.'s iPad Pro",
            self.hub.zone_store[("MAP1", "zone-mike")]["name"],
        )

    async def test_ios_hello_uses_ios_specific_update_recommendation(self):
        ws_ios = FakeWebSocket()
        await self.hub.connect(ws_ios)
        await self.hub.handle_message(ws_ios, {
            "type": "hello",
            "mapId": "MAP1",
            "zoneId": "zone-ios",
            "guid": "zone-ios",
            "name": "iPad",
            "appPlatform": "ios",
            "appVersion": "1.2(11)",
            "appVersionCode": 11,
            "lat": 39.3,
            "lng": -121.3,
        })

        ack = json.loads(ws_ios.sent_texts[0])
        self.assertEqual(12, ack["recommendedAppVersionCode"])
        self.assertEqual("https://example.org/r2c-ios", ack["updateUrl"])

    async def test_hello_persists_and_broadcasts_app_version(self):
        state = self.hub.zone_store[("MAP1", "zone-alpha")]
        self.assertEqual("1.5.5(77)", state["appVersion"])
        self.assertEqual(77, state["appVersionCode"])

        zone_updates = [
            json.loads(message)
            for message in self.ws_bravo.sent_texts
            if json.loads(message).get("type") == "zone_update"
        ]
        alpha = next(
            zone
            for update in zone_updates
            for zone in update["zones"]
            if zone["zoneId"] == "zone-alpha"
        )
        self.assertEqual("1.5.5(77)", alpha["appVersion"])
        self.assertEqual(77, alpha["appVersionCode"])

    async def test_heartbeat_sends_ack_and_echoes_client_seq(self):
        await self.hub.handle_message(self.ws_alpha, {
            "type": "first_sighting",
            "mapId": "MAP1",
            "remoteId": "DRONE6",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "droneTs": 1000,
            "distanceFromZoneM": 10.0,
            "mappedId": "1sar7Dj"
        })

        before = len(self.ws_alpha.sent_texts)
        await self.hub.handle_message(self.ws_alpha, {
            "type": "heartbeat",
            "seq": 7,
            "lat": 39.11,
            "lng": -121.11,
            "caltopoRttMs": 55,
        })

        ack = json.loads(self.ws_alpha.sent_texts[before])
        self.assertEqual("heartbeat_ack", ack["type"])
        self.assertEqual("MAP1", ack["mapId"])
        self.assertEqual("zone-alpha", ack["zoneId"])
        self.assertEqual("zone-alpha", ack["guid"])
        self.assertEqual(7, ack["clientSeq"])
        self.assertGreater(ack["ownerLeaseExpireTs"], ack["serverTime"])

    async def test_idle_heartbeats_throttle_zone_update_broadcasts(self):
        self.ws_alpha.sent_texts.clear()
        self.ws_bravo.sent_texts.clear()

        await self.hub.handle_message(self.ws_alpha, {
            "type": "heartbeat",
            "seq": 1,
            "lat": 39.11,
            "lng": -121.11,
            "caltopoRttMs": 55,
        })
        await self.hub.handle_message(self.ws_alpha, {
            "type": "heartbeat",
            "seq": 2,
            "lat": 39.12,
            "lng": -121.12,
            "caltopoRttMs": 56,
        })

        alpha_messages = [json.loads(text) for text in self.ws_alpha.sent_texts]
        bravo_messages = [json.loads(text) for text in self.ws_bravo.sent_texts]
        self.assertEqual([1, 2], [
            message["clientSeq"]
            for message in alpha_messages
            if message.get("type") == "heartbeat_ack"
        ])
        self.assertEqual(1, sum(1 for message in alpha_messages if message.get("type") == "zone_update"))
        self.assertEqual(1, sum(1 for message in bravo_messages if message.get("type") == "zone_update"))

    async def test_standby_message_marks_standalone_zone_standby_without_owner_activity(self):
        self.ws_alpha.sent_texts.clear()
        self.ws_bravo.sent_texts.clear()

        await self.hub.handle_message(self.ws_alpha, {
            "type": "idle",
            "reason": "standalone_standby",
        })

        state = self.hub.zone_store[("MAP1", "zone-alpha")]
        self.assertFalse(state["online"])
        self.assertEqual("standby", state["connectionState"])

        bravo_messages = [json.loads(text) for text in self.ws_bravo.sent_texts]
        zone_updates = [message for message in bravo_messages if message.get("type") == "zone_update"]
        self.assertEqual(1, len(zone_updates))
        alpha_zone = next(zone for zone in zone_updates[0]["zones"] if zone["zoneId"] == "zone-alpha")
        self.assertFalse(alpha_zone["online"])
        self.assertEqual("standby", alpha_zone["connectionState"])

    async def test_idle_message_is_ignored_while_zone_owns_active_drone(self):
        await self.hub.handle_message(self.ws_alpha, {
            "type": "first_sighting",
            "mapId": "MAP1",
            "remoteId": "DRONE-IDLE-GUARD",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "droneTs": 1000,
            "distanceFromZoneM": 10.0,
            "mappedId": "1sar7Dj"
        })
        self.ws_alpha.sent_texts.clear()
        self.ws_bravo.sent_texts.clear()

        await self.hub.handle_message(self.ws_alpha, {
            "type": "idle",
            "reason": "no_active_drones",
        })

        state = self.hub.zone_store[("MAP1", "zone-alpha")]
        self.assertTrue(state["online"])
        self.assertEqual("online", state["connectionState"])
        bravo_messages = [json.loads(text) for text in self.ws_bravo.sent_texts]
        self.assertFalse(any(message.get("type") == "zone_update" for message in bravo_messages))

    async def test_coordination_updates_do_not_trigger_generic_page_refresh(self):
        await self.hub.handle_message(self.ws_alpha, {
            "type": "first_sighting",
            "mapId": "MAP1",
            "remoteId": "DRONE7",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "droneTs": 1000,
            "distanceFromZoneM": 10.0,
            "mappedId": "1sar7Dj"
        })
        await self.hub.disconnect(self.ws_alpha)

        self.assertEqual([], MANAGER_BROADCASTS)

    def _zone_from_latest_update(self, websocket, zone_id):
        updates = [
            json.loads(text)
            for text in websocket.sent_texts
            if json.loads(text).get("type") == "zone_update"
        ]
        self.assertTrue(updates)
        return next(zone for zone in updates[-1]["zones"] if zone["zoneId"] == zone_id)

    def _btrx_digest(self, now_ms, seq=1, **overrides):
        payload = {
            "type": "btrx_lob_digest",
            "v": 1,
            "mapId": "CLIENT-MAP",
            "zoneId": "spoofed-zone",
            "guid": "spoofed-guid",
            "sourceEpoch": "btrx-epoch-1",
            "seq": seq,
            "sampleTs": now_ms,
            "drone": "1sar7DjMtrc4td",
            "lobs": [
                {
                    "srcId": 50203,
                    "lat": 38.123456,
                    "lng": -122.654321,
                    "brg": 137.5,
                    "hw": 12.0,
                    "ts": now_ms - 150,
                    "rssi": -78,
                    "rng": 180,
                    "co": 76,
                    "cls": 1,
                    "tier": 1,
                }
            ],
            "ownSrcIds": [1201, 3344],
        }
        payload.update(overrides)
        return payload

    async def _activate_btrx(self, websocket, seq=1):
        await self.hub.handle_message(websocket, {
            "type": "heartbeat",
            "seq": seq,
            "lat": 39.1,
            "lng": -121.1,
            "btrxActive": True,
        })

    async def test_omitted_btrx_active_defaults_false_in_zone_update(self):
        alpha = self._zone_from_latest_update(self.ws_bravo, "zone-alpha")
        self.assertIn("btrxActive", alpha)
        self.assertFalse(alpha["btrxActive"])
        self.assertFalse(self.hub._connections[self.ws_alpha].btrx_active)

    async def test_btrx_active_transition_forces_immediate_zone_update(self):
        await self.hub.handle_message(self.ws_alpha, {
            "type": "heartbeat",
            "seq": 1,
            "lat": 39.11,
            "lng": -121.11,
        })
        await self.hub.handle_message(self.ws_alpha, {
            "type": "heartbeat",
            "seq": 2,
            "lat": 39.12,
            "lng": -121.12,
        })
        self.ws_bravo.sent_texts.clear()

        await self.hub.handle_message(self.ws_alpha, {
            "type": "heartbeat",
            "seq": 3,
            "lat": 39.13,
            "lng": -121.13,
            "btrxActive": True,
        })
        alpha = self._zone_from_latest_update(self.ws_bravo, "zone-alpha")
        self.assertTrue(alpha["btrxActive"])
        self.assertTrue(self.hub._connections[self.ws_alpha].btrx_active)

        self.ws_bravo.sent_texts.clear()
        await self.hub.handle_message(self.ws_alpha, {
            "type": "heartbeat",
            "seq": 4,
            "lat": 39.14,
            "lng": -121.14,
            "btrxActive": True,
        })
        self.assertFalse(any(
            json.loads(text).get("type") == "zone_update"
            for text in self.ws_bravo.sent_texts
        ))

        await self.hub.handle_message(self.ws_alpha, {
            "type": "heartbeat",
            "seq": 5,
            "lat": 39.15,
            "lng": -121.15,
            "btrxActive": False,
        })
        alpha = self._zone_from_latest_update(self.ws_bravo, "zone-alpha")
        self.assertFalse(alpha["btrxActive"])

    async def test_hello_btrx_active_is_broadcast_and_idle_clears_it(self):
        ws_charlie = FakeWebSocket()
        await self.hub.connect(ws_charlie)
        await self.hub.handle_message(ws_charlie, {
            "type": "hello",
            "mapId": "MAP1",
            "zoneId": "zone-charlie",
            "guid": "zone-charlie",
            "name": "Charlie",
            "lat": 39.3,
            "lng": -121.3,
            "btrxActive": True,
        })
        charlie = self._zone_from_latest_update(self.ws_bravo, "zone-charlie")
        self.assertTrue(charlie["btrxActive"])

        self.ws_bravo.sent_texts.clear()
        await self.hub.handle_message(ws_charlie, {
            "type": "idle",
            "reason": "no_active_drones",
        })
        charlie = self._zone_from_latest_update(self.ws_bravo, "zone-charlie")
        self.assertFalse(charlie["online"])
        self.assertFalse(charlie["btrxActive"])
        self.assertFalse(self.hub._zones_by_map["MAP1"]["zone-charlie"].btrx_active)

    async def test_btrx_lob_digest_fans_out_only_to_active_peers(self):
        now_ms = int(datetime.now(tz=UTC).timestamp() * 1000)
        ws_charlie = FakeWebSocket()
        await self.hub.connect(ws_charlie)
        await self.hub.handle_message(ws_charlie, {
            "type": "hello",
            "mapId": "MAP1",
            "zoneId": "zone-charlie",
            "guid": "zone-charlie",
            "name": "Charlie",
            "lat": 40.5,
            "lng": -122.5,
        })
        await self._activate_btrx(self.ws_alpha, seq=11)
        await self._activate_btrx(self.ws_bravo, seq=12)
        self.ws_alpha.sent_texts.clear()
        self.ws_bravo.sent_texts.clear()
        ws_charlie.sent_texts.clear()
        zone_updates_before = len(self.hub.zone_state_updates)

        await self.hub.handle_message(
            self.ws_alpha,
            self._btrx_digest(now_ms, seq=7),
        )

        bravo_messages = [json.loads(text) for text in self.ws_bravo.sent_texts]
        digest = next(
            item for item in bravo_messages
            if item.get("type") == "peer_btrx_lob_digest"
        )
        self.assertEqual("MAP1", digest["mapId"])
        self.assertEqual("zone-alpha", digest["fromZoneId"])
        self.assertEqual(7, digest["seq"])
        self.assertEqual("btrx-epoch-1", digest["sourceEpoch"])
        self.assertIn("receivedTs", digest)
        self.assertEqual(50203, digest["lobs"][0]["srcId"])
        self.assertEqual([1201, 3344], digest["ownSrcIds"])
        self.assertNotIn("zoneId", digest)
        self.assertNotIn("guid", digest)
        self.assertFalse(any(
            json.loads(text).get("type") == "peer_btrx_lob_digest"
            for text in self.ws_alpha.sent_texts
        ))
        self.assertFalse(any(
            json.loads(text).get("type") == "peer_btrx_lob_digest"
            for text in ws_charlie.sent_texts
        ))
        self.assertEqual(zone_updates_before, len(self.hub.zone_state_updates))
        self.assertNotIn("btrxActive", self.hub.zone_store[("MAP1", "zone-alpha")])

    async def test_btrx_lob_digest_requires_sender_btrx_active(self):
        now_ms = int(datetime.now(tz=UTC).timestamp() * 1000)
        await self._activate_btrx(self.ws_bravo, seq=21)
        before = len(self.ws_bravo.sent_texts)
        await self.hub.handle_message(self.ws_alpha, self._btrx_digest(now_ms))
        self.assertEqual(before, len(self.ws_bravo.sent_texts))

    async def test_btrx_lob_digest_rejects_duplicate_and_out_of_order_seq(self):
        now_ms = int(datetime.now(tz=UTC).timestamp() * 1000)
        await self._activate_btrx(self.ws_alpha, seq=31)
        await self._activate_btrx(self.ws_bravo, seq=32)
        await self.hub.handle_message(self.ws_alpha, self._btrx_digest(now_ms, seq=5))
        self.hub._connections[self.ws_alpha].last_btrx_digest_ms = 0
        before = len(self.ws_bravo.sent_texts)
        duplicate = self._btrx_digest(now_ms, seq=5)
        duplicate["lobs"][0]["brg"] = 10.0
        await self.hub.handle_message(self.ws_alpha, duplicate)
        older = self._btrx_digest(now_ms, seq=4)
        await self.hub.handle_message(self.ws_alpha, older)
        self.assertEqual(before, len(self.ws_bravo.sent_texts))

        self.hub._connections[self.ws_alpha].last_btrx_digest_ms = 0
        await self.hub.handle_message(self.ws_alpha, self._btrx_digest(now_ms, seq=6))
        messages = [json.loads(text) for text in self.ws_bravo.sent_texts[before:]]
        digest = next(
            item for item in messages
            if item.get("type") == "peer_btrx_lob_digest"
        )
        self.assertEqual(6, digest["seq"])

    async def test_btrx_lob_digest_rate_limit_drops_second_digest_within_two_seconds(self):
        now_ms = int(datetime.now(tz=UTC).timestamp() * 1000)
        await self._activate_btrx(self.ws_alpha, seq=41)
        await self._activate_btrx(self.ws_bravo, seq=42)
        await self.hub.handle_message(self.ws_alpha, self._btrx_digest(now_ms, seq=1))
        before = len(self.ws_bravo.sent_texts)
        await self.hub.handle_message(self.ws_alpha, self._btrx_digest(now_ms, seq=2))
        self.assertEqual(before, len(self.ws_bravo.sent_texts))

    async def test_btrx_lob_digest_drops_invalid_lob_entries_and_rejects_bad_envelope(self):
        now_ms = int(datetime.now(tz=UTC).timestamp() * 1000)
        await self._activate_btrx(self.ws_alpha, seq=51)
        await self._activate_btrx(self.ws_bravo, seq=52)
        payload = self._btrx_digest(now_ms, seq=1)
        payload["lobs"].append({
            "srcId": 0,
            "lat": 38.1,
            "lng": -122.6,
            "brg": 10.0,
            "hw": 8.0,
            "ts": now_ms,
        })
        before = len(self.ws_bravo.sent_texts)
        await self.hub.handle_message(self.ws_alpha, payload)
        digest = next(
            json.loads(text)
            for text in self.ws_bravo.sent_texts[before:]
            if json.loads(text).get("type") == "peer_btrx_lob_digest"
        )
        self.assertEqual(1, len(digest["lobs"]))
        self.assertEqual(50203, digest["lobs"][0]["srcId"])

        self.hub._connections[self.ws_alpha].last_btrx_digest_ms = 0
        before = len(self.ws_bravo.sent_texts)
        await self.hub.handle_message(
            self.ws_alpha,
            self._btrx_digest(now_ms, seq=2, v=2),
        )
        self.assertEqual(before, len(self.ws_bravo.sent_texts))

    async def test_btrx_lob_replay_is_bounded_and_requires_btrx_active(self):
        now_ms = int(datetime.now(tz=UTC).timestamp() * 1000)
        await self._activate_btrx(self.ws_alpha, seq=61)
        await self.hub.handle_message(self.ws_alpha, self._btrx_digest(now_ms, seq=9))

        ws_late = FakeWebSocket()
        await self.hub.connect(ws_late)
        await self.hub.handle_message(ws_late, {
            "type": "hello",
            "mapId": "MAP1",
            "zoneId": "zone-late",
            "guid": "zone-late",
            "name": "Late",
            "lat": 39.4,
            "lng": -121.4,
        })
        self.assertFalse(any(
            json.loads(text).get("type") == "peer_btrx_lob_digest"
            for text in ws_late.sent_texts
        ))

        ws_late.sent_texts.clear()
        await self._activate_btrx(ws_late, seq=62)
        replayed = [
            json.loads(text)
            for text in ws_late.sent_texts
            if json.loads(text).get("type") == "peer_btrx_lob_digest"
        ]
        self.assertEqual(1, len(replayed))
        self.assertEqual("zone-alpha", replayed[0]["fromZoneId"])
        self.assertEqual(9, replayed[0]["seq"])

        scope = self.hub._scope_key("legacy", "MAP1")
        stored = next(iter(self.hub._peer_btrx_by_map[scope].values()))
        stored["receivedTs"] = now_ms - self.hub.BTRX_LOB_RETENTION_MS - 1
        ws_late.sent_texts.clear()
        await self.hub._send_recent_btrx_lobs(ws_late, "legacy", "MAP1", now_ms)
        self.assertEqual([], ws_late.sent_texts)

    async def test_btrx_lob_digest_does_not_cross_organizations(self):
        now_ms = int(datetime.now(tz=UTC).timestamp() * 1000)
        hub = TestHub()
        org_a_socket = FakeWebSocket()
        org_b_socket = FakeWebSocket()
        await hub.connect(
            org_a_socket,
            types.SimpleNamespace(id="device-a", organization_id="org-a"),
        )
        await hub.connect(
            org_b_socket,
            types.SimpleNamespace(id="device-b", organization_id="org-b"),
        )
        for websocket, zone_id in (
            (org_a_socket, "zone-a"),
            (org_b_socket, "zone-b"),
        ):
            await hub.handle_message(websocket, {
                "type": "hello",
                "mapId": "SHARED-MAP",
                "zoneId": zone_id,
                "guid": zone_id,
                "name": zone_id,
                "lat": 39.1,
                "lng": -121.1,
                "btrxActive": True,
            })
        org_b_socket.sent_texts.clear()
        await hub.handle_message(org_a_socket, self._btrx_digest(now_ms, seq=1))
        self.assertFalse(any(
            json.loads(text).get("type") == "peer_btrx_lob_digest"
            for text in org_b_socket.sent_texts
        ))

    async def test_standalone_groups_ignore_btrx_active_and_do_not_relay_lobs(self):
        now_ms = int(datetime.now(tz=UTC).timestamp() * 1000)
        await self.hub.handle_message(self.ws_alpha, {
            "type": "hello",
            "mapId": "",
            "zoneId": "zone-alpha",
            "guid": "zone-alpha",
            "name": "Alpha",
            "lat": 39.15306,
            "lng": -121.13296,
            "btrxActive": True,
        })
        await self.hub.handle_message(self.ws_bravo, {
            "type": "hello",
            "mapId": "profile:home-default:incident:Training:op:1",
            "zoneId": "zone-bravo",
            "guid": "zone-bravo",
            "name": "Bravo",
            "lat": 39.15307,
            "lng": -121.13298,
            "btrxActive": True,
        })

        alpha = self.hub._connections[self.ws_alpha]
        bravo = self.hub._connections[self.ws_bravo]
        self.assertEqual(alpha.map_id, bravo.map_id)
        self.assertTrue(alpha.map_id.startswith("Standalone_"))
        self.assertFalse(alpha.btrx_active)
        self.assertFalse(bravo.btrx_active)

        await self.hub.handle_message(self.ws_alpha, {
            "type": "heartbeat",
            "seq": 1,
            "lat": 39.15306,
            "lng": -121.13296,
            "btrxActive": True,
        })
        await self.hub.handle_message(self.ws_bravo, {
            "type": "heartbeat",
            "seq": 2,
            "lat": 39.15307,
            "lng": -121.13298,
            "btrxActive": True,
        })
        self.assertFalse(alpha.btrx_active)
        self.assertFalse(bravo.btrx_active)

        self.ws_bravo.sent_texts.clear()
        await self.hub.broadcast_zone_update("legacy", alpha.map_id)
        alpha_zone = self._zone_from_latest_update(self.ws_bravo, "zone-alpha")
        bravo_zone = self._zone_from_latest_update(self.ws_bravo, "zone-bravo")
        self.assertFalse(alpha_zone["btrxActive"])
        self.assertFalse(bravo_zone["btrxActive"])

        self.ws_alpha.sent_texts.clear()
        self.ws_bravo.sent_texts.clear()
        await self.hub.handle_message(self.ws_alpha, self._btrx_digest(now_ms, seq=1))
        self.assertFalse(any(
            json.loads(text).get("type") == "peer_btrx_lob_digest"
            for text in self.ws_bravo.sent_texts
        ))
        self.assertFalse(any(
            json.loads(text).get("type") == "peer_btrx_lob_digest"
            for text in self.ws_alpha.sent_texts
        ))
        scope = self.hub._scope_key("legacy", alpha.map_id)
        self.assertFalse(self.hub._peer_btrx_by_map.get(scope))


class TrackerTokenNormalizationTest(unittest.TestCase):
    def test_normalize_tracker_token_trims_whitespace(self):
        self.assertEqual("abc123", normalize_tracker_token("  abc123 \n"))
        self.assertEqual("", normalize_tracker_token(None))


if __name__ == "__main__":
    unittest.main()
