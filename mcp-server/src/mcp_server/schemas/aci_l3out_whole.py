"""One whole L3Out, in the shape Nautobot stores it (the tenant's aci_l3outs JSON).

Strict on purpose: every model forbids keys it does not name, and the names are exactly the keys
the Ansible executor runs (platform/ansible/aci/executor/yaml_delta.py: L3OUT_KEYS, EXTEPG_KEYS, ...;
tests/unit/test_l3out_whole.py keeps the two equal). A key the executor would refuse can therefore
never be written by this tool, so writing an L3Out with it cannot stop a later pipeline.
"""
from __future__ import annotations

import ipaddress
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from mcp_server.schemas.apic_text import ApicDescription

from mcp_server.schemas.aci import _BGP_PASSWORD_REF_HELP, _validate_aci_name

_EXT_SCOPE = Literal["import-security", "export-rtctrl", "import-rtctrl", "shared-rtctrl", "shared-security"]
_AGGREGATE = Literal["export-rtctrl", "import-rtctrl", "shared-rtctrl"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _name(v: str | None) -> str | None:
    return None if v is None else _validate_aci_name(v)


def _ip(v: str) -> str:
    ipaddress.ip_address(v)
    return v


class ExternalSubnet(_Strict):
    ip: str = Field(description="Prefix, e.g. '172.16.1.0/30' or '0.0.0.0/0'.")
    scope: list[_EXT_SCOPE] = Field(min_length=1)
    aggregate: list[_AGGREGATE] = Field(default_factory=list)

    @field_validator("ip")
    @classmethod
    def _prefix(cls, v: str) -> str:
        ipaddress.ip_network(v, strict=False)
        return v


class ExternalRouteProfile(_Strict):
    name: str
    direction: Literal["import", "export"]

    _n = field_validator("name")(classmethod(lambda cls, v: _name(v)))


class ExternalEpg(_Strict):
    name: str
    description: ApicDescription | None = None
    subnets: list[ExternalSubnet] = Field(default_factory=list)
    provided_contracts: list[str] = Field(default_factory=list)
    consumed_contracts: list[str] = Field(default_factory=list)
    route_control_profiles: list[ExternalRouteProfile] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _n(cls, v: str) -> str:
        return _validate_aci_name(v)

    @field_validator("provided_contracts", "consumed_contracts")
    @classmethod
    def _contracts(cls, v: list[str]) -> list[str]:
        return [_validate_aci_name(c) for c in v]


class NextHop(_Strict):
    ip: str
    preference: int | None = Field(default=None, ge=0, le=255)

    _i = field_validator("ip")(classmethod(lambda cls, v: _ip(v)))


class StaticRoute(_Strict):
    prefix: str
    preference: int | None = Field(default=None, ge=1, le=255)
    bfd: bool | None = None
    description: ApicDescription | None = None
    next_hops: list[NextHop] = Field(default_factory=list)

    @field_validator("prefix")
    @classmethod
    def _prefix(cls, v: str) -> str:
        ipaddress.ip_network(v, strict=True)
        return v


class BorderLeaf(_Strict):
    node_id: int = Field(ge=1)
    pod_id: int = Field(default=1, ge=1)
    router_id: str
    router_id_as_loopback: bool = False
    static_routes: list[StaticRoute] = Field(default_factory=list)

    _r = field_validator("router_id")(classmethod(lambda cls, v: _ip(v)))


class BgpPeer(_Strict):
    ip: str
    remote_as: int = Field(ge=1)
    local_as: int = Field(ge=1)
    admin_state: bool = True
    ttl: int = Field(default=1, ge=1, le=255)
    weight: int = Field(default=0, ge=0)
    allowed_self_as_count: int = Field(default=0, ge=0)
    interface_key: str | None = None
    password_ref: str | None = Field(default=None, description=_BGP_PASSWORD_REF_HELP)

    _i = field_validator("ip")(classmethod(lambda cls, v: _ip(v)))
    _p = field_validator("password_ref")(classmethod(lambda cls, v: _name(v)))


class L3OutInterface(_Strict):
    node_id: int = Field(ge=1)
    module: int = Field(ge=1)
    port: int = Field(ge=1)
    pod_id: int = Field(default=1, ge=1)
    ip: str | None = Field(default=None, description="Address with mask, e.g. '172.16.1.5/30'.")
    svi: bool = False
    vlan: int | None = Field(default=None, ge=1, le=4094)
    mode: Literal["regular", "native", "untagged"] = "regular"
    mtu: str = "inherit"
    interface_key: str | None = Field(default=None, description="A label BGP peers may use; not sent to the APIC.")
    bgp_peers: list[BgpPeer] = Field(default_factory=list)

    @field_validator("ip")
    @classmethod
    def _address(cls, v: str | None) -> str | None:
        if v is not None:
            ipaddress.ip_interface(v)
        return v

    @model_validator(mode="after")
    def _svi_has_vlan(self):
        if self.svi and self.vlan is None:
            raise ValueError("an SVI needs a VLAN")
        return self


class InterfaceProfile(_Strict):
    name: str
    description: ApicDescription | None = None
    interfaces: list[L3OutInterface] = Field(default_factory=list)

    _n = field_validator("name")(classmethod(lambda cls, v: _name(v)))


class NodeProfile(_Strict):
    name: str
    description: ApicDescription | None = None
    nodes: list[BorderLeaf] = Field(default_factory=list)
    interface_profiles: list[InterfaceProfile] = Field(default_factory=list)

    _n = field_validator("name")(classmethod(lambda cls, v: _name(v)))


class OspfInterface(_Strict):
    interface_key: str = Field(description="'<node profile>/<interface profile>' of this L3Out.")
    name: str = "ospf"
    policy: str | None = None
    area: str = "0.0.0.0"
    area_type: Literal["regular", "stub", "nssa"] = "regular"

    _p = field_validator("policy")(classmethod(lambda cls, v: _name(v)))


class RouteControlContext(_Strict):
    name: str
    order: int = Field(ge=0, le=9)
    action: Literal["permit", "deny"]
    match_rule: str | None = None
    description: ApicDescription | None = None

    _n = field_validator("name", "match_rule")(classmethod(lambda cls, v: _name(v)))


class RouteControlProfile(_Strict):
    name: str
    type: Literal["global", "combinable"] = "global"
    description: ApicDescription | None = None
    contexts: list[RouteControlContext] = Field(default_factory=list)

    _n = field_validator("name")(classmethod(lambda cls, v: _name(v)))


class WholeL3Out(_Strict):
    name: str
    vrf: str
    domain: str | None = None
    protocol: Literal["bgp", "ospf"] | None = None
    description: ApicDescription | None = None
    external_epgs: list[ExternalEpg] = Field(default_factory=list)
    node_profiles: list[NodeProfile] = Field(default_factory=list)
    ospf_interfaces: list[OspfInterface] = Field(default_factory=list)
    route_control_profiles: list[RouteControlProfile] = Field(default_factory=list)

    _n = field_validator("name", "vrf", "domain")(classmethod(lambda cls, v: _name(v)))

    @model_validator(mode="after")
    def _consistent(self):
        profiles = {f"{n.name}/{i.name}" for n in self.node_profiles for i in n.interface_profiles}
        for o in self.ospf_interfaces:
            if o.interface_key not in profiles:
                raise ValueError(f"OSPF interface '{o.interface_key}' names no '<node profile>/<interface profile>' "
                                 "of this L3Out")
        if self.ospf_interfaces and self.protocol != "ospf":
            raise ValueError("OSPF interfaces need protocol 'ospf'")
        peers = [p for n in self.node_profiles for i in n.interface_profiles for x in i.interfaces for p in x.bgp_peers]
        if peers and self.protocol != "bgp":
            raise ValueError("BGP peers need protocol 'bgp'")
        own = {r.name for r in self.route_control_profiles}
        for e in self.external_epgs:
            for rp in e.route_control_profiles:
                if rp.name not in own:
                    raise ValueError(f"external EPG {e.name}: route-control profile '{rp.name}' is not one of this "
                                     "L3Out's route_control_profiles")
        return self


class CreateWholeL3OutRequest(_Strict):
    tenant: str = Field(description="Name of the existing tenant.")
    l3out: WholeL3Out = Field(description="The whole L3Out, in the shape Nautobot stores it.")
