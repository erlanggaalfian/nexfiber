"""Skema master jaringan: pool IP, ACL remote, profil VoIP (prototipe 2026-12-02)."""

import ipaddress
from typing import Literal

from pydantic import BaseModel, Field, field_validator


def _cidr(value: str) -> str:
    try:
        return str(ipaddress.ip_network(value, strict=False))
    except ValueError as exc:
        raise ValueError("CIDR tidak valid") from exc


class IpPoolIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    cidr: str
    kind: Literal["wan", "management"] = "wan"
    olt_id: int | None = None
    gateway: str | None = Field(None, max_length=45)
    note: str | None = Field(None, max_length=255)

    _v_cidr = field_validator("cidr")(_cidr)


class IpPoolOut(IpPoolIn):
    id: int
    total_addresses: int
    used_addresses: int
    free_addresses: int
    next_free_ip: str | None


class RemoteAclIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    cidr: str
    purpose: Literal["wan", "management"] = "wan"
    olt_id: int | None = None
    note: str | None = Field(None, max_length=255)

    _v_cidr = field_validator("cidr")(_cidr)


class RemoteAclOut(RemoteAclIn):
    id: int


class VoipProfileIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    sip_server: str = Field(min_length=1, max_length=255)
    sip_port: int = Field(5060, ge=1, le=65535)
    codecs: list[Literal["G.711", "G.729", "G.722"]] = []
    olt_id: int | None = None
    is_default: bool = False
    note: str | None = Field(None, max_length=255)


class VoipProfileOut(VoipProfileIn):
    id: int
    onu_count: int = 0
