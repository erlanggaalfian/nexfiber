"""Putaran 425 E: dedupe nilai filter Configured/ekspor di service.

Router mengizinkan tiap filter multi-nilai sampai 200 nilai
(putaran 419), dan filter tertutup (config_method, wan_mode,
dst.) serta onu_type/pon_port_id sudah didedupe
_validate_search_filters. Signal, status, olt_id, dan filter
multi-id master tidak: 200 salinan nilai yang sama lolos apa
adanya menjadi 200 cabang OR bucket_filter (signal) atau 200
parameter IN (...) pada CTE halaman+total daftar Configured
dan ekspor CSV, padahal himpunan hasilnya identik dengan satu
nilai. Dedupe mempertahankan urutan kemunculan pertama;
nilai berbeda dan token "none" tetap utuh.
"""

from app.services import onu_service


def _filters(**kwargs):
    kwargs.setdefault("sort", "serial")
    kwargs.setdefault("signal", None)
    return onu_service._validate_search_filters(**kwargs)


def test_signal_status_duplikat_didedupe():
    result = _filters(
        signal=["good"] * 198 + ["weak", "good"],
        status=["online"] * 198 + ["los", "online"],
    )
    assert result["signal"] == ["good", "weak"]
    assert result["status"] == ["online", "los"]


def test_olt_id_duplikat_didedupe():
    result = _filters(olt_ids=[7] * 198 + [9, 7])
    assert result["olt_ids"] == [7, 9]


def test_multi_id_duplikat_dan_none_didedupe():
    result = _filters(
        vlan_ids=["5"] * 196 + ["none", "5", "none", "6"],
        zone_ids=["3", "3", "none", "none"],
        tr069_profile_ids=["11"] * 50,
    )
    assert result["vlan_ids"] == ["5", "none", "6"]
    assert result["zone_ids"] == ["3", "none"]
    assert result["tr069_profile_ids"] == ["11"]


def test_nilai_berbeda_tetap_utuh():
    result = _filters(
        signal=["good", "fair", "weak", "critical", "los"],
        status=["online", "los", "unknown"],
        olt_ids=list(range(1, 201)),
        vlan_ids=[str(i) for i in range(1, 201)],
    )
    assert result["signal"] == ["good", "fair", "weak", "critical", "los"]
    assert result["status"] == ["online", "los", "unknown"]
    assert result["olt_ids"] == list(range(1, 201))
    assert result["vlan_ids"] == [str(i) for i in range(1, 201)]
