"""Putaran 311 (rotasi C job/worker + D integrasi perangkat).

C311-1: paginasi fault GenieACS tanpa batas total — NBI/proxy
yang terus mengembalikan halaman penuh ber-_id baru membuat
loop paginasi berjalan tanpa ujung dan cache tidak pernah
terisi; himpunan yang tidak terbukti lengkap wajib gagal
transien jujur sesudah batas total, bukan daftar parsial.

C311-2: badan respons NBI GenieACS tanpa batas ukuran —
proxy/NBI rusak yang mengembalikan badan raksasa menumpuk
memori worker/API; keluaran CLI (cap_output) dan walk SNMP
(MAX_WALK_ROWS) sudah berbatas, jalur HTTP NBI belum.

D311-1: redact_secrets membocorkan community/kunci bentuk
Huawei: `snmp-agent community read/write <nilai>` meredaksi
kata mode-nya, `params securityname <nilai>` tidak punya
kata kunci, dan `authentication-mode md5/sha [cipher]
<nilai>` (ntp-service, usm-user) lolos utuh.

D311-2: batas putaran walk SNMP (MAX_WALK_ROUNDS 20.000)
lebih kecil dari batas barisnya (MAX_WALK_ROWS 200.000):
walk v1 satu baris per putaran dan walk v2c ber-repetisi
menurun sesudah retry timeout gagal "melebihi putaran;
agen rusak" pada tabel sah yang barisnya masih di bawah
batas baris. Batas yang benar adalah baris + tenggat
waktu; tiap putaran sukses wajib maju (OID naik tegas).
"""

import json

import httpx
import pytest

from app.core.exceptions import DriverError
from app.drivers.errors import redact_secrets
from app.drivers.transport import snmp as snmp_transport
from app.drivers.transport.snmp import SnmpTransport
from app.services import genieacs_service
from app.services.genieacs_service import AcsError, GenieAcsClient

BASE = "1.3.6.1.4.1.3902.1015.2.1.1.3.1.4"


# --- D311-1: redaksi bentuk Huawei ------------------------------------------


@pytest.mark.parametrize("line,secret", [
    ("snmp-agent community read MyComm123", "MyComm123"),
    ("snmp-agent community write MyComm123 mib-view allview", "MyComm123"),
    ("snmp-agent community read cipher MyComm123", "MyComm123"),
    ("snmp-agent target-host trap address udp-domain 10.0.0.1 "
     "params securityname MyComm123 v2c", "MyComm123"),
    ("ntp-service authentication-keyid 5 authentication-mode md5 abc123",
     "abc123"),
    ("snmp-agent usm-user v3 bob grp authentication-mode sha cipher "
     "authpass1 privacy-mode aes256 cipher privpass1", "authpass1"),
])
def test_d311_1_redaksi_bentuk_huawei(line, secret):
    out = redact_secrets(line)
    assert secret not in out
    assert "<REDACTED>" in out


def test_d311_1_redaksi_huawei_tidak_menelan_bentuk_sah():
    # Mode autentikasi tanpa nilai rahasia bukan rahasia.
    assert redact_secrets("authentication-mode radius") == \
        "authentication-mode radius"
    # Bentuk Cisco/ZTE lama tetap teredaksi nilainya.
    assert redact_secrets("snmp-server community MyComm123 ro") == \
        "snmp-server community <REDACTED> ro"
    # Teks bebas tanpa rahasia tidak berubah.
    assert redact_secrets("snmp-agent trap enable") == \
        "snmp-agent trap enable"


# --- D311-2: batas putaran walk SNMP ----------------------------------------


class EndOfMibView:
    pass


class _OneRowBulkCmd:
    """Satu baris per putaran GETBULK (agen lambat ber-repetisi kecil)."""

    def __init__(self, total_rows):
        self.total_rows = total_rows
        self.calls = 0

    async def __call__(self, engine, auth, target, ctx, non_repeaters,
                       max_reps, obj, lexicographicMode=False):
        self.calls += 1
        if self.calls <= self.total_rows:
            return None, None, 0, [[(f"{BASE}.{self.calls}", "v")]]
        return None, None, 0, [[(f"{BASE}.{self.total_rows}",
                                  EndOfMibView())]]


@pytest.mark.asyncio
async def test_d311_2_bulkwalk_putaran_melewati_batas_putaran_lama(
        monkeypatch):
    # Batas putaran lama dijepit kecil: walk sah 10 baris satu
    # baris per putaran tidak boleh gagal karena hitungan
    # putaran, selama baris dan tenggat waktu masih di dalam
    # batasnya.
    monkeypatch.setattr(
        snmp_transport, "MAX_WALK_ROUNDS", 3, raising=False)
    monkeypatch.setattr(snmp_transport, "bulkCmd", _OneRowBulkCmd(10))
    rows = await SnmpTransport("192.0.2.1", "c").bulkwalk(BASE)
    assert len(rows) == 10


class _FakeObjectType:
    def __init__(self, oid, value):
        self._pair = (oid, value)

    def __iter__(self):
        return iter(self._pair)

    def __getitem__(self, i):
        return self._pair[i]


@pytest.mark.asyncio
async def test_d311_2_walk_v1_putaran_melewati_batas_putaran_lama(
        monkeypatch):
    monkeypatch.setattr(
        snmp_transport, "MAX_WALK_ROUNDS", 3, raising=False)
    calls = {"n": 0}

    async def fake_next_cmd(engine, auth, target, ctx, obj):
        calls["n"] += 1
        if calls["n"] <= 10:
            return None, None, 0, [
                _FakeObjectType(f"{BASE}.{calls['n']}", "v")]
        return None, 2, 1, []

    monkeypatch.setattr(snmp_transport, "nextCmd", fake_next_cmd)
    rows = await SnmpTransport(
        "192.0.2.1", "c", version="1").bulkwalk(BASE)
    assert len(rows) == 10


# --- C311-2: badan respons NBI berbatas --------------------------------------


def _client(handler):
    return GenieAcsClient(
        "http://127.0.0.1:7559",
        transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_c311_2_respons_nbi_raksasa_gagal_transien(monkeypatch):
    monkeypatch.setattr(
        genieacs_service, "MAX_NBI_RESPONSE_BYTES", 64, raising=False)
    body = json.dumps([{"_id": "x" * 200}])

    def handler(request):
        return httpx.Response(200, content=body,
                              headers={"content-type": "application/json"})

    with pytest.raises(AcsError) as caught:
        await _client(handler).list_devices()
    assert caught.value.transient is True


@pytest.mark.asyncio
async def test_c311_2_respons_nbi_normal_tetap_lolos(monkeypatch):
    monkeypatch.setattr(
        genieacs_service, "MAX_NBI_RESPONSE_BYTES", 64, raising=False)

    def handler(request):
        return httpx.Response(200, json=[])

    assert await _client(handler).list_devices() == []


# --- C311-1: paginasi fault berbatas total -----------------------------------


@pytest.mark.asyncio
async def test_c311_1_paginasi_fault_melewati_batas_total(monkeypatch):
    monkeypatch.setattr(genieacs_service, "FAULTS_PAGE_SIZE", 2)
    monkeypatch.setattr(
        genieacs_service, "MAX_FAULTS_TOTAL", 6, raising=False)
    client = GenieAcsClient("http://127.0.0.1:7559")
    calls = {"n": 0}

    async def fake_request(method, path, body=None, timeout=10.0):
        calls["n"] += 1
        if calls["n"] <= 10:
            base = (calls["n"] - 1) * 2
            return [{"_id": f"f{base + 1}", "device": "d1"},
                    {"_id": f"f{base + 2}", "device": "d1"}]
        return [{"_id": "f21", "device": "d1"}]

    monkeypatch.setattr(client, "_request", fake_request)
    with pytest.raises(AcsError) as caught:
        await client.faults()
    assert caught.value.transient is True
