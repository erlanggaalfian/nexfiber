"""VLAN endpoints. UI CRUD penuh ada di Detail OLT tab VLANs (DECISIONS); GET juga dipakai
dropdown Speed Profile dan Form Otorisasi (Fase C).
"""

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.deps import get_current_user, require_roles
from app.core.rbac import MANAGERS
from app.models.user import User
from app.schemas.olt import JobAccepted
from app.schemas.onu import VlanOut
from app.schemas.vlan import VlanCreate, VlanPorts, VlanUpdate
from app.services import vlan_service
from app.schemas.base import DigitInt, IdInt, PathId, QueryIdInt, StrictBoolQuery, parse_bool_query

router = APIRouter(prefix="/api/vlans", tags=["vlans"])
manager = require_roles(MANAGERS)


class VlanCreated(VlanOut):
    job_id: IdInt | None = None  # NULL = VLAN global, tidak ada push ke OLT


class VlanDeleted(JobAccepted):
    job_id: IdInt | None = None  # NULL = hapus sinkron tuntas, tanpa job perangkat


@router.get("", response_model=list[VlanOut])
async def list_vlans(response: Response,
                     olt_id: QueryIdInt | None = None, include_inactive: StrictBoolQuery = "false",
                     limit: DigitInt | None = Query(None, ge=1, le=5000),
                     offset: DigitInt = Query(0, ge=0, le=1_000_000),
                     db: AsyncSession = Depends(get_db),
                     user: User = Depends(get_current_user)):
    # include_inactive hanya berpengaruh untuk manager (tab VLANs): baris
    # gagal push tampil dengan push_state. Dropdown otorisasi tanpa flag ini.
    # Baris membawa peta port uplink per VLAN: no-store pola
    # A253-1 (putaran 277). Paginasi opsional +
    # X-Total-Count, terplafon tanpa limit (putaran 286).
    rows, total = await vlan_service.list_vlans_page(
        db, olt_id, user, include_inactive=parse_bool_query(include_inactive),
        limit=limit, offset=offset)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Total-Count"] = str(total)
    return rows


@router.post("", response_model=VlanCreated, status_code=status.HTTP_201_CREATED)
async def create_vlan(body: VlanCreate, response: Response,
                      db: AsyncSession = Depends(get_db),
                      user: User = Depends(manager)):
    response.headers["Cache-Control"] = "no-store"
    vlan, job_id = await vlan_service.create_vlan(db, body, user)
    return VlanCreated(**await vlan_service.vlan_out(db, vlan), job_id=job_id)


@router.patch("/{vlan_db_id}", response_model=VlanOut)
async def update_vlan(vlan_db_id: PathId, body: VlanUpdate, response: Response,
                      db: AsyncSession = Depends(get_db),
                      user: User = Depends(manager)):
    response.headers["Cache-Control"] = "no-store"
    vlan = await vlan_service.update_vlan(db, vlan_db_id, body, user)
    return await vlan_service.vlan_out(db, vlan)


@router.put("/{vlan_db_id}/ports", response_model=JobAccepted,
            status_code=status.HTTP_202_ACCEPTED)
async def set_ports(vlan_db_id: PathId, body: VlanPorts, db: AsyncSession = Depends(get_db),
                    user: User = Depends(manager)):
    """Tagged/untagged port uplink -> job push (AGENTS.md: sentuh OLT selalu lewat job)."""
    return JobAccepted(job_id=await vlan_service.set_ports(
        db, vlan_db_id, dict(body.ports), user))


@router.post("/{vlan_db_id}/push", response_model=JobAccepted,
             status_code=status.HTTP_202_ACCEPTED)
async def push_vlan(vlan_db_id: PathId, db: AsyncSession = Depends(get_db),
                    user: User = Depends(manager)):
    """Push ulang VLAN yang gagal terpasang; baris aktif dijawab 409."""
    return JobAccepted(job_id=await vlan_service.push_vlan(db, vlan_db_id, user))


@router.delete("/{vlan_db_id}", response_model=VlanDeleted)
async def delete_vlan(vlan_db_id: PathId, response: Response,
                      db: AsyncSession = Depends(get_db),
                      user: User = Depends(manager)):
    # VLAN global/OLT terhapus dibersihkan sinkron (job_id null):
    # pekerjaannya tuntas, jadi 200. VLAN OLT berjob hapus
    # perangkat: 202 seperti endpoint job lain (A157-7).
    job_id = await vlan_service.delete_vlan(db, vlan_db_id, user)
    if job_id is not None:
        response.status_code = status.HTTP_202_ACCEPTED
    return VlanDeleted(job_id=job_id)
