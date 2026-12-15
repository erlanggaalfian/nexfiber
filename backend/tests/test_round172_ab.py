"""Putaran 172 area A (API) + B (lapisan data).

A172-1: pesan galat yang tampil ke operator disapu ke Bahasa
Indonesia konsisten (UI berbahasa Indonesia): "not found" menjadi
"not found", konflik "already used/registered" menjadi
"already in use/terdaftar", gerbang provisioning menjadi "ONU
not provisioned yet", catch-all API 404/405 Indonesia, dan
pesan transport SNMP "failed" menjadi "failed". Status dan bentuk
galat is not berubah.

A/B172-2: validator TR-069 wan_mode menerima wan_vlan/nat null
sebagai "pertahankan Value device sekarang" dan mengkanonisasi
wan_vlan sah ke int. Sebelumnya enqueue meValue fields efektif
tanpa None (lolos), payload job menyimpan fields mentah berisi
None, lalu worker menolaknya permanen: job terantre untuk
permintaan yang sah. Jalur OMCI sudah berperilaku pertahankan.

A172-3: pesan validasi Pydantic bawaan (Inggris) dilokalkan ke
Bahasa Indonesia di format_validation_errors, satu definisi untuk
handler RequestValidationError, handler ValidationError, dan
pembungkus validasi service. Value input tetap is not pernah
digemakan; pesan kustom validator diteruskan apa adanya.
"""

import ast
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationAppError,
    format_validation_errors,
)
from app.main import app
from app.services import onu_service, tr069_service


# ---------------------------------------------------------------- A172-1

@pytest.fixture
async def client():
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        yield c


async def test_catchall_api_404_indonesia(client):
    resp = await client.get("/api/rute-hantu-putaran172")
    assert resp.status_code == 404
    assert resp.json() == {"detail": "Not found"}


async def test_catchall_api_405_indonesia(client):
    resp = await client.post("/api/system/status")
    assert resp.status_code == 405
    assert resp.json() == {"detail": "Method not allowed"}


def test_gerbang_provisioning_indonesia():
    with pytest.raises(ConflictError) as excinfo:
        onu_service._check_onu_job_gate_values(
            config_state="initial", onu_index=None,
            job_type="refresh_onu_detail", authorize_active=False)
    assert excinfo.value.message == "ONU is not provisioned yet"


def test_target_enqueue_tidak_ditemukan_indonesia():
    with pytest.raises(NotFoundError) as excinfo:
        onu_service._enqueue_target_or_raise({}, set(), "HWTC00000001")
    assert excinfo.value.message == "ONU HWTC00000001 not found"


def test_olt_hilang_indonesia():
    with pytest.raises(NotFoundError) as excinfo:
        onu_service._require_olt_state({}, 7)
    assert excinfo.value.message == "OLT 7 not found"


# Seluruh pesan operator berbahasa Inggris (keputusan pemilik
# 2026-12-09): fragmen pesan Indonesia lama tidak boleh muncul
# lagi sebagai literal pesan di app/. drivers/errors.py
# dikecualikan: isinya pola deteksi keluaran device, bukan pesan
# operator. Argumen logger dikecualikan: log server bukan UI.
_FRAGMEN_INDONESIA = (
    "tidak ditemukan",
    "belum ter-provisioning",
    "wajib diisi",
    "tidak terdaftar",
    "sudah terdaftar",
    "tidak dikenal",
    "tidak valid",
    "tidak boleh",
    "tidak menjawab",
    "tidak terjangkau",
    "tidak dapat didekripsi",
    "tidak lagi berwenang",
    "tidak terbukti",
    "tidak terverifikasi",
    "tidak naik tegas",
    "tidak terparse",
    "tidak punya handler",
    "tidak aktif",
    "tidak ada field",
    "balasan kosong",
    "lebih dari satu",
    "sama dengan yang sekarang",
    "harus berupa teks",
    "harus angka",
    "harus boolean",
    "job tidak ditemukan",
    "worker mati",
    "CLI gagal",
    "SNMP gagal",
    "login ditolak",
    "menolak perintah",
    "ditolak device",
    "terputus di tengah",
    "gagal terhubung",
    "gagal diperiksa",
    "subtree ZTE kosong",
    "kredensial terbukti",
    "konflik kunci",
    "dihentikan batas waktu",
    "melebihi 2 jam",
    "dihapus/dinonaktifkan",
    "belum tersimpan",
    "belum terdaftar",
    "sudah dipakai",
    "sudah sesuai",
    "masih berjalan",
    "tetap aktif",
    "auth/key WPA lama",
    "dipakai lagi",
    "dipakai ONU",
    "dipakai preset",
    "berpindah OLT",
    "melebihi kapasitas",
    "ONU ID terbesar",
    "harus angka id",
    "Profil download",
    "Profil upload",
    "VLAN primer",
    "IP Manajemen",
    "Nama pelanggan",
    "ID Pelanggan",
    "Tipe ONU",
    "Zona Baik",
    "zona berbahaya",
    "profil kecepatan",
    "penerusan port",
    "kata sandi",
    "nomor seri",
    "muat ulang",
    "belum terbaca",
    "tidak terbaca",
    "tidak sah",
    "tidak diizinkan",
    "kedaluwarsa",
    "Serial Number,Nama",
    "Bucket Rx tidak dikenal",
    "ke startup",
    "after after",
)


def test_tidak_ada_literal_pesan_indonesia_tersisa():
    app_dir = Path(__file__).resolve().parent.parent / "app"
    offenders = []
    for path in sorted(app_dir.rglob("*.py")):
        if path.name == "errors.py" and path.parent.name == "drivers":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        # Docstring dikecualikan: isinya dokumentasi (termasuk
        # kutipan pesan historis), bukan pesan yang tampil.
        docstrings = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef,
                                 ast.FunctionDef, ast.AsyncFunctionDef)):
                body = getattr(node, "body", [])
                if body and isinstance(body[0], ast.Expr) \
                        and isinstance(body[0].value, ast.Constant):
                    docstrings.add(id(body[0].value))
        # Argumen panggilan logger/log dikecualikan: log server
        # bukan pesan operator. Penanda pencocok teks lama
        # (_timeout_markers) juga dikecualikan: isinya pola
        # deteksi pesan lama di basis data, bukan pesan baru.
        logged = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and isinstance(node.func.value, ast.Name) \
                    and node.func.value.id in ("logger", "log"):
                for sub in ast.walk(node):
                    logged.add(id(sub))
            if isinstance(node, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "_timeout_markers"
                    for t in node.targets):
                for sub in ast.walk(node):
                    logged.add(id(sub))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                    and id(node) not in docstrings and id(node) not in logged:
                for fragmen in _FRAGMEN_INDONESIA:
                    if fragmen in node.value:
                        offenders.append(
                            f"{path.relative_to(app_dir)}:{node.lineno} "
                            f"{fragmen!r}")
    assert offenders == []


# -------------------------------------------------------------- A/B172-2

def test_wan_vlan_null_berarti_pertahankan():
    out = tr069_service._validate_wan_mode_fields(
        {"onu_mode": "routing", "wan_mode": "dhcp", "wan_vlan": None})
    assert not out or "wan_vlan" not in out


def test_wan_vlan_absen_berarti_pertahankan():
    out = tr069_service._validate_wan_mode_fields(
        {"onu_mode": "routing", "wan_mode": "dhcp"})
    assert not out or "wan_vlan" not in out


def test_wan_vlan_teks_dikanonisasi_ke_int():
    out = tr069_service._validate_wan_mode_fields(
        {"onu_mode": "routing", "wan_mode": "dhcp", "wan_vlan": "100"})
    assert out == {"wan_vlan": 100}
    assert isinstance(out["wan_vlan"], int)


def test_wan_vlan_bridging_dikanonisasi_ke_int():
    out = tr069_service._validate_wan_mode_fields(
        {"onu_mode": "bridging", "wan_vlan": "200"})
    assert out == {"wan_vlan": 200}


def test_wan_vlan_null_bridging_lolos():
    out = tr069_service._validate_wan_mode_fields(
        {"onu_mode": "bridging", "wan_vlan": None})
    assert out is None


@pytest.mark.parametrize("nilai", [0, 4095, True, "abc", ""])
def test_wan_vlan_eksplisit_tidak_sah_ditolak(nilai):
    with pytest.raises(ValidationAppError):
        tr069_service._validate_wan_mode_fields(
            {"onu_mode": "routing", "wan_mode": "dhcp",
             "wan_vlan": nilai})


def test_nat_null_berarti_pertahankan():
    out = tr069_service._validate_wan_mode_fields(
        {"onu_mode": "routing", "wan_mode": "dhcp", "nat": None})
    assert not out or "nat" not in out


def test_nat_teks_dikanonisasi():
    out = tr069_service._validate_wan_mode_fields(
        {"onu_mode": "routing", "wan_mode": "dhcp", "nat": "false"})
    assert out == {"nat": False}


def test_nat_tidak_sah_ditolak():
    with pytest.raises(ValidationAppError):
        tr069_service._validate_wan_mode_fields(
            {"onu_mode": "routing", "wan_mode": "dhcp", "nat": "maybe"})


def test_static_wan_vlan_dikanonisasi():
    out = tr069_service._validate_wan_mode_fields({
        "onu_mode": "routing", "wan_mode": "static",
        "wan_ip": "192.168.1.10", "subnet_mask": "255.255.255.0",
        "gateway": "192.168.1.1", "wan_vlan": "300"})
    assert out["wan_vlan"] == 300
    assert isinstance(out["wan_vlan"], int)


# ---------------------------------------------------------------- A172-3

class _Form(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nama: str = Field(min_length=3, max_length=5)
    peran: str = Field(pattern=r"^(admin|user)$")
    jumlah: int = Field(ge=1, le=10)
    mode: str = Field(pattern=r"^(dhcp|static)$")
    daftar: list[int] = Field(min_length=2)
    rahasia: str

    @field_validator("rahasia")
    @classmethod
    def _rahasia_tidak_boleh_kosong(cls, v: str) -> str:
        if v == "empty":
            raise ValueError("Secret must not be the word empty")
        return v


def _detail(payload: dict) -> str:
    with pytest.raises(ValidationError) as excinfo:
        _Form(**payload)
    return format_validation_errors(excinfo.value.errors())


def test_validasi_pydantic_indonesia():
    detail = _detail({
        "nama": "ab", "peran": "x", "jumlah": 0, "mode": "pppoe",
        "daftar": [1], "rahasia": "s3cr3t-value", "asing": 1})
    assert "nama: at least 3 characters" in detail
    assert "peran: format does not match the required pattern" in detail
    assert "jumlah: must be at least 1" in detail
    assert "daftar: at least 2 item" in detail
    assert "asing: unknown field" in detail
    for mentah in ("String should", "Field required", "Input should"):
        assert mentah not in detail
    # Nilai input tidak pernah digemakan.
    assert "s3cr3t-value" not in detail


def test_validasi_missing_dan_tipe_indonesia():
    detail = _detail({"jumlah": "bukan-angka"})
    assert "nama: is required" in detail
    assert "jumlah: must be an integer" in detail


def test_validasi_batas_atas_indonesia():
    detail = _detail({
        "nama": "abcdef", "peran": "admin", "jumlah": 99,
        "mode": "dhcp", "daftar": [1, 2], "rahasia": "ok"})
    assert "nama: at most 5 characters" in detail
    assert "jumlah: must be at most 10" in detail


def test_pesan_kustom_validator_diteruskan_utuh():
    detail = _detail({
        "nama": "abc", "peran": "admin", "jumlah": 2,
        "mode": "dhcp", "daftar": [1, 2], "rahasia": "empty"})
    assert detail == "rahasia: Secret must not be the word empty"


def test_literal_error_indonesia():
    class _Pilih(BaseModel):
        rentang: str = Field(pattern=r"^(24h|48h)$")

    from typing import Literal

    class _Lit(BaseModel):
        rentang: Literal["24h", "48h"]

    with pytest.raises(ValidationError) as excinfo:
        _Lit(rentang="1w")
    detail = format_validation_errors(excinfo.value.errors())
    assert detail.startswith("rentang: must be one of")
    assert "'24h'" in detail and "'48h'" in detail
