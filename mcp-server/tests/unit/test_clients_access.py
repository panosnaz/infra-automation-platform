"""Client-level tests for port-channels, vPC, static paths and node management
addresses -- against the strict in-memory fake in _fake_nautobot.py.

Each ACI rule the client enforces is tested in both directions, and every
refusal is checked to have written nothing.
"""
from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from mcp_server.clients.nautobot import NautobotClient
from mcp_server.errors import NautobotError

from ._fake_nautobot import FakeApi


@pytest.fixture
def lab():
    api = FakeApi()
    client = NautobotClient.__new__(NautobotClient)
    client._api = api
    loc = api.dcim.locations.add(id="loc1", name="Lab", custom_fields={"aci_fabric_policies": {
        "aeps": [{"name": "AEP1"}],
        "leaf_interface_policy_groups": [{"name": "Access_IPG", "aep": "AEP1"}],
    }})
    client._get_location_or_raise = lambda name=None: loc
    for nid in (101, 102, 103, 104):
        api.dcim.devices.add(id=f"d{nid}", name=f"leaf{nid}", serial="", location=SimpleNamespace(id="loc1"),
                             role=SimpleNamespace(name="leaf"), custom_fields={"aci_node_id": nid, "aci_pod_id": 1})
    tenant = api.tenancy.tenants.add(id="t1", name="ACI:sales", custom_fields={})
    vlan = api.ipam.vlans.add(id="l1", name="web", vid=10, tenant=SimpleNamespace(id="t1"), custom_fields={
        "aci_application_profile": "app", "aci_epg_bridge_domain": "bd",
    })
    return SimpleNamespace(api=api, client=client, loc=loc, tenant=tenant, vlan=vlan)


def _fabric(lab):
    return lab.loc.custom_fields["aci_fabric_policies"]


def _vpc_ready(lab):
    lab.client.create_lacp_policy(None, "LACP_Active", "active")
    lab.client.create_vpc_domain(None, "vpc-101-102", 10, 101, 102)
    lab.client.create_pc_vpc_policy_group(None, "Srv1_vPC", "vpc", aep="AEP1", lacp_policy="LACP_Active")
    lab.client.create_pc_vpc_policy_group(None, "Srv2_PC", "port_channel", aep="AEP1", lacp_policy="LACP_Active")


# --- LACP / vPC domain ----------------------------------------------------------

def test_lacp_policy_is_stored_and_a_duplicate_refused(lab):
    lab.client.create_lacp_policy(None, "LACP_Active", "active", min_links=2)
    assert _fabric(lab)["lacp_policies"] == [{"name": "LACP_Active", "mode": "active", "min_links": 2}]
    with pytest.raises(NautobotError, match="already exists"):
        lab.client.create_lacp_policy(None, "LACP_Active", "passive")


def test_update_lacp_refuses_min_above_max(lab):
    lab.client.create_lacp_policy(None, "L", "active", max_links=4)
    with pytest.raises(NautobotError, match="min_links cannot exceed"):
        lab.client.update_lacp_policy(None, "L", min_links=8)


def test_vpc_domain_needs_both_leaves_in_the_inventory(lab):
    with pytest.raises(NautobotError, match=r"\[999\] are not in the Nautobot fabric inventory"):
        lab.client.create_vpc_domain(None, "v", 10, 101, 999)
    assert lab.loc.updates == []


def test_a_leaf_can_be_in_only_one_vpc_pair(lab):
    lab.client.create_vpc_domain(None, "v1", 10, 101, 102)
    with pytest.raises(NautobotError, match="only one vPC pair"):
        lab.client.create_vpc_domain(None, "v2", 11, 102, 103)


def test_vpc_domain_ids_are_unique(lab):
    lab.client.create_vpc_domain(None, "v1", 10, 101, 102)
    with pytest.raises(NautobotError, match="already used"):
        lab.client.create_vpc_domain(None, "v2", 10, 103, 104)


def _move_to_pod_2(lab, *node_ids):
    for nid in node_ids:
        next(d for d in lab.api.dcim.devices.all() if d.name == f"leaf{nid}").custom_fields["aci_pod_id"] = 2


def test_a_vpc_pair_across_two_pods_is_refused(lab):
    _move_to_pod_2(lab, 104)
    with pytest.raises(NautobotError, match=r"103 \(pod 1\) and 104 \(pod 2\).*can't span pods"):
        lab.client.create_vpc_domain(None, "v", 10, 103, 104)
    assert lab.loc.updates == []


def test_a_vpc_pair_inside_pod_2_is_accepted(lab):
    _move_to_pod_2(lab, 103, 104)
    lab.client.create_vpc_domain(None, "v", 10, 103, 104)
    assert _fabric(lab)["vpc_domains"][0]["node2"] == 104


def test_moving_one_leaf_of_a_pair_to_another_pod_is_refused(lab):
    _move_to_pod_2(lab, 103, 104)
    lab.client.create_vpc_domain(None, "v", 10, 103, 104)
    with pytest.raises(NautobotError, match="can't span pods"):
        lab.client.update_vpc_domain(None, "v", node2=102)


def test_moving_a_vpc_pair_is_refused_while_an_epg_uses_it(lab):
    _vpc_ready(lab)
    lab.client.create_static_path_binding("ACI:sales", "app", "web", 1, 101, "vlan-10",
                                          path_type="vpc", node_id2=102, policy_group="Srv1_vPC")
    with pytest.raises(NautobotError, match="Unbind those static paths first"):
        lab.client.update_vpc_domain(None, "vpc-101-102", node1=103, node2=104)
    # changing only the domain ID does not touch the pair, so it is allowed
    lab.client.update_vpc_domain(None, "vpc-101-102", domain_id=20)
    assert _fabric(lab)["vpc_domains"][0]["domain_id"] == 20


# --- vPC domain policy (2026-11-30) ------------------------------------------------

def test_a_vpc_domain_without_a_policy_is_on_default_and_stores_no_key(lab):
    """Nothing stored = 'default'; Terraform sets 'default' explicitly. Existing domains need no migration."""
    result = lab.client.create_vpc_domain(None, "v", 10, 101, 102)
    assert "vpc_domain_policy" not in _fabric(lab)["vpc_domains"][0]
    assert result["vpc_domain_policy"] == "default"
    lab.client.create_vpc_domain(None, "w", 11, 103, 104, vpc_domain_policy="default")
    assert "vpc_domain_policy" not in _fabric(lab)["vpc_domains"][1]


def test_a_named_vpc_domain_policy_must_exist(lab):
    with pytest.raises(NautobotError, match="create_vpc_domain_policy first"):
        lab.client.create_vpc_domain(None, "v", 10, 101, 102, vpc_domain_policy="vPC_Dead_300")
    assert lab.loc.updates == []
    lab.client.create_vpc_domain_policy(None, "vPC_Dead_300", 300)
    assert _fabric(lab)["vpc_domain_policies"] == [{"name": "vPC_Dead_300", "peer_dead_interval": 300}]
    result = lab.client.create_vpc_domain(None, "v", 10, 101, 102, vpc_domain_policy="vPC_Dead_300")
    assert _fabric(lab)["vpc_domains"][0]["vpc_domain_policy"] == "vPC_Dead_300"
    assert result["vpc_domain_policy"] == "vPC_Dead_300"


def test_the_platform_never_creates_a_policy_named_default(lab):
    with pytest.raises(NautobotError, match="built-in"):
        lab.client.create_vpc_domain_policy(None, "default", 300)
    assert lab.loc.updates == []


def test_update_vpc_domain_selects_a_policy_and_default_removes_the_key(lab):
    lab.client.create_vpc_domain_policy(None, "vPC_Dead_300", 300)
    lab.client.create_vpc_domain(None, "v", 10, 101, 102)
    lab.client.update_vpc_domain(None, "v", vpc_domain_policy="vPC_Dead_300")
    assert _fabric(lab)["vpc_domains"][0]["vpc_domain_policy"] == "vPC_Dead_300"
    result = lab.client.update_vpc_domain(None, "v", vpc_domain_policy="default")
    assert "vpc_domain_policy" not in _fabric(lab)["vpc_domains"][0]
    assert result["changed"] == {"vpc_domain_policy": "default"}


def test_update_vpc_domain_refuses_an_unknown_policy_and_a_no_op(lab):
    lab.client.create_vpc_domain(None, "v", 10, 101, 102)
    before = copy.deepcopy(_fabric(lab))
    with pytest.raises(NautobotError, match="does not exist"):
        lab.client.update_vpc_domain(None, "v", vpc_domain_policy="Nope")
    with pytest.raises(NautobotError, match="nothing to change"):
        lab.client.update_vpc_domain(None, "v", vpc_domain_policy="default")
    assert _fabric(lab) == before


def test_update_vpc_domain_policy_and_id_in_one_write_keeps_the_pair_checks(lab):
    _vpc_ready(lab)
    lab.client.create_vpc_domain_policy(None, "P", 250)
    lab.client.create_static_path_binding("ACI:sales", "app", "web", 1, 101, "vlan-10",
                                          path_type="vpc", node_id2=102, policy_group="Srv1_vPC")
    with pytest.raises(NautobotError, match="Unbind those static paths first"):
        lab.client.update_vpc_domain(None, "vpc-101-102", node1=103, node2=104, vpc_domain_policy="P")
    assert "vpc_domain_policy" not in _fabric(lab)["vpc_domains"][0]
    lab.client.update_vpc_domain(None, "vpc-101-102", domain_id=30, vpc_domain_policy="P")
    assert _fabric(lab)["vpc_domains"][0] == {"name": "vpc-101-102", "domain_id": 30, "node1": 101,
                                                   "node2": 102, "vpc_domain_policy": "P"}


def test_update_vpc_domain_policy_changes_only_what_is_passed(lab):
    lab.client.create_vpc_domain_policy(None, "P", 250, description="fast")
    lab.client.update_vpc_domain_policy(None, "P", peer_dead_interval=450)
    assert _fabric(lab)["vpc_domain_policies"] == [{"name": "P", "peer_dead_interval": 450, "description": "fast"}]


def test_a_vpc_domain_policy_in_use_cannot_be_deleted(lab):
    lab.client.create_vpc_domain_policy(None, "P", 250)
    lab.client.create_vpc_domain(None, "v", 10, 101, 102, vpc_domain_policy="P")
    with pytest.raises(NautobotError, match="vPC domain 'v' uses this vPC domain policy"):
        lab.client.delete_fabric_object("vpc_domain_policy", "P")
    lab.client.update_vpc_domain(None, "v", vpc_domain_policy="default")
    lab.client.delete_fabric_object("vpc_domain_policy", "P")
    assert not _fabric(lab).get("vpc_domain_policies")


# --- PC/vPC policy group -----------------------------------------------------------

def test_bundle_group_refuses_an_unknown_aep_or_lacp(lab):
    with pytest.raises(NautobotError, match="AEP 'nope'"):
        lab.client.create_pc_vpc_policy_group(None, "G", "vpc", aep="nope")
    with pytest.raises(NautobotError, match="LACP policy 'nope'"):
        lab.client.create_pc_vpc_policy_group(None, "G", "vpc", lacp_policy="nope")
    assert lab.loc.updates == []


def test_bundle_group_cannot_share_a_name_with_an_access_group(lab):
    """Selectors name their policy group and main.tf resolves the name across
    both kinds, so a shared name would be ambiguous."""
    with pytest.raises(NautobotError, match="access-port policy group"):
        lab.client.create_pc_vpc_policy_group(None, "Access_IPG", "port_channel")


def test_bundle_group_without_lacp_warns_that_it_is_static(lab):
    result = lab.client.create_pc_vpc_policy_group(None, "G", "port_channel", aep="AEP1")
    assert "mode 'off'" in result["warning"]


# --- static paths ----------------------------------------------------------------

def _paths(lab):
    return lab.api.ipam.vlans.get(name="web").custom_fields["aci_static_paths"]


def test_a_second_static_path_does_not_remove_the_first(lab):
    """The bug this change fixed: every call used to REPLACE the EPG's list."""
    lab.client.create_static_path_binding("ACI:sales", "app", "web", 1, 101, "vlan-10", module=1, port=1)
    lab.client.create_static_path_binding("ACI:sales", "app", "web", 1, 101, "vlan-10", module=1, port=2)
    assert [(p["node_id"], p["port"]) for p in _paths(lab)] == [(101, 1), (101, 2)]


def test_the_same_path_again_replaces_only_itself(lab):
    lab.client.create_static_path_binding("ACI:sales", "app", "web", 1, 101, "vlan-10", module=1, port=1)
    lab.client.create_static_path_binding("ACI:sales", "app", "web", 1, 101, "vlan-20", module=1, port=1)
    assert [p["encap"] for p in _paths(lab)] == ["vlan-20"]


def test_a_port_path_keeps_its_original_shape(lab):
    """Existing port bindings carry no path_type; main.tf keys them by
    node/module/port. Writing path_type would change nothing functionally but
    a key change would make Terraform replace every existing binding."""
    lab.client.create_static_path_binding("ACI:sales", "app", "web", 1, 101, "vlan-10", module=1, port=1)
    assert "path_type" not in _paths(lab)[0]


def test_vpc_binding_is_stored_with_its_pair_and_group(lab):
    _vpc_ready(lab)
    lab.client.create_static_path_binding("ACI:sales", "app", "web", 1, 102, "vlan-10",
                                          path_type="vpc", node_id2=101, policy_group="Srv1_vPC")
    assert _paths(lab) == [{"pod_id": 1, "node_id": 102, "encap": "vlan-10", "mode": "regular",
                            "path_type": "vpc", "policy_group": "Srv1_vPC", "node_id2": 101}]


def test_vpc_binding_needs_a_vpc_domain_for_exactly_that_pair(lab):
    _vpc_ready(lab)
    with pytest.raises(NautobotError, match=r"No vPC domain pairs nodes \[103, 104\]"):
        lab.client.create_static_path_binding("ACI:sales", "app", "web", 1, 103, "vlan-10",
                                              path_type="vpc", node_id2=104, policy_group="Srv1_vPC")
    assert lab.vlan.updates == []


def test_binding_type_must_match_the_group_type(lab):
    _vpc_ready(lab)
    with pytest.raises(NautobotError, match="is a vpc group, but this is a port_channel binding"):
        lab.client.create_static_path_binding("ACI:sales", "app", "web", 1, 101, "vlan-10",
                                              path_type="port_channel", policy_group="Srv1_vPC")


def test_unbind_removes_only_that_path(lab):
    _vpc_ready(lab)
    lab.client.create_static_path_binding("ACI:sales", "app", "web", 1, 101, "vlan-10", module=1, port=1)
    lab.client.create_static_path_binding("ACI:sales", "app", "web", 1, 101, "vlan-10",
                                          path_type="vpc", node_id2=102, policy_group="Srv1_vPC")
    # the pair given in the other order is the same vPC
    lab.client.unbind_epg_static_path("ACI:sales", "app", "web",
                                      {"path_type": "vpc", "node_id": 102, "node_id2": 101, "policy_group": "Srv1_vPC"})
    assert [p.get("path_type", "port") for p in _paths(lab)] == ["port"]
    with pytest.raises(NautobotError, match="no binding to"):
        lab.client.unbind_epg_static_path("ACI:sales", "app", "web",
                                          {"path_type": "vpc", "node_id": 101, "node_id2": 102, "policy_group": "Srv1_vPC"})


# --- deletes with references -------------------------------------------------------

def test_a_bundle_group_bound_by_an_epg_cannot_be_deleted(lab):
    _vpc_ready(lab)
    lab.client.create_static_path_binding("ACI:sales", "app", "web", 1, 101, "vlan-10",
                                          path_type="port_channel", policy_group="Srv2_PC")
    with pytest.raises(NautobotError, match="EPG 'web' in tenant 'ACI:sales' is bound to port-channel Srv2_PC"):
        lab.client.delete_fabric_object("pc_vpc_policy_group", "Srv2_PC")


def test_an_lacp_policy_in_use_cannot_be_deleted(lab):
    _vpc_ready(lab)
    with pytest.raises(NautobotError, match="PC/vPC policy group 'Srv1_vPC' uses this LACP policy"):
        lab.client.delete_fabric_object("lacp_policy", "LACP_Active")


def test_a_vpc_domain_in_use_cannot_be_deleted_but_an_idle_one_can(lab):
    _vpc_ready(lab)
    lab.client.create_static_path_binding("ACI:sales", "app", "web", 1, 101, "vlan-10",
                                          path_type="vpc", node_id2=102, policy_group="Srv1_vPC")
    with pytest.raises(NautobotError, match="needs this vPC pair"):
        lab.client.delete_fabric_object("vpc_domain", "vpc-101-102")
    lab.client.unbind_epg_static_path("ACI:sales", "app", "web",
                                      {"path_type": "vpc", "node_id": 101, "node_id2": 102, "policy_group": "Srv1_vPC"})
    lab.client.delete_fabric_object("vpc_domain", "vpc-101-102")
    assert "vpc_domains" not in _fabric(lab)


# --- management addresses -----------------------------------------------------------

def test_oob_address_creates_mgmt0_the_ip_and_its_parent_prefix(lab):
    result = lab.client.create_node_mgmt_address(101, "out_of_band", "10.48.0.101/24", "10.48.0.1")
    assert result["created_interface"] == "mgmt0"
    assert result["created_parent_prefix"] == "10.48.0.0/24"
    [ip] = lab.api.ipam.ip_addresses.items
    assert ip.custom_fields == {"aci_mgmt_type": "out_of_band", "aci_mgmt_gateway": "10.48.0.1", "aci_mgmt_epg": "default"}
    assert ip.namespace.id == "ns-global"
    assert ip.device.id == "d101"


def test_an_existing_parent_prefix_is_reused_not_duplicated(lab):
    lab.api.ipam.prefixes.add(prefix="10.48.0.0/16")
    result = lab.client.create_node_mgmt_address("leaf101", "out_of_band", "10.48.0.101/24", "10.48.0.1")
    assert "created_parent_prefix" not in result
    assert len(lab.api.ipam.prefixes.items) == 1


def test_one_address_per_switch_per_type(lab):
    lab.client.create_node_mgmt_address(101, "out_of_band", "10.48.0.101/24", "10.48.0.1")
    with pytest.raises(NautobotError, match="already has an out_of_band"):
        lab.client.create_node_mgmt_address(101, "out_of_band", "10.48.0.111/24", "10.48.0.1")


def test_an_unknown_switch_is_refused_naming_the_roster(lab):
    with pytest.raises(NautobotError, match=r"known nodes: 101 \(leaf101\)"):
        lab.client.create_node_mgmt_address(999, "out_of_band", "10.48.0.9/24", "10.48.0.1")


def test_in_band_needs_a_declared_epg(lab):
    with pytest.raises(NautobotError, match="create_inband_mgmt_epg"):
        lab.client.create_node_mgmt_address(101, "in_band", "10.49.0.101/24", "10.49.0.1", epg="inb-epg")
    assert lab.api.ipam.ip_addresses.items == []
    lab.client.create_inband_mgmt_epg(None, "inb-epg", 99)
    lab.client.create_node_mgmt_address(101, "in_band", "10.49.0.101/24", "10.49.0.1", epg="inb-epg")
    assert lab.api.dcim.interfaces.get(name="inband-mgmt") is not None


def test_update_gateway_in_place_and_address_by_replacement(lab):
    lab.client.create_node_mgmt_address(101, "out_of_band", "10.48.0.101/24", "10.48.0.1")
    lab.client.update_node_mgmt_address(101, "out_of_band", gateway="10.48.0.254")
    [ip] = lab.api.ipam.ip_addresses.items
    assert ip.custom_fields["aci_mgmt_gateway"] == "10.48.0.254"
    lab.client.update_node_mgmt_address(101, "out_of_band", address="10.48.0.201/24")
    [ip] = lab.api.ipam.ip_addresses.items
    assert ip.address == "10.48.0.201/24" and ip.custom_fields["aci_mgmt_gateway"] == "10.48.0.254"
    assert ip.device.id == "d101"


def test_delete_mgmt_address_keeps_the_interface(lab):
    lab.client.create_node_mgmt_address(101, "out_of_band", "10.48.0.101/24", "10.48.0.1")
    lab.client.delete_node_mgmt_address(101, "out_of_band")
    assert lab.api.ipam.ip_addresses.items == []
    assert lab.api.dcim.interfaces.get(name="mgmt0") is not None


def test_an_inband_epg_in_use_cannot_be_deleted(lab):
    lab.client.create_inband_mgmt_epg(None, "inb-epg", 99)
    lab.client.create_node_mgmt_address(101, "in_band", "10.49.0.101/24", "10.49.0.1", epg="inb-epg")
    with pytest.raises(NautobotError, match="10.49.0.101/24 of node leaf101 uses this EPG"):
        lab.client.delete_fabric_object("inband_mgmt_epg", "inb-epg")


def test_fabric_intent_shows_each_nodes_management_addresses(lab):
    lab.client.create_node_mgmt_address(101, "out_of_band", "10.48.0.101/24", "10.48.0.1")
    nodes = {n["node_id"]: n for n in lab.client.get_fabric_intent()["fabric_nodes"]}
    assert nodes[101]["management"] == [
        {"type": "out_of_band", "address": "10.48.0.101/24", "gateway": "10.48.0.1", "epg": "default"}
    ]
    assert nodes[102]["management"] == []


def test_deleting_the_last_entry_removes_the_key_too(lab):
    """A delete leaves intent as it found it: no `lacp_policies: []` residue
    on a Location that had no LACP policies before (found by the live run's
    snapshot comparison, 2026-10-12)."""
    lab.client.create_lacp_policy(None, "L", "active")
    lab.client.delete_fabric_object("lacp_policy", "L")
    assert "lacp_policies" not in _fabric(lab)


# --- CDP / LLDP interface policies (2026-10-30) ----------------------------------------

def test_cdp_and_lldp_policies_are_stored_and_a_duplicate_refused(lab):
    lab.client.create_cdp_interface_policy(None, "Enable_CDP", "enabled")
    lab.client.create_lldp_interface_policy(None, "Enable_LLDP", "enabled", "enabled")
    assert _fabric(lab)["cdp_interface_policies"] == [{"name": "Enable_CDP", "admin_state": "enabled"}]
    assert _fabric(lab)["lldp_interface_policies"] == [
        {"name": "Enable_LLDP", "receive_state": "enabled", "transmit_state": "enabled"}
    ]
    with pytest.raises(NautobotError, match="already exists"):
        lab.client.create_cdp_interface_policy(None, "Enable_CDP", "disabled")


def test_a_policy_group_selects_cdp_and_lldp_policies_by_name(lab):
    lab.client.create_cdp_interface_policy(None, "Enable_CDP", "enabled")
    lab.client.create_lldp_interface_policy(None, "Enable_LLDP", "enabled", "enabled")
    lab.client.update_leaf_interface_policy_group(None, "Access_IPG", cdp_policy="Enable_CDP", lldp_policy="Enable_LLDP")
    assert _fabric(lab)["leaf_interface_policy_groups"] == [
        {"name": "Access_IPG", "aep": "AEP1", "cdp_policy": "Enable_CDP", "lldp_policy": "Enable_LLDP"}
    ]


def test_an_empty_string_returns_the_group_to_the_apic_default(lab):
    lab.client.create_cdp_interface_policy(None, "Enable_CDP", "enabled")
    lab.client.update_leaf_interface_policy_group(None, "Access_IPG", cdp_policy="Enable_CDP")
    lab.client.update_leaf_interface_policy_group(None, "Access_IPG", cdp_policy="")
    assert _fabric(lab)["leaf_interface_policy_groups"] == [{"name": "Access_IPG", "aep": "AEP1"}]


@pytest.mark.parametrize("changes,message", [
    ({"cdp_policy": "Nope"}, "CDP interface policy 'Nope' does not exist"),
    ({"lldp_policy": "Nope"}, "LLDP interface policy 'Nope' does not exist"),
    ({"aep": "Nope"}, "AEP 'Nope' does not exist"),
])
def test_a_policy_group_refuses_an_unknown_reference_and_writes_nothing(lab, changes, message):
    before = [dict(g) for g in _fabric(lab)["leaf_interface_policy_groups"]]
    with pytest.raises(NautobotError, match=message):
        lab.client.update_leaf_interface_policy_group(None, "Access_IPG", **changes)
    assert _fabric(lab)["leaf_interface_policy_groups"] == before


def test_updating_an_unknown_policy_group_is_refused(lab):
    with pytest.raises(NautobotError, match="Leaf interface policy group 'Ghost' not found"):
        lab.client.update_leaf_interface_policy_group(None, "Ghost", aep="AEP1")


def test_a_named_policy_cannot_be_combined_with_the_groups_inline_one(lab):
    """main.tf would otherwise render two relations for one slot."""
    lab.client.create_cdp_interface_policy(None, "Enable_CDP", "enabled")
    fields = copy.deepcopy(lab.loc.custom_fields)
    fields["aci_fabric_policies"]["leaf_interface_policy_groups"][0]["policies"] = {"cdp": {"enabled": True}}
    lab.loc.update({"custom_fields": fields})
    with pytest.raises(NautobotError, match="already has an inline CDP policy"):
        lab.client.update_leaf_interface_policy_group(None, "Access_IPG", cdp_policy="Enable_CDP")


@pytest.mark.parametrize("kind,create", [
    ("cdp_interface_policy", lambda c: c.create_cdp_interface_policy(None, "P", "enabled")),
    ("lldp_interface_policy", lambda c: c.create_lldp_interface_policy(None, "P", "enabled", "enabled")),
])
def test_a_cdp_or_lldp_policy_in_use_cannot_be_deleted(lab, kind, create):
    create(lab.client)
    lab.client.update_leaf_interface_policy_group(None, "Access_IPG", **{kind.split("_")[0] + "_policy": "P"})
    with pytest.raises(NautobotError, match="leaf interface policy group 'Access_IPG' uses this"):
        lab.client.delete_fabric_object(kind, "P")
    lab.client.update_leaf_interface_policy_group(None, "Access_IPG", **{kind.split("_")[0] + "_policy": ""})
    lab.client.delete_fabric_object(kind, "P")
    assert kind.replace("_policy", "_policies") not in _fabric(lab)


# --- AEP with a VMM domain (2026-11-26, PBR NIP decision D6) -------------------------------------

def test_a_vmm_domain_is_added_to_an_aep_next_to_its_physical_domain(lab):
    """The VRF NIP's HOST_AAEP fronts Sales_PhyDom; the PBR NIP adds vCenter_VMM. Nothing is dropped,
    and a VMM domain sharing a physical domain's name stays a separate entry."""
    lab.client.create_aep(None, "HOST_AAEP", ["Sales_PhyDom"])
    lab.client.create_aep(None, "HOST_AAEP", [{"name": "vCenter_VMM", "type": "vmm"}, {"name": "Sales_PhyDom", "type": "vmm"}])
    aep = next(a for a in _fabric(lab)["aeps"] if a["name"] == "HOST_AAEP")
    assert aep["domains"] == ["Sales_PhyDom", {"name": "vCenter_VMM", "type": "vmm"}, {"name": "Sales_PhyDom", "type": "vmm"}]
    # calling it again changes nothing
    lab.client.create_aep(None, "HOST_AAEP", [{"name": "vCenter_VMM", "type": "vmm"}])
    assert len(next(a for a in _fabric(lab)["aeps"] if a["name"] == "HOST_AAEP")["domains"]) == 3


# --- create_concrete_device must not edit the record in place (2026-11-27) -----------------
# Live: the agent's create_concrete_device on FW reported success and nothing was stored. The
# method copied the Custom Field one level deep and then edited FW's own dict inside it, so
# pynautobot saw no change. This strict fake refuses that pattern, as Nautobot silently does.

def test_create_concrete_device_sends_a_new_object_not_the_edited_original(lab):
    lab.tenant.custom_fields = {"aci_l4l7_services": {"devices": [{
        "name": "FW", "device_type": "PHYSICAL", "physical_domain": "FW_PhyDom",
        "logical_interfaces": [{"name": "db_int"}, {"name": "backup_int"}]}]}}
    lab.tenant.snapshot = copy.deepcopy(lab.tenant.custom_fields)
    lab.client.create_concrete_device("ACI:sales", "FW", "FW_concrete", device_type="PHYSICAL", interfaces=[
        {"name": "c_db", "logical_interface": "db_int", "path_type": "vpc", "node_id": 101, "node_id2": 102, "policy_group": "FW_DB_vPC"}])
    stored = lab.tenant.updates[-1]["custom_fields"]["aci_l4l7_services"]["devices"][0]
    assert stored["concrete_devices"][0]["name"] == "FW_concrete"
    assert stored["logical_interfaces"][0]["concrete_interfaces"] == ["FW_concrete/c_db"]


# --- PC/vPC CDP / LLDP and APIC built-in policies (2026-11-30) ------------------------------

def test_a_pc_vpc_group_selects_cdp_lldp_and_a_built_in_port_channel_policy(lab):
    """Server_IPG, user's request 2026-11-30: Enable_CDP, Enable_LLDP and APIC's system-static-on."""
    lab.client.create_cdp_interface_policy(None, "Enable_CDP", "enabled")
    lab.client.create_lldp_interface_policy(None, "Enable_LLDP", "enabled", "enabled")
    result = lab.client.create_pc_vpc_policy_group(None, "Server_IPG", "vpc", aep="AEP1", lacp_policy="system-static-on",
                                                   cdp_policy="Enable_CDP", lldp_policy="Enable_LLDP")
    assert _fabric(lab)["pc_vpc_policy_groups"] == [
        {"name": "Server_IPG", "bundle_type": "vpc", "aep": "AEP1", "lacp_policy": "system-static-on",
         "cdp_policy": "Enable_CDP", "lldp_policy": "Enable_LLDP"}
    ]
    assert "lacp_policies" not in _fabric(lab), "a built-in policy is never declared"
    assert "warning" not in result


def test_a_pc_vpc_group_without_policies_stores_no_keys_and_warns_about_static_default(lab):
    """No key = unset: the APIC GUI field stays empty, APIC's default applies (user's rule 2026-11-30)."""
    result = lab.client.create_pc_vpc_policy_group(None, "G", "vpc", aep="AEP1")
    assert _fabric(lab)["pc_vpc_policy_groups"] == [{"name": "G", "bundle_type": "vpc", "aep": "AEP1"}]
    assert "No port-channel policy" in result["warning"] and "static" in result["warning"]


def test_default_named_by_a_nip_is_stored_and_set_explicitly(lab):
    lab.client.create_pc_vpc_policy_group(None, "G", "vpc", aep="AEP1", lacp_policy="default", cdp_policy="default")
    assert _fabric(lab)["pc_vpc_policy_groups"] == [
        {"name": "G", "bundle_type": "vpc", "aep": "AEP1", "lacp_policy": "default", "cdp_policy": "default"}]


@pytest.mark.parametrize("kwargs,message", [
    ({"cdp_policy": "Nope"}, "CDP interface policy 'Nope' does not exist"),
    ({"lldp_policy": "Nope"}, "LLDP interface policy 'Nope' does not exist"),
    ({"lacp_policy": "system-nope"}, "LACP policy 'system-nope' does not exist"),
])
def test_a_pc_vpc_group_refuses_an_unknown_policy_and_writes_nothing(lab, kwargs, message):
    before = copy.deepcopy(_fabric(lab))
    with pytest.raises(NautobotError, match=message):
        lab.client.create_pc_vpc_policy_group(None, "G", "vpc", aep="AEP1", **kwargs)
    assert _fabric(lab) == before


def test_updating_a_pc_vpc_group_switches_to_a_built_in_and_back_to_unset(lab):
    _vpc_ready(lab)
    lab.client.create_cdp_interface_policy(None, "Enable_CDP", "enabled")
    result = lab.client.update_pc_vpc_policy_group(None, "Srv1_vPC", lacp_policy="system-static-on", cdp_policy="Enable_CDP")
    assert result["changed"] == {"lacp_policy": "system-static-on", "cdp_policy": "Enable_CDP"}
    group = next(g for g in _fabric(lab)["pc_vpc_policy_groups"] if g["name"] == "Srv1_vPC")
    assert group == {"name": "Srv1_vPC", "bundle_type": "vpc", "aep": "AEP1", "lacp_policy": "system-static-on",
                     "cdp_policy": "Enable_CDP"}
    result = lab.client.update_pc_vpc_policy_group(None, "Srv1_vPC", lacp_policy="default", cdp_policy="")
    assert result["changed"] == {"lacp_policy": "default", "cdp_policy": ""}
    group = next(g for g in _fabric(lab)["pc_vpc_policy_groups"] if g["name"] == "Srv1_vPC")
    assert group == {"name": "Srv1_vPC", "bundle_type": "vpc", "aep": "AEP1", "lacp_policy": "default"}


def test_an_update_that_changes_nothing_is_refused(lab):
    _vpc_ready(lab)
    with pytest.raises(NautobotError, match="nothing to change"):
        lab.client.update_pc_vpc_policy_group(None, "Srv2_PC", lldp_policy="")
    with pytest.raises(NautobotError, match="nothing to change"):
        lab.client.update_leaf_interface_policy_group(None, "Access_IPG", cdp_policy="")


def test_an_access_port_group_selects_a_built_in_policy_without_declaring_it(lab):
    lab.client.update_leaf_interface_policy_group(None, "Access_IPG", cdp_policy="system-cdp-enabled")
    assert _fabric(lab)["leaf_interface_policy_groups"] == [
        {"name": "Access_IPG", "aep": "AEP1", "cdp_policy": "system-cdp-enabled"}
    ]
    assert "cdp_interface_policies" not in _fabric(lab)
    lab.client.update_leaf_interface_policy_group(None, "Access_IPG", cdp_policy="")
    assert _fabric(lab)["leaf_interface_policy_groups"] == [{"name": "Access_IPG", "aep": "AEP1"}]


def test_a_cdp_policy_selected_by_a_pc_vpc_group_cannot_be_deleted(lab):
    lab.client.create_cdp_interface_policy(None, "Enable_CDP", "enabled")
    lab.client.create_pc_vpc_policy_group(None, "G", "vpc", aep="AEP1", cdp_policy="Enable_CDP")
    with pytest.raises(NautobotError, match="PC/vPC policy group 'G' uses this CDP policy"):
        lab.client.delete_fabric_object("cdp_interface_policy", "Enable_CDP")


# --- update_vlan_pool (2026-12-07) ------------------------------------------------------------

def _pool_lab(lab):
    fields = copy.deepcopy(lab.loc.custom_fields)
    fields["aci_fabric_policies"]["vlan_pools"] = [
        {"name": "FW_PhyPool", "alloc_mode": "dynamic", "ranges": [{"from": 200, "to": 219, "alloc_mode": "dynamic", "role": "external"}]}]
    fields["aci_fabric_policies"]["physical_domains"] = [{"name": "FW_PhyDom", "vlan_pool": "FW_PhyPool"}]
    lab.loc.update({"custom_fields": fields})


def test_a_pool_becomes_static_and_its_ranges_follow_it(lab):
    _pool_lab(lab)
    result = lab.client.update_vlan_pool(None, "FW_PhyPool", "static")
    assert _fabric(lab)["vlan_pools"] == [
        {"name": "FW_PhyPool", "alloc_mode": "static", "ranges": [{"from": 200, "to": 219, "alloc_mode": "inherit", "role": "external"}]}]
    assert result["changed"] == {"alloc_mode": {"before": "dynamic", "after": "static"},
                                 "ranges": ["200-219: dynamic -> inherit"]}
    assert "FW_PhyDom" in result["warning"] and "replace" in result["warning"]


def test_update_vlan_pool_refuses_and_writes_nothing(lab):
    _pool_lab(lab)
    before = copy.deepcopy(_fabric(lab))
    for name, mode, why in (("Nope", "static", "not found"), ("FW_PhyPool", "dynamic", "already")):
        with pytest.raises(NautobotError, match=why):
            lab.client.update_vlan_pool(None, name, mode)
    assert _fabric(lab) == before
