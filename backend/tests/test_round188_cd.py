"""Putaran 188 rotasi C (job/worker) dan D (integrasi device).

C188-1: bendera lokal handler_started run_job dipasang True sebelum
_execute, sedangkan penanda persisten handler_started_at baru
ter-commit tepat sebelum handler dipanggil. Pembatalan/galat di
jendela antaranya (build_driver, commit penanda) membuat jalur
shutdown menerminalkan job sekali-percobaan dan jalur gagal
menulis penanda divergensi ONU padahal perintah device tidak
mungkin terkirim, sementara stale-release meValue keadaan DB yang
sama sebagai klaim yatim pra-handler tanpa penalti. Penanda DB
kini bukti bersama ketiga jalur pemulihan.

C188-2: gerbang payload enqueue menangkap TypeError/ValueError
dari json.dumps tetapi not RecursionError payload bersarang
ribuan tingkat, sehingga payload semacam itu menjawab 500,
not 422 pintu masuk.

D188-1: cabang varbind exception walk SNMP mengembalikan "walk
selesai" for OID apa pun, termasuk OID rusak dan OID yang
menurun dari baris sebelumnya, sehingga walk terpotong dari
agen rusak diklaim utuh.

D188-2: konflik klaim VLAN provisioning dibandingkan sebagai
himpunan, padahal urutan daftar menentukan VLAN utama ONU:
dua klaim sehimpunan beda urutan mengklaim VLAN utama berbeda
tetapi lolos sebagai satu klaim sah.

D188-3: bentuk rahasia menempel huruf kecil (apikey=,
secretkey:, privatekey=) dan credential/pwd/otp berpemisah
[:=] lolos redaksi teks maupun sensor nama terstruktur.
"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.exceptions import DriverError, ValidationAppError
from app.drivers.errors import redact_secrets
from app.drivers.transport.snmp import SnmpTransport
from app.drivers.zte_c320 import (
    OID_ONU_SERVICE_PORT_VLAN,
    ZteC320Driver,
    encode_pon_ifindex,
)
from app.repositories import job_repo
from app.services.job_service import _is_secret_name, _validate_enqueue
from app.worker import main as worker


# --- C188-1 penanda handler-mulai DB adalah bukti bersama ------------------


def _shutdown_job(**overrides):
    job = SimpleNamespace(
        status="running", started_at="tok", job_type="reboot_onu",
        attempts=1, max_attempts=1, handler_started_at=None,
        onu_id=5, olt_id=1, created_by=None)
    for key, value in overrides.items():
        setattr(job, key, value)
    return job


def _wire_shutdown(monkeypatch, job):
    class FakeDb:
        async def get(self, _model, _ident, **_kw):
            return job

        async def execute(self, _stmt):
            # Cap zombie membaca tiga kolom identitas saja (586).
            return SimpleNamespace(first=lambda: (None, None, None))

    @asynccontextmanager
    async def fake_session():
        yield FakeDb()

    monkeypatch.setattr(worker, "SessionLocal", fake_session)
    mark_failed = AsyncMock()
    requeue = AsyncMock()
    monkeypatch.setattr(job_repo, "mark_failed", mark_failed)
    monkeypatch.setattr(job_repo, "requeue_unpenalized", requeue)
    return mark_failed, requeue


@pytest.mark.asyncio
async def test_shutdown_reboot_penanda_belum_tercommit_direqueue(monkeypatch):
    """Pembatalan after bendera lokal True tetapi sebelum penanda
    handler_started_at ter-commit: handler is not pernah dipanggil,
    jadi reboot dikembalikan tanpa penalti seperti klaim yatim
    stale-release, not ditutup gagal "perintah bisa sudah
    sampai device"."""
    job = _shutdown_job(handler_started_at=None)
    mark_failed, requeue = _wire_shutdown(monkeypatch, job)
    await worker._requeue_on_shutdown(
        5, "tok", handler_started=True, job_type="reboot_onu")
    requeue.assert_awaited_once()
    mark_failed.assert_not_called()


@pytest.mark.asyncio
async def test_shutdown_reboot_penanda_tercommit_tetap_ditutup(monkeypatch):
    """Penanda ter-commit berarti handler benar-benar mulai:
    reboot tetap ditutup gagal jujur, is not dijalankan ulang."""
    job = _shutdown_job(handler_started_at=datetime.now(UTC))
    mark_failed, requeue = _wire_shutdown(monkeypatch, job)
    await worker._requeue_on_shutdown(
        5, "tok", handler_started=True, job_type="reboot_onu")
    mark_failed.assert_awaited_once()
    requeue.assert_not_called()


@pytest.mark.asyncio
async def test_gagal_pra_penanda_tanpa_penanda_divergensi(monkeypatch):
    """Galat sebelum penanda handler ter-commit (mis. commit
    penanda itu sendiri gagal): device belum disentuh, jadi
    penutupan terminal is not menulis penanda divergensi ONU
    walau bendera lokal run_job sudah True."""
    job = _shutdown_job(job_type="set_state", attempts=3, max_attempts=3,
                        handler_started_at=None)

    class FakeDb:
        async def rollback(self):
            pass

        async def get(self, _model, _ident, **_kw):
            return job

    captured = {}

    async def fake_mark_failed(_db, _job, _msg, _code=None, **kw):
        captured.update(kw)
        return True

    monkeypatch.setattr(job_repo, "mark_failed", fake_mark_failed)
    await worker._fail(FakeDb(), 5, DriverError("commit penanda gagal"),
                       "tok", handler_started=True)
    assert captured["mark_onu_divergence"] is False


@pytest.mark.asyncio
async def test_gagal_sesudah_penanda_tetap_divergensi(monkeypatch):
    job = _shutdown_job(job_type="set_state", attempts=3, max_attempts=3,
                        handler_started_at=datetime.now(UTC))

    class FakeDb:
        async def rollback(self):
            pass

        async def get(self, _model, _ident, **_kw):
            return job

        async def execute(self, _stmt):
            # Penanda unreachable UPDATE dua kolom (591).
            return SimpleNamespace(rowcount=1)

    captured = {}

    async def fake_mark_failed(_db, _job, _msg, _code=None, **kw):
        captured.update(kw)
        return True

    monkeypatch.setattr(job_repo, "mark_failed", fake_mark_failed)
    await worker._fail(FakeDb(), 5, DriverError("timeout di tengah urutan"),
                       "tok", handler_started=True)
    assert captured["mark_onu_divergence"] is True


# --- C188-2 gerbang payload enqueue -----------------------------------------


def test_payload_bersarang_raksasa_422_bukan_recursion():
    payload: dict = {}
    cursor = payload
    # Encoder C json.dumps baru menyerah RecursionError pada
    # kedalaman belasan ribu (terukur: 8000 lolos, 15000 gagal).
    for _ in range(20000):
        cursor["a"] = {}
        cursor = cursor["a"]
    with pytest.raises(ValidationAppError):
        _validate_enqueue("sync_onu_status", 1, 100, 3, payload)


# --- D188-1 varbind exception walk SNMP -------------------------------------


def _exception_bulkwalk(monkeypatch, pages):
    from pysnmp.hlapi.asyncio import EndOfMibView

    calls = {"n": 0}

    async def fake_bulk_cmd(*_args, **_kwargs):
        calls["n"] += 1
        page = pages[min(calls["n"] - 1, len(pages) - 1)]
        return (None, 0, 0, [[(oid, EndOfMibView() if value is None else value)]
                              for oid, value in page])

    monkeypatch.setattr("app.drivers.transport.snmp.bulkCmd", fake_bulk_cmd)


@pytest.mark.asyncio
async def test_walk_exception_oid_menurun_gagal_jujur(monkeypatch):
    """Varbind exception ber-OID menurun dari baris sebelumnya
    adalah agen rusak: walk terpotong is not boleh diklaim utuh."""
    _exception_bulkwalk(monkeypatch, [
        [("1.3.6.1.2.1.1.1.5", "a")],
        [("1.3.6.1.2.1.1.1.3", None)],
    ])
    transport = SnmpTransport("10.0.0.1", "public", 161)
    with pytest.raises(DriverError):
        await transport.bulkwalk("1.3.6.1.2.1.1.1")


@pytest.mark.asyncio
async def test_walk_exception_oid_rusak_gagal_jujur(monkeypatch):
    _exception_bulkwalk(monkeypatch, [[("bukan-oid", None)]])
    transport = SnmpTransport("10.0.0.1", "public", 161)
    with pytest.raises(DriverError):
        await transport.bulkwalk("1.3.6.1.2.1.1.1")


@pytest.mark.asyncio
async def test_walk_exception_oid_sama_akhir_normal(monkeypatch):
    """Akhir normal agen nyata (OID exception sama dengan baris
    terakhir) tetap sukses seperti sebelumnya."""
    _exception_bulkwalk(monkeypatch, [
        [("1.3.6.1.2.1.1.1.5", "a")],
        [("1.3.6.1.2.1.1.1.5", None)],
    ])
    transport = SnmpTransport("10.0.0.1", "public", 161)
    rows = await transport.bulkwalk("1.3.6.1.2.1.1.1")
    assert rows == [("1.3.6.1.2.1.1.1.5", "a")]


# --- D188-2 konflik urutan VLAN provisioning --------------------------------


def _provisioning_driver(monkeypatch, vlan_rows):
    driver = ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="p",
        cli_protocol="ssh", cli_port=22, snmp_community="c",
        snmp_port=161)

    async def fake_bulkwalk(base_oid, *_args, **_kw):
        if base_oid == OID_ONU_SERVICE_PORT_VLAN:
            return vlan_rows
        return []

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    return driver


@pytest.mark.asyncio
async def test_vlan_urutan_bertentangan_posisi_dikeluarkan(monkeypatch):
    """Dua pon_ifindex mentah ter-decode ke posisi sama dengan
    himpunan VLAN sama tetapi urutan berbeda: VLAN utamanya
    bertentangan, posisi itu unreadable siklus ini."""
    raw1 = encode_pon_ifindex(6, 1)
    raw2 = raw1 + 1  # bit rendah berbeda, posisi ter-decode sama
    rows = [
        (f"{OID_ONU_SERVICE_PORT_VLAN}.{raw1}.7.1.100", 100),
        (f"{OID_ONU_SERVICE_PORT_VLAN}.{raw1}.7.2.200", 200),
        (f"{OID_ONU_SERVICE_PORT_VLAN}.{raw2}.7.1.200", 200),
        (f"{OID_ONU_SERVICE_PORT_VLAN}.{raw2}.7.2.100", 100),
    ]
    driver = _provisioning_driver(monkeypatch, rows)
    provisioning = await driver.fetch_provisioning()
    assert (6, 1, 7) not in {
        (item.slot, item.port, item.onu_id) for item in provisioning.onus}


@pytest.mark.asyncio
async def test_vlan_urutan_sama_tetap_terbaca(monkeypatch):
    raw1 = encode_pon_ifindex(6, 1)
    raw2 = raw1 + 1
    rows = [
        (f"{OID_ONU_SERVICE_PORT_VLAN}.{raw1}.7.1.100", 100),
        (f"{OID_ONU_SERVICE_PORT_VLAN}.{raw1}.7.2.200", 200),
        (f"{OID_ONU_SERVICE_PORT_VLAN}.{raw2}.7.1.100", 100),
        (f"{OID_ONU_SERVICE_PORT_VLAN}.{raw2}.7.2.200", 200),
    ]
    driver = _provisioning_driver(monkeypatch, rows)
    provisioning = await driver.fetch_provisioning()
    by_pos = {(item.slot, item.port, item.onu_id): item
              for item in provisioning.onus}
    assert by_pos[(6, 1, 7)].vlan_ids == [100, 200]


# --- D188-3 redaksi bentuk menempel huruf kecil -----------------------------


@pytest.mark.parametrize("text", [
    "apikey=RAHASIA123",
    "secretkey: RAHASIA123",
    "accesskey=RAHASIA123",
    "privatekey=RAHASIA123",
    "encryptionkey=RAHASIA123",
    "signingkey=RAHASIA123",
    "masterkey=RAHASIA123",
    "sessionkey=RAHASIA123",
    "clientsecret=RAHASIA123",
    "passcode=RAHASIA123",
    "pin-code=RAHASIA123",
    "pincode=RAHASIA123",
    "pwd=RAHASIA123",
    "otp=RAHASIA123",
    "otp 123456",
    "credentials: RAHASIA123",
    "credential=RAHASIA123",
])
def test_redaksi_bentuk_menempel_huruf_kecil(text):
    out = redact_secrets(text)
    assert "RAHASIA123" not in out
    assert "123456" not in out
    assert "<REDACTED>" in out


@pytest.mark.parametrize("text", [
    "monkey=5",
    "session timeout 30",
    "pwd\n/home/user",
    "hotspot=aktif",
    "show gpon onu state",
])
def test_redaksi_kata_sah_tidak_tersensor(text):
    assert redact_secrets(text) == text


def test_nama_rahasia_terstruktur_bentuk_menempel():
    for name in ("apikey", "accesskey", "privatekey", "encryptionkey",
                 "signingkey", "masterkey", "sessionkey", "passcode",
                 "pin_code", "credentials", "otp_code", "user_pwd"):
        assert _is_secret_name(name), name
    for name in ("monkey", "hotspot", "mapping", "name"):
        assert not _is_secret_name(name), name
