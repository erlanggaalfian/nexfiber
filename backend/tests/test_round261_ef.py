"""Putaran 261 (rotasi E kinerja + F tes).

E261-1: rekonsiliasi VPN semenit menjalankan `sudo helper
route replace` per route per tunnel pada tiap siklus walau
route kernelnya sudah persis sama (produksi 2026-12-10: 5
route = 5 spawn sudo semenit, spawn sudo ~11 ms; biaya
tumbuh linear mengikuti jumlah route). Route yang sudah
terpasang persis (dest+mask+gateway dari /proc/net/route)
kini dilewati; route hilang/berbeda tetap dipasang siklus
yang sama, tabel route tak terbaca jatuh ke replace lama.

E261-2: fase seed SSE memuat entitas Job penuh (payload+
result JSONB, produksi 382 job/117 KB per sambungan) hanya
untuk membaca id/updated_at/status/finished_at. Seed kini
memilih empat kolom itu saja; jalur yield tetap Job penuh.

F261-1: bentuk statement seed dikunci tes (empat kolom,
tanpa payload/result) supaya regresi ke entitas penuh
tertangkap tes, bukan ditemukan ulang di produksi.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.services import job_service
from app.services import vpn_service as vpn


# --------------------------------------------------------------- E261-1 VPN

class _VpnDb:
    def __init__(self, tunnels):
        self.tunnels = tunnels

    async def execute(self, stmt):
        tunnels = self.tunnels

        class _Scalars:
            def all(self_inner):
                return list(tunnels)

            def __iter__(self_inner):
                return iter(tunnels)

        class _R:
            def scalars(self_inner):
                return _Scalars()
        return _R()

    async def commit(self):
        pass


def _tunnel(**over):
    from app.core.security import encrypt_secret

    base = dict(username="mikrotik-1", status="connected",
                client_ip="203.0.113.9", tunnel_ip="10.198.198.2",
                last_seen_at=None, routes=["10.9.0.0/24"],
                password_enc=encrypt_secret("rahasia-kuat-123"))
    base.update(over)
    return SimpleNamespace(**base)


def _live(monkeypatch, info=None):
    async def fake_read():
        return {"mikrotik-1": info or {"client_ip": "203.0.113.9",
                                       "tunnel_ip": "10.198.198.2"}}
    monkeypatch.setattr(vpn, "_read_live_status", fake_read)


def _recording_run(monkeypatch):
    calls = []

    async def fake_run(args, *, stdin=None):
        calls.append((list(args), stdin))

    monkeypatch.setattr(vpn, "_run", fake_run)
    return calls


def _route_calls(calls, verb="replace"):
    return [args for args, _ in calls
            if "route" in args and verb in args]


def _kernel(monkeypatch, routes):
    monkeypatch.setattr(vpn, "_read_kernel_routes", lambda: routes)


@pytest.mark.asyncio
async def test_route_terpasang_tidak_di_replace_ulang(monkeypatch):
    tunnel = _tunnel(last_seen_at=datetime.now(UTC))
    _live(monkeypatch)
    calls = _recording_run(monkeypatch)
    _kernel(monkeypatch,
            {("10.9.0.0", "255.255.255.0", "10.198.198.2")})
    db = _VpnDb([tunnel])
    await vpn.sync_status(db)
    await vpn.sync_status(db)
    # Route sudah persis di kernel: dua siklus rekonsiliasi
    # tidak boleh spawn sudo route satu pun (bentuk lama: 2).
    assert _route_calls(calls) == []


@pytest.mark.asyncio
async def test_route_hilang_tetap_dipasang_siklus_yang_sama(monkeypatch):
    tunnel = _tunnel(last_seen_at=datetime.now(UTC))
    _live(monkeypatch)
    calls = _recording_run(monkeypatch)
    state = {"reads": 0}

    def flaky_kernel():
        state["reads"] += 1
        if state["reads"] == 1:
            return set()
        return {("10.9.0.0", "255.255.255.0", "10.198.198.2")}

    monkeypatch.setattr(vpn, "_read_kernel_routes", flaky_kernel)
    db = _VpnDb([tunnel])
    await vpn.sync_status(db)
    await vpn.sync_status(db)
    # Siklus pertama route belum ada -> dipasang; siklus
    # kedua sudah terpasang -> dilewati. Penyembuhan tidak
    # tertunda satu siklus pun.
    assert len(_route_calls(calls)) == 1


@pytest.mark.asyncio
async def test_gateway_berbeda_tetap_di_replace(monkeypatch):
    tunnel = _tunnel(last_seen_at=datetime.now(UTC))
    _live(monkeypatch)
    calls = _recording_run(monkeypatch)
    # Route dest yang sama tetapi gateway tunnel lain: bukan
    # route tunnel ini, wajib di-replace ke gateway sendiri.
    _kernel(monkeypatch,
            {("10.9.0.0", "255.255.255.0", "10.198.198.7")})
    await vpn.sync_status(_VpnDb([tunnel]))
    assert len(_route_calls(calls)) == 1


@pytest.mark.asyncio
async def test_tabel_route_tak_terbaca_jatuh_ke_replace_lama(monkeypatch):
    tunnel = _tunnel(last_seen_at=datetime.now(UTC))
    _live(monkeypatch)
    calls = _recording_run(monkeypatch)
    _kernel(monkeypatch, None)
    await vpn.sync_status(_VpnDb([tunnel]))
    # /proc tidak terbaca bukan bukti route kosong: perilaku
    # lama (replace tanpa syarat) dipertahankan.
    assert len(_route_calls(calls)) == 1


@pytest.mark.asyncio
async def test_remove_tetap_menghapus_walau_route_terpasang(monkeypatch):
    tunnel = _tunnel(last_seen_at=datetime.now(UTC))
    calls = _recording_run(monkeypatch)
    _kernel(monkeypatch,
            {("10.9.0.0", "255.255.255.0", "10.198.198.2")})
    await vpn._apply_routes(tunnel, remove=True)
    # Jalur putus tidak ikut melewati: del tetap terkirim.
    assert len(_route_calls(calls, "del")) == 1


def test_parse_proc_net_route_little_endian(monkeypatch, tmp_path):
    proc = tmp_path / "route"
    proc.write_text(
        "Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\t"
        "Mask\tMTU\tWindow\tIRTT\n"
        # 10.9.0.0/24 via 10.198.198.2 dev tun0 (hex LE)
        "tun0\t0000090A\t02C6C60A\t0003\t0\t0\t0\t00FFFFFF\t0\t0\t0\n"
        # baris rusak dilewati, bukan menggagalkan bacaan
        "tun0\tZZZ\t02C6C60A\t0003\t0\t0\t0\t00FFFFFF\t0\t0\t0\n")
    monkeypatch.setattr(vpn, "PROC_NET_ROUTE", proc)
    assert vpn._read_kernel_routes() == {
        ("10.9.0.0", "255.255.255.0", "10.198.198.2")}


def test_proc_net_route_hilang_menjawab_none(monkeypatch, tmp_path):
    monkeypatch.setattr(vpn, "PROC_NET_ROUTE", tmp_path / "tidak-ada")
    assert vpn._read_kernel_routes() is None


# --------------------------------------------------------------- E261-2 SSE

class _FakeDb:
    def __init__(self, rows, captured):
        self.rows = rows
        self.captured = captured

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, stmt):
        self.captured.append(stmt)
        return list(self.rows)


@pytest.mark.asyncio
async def test_fetch_seed_rows_hanya_kolom_seed(monkeypatch):
    now = datetime.now(UTC)
    captured = []
    rows = [(7, now, "success", now), (3, now, "running", None)]
    monkeypatch.setattr(
        job_service, "SessionLocal", lambda: _FakeDb(rows, captured))
    out = await job_service._fetch_seed_rows([3, 7], None)
    # Terurut (updated_at, id) seperti fase 1; atribut yang
    # dibaca seed tersedia tanpa entitas penuh.
    assert [r.id for r in out] == [3, 7]
    assert out[1].status == "success" and out[1].finished_at == now
    assert len(captured) == 1
    sql = str(captured[0].compile(
        compile_kwargs={"literal_binds": True})).lower()
    # F261-1: payload/result JSONB tidak boleh ikut statement
    # seed; empat kolom penentu seed wajib ada.
    assert "payload" not in sql and "result" not in sql
    for col in ("jobs.id", "jobs.updated_at", "jobs.status",
                "jobs.finished_at"):
        assert col in sql


@pytest.mark.asyncio
async def test_fetch_seed_rows_kosong_tanpa_statement(monkeypatch):
    captured = []
    monkeypatch.setattr(
        job_service, "SessionLocal", lambda: _FakeDb([], captured))
    assert await job_service._fetch_seed_rows([], None) == []
    assert captured == []


def _stream_fakes(monkeypatch, job, *, seed_rows, full_rows):
    async def fake_keys(_cutoff, _scope):
        return [(job.id, job.updated_at)]

    async def fake_seed(ids, _scope):
        return [r for r in seed_rows if r.id in ids]

    async def fake_fetch(ids, _scope):
        return [r for r in full_rows if r.id in ids]

    def fake_redact(j, _viewer):
        return SimpleNamespace(
            model_dump_json=lambda: json.dumps(
                {"id": j.id, "status": j.status}))

    monkeypatch.setattr(job_service, "_changed_keys", fake_keys)
    monkeypatch.setattr(job_service, "_fetch_seed_rows", fake_seed)
    monkeypatch.setattr(job_service, "_fetch_jobs", fake_fetch)
    monkeypatch.setattr(job_service, "redact_job", fake_redact)
    monkeypatch.setattr(job_service, "STREAM_INTERVAL_S", 0.01)
    job_service._shutdown_requested.clear()


@pytest.mark.asyncio
async def test_seed_ramping_job_lama_tidak_diputar_ulang(monkeypatch):
    # Kontrak putaran 304 A1: job terminal lama dalam jendela
    # overlap kini diputar ulang sekali (sambung ulang sesudah
    # putus >120 detik tidak menelan kabar selesainya); nama
    # tes dipertahankan sebagai penanda riwayat. Jalur ramping
    # tetap yang menilai seed-nya.
    now = datetime.now(UTC)
    updated = now - timedelta(minutes=10)
    seed = SimpleNamespace(id=7, status="success",
                           updated_at=updated,
                           finished_at=updated)
    _stream_fakes(monkeypatch, seed, seed_rows=[seed], full_rows=[seed])
    agen = job_service.stream_job_events(None)
    try:
        frame = await asyncio.wait_for(agen.__anext__(), timeout=5)
    finally:
        await agen.aclose()
    assert frame.startswith("event: job")
    assert '"id": 7' in frame


@pytest.mark.asyncio
async def test_seed_ramping_sukses_segar_tetap_terkirim_penuh(monkeypatch):
    now = datetime.now(UTC)
    updated = now - timedelta(minutes=10)
    seed = SimpleNamespace(id=7, status="success",
                           updated_at=updated,
                           finished_at=now - timedelta(seconds=5))
    full = SimpleNamespace(id=7, status="success",
                           updated_at=updated,
                           finished_at=seed.finished_at)
    _stream_fakes(monkeypatch, seed, seed_rows=[seed], full_rows=[full])
    agen = job_service.stream_job_events(None)
    try:
        frame = await asyncio.wait_for(agen.__anext__(), timeout=5)
    finally:
        await agen.aclose()
    # Seed ramping memutuskan "baru selesai": frame tetap
    # datang dari _fetch_jobs penuh seperti sebelumnya.
    assert frame.startswith("event: job")
    assert '"id": 7' in frame
