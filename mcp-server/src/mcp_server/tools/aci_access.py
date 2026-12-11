"""Cisco ACI port-channel / vPC and node management tools (2026-10-12).

Configure and update live here. Read is get_fabric_intent (vPC domains, LACP
and PC/vPC policy groups, in-band EPGs, and every node's management
addresses) and get_tenant_intent (each EPG's static paths). Delete is
delete_fabric_object for the four new fabric kinds -- with the same refusal
while referenced -- plus delete_node_mgmt_address and unbind_epg_static_path
here.

Imported by tools/aci.py, so importing the ACI tools registers these too.
"""
from __future__ import annotations

from mcp_server.clients.nautobot import NautobotClient
from mcp_server.schemas.aci_access import (
    CreateCdpInterfacePolicyRequest,
    CreateInbandMgmtEpgRequest,
    CreateLacpPolicyRequest,
    CreateLldpInterfacePolicyRequest,
    CreateNodeMgmtAddressRequest,
    CreatePcVpcPolicyGroupRequest,
    CreateVpcDomainPolicyRequest,
    CreateVpcDomainRequest,
    DeleteNodeMgmtAddressRequest,
    UnbindEpgStaticPathRequest,
    UpdateInbandMgmtEpgRequest,
    UpdateLacpPolicyRequest,
    UpdateLeafInterfacePolicyGroupRequest,
    UpdateNodeMgmtAddressRequest,
    UpdatePcVpcPolicyGroupRequest,
    UpdateVpcDomainPolicyRequest,
    UpdateVpcDomainRequest,
)
from mcp_server.tools.registry import registry

_LIVE = (
    "2026-10-12. Over the real MCP protocol against live Nautobot: 68/68 checks (throwaway "
    "switches 901/902, objects lcv-*) -- every write read back via Nautobot REST, every "
    "refusal confirmed to write nothing, the generator run against live Nautobot, the real "
    "Location's intent byte-identical afterwards. Terraform: the same object kinds applied "
    "and destroyed against the lab APIC from tests/fixtures/pc-vpc-mgmt.yaml (28 added, 28 "
    "destroyed), read back from APIC -- AEP/LACP/selector/in-band-BD relations formed, "
    "paths and node addresses unformed (no switches); only new faults F1298 'Node Cannot "
    "Deploy', 41 before / 41 after destroy."
)


_LIVE_GROUP_POLICIES = (
    "2026-11-30, CDP / LLDP on PC/vPC groups and APIC built-in policies: over the real MCP protocol on "
    "the lab VM (17/17 + 4/4 checks, throwaway zz-ifpol-mcp / zz-ifpol-acc): a group with "
    "system-static-on, Enable_CDP and Enable_LLDP created and read back, no LACP policy declared for the "
    "built-in; LACP to system-lacp-active and CDP back to 'default' (key removed); deleting Enable_LLDP "
    "refused naming the group; an access-port group on system-cdp-enabled and back; built-in names "
    "refused by the create tools; unknown policies and no-op updates refused; fabric intent identical at "
    "the end. Terraform: fixture group-interface-policies.yaml applied and destroyed (6/6), every "
    "relation read back formed with its stored name, faults 1080 -> 1080, built-ins intact."
)


def _register(name: str, schema, description: str, not_settable: tuple[str, ...] = (), note: str = _LIVE):
    return registry.register(name=name, domain="cisco_aci", description=description, schema=schema,
                             evidence="live-verified", evidence_note=note, not_settable=not_settable)


# --- LACP ---------------------------------------------------------------------

@_register("create_lacp_policy", CreateLacpPolicyRequest,
           "Create a named LACP policy (Fabric > Access Policies > Policies > Interface > Port Channel) "
           "that PC/vPC policy groups reference. Mode 'active' is the usual choice for a switch or server "
           "running LACP.",
           not_settable=("NS-04",))
def create_lacp_policy(request: CreateLacpPolicyRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.create_lacp_policy(request.location, request.name, request.mode,
                                       request.min_links, request.max_links, request.controls)


@_register("update_lacp_policy", UpdateLacpPolicyRequest,
           "Change an existing LACP policy's mode, min/max links or control flags. Only the fields passed change.",
           not_settable=("NS-04",))
def update_lacp_policy(request: UpdateLacpPolicyRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.update_lacp_policy(request.location, request.name, mode=request.mode,
                                       min_links=request.min_links, max_links=request.max_links,
                                       controls=request.controls)


# --- vPC domain policy and vPC domain ---------------------------------------------

_LIVE_VPCPOL = (
    "2026-11-30. Over the real MCP protocol against live Nautobot on the lab VM (16/16 checks, throwaway "
    "policy zz-vpcpol-mcp): created (300 s) and updated (400 s, description kept), each read back via "
    "get_fabric_intent; selected on Leaf101-102_vPC with update_vpc_domain and returned to 'default', which "
    "removed the key; deleting it refused while selected, then deleted; refusals ('default' as a name, 120 s, "
    "an unknown policy, 'default' on a domain already on it) wrote nothing; the fabric intent ended identical. "
    "Terraform: fixture vpc-domain-policy.yaml applied and destroyed against the lab APIC (tnVpcInstPolName "
    "'default' stored on the unnamed pair, the named pair on its 300 s policy, both formed; faults unchanged "
    "after the destroy)."
)


@registry.register(
    name="create_vpc_domain_policy", domain="cisco_aci", schema=CreateVpcDomainPolicyRequest,
    description="Create a named vPC domain policy (Fabric > Access Policies > Policies > Switch > vPC Domain): "
                "the peer dead interval a vPC pair uses, 200-600 seconds (the APIC refuses less than its default, "
                "200). Select it with create_vpc_domain or update_vpc_domain(vpc_domain_policy=...). Needed only "
                "when a pair must NOT use APIC's built-in 'default' policy (200 s), which every vPC domain gets "
                "otherwise. The name 'default' is refused.",
    evidence="live-verified", evidence_note=_LIVE_VPCPOL,
)
def create_vpc_domain_policy(request: CreateVpcDomainPolicyRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.create_vpc_domain_policy(request.location, request.name, request.peer_dead_interval,
                                             request.description)


@registry.register(
    name="update_vpc_domain_policy", domain="cisco_aci", schema=UpdateVpcDomainPolicyRequest,
    description="Change a vPC domain policy's peer dead interval (200-600 seconds) or description. Every vPC "
                "domain that selects it changes with it. APIC's built-in 'default' policy is not managed by the "
                "platform.",
    evidence="live-verified", evidence_note=_LIVE_VPCPOL,
)
def update_vpc_domain_policy(request: UpdateVpcDomainPolicyRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.update_vpc_domain_policy(request.location, request.name, request.peer_dead_interval,
                                             request.description)


@_register("create_vpc_domain", CreateVpcDomainRequest,
           "Pair two leaves into a vPC domain (an explicit VPC protection group, Fabric > Access Policies > "
           "Policies > Switch > Virtual Port Channel default). Its vPC domain policy is always set: 'default' "
           "unless vpc_domain_policy names another one. Refuses a leaf that is not in the Nautobot fabric "
           "inventory, two leaves in different pods (a vPC can't span pods; a pod-2 pair is deployed with its "
           "pod), a leaf already in another vPC pair, a domain ID already in use, and an unknown policy.")
def create_vpc_domain(request: CreateVpcDomainRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.create_vpc_domain(request.location, request.name, request.domain_id, request.node1,
                                      request.node2, request.vpc_domain_policy)


@_register("update_vpc_domain", UpdateVpcDomainRequest,
           "Change a vPC domain's ID, its leaves or its vPC domain policy ('default' returns it to APIC's "
           "built-in one). Changing the leaves is refused while any EPG is still bound to a vPC on the old pair.")
def update_vpc_domain(request: UpdateVpcDomainRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.update_vpc_domain(request.location, request.name, request.domain_id, request.node1,
                                      request.node2, request.vpc_domain_policy)


# --- PC / vPC policy group --------------------------------------------------------

@_register("create_pc_vpc_policy_group", CreatePcVpcPolicyGroupRequest,
           "Create a PC or vPC interface policy group (bundle). Bind it to ports with create_access_port_selector "
           "(on each leaf's interface profile) and to EPGs with create_static_path_binding(path_type='port_channel' "
           "or 'vpc'). Its port-channel (LACP), CDP and LLDP policies are set only when named (the NIP states "
           "them); otherwise they stay unset and APIC's default applies. A named policy must already exist, unless "
           "it is one of APIC's built-in ones (e.g. 'system-static-on', 'system-lacp-active', 'default'). CDP / "
           "LLDP: use the fabric's standard Enable_CDP / Enable_LLDP. The AEP must already exist.",
           not_settable=("NS-02",), note=_LIVE + " " + _LIVE_GROUP_POLICIES)
def create_pc_vpc_policy_group(request: CreatePcVpcPolicyGroupRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.create_pc_vpc_policy_group(request.location, request.name, request.bundle_type,
                                               request.aep, request.lacp_policy, request.description,
                                               request.cdp_policy, request.lldp_policy)


@_register("update_pc_vpc_policy_group", UpdatePcVpcPolicyGroupRequest,
           "Change a PC/vPC policy group's AEP, port-channel (LACP) policy, CDP policy, LLDP policy or "
           "description. Only the fields passed change; an empty string removes a selection from the intent. "
           "A named policy must already exist, unless it is one of APIC's built-in ones (e.g. "
           "'system-static-on', 'default'). The bundle type cannot change.",
           not_settable=("NS-02",), note=_LIVE + " " + _LIVE_GROUP_POLICIES)
def update_pc_vpc_policy_group(request: UpdatePcVpcPolicyGroupRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.update_pc_vpc_policy_group(request.location, request.name, request.aep,
                                               request.lacp_policy, request.description,
                                               request.cdp_policy, request.lldp_policy)


# --- CDP / LLDP interface policies (2026-10-30) -------------------------------------

_LIVE_IFPOL = (
    "2026-10-30. Over the real MCP protocol against live Nautobot: Enable_LLDP and Enable_CDP created, "
    "ExtL3_IPG -> Enable_LLDP and Host_Access_IPG -> Enable_CDP selected, each read back via "
    "get_fabric_intent; an unknown policy, an unknown group, a name with a space, an empty update and "
    "deleting an in-use policy all refused with intent byte-identical. Generator run against live "
    "Nautobot. Applied by pipeline 82 (2 added, 2 changed, 1 destroyed) and read back from the APIC: "
    "lldpIfPol rx/tx enabled, cdpIfPol enabled, both infraRs*IfPol relations formed; no new faults "
    "(25 before, 25 after). Production intent, so not destroyed."
)


def _register_ifpol(name: str, schema, description: str, not_settable: tuple[str, ...] = ()):
    return registry.register(name=name, domain="cisco_aci", description=description, schema=schema,
                             evidence="live-verified", evidence_note=_LIVE_IFPOL + " " + _LIVE_GROUP_POLICIES,
                             not_settable=not_settable)


@_register_ifpol("create_cdp_interface_policy", CreateCdpInterfacePolicyRequest,
                 "Create a named CDP interface policy (Fabric > Access Policies > Policies > Interface > CDP "
                 "Interface), e.g. 'Enable_CDP'. Select it on an access-port policy group with "
                 "update_leaf_interface_policy_group(cdp_policy=...) or on a PC/vPC policy group with "
                 "update_pc_vpc_policy_group(cdp_policy=...). A group without one uses APIC's 'default' CDP "
                 "policy (disabled), unset. Enable_CDP is the fabric's standard CDP policy: every lab reuses it. "
                 "APIC's built-in names ('default', 'system-cdp-*') are refused: select those directly.")
def create_cdp_interface_policy(request: CreateCdpInterfacePolicyRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.create_cdp_interface_policy(request.location, request.name, request.admin_state,
                                                request.description)


@_register_ifpol("create_lldp_interface_policy", CreateLldpInterfacePolicyRequest,
                 "Create a named LLDP interface policy (Fabric > Access Policies > Policies > Interface > LLDP "
                 "Interface), e.g. 'Enable_LLDP' with receive and transmit enabled. Select it on an access-port "
                 "policy group with update_leaf_interface_policy_group(lldp_policy=...) or on a PC/vPC policy "
                 "group with update_pc_vpc_policy_group(lldp_policy=...). Enable_LLDP is the fabric's standard "
                 "LLDP policy: every lab reuses it. APIC's built-in names ('default', 'system-lldp-*') are "
                 "refused: select those directly.")
def create_lldp_interface_policy(request: CreateLldpInterfacePolicyRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.create_lldp_interface_policy(request.location, request.name, request.receive_state,
                                                 request.transmit_state, request.description)


@_register_ifpol("update_leaf_interface_policy_group", UpdateLeafInterfacePolicyGroupRequest,
                 "Change an existing leaf access-port policy group: its AEP, CDP policy or LLDP policy. Only the "
                 "fields passed change. CDP and LLDP are set only when named; an empty string removes a "
                 "selection from the intent. A named policy must already exist, unless it is one of APIC's "
                 "built-in ones (e.g. 'default', 'system-cdp-enabled').",
                 not_settable=("NS-03",))
def update_leaf_interface_policy_group(request: UpdateLeafInterfacePolicyGroupRequest, *,
                                       nautobot: NautobotClient) -> dict:
    return nautobot.update_leaf_interface_policy_group(request.location, request.name, request.aep,
                                                       request.cdp_policy, request.lldp_policy)


# --- Management -------------------------------------------------------------------

@_register("create_inband_mgmt_epg", CreateInbandMgmtEpgRequest,
           "Create an in-band management EPG in tenant mgmt (encap VLAN + the 'inb' bridge domain). Needed "
           "before any in-band node address. Out-of-band needs nothing: it uses the built-in OOB EPG 'default'.",
           not_settable=("NS-08",))
def create_inband_mgmt_epg(request: CreateInbandMgmtEpgRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.create_inband_mgmt_epg(request.location, request.name, request.encap_vlan, request.bridge_domain)


@_register("update_inband_mgmt_epg", UpdateInbandMgmtEpgRequest,
           "Change an in-band management EPG's encap VLAN or bridge domain.",
           not_settable=("NS-08",))
def update_inband_mgmt_epg(request: UpdateInbandMgmtEpgRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.update_inband_mgmt_epg(request.location, request.name, request.encap_vlan, request.bridge_domain)


@_register("create_node_mgmt_address", CreateNodeMgmtAddressRequest,
           "Give a fabric switch a static out-of-band or in-band management address. Stored as a native Nautobot "
           "IP Address on the switch's management interface (mgmt0 / inband-mgmt, created if missing), so IPAM "
           "refuses a duplicate. If Nautobot holds no prefix for the subnet, one is created and reported. One "
           "address per switch per type.",
           not_settable=("NS-07", "NS-08"))
def create_node_mgmt_address(request: CreateNodeMgmtAddressRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.create_node_mgmt_address(request.node, request.type, request.address, request.gateway,
                                             request.epg, request.location)


@_register("update_node_mgmt_address", UpdateNodeMgmtAddressRequest,
           "Change a switch's management address, gateway or (in-band) EPG. A new address replaces the old IP "
           "Address on the same interface.",
           not_settable=("NS-07", "NS-08"))
def update_node_mgmt_address(request: UpdateNodeMgmtAddressRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.update_node_mgmt_address(request.node, request.type, request.address, request.gateway,
                                             request.epg, request.location)


@_register("delete_node_mgmt_address", DeleteNodeMgmtAddressRequest,
           "Remove a switch's out-of-band or in-band management address. The interface itself is kept.")
def delete_node_mgmt_address(request: DeleteNodeMgmtAddressRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.delete_node_mgmt_address(request.node, request.type)


# --- EPG static path removal -----------------------------------------------------

@_register("unbind_epg_static_path", UnbindEpgStaticPathRequest,
           "Remove one static path (port, port-channel or vPC) from an EPG, leaving its other paths in place. "
           "Inverse of create_static_path_binding.")
def unbind_epg_static_path(request: UnbindEpgStaticPathRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.unbind_epg_static_path(request.tenant, request.application_profile, request.epg,
                                           request.as_path())
