"""Check constraint himpunan tertutup kind/source dan pasangan VLAN.

Putaran 187 B: kelanjutan e2130a000035. Tiga kolom String
berhimpunan nilai tertutup selama ini hanya dijaga penulis
aplikasi:

- onu_graph_rollup.kind dan onu_graph_rollup_coarse.kind:
  pembaca seri Graph Data menyaring kind persis
  'traffic'/'signal' (graph_data_service._require_kind di
  pintu masuk, agregasi per kind di query), jadi baris
  ber-kind asing adalah data yang tidak pernah terbaca —
  hilang diam-diam tanpa galat. Penulis kini konstanta
  internal recompute; constraint menolak penulis masa
  depan/manual di titik tulis.
- onu_signal_history.source: agregasi membedakan bacaan
  optik dari penanda perubahan status lewat source persis
  ('optical'/'status_change', dua penulis di sync_service);
  nilai asing mengaburkan arti baris histori. NULL tetap
  sah untuk baris tanpa penanda sumber.

Pasangan vlans.tag_action/user_vlan (A187-1): user_vlan
adalah target translate, jadi translate wajib target
berbeda dari nomor sendiri dan tag/transparent wajib
tanpa target. Sebelumnya pasangan tidak dinilai sebagai
kesatuan: translate tanpa target menyimpan master yang
mengaku menerjemahkan padahal tidak, dan user_vlan pada
tag/transparent adalah rujukan hantu yang menghalangi
hapus VLAN targetnya lewat _ensure_unused. Gerbang skema
(VlanCreate) dan service (keadaan akhir PATCH) menegakkan
pasangan yang sama; constraint menutup penulis lain.

Nilai produksi terverifikasi baca-saja 2026-12-08 sebelum
migrasi ditulis: rollup kind hanya traffic (696.382) dan
signal (626.369), kasar traffic (93.507) dan signal
(83.701), source hanya optical (3.361.226) dan
status_change (9.751), vlans 122 baris tag_action='tag'
tanpa user_vlan — tidak ada baris melanggar.

Sengaja TIDAK diberi constraint: pon_ports.admin_state/
oper_state (string perangkat, himpunan terbuka firmware),
speed_profiles.dba_type dan onus.match_state (tidak ada
penulis, selalu NULL), activity_logs.category (kolom
generated dari CASE, tidak bisa ditulis langsung), dan
jobs.error_code (himpunan kode bertumbuh bersama kode).

Revision ID: e2130a000036
Revises: e2130a000035
"""

from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000036"
down_revision: Union[str, None] = "e2130a000035"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_CHECKS: tuple[tuple[str, str, str], ...] = (
    ("onu_graph_rollup", "ck_onu_graph_rollup_kind",
     "kind IN ('traffic', 'signal')"),
    ("onu_graph_rollup_coarse", "ck_onu_graph_rollup_coarse_kind",
     "kind IN ('traffic', 'signal')"),
    ("onu_signal_history", "ck_onu_signal_history_source",
     "source IS NULL OR source IN ('optical', 'status_change')"),
    ("vlans", "ck_vlans_tag_action_user_vlan",
     "(tag_action = 'translate' AND user_vlan IS NOT NULL "
     "AND user_vlan <> vlan_id) OR "
     "(tag_action <> 'translate' AND user_vlan IS NULL)"),
)


def upgrade() -> None:
    for table, name, condition in _CHECKS:
        op.create_check_constraint(name, table, condition)


def downgrade() -> None:
    for table, name, _condition in reversed(_CHECKS):
        op.drop_constraint(name, table, type_="check")
