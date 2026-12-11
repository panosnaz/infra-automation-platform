"""Unit tests for platform/python/generator/transformer.py.

No live Nautobot required -- builds fixture dicts matching the shape
NautobotClient.get_tenants()/get_prefixes() return (see client.py's GraphQL
queries) and asserts on build_netascode_yaml()'s output.

Covers ADR-020 Phase A item 1 (VRF/Bridge Domain attribute depth): custom
field values must appear in the generated YAML when set, and must be
omitted entirely when unset/null, so Terraform's own ACI defaults apply
(see main.tf's `lookup(..., null)`/`try(..., null)` pattern).
"""
from __future__ import annotations

import pytest

from generator.transformer import (
    APIC_BUILTIN_POLICIES,
    FabricInventoryError,
    PolicyReferenceError,
    build_netascode_yaml,
)


def _device(name: str, node_id: int | None, role: str = "leaf", pod_id: int | None = None,
            serial: str = "", interfaces: list[str] | None = None) -> dict:
    """Shape matching NautobotClient.get_devices() -- see client.py's
    _QUERY_DEVICES."""
    cf: dict = {}
    if node_id is not None:
        cf["aci_node_id"] = node_id
    if pod_id is not None:
        cf["aci_pod_id"] = pod_id
    return {
        "name": name,
        "serial": serial,
        "role": {"name": role},
        "device_type": {"model": "Nexus 9000v"},
        "location": {"name": "Isolated Lab Site"},
        "interfaces": [{"name": i, "enabled": True, "description": ""} for i in (interfaces or [])],
        "_custom_field_data": cf,
    }


def _tenant_with_static_path(node_id: int) -> list[dict]:
    """A minimal tenant whose EPG binds a static path on `node_id`."""
    return [{
        "name": "ACI:sales",
        "description": "",
        "vrfs": [],
        "_custom_field_data": {},
    }]


def _vlan_with_static_path(node_id: int) -> dict:
    return {
        "name": "Web_EPG",
        "vid": 11,
        "description": "",
        "tenant": {"name": "ACI:sales"},
        "_custom_field_data": {
            "aci_application_profile": "eCommerce_AP",
            "aci_epg_bridge_domain": "Presales_BD",
            "aci_static_paths": [
                {"node_id": node_id, "pod_id": 1, "module": 1, "port": 10, "encap": "vlan-11", "mode": "regular"}
            ],
        },
    }


def _tenant(name: str, vrfs: list[dict] | None = None) -> dict:
    return {"name": name, "description": "", "vrfs": vrfs or []}


def _prefix(prefix: str, tenant: str, bd_name: str, vrf: str, custom_fields: dict | None = None) -> dict:
    return {
        "prefix": prefix,
        "description": f"ACI Bridge Domain: {bd_name}:{tenant}",
        "tenant": {"name": tenant},
        "vrfs": [{"name": vrf}],
        "_custom_field_data": custom_fields or {},
    }


def test_baseline_output_unchanged_when_no_custom_fields_set():
    """Regression guard: existing Tenant/VRF/BD/Subnet behavior must be
    byte-for-byte unaffected when no ADR-020 custom fields are populated."""
    tenants = [_tenant("ACI:acme", vrfs=[{"name": "acme-vrf", "description": "d"}])]
    prefixes = [_prefix("10.0.0.0/24", "ACI:acme", "acme-bd", "acme-vrf")]

    result = build_netascode_yaml(tenants, prefixes)

    tenant = result["apic"]["tenants"][0]
    assert tenant["vrfs"][0] == {"name": "acme-vrf", "description": "d"}
    bd = tenant["bridge_domains"][0]
    assert set(bd.keys()) == {"name", "unicast_routing", "subnets", "vrf"}


def test_explicit_aci_gateway_ip_overrides_prefix_network_host_guess():
    tenants = [_tenant("ACI:acme", vrfs=[{"name": "acme-vrf"}])]
    prefix = _prefix("10.0.1.0/24", "ACI:acme", "acme-bd", "acme-vrf", {"aci_gateway_ip": "10.0.1.254/24"})

    bd = build_netascode_yaml(tenants, [prefix])["apic"]["tenants"][0]["bridge_domains"][0]

    assert bd["subnets"][0]["ip"] == "10.0.1.254/24"


def test_l3out_trunk_mode_maps_to_provider_regular_mode():
    tenants = [_tenant("ACI:acme", vrfs=[{"name": "acme-vrf"}])]
    tenants[0]["_custom_field_data"] = {
        "aci_l3outs": {
            "l3outs": [{
                "name": "bgp-out",
                "vrf": "acme-vrf",
                "node_profiles": [{
                    "name": "node-profile",
                    "interface_profiles": [{
                        "name": "interface-profile",
                        "interfaces": [{"node_id": 101, "mode": "trunk"}],
                    }],
                }],
            }]
        }
    }

    l3out = build_netascode_yaml(tenants, [])["apic"]["tenants"][0]["l3outs"][0]

    assert l3out["node_profiles"][0]["interface_profiles"][0]["interfaces"][0]["mode"] == "regular"


def test_l3out_shared_security_scope_includes_import_security():
    tenants = [_tenant("ACI:acme", vrfs=[{"name": "acme-vrf"}])]
    tenants[0]["_custom_field_data"] = {
        "aci_l3outs": {"l3outs": [{"name": "ospf-out", "vrf": "acme-vrf", "external_epgs": [{"name": "ext", "subnets": [{"ip": "10.0.0.0/24", "scope": ["shared-security"]}]}]}]}
    }

    subnet = build_netascode_yaml(tenants, [])["apic"]["tenants"][0]["l3outs"][0]["external_epgs"][0]["subnets"][0]

    assert subnet["scope"] == ["shared-security", "import-security"]


def test_bridge_domain_can_leave_subnet_under_epg():
    tenants = [_tenant("ACI:acme", vrfs=[{"name": "shared-vrf"}])]
    prefixes = [
        {
            **_prefix("192.0.2.0/32", "ACI:acme", "shared-bd", "shared-vrf"),
            "description": "ACI Bridge Domain: shared-bd:acme -- no-subnet",
        }
    ]

    bd = build_netascode_yaml(tenants, prefixes)["apic"]["tenants"][0]["bridge_domains"][0]

    assert bd == {"name": "shared-bd", "unicast_routing": True, "vrf": "shared-vrf"}


def test_epg_subnet_is_emitted_under_epg():
    tenants = [_tenant("ACI:acme", vrfs=[{"name": "shared-vrf"}])]
    prefixes = [_prefix("192.0.2.0/32", "ACI:acme", "shared-bd", "shared-vrf")]
    vlans = [{
        "name": "shared-epg",
        "tenant": {"name": "ACI:acme"},
        "_custom_field_data": {
            "aci_application_profile": "app",
            "aci_epg_bridge_domain": "shared-bd",
            "aci_epg_subnets": {"subnets": [{"ip": "10.0.4.254/24", "scope": ["shared"]}]},
        },
    }]

    epg = build_netascode_yaml(tenants, prefixes, vlans=vlans)["apic"]["tenants"][0]["application_profiles"][0]["endpoint_groups"][0]

    assert epg["subnets"] == [{"ip": "10.0.4.254/24", "scope": ["shared"]}]


def test_vrf_attribute_depth_emitted_when_custom_fields_set():
    tenants = [
        _tenant(
            "ACI:acme",
            vrfs=[
                {
                    "name": "acme-vrf",
                    "_custom_field_data": {
                        "aci_ip_data_plane_learning": False,
                        "aci_policy_control_enforcement_direction": "egress",
                        "aci_policy_control_enforcement_mode": "unenforced",
                    },
                }
            ],
        )
    ]

    result = build_netascode_yaml(tenants, prefixes=[])

    vrf = result["apic"]["tenants"][0]["vrfs"][0]
    assert vrf["ip_data_plane_learning"] == "disabled"
    assert vrf["policy_control_enforcement_direction"] == "egress"
    assert vrf["policy_control_enforcement_mode"] == "unenforced"


def test_vrf_ip_data_plane_learning_true_maps_to_enabled():
    tenants = [
        _tenant(
            "ACI:acme",
            vrfs=[{"name": "acme-vrf", "_custom_field_data": {"aci_ip_data_plane_learning": True}}],
        )
    ]

    result = build_netascode_yaml(tenants, prefixes=[])

    assert result["apic"]["tenants"][0]["vrfs"][0]["ip_data_plane_learning"] == "enabled"


def test_bridge_domain_attribute_depth_emitted_when_custom_fields_set():
    tenants = [_tenant("ACI:acme", vrfs=[{"name": "acme-vrf"}])]
    prefixes = [
        _prefix(
            "10.0.0.0/24",
            "ACI:acme",
            "acme-bd",
            "acme-vrf",
            custom_fields={
                "aci_bd_mac": "00:11:22:33:44:55",
                "aci_bd_arp_flooding": True,
                "aci_bd_advertise_host_routes": True,
                "aci_bd_l2_unknown_unicast": "flood",
                "aci_bd_l3_unknown_multicast": "opt-flood",
                "aci_bd_multi_destination": "drop",
                "aci_bd_ep_move_detect_mode": "garp",
                "aci_bd_pim": True,
            },
        )
    ]

    result = build_netascode_yaml(tenants, prefixes)

    bd = result["apic"]["tenants"][0]["bridge_domains"][0]
    assert bd["mac"] == "00:11:22:33:44:55"
    assert bd["arp_flooding"] is True
    assert bd["advertise_host_routes"] is True
    assert bd["l2_unknown_unicast"] == "flood"
    assert bd["l3_unknown_multicast"] == "opt-flood"
    assert bd["multi_destination"] == "drop"
    assert bd["ep_move_detect_mode"] == "garp"
    assert bd["pim"] is True


def test_bridge_domain_boolean_false_is_still_emitted_not_treated_as_unset():
    """An explicit False must be distinguished from "never set" (None) --
    both are falsy in Python, but only None should be omitted."""
    tenants = [_tenant("ACI:acme", vrfs=[{"name": "acme-vrf"}])]
    prefixes = [
        _prefix(
            "10.0.0.0/24",
            "ACI:acme",
            "acme-bd",
            "acme-vrf",
            custom_fields={"aci_bd_arp_flooding": False, "aci_bd_pim": False},
        )
    ]

    result = build_netascode_yaml(tenants, prefixes)

    bd = result["apic"]["tenants"][0]["bridge_domains"][0]
    assert bd["arp_flooding"] is False
    assert bd["pim"] is False


def test_bridge_domain_unicast_routing_off_is_emitted_when_set():
    """An L2-only BD (a firewall cluster or failover link): aci_bd_unicast_routing False."""
    tenants = [_tenant("ACI:acme", vrfs=[{"name": "acme-vrf"}])]
    prefixes = [_prefix("10.0.0.0/24", "ACI:acme", "acme-bd", "acme-vrf",
                        custom_fields={"aci_bd_unicast_routing": False})]
    bd = build_netascode_yaml(tenants, prefixes)["apic"]["tenants"][0]["bridge_domains"][0]
    assert bd["unicast_routing"] is False


def test_bridge_domain_unicast_routing_stays_on_when_the_field_is_unset():
    tenants = [_tenant("ACI:acme", vrfs=[{"name": "acme-vrf"}])]
    prefixes = [_prefix("10.0.0.0/24", "ACI:acme", "acme-bd", "acme-vrf", custom_fields={})]
    bd = build_netascode_yaml(tenants, prefixes)["apic"]["tenants"][0]["bridge_domains"][0]
    assert bd["unicast_routing"] is True


def test_bridge_domain_ip_data_plane_learning_is_emitted_when_set():
    tenants = [_tenant("ACI:acme", vrfs=[{"name": "acme-vrf"}])]
    prefixes = [_prefix("10.0.0.0/24", "ACI:acme", "acme-bd", "acme-vrf",
                        custom_fields={"aci_bd_ip_data_plane_learning": "disabled"})]
    bd = build_netascode_yaml(tenants, prefixes)["apic"]["tenants"][0]["bridge_domains"][0]
    assert bd["ip_data_plane_learning"] == "disabled"


def test_bridge_domain_ip_data_plane_learning_is_absent_when_unset():
    """Unset must stay unset: the APIC default (enabled) applies, nothing is rendered."""
    tenants = [_tenant("ACI:acme", vrfs=[{"name": "acme-vrf"}])]
    for cf in ({}, {"aci_bd_ip_data_plane_learning": None}, {"aci_bd_ip_data_plane_learning": ""}):
        prefixes = [_prefix("10.0.0.0/24", "ACI:acme", "acme-bd", "acme-vrf", custom_fields=cf)]
        bd = build_netascode_yaml(tenants, prefixes)["apic"]["tenants"][0]["bridge_domains"][0]
        assert "ip_data_plane_learning" not in bd, cf


def test_bridge_domain_omits_attributes_entirely_when_custom_fields_unset():
    tenants = [_tenant("ACI:acme", vrfs=[{"name": "acme-vrf"}])]
    prefixes = [_prefix("10.0.0.0/24", "ACI:acme", "acme-bd", "acme-vrf", custom_fields={})]

    result = build_netascode_yaml(tenants, prefixes)

    bd = result["apic"]["tenants"][0]["bridge_domains"][0]
    for key in (
        "mac",
        "arp_flooding",
        "advertise_host_routes",
        "l2_unknown_unicast",
        "l3_unknown_multicast",
        "multi_destination",
        "ep_move_detect_mode",
        "pim",
    ):
        assert key not in bd


def test_bridge_domain_omits_attributes_when_custom_field_explicitly_null():
    """Nautobot returns explicit `null` (not a missing key) for a custom
    field that exists but was never set on this particular object --
    handled the same as an absent key."""
    tenants = [_tenant("ACI:acme", vrfs=[{"name": "acme-vrf"}])]
    prefixes = [
        _prefix(
            "10.0.0.0/24",
            "ACI:acme",
            "acme-bd",
            "acme-vrf",
            custom_fields={"aci_bd_arp_flooding": None, "aci_bd_mac": None},
        )
    ]

    result = build_netascode_yaml(tenants, prefixes)

    bd = result["apic"]["tenants"][0]["bridge_domains"][0]
    assert "arp_flooding" not in bd
    assert "mac" not in bd


def _vlan(name: str, tenant: str, vid: int = 100, description: str = "", custom_fields: dict | None = None) -> dict:
    return {
        "name": name,
        "vid": vid,
        "description": description,
        "tenant": {"name": tenant},
        "_custom_field_data": custom_fields or {},
    }


def test_baseline_output_has_no_application_profiles_when_no_vlans_given():
    """Regression guard: build_netascode_yaml must remain callable without
    the vlans parameter (backward compatibility for existing callers)."""
    tenants = [_tenant("ACI:acme", vrfs=[{"name": "acme-vrf"}])]

    result = build_netascode_yaml(tenants, prefixes=[])

    assert "application_profiles" not in result["apic"]["tenants"][0]


def test_vlan_without_both_epg_custom_fields_is_skipped():
    """Opt-in requirement: a VLAN missing either aci_application_profile or
    aci_epg_bridge_domain must not produce an EPG (it's an ordinary IPAM
    VLAN unrelated to ACI)."""
    tenants = [_tenant("ACI:acme", vrfs=[{"name": "acme-vrf"}])]
    vlans = [
        _vlan("plain-vlan", "ACI:acme"),
        _vlan("half-set", "ACI:acme", custom_fields={"aci_application_profile": "web-ap"}),
    ]

    result = build_netascode_yaml(tenants, prefixes=[], vlans=vlans)

    assert "application_profiles" not in result["apic"]["tenants"][0]


def test_application_profile_and_epg_emitted_when_both_custom_fields_set():
    tenants = [_tenant("ACI:acme", vrfs=[{"name": "acme-vrf"}])]
    vlans = [
        _vlan(
            "web-epg",
            "ACI:acme",
            description="Web tier",
            custom_fields={
                "aci_application_profile": "web-ap",
                "aci_epg_bridge_domain": "web-bd",
            },
        )
    ]

    result = build_netascode_yaml(tenants, prefixes=[], vlans=vlans)

    aps = result["apic"]["tenants"][0]["application_profiles"]
    assert aps == [
        {
            "name": "web-ap",
            "endpoint_groups": [
                {"name": "web-epg", "bridge_domain": "web-bd", "description": "Web tier"}
            ],
        }
    ]


def test_epgs_grouped_by_application_profile_name():
    tenants = [_tenant("ACI:acme", vrfs=[{"name": "acme-vrf"}])]
    vlans = [
        _vlan(
            "web-epg",
            "ACI:acme",
            custom_fields={"aci_application_profile": "web-ap", "aci_epg_bridge_domain": "web-bd"},
        ),
        _vlan(
            "db-epg",
            "ACI:acme",
            custom_fields={"aci_application_profile": "web-ap", "aci_epg_bridge_domain": "db-bd"},
        ),
        _vlan(
            "other-epg",
            "ACI:acme",
            custom_fields={"aci_application_profile": "other-ap", "aci_epg_bridge_domain": "other-bd"},
        ),
    ]

    result = build_netascode_yaml(tenants, prefixes=[], vlans=vlans)

    aps = {ap["name"]: ap for ap in result["apic"]["tenants"][0]["application_profiles"]}
    assert {epg["name"] for epg in aps["web-ap"]["endpoint_groups"]} == {"web-epg", "db-epg"}
    assert {epg["name"] for epg in aps["other-ap"]["endpoint_groups"]} == {"other-epg"}


def test_epg_preferred_group_member_only_emitted_when_true():
    tenants = [_tenant("ACI:acme", vrfs=[{"name": "acme-vrf"}])]
    vlans = [
        _vlan(
            "web-epg",
            "ACI:acme",
            custom_fields={
                "aci_application_profile": "web-ap",
                "aci_epg_bridge_domain": "web-bd",
                "aci_epg_preferred_group_member": True,
            },
        ),
        _vlan(
            "db-epg",
            "ACI:acme",
            custom_fields={
                "aci_application_profile": "web-ap",
                "aci_epg_bridge_domain": "db-bd",
                "aci_epg_preferred_group_member": False,
            },
        ),
    ]

    result = build_netascode_yaml(tenants, prefixes=[], vlans=vlans)

    epgs = {e["name"]: e for e in result["apic"]["tenants"][0]["application_profiles"][0]["endpoint_groups"]}
    assert epgs["web-epg"]["preferred_group_member"] is True
    assert "preferred_group_member" not in epgs["db-epg"]


def _tenant_with_contracts(name: str, aci_contracts: dict | None = None) -> dict:
    return {
        "name": name,
        "description": "",
        "vrfs": [],
        "_custom_field_data": {"aci_contracts": aci_contracts} if aci_contracts is not None else {},
    }


def test_baseline_output_has_no_filters_or_contracts_when_custom_field_unset():
    """Regression guard: tenants without the aci_contracts custom field (or
    with no _custom_field_data at all) must not get filters/contracts keys."""
    tenants = [_tenant("ACI:acme", vrfs=[{"name": "acme-vrf"}])]

    result = build_netascode_yaml(tenants, prefixes=[])

    tenant = result["apic"]["tenants"][0]
    assert "filters" not in tenant
    assert "contracts" not in tenant


def test_filters_and_contracts_emitted_from_custom_field():
    tenants = [
        _tenant_with_contracts(
            "ACI:acme",
            aci_contracts={
                "filters": [
                    {
                        "name": "web-filter",
                        "entries": [
                            {
                                "name": "http",
                                "ether_type": "ip",
                                "ip_protocol": "tcp",
                                "dest_from_port": "http",
                                "dest_to_port": "http",
                            }
                        ],
                    }
                ],
                "contracts": [
                    {
                        "name": "web-to-db",
                        "scope": "context",
                        "subjects": [{"name": "web-to-db-subj", "filters": ["web-filter"]}],
                    }
                ],
            },
        )
    ]

    result = build_netascode_yaml(tenants, prefixes=[])

    tenant = result["apic"]["tenants"][0]
    assert tenant["filters"] == [
        {
            "name": "web-filter",
            "entries": [
                {
                    "name": "http",
                    "ether_type": "ip",
                    "ip_protocol": "tcp",
                    "dest_from_port": "http",
                    "dest_to_port": "http",
                }
            ],
        }
    ]
    assert tenant["contracts"] == [
        {
            "name": "web-to-db",
            "scope": "context",
            "subjects": [{"name": "web-to-db-subj", "filters": ["web-filter"]}],
        }
    ]


def test_epg_provided_and_consumed_contracts_emitted_only_when_set():
    tenants = [_tenant("ACI:acme", vrfs=[{"name": "acme-vrf"}])]
    vlans = [
        _vlan(
            "web-epg",
            "ACI:acme",
            custom_fields={
                "aci_application_profile": "web-ap",
                "aci_epg_bridge_domain": "web-bd",
                "aci_epg_contracts": {"provided": ["web-to-db"]},
            },
        ),
        _vlan(
            "db-epg",
            "ACI:acme",
            custom_fields={
                "aci_application_profile": "web-ap",
                "aci_epg_bridge_domain": "db-bd",
                "aci_epg_contracts": {"consumed": ["web-to-db"]},
            },
        ),
        _vlan(
            "no-contracts-epg",
            "ACI:acme",
            custom_fields={"aci_application_profile": "web-ap", "aci_epg_bridge_domain": "other-bd"},
        ),
    ]

    result = build_netascode_yaml(tenants, prefixes=[], vlans=vlans)

    epgs = {e["name"]: e for e in result["apic"]["tenants"][0]["application_profiles"][0]["endpoint_groups"]}
    assert epgs["web-epg"]["provided_contracts"] == ["web-to-db"]
    assert "consumed_contracts" not in epgs["web-epg"]
    assert epgs["db-epg"]["consumed_contracts"] == ["web-to-db"]
    assert "provided_contracts" not in epgs["db-epg"]
    assert "provided_contracts" not in epgs["no-contracts-epg"]
    assert "consumed_contracts" not in epgs["no-contracts-epg"]


def test_epg_domains_emitted_only_when_set():
    tenants = [_tenant("ACI:acme", vrfs=[{"name": "acme-vrf"}])]
    vlans = [
        _vlan(
            "web-epg",
            "ACI:acme",
            custom_fields={
                "aci_application_profile": "web-ap",
                "aci_epg_bridge_domain": "web-bd",
                "aci_epg_domains": {
                    "domains": [
                        {"name": "phys-dom", "domain_type": "physical"},
                        {"name": "vmm-dom", "domain_type": "vmm", "resolution_immediacy": "immediate"},
                    ]
                },
            },
        ),
        _vlan(
            "no-domains-epg",
            "ACI:acme",
            custom_fields={"aci_application_profile": "web-ap", "aci_epg_bridge_domain": "other-bd"},
        ),
    ]

    result = build_netascode_yaml(tenants, prefixes=[], vlans=vlans)

    epgs = {e["name"]: e for e in result["apic"]["tenants"][0]["application_profiles"][0]["endpoint_groups"]}
    assert epgs["web-epg"]["domains"] == [
        {"name": "phys-dom", "domain_type": "physical"},
        {"name": "vmm-dom", "domain_type": "vmm", "resolution_immediacy": "immediate"},
    ]
    assert "domains" not in epgs["no-domains-epg"]


def test_baseline_output_has_no_l3outs_when_custom_field_unset():
    """Regression guard: tenants without the aci_l3outs custom field must
    not get an l3outs key."""
    tenants = [_tenant("ACI:acme", vrfs=[{"name": "acme-vrf"}])]

    result = build_netascode_yaml(tenants, prefixes=[])

    assert "l3outs" not in result["apic"]["tenants"][0]


def test_l3outs_emitted_from_custom_field():
    tenants = [
        _tenant_with_contracts(
            "ACI:acme",
            aci_contracts=None,
        )
    ]
    tenants[0]["_custom_field_data"] = {
        "aci_l3outs": {
            "l3outs": [
                {
                    "name": "l3out-internet",
                    "vrf": "acme-vrf",
                    "description": "Internet L3Out",
                    "external_epgs": [
                        {
                            "name": "ext-epg-internet",
                            "provided_contracts": ["web-to-db"],
                            "subnets": [{"ip": "0.0.0.0/0", "scope": ["import-security"], "aggregate": "shared-rtctrl"}],
                        }
                    ],
                }
            ]
        }
    }

    result = build_netascode_yaml(tenants, prefixes=[])

    tenant = result["apic"]["tenants"][0]
    assert tenant["l3outs"] == [
        {
            "name": "l3out-internet",
            "vrf": "acme-vrf",
            "description": "Internet L3Out",
            "external_epgs": [
                {
                    "name": "ext-epg-internet",
                    "provided_contracts": ["web-to-db"],
                    "subnets": [{"ip": "0.0.0.0/0", "scope": ["import-security"], "aggregate": "shared-rtctrl"}],
                }
            ],
        }
    ]


def _location(name: str, aci_fabric_policies: dict | None = None) -> dict:
    return {
        "name": name,
        "_custom_field_data": {"aci_fabric_policies": aci_fabric_policies} if aci_fabric_policies is not None else {},
    }


def test_baseline_output_has_no_fabric_or_access_policies_when_locations_unset():
    """Regression guard: build_netascode_yaml must remain callable without
    the locations parameter (backward compatibility), and must not add
    fabric_policies/access_policies keys when no location has the custom
    field set."""
    tenants = [_tenant("ACI:acme", vrfs=[{"name": "acme-vrf"}])]

    result = build_netascode_yaml(tenants, prefixes=[])

    assert "fabric_policies" not in result["apic"]
    assert "access_policies" not in result["apic"]

    result = build_netascode_yaml(tenants, prefixes=[], locations=[_location("ACI-Lab")])

    assert "fabric_policies" not in result["apic"]
    assert "access_policies" not in result["apic"]


def test_fabric_and_access_policies_emitted_from_location_custom_field():
    locations = [
        _location(
            "ACI-Lab",
            aci_fabric_policies={
                "vlan_pools": [
                    {
                        "name": "pool1",
                        "alloc_mode": "static",
                        "ranges": [{"from": "vlan-100", "to": "vlan-200", "alloc_mode": "static", "role": "external"}],
                    }
                ],
                "physical_domains": [{"name": "phys1", "vlan_pool": "pool1"}],
                "aeps": [{"name": "aep1", "domains": ["phys1"]}],
                "leaf_interface_policy_groups": [{"name": "ipg1", "aep": "aep1"}],
            },
        )
    ]

    result = build_netascode_yaml([], prefixes=[], locations=locations)

    assert result["apic"]["fabric_policies"] == {
        "vlan_pools": [
            {
                "name": "pool1",
                "alloc_mode": "static",
                "ranges": [{"from": "vlan-100", "to": "vlan-200", "alloc_mode": "static", "role": "external"}],
            }
        ]
    }
    assert result["apic"]["access_policies"] == {
        "physical_domains": [{"name": "phys1", "vlan_pool": "pool1"}],
        "aeps": [{"name": "aep1", "domains": ["phys1"]}],
        "leaf_interface_policy_groups": [{"name": "ipg1", "aep": "aep1"}],
    }


def test_fabric_and_access_policies_aggregated_across_multiple_locations():
    locations = [
        _location("site-a", aci_fabric_policies={"vlan_pools": [{"name": "pool-a", "alloc_mode": "static"}]}),
        _location("site-b", aci_fabric_policies={"vlan_pools": [{"name": "pool-b", "alloc_mode": "dynamic"}]}),
        _location("site-c"),
    ]

    result = build_netascode_yaml([], prefixes=[], locations=locations)

    names = {p["name"] for p in result["apic"]["fabric_policies"]["vlan_pools"]}
    assert names == {"pool-a", "pool-b"}


def test_vmm_domains_emitted_from_location_custom_field():
    locations = [
        _location(
            "ACI-Lab",
            aci_fabric_policies={
                "vmm_domains": [
                    {
                        "name": "vmm1",
                        "vendor": "VMware",
                        "vlan_pool": "pool1",
                        "controller": {
                            "name": "vc1",
                            "host_or_ip": "vcenter.example.com",
                            "root_cont_name": "Datacenter1",
                        },
                        "credential": {"name": "vc1-cred"},
                    }
                ],
            },
        )
    ]

    result = build_netascode_yaml([], prefixes=[], locations=locations)

    assert result["apic"]["fabric_policies"]["vmm_domains"] == [
        {
            "name": "vmm1",
            "vendor": "VMware",
            "vlan_pool": "pool1",
            "controller": {
                "name": "vc1",
                "host_or_ip": "vcenter.example.com",
                "root_cont_name": "Datacenter1",
            },
            "credential": {"name": "vc1-cred"},
        }
    ]


def test_vmm_domains_absent_when_unset():
    locations = [_location("ACI-Lab", aci_fabric_policies={"vlan_pools": [{"name": "pool1", "alloc_mode": "static"}]})]

    result = build_netascode_yaml([], prefixes=[], locations=locations)

    assert "vmm_domains" not in result["apic"]["fabric_policies"]


def test_vmm_domains_aggregated_across_multiple_locations():
    locations = [
        _location("site-a", aci_fabric_policies={"vmm_domains": [{"name": "vmm-a", "vendor": "VMware"}]}),
        _location("site-b", aci_fabric_policies={"vmm_domains": [{"name": "vmm-b", "vendor": "VMware"}]}),
        _location("site-c"),
    ]

    result = build_netascode_yaml([], prefixes=[], locations=locations)

    names = {d["name"] for d in result["apic"]["fabric_policies"]["vmm_domains"]}
    assert names == {"vmm-a", "vmm-b"}


def test_coop_and_isis_policies_emitted_from_location_custom_field():
    locations = [
        _location(
            "ACI-Lab",
            aci_fabric_policies={
                "coop": {"type": "strict"},
                "isis": {"mtu": 1492, "redistrib_metric": 60},
            },
        )
    ]

    result = build_netascode_yaml([], prefixes=[], locations=locations)

    assert result["apic"]["fabric_policies"]["coop"] == {"type": "strict"}
    assert result["apic"]["fabric_policies"]["isis"] == {"mtu": 1492, "redistrib_metric": 60}


def test_coop_and_isis_policies_absent_when_unset():
    locations = [_location("ACI-Lab", aci_fabric_policies={"vlan_pools": [{"name": "pool1", "alloc_mode": "static"}]})]

    result = build_netascode_yaml([], prefixes=[], locations=locations)

    assert "coop" not in result["apic"]["fabric_policies"]
    assert "isis" not in result["apic"]["fabric_policies"]


def test_coop_and_isis_policies_singleton_last_location_wins():
    locations = [
        _location("site-a", aci_fabric_policies={"coop": {"type": "strict"}}),
        _location("site-b", aci_fabric_policies={"coop": {"type": "lax"}}),
    ]

    result = build_netascode_yaml([], prefixes=[], locations=locations)

    assert result["apic"]["fabric_policies"]["coop"] == {"type": "lax"}


def test_pod_policy_groups_emitted_and_aggregated_across_locations():
    locations = [
        _location("site-a", aci_fabric_policies={"pod_policy_groups": [{"name": "pod-pg-a"}]}),
        _location("site-b", aci_fabric_policies={"pod_policy_groups": [{"name": "pod-pg-b"}]}),
        _location("site-c"),
    ]

    result = build_netascode_yaml([], prefixes=[], locations=locations)

    names = {g["name"] for g in result["apic"]["fabric_policies"]["pod_policy_groups"]}
    assert names == {"pod-pg-a", "pod-pg-b"}


def test_pod_policy_groups_absent_when_unset():
    locations = [_location("ACI-Lab", aci_fabric_policies={"vlan_pools": [{"name": "pool1", "alloc_mode": "static"}]})]

    result = build_netascode_yaml([], prefixes=[], locations=locations)

    assert "pod_policy_groups" not in result["apic"]["fabric_policies"]


def test_fault_and_syslog_policies_emitted_from_location_custom_field():
    locations = [
        _location(
            "ACI-Lab",
            aci_fabric_policies={
                "fault_lifecycle": {"soak": 120, "retain": 3600, "clear": 120},
                "syslog_system_msg": {"admin_state": "monitor"},
                "syslog_rate_limit": {"enabled": True, "limit_per_sec": 500},
            },
        )
    ]

    result = build_netascode_yaml([], prefixes=[], locations=locations)

    assert result["apic"]["fabric_policies"]["fault_lifecycle"] == {"soak": 120, "retain": 3600, "clear": 120}
    assert result["apic"]["fabric_policies"]["syslog_system_msg"] == {"admin_state": "monitor"}
    assert result["apic"]["fabric_policies"]["syslog_rate_limit"] == {"enabled": True, "limit_per_sec": 500}


def test_fault_and_syslog_policies_absent_when_unset():
    locations = [_location("ACI-Lab", aci_fabric_policies={"vlan_pools": [{"name": "pool1", "alloc_mode": "static"}]})]

    result = build_netascode_yaml([], prefixes=[], locations=locations)

    assert "fault_lifecycle" not in result["apic"]["fabric_policies"]
    assert "syslog_system_msg" not in result["apic"]["fabric_policies"]
    assert "syslog_rate_limit" not in result["apic"]["fabric_policies"]


def test_fault_and_syslog_policies_singleton_last_location_wins():
    locations = [
        _location("site-a", aci_fabric_policies={"syslog_rate_limit": {"enabled": True, "limit_per_sec": 500}}),
        _location("site-b", aci_fabric_policies={"syslog_rate_limit": {"enabled": False, "limit_per_sec": 100}}),
    ]

    result = build_netascode_yaml([], prefixes=[], locations=locations)

    assert result["apic"]["fabric_policies"]["syslog_rate_limit"] == {"enabled": False, "limit_per_sec": 100}


def _location_aaa(name: str, aci_aaa_policies: dict | None = None) -> dict:
    return {
        "name": name,
        "_custom_field_data": {"aci_aaa_policies": aci_aaa_policies} if aci_aaa_policies is not None else {},
    }


def test_aaa_policies_emitted_from_location_custom_field():
    locations = [
        _location_aaa(
            "ACI-Lab",
            aci_aaa_policies={
                "security_domains": [{"name": "phase-f-domain", "description": "test"}],
                "local_users": [
                    {
                        "name": "phase-f-user",
                        "email": "test@example.com",
                        "security_domains": [{"name": "phase-f-domain", "roles": [{"name": "read-all", "priv_type": "readPriv"}]}],
                    }
                ],
            },
        )
    ]

    result = build_netascode_yaml([], prefixes=[], locations=locations)

    assert result["apic"]["aaa_policies"]["security_domains"] == [{"name": "phase-f-domain", "description": "test"}]
    assert result["apic"]["aaa_policies"]["local_users"] == [
        {
            "name": "phase-f-user",
            "email": "test@example.com",
            "security_domains": [{"name": "phase-f-domain", "roles": [{"name": "read-all", "priv_type": "readPriv"}]}],
        }
    ]


def test_aaa_policies_absent_when_unset():
    result = build_netascode_yaml([], prefixes=[], locations=[_location_aaa("ACI-Lab")])

    assert "aaa_policies" not in result["apic"]


def test_aaa_policies_aggregated_across_multiple_locations():
    locations = [
        _location_aaa("site-a", aci_aaa_policies={"security_domains": [{"name": "domain-a"}]}),
        _location_aaa("site-b", aci_aaa_policies={"local_users": [{"name": "user-b"}]}),
        _location_aaa("site-c"),
    ]

    result = build_netascode_yaml([], prefixes=[], locations=locations)

    assert result["apic"]["aaa_policies"]["security_domains"] == [{"name": "domain-a"}]
    assert result["apic"]["aaa_policies"]["local_users"] == [{"name": "user-b"}]


# Ported from copilot/aci-platform-comparison (2026-09-08).
def test_l4l7_services_emitted_from_tenant_custom_field():
    tenants = [
        {
            "name": "ACI:acme",
            "description": "",
            "vrfs": [],
            "_custom_field_data": {
                "aci_l4l7_services": {
                    "devices": [
                        {
                            "name": "fw",
                            "service_type": "FW",
                            "logical_interfaces": [{"name": "inside"}, {"name": "outside"}],
                        }
                    ],
                    "service_graphs": [
                        {"name": "fw-graph", "contract": "web-to-db", "device": "fw"}
                    ],
                    "redirect_policies": [
                        {"name": "web-pbr", "destinations": [{"ip": "10.0.0.10", "mac": "00:11:22:33:44:55"}]}
                    ],
                }
            },
        }
    ]

    result = build_netascode_yaml(tenants, prefixes=[])

    assert result["apic"]["tenants"][0]["services"] == {
        "devices": [
            {
                "name": "fw",
                "service_type": "FW",
                "logical_interfaces": [{"name": "inside"}, {"name": "outside"}],
            }
        ],
        "service_graphs": [{"name": "fw-graph", "contract": "web-to-db", "device": "fw"}],
        "redirect_policies": [
            {"name": "web-pbr", "destinations": [{"ip": "10.0.0.10", "mac": "00:11:22:33:44:55"}]}
        ],
    }


def test_vrf_route_leaks_emitted_from_tenant_custom_field():
    tenants = [
        {
            "name": "ACI:shared-services",
            "description": "",
            "vrfs": [],
            "_custom_field_data": {
                "aci_vrf_route_leaks": {
                    "route_leaks": [
                        {
                            "name": "shared-to-app",
                            "source_vrf": "Shared_Services_VRF",
                            "destination_vrf": "App_VRF",
                            "subnet": "10.10.10.0/24",
                            "allow_l3out_advertisement": False,
                        },
                        {
                            "name": "l3out-to-app",
                            "source_vrf": "External_VRF",
                            "destination_vrf": "App_VRF",
                            "subnet": "172.16.200.200/32",
                            "allow_l3out_advertisement": True,
                        },
                    ]
                }
            },
        }
    ]

    result = build_netascode_yaml(tenants, prefixes=[])

    assert result["apic"]["tenants"][0]["vrf_route_leaks"][1]["allow_l3out_advertisement"] is True
    assert result["apic"]["tenants"][0]["vrf_route_leaks"][0]["source_vrf"] == "Shared_Services_VRF"


def test_access_bindings_and_l3out_protocol_intent_are_preserved():
    """Ported from copilot/aci-platform-comparison, adapted: that branch's
    EPG-to-domain binding (aci_physical_domains/aci_vmm_domains) was not
    ported (see _build_application_profiles()'s own comment) -- only the
    static_paths and L3Out protocol portions apply here. Domain binding is
    covered separately by test_epg_domains_emitted_only_when_set (the
    aci_epg_domains + bind_epg_domain path)."""
    tenants = [
        {
            "name": "ACI:acme",
            "description": "",
            "vrfs": [],
            "_custom_field_data": {
                "aci_l3outs": {
                    "l3outs": [
                        {
                            "name": "BGP_L3Out",
                            "vrf": "app-vrf",
                            "protocol": "bgp",
                            "node_profiles": [{"name": "L101", "nodes": [{"node_id": 101}]}],
                        }
                    ]
                }
            },
        }
    ]
    vlans = [
        {
            "name": "web-epg",
            "tenant": {"name": "ACI:acme"},
            "description": "",
            "_custom_field_data": {
                "aci_application_profile": "web-ap",
                "aci_epg_bridge_domain": "web-bd",
                "aci_static_paths": [{"pod_id": 1, "node_id": 101, "module": 1, "port": 5, "encap": "vlan-120", "mode": "regular"}],
            },
        }
    ]
    result = build_netascode_yaml(tenants, prefixes=[], vlans=vlans)

    assert result["apic"]["tenants"][0]["l3outs"][0]["protocol"] == "bgp"
    epg = result["apic"]["tenants"][0]["application_profiles"][0]["endpoint_groups"][0]
    assert epg["static_paths"][0]["port"] == 5


def test_xml_compatible_access_hierarchy_emitted_from_location_policy():
    locations = [
        _location(
            "ACI-Lab",
            aci_fabric_policies={
                # Declared since 2026-10-12: a selector naming an undeclared
                # group never planned (main.tf indexes the group map by name),
                # and the generator now says so instead of Terraform.
                "leaf_interface_policy_groups": [{"name": "ExtL3_IPG"}],
                "access_port_profiles": [
                    {
                        "name": "LEAF101_IFP",
                        "selectors": [
                            {
                                "name": "Ext_Nexus",
                                "policy_group": "ExtL3_IPG",
                                "blocks": [{"name": "portblk_ext_nexus", "from_card": 1, "to_card": 1, "from_port": 4, "to_port": 4}],
                            }
                        ],
                    }
                ],
                "leaf_profiles": [
                    {
                        "name": "LEAF101_SWP",
                        "access_port_profiles": ["LEAF101_IFP"],
                        "selectors": [
                            {"name": "LEAF101_Sel", "node_blocks": [{"name": "nodeblk_101_101", "from_node": 101, "to_node": 101}]}
                        ],
                    }
                ],
            },
        )
    ]

    result = build_netascode_yaml([], prefixes=[], locations=locations)
    access = result["apic"]["access_policies"]

    assert access["access_port_profiles"][0]["selectors"][0]["blocks"][0]["from_port"] == 4
    assert access["leaf_profiles"][0]["selectors"][0]["node_blocks"][0]["from_node"] == 101


# ---------------------------------------------------------------------------
# Fabric inventory (2026-09-14) -- leaf/spine switches sourced from Nautobot
# DCIM Devices, and validation of every node reference against them.
#
# This exists because the APIC accepts a `topology/pod-N/paths-M/...` DN
# naming a switch that does not exist and silently leaves the relation at
# `state: unformed` -- no Terraform error, no pipeline failure, no fault
# naming the intent that caused it. Generation time is the only place the
# mistake is still cheap to catch, so these tests guard a real silent-failure
# mode rather than a formatting preference.
# ---------------------------------------------------------------------------

def test_fabric_inventory_emitted_from_leaf_and_spine_devices():
    result = build_netascode_yaml(
        tenants=[], prefixes=[],
        devices=[
            _device("leaf-a", 101, "leaf", pod_id=1, serial="FDO23100852", interfaces=["eth1/4"]),
            _device("spine-1", 1001, "spine", pod_id=1, serial="FDO2306FG77"),
        ],
    )

    nodes = result["apic"]["fabric_inventory"]["nodes"]
    assert [n["node_id"] for n in nodes] == [101, 1001]
    assert nodes[0]["role"] == "leaf"
    assert nodes[0]["serial"] == "FDO23100852"
    assert nodes[0]["interfaces"] == [{"name": "eth1/4", "enabled": True}]
    assert nodes[1]["role"] == "spine"
    # A spine with no modeled interfaces is normal, not an error.
    assert "interfaces" not in nodes[1]


def test_fabric_inventory_absent_when_no_devices_given():
    """Callers predating this parameter must be unaffected -- no inventory
    key at all, rather than an empty one."""
    result = build_netascode_yaml(tenants=[], prefixes=[])
    assert "fabric_inventory" not in result["apic"]


def test_non_fabric_devices_are_ignored():
    """The APIC controller and any unrelated Device in the same Nautobot
    must not be mistaken for a switch. Opt-in by role, same rule as
    EPG-from-VLAN."""
    result = build_netascode_yaml(
        tenants=[], prefixes=[],
        devices=[
            _device("apic1", 1, role="controller"),
            _device("jump-host", 50, role="server"),
            _device("leaf-a", 101, role="leaf"),
        ],
    )

    nodes = result["apic"]["fabric_inventory"]["nodes"]
    assert [n["name"] for n in nodes] == ["leaf-a"]


def test_fabric_device_without_node_id_is_excluded_with_a_warning(capsys):
    """A switch missing aci_node_id cannot be resolved to a DN, so it is
    excluded -- but silently dropping it would make the later validation
    error baffling, hence the warning."""
    result = build_netascode_yaml(
        tenants=[], prefixes=[],
        devices=[_device("leaf-a", None, "leaf"), _device("leaf-b", 102, "leaf")],
    )

    nodes = result["apic"]["fabric_inventory"]["nodes"]
    assert [n["name"] for n in nodes] == ["leaf-b"]
    assert "leaf-a" in capsys.readouterr().err


def test_fabric_inventory_pod_id_defaults_to_one_when_unset():
    """Safe for a single-pod fabric and matches what the generator assumed
    implicitly before inventory existed. A multi-pod fabric must set it."""
    result = build_netascode_yaml(
        tenants=[], prefixes=[], devices=[_device("leaf-a", 101, "leaf", pod_id=None)]
    )
    assert result["apic"]["fabric_inventory"]["nodes"][0]["pod_id"] == 1


def test_fabric_inventory_pod_id_is_carried_through_when_set():
    result = build_netascode_yaml(
        tenants=[], prefixes=[], devices=[_device("leaf-a", 201, "leaf", pod_id=2)]
    )
    assert result["apic"]["fabric_inventory"]["nodes"][0]["pod_id"] == 2


def test_fabric_inventory_is_sorted_by_node_id_for_determinism():
    """The generate_nac CI job runs the generator twice and diffs the output.
    Nautobot does not guarantee Device ordering, so unstable ordering here
    would fail that determinism gate intermittently."""
    result = build_netascode_yaml(
        tenants=[], prefixes=[],
        devices=[
            _device("spine-1", 1001, "spine"),
            _device("leaf-b", 102, "leaf"),
            _device("leaf-a", 101, "leaf"),
        ],
    )
    assert [n["node_id"] for n in result["apic"]["fabric_inventory"]["nodes"]] == [101, 102, 1001]


def test_static_path_referencing_an_unknown_node_is_rejected():
    with pytest.raises(FabricInventoryError) as exc:
        build_netascode_yaml(
            tenants=_tenant_with_static_path(999),
            prefixes=[],
            vlans=[_vlan_with_static_path(999)],
            devices=[_device("leaf-a", 101, "leaf")],
        )

    message = str(exc.value)
    assert "node 999" in message
    assert "Web_EPG" in message          # names the offending intent
    assert "101 (leaf-a, leaf)" in message  # names what inventory does contain


def test_static_path_referencing_a_known_node_is_accepted():
    result = build_netascode_yaml(
        tenants=_tenant_with_static_path(101),
        prefixes=[],
        vlans=[_vlan_with_static_path(101)],
        devices=[_device("leaf-a", 101, "leaf")],
    )
    epg = result["apic"]["tenants"][0]["application_profiles"][0]["endpoint_groups"][0]
    assert epg["static_paths"][0]["node_id"] == 101


def test_l3out_interface_referencing_an_unknown_node_is_rejected():
    tenants = [{
        "name": "ACI:sales", "description": "", "vrfs": [],
        "_custom_field_data": {"aci_l3outs": {"l3outs": [{
            "name": "BGP_L3Out", "vrf": "Presales_VRF",
            "node_profiles": [{
                "name": "L101",
                "nodes": [{"node_id": 101, "pod_id": 1}],
                "interface_profiles": [{
                    "name": "IP1",
                    "interfaces": [{"node_id": 777, "pod_id": 1, "module": 1, "port": 4}],
                }],
            }],
        }]}},
    }]

    with pytest.raises(FabricInventoryError) as exc:
        build_netascode_yaml(tenants=tenants, prefixes=[], devices=[_device("leaf-a", 101, "leaf")])

    assert "node 777" in str(exc.value)
    assert "interface profile 'IP1'" in str(exc.value)


def test_validation_is_skipped_when_no_inventory_exists():
    """Without inventory there is nothing to validate against. Failing here
    would break every deployment that has not yet modeled its switches."""
    result = build_netascode_yaml(
        tenants=_tenant_with_static_path(999), prefixes=[], vlans=[_vlan_with_static_path(999)], devices=[]
    )
    assert "fabric_inventory" not in result["apic"]


def test_validation_can_be_disabled_explicitly():
    """Escape hatch for inspecting known-broken intent -- must not be the
    default, or the silent-failure mode returns."""
    result = build_netascode_yaml(
        tenants=_tenant_with_static_path(999),
        prefixes=[],
        vlans=[_vlan_with_static_path(999)],
        devices=[_device("leaf-a", 101, "leaf")],
        validate_node_references=False,
    )
    assert result["apic"]["fabric_inventory"]["nodes"][0]["node_id"] == 101


def test_fabric_inventory_omits_serial_when_the_device_has_none():
    """Terraform registers APIC fabric membership with
    `for_each = { ... if lookup(n, "serial", "") != "" }`, keyed by serial --
    ACI matches a booting switch to its intended node ID by serial number.
    A device with no serial must therefore be present in inventory (so node
    references still validate) but carry no `serial` key, so Terraform
    skips registering it rather than creating a membership entry keyed by
    an empty string."""
    result = build_netascode_yaml(
        tenants=[], prefixes=[],
        devices=[_device("leaf-a", 101, "leaf", serial=""), _device("leaf-b", 102, "leaf", serial="FDO23041G37")],
    )

    nodes = {n["name"]: n for n in result["apic"]["fabric_inventory"]["nodes"]}
    assert "serial" not in nodes["leaf-a"]
    assert nodes["leaf-b"]["serial"] == "FDO23041G37"
    # Both still validate node references -- registration and validation are
    # independent concerns.
    assert {n["node_id"] for n in nodes.values()} == {101, 102}


def test_l4l7_services_emit_health_groups_and_ip_sla_policies():
    """PBR resilience objects (2026-09-15). Without a health group bound to
    a destination and an IP SLA policy behind it, a redirect policy keeps
    sending traffic to a dead destination -- so these have to survive the
    generator, not just exist in Terraform."""
    tenants = [{
        "name": "ACI:sales", "description": "", "vrfs": [],
        "_custom_field_data": {"aci_l4l7_services": {
            "health_groups": [{"name": "fw-hg"}],
            "ip_sla_policies": [{"name": "fw-icmp", "sla_type": "icmp", "frequency": 5}],
            "redirect_policies": [{
                "name": "web-pbr",
                "ip_sla_policy": "fw-icmp",
                "threshold_enable": True,
                "min_threshold_percent": 20,
                "max_threshold_percent": 80,
                "destinations": [
                    {"ip": "10.0.0.10", "health_group": "fw-hg"},
                    {"ip": "10.0.0.11", "health_group": "fw-hg"},
                ],
            }],
        }},
    }]

    services = build_netascode_yaml(tenants=tenants, prefixes=[])["apic"]["tenants"][0]["services"]

    assert services["health_groups"] == [{"name": "fw-hg"}]
    assert services["ip_sla_policies"][0]["sla_type"] == "icmp"
    policy = services["redirect_policies"][0]
    assert policy["ip_sla_policy"] == "fw-icmp"
    assert [d["ip"] for d in policy["destinations"]] == ["10.0.0.10", "10.0.0.11"]
    assert all(d["health_group"] == "fw-hg" for d in policy["destinations"])


def test_l4l7_services_omit_resilience_keys_when_unset():
    """Same only-emit-when-set rule as every other generator key -- an empty
    health_groups list must not appear at all."""
    tenants = [{
        "name": "ACI:sales", "description": "", "vrfs": [],
        "_custom_field_data": {"aci_l4l7_services": {"devices": [{"name": "fw"}]}},
    }]

    services = build_netascode_yaml(tenants=tenants, prefixes=[])["apic"]["tenants"][0]["services"]

    assert "health_groups" not in services
    assert "ip_sla_policies" not in services


def test_l4l7_concrete_interface_referencing_an_unknown_node_is_rejected():
    """A concrete interface resolves to the same topology/pod-N/paths-M DN as
    a static path, so a typo'd node is just as silent -- APIC accepts it and
    leaves the path attachment unformed."""
    tenants = [{
        "name": "ACI:sales", "description": "", "vrfs": [],
        "_custom_field_data": {"aci_l4l7_services": {"devices": [{
            "name": "fw",
            "concrete_devices": [{"name": "fw1", "interfaces": [
                {"name": "eth1", "node_id": 999, "pod_id": 1, "module": 1, "port": 30}]}],
        }]}},
    }]

    with pytest.raises(FabricInventoryError) as exc:
        build_netascode_yaml(tenants=tenants, prefixes=[], devices=[_device("leaf-a", 101, "leaf")])

    assert "node 999" in str(exc.value)
    assert "concrete interface 'eth1'" in str(exc.value)


def test_l4l7_concrete_interface_on_a_known_node_is_accepted():
    tenants = [{
        "name": "ACI:sales", "description": "", "vrfs": [],
        "_custom_field_data": {"aci_l4l7_services": {"devices": [{
            "name": "fw",
            "concrete_devices": [{"name": "fw1", "interfaces": [
                {"name": "eth1", "node_id": 101, "pod_id": 1, "module": 1, "port": 30}]}],
            "logical_interfaces": [{"name": "consumer", "concrete_interfaces": ["fw1/eth1"]}],
        }]}},
    }]

    services = build_netascode_yaml(
        tenants=tenants, prefixes=[], devices=[_device("leaf-a", 101, "leaf")]
    )["apic"]["tenants"][0]["services"]

    assert services["devices"][0]["concrete_devices"][0]["interfaces"][0]["node_id"] == 101
    assert services["devices"][0]["logical_interfaces"][0]["concrete_interfaces"] == ["fw1/eth1"]


def test_declared_but_unset_custom_field_does_not_crash_the_generator():
    """A DECLARED-but-unset Nautobot Custom Field is returned as an explicit
    None, not as a missing key -- so `.get(key, {})` never applies its
    default and `None.get(...)` raises. This crashed the generator the moment
    aci_ospf_interface_policies was declared in Nautobot (2026-09-15). Every
    JSON custom field the transformer reads must tolerate an explicit None.
    """
    tenants = [{
        "name": "ACI:sales", "description": "", "vrfs": [],
        "_custom_field_data": {
            "aci_ospf_interface_policies": None,
            "aci_contracts": None,
            "aci_l3outs": None,
            "aci_vrf_route_leaks": None,
            "aci_l4l7_services": None,
        },
    }]

    result = build_netascode_yaml(tenants=tenants, prefixes=[])

    tenant = result["apic"]["tenants"][0]
    for key in ("ospf_interface_policies", "contracts", "filters", "l3outs", "vrf_route_leaks", "services"):
        assert key not in tenant, f"{key} should be omitted when its Custom Field is unset"


# ---------------------------------------------------------------------------
# Concrete devices (2026-09-15).
#
# main.tf has read `vnic_name` since the concrete-device work landed, but
# nothing upstream could produce it -- a grep for it across the repo returned
# exactly one hit, in main.tf itself. These tests pin the generator end of
# that path now that create_concrete_device exists to write it.
# ---------------------------------------------------------------------------

def _tenant_with_concrete_device(**device_overrides):
    device = {
        "name": "FW",
        "device_type": "VIRTUAL",
        "vmm_domain": "vCenter_VMM",
        "concrete_devices": [{
            "name": "ASAv_cdev",
            "vm_name": "ASAv-1",
            "vmm_controller_dn": "uni/vmmp-VMware/dom-vCenter_VMM/ctrlr-vCenter",
            "interfaces": [
                {"name": "cif1", "vnic_name": "Network adapter 2"},
                {"name": "cif2", "vnic_name": "Network adapter 3"},
            ],
        }],
        "logical_interfaces": [
            {"name": "db_int", "concrete_interfaces": ["ASAv_cdev/cif1"]},
            {"name": "backup_int", "concrete_interfaces": ["ASAv_cdev/cif2"]},
        ],
    }
    device.update(device_overrides)
    return [{
        "name": "ACI:sales", "description": "", "vrfs": [],
        "_custom_field_data": {"aci_l4l7_services": {"devices": [device]}},
    }]


def test_virtual_concrete_device_survives_the_generator_intact():
    result = build_netascode_yaml(tenants=_tenant_with_concrete_device(), prefixes=[])

    device = result["apic"]["tenants"][0]["services"]["devices"][0]
    cdev = device["concrete_devices"][0]
    assert cdev["vm_name"] == "ASAv-1"
    assert cdev["vmm_controller_dn"] == "uni/vmmp-VMware/dom-vCenter_VMM/ctrlr-vCenter"
    assert [i["vnic_name"] for i in cdev["interfaces"]] == ["Network adapter 2", "Network adapter 3"]
    assert device["logical_interfaces"][0]["concrete_interfaces"] == ["ASAv_cdev/cif1"]


def test_concrete_devices_key_absent_when_none_are_declared():
    """The negative half. A device with no concrete devices must not emit an
    empty `concrete_devices` key -- main.tf's lookup would then iterate an
    empty list rather than skipping, and the absence is the signal."""
    tenants = [{
        "name": "ACI:sales", "description": "", "vrfs": [],
        "_custom_field_data": {"aci_l4l7_services": {"devices": [
            {"name": "FW", "device_type": "VIRTUAL", "logical_interfaces": [{"name": "db_int"}]}
        ]}},
    }]

    result = build_netascode_yaml(tenants=tenants, prefixes=[])

    device = result["apic"]["tenants"][0]["services"]["devices"][0]
    assert "concrete_devices" not in device
    assert "concrete_interfaces" not in device["logical_interfaces"][0]


def test_physical_concrete_device_node_is_validated_against_the_fabric_roster():
    """A concrete interface path names a leaf. That reference goes through the
    same fatal roster validation as every other pathep- DN, so a typo fails
    the generator instead of silently producing an unformed relation."""
    tenants = _tenant_with_concrete_device(
        device_type="PHYSICAL",
        concrete_devices=[{
            "name": "fw1",
            "interfaces": [{"name": "eth1", "node_id": 999, "pod_id": 1, "module": 1, "port": 30}],
        }],
        logical_interfaces=[{"name": "consumer", "concrete_interfaces": ["fw1/eth1"]}],
    )
    with pytest.raises(FabricInventoryError, match="999"):
        build_netascode_yaml(tenants=tenants, prefixes=[],
                             devices=[_device("leaf-a", 101, "leaf")])


# ---------------------------------------------------------------------------
# L3Out Logical Interface Profile sub-policies (2026-09-16).
#
# The reference validation here exists because the Terraform provider only
# resolves these relations at APPLY time -- a plan renders whatever string it
# is handed and reports success. Measured: all seven relations failed at once
# with "Relation target dn <name> not found" after a clean plan.
# ---------------------------------------------------------------------------

_POLICY_CF = {
    "nd_interface_policies": [{"name": "ND_Pol", "hop_limit": 64}],
    "dpp_policies": [{"name": "In_100M", "rate": 100, "rate_unit": "mega"},
                     {"name": "Out_50M", "rate": 50, "rate_unit": "mega"}],
    "pim_interface_policies": [{"name": "PIM_Pol"}, {"name": "PIM6_Pol"}],
    "igmp_interface_policies": [{"name": "IGMP_Pol", "version": "v3"}],
    "custom_qos_policies": [{"name": "CQos"}],
}


def _tenant_with_policies(profile_overrides=None, policies=_POLICY_CF):
    profile = {"name": "IP1"}
    if profile_overrides:
        profile.update(profile_overrides)
    return [{
        "name": "ACI:sales", "description": "", "vrfs": [],
        "_custom_field_data": {
            "aci_interface_policies": policies,
            "aci_l3outs": {"l3outs": [{
                "name": "Edge", "vrf": "v",
                "node_profiles": [{"name": "NP1", "interface_profiles": [profile]}],
            }]},
        },
    }]


def test_interface_policies_emitted_when_set():
    result = build_netascode_yaml(tenants=_tenant_with_policies(), prefixes=[])

    tenant = result["apic"]["tenants"][0]
    assert [p["name"] for p in tenant["nd_interface_policies"]] == ["ND_Pol"]
    assert [p["name"] for p in tenant["dpp_policies"]] == ["In_100M", "Out_50M"]
    assert [p["name"] for p in tenant["pim_interface_policies"]] == ["PIM_Pol", "PIM6_Pol"]
    assert tenant["igmp_interface_policies"][0]["version"] == "v3"
    assert tenant["custom_qos_policies"][0]["name"] == "CQos"


def test_interface_policy_keys_absent_when_unset():
    """The negative half. An empty key would make Terraform iterate an empty
    map instead of skipping the resource entirely."""
    tenants = [{"name": "ACI:sales", "description": "", "vrfs": [],
                "_custom_field_data": {"aci_interface_policies": None}}]

    result = build_netascode_yaml(tenants=tenants, prefixes=[])

    tenant = result["apic"]["tenants"][0]
    for key in ("nd_interface_policies", "dpp_policies", "pim_interface_policies",
                "igmp_interface_policies", "custom_qos_policies"):
        assert key not in tenant


def test_all_seven_policy_references_resolve():
    result = build_netascode_yaml(tenants=_tenant_with_policies({
        "qos_priority": "level3",
        "nd_interface_policy": "ND_Pol",
        "ingress_dpp_policy": "In_100M",
        "egress_dpp_policy": "Out_50M",
        "pim_interface_policy": "PIM_Pol",
        "pim_v6_interface_policy": "PIM6_Pol",
        "igmp_interface_policy": "IGMP_Pol",
        "custom_qos_policy": "CQos",
    }), prefixes=[])

    profile = result["apic"]["tenants"][0]["l3outs"][0]["node_profiles"][0]["interface_profiles"][0]
    assert profile["qos_priority"] == "level3"
    assert profile["nd_interface_policy"] == "ND_Pol"


@pytest.mark.parametrize(
    "ref_key,kind",
    [("nd_interface_policy", "nd_interface_policies"),
     ("ingress_dpp_policy", "dpp_policies"),
     ("egress_dpp_policy", "dpp_policies"),
     ("pim_interface_policy", "pim_interface_policies"),
     ("pim_v6_interface_policy", "pim_interface_policies"),
     ("igmp_interface_policy", "igmp_interface_policies"),
     ("custom_qos_policy", "custom_qos_policies")],
)
def test_a_dangling_policy_reference_is_fatal(ref_key, kind):
    with pytest.raises(PolicyReferenceError) as exc:
        build_netascode_yaml(tenants=_tenant_with_policies({ref_key: "Nope"}), prefixes=[])

    message = str(exc.value)
    assert "Nope" in message and ref_key in message and kind in message
    assert "ACI:sales" in message or "sales" in message


def test_the_error_names_what_is_actually_declared():
    """A dangling reference is usually a typo, so the message lists the real
    names rather than only saying the reference is wrong."""
    with pytest.raises(PolicyReferenceError, match="In_100M, Out_50M"):
        build_netascode_yaml(
            tenants=_tenant_with_policies({"ingress_dpp_policy": "In_100Mb"}), prefixes=[]
        )


def test_the_error_explains_that_default_is_not_valid():
    """`default` is the single most likely wrong guess, so the message says so
    explicitly rather than just reporting it as missing."""
    with pytest.raises(PolicyReferenceError, match="'default' is NOT valid"):
        build_netascode_yaml(
            tenants=_tenant_with_policies({"nd_interface_policy": "default"}), prefixes=[]
        )


def test_a_literal_dn_reference_is_allowed_through():
    """The documented escape hatch: a full uni/... DN points at a policy this
    platform does not manage, so there is nothing local to validate it
    against and main.tf passes it straight to APIC."""
    result = build_netascode_yaml(tenants=_tenant_with_policies({
        "nd_interface_policy": "uni/tn-common/ndifpol-default"
    }), prefixes=[])

    profile = result["apic"]["tenants"][0]["l3outs"][0]["node_profiles"][0]["interface_profiles"][0]
    assert profile["nd_interface_policy"] == "uni/tn-common/ndifpol-default"


def test_a_profile_with_no_policy_references_is_fine():
    build_netascode_yaml(tenants=_tenant_with_policies(), prefixes=[])


def test_policy_references_are_scoped_per_tenant():
    """A policy declared in one tenant must not satisfy a reference from
    another -- the DN main.tf builds is tenant-scoped."""
    tenants = _tenant_with_policies({"nd_interface_policy": "ND_Pol"})
    tenants.append({
        "name": "ACI:other", "description": "", "vrfs": [],
        "_custom_field_data": {
            "aci_interface_policies": None,
            "aci_l3outs": {"l3outs": [{
                "name": "OtherEdge", "vrf": "v",
                "node_profiles": [{"name": "NP", "interface_profiles": [
                    {"name": "IP", "nd_interface_policy": "ND_Pol"}
                ]}],
            }]},
        },
    })

    with pytest.raises(PolicyReferenceError, match="other"):
        build_netascode_yaml(tenants=tenants, prefixes=[])


# ---------------------------------------------------------------------------
# Route control + BD-to-L3Out (2026-09-16).
#
# A route-map context pointing at a match rule that does not exist matches
# nothing, and an ACI route map ends in an implicit deny -- so the result is
# advertising NO routes, with no error and no fault. Worth failing generation
# over.
# ---------------------------------------------------------------------------

def _rc_tenant(contexts=None, match_rules=("match-permit-prefix-out",), epg_bindings=None,
               bd_l3outs=None):
    tenant = {
        "name": "ACI:sales", "description": "", "vrfs": [],
        "_custom_field_data": {
            "aci_route_control": {
                "match_rules": [{"name": n, "prefixes": [{"ip": "172.16.200.200/32"}]}
                                for n in match_rules]
            },
            "aci_l3outs": {"l3outs": [{
                "name": "OSPF_L3Out", "vrf": "v",
                "route_control_profiles": [{
                    "name": "Uni-Route-Profile-OUT", "type": "global",
                    "contexts": contexts if contexts is not None else [
                        {"name": "permit-explicit", "order": 0, "action": "permit",
                         "match_rule": "match-permit-prefix-out"}],
                }],
                "external_epgs": [{"name": "Cat_ExtNet",
                                   "route_control_profiles": epg_bindings or []}],
            }]},
        },
    }
    return [tenant]


def test_match_rules_emitted_when_set():
    result = build_netascode_yaml(tenants=_rc_tenant(), prefixes=[])

    tenant = result["apic"]["tenants"][0]
    assert [r["name"] for r in tenant["match_rules"]] == ["match-permit-prefix-out"]
    profile = tenant["l3outs"][0]["route_control_profiles"][0]
    assert profile["type"] == "global"


def test_match_rules_key_absent_when_unset():
    """The negative half."""
    tenants = [{"name": "ACI:sales", "description": "", "vrfs": [],
                "_custom_field_data": {"aci_route_control": None}}]

    result = build_netascode_yaml(tenants=tenants, prefixes=[])

    assert "match_rules" not in result["apic"]["tenants"][0]


def test_a_context_naming_a_missing_match_rule_is_fatal():
    with pytest.raises(PolicyReferenceError) as exc:
        build_netascode_yaml(
            tenants=_rc_tenant(contexts=[{"name": "c", "order": 0, "action": "permit",
                                          "match_rule": "typo-rule"}]),
            prefixes=[],
        )

    message = str(exc.value)
    assert "typo-rule" in message
    assert "implicit deny" in message, "the message must explain WHY this is fatal"


def test_a_context_with_no_match_rule_is_allowed():
    """Matches everything -- a legitimate final catch-all deny."""
    build_netascode_yaml(
        tenants=_rc_tenant(contexts=[{"name": "catch-all", "order": 9, "action": "deny"}]),
        prefixes=[],
    )


def test_an_epg_binding_a_missing_route_map_is_fatal():
    with pytest.raises(PolicyReferenceError, match="Nope"):
        build_netascode_yaml(
            tenants=_rc_tenant(epg_bindings=[{"name": "Nope", "direction": "export"}]),
            prefixes=[],
        )


def test_an_epg_binding_a_declared_route_map_is_allowed():
    build_netascode_yaml(
        tenants=_rc_tenant(epg_bindings=[{"name": "Uni-Route-Profile-OUT", "direction": "export"}]),
        prefixes=[],
    )


def test_bd_public_scope_and_l3out_association_travel_together():
    """`public` was hardcoded False until 2026-09-16, so no BD subnet this
    platform created could ever be advertised out of an L3Out. Both halves are
    asserted together because neither does anything alone."""
    tenants = [{"name": "ACI:sales", "description": "", "vrfs": [],
                "_custom_field_data": {"aci_l3outs": {"l3outs": [{"name": "OSPF_L3Out", "vrf": "v"}]}}}]
    prefixes = [{"prefix": "10.0.3.0/24",
                 "description": "ACI Bridge Domain: Transit_BD:sales",
                 "tenant": {"name": "ACI:sales"},
                 "vrfs": [{"name": "Presales_VRF"}],
                 "_custom_field_data": {"aci_gateway_ip": "10.0.3.254/24",
                                        "aci_bd_subnet_scope": "public",
                                        "aci_bd_l3outs": ["OSPF_L3Out"]}}]

    result = build_netascode_yaml(tenants=tenants, prefixes=prefixes)

    bd = result["apic"]["tenants"][0]["bridge_domains"][0]
    assert bd["subnets"][0]["public"] is True
    assert bd["subnets"][0]["private"] is False
    assert bd["l3outs"] == ["OSPF_L3Out"]


def test_bd_defaults_to_private_when_no_scope_asked_for():
    """Every BD that existed before this change must keep its old shape."""
    tenants = [{"name": "ACI:sales", "description": "", "vrfs": [], "_custom_field_data": {}}]
    prefixes = [{"prefix": "10.0.2.0/24",
                 "description": "ACI Bridge Domain: DB_BD:sales",
                 "tenant": {"name": "ACI:sales"},
                 "vrfs": [{"name": "Presales_VRF"}],
                 "_custom_field_data": {"aci_gateway_ip": "10.0.2.254/24"}}]

    result = build_netascode_yaml(tenants=tenants, prefixes=prefixes)

    subnet = result["apic"]["tenants"][0]["bridge_domains"][0]["subnets"][0]
    assert subnet["public"] is False and subnet["private"] is True


def test_bd_associated_with_an_undeclared_l3out_is_fatal():
    tenants = [{"name": "ACI:sales", "description": "", "vrfs": [], "_custom_field_data": {}}]
    prefixes = [{"prefix": "10.0.3.0/24",
                 "description": "ACI Bridge Domain: Transit_BD:sales",
                 "tenant": {"name": "ACI:sales"},
                 "vrfs": [{"name": "Presales_VRF"}],
                 "_custom_field_data": {"aci_gateway_ip": "10.0.3.254/24",
                                        "aci_bd_l3outs": ["Nope"]}}]

    with pytest.raises(PolicyReferenceError, match="Nope"):
        build_netascode_yaml(tenants=tenants, prefixes=prefixes)


# ---------------------------------------------------------------------------
# Multi-subnet bridge domains (2026-09-16).
#
# Nautobot models a BD as a Prefix, so two prefixes naming the same BD are two
# SUBNETS of one bridge domain. Appending them blindly produced duplicate BD
# names, which Terraform rejects with "Duplicate object key".
# ---------------------------------------------------------------------------

def _bd_prefix(net, gw, **cf):
    return {"prefix": net, "description": "ACI Bridge Domain: DB_BD:sales",
            "tenant": {"name": "ACI:sales"}, "vrfs": [{"name": "Presales_VRF"}],
            "_custom_field_data": {"aci_gateway_ip": gw, **cf}}


def test_two_prefixes_naming_one_bd_become_one_bd_with_two_subnets():
    tenants = [{"name": "ACI:sales", "description": "", "vrfs": [],
                "_custom_field_data": {"aci_l3outs": {"l3outs": [{"name": "OSPF_L3Out", "vrf": "v"}]}}}]
    prefixes = [_bd_prefix("10.0.2.0/24", "10.0.2.254/24"),
                _bd_prefix("10.0.3.0/24", "10.0.3.254/24",
                           aci_bd_subnet_scope="public", aci_bd_l3outs=["OSPF_L3Out"])]

    bds = build_netascode_yaml(tenants=tenants, prefixes=prefixes)["apic"]["tenants"][0]["bridge_domains"]

    assert len(bds) == 1, "two prefixes for one BD must not produce two bridge domains"
    assert [s["ip"] for s in bds[0]["subnets"]] == ["10.0.2.254/24", "10.0.3.254/24"]
    assert bds[0]["l3outs"] == ["OSPF_L3Out"]


def test_merged_bd_keeps_per_subnet_scope():
    """The two subnets of one BD may differ -- one private, one advertised."""
    tenants = [{"name": "ACI:sales", "description": "", "vrfs": [],
                "_custom_field_data": {"aci_l3outs": {"l3outs": [{"name": "OSPF_L3Out", "vrf": "v"}]}}}]
    prefixes = [_bd_prefix("10.0.2.0/24", "10.0.2.254/24"),
                _bd_prefix("10.0.3.0/24", "10.0.3.254/24",
                           aci_bd_subnet_scope="public", aci_bd_l3outs=["OSPF_L3Out"])]

    subnets = build_netascode_yaml(tenants=tenants, prefixes=prefixes)["apic"]["tenants"][0]["bridge_domains"][0]["subnets"]

    assert subnets[0]["private"] is True and subnets[0]["public"] is False
    assert subnets[1]["public"] is True and subnets[1]["private"] is False


def test_bd_level_attributes_do_not_depend_on_prefix_order():
    """BD-level attributes belong to the bridge domain, not a subnet. The
    first prefix that sets one wins; a later one must not silently overwrite
    it, or output would depend on Nautobot's row order."""
    tenants = [{"name": "ACI:sales", "description": "", "vrfs": [], "_custom_field_data": {}}]
    prefixes = [_bd_prefix("10.0.2.0/24", "10.0.2.254/24", aci_bd_mac="00:11:22:33:44:55"),
                _bd_prefix("10.0.3.0/24", "10.0.3.254/24", aci_bd_mac="00:99:99:99:99:99")]

    bd = build_netascode_yaml(tenants=tenants, prefixes=prefixes)["apic"]["tenants"][0]["bridge_domains"][0]

    assert bd["mac"] == "00:11:22:33:44:55"


def test_distinct_bd_names_still_produce_distinct_bridge_domains():
    """The merge must key on BD name, not collapse everything."""
    tenants = [{"name": "ACI:sales", "description": "", "vrfs": [], "_custom_field_data": {}}]
    prefixes = [
        {"prefix": "10.0.2.0/24", "description": "ACI Bridge Domain: DB_BD:sales",
         "tenant": {"name": "ACI:sales"}, "vrfs": [], "_custom_field_data": {"aci_gateway_ip": "10.0.2.254/24"}},
        {"prefix": "10.0.9.0/24", "description": "ACI Bridge Domain: Backup_BD:sales",
         "tenant": {"name": "ACI:sales"}, "vrfs": [], "_custom_field_data": {"aci_gateway_ip": "10.0.9.254/24"}},
    ]

    bds = build_netascode_yaml(tenants=tenants, prefixes=prefixes)["apic"]["tenants"][0]["bridge_domains"]

    assert sorted(b["name"] for b in bds) == ["Backup_BD", "DB_BD"]


def test_l3_domains_emitted_from_the_location_field():
    locations = [{"name": "ACI-Lab", "_custom_field_data": {"aci_fabric_policies": {
        "l3_domains": [{"name": "ExtL3Dom", "vlan_pool": "ExtL3_Pool"}]}}}]

    result = build_netascode_yaml(tenants=[], prefixes=[], locations=locations)

    assert result["apic"]["access_policies"]["l3_domains"][0]["vlan_pool"] == "ExtL3_Pool"


def test_l3_domains_key_absent_when_unset():
    locations = [{"name": "ACI-Lab", "_custom_field_data": {"aci_fabric_policies": {}}}]

    result = build_netascode_yaml(tenants=[], prefixes=[], locations=locations)

    assert "l3_domains" not in (result["apic"].get("access_policies") or {})



# ---------------------------------------------------------------------------
# Port-channel / vPC / node management (2026-10-12)
# ---------------------------------------------------------------------------

_ACCESS = {
    "aeps": [{"name": "AEP1"}],
    "lacp_policies": [{"name": "LACP_Active", "mode": "active"}],
    "vpc_domains": [{"name": "vpc-101-102", "domain_id": 10, "node1": 101, "node2": 102}],
    "pc_vpc_policy_groups": [
        {"name": "Srv_vPC", "bundle_type": "vpc", "aep": "AEP1", "lacp_policy": "LACP_Active"},
        {"name": "Srv_PC", "bundle_type": "port_channel", "aep": "AEP1"},
    ],
    "access_port_profiles": [{"name": "Leaf101", "selectors": [{"name": "srv", "policy_group": "Srv_vPC"}]}],
}
_LEAVES = [_device("leaf101", 101), _device("leaf102", 102)]


def _epg_with_paths(paths: list[dict]) -> dict:
    return _vlan("Web_EPG", "ACI:sales", custom_fields={
        "aci_application_profile": "app", "aci_epg_bridge_domain": "bd", "aci_static_paths": paths,
    })


def _build(access=None, paths=None, devices=None, extra=None):
    fabric = dict(access if access is not None else _ACCESS)
    fabric.update(extra or {})
    return build_netascode_yaml(
        [_tenant("ACI:sales")], prefixes=[],
        vlans=[_epg_with_paths(paths)] if paths is not None else [],
        locations=[_location("Lab", fabric)],
        devices=devices if devices is not None else _LEAVES,
    )


def test_pc_vpc_objects_are_emitted_into_access_policies():
    access = _build()["apic"]["access_policies"]
    assert access["lacp_policies"] == [{"name": "LACP_Active", "mode": "active"}]
    assert access["vpc_domains"][0]["node1"] == 101
    assert [g["name"] for g in access["pc_vpc_policy_groups"]] == ["Srv_vPC", "Srv_PC"]


def test_pc_vpc_keys_are_absent_when_unset():
    """The negative case: no new key appears for a fabric that has none."""
    access = build_netascode_yaml([], prefixes=[], locations=[_location("Lab", {"aeps": [{"name": "A"}]})])
    access = access["apic"]["access_policies"]
    for key in ("lacp_policies", "vpc_domains", "pc_vpc_policy_groups"):
        assert key not in access
    assert "node_management" not in build_netascode_yaml([], prefixes=[], devices=_LEAVES)["apic"]


def test_vpc_and_pc_static_paths_pass_through_with_their_shape():
    paths = [
        {"path_type": "vpc", "node_id": 101, "node_id2": 102, "policy_group": "Srv_vPC", "encap": "vlan-10", "pod_id": 1},
        {"path_type": "port_channel", "node_id": 101, "policy_group": "Srv_PC", "encap": "vlan-10", "pod_id": 1},
    ]
    epg = _build(paths=paths)["apic"]["tenants"][0]["application_profiles"][0]["endpoint_groups"][0]
    assert epg["static_paths"] == paths


@pytest.mark.parametrize("paths,access_patch,message", [
    ([{"path_type": "vpc", "node_id": 101, "node_id2": 102, "policy_group": "Nope", "encap": "vlan-10"}],
     None, "undeclared PC/vPC policy group 'Nope'"),
    ([{"path_type": "port_channel", "node_id": 101, "policy_group": "Srv_vPC", "encap": "vlan-10"}],
     None, "binds 'Srv_vPC' as port_channel, but it is a vpc group"),
    ([], {"vpc_domains": []}, None),
])
def test_bundle_path_references_must_resolve(paths, access_patch, message):
    if message is None:
        _build(paths=paths, extra=access_patch)  # valid: nothing raised
        return
    with pytest.raises(PolicyReferenceError, match=message):
        _build(paths=paths, extra=access_patch)


def test_a_vpc_path_needs_a_vpc_domain_for_its_pair():
    path = {"path_type": "vpc", "node_id": 101, "node_id2": 102, "policy_group": "Srv_vPC", "encap": "vlan-10"}
    _build(paths=[path])  # the pair is covered by vpc-101-102
    with pytest.raises(PolicyReferenceError, match=r"nodes \[101, 102\], which no vPC domain pairs"):
        _build(paths=[path], extra={"vpc_domains": []})


@pytest.mark.parametrize("patch,message", [
    ({"pc_vpc_policy_groups": [{"name": "G", "bundle_type": "vpc", "aep": "Missing"}]}, "undeclared AEP 'Missing'"),
    ({"pc_vpc_policy_groups": [{"name": "G", "bundle_type": "vpc", "lacp_policy": "Missing"}]}, "undeclared LACP policy"),
    ({"leaf_interface_policy_groups": [{"name": "Srv_vPC"}]}, "both an access-port and a PC/vPC policy group"),
    ({"access_port_profiles": [{"name": "P", "selectors": [{"name": "s", "policy_group": "Ghost"}]}]},
     "applies undeclared policy group 'Ghost'"),
    ({"vpc_domains": [{"name": "a", "domain_id": 1, "node1": 101, "node2": 102},
                      {"name": "b", "domain_id": 2, "node1": 102, "node2": 103}]}, "leaf 102 is in two vPC domains"),
    ({"vpc_domains": [{"name": "a", "domain_id": 1, "node1": 101, "node2": 102},
                      {"name": "b", "domain_id": 1, "node1": 103, "node2": 104}]}, "vPC domain ID 1 is used by both"),
])
def test_access_policy_references_must_resolve(patch, message):
    devices = _LEAVES + [_device("leaf103", 103), _device("leaf104", 104)]
    with pytest.raises(PolicyReferenceError, match=message):
        _build(extra=patch, devices=devices)


# vPC domain policy (2026-11-30): a domain is always on 'default' unless it names another.

def test_a_named_vpc_domain_policy_and_its_selection_are_emitted():
    access = _build(extra={
        "vpc_domain_policies": [{"name": "vPC_Dead_300", "peer_dead_interval": 300}],
        "vpc_domains": [{"name": "vpc-101-102", "domain_id": 10, "node1": 101, "node2": 102,
                         "vpc_domain_policy": "vPC_Dead_300"}],
    })["apic"]["access_policies"]
    assert access["vpc_domain_policies"] == [{"name": "vPC_Dead_300", "peer_dead_interval": 300}]
    assert access["vpc_domains"][0]["vpc_domain_policy"] == "vPC_Dead_300"


def test_vpc_domain_policy_keys_are_absent_when_unset():
    """The negative case: a domain on 'default' carries no key (Terraform sets 'default'), and no
    policy list appears for a fabric that declares none."""
    access = _build()["apic"]["access_policies"]
    assert "vpc_domain_policies" not in access
    assert "vpc_domain_policy" not in access["vpc_domains"][0]


def test_naming_default_explicitly_needs_no_declaration():
    _build(extra={"vpc_domains": [{"name": "vpc-101-102", "domain_id": 10, "node1": 101, "node2": 102,
                                   "vpc_domain_policy": "default"}]})  # nothing raised


@pytest.mark.parametrize("patch,message", [
    ({"vpc_domains": [{"name": "vpc-101-102", "domain_id": 10, "node1": 101, "node2": 102,
                       "vpc_domain_policy": "Ghost"}]}, "undeclared vPC domain policy 'Ghost'"),
    ({"vpc_domain_policies": [{"name": "default", "peer_dead_interval": 300}]}, "APIC's built-in one"),
])
def test_vpc_domain_policy_references_must_resolve(patch, message):
    with pytest.raises(PolicyReferenceError, match=message):
        _build(extra=patch)


def test_vpc_domain_members_are_checked_against_inventory():
    with pytest.raises(FabricInventoryError, match="vPC domain 'vpc-101-102'"):
        _build(devices=[_device("leaf101", 101)])


def test_a_vpc_paths_second_node_is_checked_against_inventory():
    path = {"path_type": "vpc", "node_id": 101, "node_id2": 102, "policy_group": "Srv_vPC", "encap": "vlan-10"}
    with pytest.raises(FabricInventoryError, match="node 102 referenced by tenant 'sales' EPG 'Web_EPG' static path"):
        _build(paths=[path], devices=[_device("leaf101", 101)])


# Pods (2026-12-11): a path names its pod in the DN, and the APIC accepts a wrong one silently.

_POD2 = [_device("leaf201", 201, pod_id=2), _device("leaf202", 202, pod_id=2)]
_POD2_DOMAIN = {"vpc_domains": [{"name": "vpc-101-102", "domain_id": 10, "node1": 101, "node2": 102},
                                {"name": "vpc-201-202", "domain_id": 20, "node1": 201, "node2": 202}]}


def test_a_path_on_a_pod_2_leaf_that_names_its_pod_is_accepted():
    path = {"path_type": "vpc", "pod_id": 2, "node_id": 201, "node_id2": 202, "policy_group": "Srv_vPC", "encap": "vlan-10"}
    _build(paths=[path], devices=_LEAVES + _POD2, extra=_POD2_DOMAIN)  # nothing raised


def test_a_path_on_a_pod_2_leaf_left_at_pod_1_is_rejected():
    """The silent case: pod_id defaults to 1, so topology/pod-1/protpaths-201-202 would be stored unformed."""
    path = {"path_type": "vpc", "node_id": 201, "node_id2": 202, "policy_group": "Srv_vPC", "encap": "vlan-10"}
    with pytest.raises(FabricInventoryError, match=r"EPG 'Web_EPG' static path names pod 1, but node 201 \(leaf201\) is in pod 2"):
        _build(paths=[path], devices=_LEAVES + _POD2, extra=_POD2_DOMAIN)


def test_a_vpc_path_whose_leaves_are_in_two_pods_is_rejected():
    path = {"path_type": "vpc", "node_id": 101, "node_id2": 201, "policy_group": "Srv_vPC", "encap": "vlan-10"}
    domains = {"vpc_domains": [{"name": "x", "domain_id": 10, "node1": 101, "node2": 201}]}
    with pytest.raises(FabricInventoryError, match="a vPC can't span pods"):
        _build(paths=[path], devices=_LEAVES + _POD2, extra=domains)


def test_a_vpc_domain_across_pods_is_rejected():
    domains = {"vpc_domains": [{"name": "x", "domain_id": 10, "node1": 101, "node2": 201}]}
    with pytest.raises(FabricInventoryError, match=r"vPC domain 'x' pairs node 101 \(pod 1\) with node 201 \(pod 2\)"):
        _build(devices=_LEAVES + _POD2, extra=domains)


def test_a_concrete_interface_on_the_wrong_pod_is_rejected():
    tenant = _tenant("ACI:sales")
    tenant["_custom_field_data"] = {"aci_l4l7_services": {"devices": [{
        "name": "FW", "device_type": "PHYSICAL", "concrete_devices": [{"name": "FW-DC2", "interfaces": [
            {"name": "data", "path_type": "vpc", "pod_id": 1, "node_id": 201, "node_id2": 202, "policy_group": "Srv_vPC"}]}]}]}}
    with pytest.raises(FabricInventoryError, match="concrete interface 'data' names pod 1, but node 201"):
        build_netascode_yaml([tenant], prefixes=[], locations=[_location("Lab", {**_ACCESS, **_POD2_DOMAIN})],
                             devices=_LEAVES + _POD2)


def test_an_l3out_node_on_the_wrong_pod_is_rejected():
    tenants = [{
        "name": "ACI:sales", "description": "", "vrfs": [],
        "_custom_field_data": {"aci_l3outs": {"l3outs": [{
            "name": "out", "vrf": "v",
            "node_profiles": [{"name": "np", "nodes": [{"node_id": 201, "pod_id": 1}], "interface_profiles": []}],
        }]}},
    }]
    with pytest.raises(FabricInventoryError, match="node profile 'np' names pod 1, but node 201"):
        build_netascode_yaml(tenants, prefixes=[], devices=_LEAVES + _POD2)


def _leaf_with_mgmt(name, node_id, ips):
    device = _device(name, node_id, pod_id=1)
    device["interfaces"] = [{"name": "mgmt0", "enabled": True, "description": "", "ip_addresses": ips}]
    return device


def test_management_addresses_come_from_ip_addresses_on_fabric_switches():
    devices = [_leaf_with_mgmt("leaf101", 101, [
        {"address": "10.48.0.101/24", "_custom_field_data": {"aci_mgmt_type": "out_of_band", "aci_mgmt_gateway": "10.48.0.1"}},
        {"address": "192.0.2.9/24", "_custom_field_data": {}},  # ordinary IPAM: ignored
    ])]
    mgmt = build_netascode_yaml([], prefixes=[], devices=devices)["apic"]["node_management"]
    assert mgmt == {"static_addresses": [
        {"node_id": 101, "pod_id": 1, "type": "out_of_band", "address": "10.48.0.101/24", "gateway": "10.48.0.1"},
    ]}


def test_an_in_band_address_needs_a_declared_epg():
    devices = [_leaf_with_mgmt("leaf101", 101, [{"address": "10.49.0.101/24", "_custom_field_data": {
        "aci_mgmt_type": "in_band", "aci_mgmt_gateway": "10.49.0.1", "aci_mgmt_epg": "inb-epg"}}])]
    with pytest.raises(PolicyReferenceError, match="undeclared in-band EPG 'inb-epg'"):
        build_netascode_yaml([], prefixes=[], devices=devices)
    data = build_netascode_yaml([], prefixes=[], devices=devices,
                                locations=[_location("Lab", {"inband_mgmt_epgs": [{"name": "inb-epg", "encap_vlan": 99}]})])
    assert data["apic"]["node_management"]["inband_epgs"] == [{"name": "inb-epg", "encap_vlan": 99}]
    assert data["apic"]["node_management"]["static_addresses"][0]["epg"] == "inb-epg"


def test_snmp_community_references_pass_through_without_any_string():
    """2026-10-13: Nautobot holds only the reference; the community string is
    a credential supplied to Terraform at apply time. The generator must emit
    exactly the reference -- nothing it could have invented in its place."""
    fabric = {"snmp": {"admin_state": "enabled", "communities": [{"ref": "ro-monitoring"}]}}
    out = build_netascode_yaml([], prefixes=[], locations=[_location("Lab", fabric)])
    assert out["apic"]["fabric_policies"]["snmp"]["communities"] == [{"ref": "ro-monitoring"}]


def test_no_fabric_singletons_are_emitted_when_unset():
    out = build_netascode_yaml([], prefixes=[], locations=[_location("Lab", {"vlan_pools": [{"name": "p"}]})])
    for key in ("ntp", "dns", "snmp", "coop", "isis", "fault_lifecycle", "syslog_system_msg", "syslog_rate_limit"):
        assert key not in out["apic"]["fabric_policies"]


# --- BGP route reflector policy / pod profile (2026-10-14) -------------------

_RR = {"asn": 65099, "nodes": [{"node_id": 1001, "pod_id": 1}]}


def test_bgp_route_reflector_and_pod_profile_are_emitted():
    fabric = {"bgp_route_reflector": _RR, "pod_policy_groups": [{"name": "pg1"}], "pod_profile": {"policy_group": "pg1"}}
    out = build_netascode_yaml([], prefixes=[], locations=[_location("Lab", fabric)],
                               devices=[_device("spine1001", 1001, role="spine")])
    assert out["apic"]["fabric_policies"]["bgp_route_reflector"] == _RR
    assert out["apic"]["fabric_policies"]["pod_profile"] == {"policy_group": "pg1"}


def test_bgp_route_reflector_and_pod_profile_absent_when_unset():
    out = build_netascode_yaml([], prefixes=[], locations=[_location("Lab", {"pod_policy_groups": [{"name": "pg1"}]})])
    assert "bgp_route_reflector" not in out["apic"]["fabric_policies"]
    assert "pod_profile" not in out["apic"]["fabric_policies"]


def test_a_route_reflector_node_must_be_in_inventory():
    with pytest.raises(FabricInventoryError, match="node 1001 referenced by BGP route reflector policy"):
        build_netascode_yaml([], prefixes=[], locations=[_location("Lab", {"bgp_route_reflector": _RR})],
                             devices=[_device("leaf101", 101)])


def test_a_route_reflector_node_must_be_a_spine():
    """APIC accepts a leaf as route reflector with HTTP 200 and then raises
    F1893 ("Only spine nodes can be BGP Route-Reflectors") -- verified live
    2026-10-14. Caught here, by name, instead."""
    rr = {"asn": 65099, "nodes": [{"node_id": 101, "pod_id": 1}]}
    with pytest.raises(FabricInventoryError, match="node 101 .*leaf101.* is a leaf"):
        build_netascode_yaml([], prefixes=[], locations=[_location("Lab", {"bgp_route_reflector": rr})],
                             devices=[_device("leaf101", 101)])


def test_route_reflector_nodes_need_a_fabric_as():
    with pytest.raises(PolicyReferenceError, match="route reflector nodes but no fabric AS"):
        build_netascode_yaml([], prefixes=[], locations=[_location("Lab", {"bgp_route_reflector": {"nodes": _RR["nodes"]}})])


def test_the_pod_profile_must_name_a_declared_pod_policy_group():
    with pytest.raises(PolicyReferenceError, match="undeclared Pod Policy Group 'ghost'"):
        build_netascode_yaml([], prefixes=[], locations=[_location("Lab", {"pod_profile": {"policy_group": "ghost"}})])


# --- ESG / vzAny (2026-10-15) ---------------------------------------------------

def _sec_tenant(esgs=None, vrf_cf=None, contracts=("web-ct", "db-ct")):
    tenant = _tenant("ACI:sales", vrfs=[{"name": "prod", "_custom_field_data": vrf_cf or {}},
                                        {"name": "dev", "_custom_field_data": {}}])
    tenant["_custom_field_data"] = {"aci_contracts": {"contracts": [{"name": c} for c in contracts]
                                                      + [{"name": "wide-ct", "scope": "tenant"}]}}
    if esgs is not None:
        tenant["_custom_field_data"]["aci_endpoint_security_groups"] = {"esgs": esgs}
    return tenant


def _sec_build(esgs=None, vrf_cf=None, vlans=None):
    prefixes = [_prefix("10.0.1.0/24", "ACI:sales", "web-bd", "prod"), _prefix("10.0.2.0/24", "ACI:sales", "dev-bd", "dev")]
    vlans = vlans if vlans is not None else [
        _vlan("web", "ACI:sales", custom_fields={"aci_application_profile": "app", "aci_epg_bridge_domain": "web-bd"}),
        _vlan("dev-web", "ACI:sales", custom_fields={"aci_application_profile": "app", "aci_epg_bridge_domain": "dev-bd"}),
    ]
    return build_netascode_yaml([_sec_tenant(esgs, vrf_cf)], prefixes, vlans=vlans)


_ESG = {"name": "web-esg", "application_profile": "app", "vrf": "prod", "intra_esg_isolation": True,
        "provided_contracts": ["web-ct"],
        "epg_selectors": [{"application_profile": "app", "endpoint_group": "web"}],
        "ip_subnet_selectors": [{"value": "10.0.1.0/24"}],
        "tag_selectors": [{"key": "app", "value": "web", "operator": "equals"}]}


def test_esgs_are_emitted_into_their_application_profile():
    ap = _sec_build([_ESG])["apic"]["tenants"][0]["application_profiles"][0]
    assert [e["name"] for e in ap["endpoint_groups"]] == ["web", "dev-web"]
    esg = ap["endpoint_security_groups"][0]
    assert "application_profile" not in esg, "the AP is the parent, not an attribute"
    assert esg == {k: v for k, v in _ESG.items() if k != "application_profile"}


def test_an_esg_in_an_ap_without_epgs_creates_the_ap():
    esg = {"name": "lone", "application_profile": "sec-only", "vrf": "prod"}
    aps = _sec_build([esg])["apic"]["tenants"][0]["application_profiles"]
    assert {"name": "sec-only", "endpoint_security_groups": [{"name": "lone", "vrf": "prod"}]} in aps


def test_esg_and_vzany_keys_absent_when_unset():
    tenant = _sec_build()["apic"]["tenants"][0]
    assert all("endpoint_security_groups" not in ap for ap in tenant["application_profiles"])
    for vrf in tenant["vrfs"]:
        assert "preferred_group" not in vrf and "vzany" not in vrf


def test_vrf_preferred_group_and_vzany_contracts():
    vrf_cf = {"aci_vrf_preferred_group": True, "aci_vzany_contracts": {"provided": [], "consumed": ["db-ct"]}}
    vrf = next(v for v in _sec_build(vrf_cf=vrf_cf)["apic"]["tenants"][0]["vrfs"] if v["name"] == "prod")
    assert vrf["preferred_group"] is True
    assert vrf["vzany"] == {"consumed_contracts": ["db-ct"]}
    off = next(v for v in _sec_build(vrf_cf={"aci_vrf_preferred_group": False})["apic"]["tenants"][0]["vrfs"]
               if v["name"] == "prod")
    assert off["preferred_group"] is False, "an explicit false is emitted, so Terraform turns it off"


@pytest.mark.parametrize("esgs,vrf_cf,message", [
    ([{**_ESG, "vrf": "ghost"}], None, "ESG 'web-esg' is in undeclared VRF 'ghost'"),
    ([{**_ESG, "provided_contracts": ["ghost"]}], None, "ESG 'web-esg' provides undeclared contract 'ghost'"),
    (None, {"aci_vzany_contracts": {"consumed": ["ghost"]}}, "vzAny of VRF 'prod' consumes undeclared contract 'ghost'"),
    (None, {"aci_vzany_contracts": {"provided": ["wide-ct"]}},
     "vzAny of VRF 'prod' provides contract 'wide-ct' with scope 'tenant' -- vzAny can only provide 'context'"),
    ([{**_ESG, "epg_selectors": [{"application_profile": "app", "endpoint_group": "nope"}]}], None,
     "ESG 'web-esg' selects undeclared EPG 'app/nope'"),
    ([{**_ESG, "epg_selectors": [{"application_profile": "app", "endpoint_group": "dev-web"}]}], None,
     r"ESG 'web-esg' \(VRF 'prod'\) selects EPG 'app/dev-web', whose bridge domain is in VRF 'dev'"),
    ([_ESG, {"name": "other", "application_profile": "app", "vrf": "prod",
             "epg_selectors": [{"application_profile": "app", "endpoint_group": "web"}]}], None,
     "EPG 'app/web' is selected by more than one ESG: web-esg, other"),
    ([_ESG, {"name": "other", "application_profile": "app", "vrf": "prod", "ip_subnet_selectors": [{"value": "10.0.1.0/24"}]}],
     None, "IP subnet 10.0.1.0/24 is selected by more than one ESG in VRF 'prod': web-esg, other"),
    ([_ESG, {**_ESG, "application_profile": "app"}], None, "ESG 'web-esg' is declared twice in application profile 'app'"),
    ([_ESG, {"name": "other", "application_profile": "app", "vrf": "prod",
             "tag_selectors": [{"key": "app", "value": "web", "operator": "regex"}]}],
     None, "tag selector app=web is in more than one ESG in VRF 'prod': web-esg, other"),
])
def test_esg_and_vzany_references_must_resolve(esgs, vrf_cf, message):
    with pytest.raises(PolicyReferenceError, match=message):
        _sec_build(esgs, vrf_cf)


def test_the_same_subnet_in_two_vrfs_is_allowed():
    other = {"name": "dev-esg", "application_profile": "app", "vrf": "dev", "ip_subnet_selectors": [{"value": "10.0.1.0/24"}]}
    _sec_build([_ESG, other])  # nothing raised


def test_preferred_group_members_in_a_vrf_without_the_preferred_group_warn(capsys):
    """NS-01's trap, now visible: membership does nothing until the VRF's
    preferred group is enabled. A warning, not an error -- it is valid intent
    on the way to enabling it."""
    _sec_build([{"name": "g", "application_profile": "app", "vrf": "prod", "preferred_group_member": True}])
    assert "ESG 'g' is a preferred-group member, but VRF 'prod' does not enable its preferred group" in capsys.readouterr().err
    _sec_build([{"name": "g", "application_profile": "app", "vrf": "prod", "preferred_group_member": True}],
               vrf_cf={"aci_vrf_preferred_group": True})
    assert "preferred-group member" not in capsys.readouterr().err


def test_vzany_intent_that_was_cleared_is_still_emitted():
    """vzAny is managed only for VRFs with vzAny intent (decision 2026-10-15).
    unbind_vzany_contract leaves {} behind: that VRF must stay managed -- an
    empty `vzany` -- so Terraform REMOVES the relations. Dropping the key would
    make Terraform forget vzAny and the APIC keep the last contracts (NS-26)."""
    vrf = next(v for v in _sec_build(vrf_cf={"aci_vzany_contracts": {}})["apic"]["tenants"][0]["vrfs"]
               if v["name"] == "prod")
    assert vrf["vzany"] == {}
    assert "preferred_group" not in vrf, "contracts and the preferred group are managed independently"


def test_a_vrf_never_given_vzany_intent_has_no_vzany_keys():
    vrf = next(v for v in _sec_build(vrf_cf={"aci_vzany_contracts": None, "aci_vrf_preferred_group": None})
               ["apic"]["tenants"][0]["vrfs"] if v["name"] == "prod")
    assert "vzany" not in vrf and "preferred_group" not in vrf


# --- L3Out depth (2026-10-16) -------------------------------------------------

_L3D_POLICIES = {
    "bgp_timers_policies": [{"name": "t1", "keepalive_interval": 30}],
    "bgp_best_path_policies": [{"name": "bp", "as_path_multipath_relax": True}],
    "bgp_route_summarization_policies": [{"name": "sum", "as_set": True}],
    "ospf_timers_policies": [{"name": "ot", "max_ecmp": 8}],
    "route_tag_policies": [{"name": "rt", "tag": 100}],
}
_VPC_ACCESS = {"vpc_domains": [{"name": "vpc", "domain_id": 9, "node1": 101, "node2": 102}],
               "pc_vpc_policy_groups": [{"name": "vpc-ipg", "bundle_type": "vpc"}]}


def _l3d_l3out(**over):
    l3out = {"name": "out", "vrf": "prod", "protocol": "bgp", "bgp_timers_policy": "t1", "bgp_best_path_policy": "bp",
             "node_profiles": [{"name": "np", "nodes": [
                 {"node_id": 101, "pod_id": 1, "loopbacks": [{"ip": "10.9.254.1"}],
                  "static_routes": [{"prefix": "10.9.100.0/24", "bfd": True, "next_hops": [{"ip": "10.9.1.254"}]}]}],
                 "interface_profiles": [{"name": "ifp", "bfd_interface_policy": "bfd1", "interfaces": [
                     {"path_type": "vpc", "node_id": 101, "node_id2": 102, "pod_id": 1, "policy_group": "vpc-ipg",
                      "svi": True, "vlan": 94, "side_a_ip": "10.9.2.2/24", "side_b_ip": "10.9.2.3/24"}]}]}],
             "external_epgs": [{"name": "ext", "subnets": [{"ip": "10.9.0.0/16", "scope": ["export-rtctrl"],
                                                            "bgp_route_summarization_policy": "sum"}]}]}
    l3out.update(over)
    return l3out


def _l3d_build(l3out=None, vrf_cf=None, policies=None, access=None, devices=None):
    tenant = _tenant("ACI:sales", vrfs=[{"name": "prod", "_custom_field_data": vrf_cf if vrf_cf is not None else
                                         {"aci_vrf_protocol_policies": {"bgp_timers_policy": "t1",
                                                                        "ospf_timers_policy": "ot", "route_tag_policy": "rt"}}}])
    tenant["_custom_field_data"] = {
        "aci_protocol_policies": policies if policies is not None else _L3D_POLICIES,
        "aci_interface_policies": {"bfd_interface_policies": [{"name": "bfd1", "detect_multiplier": 3}]},
        "aci_l3outs": {"l3outs": [l3out if l3out is not None else _l3d_l3out()]},
    }
    return build_netascode_yaml([tenant], prefixes=[], locations=[_location("Lab", access if access is not None else _VPC_ACCESS)],
                                devices=devices if devices is not None else [_device("leaf101", 101), _device("leaf102", 102)])


def test_l3out_depth_is_emitted():
    t = _l3d_build()["apic"]["tenants"][0]
    for kind, entries in _L3D_POLICIES.items():
        assert t[kind] == entries
    assert t["bfd_interface_policies"] == [{"name": "bfd1", "detect_multiplier": 3}]
    assert t["vrfs"][0] | {} == {"name": "prod", "bgp_timers_policy": "t1", "ospf_timers_policy": "ot", "route_tag_policy": "rt"}
    out = t["l3outs"][0]
    assert out["bgp_timers_policy"] == "t1" and out["node_profiles"][0]["nodes"][0]["static_routes"][0]["bfd"] is True
    assert out["node_profiles"][0]["interface_profiles"][0]["interfaces"][0]["side_b_ip"] == "10.9.2.3/24"


def test_l3out_depth_keys_absent_when_unset():
    l3out = {"name": "out", "vrf": "prod", "protocol": "bgp", "external_epgs": []}
    t = _l3d_build(l3out=l3out, vrf_cf={}, policies={})["apic"]["tenants"][0]
    for kind in list(_L3D_POLICIES):
        assert kind not in t
    assert t["vrfs"][0] == {"name": "prod"}
    assert "bgp_timers_policy" not in t["l3outs"][0]


@pytest.mark.parametrize("l3out,vrf_cf,access,message", [
    (None, {"aci_vrf_protocol_policies": {"ospf_timers_policy": "ghost"}}, None,
     "VRF 'prod' names undeclared ospf_timers_policy 'ghost'"),
    (_l3d_l3out(bgp_timers_policy="ghost"), None, None, "L3Out 'out' names undeclared bgp_timers_policy 'ghost'"),
    (_l3d_l3out(protocol="ospf"), None, None,
     "L3Out 'out' sets bgp_timers_policy / bgp_best_path_policy but is not a BGP L3Out"),
    (_l3d_l3out(external_epgs=[{"name": "ext", "subnets": [{"ip": "10.9.0.0/16", "bgp_route_summarization_policy": "x"}]}]),
     None, None, "subnet 10.9.0.0/16 .* names undeclared bgp_route_summarization_policy 'x'"),
    (None, None, {"vpc_domains": [], "pc_vpc_policy_groups": [{"name": "vpc-ipg", "bundle_type": "vpc"}]},
     r"vPC interface on nodes \[101, 102\]: no vPC domain pairs them"),
    (None, None, {"vpc_domains": _VPC_ACCESS["vpc_domains"], "pc_vpc_policy_groups": [{"name": "vpc-ipg", "bundle_type": "port_channel"}]},
     "vPC interface .* policy group 'vpc-ipg' is not a vPC policy group"),
])
def test_l3out_depth_references_must_resolve(l3out, vrf_cf, access, message):
    with pytest.raises(PolicyReferenceError, match=message):
        _l3d_build(l3out=l3out, vrf_cf=vrf_cf, access=access)


@pytest.mark.parametrize("change,message", [
    ({"svi": False}, "a vPC L3Out interface must be an SVI"),
    ({"side_b_ip": None}, "needs side_a_ip and side_b_ip"),
    ({"vlan": None}, "needs a vlan"),
])
def test_vpc_svi_needs_its_parts(change, message):
    l3out = _l3d_l3out()
    iface = l3out["node_profiles"][0]["interface_profiles"][0]["interfaces"][0]
    iface.update(change)
    for k in [k for k, v in change.items() if v is None]:
        iface.pop(k)
    with pytest.raises(PolicyReferenceError, match=message):
        _l3d_build(l3out=l3out)


def test_duplicate_static_routes_and_loopbacks_are_refused():
    """Terraform keys them by node + prefix / node + IP: a duplicate is a
    plan-time 'duplicate object key' error naming nothing useful."""
    l3out = _l3d_l3out()
    node = l3out["node_profiles"][0]["nodes"][0]
    node["static_routes"].append({"prefix": "10.9.100.0/24"})
    node["loopbacks"].append({"ip": "10.9.254.1"})
    with pytest.raises(PolicyReferenceError, match="static route 10.9.100.0/24 is declared twice on node 101") as exc:
        _l3d_build(l3out=l3out)
    assert "loopback 10.9.254.1 is declared twice on node 101" in str(exc.value)


def test_the_vpc_interfaces_second_node_is_checked_against_inventory():
    with pytest.raises(FabricInventoryError, match="node 102 referenced by tenant 'sales' L3Out 'out' interface profile 'ifp'"):
        _l3d_build(devices=[_device("leaf101", 101)])


# ---------------------------------------------------------------------------
# CDP / LLDP interface policies (2026-10-30)
# ---------------------------------------------------------------------------

_IFPOL = {
    "aeps": [{"name": "EXTERNAL_SWITCH_AAEP"}],
    "cdp_interface_policies": [{"name": "Enable_CDP", "admin_state": "enabled"}],
    "lldp_interface_policies": [{"name": "Enable_LLDP", "receive_state": "enabled", "transmit_state": "enabled"}],
    "leaf_interface_policy_groups": [
        {"name": "ExtL3_IPG", "aep": "EXTERNAL_SWITCH_AAEP", "lldp_policy": "Enable_LLDP"},
        {"name": "Host_Access_IPG", "cdp_policy": "Enable_CDP"},
    ],
}


def test_cdp_and_lldp_policies_are_emitted_and_groups_keep_their_references():
    access = _build(access=_IFPOL)["apic"]["access_policies"]
    assert access["cdp_interface_policies"] == [{"name": "Enable_CDP", "admin_state": "enabled"}]
    assert access["lldp_interface_policies"] == [
        {"name": "Enable_LLDP", "receive_state": "enabled", "transmit_state": "enabled"}
    ]
    groups = {g["name"]: g for g in access["leaf_interface_policy_groups"]}
    assert groups["ExtL3_IPG"]["lldp_policy"] == "Enable_LLDP"
    assert groups["Host_Access_IPG"]["cdp_policy"] == "Enable_CDP"


def test_cdp_and_lldp_keys_are_absent_when_unset():
    """The negative case: a fabric with no interface policies gets no new key,
    and a group that names none keeps no reference -- so the APIC default applies."""
    access = _build(access={"aeps": [{"name": "A"}], "leaf_interface_policy_groups": [{"name": "G", "aep": "A"}]})
    access = access["apic"]["access_policies"]
    assert "cdp_interface_policies" not in access
    assert "lldp_interface_policies" not in access
    assert access["leaf_interface_policy_groups"] == [{"name": "G", "aep": "A"}]


@pytest.mark.parametrize("patch,message", [
    ({"leaf_interface_policy_groups": [{"name": "G", "lldp_policy": "Missing"}]}, "undeclared LLDP interface policy 'Missing'"),
    ({"leaf_interface_policy_groups": [{"name": "G", "cdp_policy": "Missing"}]}, "undeclared CDP interface policy 'Missing'"),
    ({"leaf_interface_policy_groups": [{"name": "G", "cdp_policy": "Enable_CDP", "policies": {"cdp": {"enabled": True}}}]},
     "both a named CDP policy and an inline one"),
])
def test_cdp_and_lldp_references_must_resolve(patch, message):
    with pytest.raises(PolicyReferenceError, match=message):
        _build(access=_IFPOL, extra=patch)


# --- Service graph connectors get their bridge domain (2026-11-26) -------------------------
# A graph whose connectors name no bridge domain cannot render: measured on the lab APIC
# with a throwaway physical chain, the graph instance reached configSt "applied" only once
# each logical interface context had its BD (and the graph its two connections).
from generator.transformer import _add_graph_connector_bridge_domains  # noqa: E402

_APS = [{"name": "eCommerce_AP", "endpoint_groups": [
    {"name": "DB_EPG", "bridge_domain": "DB_BD", "consumed_contracts": ["FW_Ct"]},
    {"name": "Backup_EPG", "bridge_domain": "Backup_BD", "provided_contracts": ["FW_Ct"]},
]}]


def _graph(**sides):
    return {"service_graphs": [{"name": "FW_SGT", "contract": "FW_Ct", "device": "FW",
                                "consumer": {"logical_interface": "db_int", **sides.get("consumer", {})},
                                "provider": {"logical_interface": "backup_int", **sides.get("provider", {})}}]}


def test_graph_connectors_take_the_bridge_domain_of_the_contracts_epgs():
    services = _graph()
    _add_graph_connector_bridge_domains(services, _APS)
    g = services["service_graphs"][0]
    assert g["consumer"]["bridge_domain"] == "DB_BD"
    assert g["provider"]["bridge_domain"] == "Backup_BD"


def test_graph_connector_bridge_domain_is_absent_when_no_epg_uses_the_contract():
    services = _graph()
    _add_graph_connector_bridge_domains(services, [{"name": "ap", "endpoint_groups": [{"name": "x", "bridge_domain": "bd"}]}])
    g = services["service_graphs"][0]
    assert "bridge_domain" not in g["consumer"] and "bridge_domain" not in g["provider"]


def test_graph_connector_bridge_domain_is_absent_when_the_epgs_disagree():
    aps = [{"name": "ap", "endpoint_groups": [
        {"name": "a", "bridge_domain": "BD1", "consumed_contracts": ["FW_Ct"]},
        {"name": "b", "bridge_domain": "BD2", "consumed_contracts": ["FW_Ct"]},
        {"name": "c", "bridge_domain": "BD3", "provided_contracts": ["FW_Ct"]}]}]
    services = _graph()
    _add_graph_connector_bridge_domains(services, aps)
    g = services["service_graphs"][0]
    assert "bridge_domain" not in g["consumer"]          # two BDs: ambiguous, not guessed
    assert g["provider"]["bridge_domain"] == "BD3"


def test_an_explicit_connector_bridge_domain_is_kept():
    services = _graph(consumer={"bridge_domain": "Other_BD"})
    _add_graph_connector_bridge_domains(services, _APS)
    assert services["service_graphs"][0]["consumer"]["bridge_domain"] == "Other_BD"


# Anycast PBR needs a dedicated service BD (2026-12-11). Cisco, "Cisco APIC and Anycast Services":
# the PBR node BD must not be the consumer or provider BD. A derived connector BD IS one of them.
from generator.transformer import _validate_anycast_service_bds  # noqa: E402


def _anycast_data(consumer_bd=None, provider_bd=None, anycast=True):
    services = _graph(consumer={"redirect_policy": "FW_PBR"}, provider={"redirect_policy": "FW_PBR"})
    g = services["service_graphs"][0]
    if consumer_bd:
        g["consumer"]["bridge_domain"] = consumer_bd
    if provider_bd:
        g["provider"]["bridge_domain"] = provider_bd
    services["redirect_policies"] = [{"name": "FW_PBR", "anycast": anycast}]
    _add_graph_connector_bridge_domains(services, _APS)
    return {"apic": {"tenants": [{"name": "sales", "application_profiles": _APS, "services": services}]}}


def test_an_anycast_graph_on_a_dedicated_service_bd_is_accepted():
    _validate_anycast_service_bds(_anycast_data("FW_SVC_BD", "FW_SVC_BD"))  # nothing raised


def test_an_anycast_graph_left_on_the_servers_bds_is_rejected():
    with pytest.raises(PolicyReferenceError, match=r"connector 'consumer': .*'FW_PBR' is anycast, so its bridge domain must be a dedicated service BD, not 'DB_BD'"):
        _validate_anycast_service_bds(_anycast_data())


def test_a_non_anycast_graph_may_use_the_servers_bds():
    """The negative case: FW_Physical's legs in DB_BD / Backup_BD stay valid without anycast."""
    _validate_anycast_service_bds(_anycast_data(anycast=False))  # nothing raised


def test_l4l7_concrete_interface_on_a_vpc_checks_both_nodes():
    """The second node of a vPC concrete interface (2026-11-27) is checked against the inventory too."""
    tenants = [{"name": "ACI:sales", "description": "", "vrfs": [], "_custom_field_data": {"aci_l4l7_services": {"devices": [{
        "name": "FW", "concrete_devices": [{"name": "c", "interfaces": [
            {"name": "i", "path_type": "vpc", "node_id": 101, "node_id2": 199, "policy_group": "g"}]}]}]}}}]
    with pytest.raises(FabricInventoryError) as exc:
        build_netascode_yaml(tenants=tenants, prefixes=[], devices=[_device("leaf-a", 101, "leaf"), _device("leaf-b", 102, "leaf")])
    assert "node 199" in str(exc.value)


def test_l4l7_concrete_interface_on_a_known_vpc_pair_is_accepted():
    tenants = [{"name": "ACI:sales", "description": "", "vrfs": [], "_custom_field_data": {"aci_l4l7_services": {"devices": [{
        "name": "FW", "concrete_devices": [{"name": "c", "interfaces": [
            {"name": "i", "path_type": "vpc", "node_id": 101, "node_id2": 102, "policy_group": "g"}]}]}]}}}]
    build_netascode_yaml(tenants=tenants, prefixes=[], devices=[_device("leaf-a", 101, "leaf"), _device("leaf-b", 102, "leaf")])


# PC/vPC CDP / LLDP and APIC built-in interface policies (2026-11-30).

_SERVER_IPG = {"name": "Server_IPG", "bundle_type": "vpc", "aep": "AEP1", "lacp_policy": "system-static-on",
               "cdp_policy": "Enable_CDP", "lldp_policy": "Enable_LLDP"}


def test_a_pc_vpc_group_passes_its_cdp_lldp_and_built_in_lacp_policy_through():
    access = _build(extra={
        "cdp_interface_policies": [{"name": "Enable_CDP", "admin_state": "enabled"}],
        "lldp_interface_policies": [{"name": "Enable_LLDP", "receive_state": "enabled", "transmit_state": "enabled"}],
        "pc_vpc_policy_groups": [_SERVER_IPG],
        "access_port_profiles": [],
    })["apic"]["access_policies"]
    assert access["pc_vpc_policy_groups"] == [_SERVER_IPG]


def test_pc_vpc_cdp_lldp_keys_are_absent_when_unset():
    """The negative case: a group on 'default' carries no key (Terraform sets 'default')."""
    for group in _build()["apic"]["access_policies"]["pc_vpc_policy_groups"]:
        assert "cdp_policy" not in group and "lldp_policy" not in group


def test_every_apic_built_in_policy_needs_no_declaration():
    groups = [{"name": f"G{i}", "bundle_type": "vpc", "lacp_policy": lacp, "cdp_policy": cdp, "lldp_policy": lldp}
              for i, (lacp, cdp, lldp) in enumerate(zip(APIC_BUILTIN_POLICIES["lacp"],
                                                        APIC_BUILTIN_POLICIES["cdp"] * 2,
                                                        APIC_BUILTIN_POLICIES["lldp"] * 2))]
    _build(extra={"pc_vpc_policy_groups": groups, "access_port_profiles": [],
                  "leaf_interface_policy_groups": [{"name": "Acc", "cdp_policy": "system-cdp-enabled",
                                                    "lldp_policy": "default"}]})  # nothing raised


@pytest.mark.parametrize("patch,message", [
    ({"pc_vpc_policy_groups": [{"name": "G", "bundle_type": "vpc", "cdp_policy": "Ghost"}], "access_port_profiles": []},
     "PC/vPC policy group 'G' uses undeclared CDP interface policy 'Ghost'"),
    ({"pc_vpc_policy_groups": [{"name": "G", "bundle_type": "vpc", "lldp_policy": "Ghost"}], "access_port_profiles": []},
     "PC/vPC policy group 'G' uses undeclared LLDP interface policy 'Ghost'"),
    ({"pc_vpc_policy_groups": [{"name": "G", "bundle_type": "vpc", "lacp_policy": "system-ghost"}],
      "access_port_profiles": []}, "undeclared LACP policy 'system-ghost'"),
    ({"lacp_policies": [{"name": "system-static-on", "mode": "off"}]}, "LACP policy 'system-static-on' is one of APIC's built-in"),
    ({"cdp_interface_policies": [{"name": "default"}]}, "CDP interface policy 'default' is one of APIC's built-in"),
    ({"lldp_interface_policies": [{"name": "system-lldp-enabled"}]}, "LLDP interface policy 'system-lldp-enabled' is one"),
])
def test_interface_policy_references_and_built_in_names_are_checked(patch, message):
    with pytest.raises(PolicyReferenceError, match=message):
        _build(extra=patch)


# --- A physical L4-L7 device's cluster-interface VLAN (2026-12-07) -----------------------------
# Measured on the lab APIC: a VLAN outside the domain's pool applies cleanly in Terraform, then the
# APIC marks the device invalid ("invalid encapsulation on LIf") and the graph fails to apply.

def _l4l7(encaps, pool_mode="static", range_mode="inherit"):
    from generator.transformer import _validate_l4l7_encaps
    data = {"apic": {
        "fabric_policies": {"vlan_pools": [{"name": "FW_PhyPool", "alloc_mode": pool_mode,
                                            "ranges": [{"from": 200, "to": 219, "alloc_mode": range_mode}]}]},
        "access_policies": {"physical_domains": [{"name": "FW_PhyDom", "vlan_pool": "FW_PhyPool"}]},
        "tenants": [{"name": "sales", "services": {"devices": [{
            "name": "FW", "device_type": "PHYSICAL", "physical_domain": "FW_PhyDom",
            "logical_interfaces": [{"name": n, **({"encap": e} if e else {})} for n, e in encaps]}]}}]}}
    _validate_l4l7_encaps(data)


def test_cluster_interface_vlans_from_a_static_range_pass():
    _l4l7([("db_int", "vlan-200"), ("backup_int", "vlan-201")])
    _l4l7([("db_int", "vlan-219")], pool_mode="dynamic", range_mode="static")
    _l4l7([("db_int", None), ("backup_int", None)], pool_mode="dynamic", range_mode="dynamic")   # APIC allocates


@pytest.mark.parametrize("encaps,pool_mode,range_mode,message", [
    ([("db_int", "vlan-250")], "static", "inherit", "vlan-250 is not in any range of FW_PhyPool"),
    ([("db_int", "vlan-200")], "dynamic", "inherit", "a dynamic range"),
    ([("db_int", "vlan-200")], "static", "dynamic", "a dynamic range"),
    ([("db_int", "vlan-200"), ("backup_int", "vlan-200")], "static", "inherit", "vlan-200 is used by two"),
])
def test_a_cluster_interface_vlan_the_apic_would_refuse_stops_the_generator(encaps, pool_mode, range_mode, message):
    with pytest.raises(PolicyReferenceError, match=message):
        _l4l7(encaps, pool_mode, range_mode)


# A vPC domain's members carry their pod (2026-12-11). Measured with the multi-pod fixture on the lab
# APIC: aci_vpc_explicit_protection_group has no pod attribute, and the pair 201/202 was stored as
# nodepep-201 / nodepep-202 with podId=1. The generator now emits the pair's pod from the inventory.

def test_a_pod_2_vpc_domain_carries_its_pod():
    access = _build(devices=_LEAVES + _POD2, extra=_POD2_DOMAIN)["apic"]["access_policies"]
    pod2 = next(d for d in access["vpc_domains"] if d["name"] == "vpc-201-202")
    assert pod2["pod_id"] == 2


def test_a_pod_1_vpc_domain_carries_no_pod_key():
    """The negative case: pod 1 is the APIC's default, so the lab's Leaf101-102_vPC plans unchanged."""
    access = _build(devices=_LEAVES + _POD2, extra=_POD2_DOMAIN)["apic"]["access_policies"]
    pod1 = next(d for d in access["vpc_domains"] if d["name"] == "vpc-101-102")
    assert "pod_id" not in pod1


# Redirect-policy combinations the APIC refuses at apply (2026-12-11, measured on the lab APIC):
# the plan is clean, so without this the pipeline finds out at apply -- or, for IP SLA / health
# group with anycast, never: Terraform reported success and left the relations out.
from generator.transformer import _validate_redirect_policies  # noqa: E402


def _pbr_data(policy):
    return {"apic": {"tenants": [{"name": "sales", "services": {"redirect_policies": [policy]}}]}}


@pytest.mark.parametrize("policy,message", [
    ({"name": "p", "anycast": True, "ip_sla_policy": "sla", "destinations": [{"ip": "10.0.20.10"}]}, "IP SLA"),
    ({"name": "p", "anycast": True, "destinations": [{"ip": "10.0.20.10", "health_group": "hg"}]}, "health group"),
    ({"name": "p", "threshold_enable": True, "destinations": [{"ip": "10.0.20.10"}]}, "strictly below"),
    ({"name": "p", "threshold_enable": True, "min_threshold_percent": 50, "max_threshold_percent": 50,
      "destinations": [{"ip": "10.0.20.10"}]}, "strictly below"),
])
def test_redirect_policies_the_apic_refuses_stop_generation(policy, message):
    with pytest.raises(PolicyReferenceError, match=message):
        _validate_redirect_policies(_pbr_data(policy))


def test_redirect_policies_the_apic_takes_pass():
    """The negative cases: the lab's DB_PBR shape, an anycast policy without tracking, ordered thresholds."""
    for policy in ({"name": "DB_PBR", "anycast": False, "threshold_enable": False, "ip_sla_policy": "sla",
                    "destinations": [{"ip": "10.0.2.253", "health_group": "hg"}]},
                   {"name": "FW_PBR", "anycast": True, "destinations": [{"ip": "10.0.20.10"}]},
                   {"name": "R", "threshold_enable": True, "min_threshold_percent": 20, "max_threshold_percent": 80,
                    "destinations": [{"ip": "10.0.20.10"}]}):
        _validate_redirect_policies(_pbr_data(policy))  # nothing raised
