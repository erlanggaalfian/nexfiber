from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TolerantEnum
from app.models.mixins import TimestampMixin

VlanType = TolerantEnum("internet", "management", "voip", "iptv", "other", name="vlan_type")
TagAction = TolerantEnum("transparent", "translate", "tag", name="vlan_tag_action")


class Vlan(TimestampMixin, Base):
    __tablename__ = "vlans"
    __table_args__ = (
        UniqueConstraint("olt_id", "vlan_id", name="uq_vlan_olt_vlanid"),
        # NULL != NULL di Postgres, jadi constraint di atas tidak mengikat VLAN global.
        Index("uq_vlan_global_vlanid", "vlan_id", unique=True,
              postgresql_where=text("olt_id IS NULL")),
        # Rentang VLAN/gemport ditegakkan DB juga (putaran 184,
        # migrasi e2130a000035): semua gerbang tulis sudah
        # membatasinya, nilai produksi terverifikasi di dalam
        # rentang.
        CheckConstraint("vlan_id BETWEEN 1 AND 4094",
                        name="ck_vlans_vlan_id"),
        CheckConstraint("gemport IS NULL OR gemport >= 1",
                        name="ck_vlans_gemport"),
        CheckConstraint(
            "user_vlan IS NULL OR user_vlan BETWEEN 1 AND 4094",
            name="ck_vlans_user_vlan"),
        # Pasangan tag_action/user_vlan satu kesatuan (putaran 187,
        # migrasi e2130a000036): user_vlan adalah target translate,
        # jadi translate wajib target berbeda dan aksi lain wajib
        # tanpa target. Gerbang skema/service menegakkan pasangan
        # yang sama; constraint menutup penulis masa depan/manual.
        # Produksi terverifikasi 2026-12-08: 122 baris tag tanpa
        # user_vlan, tidak ada baris melanggar.
        CheckConstraint(
            "(tag_action = 'translate' AND user_vlan IS NOT NULL "
            "AND user_vlan <> vlan_id) OR "
            "(tag_action <> 'translate' AND user_vlan IS NULL)",
            name="ck_vlans_tag_action_user_vlan"),
        # Bentuk JSONB sisa putaran 241 (putaran 277):
        # uplink_ports adalah peta nama port -> tagged/
        # untagged; sanitasi baca _uplink_ports_out
        # mengandaikan bentuk itu dan penulis menyimpang
        # sebelumnya menyimpan nilai lain yang tampil
        # sebagai mode port karangan. Pra-cek produksi
        # 2026-12-10: 122 objek, nilai hanya tagged (119)
        # dan untagged (1).
        CheckConstraint(
            "jsonb_typeof(uplink_ports) = 'object' AND NOT "
            "jsonb_path_exists(uplink_ports, "
            "'$.* ? (@ != \"tagged\" && @ != \"untagged\")')",
            name="ck_vlans_uplink_ports"),
    )

    olt_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("olts.id"), nullable=True
    )  # NULL = global VLAN
    vlan_id: Mapped[int] = mapped_column(Integer, nullable=False)  # 1-4094
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    type: Mapped[str] = mapped_column(VlanType, nullable=False, default="internet")
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    gemport: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tag_action: Mapped[str] = mapped_column(TagAction, nullable=False, default="tag")
    user_vlan: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # {"<nama port uplink>": "tagged"|"untagged"} — PRD 3.4.7 tab VLANs. JSONB karena hanya
    # dibaca/ditulis utuh di satu tab, tidak pernah di-query per port.
    uplink_ports: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
