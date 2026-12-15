"""Putaran 272 rotasi C+D.

C272-1: backup yang dibatalkan operator dibangkitkan lagi catch-up.
C272-2: parse int scheduler/konkurensi menerima underscore dan
digit Unicode sebagai angka sah.
C272-3: gerbang interval save menilai waktu job dibuat, bukan
waktu save selesai.
D272-1: token tipe nilai perangkat (cipher/simple/hash/level/type)
bukan awalan redaksi sehingga nilainya lolos.
D272-2: sandi URL ber-@ bocor ekornya sesudah @ pertama.
D272-3: PSK berlabel akhiran dan berawalan tipe lolos redaksi.
D272-4: nilai privasi SNMPv3 bentuk privacy-mode lolos redaksi.
"""

from datetime import UTC, datetime, timedelta

import pytest

from app.drivers.errors import redact_secrets


# ================================================================ D272-1
# Token tipe nilai di antara kata kunci dan nilainya.

def test_d272_1_awalan_tipe_nilai_teredaksi():
    assert redact_secrets("password cipher $1$abc123") == "password <REDACTED>"
    assert redact_secrets("password simple rahasia123") == "password <REDACTED>"
    assert redact_secrets(
        "password irreversible-cipher $2$xyz") == "password <REDACTED>"
    assert redact_secrets("password encrypted abc123") == "password <REDACTED>"
    assert redact_secrets("password hash abc123") == "password <REDACTED>"
    assert redact_secrets(
        "enable secret level 15 5 $1$xyz") == "enable secret <REDACTED>"
    assert redact_secrets("password type 7 abc123") == "password <REDACTED>"
    # Bentuk lama tetap teredaksi dan nilai sah tidak ikut hilang.
    assert redact_secrets("password 5 $1$ok") == "password <REDACTED>"
    assert redact_secrets("community encrypt 7 abc123") == "community <REDACTED>"
    assert redact_secrets("key default") == "key default"


# ================================================================ D272-2
# Sandi URL berakhir pada @ terakhir sebelum "/" atau spasi.

def test_d272_2_sandi_url_ber_at_teredaksi_utuh():
    assert redact_secrets(
        "acs-url http://user:p@ss@host:7547/path"
    ) == "acs-url http://user:<REDACTED>@host:7547/path"
    assert redact_secrets(
        "http://user:pass@host:7547/a?b=c@d"
    ) == "http://user:<REDACTED>@host:7547/a?b=c@d"
    # URL tanpa sandi tidak tersentuh: port bukan sandi.
    assert redact_secrets("http://host:7547/path") == "http://host:7547/path"
    assert redact_secrets("http://user@host:7547/") == "http://user@host:7547/"


# ================================================================ D272-3
# PSK berlabel akhiran dan berawalan tipe.

def test_d272_3_psk_berlabel_dan_berawalan_teredaksi():
    assert redact_secrets("psk_value=abc123") == "psk=<REDACTED>"
    assert redact_secrets("psk-value: abc123") == "psk: <REDACTED>"
    assert redact_secrets("psk cipher abc123") == "psk cipher <REDACTED>"
    # Bentuk lama tetap: nilai mengikuti "key" sesudah awalan,
    # token tipenya dipertahankan pada hasil redaksi.
    assert redact_secrets(
        "wpa2-psk encrypt aes key abc123"
    ) == "wpa2-psk encrypt aes key <REDACTED>"
    assert redact_secrets("wpa psk abc123") == "wpa psk <REDACTED>"


# ================================================================ D272-4
# Nilai privasi SNMPv3 mengikuti token mode, bukan kata kunci.

def test_d272_4_privacy_mode_teredaksi():
    assert redact_secrets(
        "snmp-agent usm-user v3 u g privacy-mode aes256 cipher abc123"
    ) == "snmp-agent usm-user v3 u g privacy-mode aes256 cipher <REDACTED>"
    assert redact_secrets(
        "snmp-agent usm-user v3 u g auth-password cipher abc123"
        " privacy-password cipher def456"
    ) == ("snmp-agent usm-user v3 u g auth-password <REDACTED>"
          " privacy-password <REDACTED>")
    # Kata sah tanpa nilai rahasia tidak ikut tersensor.
    assert redact_secrets("monkey business") == "monkey business"
    assert redact_secrets("bypass mode on") == "bypass mode on"
    assert redact_secrets("ping 10.0.0.1") == "ping 10.0.0.1"
    assert redact_secrets("session timeout 30") == "session timeout 30"


# ================================================================ C272-2
# Parse int ketat untuk interval scheduler dan konkurensi worker.

def test_c272_2_interval_tolak_underscore_dan_digit_unicode():
    from app.worker import schedules

    assert schedules._interval({"x": "1_0"}, "x", 60, 30, 3600) == 60
    assert schedules._interval({"x": "٩٠"}, "x", 60, 30, 3600) == 60
    # Bentuk sah lama tetap diterima.
    assert schedules._interval({"x": "90"}, "x", 60, 30, 3600) == 90
    assert schedules._interval({"x": " 90 "}, "x", 60, 30, 3600) == 90
    assert schedules._interval({"x": 90.0}, "x", 60, 30, 3600) == 90
    assert schedules._interval({"x": True}, "x", 60, 30, 3600) == 60


def test_c272_2_konkurensi_tolak_underscore(monkeypatch):
    from app.worker import main as worker_main

    monkeypatch.setenv("NEXFIBER_WORKER_CONCURRENCY", "0_5")
    assert worker_main._concurrency() == 8
    monkeypatch.setenv("NEXFIBER_WORKER_CONCURRENCY", "4")
    assert worker_main._concurrency() == 4
    monkeypatch.setenv("NEXFIBER_WORKER_CONCURRENCY", "99")
    assert worker_main._concurrency() == 8


# ================================================================ C272-1
# Backup yang dibatalkan operator hari ini tidak dibangkitkan lagi.

class _Scalars:
    def __init__(self, values):
        self._values = values

    def all(self):
        return list(self._values)

    def __iter__(self):
        return iter(self._values)


class _Result:
    def __init__(self, values):
        self._values = values

    def scalars(self):
        return _Scalars(self._values)

    def all(self):
        return list(self._values)


class _FakeSession:
    """Sesi palsu: execute berurutan menjawab hasil yang disiapkan."""

    def __init__(self, results, captured):
        self._results = list(results)
        self._captured = captured

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return None

    async def execute(self, stmt):
        self._captured.append(stmt)
        return self._results.pop(0)


@pytest.mark.asyncio
async def test_c272_1_backup_dibatalkan_operator_terpenuhi(monkeypatch):
    from app.repositories import job_repo
    from app.worker import schedules

    captured = []
    sessions = [_FakeSession(
        [_Result([11, 12]), _Result([12])], captured)]
    monkeypatch.setattr(schedules, "SessionLocal", lambda: sessions[0])

    now = datetime(2026, 12, 10, 5, 0, tzinfo=UTC)
    olt_ids, covered = await schedules._missed_backup_targets(
        schedules._wib_day_start_utc(now), now)
    assert olt_ids == [11, 12]
    assert covered == {12}

    # Syarat terpenuhi wajib memuat cabang pembatalan operator:
    # tanpa itu catch-up per jam membangkitkan backup yang
    # sengaja dibatalkan operator hari itu.
    sql = str(captured[1].compile(
        compile_kwargs={"literal_binds": True}))
    assert "cancelled" in sql
    assert job_repo.OPERATOR_CANCEL_MESSAGE in sql
    assert "success" in sql


# ================================================================ C272-3
# Gerbang save menilai waktu save selesai, bukan waktu job dibuat.

@pytest.mark.asyncio
async def test_c272_3_gerbang_save_memakai_finished_at(monkeypatch):
    from app.services import olt_service
    from app.worker import schedules

    async def fake_adv(_db):
        return {"auto_save_config_enabled": True,
                "auto_save_config_minutes": 60}

    monkeypatch.setattr(olt_service, "get_advanced_settings", fake_adv)

    captured = []
    recent = datetime.now(UTC) - timedelta(minutes=5)
    sessions = [
        _FakeSession([], captured),
        _FakeSession([_Result([11]), _Result([(11, recent)])], captured),
    ]
    monkeypatch.setattr(
        schedules, "SessionLocal", lambda: sessions.pop(0))

    targets = await schedules._enqueue_targets("save_olt_config")
    assert targets == ([11], {11})

    # Cap yang diagregasi wajib finished_at (dengan cadangan
    # created_at baris warisan), bukan created_at polos: job
    # yang mengantre lama selesai jauh sesudah dibuatnya.
    sql = str(captured[1].compile(
        compile_kwargs={"literal_binds": True})).lower()
    assert "finished_at" in sql
    assert "coalesce" in sql
