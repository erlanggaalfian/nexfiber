"""Putaran 141 area E/F: proyeksi WAN derive TR-069, dedupe backup
ramping, dan ambang cap terlihat 9-minute time limit.

E141-1: derive WAN Detail ONU only membaca subtree WANDevice +
identitas serial/IP manajemen, tetapi get_device download pohon
penuh device (400 KB HG8145V5 produksi; VoiceService dan
LANDevice saja 295 KB yang is not dibaca derive). Jalur derive
kini meminta proyeksi WAN_PROJECTION (53 KB terukur, entri WAN
identik); panel dan job tetap pohon penuh.

E141-2: dedupe backup_olt_config membaca entitas penuh hanya
for membandingkan checksum, ikut men-detoast config_text
terenkripsi ~4,5 MB per job backup. Kini only (id, checksum,
size_bytes).

E141-3: SEEN_STAMP_MAX_AGE 4 -> 9-minute time limit. Laju sentuh last_seen
terukur ~460 UPDATE/menit for 2.308 ONU online; ambang baru
memotongnya separuh sementara kesegaran operasional tetap
dijaga status poll 1-minute time limit (last_seen only tampilan/sortir).
"""

import hashlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.signal import SEEN_STAMP_MAX_AGE, sync_stamp_stale
from app.services import genieacs_service as acs
from app.services import sync_service, tr069_service

DEVICE_ID = "00259E-HG8145V5-4857544315FEC6B1"
SERIAL = "HWTC15FEC6B1"


def _v(value):
    return {"_value": value}


def _wan_device():
    return {
        "1": {
            "WANConnectionDevice": {
                "1": {
                    "WANPPPConnection": {
                        "1": {
                            "Name": _v("internet"),
                            "Enable": _v(True),
                            "Username": _v("pelanggan@isp"),
                            "Password": _v("rahasia-pppoe"),
                            "ConnectionStatus": _v("Connected"),
                            "ConnectionType": _v("IP_Routed"),
                            "ExternalIPAddress": _v("172.29.10.5"),
                            "X_HW_VLAN": _v(15),
                            "NATEnabled": _v(True),
                            "X_HW_SERVICELIST": _v("INTERNET"),
                        },
                    },
                    "WANIPConnection": {
                        "2": {
                            "Name": _v("TR069"),
                            "Enable": _v(True),
                            "ConnectionType": _v("IP_Routed"),
                            "AddressingType": _v("DHCP"),
                            "ExternalIPAddress": _v("10.111.199.172"),
                            "ConnectionStatus": _v("Connected"),
                            "X_HW_SERVICELIST": _v("TR069"),
                        },
                    },
                },
            },
        },
    }


def _full_device():
    return {
        "_id": DEVICE_ID,
        "_lastInform": "2026-12-07T11:50:00.000Z",
        "_registered": "2026-12-01T00:00:00.000Z",
        "InternetGatewayDevice": {
            "DeviceInfo": {
                "SerialNumber": _v("4857544315FEC6B1"),
                "Manufacturer": _v("Huawei"),
                "ModelName": _v("HG8145V5"),
                "UpTime": _v(123456),
            },
            "ManagementServer": {
                "ConnectionRequestURL": _v("http://10.111.199.172:7547/"),
            },
            "WANDevice": _wan_device(),
            # Subtree besar yang tidak dibaca derive: panel tetap
            # membutuhkannya, derive tidak.
            "Services": {"VoiceService": {"1": {"VoiceProfile": {"1": {
                "SIP": {"ProxyServer": _v("sip.example")}}}}}},
            "LANDevice": {"1": {"WLANConfiguration": {"1": {
                "SSID": _v("WiFiPelanggan")}}}},
        },
    }


def _projected_device():
    full = _full_device()
    igd = full["InternetGatewayDevice"]
    return {
        "_id": full["_id"],
        "_lastInform": full["_lastInform"],
        "_registered": full["_registered"],
        "InternetGatewayDevice": {
            "DeviceInfo": {"SerialNumber": igd["DeviceInfo"]["SerialNumber"]},
            "ManagementServer": {
                "ConnectionRequestURL":
                    igd["ManagementServer"]["ConnectionRequestURL"]},
            "WANDevice": igd["WANDevice"],
        },
    }


def _client_returning(payload, captured):
    client = acs.GenieAcsClient("http://127.0.0.1:7559")

    async def fake_request(method, path, body=None, timeout=10.0):
        captured.append(path)
        return payload

    client._request = fake_request
    return client


@pytest.mark.asyncio
async def test_get_device_proyeksi_diteruskan_ke_nbi():
    captured = []
    client = _client_returning([_projected_device()], captured)
    raw = await client.get_device(
        DEVICE_ID, projection=acs.WAN_PROJECTION)
    assert raw["_id"] == DEVICE_ID
    assert "projection=" in captured[0]
    assert "InternetGatewayDevice.WANDevice" in captured[0]
    # Tanpa proyeksi (panel/job): pohon penuh, tanpa parameter.
    captured.clear()
    client2 = _client_returning([_full_device()], captured)
    await client2.get_device(DEVICE_ID)
    assert "projection=" not in captured[0]


def _panel_device(extra: bool = False):
    """Dokumen sekelas proyeksi panel: subtree yang dibaca
    device_summary, dengan cap waktu per node."""
    def vt(value, ts):
        return {"_value": value, "_timestamp": ts}

    doc = {
        "_id": DEVICE_ID,
        "_lastInform": "2026-12-09T11:21:17.489Z",
        "_registered": "2026-12-01T00:00:00.000Z",
        "InternetGatewayDevice": {
            "DeviceInfo": {
                "SerialNumber": vt("4857544315FEC6B1",
                                   "2026-12-09T11:21:17.491Z"),
                "Manufacturer": vt("Huawei", "2026-12-09T11:20:00.000Z"),
                "ModelName": vt("HG8145V5", "2026-12-09T11:20:00.000Z"),
                "DeviceLog": vt("log baris", "2026-12-09T10:00:00.000Z"),
            },
            "ManagementServer": {
                "ConnectionRequestURL": vt(
                    "http://10.111.199.172:7547/",
                    "2026-12-09T11:21:17.491Z"),
                "PeriodicInformInterval": vt(300, "2026-12-09T11:21:17.491Z"),
            },
            "WANDevice": _wan_device(),
            "LANDevice": {"1": {
                "_timestamp": "2026-12-09T11:20:16.919Z",
                "Hosts": {"Host": {"1": {
                    "MACAddress": vt("AA:BB:CC:DD:EE:FF",
                                     "2026-12-09T11:20:16.921Z"),
                    "IPAddress": vt("192.168.100.3",
                                    "2026-12-09T11:20:16.921Z"),
                }}},
                "WLANConfiguration": {"1": {
                    "SSID": vt("WiFiPelanggan", "2026-12-09T11:19:00.000Z"),
                }},
            }},
            "Services": {"VoiceService": {"1": {"VoiceProfile": {"1": {
                "SIP": {"ProxyServer": vt("sip.example",
                                          "2026-12-09T09:00:00.000Z")}}}}}},
        },
    }
    if extra:
        # Subtree yang tidak dibaca ringkasan panel: pohon penuh
        # membawanya, proyeksi tidak, ringkasan harus identik.
        doc["InternetGatewayDevice"]["X_HW_Extra"] = {
            "Blob": vt("x" * 5000, "2026-12-09T11:21:17.491Z")}
        doc["InternetGatewayDevice"]["Services"]["VoiceService"]["1"][
            "Capabilities"] = {"MaxLineCount": vt(2, "2026-12-09T09:00:00.000Z")}
    return doc


def test_panel_projection_mencakup_bacaan_ringkasan():
    for path in (
            "InternetGatewayDevice.ManagementServer",
            "InternetGatewayDevice.DeviceInfo",
            "InternetGatewayDevice.WANDevice",
            "InternetGatewayDevice.LANDevice.1.Hosts",
            "InternetGatewayDevice.LANDevice.1.WiFi",
            "InternetGatewayDevice.UserInterface",
            "InternetGatewayDevice.X_HW_Security",
            "InternetGatewayDevice.X_FH_ACL",
            "InternetGatewayDevice.Services.VoiceService.1.VoiceProfile",
            "VirtualParameters.OpticalPower"):
        assert path in acs.PANEL_PROJECTION, path
    # Setiap path bagian yang capnya dilaporkan berada di bawah
    # salah satu awalan proyeksi (VoiceService.1 utuh tidak
    # diproyeksikan, hanya VoiceProfile-nya: cap bagian suara
    # dibaca dari subtree VoiceProfile yang terproyeksi).
    prefixes = [p for p in acs.PANEL_PROJECTION.split(",") if p]
    for section in acs.PANEL_SECTION_PATHS:
        assert any(section == p or section.startswith(p + ".")
                   or p.startswith(section + ".") for p in prefixes), section


def test_ringkasan_panel_identik_dengan_pohon_penuh():
    assert acs.device_summary(_panel_device()) == \
        acs.device_summary(_panel_device(extra=True))
    summary = acs.device_summary(_panel_device())
    assert summary["periodic_inform_interval"] == 300
    assert summary["hosts"][0]["ip"] == "192.168.100.3"


def test_section_timestamps_maksimum_dan_jujur_kosong():
    ts = acs.section_timestamps(_panel_device())
    info_ms = int(datetime(2026, 12, 9, 11, 21, 17, 491000,
                           tzinfo=UTC).timestamp() * 1000)
    assert ts["InternetGatewayDevice.DeviceInfo"] == info_ms
    hosts_ms = int(datetime(2026, 12, 9, 11, 20, 16, 921000,
                            tzinfo=UTC).timestamp() * 1000)
    assert ts["InternetGatewayDevice.LANDevice.1.Hosts"] == hosts_ms
    # Bagian yang belum pernah dimuat: None (basi), bukan segar.
    assert ts["InternetGatewayDevice.X_FH_ACL"] is None
    assert ts["InternetGatewayDevice.UserInterface"] is None
    # Pohon rusak tidak meledak.
    rusak = acs.section_timestamps(
        {"InternetGatewayDevice": {"DeviceInfo": "bukan-dict"}})
    assert rusak["InternetGatewayDevice.DeviceInfo"] is None
    assert acs.section_timestamps({})[
        "InternetGatewayDevice.WANDevice.1"] is None


@pytest.mark.asyncio
async def test_verified_device_jalur_panel_memakai_proyeksi_panel():
    captured = []
    client = _client_returning([_panel_device()], captured)
    onu = SimpleNamespace(
        genieacs_device_id=DEVICE_ID, serial_number=SERIAL,
        pppoe_username=None)
    device_id, raw = await tr069_service._verified_device(
        client, onu, "10.111.199.172",
        projection=acs.PANEL_PROJECTION)
    assert device_id == DEVICE_ID
    assert "projection=" in captured[0]
    assert "VirtualParameters.OpticalPower" in captured[0]
    assert acs.device_summary(raw)["periodic_inform_interval"] == 300


@pytest.mark.asyncio
async def test_refresh_task_memakai_timeout_45_detik():
    """POST task refresh menunggu sesi CPE mengeksekusi
    refreshObject; pemindaian LANDevice.1 FiberHome terukur
    22,4 seconds (ONU 1701, 2026-12-09), jadi batas 15 seconds lama
    menjawab ReadTimeout dan job refresh gagal walau ACS sehat.
    Refresh kini 45 seconds setoken add/delete_object."""
    captured = []
    client = acs.GenieAcsClient("http://127.0.0.1:7559")

    async def fake_request_status(method, path, body=None, timeout=10.0):
        captured.append((method, path, timeout))
        if method == "POST":
            return 200, {"_id": "task-1"}
        # Verifikasi fault/queue sesudah task: daftar kosong sah.
        return 200, []

    client._request_status = fake_request_status
    await client.refresh(DEVICE_ID, "InternetGatewayDevice.LANDevice.1")
    posts = [c for c in captured if c[0] == "POST"]
    assert posts[-1][2] == 45.0
    await client.refresh_interfaces(DEVICE_ID)
    posts = [c for c in captured if c[0] == "POST"]
    assert posts[-1][2] == 45.0


def test_derive_dari_proyeksi_identik_dengan_pohon_penuh():
    full = _full_device()
    projected = _projected_device()
    assert acs.wan_entries(projected) == acs.wan_entries(full)
    derived_full = tr069_service._derive_from_device(full)
    derived_proj = tr069_service._derive_from_device(projected)
    assert derived_proj == derived_full
    assert derived_proj["wan_mode"] == "pppoe"
    assert derived_proj["ip_address"] == "10.111.199.172"
    client = acs.GenieAcsClient("http://127.0.0.1:7559")
    assert client.serial_matches(SERIAL, projected)
    assert client.ip_matches("10.111.199.172", projected)
    assert client.pppoe_matches("pelanggan@isp", projected)


@pytest.mark.asyncio
async def test_verified_device_jalur_derive_memakai_proyeksi():
    captured = []
    client = _client_returning([_projected_device()], captured)
    onu = SimpleNamespace(
        genieacs_device_id=DEVICE_ID, serial_number=SERIAL,
        pppoe_username=None)
    device_id, raw = await tr069_service._verified_device(
        client, onu, "10.111.199.172",
        projection=acs.WAN_PROJECTION)
    assert device_id == DEVICE_ID
    assert "projection=" in captured[0]
    assert tr069_service._derive_from_device(raw)["wan_mode"] == "pppoe"
    # Jalur tanpa proyeksi (job) tetap pohon penuh.
    captured.clear()
    client2 = _client_returning([_full_device()], captured)
    device_id2, _raw2 = await tr069_service._verified_device(
        client2, onu, "10.111.199.172")
    assert device_id2 == DEVICE_ID
    assert "projection=" not in captured[0]


@pytest.mark.asyncio
async def test_dedupe_backup_tidak_membaca_config_text():
    config = "hostname OLT\n!"
    captured = {}

    class _Result:
        def first(self):
            return SimpleNamespace(
                id=77, size_bytes=len(config.encode()),
                checksum=hashlib.sha256(config.encode()).hexdigest())

    class FakeDb:
        added = []

        async def execute(self, stmt):
            captured["stmt"] = str(stmt)
            return _Result()

        def add(self, obj):
            self.added.append(obj)

        async def flush(self):
            pass

    class FakeDriver:
        async def backup_config(self):
            return config

    olt = SimpleNamespace(id=8, status="online", last_sync_at=None,
                          last_error=None)
    out = await sync_service.backup_olt_config(
        FakeDb(), olt, FakeDriver(), "schedule")
    assert out["backup_id"] == 77
    assert out["unchanged"] is True
    assert "checksum" in captured["stmt"]
    assert "config_text" not in captured["stmt"]


def test_seen_stamp_ambang_sembilan_menit():
    # Ambang naik lagi ke 29 menit di putaran 213 (tesnya di
    # test_round213_ef); fungsi ini menjaga semantik
    # sync_stamp_stale terhadap ambang yang berlaku.
    assert SEEN_STAMP_MAX_AGE == timedelta(minutes=29)
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    # Cap 6 menit lalu: di bawah ambang tidak disentuh lagi.
    assert sync_stamp_stale(
        now - timedelta(minutes=6), now, SEEN_STAMP_MAX_AGE) is False
    assert sync_stamp_stale(
        now - timedelta(minutes=30), now, SEEN_STAMP_MAX_AGE) is True
    assert sync_stamp_stale(None, now, SEEN_STAMP_MAX_AGE) is True


# --- F141: suite DB di server membuka cacat rowcount RETURNING ----
# cancel_pending_for_olt membaca result.rowcount pada hasil
# UPDATE...RETURNING asyncpg (ChunkedIteratorResult tanpa
# rowcount): hapus/nonaktifkan OLT tanpa job pending meledak
# AttributeError. Tes DB-nya selama ini dilewati lokal.

class _ChunkedResult:
    """Meniru ChunkedIteratorResult: punya all(), tanpa rowcount."""

    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return list(self._rows)


class _FakeDb:
    def __init__(self, rows):
        self._rows = rows
        self.calls = 0

    async def execute(self, stmt):
        self.calls += 1
        return _ChunkedResult(self._rows)


@pytest.mark.asyncio
async def test_cancel_pending_tanpa_job_pending_tidak_meledak():
    from app.repositories import job_repo

    db = _FakeDb([])
    assert await job_repo.cancel_pending_for_olt(db, 42) == 0
    assert db.calls == 1


@pytest.mark.asyncio
async def test_cancel_pending_menghitung_baris_returning():
    from app.repositories import job_repo

    rows = [SimpleNamespace(onu_id=7, job_type="sync_unconfigured"),
            SimpleNamespace(onu_id=8, job_type="sync_unconfigured")]
    db = _FakeDb(rows)
    assert await job_repo.cancel_pending_for_olt(db, 42) == 2
