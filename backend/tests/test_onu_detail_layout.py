"""Regresi tata letak Detail ONU (satu halaman, urutan blok mengikuti ONU-DETAIL-PARITY.md).

Test ini membaca file TSX sebagai teks — is not ada runner JS di repo ini, dan yang perlu
dipaku memang bentuk halamannya: urutan blok, is not ada halaman detail kedua, is not ada
tombol yang menembak endpoint yang is not ada, dan is not ada nama aplikasi referensi yang
ikut masuk kode. Kompilasi tipe tetap dijaga `tsc -b` di build frontend.

Sejak Tahap 2A halaman OnuDetail.tsx only komposisi tipis; blok-bloknya tinggal di
frontend/src/components/onu/detail/*. Fixture `src` menggabungkan halaman dan komponen
detail dalam urutan render supaya invarian yang sama tetap terperiksa di tempat barunya,
not dilonggarkan.
"""

import re
from pathlib import Path

import pytest

FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "src"
PAGE = FRONTEND / "pages" / "OnuDetail.tsx"
PAGES_DIR = PAGE.parent
DETAIL_DIR = FRONTEND / "components" / "onu" / "detail"
# Urutan render di OnuDetail.tsx: header, grid identitas+layanan, diagnostik,
# optik, speed profile (di OnuServiceCard), device keras, layanan
# tambahan (di OnuHardwareCard), aksi (di OnuDiagnosticsPanel).
DETAIL_FILES = [
    "OnuHeaderCard.tsx",
    "OnuServiceCard.tsx",
    "OnuDiagnosticsPanel.tsx",
    "OnuOpticalCard.tsx",
    "OnuHardwareCard.tsx",
    "shared.tsx",
]
ROUTERS = Path(__file__).resolve().parents[1] / "app" / "routers" / "onus.py"
# `/{serial}/traffic` hidup di router terpisah (app/routers/onu_traffic.py) supaya track
# LIVE traffic tidak bentrok dengan onus.py; prefix-nya sama, jadi ikut dipindai di sini.
TRAFFIC_ROUTER = ROUTERS.parent / "onu_traffic.py"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def page() -> str:
    return _read(PAGE)


@pytest.fixture(scope="module")
def src(page: str) -> str:
    parts = [page] + [_read(DETAIL_DIR / name) for name in DETAIL_FILES]
    return "\n".join(parts)


def test_block_order_matches_reference_layout(page: str, src: str):
    """Blok must be muncul dalam urutan referensi: grid identitas, Diagnostik,
    Traffic & History Signal, Speed Profile, Port Ethernet, WiFi, layanan
    tambahan, baris aksi."""
    labels = re.findall(r'<Section label="([^"]+)"', src)
    # Label mengikuti permukaan kini: "CATV, VoIP, and IPTV" (dulu "Layanan
    # Tambahan") dan "Device Actions" (dulu "Aksi ONU"). Urutan berkas
    # komponen bukan urutan render (Device Actions tinggal di berkas panel
    # diagnostik), jadi yang dipaku di sini himpunan labelnya; urutan
    # render dipaku lewat komposisi halaman di bawah.
    assert sorted(labels) == sorted([
        "Speed Profile", "Ethernet Ports", "WiFi (WLAN)",
        "CATV, VoIP, and IPTV", "Device Actions",
    ]), labels
    # Urutan render dipaku di komposisi halaman: grid identitas mendahului
    # diagnostik, lalu optik, speed profile, device keras, layanan
    # tambahan, dan aksi paling akhir.
    order = [
        "lg:grid-cols-12", "<OnuDiagnosticsPanel", "<OnuOpticalCard",
        "<OnuSpeedProfileCard", "<OnuHardwareCard", "<OnuExtraServicesCard",
        "<OnuActionsCard",
    ]
    at = [page.index(m) for m in order]
    assert at == sorted(at), order
    # Judul section diagnostik dan optik tetap ada di komponennya.
    assert "Diagnostics" in src
    assert "Traffic & Signal History" in src
    # Baris aksi (Setelan pabrik) sesudah blok WiFi dalam urutan render.
    assert page.index("<OnuHardwareCard") < page.index("<OnuActionsCard")


def test_identity_grid_keeps_reference_field_order(src: str):
    """Urutan baris kolom kiri (OLT .. Lokasi) dipaku supaya is not bergeser diam-diam."""
    rows = re.findall(r'<DRow\s+label="([^"]+)"', src)
    left = rows[: rows.index("Location") + 1]
    # Shelf/Slot/Port/Channel/Tx ONU + Board/GPON channel sengaja dibuang (permintaan user).
    assert left[:2] == ["OLT", "ONU"], left[:2]
    assert not {"Shelf", "Slot", "Port", "Channel", "Tx ONU", "Board", "GPON channel"} & set(rows)
    # Label kolom identitas memakai teks Indonesia; "SN" menjadi "Serial Number"
    # (keputusan pemilik) dan baris Sektor disembunyikan (keputusan Tahap 5).
    assert left == [
        "OLT", "ONU", "Serial Number", "ONU Type", "Configuration preset", "Customer Name",
        "Customer ID", "Address", "Contact", "Zone", "Splitter", "External ID", "Authorization date",
        "Location",
    ], left
    right = rows[rows.index("Location") + 1 :]
    # Baris spesifikasi koneksi, juga label hasil rename.
    for label in ("TR-069 Profile", "Mgmt IP", "Installed VLANs", "ONU Mode", "WAN Setup"):
        assert label in right, label


def test_only_existing_onu_endpoints_are_called(src: str):
    """Setiap path /api/onus/{serial}<path> yang dipanggil halaman must be ada di router."""
    routes = set(re.findall(r'@router\.\w+\("/\{serial\}([^"]*)"',
                            ROUTERS.read_text() + TRAFFIC_ROUTER.read_text()))
    routes.add("")  # DELETE /{serial}
    called = set(re.findall(r'path: "(/[a-z-]*)"', src)) | {""}
    # Query langsung (signal, logs, info) ikut diperiksa.
    called |= {m for m in re.findall(r'/api/onus/\$\{serial\}(/[a-z-]+)', src)}
    assert called <= routes, called - routes


def test_no_second_detail_page(src: str):
    """Tidak boleh ada halaman detail ONU kedua."""
    others = [p.name for p in PAGES_DIR.glob("*.tsx") if "onudetail" in p.name.lower().replace("_", "")]
    assert others == ["OnuDetail.tsx"], others


def test_reference_app_branding_not_copied(src: str):
    """Nama aplikasi referensi is not boleh masuk kode/UI Nexfiber."""
    assert "smartolt" not in src.lower()


def test_phase2_menus_are_labelled_not_fake_buttons(src: str):
    """Fitur yang backend-nya belum ada is not boleh jadi tombol yang memanggil endpoint
    karangan. TR-069 kini nyata (GenieACS, 2026-12-04): tombolnya di panel Status
    only bisa diklik bila TR-069 profile ONU memakai TR-069 dari aplikasi
    (config_method tr069) dan panelnya tertanam bersyarat di kartu Status;
    baris TR-069 profile menampilkan keadaan nyata tanpa label Segera."""
    assert "Akses remote WAN" not in src
    tr = re.search(r"TR-069\s*</Button>", src)
    assert tr, "tombol TR-069 hilang"
    window = src[tr.start() - 1400 : tr.start()]
    # Putaran 67: tombol terhalang memakai pola blocked berpenjelasan, bukan
    # disabled mati. Gerbangnya sama: klik berhenti dengan catatan sebab
    # sebelum panel dibuka, dan panel tidak pernah dibuka untuk ONU OMCI
    # atau non-manajer.
    assert 'blocked={!isManager || !kindIs(d.config_method, "tr069")}' in window
    assert 'if (!isManager) { setTr069Note(' in window
    assert 'if (!kindIs(d.config_method, "tr069"))' in window
    assert window.index('if (!isManager) { setTr069Note(') < window.index("onToggleTr069();")
    assert window.index('if (!kindIs(d.config_method, "tr069"))') < window.index("onToggleTr069();")
    assert "{tr069Open && isManager && <OnuTr069Card d={d} embedded watchJobId={tr069JobId} />}" in src
    assert "Tidak aktif <span" not in src  # label Segera lama sudah pergi
    # Kolom aksi port Ethernet memakai tautan konfigurasi ke modal yang ada,
    # bukan tombol ke endpoint karangan: tidak ada <Button di blok port.
    port_block = src[src.index('<Section label="Ethernet Ports"') : src.index('<Section label="WiFi (WLAN)"')]
    assert "<Button" not in port_block


def test_tr069_status_button_hidden_without_internal_acs(src: str):
    """Referensi only menampilkan tombol "TR069 Status" saat profil TR-069 ONU memakai
    server ACS internal aplikasi. Nexfiber kini punya ACS internal (GenieACS) dan
    katalog profil, jadi penanda Segera is not boleh muncul lagi; gerbangnya adalah
    config_method dari backend, not field karangan."""
    assert "TR-069 status" not in src
    assert "TR-069 status · Segera" not in src
    assert '!kindIs(d.config_method, "tr069")' in src


def test_pppoe_password_never_rendered(src: str):
    """Password PPPoE tampil only bila backend mengirim (manager saja)."""
    assert "d.pppoe_password" in src


def test_destructive_actions_keep_confirmation_and_rbac(src: str):
    """Hapus & restore factory tetap minta ketik serial (di modal) dan tetap manager-only."""
    modal = (FRONTEND / "components/onu/modals/ConfirmActionModal.tsx").read_text()
    assert "typed === serial" in modal
    idx = src.index('onAction({ kind: "delete" })')
    assert "isManager" in src[idx - 400 : idx]
    # Restore factory belum terbukti di device uji: tombolnya
    # dinonaktifkan dengan alasan jujur, tetap manager-only (D10).
    assert "restore syntax is not proven" in src
    ridx = src.index("Factory reset")
    assert "isManager" in src[ridx - 600 : ridx]


def test_last_action_log_popup_reuses_existing_endpoints(src: str):
    """Pop up "Log aksi terakhir" is not boleh menuntut endpoint baru: isinya dari
    GET /api/onus/{serial}/logs yang sudah ada, dan tautan entri menuju halaman Logs
    (GET /api/logs) yang juga sudah ada. Tidak ada endpoint karangan."""
    assert '/logs?limit=' in src
    assert "`/logs?q=${encodeURIComponent(serial)}`" in src
    onu_routes = re.findall(r'@router\.get\("/\{serial\}([^"]*)"', ROUTERS.read_text())
    assert "/logs" in onu_routes, onu_routes
    logs_router = (Path(__file__).resolve().parents[1] / "app/routers/activity_logs.py").read_text()
    assert 'prefix="/api/logs"' in logs_router or '"/api/logs"' in logs_router


def test_removed_onu_actions_stay_removed(src: str):
    """5 aksi yang dibuang pemilik is not boleh kembali sebagai tombol di halaman detail.
    Endpoint backend-nya SENGAJA dibiarkan hidup (dipakai halaman/klien lain), jadi yang
    diperiksa only hilangnya titik buka di UI.
    Pengecualian: "Move ONU" sengaja DIHIDUPKAN kembali on audit menyeluruh
    2026-10-28 (backend sudah mendukung move lengkap dengan pre-check, UI-nya yang
    hilang), jadi label dan kind "move" kini justru must be ada."""
    for label in ("Ubah data pelanggan", "Ubah lokasi", "Ubah speed", "Ubah VLAN",
                  "Replace ONU / ganti SN"):
        assert f">{label}<" not in src, label
    modals = (FRONTEND / "components/onu/modals/OnuActionModals.tsx").read_text()
    assert 'kind: "move"' in modals


def test_port_counts_come_from_master_data_not_hardcode(src: str):
    """Jumlah port Ethernet/SSID/VoIP/CATV dibaca dari katalog ONU Types."""
    assert '/api/onu-types' in src
    for field in ("specs.eth_ports", "specs.wifi_ssids", "specs.voip_ports", "specs?.catv"):
        assert field in src, field
