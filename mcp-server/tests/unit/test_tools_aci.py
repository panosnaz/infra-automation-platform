"""Unit tests for tools/aci.py's business logic -- no live Nautobot needed.

Uses a lightweight fake NautobotClient double (duck-typed, registry.py's
dispatcher has no isinstance check) instead of mocking pynautobot's HTTP
layer -- these tests exist to catch regressions in what the tool *does*
with NautobotClient's return value (namespacing, field pass-through,
response shape), not to re-test NautobotClient itself.

This is the layer that had two real bugs caught only by live testing
during ADR-020 development (create_vrf missing a namespace, create_
bridge_domain embedding the raw 'ACI:' prefixed tenant name in its
description) -- these tests exist so a regression here is caught for
free next time, not only by re-running live verification.
"""
from __future__ import annotations

from mcp_server.schemas.aci import (
    BindEpgContractRequest,
    BindEpgDomainRequest,
    CreateAccessPortBlockRequest,
    CreateAccessPortProfileRequest,
    CreateAccessPortSelectorRequest,
    CreateAepRequest,
    CreateBgpPeerRequest,
    CreateBridgeDomainRequest,
    CreateContractSubjectRequest,
    CreateEpgRequest,
    CreateFabricDeviceRequest,
    CreateFabricInterfaceRequest,
    CreateFilterEntryRequest,
    CreateFilterRequest,
    CreateInterfaceSelectorRequest,
    CreateL3OutInterfaceProfileRequest,
    CreateL3OutInterfaceRequest,
    CreateL3OutNodeProfileRequest,
    BindExternalEpgRouteControlProfileRequest,
    BindL3OutInterfaceProfilePoliciesRequest,
    AddExternalEpgSubnetRequest,
    AddMatchRulePrefixRequest,
    BindExternalEpgContractRequest,
    CreateL3DomainRequest,
    CreateMatchRuleRequest,
    CreateRouteControlProfileRequest,
    SetExternalEpgSubnetScopeRequest,
    CreateConcreteDeviceRequest,
    CreateCustomQosPolicyRequest,
    CreateDppPolicyRequest,
    CreateIgmpInterfacePolicyRequest,
    CreateNdInterfacePolicyRequest,
    CreatePimInterfacePolicyRequest,
    CreateL4L7DeviceRequest,
    CreateLeafInterfacePolicyGroupRequest,
    CreateLeafInterfaceProfileRequest,
    CreateLeafNodeBlockRequest,
    CreateLeafProfileRequest,
    CreateLeafSelectorRequest,
    CreateOspfInterfacePolicyRequest,
    CreateOspfInterfaceRequest,
    CreateProtocolL3OutRequest,
    CreateStaticPathBindingRequest,
    CreateIpSlaPolicyRequest,
    CreatePbrHealthGroupRequest,
    PbrDestinationSpec,
    CreateLocalUserRequest,
    CreateOneArmServiceGraphRequest,
    CreatePbrContractRequest,
    CreatePbrPolicyRequest,
    CreatePhysicalDomainRequest,
    CreatePodPolicyGroupRequest,
    CreateSecurityDomainRequest,
    CreateServiceGraphRequest,
    CreateTenantRequest,
    CreateVlanPoolRequest,
    CreateVmmDomainRequest,
    CreateVrfRequest,
    CreateVrfRouteLeakRequest,
)
from mcp_server.tools.aci import (
    bind_epg_contract,
    bind_epg_domain,
    create_access_port_block,
    create_access_port_profile,
    create_access_port_selector,
    create_aep,
    create_bgp_l3out,
    create_bgp_peer,
    create_bridge_domain,
    create_contract_subject,
    create_epg,
    create_fabric_device,
    create_fabric_interface,
    create_filter,
    create_filter_entry,
    create_interface_selector,
    create_l3out_interface,
    create_l3out_interface_profile,
    create_l3out_node_profile,
    bind_external_epg_route_control_profile,
    bind_l3out_interface_profile_policies,
    add_external_epg_subnet,
    add_match_rule_prefix,
    bind_external_epg_contract,
    create_l3_domain,
    create_match_rule,
    create_route_control_profile,
    set_external_epg_subnet_scope,
    create_concrete_device,
    create_custom_qos_policy,
    create_dpp_policy,
    create_igmp_interface_policy,
    create_nd_interface_policy,
    create_pim_interface_policy,
    create_l4l7_device,
    create_leaf_interface_policy_group,
    create_leaf_interface_profile,
    create_leaf_node_block,
    create_leaf_profile,
    create_leaf_selector,
    create_ospf_interface,
    create_ospf_interface_policy,
    create_ospf_l3out,
    create_static_path_binding,
    create_ip_sla_policy,
    create_pbr_health_group,
    create_local_user,
    create_one_arm_service_graph,
    create_pbr_contract,
    create_pbr_policy,
    create_physical_domain,
    create_pod_policy_group,
    create_security_domain,
    create_service_graph,
    create_tenant,
    create_vlan_pool,
    create_vmm_domain,
    create_vrf,
    create_vrf_route_leak,
)


class _FakeNautobotClient:
    """Records every call it receives; returns a fixed fixture dict."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    def create_tenant(self, **kwargs):
        self.calls.append(("create_tenant", kwargs))
        return {"id": "tenant-id", **kwargs}

    def create_filter(self, **kwargs):
        self.calls.append(("create_filter", kwargs))
        return {"tenant": kwargs["tenant"], "filter": kwargs["name"], "entries": kwargs["entries"]}

    def create_filter_entry(self, **kwargs):
        self.calls.append(("create_filter_entry", kwargs))
        return {"tenant": kwargs["tenant"], "filter": kwargs["filter_name"], "entries": [kwargs["entry"]]}

    def create_contract_subject(self, **kwargs):
        self.calls.append(("create_contract_subject", kwargs))
        return {"tenant": kwargs["tenant"], "contract": kwargs["contract"], "subjects": [kwargs["subject"]]}

    def bind_epg_contract(self, **kwargs):
        self.calls.append(("bind_epg_contract", kwargs))
        return {"tenant": kwargs["tenant"], "epg": kwargs["epg"], "provided": [], "consumed": []}

    def create_vrf(self, **kwargs):
        self.calls.append(("create_vrf", kwargs))
        return {"id": "vrf-id", **kwargs}

    def create_bridge_domain(self, **kwargs):
        self.calls.append(("create_bridge_domain", kwargs))
        return {"id": "prefix-id", **kwargs}

    def create_epg(self, **kwargs):
        self.calls.append(("create_epg", kwargs))
        return {"id": "vlan-id", **kwargs}

    def create_vlan_pool(self, **kwargs):
        self.calls.append(("create_vlan_pool", kwargs))
        return {"location": kwargs["location"], "vlan_pool": kwargs["name"], "vlan_pools": []}

    def create_physical_domain(self, **kwargs):
        self.calls.append(("create_physical_domain", kwargs))
        return {"location": kwargs["location"], "physical_domain": kwargs["name"], "physical_domains": []}

    def create_aep(self, **kwargs):
        self.calls.append(("create_aep", kwargs))
        return {"location": kwargs["location"], "aep": kwargs["name"], "aeps": []}

    def create_leaf_interface_policy_group(self, **kwargs):
        self.calls.append(("create_leaf_interface_policy_group", kwargs))
        return {"location": kwargs["location"], "leaf_interface_policy_group": kwargs["name"], "leaf_interface_policy_groups": []}

    def create_pod_policy_group(self, **kwargs):
        self.calls.append(("create_pod_policy_group", kwargs))
        return {"location": kwargs["location"], "pod_policy_group": kwargs["name"], "pod_policy_groups": []}

    def create_security_domain(self, **kwargs):
        self.calls.append(("create_security_domain", kwargs))
        return {"location": kwargs["location"], "security_domain": kwargs["name"], "security_domains": []}

    def create_local_user(self, **kwargs):
        self.calls.append(("create_local_user", kwargs))
        return {"location": kwargs["location"], "local_user": kwargs["name"], "local_users": []}

    def bind_external_epg_contract(self, **kwargs):
        self.calls.append(("bind_external_epg_contract", kwargs))
        return dict(kwargs)

    def add_external_epg_subnet(self, **kwargs):
        self.calls.append(("add_external_epg_subnet", kwargs))
        return dict(kwargs)

    def add_match_rule_prefix(self, **kwargs):
        self.calls.append(("add_match_rule_prefix", kwargs))
        return dict(kwargs)

    def create_l3_domain(self, **kwargs):
        self.calls.append(("create_l3_domain", kwargs))
        return dict(kwargs)

    def create_match_rule(self, **kwargs):
        self.calls.append(("create_match_rule", kwargs))
        return {"tenant": kwargs["tenant"], "match_rule": kwargs["name"]}

    def create_route_control_profile(self, **kwargs):
        self.calls.append(("create_route_control_profile", kwargs))
        return {"tenant": kwargs["tenant"], "route_control_profile": kwargs["name"]}

    def bind_external_epg_route_control_profile(self, **kwargs):
        self.calls.append(("bind_external_epg_route_control_profile", kwargs))
        return dict(kwargs)

    def set_external_epg_subnet_scope(self, **kwargs):
        self.calls.append(("set_external_epg_subnet_scope", kwargs))
        return {**kwargs, "previous_scope": ["export-rtctrl"]}

    def create_nd_interface_policy(self, **kwargs):
        self.calls.append(("create_nd_interface_policy", kwargs))
        return {"tenant": kwargs["tenant"], "policy": kwargs["name"]}

    def create_dpp_policy(self, **kwargs):
        self.calls.append(("create_dpp_policy", kwargs))
        return {"tenant": kwargs["tenant"], "policy": kwargs["name"]}

    def create_pim_interface_policy(self, **kwargs):
        self.calls.append(("create_pim_interface_policy", kwargs))
        return {"tenant": kwargs["tenant"], "policy": kwargs["name"]}

    def create_igmp_interface_policy(self, **kwargs):
        self.calls.append(("create_igmp_interface_policy", kwargs))
        return {"tenant": kwargs["tenant"], "policy": kwargs["name"]}

    def create_custom_qos_policy(self, **kwargs):
        self.calls.append(("create_custom_qos_policy", kwargs))
        return {"tenant": kwargs["tenant"], "policy": kwargs["name"]}

    def bind_l3out_interface_profile_policies(self, **kwargs):
        self.calls.append(("bind_l3out_interface_profile_policies", kwargs))
        bound = {k: v for k, v in kwargs.items()
                 if k not in ("tenant", "l3out", "node_profile", "interface_profile") and v}
        return {"tenant": kwargs["tenant"], "bound": bound, "profile": {}}

    def create_concrete_device(self, **kwargs):
        self.calls.append(("create_concrete_device", kwargs))
        return {"tenant": kwargs["tenant"], "device": kwargs["device"],
                "concrete_device": kwargs["name"], "concrete_devices": [], "logical_interfaces": []}

    def create_vmm_domain(self, **kwargs):
        self.calls.append(("create_vmm_domain", kwargs))
        return {"location": kwargs["location"], "vmm_domain": kwargs["name"], "vmm_domains": []}

    def bind_epg_domain(self, **kwargs):
        self.calls.append(("bind_epg_domain", kwargs))
        return {
            "tenant": kwargs["tenant"],
            "application_profile": kwargs["application_profile"],
            "epg": kwargs["epg"],
            "domains": [],
        }

    def create_l4l7_device(self, **kwargs):
        self.calls.append(("create_l4l7_device", kwargs))
        return {"id": "device-id", **kwargs}

    def create_service_graph(self, **kwargs):
        self.calls.append(("create_service_graph", kwargs))
        return {"id": "graph-id", **kwargs}

    def create_pbr_health_group(self, **kwargs):
        self.calls.append(("create_pbr_health_group", kwargs))
        return {"tenant": kwargs["tenant"], "health_group": kwargs["name"], "health_groups": []}

    def create_ip_sla_policy(self, **kwargs):
        self.calls.append(("create_ip_sla_policy", kwargs))
        return {"tenant": kwargs["tenant"], "ip_sla_policy": kwargs["name"], "ip_sla_policies": []}

    def create_pbr_policy(self, **kwargs):
        self.calls.append(("create_pbr_policy", kwargs))
        return {"id": "policy-id", **kwargs}

    def create_pbr_contract(self, **kwargs):
        self.calls.append(("create_pbr_contract", kwargs))
        return {"id": "contract-id", **kwargs}

    def create_one_arm_service_graph(self, **kwargs):
        self.calls.append(("create_one_arm_service_graph", kwargs))
        return {"id": "one-arm-graph-id", **kwargs}

    def create_vrf_route_leak(self, **kwargs):
        self.calls.append(("create_vrf_route_leak", kwargs))
        return {"id": "route-leak-id", **kwargs}

    # XML-compatible access hierarchy + DCIM fabric inventory. Each handler
    # is a thin pass-through (`nautobot.create_X(**request.model_dump())`),
    # so the fixture only needs to echo what it received back.
    def create_access_port_profile(self, **kwargs):
        self.calls.append(("create_access_port_profile", kwargs))
        return {"id": "access-port-profile-id", **kwargs}

    def create_access_port_selector(self, **kwargs):
        self.calls.append(("create_access_port_selector", kwargs))
        return {"id": "access-port-selector-id", **kwargs}

    def create_access_port_block(self, **kwargs):
        self.calls.append(("create_access_port_block", kwargs))
        return {"id": "access-port-block-id", **kwargs}

    def create_leaf_profile(self, **kwargs):
        self.calls.append(("create_leaf_profile", kwargs))
        return {"id": "leaf-profile-id", **kwargs}

    def create_leaf_selector(self, **kwargs):
        self.calls.append(("create_leaf_selector", kwargs))
        return {"id": "leaf-selector-id", **kwargs}

    def create_leaf_node_block(self, **kwargs):
        self.calls.append(("create_leaf_node_block", kwargs))
        return {"id": "leaf-node-block-id", **kwargs}

    def create_fabric_device(self, **kwargs):
        self.calls.append(("create_fabric_device", kwargs))
        return {"id": "device-id", **kwargs}

    def create_fabric_interface(self, **kwargs):
        self.calls.append(("create_fabric_interface", kwargs))
        return {"id": "interface-id", **kwargs}

    # Physical/protocol L3Out cluster -- all thin pass-throughs except
    # create_protocol_l3out, which receives an injected `protocol` kwarg the
    # caller never supplies.
    def create_leaf_interface_profile(self, **kwargs):
        self.calls.append(("create_leaf_interface_profile", kwargs))
        return {"id": "leaf-if-profile-id", **kwargs}

    def create_interface_selector(self, **kwargs):
        self.calls.append(("create_interface_selector", kwargs))
        return {"id": "interface-selector-id", **kwargs}

    def create_static_path_binding(self, **kwargs):
        self.calls.append(("create_static_path_binding", kwargs))
        return {"id": "static-path-id", **kwargs}

    def create_protocol_l3out(self, **kwargs):
        self.calls.append(("create_protocol_l3out", kwargs))
        return {"id": "l3out-id", **kwargs}

    def create_l3out_node_profile(self, **kwargs):
        self.calls.append(("create_l3out_node_profile", kwargs))
        return {"id": "node-profile-id", **kwargs}

    def create_l3out_interface_profile(self, **kwargs):
        self.calls.append(("create_l3out_interface_profile", kwargs))
        return {"id": "interface-profile-id", **kwargs}

    def create_l3out_interface(self, **kwargs):
        self.calls.append(("create_l3out_interface", kwargs))
        return {"id": "l3out-interface-id", **kwargs}

    def create_bgp_peer(self, **kwargs):
        self.calls.append(("create_bgp_peer", kwargs))
        return {"id": "bgp-peer-id", **kwargs}

    def create_ospf_interface(self, **kwargs):
        self.calls.append(("create_ospf_interface", kwargs))
        return {"id": "ospf-interface-id", **kwargs}

    def create_ospf_interface_policy(self, **kwargs):
        self.calls.append(("create_ospf_interface_policy", kwargs))
        return {"id": "ospf-policy-id", **kwargs}


def test_create_tenant_passes_name_through_unprefixed():
    """Current, real behavior: CreateTenantRequest.name is validated against
    ^[a-z0-9-]+$ (no colon allowed) and create_tenant() passes it straight
    through to NautobotClient.create_tenant() with no 'ACI:' prefix added --
    unlike EVPN's create_evpn_tenant, which adds 'EVPN:' itself. This means
    a tenant created via this MCP tool as-is will NOT carry the 'ACI:'
    prefix the live OPA tenant_naming policy expects (see the real
    'ACI:Sales' -> 'ACI:sales' incident in Platform-Status-and-Pending-
    Items.md) and would fail the pipeline's policy_check job. Documented
    here as a real gap, not asserted as correct/desired behavior."""
    fake = _FakeNautobotClient()
    request = CreateTenantRequest(name="acme", description="d")

    result = create_tenant(request, nautobot=fake)

    assert fake.calls == [("create_tenant", {"name": "acme", "description": "d"})]
    assert result["tenant"]["name"] == "acme"


def test_create_vrf_passes_tenant_and_name_through():
    fake = _FakeNautobotClient()
    request = CreateVrfRequest(tenant="ACI:acme", name="acme-vrf")

    result = create_vrf(request, nautobot=fake)

    assert fake.calls == [("create_vrf", {"tenant": "ACI:acme", "name": "acme-vrf", "description": ""})]
    assert result["vrf"]["name"] == "acme-vrf"
    assert "ACI:acme" in result["note"]


def test_create_bridge_domain_passes_gateway_ip_through():
    fake = _FakeNautobotClient()
    request = CreateBridgeDomainRequest(
        tenant="ACI:acme", vrf="acme-vrf", name="acme-bd", gateway_ip="10.0.0.1/24"
    )

    result = create_bridge_domain(request, nautobot=fake)

    assert fake.calls == [
        (
            "create_bridge_domain",
            {
                "tenant": "ACI:acme",
                "vrf": "acme-vrf",
                "name": "acme-bd",
                "gateway_ip": "10.0.0.1/24",
                "subnet_scope": "private",
                "description": "",
                "l3outs": [],
            },
        )
    ]
    assert result["prefix"]["name"] == "acme-bd"


def test_create_vlan_pool_passes_range_through():
    fake = _FakeNautobotClient()
    request = CreateVlanPoolRequest(name="pool1", range_from=100, range_to=200)

    result = create_vlan_pool(request, nautobot=fake)

    assert fake.calls == [
        (
            "create_vlan_pool",
            {
                "location": None,
                "name": "pool1",
                "alloc_mode": "static",
                "range_from": 100,
                "range_to": 200,
                "range_alloc_mode": None,
                "role": "external",
                "description": "",
            },
        )
    ]
    assert result["vlan_pool"]["vlan_pool"] == "pool1"
    assert "100-200" in result["note"]


def test_create_physical_domain_passes_vlan_pool_through():
    fake = _FakeNautobotClient()
    request = CreatePhysicalDomainRequest(name="phys-dom1", vlan_pool="pool1")

    result = create_physical_domain(request, nautobot=fake)

    assert fake.calls == [
        ("create_physical_domain", {"location": None, "name": "phys-dom1", "vlan_pool": "pool1"})
    ]
    assert result["physical_domain"]["physical_domain"] == "phys-dom1"


def test_create_aep_passes_domains_through():
    fake = _FakeNautobotClient()
    request = CreateAepRequest(name="aep1", domains=["phys-dom1", "phys-dom2"])

    result = create_aep(request, nautobot=fake)

    assert fake.calls == [
        ("create_aep", {"location": None, "name": "aep1", "domains": ["phys-dom1", "phys-dom2"]})
    ]
    assert result["aep"]["aep"] == "aep1"


def test_create_aep_passes_a_vmm_domain_as_a_plain_dict():
    fake = _FakeNautobotClient()
    create_aep(CreateAepRequest(name="HOST_AAEP", domains=[{"name": "vCenter_VMM", "type": "vmm"}]), nautobot=fake)
    assert fake.calls == [("create_aep", {"location": None, "name": "HOST_AAEP",
                                          "domains": [{"name": "vCenter_VMM", "type": "vmm"}]})]


def test_create_aep_defaults_to_no_domains():
    fake = _FakeNautobotClient()
    request = CreateAepRequest(name="aep1")

    create_aep(request, nautobot=fake)

    assert fake.calls == [("create_aep", {"location": None, "name": "aep1", "domains": []})]


def test_create_leaf_interface_policy_group_passes_aep_through():
    fake = _FakeNautobotClient()
    request = CreateLeafInterfacePolicyGroupRequest(name="leaf-pg1", aep="aep1")

    result = create_leaf_interface_policy_group(request, nautobot=fake)

    assert fake.calls == [
        ("create_leaf_interface_policy_group", {"location": None, "name": "leaf-pg1", "aep": "aep1"})
    ]
    assert result["leaf_interface_policy_group"]["leaf_interface_policy_group"] == "leaf-pg1"


def test_create_vmm_domain_passes_fields_through():
    fake = _FakeNautobotClient()
    request = CreateVmmDomainRequest(
        name="vmm1",
        controller_name="vc1",
        host_or_ip="vcenter.example.com",
        root_cont_name="Datacenter1",
        vlan_pool="pool1",
        credential_name="vc1-cred",
    )

    result = create_vmm_domain(request, nautobot=fake)

    assert fake.calls == [
        (
            "create_vmm_domain",
            {
                "location": None,
                "name": "vmm1",
                "controller_name": "vc1",
                "host_or_ip": "vcenter.example.com",
                "root_cont_name": "Datacenter1",
                "vendor": "VMware",
                "vlan_pool": "pool1",
                "credential_name": "vc1-cred",
                "dvs_version": "unmanaged",
            },
        )
    ]
    assert result["vmm_domain"]["vmm_domain"] == "vmm1"


def test_bind_epg_domain_passes_fields_through():
    fake = _FakeNautobotClient()
    request = BindEpgDomainRequest(
        tenant="ACI:acme",
        application_profile="acme-ap",
        epg="acme-epg",
        domain="vmm-dom1",
        domain_type="vmm",
        resolution_immediacy="immediate",
    )

    result = bind_epg_domain(request, nautobot=fake)

    assert fake.calls == [
        (
            "bind_epg_domain",
            {
                "tenant": "ACI:acme",
                "application_profile": "acme-ap",
                "epg": "acme-epg",
                "domain": "vmm-dom1",
                "domain_type": "vmm",
                "resolution_immediacy": "immediate",
                "deployment_immediacy": None,
            },
        )
    ]
    assert result["binding"]["epg"] == "acme-epg"
    assert "vmm domain 'vmm-dom1'" in result["note"]


def test_create_security_domain_passes_description_through():
    fake = _FakeNautobotClient()
    request = CreateSecurityDomainRequest(name="phase-f-domain", description="test")

    result = create_security_domain(request, nautobot=fake)

    assert fake.calls == [
        ("create_security_domain", {"location": None, "name": "phase-f-domain", "description": "test"})
    ]
    assert result["security_domain"]["security_domain"] == "phase-f-domain"


def test_create_local_user_defaults_no_domain_binding():
    fake = _FakeNautobotClient()
    request = CreateLocalUserRequest(name="phase-f-user")

    create_local_user(request, nautobot=fake)

    assert fake.calls == [
        (
            "create_local_user",
            {
                "location": None,
                "name": "phase-f-user",
                "email": "",
                "first_name": "",
                "last_name": "",
                "phone": "",
                "account_status": "active",
                "security_domain": None,
                "role": None,
                "priv_type": None,
            },
        )
    ]


def test_create_local_user_passes_security_domain_and_role_through():
    fake = _FakeNautobotClient()
    request = CreateLocalUserRequest(name="phase-f-user", security_domain="phase-f-domain", role="read-all", priv_type="readPriv")

    result = create_local_user(request, nautobot=fake)

    assert fake.calls == [
        (
            "create_local_user",
            {
                "location": None,
                "name": "phase-f-user",
                "email": "",
                "first_name": "",
                "last_name": "",
                "phone": "",
                "account_status": "active",
                "security_domain": "phase-f-domain",
                "role": "read-all",
                "priv_type": "readPriv",
            },
        )
    ]
    assert result["local_user"]["local_user"] == "phase-f-user"
    assert "local_user_passwords" in result["note"]


# Ported from copilot/aci-platform-comparison (2026-09-08) -- L4-L7/PBR/
# Service Graph and VRF route-leak tool tests, genuinely new coverage.
def test_l4l7_tools_pass_tenant_intent_through():
    fake = _FakeNautobotClient()

    device = create_l4l7_device(
        CreateL4L7DeviceRequest(tenant="ACI:acme", name="fw", consumer_interface="inside", provider_interface="outside", vmm_domain="acme-vmm"),
        nautobot=fake,
    )
    graph = create_service_graph(
        CreateServiceGraphRequest(
            tenant="ACI:acme",
            name="fw-graph",
            contract="web-to-db",
            device="fw",
            consumer_logical_interface="inside",
            consumer_redirect_policy="inside-pbr",
            provider_logical_interface="outside",
            provider_redirect_policy="outside-pbr",
        ),
        nautobot=fake,
    )
    policy = create_pbr_policy(
        CreatePbrPolicyRequest(tenant="ACI:acme", name="web-pbr", destination_ip="10.0.0.10"),
        nautobot=fake,
    )
    contract = create_pbr_contract(
        CreatePbrContractRequest(tenant="ACI:acme", name="web-to-db", filter_name="tcp-filter", service_graph="fw-graph", consumer_epg="web", provider_epg="db"),
        nautobot=fake,
    )

    assert [call[0] for call in fake.calls] == ["create_l4l7_device", "create_service_graph", "create_pbr_policy", "create_pbr_contract"]
    assert device["l4l7_device"]["name"] == "fw"
    assert graph["service_graph"]["name"] == "fw-graph"
    assert policy["pbr_policy"]["name"] == "web-pbr"
    assert contract["pbr_contract"]["name"] == "web-to-db"


def test_create_one_arm_service_graph_passes_single_arm_binding():
    fake = _FakeNautobotClient()
    request = CreateOneArmServiceGraphRequest(
        tenant="ACI:acme", name="adc-graph", contract="client-to-app", device="adc", logical_interface="client", redirect_policy="adc-pbr"
    )

    result = create_one_arm_service_graph(request, nautobot=fake)

    assert fake.calls[0][0] == "create_one_arm_service_graph"
    assert fake.calls[0][1]["redirect_policy"] == "adc-pbr"
    assert result["service_graph"]["name"] == "adc-graph"


def test_create_vrf_route_leak_passes_source_and_destination():
    fake = _FakeNautobotClient()
    request = CreateVrfRouteLeakRequest(
        tenant="ACI:acme",
        name="shared-to-app",
        source_vrf="shared-vrf",
        destination_vrf="app-vrf",
        subnet="10.10.10.0/24",
        allow_l3out_advertisement=True,
    )

    result = create_vrf_route_leak(request, nautobot=fake)

    assert fake.calls == [
        (
            "create_vrf_route_leak",
            {
                "tenant": "ACI:acme",
                "name": "shared-to-app",
                "source_vrf": "shared-vrf",
                "destination_vrf": "app-vrf",
                "subnet": "10.10.10.0/24",
                "allow_l3out_advertisement": True,
                "description": "",
            },
        )
    ]
    assert result["vrf_route_leak"]["source_vrf"] == "shared-vrf"


def test_create_filter_passes_full_entry_attributes():
    fake = _FakeNautobotClient()
    request = CreateFilterRequest(
        tenant="acme",
        name="web-filter",
        entries=[
            {
                "name": "https",
                "ether_type": "ip",
                "ip_protocol": "tcp",
                "dest_from_port": "443",
                "dest_to_port": "443",
                "tcp_rules": ["est"],
                "stateful": True,
            }
        ],
    )

    result = create_filter(request, nautobot=fake)

    name, kwargs = fake.calls[0]
    assert name == "create_filter"
    entry = kwargs["entries"][0]
    assert entry["dest_from_port"] == "443"
    assert entry["tcp_rules"] == ["est"]
    assert entry["stateful"] is True
    # exclude_none must drop unset optionals rather than emitting nulls
    assert "arp_opcode" not in entry
    assert result["filter"]["filter"] == "web-filter"


def test_create_filter_entry_targets_existing_filter():
    fake = _FakeNautobotClient()
    request = CreateFilterEntryRequest(
        tenant="acme",
        filter_name="web-filter",
        entry={"name": "http", "ip_protocol": "tcp", "dest_from_port": "80", "dest_to_port": "80"},
    )

    create_filter_entry(request, nautobot=fake)

    name, kwargs = fake.calls[0]
    assert name == "create_filter_entry"
    assert kwargs["filter_name"] == "web-filter"
    assert kwargs["entry"]["name"] == "http"


def test_create_contract_subject_defaults_are_bidirectional():
    fake = _FakeNautobotClient()
    request = CreateContractSubjectRequest(
        tenant="acme",
        contract="web-ct",
        name="web-subj",
        filters=["web-filter", "icmp-filter"],
    )

    create_contract_subject(request, nautobot=fake)

    name, kwargs = fake.calls[0]
    assert name == "create_contract_subject"
    subject = kwargs["subject"]
    assert subject["filters"] == ["web-filter", "icmp-filter"]
    assert subject["apply_both_directions"] is True
    assert subject["reverse_filter_ports"] is True
    assert "priority" not in subject


def test_bind_epg_contract_passes_relation():
    fake = _FakeNautobotClient()
    request = BindEpgContractRequest(
        tenant="acme",
        application_profile="web-ap",
        epg="web-epg",
        contract="web-ct",
        relation="provided",
    )

    result = bind_epg_contract(request, nautobot=fake)

    name, kwargs = fake.calls[0]
    assert name == "bind_epg_contract"
    assert kwargs["relation"] == "provided"
    assert "provided contract 'web-ct'" in result["note"]


def test_create_pod_policy_group_defaults_to_default_rr_policy():
    fake = _FakeNautobotClient()
    request = CreatePodPolicyGroupRequest(location="Isolated Lab Site", name="Pod_PG")

    result = create_pod_policy_group(request, nautobot=fake)

    assert fake.calls == [
        (
            "create_pod_policy_group",
            {
                "location": "Isolated Lab Site",
                "name": "Pod_PG",
                "bgp_route_reflector_policy": "default",
            },
        )
    ]
    assert result["pod_policy_group"]["pod_policy_group"] == "Pod_PG"


def test_create_pod_policy_group_can_leave_rr_policy_unresolved():
    fake = _FakeNautobotClient()
    request = CreatePodPolicyGroupRequest(
        location="Isolated Lab Site", name="Pod_PG", bgp_route_reflector_policy=None
    )

    create_pod_policy_group(request, nautobot=fake)

    assert fake.calls[0][1]["bgp_route_reflector_policy"] is None


# ---------------------------------------------------------------------------
# XML-compatible access hierarchy (infraAccPortP / infraHPortS / infraPortBlk
# / infraNodeP / infraLeafS / infraNodeBlk) and DCIM fabric inventory.
#
# These eight tools shipped with no tests at all. Each handler is a thin
# pass-through -- `{"<key>": nautobot.create_X(**request.model_dump())}` --
# so what these tests actually pin down is the part that can silently break:
# the EXACT kwarg set reaching NautobotClient (a renamed or dropped schema
# field changes it), and the response key the MCP client sees. Asserting the
# whole kwargs dict rather than individual keys is deliberate: a newly-added
# schema field that nobody wired into the client shows up here as a failure
# instead of being silently ignored, which is the precise failure mode that
# left aci_application_profile orphaned in Nautobot.
# ---------------------------------------------------------------------------

def test_create_access_port_profile_passes_full_kwargs_and_returns_keyed_result():
    fake = _FakeNautobotClient()
    request = CreateAccessPortProfileRequest(
        location="Isolated Lab Site", name="LEAF101_IFP", description="Leaf 101 interface profile"
    )

    result = create_access_port_profile(request, nautobot=fake)

    assert fake.calls == [
        (
            "create_access_port_profile",
            {
                "location": "Isolated Lab Site",
                "name": "LEAF101_IFP",
                "description": "Leaf 101 interface profile",
            },
        )
    ]
    assert result["access_port_profile"]["name"] == "LEAF101_IFP"


def test_create_access_port_selector_carries_profile_and_policy_group():
    """The selector is the join between a port profile and the IPG that
    supplies its CDP/LLDP/link policies -- dropping either field would
    produce an infraHPortS with an unresolved relation."""
    fake = _FakeNautobotClient()
    request = CreateAccessPortSelectorRequest(
        location="Isolated Lab Site", name="Ext_Nexus", access_port_profile="LEAF101_IFP", policy_group="ExtL3_IPG"
    )

    result = create_access_port_selector(request, nautobot=fake)

    assert fake.calls == [
        (
            "create_access_port_selector",
            {
                "location": "Isolated Lab Site",
                "name": "Ext_Nexus",
                "access_port_profile": "LEAF101_IFP",
                "policy_group": "ExtL3_IPG",
                "selector_type": "range",
            },
        )
    ]
    assert result["access_port_selector"]["policy_group"] == "ExtL3_IPG"


def test_create_access_port_block_passes_unset_to_fields_through_as_none():
    """to_card/to_port are left as None by the schema and resolved to the
    from_* value by main.tf. This asserts the tool does NOT quietly fill
    them in -- two independent defaults for the same field is exactly how
    the generator and Terraform drift apart."""
    fake = _FakeNautobotClient()
    request = CreateAccessPortBlockRequest(
        location="Isolated Lab Site",
        access_port_profile="LEAF101_IFP",
        selector="Ext_Nexus",
        name="portblk_ext_nexus",
        from_card=1,
        from_port=4,
    )

    result = create_access_port_block(request, nautobot=fake)

    assert fake.calls == [
        (
            "create_access_port_block",
            {
                "location": "Isolated Lab Site",
                "access_port_profile": "LEAF101_IFP",
                "selector": "Ext_Nexus",
                "name": "portblk_ext_nexus",
                "from_card": 1,
                "from_port": 4,
                "to_card": None,
                "to_port": None,
            },
        )
    ]
    assert result["access_port_block"]["from_port"] == 4


def test_create_leaf_profile_passes_attached_port_profiles_through():
    fake = _FakeNautobotClient()
    request = CreateLeafProfileRequest(
        location="Isolated Lab Site", name="LEAF101_SWP", access_port_profiles=["LEAF101_IFP"]
    )

    result = create_leaf_profile(request, nautobot=fake)

    assert fake.calls == [
        (
            "create_leaf_profile",
            {
                "location": "Isolated Lab Site",
                "name": "LEAF101_SWP",
                "access_port_profiles": ["LEAF101_IFP"],
                "description": "",
            },
        )
    ]
    assert result["leaf_profile"]["access_port_profiles"] == ["LEAF101_IFP"]


def test_create_leaf_selector_passes_parent_profile_through():
    fake = _FakeNautobotClient()
    request = CreateLeafSelectorRequest(
        location="Isolated Lab Site", leaf_profile="LEAF101_SWP", name="LEAF101_Sel"
    )

    result = create_leaf_selector(request, nautobot=fake)

    assert fake.calls == [
        (
            "create_leaf_selector",
            {
                "location": "Isolated Lab Site",
                "leaf_profile": "LEAF101_SWP",
                "name": "LEAF101_Sel",
                "selector_type": "range",
            },
        )
    ]
    assert result["leaf_selector"]["leaf_profile"] == "LEAF101_SWP"


def test_create_leaf_node_block_passes_node_range_through():
    fake = _FakeNautobotClient()
    request = CreateLeafNodeBlockRequest(
        location="Isolated Lab Site",
        leaf_profile="LEAF101_SWP",
        selector="LEAF101_Sel",
        name="nodeblk_101_101",
        from_node=101,
    )

    result = create_leaf_node_block(request, nautobot=fake)

    assert fake.calls == [
        (
            "create_leaf_node_block",
            {
                "location": "Isolated Lab Site",
                "leaf_profile": "LEAF101_SWP",
                "selector": "LEAF101_Sel",
                "name": "nodeblk_101_101",
                "from_node": 101,
                "to_node": None,
            },
        )
    ]
    assert result["leaf_node_block"]["from_node"] == 101


def test_create_fabric_device_passes_lab_defaults_through():
    """create_fabric_device writes to Nautobot DCIM, not a Custom Field --
    it is what gives the generator a real node_id/pod_id to build a
    topology/pod-N/paths-M DN from. The defaults asserted here are this
    lab's conventions and reach the client verbatim."""
    fake = _FakeNautobotClient()
    request = CreateFabricDeviceRequest(name="Leaf101", node_id=101)

    result = create_fabric_device(request, nautobot=fake)

    assert fake.calls == [
        (
            "create_fabric_device",
            {
                "name": "Leaf101",
                "node_id": 101,
                "serial": "",
                "role": "leaf",
                "pod_id": 1,
                "location": None,
                "model": "Nexus 9000v",
                "description": "",
            },
        )
    ]
    assert result["device"]["node_id"] == 101


def test_create_fabric_device_passes_pod_id_and_spine_role_through():
    """pod_id reaches NautobotClient, which writes it to the `aci_pod_id`
    Custom Field. That field existed in Nautobot from the start but nothing
    could write it until 2026-09-14, so every device carried a node ID with
    no pod and the generator had to assume pod 1 -- which silently rules out
    a multi-pod fabric."""
    fake = _FakeNautobotClient()
    request = CreateFabricDeviceRequest(
        name="spine-1", node_id=1001, role="spine", pod_id=2, serial="FDO2306FG77"
    )

    result = create_fabric_device(request, nautobot=fake)

    kwargs = fake.calls[0][1]
    assert kwargs["role"] == "spine"
    assert kwargs["pod_id"] == 2
    assert kwargs["serial"] == "FDO2306FG77"
    assert result["device"]["node_id"] == 1001


def test_create_fabric_interface_defaults_to_enabled_and_keeps_slash_in_name():
    fake = _FakeNautobotClient()
    request = CreateFabricInterfaceRequest(device="Leaf101", name="Ethernet1/4")

    result = create_fabric_interface(request, nautobot=fake)

    assert fake.calls == [
        (
            "create_fabric_interface",
            {"device": "Leaf101", "name": "Ethernet1/4", "description": "", "enabled": True},
        )
    ]
    assert result["interface"]["name"] == "Ethernet1/4"


# ---------------------------------------------------------------------------
# Physical/protocol L3Out cluster dispatch.
#
# create_bgp_l3out / create_ospf_l3out are the only two tools in the whole
# ACI catalogue whose handler adds an argument the caller never supplies
# (`protocol=`). That injected value is what main.tf's
# `local.l3out_bgp_policies` / `l3out_ospf_policies` filters split on, so
# getting it wrong silently produces an L3Out with no protocol enabled --
# hence a dedicated test for each rather than one shared one.
# ---------------------------------------------------------------------------

def test_create_epg_passes_application_profile_and_bridge_domain_through():
    """An EPG is a VLAN carrying aci_application_profile and
    aci_epg_bridge_domain -- the generator exports it ONLY when both are
    set (transformer._build_application_profiles). Dropping either here
    produces a VLAN that is silently never exported as an EPG at all, with
    no error anywhere, so both are asserted explicitly."""
    fake = _FakeNautobotClient()
    request = CreateEpgRequest(
        tenant="ACI:sales",
        application_profile="eCommerce_AP",
        bridge_domain="Presales_BD",
        name="Web_EPG",
        vid=11,
    )

    result = create_epg(request, nautobot=fake)

    kwargs = fake.calls[0][1]
    assert fake.calls[0][0] == "create_epg"
    assert kwargs["application_profile"] == "eCommerce_AP"
    assert kwargs["bridge_domain"] == "Presales_BD"
    assert kwargs["vid"] == 11
    assert kwargs["subnet_scope"] == "private"
    assert result["epg"]["name"] == "Web_EPG"
    assert "ACI:sales" in result["note"]


def test_create_bgp_l3out_injects_protocol_bgp():
    fake = _FakeNautobotClient()
    request = CreateProtocolL3OutRequest(tenant="sales", name="BGP_L3Out", vrf="Presales_VRF", domain="ExtL3Dom")

    result = create_bgp_l3out(request, nautobot=fake)

    assert fake.calls == [
        (
            "create_protocol_l3out",
            {
                "protocol": "bgp",
                "tenant": "sales",
                "name": "BGP_L3Out",
                "vrf": "Presales_VRF",
                "domain": "ExtL3Dom",
                "description": "",
                "external_epgs": [],
            },
        )
    ]
    assert result["l3out"]["protocol"] == "bgp"


def test_create_ospf_l3out_injects_protocol_ospf():
    fake = _FakeNautobotClient()
    request = CreateProtocolL3OutRequest(tenant="sales", name="OSPF_L3Out", vrf="Presales_VRF", domain="ExtL3Dom")

    create_ospf_l3out(request, nautobot=fake)

    assert fake.calls[0][1]["protocol"] == "ospf"


def test_bgp_and_ospf_l3out_share_one_schema_but_never_one_protocol():
    """Both tools take CreateProtocolL3OutRequest, which carries no protocol
    field of its own -- so the only thing distinguishing them is the
    injected kwarg. This pins that the schema stays protocol-free and the
    two tools stay distinguishable."""
    assert "protocol" not in CreateProtocolL3OutRequest.model_fields

    fake = _FakeNautobotClient()
    request = CreateProtocolL3OutRequest(tenant="sales", name="L3Out", vrf="v", domain="d")
    create_bgp_l3out(request, nautobot=fake)
    create_ospf_l3out(request, nautobot=fake)

    assert [call[1]["protocol"] for call in fake.calls] == ["bgp", "ospf"]


def test_create_leaf_interface_profile_passes_node_and_pod():
    fake = _FakeNautobotClient()
    request = CreateLeafInterfaceProfileRequest(location="Isolated Lab Site", name="Leaf101_Profile", node_id=101)

    result = create_leaf_interface_profile(request, nautobot=fake)

    assert fake.calls == [
        (
            "create_leaf_interface_profile",
            {"location": "Isolated Lab Site", "name": "Leaf101_Profile", "node_id": 101, "pod_id": 1, "description": ""},
        )
    ]
    assert result["leaf_interface_profile"]["node_id"] == 101


def test_create_interface_selector_passes_port_and_policy_group():
    fake = _FakeNautobotClient()
    request = CreateInterfaceSelectorRequest(
        location="Isolated Lab Site",
        name="eth1-5",
        leaf_interface_profile="Leaf101_Profile",
        policy_group="ExtL3_IPG",
        module=1,
        port=5,
    )

    result = create_interface_selector(request, nautobot=fake)

    assert fake.calls == [
        (
            "create_interface_selector",
            {
                "location": "Isolated Lab Site",
                "name": "eth1-5",
                "leaf_interface_profile": "Leaf101_Profile",
                "policy_group": "ExtL3_IPG",
                "module": 1,
                "port": 5,
            },
        )
    ]
    assert result["interface_selector"]["port"] == 5


def test_create_static_path_binding_passes_every_path_component():
    """node_id/module/port/pod_id together render the
    topology/pod-N/paths-M/pathep-[ethX/Y] DN in main.tf. Losing any one of
    them produces a malformed DN rather than an error, so the whole set is
    asserted."""
    fake = _FakeNautobotClient()
    request = CreateStaticPathBindingRequest(
        tenant="sales",
        application_profile="eCommerce_AP",
        epg="Web_EPG",
        node_id=101,
        module=1,
        port=10,
        encap="vlan-11",
    )

    result = create_static_path_binding(request, nautobot=fake)

    assert fake.calls == [
        (
            "create_static_path_binding",
            {
                "tenant": "sales",
                "application_profile": "eCommerce_AP",
                "epg": "Web_EPG",
                "node_id": 101,
                "encap": "vlan-11",
                "path_type": "port",
                "node_id2": None,
                "module": 1,
                "port": 10,
                "policy_group": None,
                "pod_id": 1,
                "mode": "regular",
                "location": None,
            },
        )
    ]
    assert result["static_path"]["encap"] == "vlan-11"


def test_create_l3out_node_profile_and_interface_profile_dispatch():
    fake = _FakeNautobotClient()

    node_result = create_l3out_node_profile(
        CreateL3OutNodeProfileRequest(tenant="sales", l3out="BGP_L3Out", name="L101"), nautobot=fake
    )
    interface_result = create_l3out_interface_profile(
        CreateL3OutInterfaceProfileRequest(
            tenant="sales", l3out="BGP_L3Out", node_profile="L101", name="BGP_L3Out_interfaceProfile"
        ),
        nautobot=fake,
    )

    assert [call[0] for call in fake.calls] == ["create_l3out_node_profile", "create_l3out_interface_profile"]
    assert node_result["node_profile"]["nodes"] == []
    assert interface_result["interface_profile"]["node_profile"] == "L101"


def test_create_l3out_interface_passes_svi_encapsulation_through():
    fake = _FakeNautobotClient()
    request = CreateL3OutInterfaceRequest(
        tenant="sales",
        l3out="BGP_L3Out",
        node_profile="L101",
        interface_profile="BGP_L3Out_interfaceProfile",
        node_id=101,
        module=1,
        port=4,
        svi=True,
        vlan=51,
        ip="172.16.1.5/30",
    )

    result = create_l3out_interface(request, nautobot=fake)

    assert fake.calls == [
        (
            "create_l3out_interface",
            {
                "tenant": "sales",
                "l3out": "BGP_L3Out",
                "node_profile": "L101",
                "interface_profile": "BGP_L3Out_interfaceProfile",
                "node_id": 101,
                "module": 1,
                "port": 4,
                "pod_id": 1,
                "ip": "172.16.1.5/30",
                "svi": True,
                "vlan": 51,
                "mode": "regular",
                "mtu": "inherit",
            },
        )
    ]
    assert result["interface"]["svi"] is True


def test_create_bgp_peer_passes_both_as_numbers_through():
    """remote_as and local_as land on different provider attributes
    (as_number vs local_asn); swapping them is a silent, plausible bug that
    only shows up as a session that never establishes."""
    fake = _FakeNautobotClient()
    request = CreateBgpPeerRequest(
        tenant="sales",
        l3out="BGP_L3Out",
        node_profile="L101",
        interface_profile="BGP_L3Out_interfaceProfile",
        interface_key="L101/BGP_L3Out_interfaceProfile",
        ip="172.16.1.6",
        remote_as=65002,
        local_as=65003,
    )

    result = create_bgp_peer(request, nautobot=fake)

    kwargs = fake.calls[0][1]
    assert kwargs["remote_as"] == 65002
    assert kwargs["local_as"] == 65003
    assert kwargs["interface_key"] == "L101/BGP_L3Out_interfaceProfile"
    assert result["bgp_peer"]["ip"] == "172.16.1.6"


def test_create_ospf_interface_passes_interface_key_through_verbatim():
    """interface_key is an undocumented, unvalidated string contract: main.tf
    resolves it as "<tenant>/<l3out>/<interface_key>" against
    aci_logical_interface_profile's keys, so it must be
    "<node_profile>/<interface_profile>". Asserting it survives verbatim is
    the only guard that exists today -- see the audit's F-09."""
    fake = _FakeNautobotClient()
    request = CreateOspfInterfaceRequest(
        tenant="sales", l3out="OSPF_L3Out", interface_key="OSPF_NP/OSPF_IP", policy="OSPF_p2p"
    )

    result = create_ospf_interface(request, nautobot=fake)

    assert fake.calls[0][1]["interface_key"] == "OSPF_NP/OSPF_IP"
    assert result["ospf_interface"]["policy"] == "OSPF_p2p"


def test_create_ospf_interface_policy_returns_a_note_and_never_a_raw_key():
    fake = _FakeNautobotClient()
    request = CreateOspfInterfacePolicyRequest(
        tenant="sales",
        name="OSPF_p2p",
        network_type="point-to-point",
        authentication_type="md5",
        authentication_secret_ref="vault/aci/ospf/p2p",
        authentication_key_id=1,
    )

    result = create_ospf_interface_policy(request, nautobot=fake)

    kwargs = fake.calls[0][1]
    assert kwargs["authentication_secret_ref"] == "vault/aci/ospf/p2p"
    assert not any("key" == k or k.endswith("_key") for k in kwargs)
    assert "OSPF_p2p" in result["note"]
    assert "sales" in result["note"]


# ---------------------------------------------------------------------------
# L4-L7 / PBR gap closure dispatch (2026-09-15).
# ---------------------------------------------------------------------------

def test_create_l4l7_device_passes_trunking_and_promiscuous_mode():
    """Terraform has always had `trunking`/`promiscuous_mode` lookups on
    aci_l4_l7_device, but nothing could set them -- no schema field, no
    client argument -- so both always resolved to null. This pins the whole
    chain now that it exists."""
    fake = _FakeNautobotClient()
    request = CreateL4L7DeviceRequest(
        tenant="finance", name="fw", consumer_interface="inside", provider_interface="outside",
        vmm_domain="finance-vmm", trunking=True, promiscuous_mode=True,
    )

    create_l4l7_device(request, nautobot=fake)

    kwargs = fake.calls[0][1]
    assert kwargs["trunking"] is True
    assert kwargs["promiscuous_mode"] is True


def test_create_pbr_policy_drops_the_shorthand_fields_before_the_client():
    """The schema normalises destination_ip into `destinations`; the handler
    must then drop the shorthand so the client sees exactly one destination
    shape rather than having to reconcile two."""
    fake = _FakeNautobotClient()
    request = CreatePbrPolicyRequest(tenant="finance", name="web-pbr", destination_ip="10.0.0.10")

    create_pbr_policy(request, nautobot=fake)

    kwargs = fake.calls[0][1]
    assert "destination_ip" not in kwargs
    assert "destination_mac" not in kwargs
    assert kwargs["destinations"] == [{
        "ip": "10.0.0.10", "mac": None, "second_ip": None, "dest_name": None,
        "pod_id": None, "health_group": None, "description": "",
    }]


def test_create_pbr_policy_warns_when_no_destination_is_health_tracked():
    """An untracked destination keeps receiving redirected traffic after it
    dies -- a silent black hole. The tool cannot refuse (untracked PBR is
    legal) so it says so loudly in the response the agent reads back."""
    fake = _FakeNautobotClient()
    request = CreatePbrPolicyRequest(tenant="finance", name="web-pbr", destination_ip="10.0.0.10")

    result = create_pbr_policy(request, nautobot=fake)

    assert "WARNING" in result["note"]
    assert "health group" in result["note"]


def test_create_pbr_policy_does_not_warn_when_destinations_are_tracked():
    fake = _FakeNautobotClient()
    request = CreatePbrPolicyRequest(
        tenant="finance", name="web-pbr",
        destinations=[PbrDestinationSpec(ip="10.0.0.10", health_group="fw-hg")],
    )

    result = create_pbr_policy(request, nautobot=fake)

    assert "WARNING" not in result["note"]
    assert "1 destination(s)" in result["note"]


def test_create_pbr_policy_passes_thresholds_and_sla_reference():
    fake = _FakeNautobotClient()
    request = CreatePbrPolicyRequest(
        tenant="finance", name="web-pbr",
        destinations=[PbrDestinationSpec(ip="10.0.0.10", health_group="fw-hg")],
        ip_sla_policy="fw-icmp", threshold_enable=True,
        min_threshold_percent=20, max_threshold_percent=80, threshold_down_action="bypass",
        hashing_algorithm="sip-dip-prototype",
    )

    create_pbr_policy(request, nautobot=fake)

    kwargs = fake.calls[0][1]
    assert kwargs["ip_sla_policy"] == "fw-icmp"
    assert kwargs["threshold_enable"] is True
    assert (kwargs["min_threshold_percent"], kwargs["max_threshold_percent"]) == (20, 80)
    assert kwargs["hashing_algorithm"] == "sip-dip-prototype"


def test_create_pbr_health_group_dispatch():
    fake = _FakeNautobotClient()
    request = CreatePbrHealthGroupRequest(tenant="finance", name="fw-hg")

    result = create_pbr_health_group(request, nautobot=fake)

    assert fake.calls == [("create_pbr_health_group", {"tenant": "finance", "name": "fw-hg", "description": ""})]
    assert "fw-hg" in result["note"]


def test_create_ip_sla_policy_dispatch_passes_probe_settings():
    fake = _FakeNautobotClient()
    request = CreateIpSlaPolicyRequest(
        tenant="finance", name="fw-tcp", sla_type="tcp", port=443, frequency=5, detect_multiplier=3
    )

    result = create_ip_sla_policy(request, nautobot=fake)

    kwargs = fake.calls[0][1]
    assert kwargs["sla_type"] == "tcp"
    assert kwargs["port"] == 443
    assert kwargs["detect_multiplier"] == 3
    assert "tcp" in result["note"]


def test_create_vmm_domain_without_a_controller_passes_none_through():
    """A VMM domain with no controller is the only way to get an L4-L7
    VIRTUAL device visible in APIC when there is no vCenter to talk to
    (live-verified 2026-09-15 against the lab APIC: the domain forms, and
    vnsRsALDevToDomP reaches state=formed). The tool must carry the absent
    controller through as None rather than substituting a placeholder."""
    fake = _FakeNautobotClient()
    request = CreateVmmDomainRequest(name="vCenter_VMM", vlan_pool="vCenter_VMM_Pool")

    create_vmm_domain(request, nautobot=fake)

    _, kwargs = fake.calls[0]
    assert kwargs["controller_name"] is None
    assert kwargs["host_or_ip"] is None
    assert kwargs["root_cont_name"] is None
    assert kwargs["credential_name"] is None
    assert kwargs["vlan_pool"] == "vCenter_VMM_Pool"


def test_create_concrete_device_passes_interfaces_through_as_dicts():
    """The handler must flatten the nested ConcreteInterfaceSpec models --
    the client writes them straight into a JSON Custom Field, and a Pydantic
    model is not JSON-serialisable."""
    fake = _FakeNautobotClient()
    request = CreateConcreteDeviceRequest(
        tenant="ACI:acme", device="FW", name="ASAv_cdev",
        vm_name="ASAv-1", vmm_domain="vCenter_VMM", vmm_controller="vCenter",
        interfaces=[
            {"name": "cif1", "logical_interface": "db_int", "vnic_name": "Network adapter 2"},
            {"name": "cif2", "logical_interface": "backup_int", "vnic_name": "Network adapter 3"},
        ],
    )

    result = create_concrete_device(request, nautobot=fake)

    name, kwargs = fake.calls[0]
    assert name == "create_concrete_device"
    assert kwargs["device"] == "FW"
    assert kwargs["vm_name"] == "ASAv-1"
    assert all(isinstance(i, dict) for i in kwargs["interfaces"])
    assert kwargs["interfaces"][0]["vnic_name"] == "Network adapter 2"
    assert "cif1->db_int" in result["note"]


def test_create_concrete_device_note_warns_about_vcenter_resolution():
    """A VIRTUAL concrete device silently stays invalid if the VM or vNIC
    names do not match vCenter, so the tool says so rather than reporting
    plain success."""
    fake = _FakeNautobotClient()
    request = CreateConcreteDeviceRequest(
        tenant="ACI:acme", device="FW", name="ASAv_cdev",
        vm_name="ASAv-1", vmm_domain="vCenter_VMM", vmm_controller="vCenter",
        interfaces=[{"name": "cif1", "logical_interface": "db_int", "vnic_name": "Network adapter 2"}],
    )

    note = create_concrete_device(request, nautobot=fake)["note"]

    assert "ASAv-1" in note and "vCenter" in note
    assert "must match what vCenter reports" in note


def test_create_physical_concrete_device_note_warns_about_unformed_paths():
    fake = _FakeNautobotClient()
    request = CreateConcreteDeviceRequest(
        tenant="ACI:acme", device="FW", name="fw1", device_type="PHYSICAL",
        interfaces=[{"name": "eth1", "logical_interface": "consumer", "node_id": 101, "port": 30}],
    )

    note = create_concrete_device(request, nautobot=fake)["note"]

    assert "unformed" in note


def test_create_nd_interface_policy_splits_identity_from_attributes():
    """tenant/name are positional identity for the client; everything else is
    a policy attribute passed through as kwargs."""
    fake = _FakeNautobotClient()
    request = CreateNdInterfacePolicyRequest(tenant="ACI:acme", name="ND_Pol", hop_limit=64, mtu=1500)

    create_nd_interface_policy(request, nautobot=fake)

    name, kwargs = fake.calls[0]
    assert name == "create_nd_interface_policy"
    assert kwargs["tenant"] == "ACI:acme" and kwargs["name"] == "ND_Pol"
    assert kwargs["hop_limit"] == 64 and kwargs["mtu"] == 1500


def test_create_dpp_policy_passes_units_alongside_values():
    fake = _FakeNautobotClient()
    request = CreateDppPolicyRequest(tenant="ACI:acme", name="In", rate=100, rate_unit="mega")

    create_dpp_policy(request, nautobot=fake)

    _, kwargs = fake.calls[0]
    assert kwargs["rate"] == 100 and kwargs["rate_unit"] == "mega"


def test_create_pim_interface_policy_never_forwards_an_auth_key():
    fake = _FakeNautobotClient()
    request = CreatePimInterfacePolicyRequest(tenant="ACI:acme", name="PIM", auth_type="ah-md5")

    create_pim_interface_policy(request, nautobot=fake)

    _, kwargs = fake.calls[0]
    assert kwargs["auth_type"] == "ah-md5"
    assert not [k for k in kwargs if "key" in k.lower()]


def test_create_igmp_interface_policy_passes_fields_through():
    fake = _FakeNautobotClient()
    request = CreateIgmpInterfacePolicyRequest(tenant="ACI:acme", name="IGMP", version="v3")

    create_igmp_interface_policy(request, nautobot=fake)

    _, kwargs = fake.calls[0]
    assert kwargs["version"] == "v3"


def test_create_custom_qos_policy_passes_maps_through():
    fake = _FakeNautobotClient()
    request = CreateCustomQosPolicyRequest(
        tenant="ACI:acme", name="CQos",
        dscp_to_priority_maps=[{"from": "EF", "to": "EF", "priority": "level1"}],
    )

    create_custom_qos_policy(request, nautobot=fake)

    _, kwargs = fake.calls[0]
    assert kwargs["dscp_to_priority_maps"][0]["priority"] == "level1"


def test_bind_policies_reports_what_it_bound_and_warns_about_validation():
    fake = _FakeNautobotClient()
    request = BindL3OutInterfaceProfilePoliciesRequest(
        tenant="ACI:acme", l3out="Edge", node_profile="NP", interface_profile="IP",
        nd_interface_policy="ND_Pol", qos_priority="level3",
    )

    result = bind_l3out_interface_profile_policies(request, nautobot=fake)

    _, kwargs = fake.calls[0]
    assert kwargs["interface_profile"] == "IP"
    assert kwargs["nd_interface_policy"] == "ND_Pol"
    assert "nd_interface_policy=ND_Pol" in result["note"]
    assert "apply time" in result["note"], "the note must say the provider only catches this late"


def test_create_match_rule_flattens_prefix_models():
    """Prefixes go straight into a JSON Custom Field, so the nested Pydantic
    models must be dicts by the time they reach the client."""
    fake = _FakeNautobotClient()
    request = CreateMatchRuleRequest(
        tenant="ACI:acme", name="match-permit-prefix-out",
        prefixes=[{"ip": "172.16.200.200/32"}],
    )

    result = create_match_rule(request, nautobot=fake)

    _, kwargs = fake.calls[0]
    assert all(isinstance(p, dict) for p in kwargs["prefixes"])
    assert kwargs["prefixes"][0]["ip"] == "172.16.200.200/32"
    assert "172.16.200.200/32" in result["note"]


def test_create_route_control_profile_warns_a_custom_name_is_inert():
    """A custom-named map does nothing until bound. Saying so in the response
    is the difference between a working lab and a silent no-op."""
    fake = _FakeNautobotClient()
    request = CreateRouteControlProfileRequest(
        tenant="ACI:acme", l3out="OSPF_L3Out", name="Uni-Route-Profile-OUT",
        contexts=[{"name": "permit-explicit", "order": 0, "action": "permit",
                   "match_rule": "m1"}],
    )

    note = create_route_control_profile(request, nautobot=fake)["note"]

    assert "does nothing until it is referenced" in note
    assert "0:permit-explicit(permit)" in note
    assert "implicit deny" in note


def test_create_route_control_profile_does_not_warn_for_default_export():
    """default-export applies to the L3Out on its own, so the warning would be
    wrong there."""
    fake = _FakeNautobotClient()
    request = CreateRouteControlProfileRequest(
        tenant="ACI:acme", l3out="OSPF_L3Out", name="default-export",
        contexts=[{"name": "permit-explicit", "order": 0, "action": "permit"}],
    )

    note = create_route_control_profile(request, nautobot=fake)["note"]

    assert "does nothing until it is referenced" not in note


def test_route_map_contexts_are_reported_in_evaluation_order():
    """The note sorts by order, not by the order they were supplied in."""
    fake = _FakeNautobotClient()
    request = CreateRouteControlProfileRequest(
        tenant="ACI:acme", l3out="OSPF_L3Out", name="rm",
        contexts=[{"name": "deny-b", "order": 1, "action": "deny"},
                  {"name": "permit-a", "order": 0, "action": "permit"}],
    )

    note = create_route_control_profile(request, nautobot=fake)["note"]

    assert note.index("0:permit-a") < note.index("1:deny-b")


def test_bind_route_map_passes_direction_through():
    fake = _FakeNautobotClient()
    request = BindExternalEpgRouteControlProfileRequest(
        tenant="ACI:acme", l3out="OSPF_L3Out", external_epg="Cat_ExtNet",
        route_control_profile="Uni-Route-Profile-OUT", direction="export",
    )

    bind_external_epg_route_control_profile(request, nautobot=fake)

    _, kwargs = fake.calls[0]
    assert kwargs["direction"] == "export"
    assert kwargs["route_control_profile"] == "Uni-Route-Profile-OUT"


def test_subnet_scope_change_reports_both_sides():
    """Which flags were removed matters as much as which were set -- dropping
    export-rtctrl is the whole point of the operation."""
    fake = _FakeNautobotClient()
    request = SetExternalEpgSubnetScopeRequest(
        tenant="ACI:acme", l3out="OSPF_L3Out", external_epg="Cat_ExtNet",
        ip="172.16.200.200/32", scope=["import-security"],
    )

    note = set_external_epg_subnet_scope(request, nautobot=fake)["note"]

    assert "export-rtctrl" in note and "import-security" in note


def test_bind_external_epg_contract_reports_both_directions():
    fake = _FakeNautobotClient()
    request = BindExternalEpgContractRequest(
        tenant="t", l3out="o", external_epg="Cat_ExtNet", consumed_contracts=["FileServices_Ct"]
    )

    note = bind_external_epg_contract(request, nautobot=fake)["note"]

    assert "consumes FileServices_Ct" in note


def test_add_match_rule_prefix_splits_identity_from_the_prefix():
    fake = _FakeNautobotClient()
    request = AddMatchRulePrefixRequest(
        tenant="t", match_rule="deny-prefix-out", ip="172.16.199.199/32"
    )

    add_match_rule_prefix(request, nautobot=fake)

    _, kwargs = fake.calls[0]
    assert kwargs["match_rule"] == "deny-prefix-out"
    assert kwargs["ip"] == "172.16.199.199/32"
    assert "tenant" in kwargs


def test_add_external_epg_subnet_reports_the_scope():
    fake = _FakeNautobotClient()
    request = AddExternalEpgSubnetRequest(
        tenant="t", l3out="o", external_epg="Nexus_ExtNet", ip="172.16.199.199/32"
    )

    note = add_external_epg_subnet(request, nautobot=fake)["note"]

    assert "import-security" in note


def test_create_l3_domain_warns_when_no_vlan_pool_is_bound():
    """An L3Out encap outside every pool is invalid on real hardware even
    though this simulator accepts it."""
    fake = _FakeNautobotClient()

    note = create_l3_domain(CreateL3DomainRequest(name="ExtL3Dom"), nautobot=fake)["note"]

    assert "no VLAN pool bound" in note


def test_create_l3_domain_does_not_warn_when_a_pool_is_bound():
    fake = _FakeNautobotClient()

    note = create_l3_domain(
        CreateL3DomainRequest(name="ExtL3Dom", vlan_pool="ExtL3_Pool"), nautobot=fake
    )["note"]

    assert "WARNING" not in note


# ---------------------------------------------------------------------------
# Read / update / delete tools (2026-10-12), plus create_contract and
# create_l3out, which had no dispatch test until this change.
# ---------------------------------------------------------------------------

from mcp_server.schemas.aci import CreateContractRequest, CreateL3OutRequest  # noqa: E402
from mcp_server.schemas.aci_lifecycle import (  # noqa: E402
    DeleteFabricObjectRequest,
    DeleteTenantObjectRequest,
    DeleteTenantRequest,
    GetFabricIntentRequest,
    GetGeneratedIntentRequest,
    GetTenantIntentRequest,
    ListAciTenantsRequest,
    UnbindEpgContractRequest,
    UnbindEpgDomainRequest,
    UpdateBridgeDomainRequest,
    UpdateEpgRequest,
    UpdateVrfRequest,
    AddBridgeDomainSubnetRequest,
    RemoveBridgeDomainSubnetRequest,
)
from mcp_server.tools.aci import create_contract, create_l3out  # noqa: E402
from mcp_server.tools.aci_lifecycle import (  # noqa: E402
    add_bridge_domain_subnet,
    remove_bridge_domain_subnet,
    delete_fabric_object,
    delete_tenant,
    delete_tenant_object,
    get_fabric_intent,
    get_generated_intent,
    get_tenant_intent,
    list_aci_tenants,
    unbind_epg_contract,
    unbind_epg_domain,
    update_bridge_domain,
    update_epg,
    update_vrf,
)


class _Recorder:
    """Records any client method called on it and echoes the kwargs back."""

    def __init__(self, returns=None):
        self.calls: list[tuple[str, dict]] = []
        self._returns = returns or {}

    def __getattr__(self, name):
        def _method(*args, **kwargs):
            self.calls.append((name, kwargs if not args else {"args": args, **kwargs}))
            return self._returns.get(name, dict(kwargs))
        return _method

    @property
    def marks(self):
        """(tenant, tool) of every mark_tenant_changed call (tenant_signal.py)."""
        return [c[1]["args"] for c in self.calls if c[0] == "mark_tenant_changed"]

    @property
    def writes(self):
        return [c for c in self.calls if c[0] != "mark_tenant_changed"]


def test_create_contract_passes_every_field_through():
    fake = _Recorder()
    result = create_contract(CreateContractRequest(tenant="ACI:acme", name="web-ct", filter_name="web-flt"),
                             nautobot=fake)
    assert fake.calls == [("create_contract", {
        "tenant": "ACI:acme", "name": "web-ct", "filter_name": "web-flt", "scope": "context",
        "ether_type": "ip", "ip_protocol": "unspecified", "description": "", "subject_name": None,
    })]
    assert "web-ct" in result["note"]


def test_create_contract_passes_a_named_first_subject_through():
    fake = _Recorder()
    create_contract(CreateContractRequest(tenant="ACI:acme", name="web-ct", filter_name="any-flt",
                                          subject_name="Permit_Direct"), nautobot=fake)
    assert fake.calls[0][1]["subject_name"] == "Permit_Direct"


def test_create_l3out_passes_every_field_through():
    fake = _Recorder()
    create_l3out(CreateL3OutRequest(tenant="ACI:acme", vrf="prod", name="wan", external_epg_name="any"),
                 nautobot=fake)
    assert fake.calls[0][0] == "create_l3out"
    assert fake.calls[0][1]["external_epg_name"] == "any"
    assert fake.calls[0][1]["subnet"] == "0.0.0.0/0"


def test_list_aci_tenants_returns_a_count():
    fake = _Recorder(returns={"list_aci_tenants": [{"name": "ACI:a"}, {"name": "ACI:b"}]})
    result = list_aci_tenants(ListAciTenantsRequest(), nautobot=fake)
    assert result["count"] == 2
    assert fake.calls == [("list_aci_tenants", {})]


def test_get_tenant_intent_dispatches_the_tenant():
    fake = _Recorder()
    get_tenant_intent(GetTenantIntentRequest(tenant="ACI:sales"), nautobot=fake)
    assert fake.calls == [("get_tenant_intent", {"args": ("ACI:sales",)})]


def test_get_fabric_intent_passes_an_unset_location_through_for_auto_resolution():
    fake = _Recorder()
    get_fabric_intent(GetFabricIntentRequest(), nautobot=fake)
    assert fake.calls == [("get_fabric_intent", {"args": (None,)})]


_GENERATED_YAML = """\
apic:
  tenants:
  - name: sales
    vrfs:
    - name: Presales_VRF
  - name: finance
"""


class _GeneratedGitLab:
    def __init__(self, jobs, artifact=None, repo_file=None):
        self._jobs, self._artifact, self._repo_file = jobs, artifact, repo_file
        self.calls: list[tuple] = []

    def pipeline(self, pipeline_id, domain=None):
        assert domain == "aci", "an ACI tool must read the ACI run, not an EVPN one"
        return {"id": pipeline_id, "ref": "main", "status": "failed"}

    def latest_run_pipeline(self, domain=None):
        assert domain == "aci", "an ACI tool must read the ACI run, not an EVPN one"
        return {"id": 60, "ref": "main", "status": "failed"}

    def pipeline_jobs(self, pipeline_id):
        return self._jobs

    def job_artifact_file(self, job_id, path):
        self.calls.append(("job_artifact_file", job_id, path))
        return self._artifact

    def repository_file(self, path, ref):
        self.calls.append(("repository_file", path, ref))
        return self._repo_file


def test_get_generated_intent_reads_the_artifact_terraform_consumed():
    """An "ACI:" prefixed Nautobot name must find the bare name the generator writes."""
    gitlab = _GeneratedGitLab([{"id": 989, "name": "generate_nac", "status": "success"}], artifact=_GENERATED_YAML)

    result = get_generated_intent(GetGeneratedIntentRequest(tenant="ACI:sales", pipeline_id=60), gitlab=gitlab)

    assert gitlab.calls == [("job_artifact_file", 989, "platform/netascode/aci/tenants.yaml")]
    assert result["tenant_present"] is True
    assert result["intent"]["vrfs"] == [{"name": "Presales_VRF"}]
    assert result["tenants_in_file"] == ["sales", "finance"]
    assert "warning" not in result


def test_get_generated_intent_falls_back_to_the_repository_and_says_so():
    """The committed copy can predate the run, so the fallback must be flagged."""
    gitlab = _GeneratedGitLab([{"id": 989, "name": "generate_nac", "status": "failed"}], repo_file=_GENERATED_YAML)

    result = get_generated_intent(GetGeneratedIntentRequest(tenant="sales"), gitlab=gitlab)

    assert gitlab.calls == [("repository_file", "platform/netascode/aci/tenants.yaml", "main")]
    assert "may differ" in result["warning"]


def test_get_generated_intent_reports_a_tenant_the_generator_did_not_emit():
    gitlab = _GeneratedGitLab([{"id": 989, "name": "generate_nac", "status": "success"}], artifact=_GENERATED_YAML)

    result = get_generated_intent(GetGeneratedIntentRequest(tenant="ACI:hr", pipeline_id=60), gitlab=gitlab)

    assert result["tenant_present"] is False
    assert result["intent"] is None


def test_update_vrf_passes_only_what_the_request_holds():
    fake = _Recorder()
    result = update_vrf(UpdateVrfRequest(tenant="t", name="prod", policy_control_enforcement_mode="unenforced"),
                        nautobot=fake)
    assert fake.calls == [("update_vrf", {
        "tenant": "t", "name": "prod", "description": None, "ip_data_plane_learning": None,
        "policy_control_enforcement_direction": None, "policy_control_enforcement_mode": "unenforced",
        "preferred_group": None, "bgp_timers_policy": None, "ospf_timers_policy": None, "route_tag_policy": None,
    })]
    assert "does NOT fire the tenant webhook" in result["deploy"]


def test_update_vrf_passes_the_preferred_group():
    """2026-10-15, closes NS-01: the VRF's vzAny preferred-group switch."""
    fake = _Recorder()
    update_vrf(UpdateVrfRequest(tenant="t", name="prod", preferred_group=True), nautobot=fake)
    assert fake.calls[0][1]["preferred_group"] is True


def test_update_bridge_domain_passes_attributes_as_keywords():
    fake = _Recorder()
    update_bridge_domain(UpdateBridgeDomainRequest(tenant="t", name="bd", arp_flooding=True, subnet_scope="public"),
                         nautobot=fake)
    name, kwargs = fake.calls[0]
    assert name == "update_bridge_domain"
    assert kwargs["arp_flooding"] is True
    assert kwargs["subnet_scope"] == "public"
    assert kwargs["mac"] is None  # unset stays unset, the client skips it


def test_update_bridge_domain_passes_ip_data_plane_learning():
    fake = _Recorder()
    update_bridge_domain(UpdateBridgeDomainRequest(tenant="t", name="bd", ip_data_plane_learning="disabled"),
                         nautobot=fake)
    assert fake.calls[0][1]["ip_data_plane_learning"] == "disabled"


def test_update_bridge_domain_warns_about_a_public_subnet_with_no_l3out():
    fake = _Recorder()
    result = update_bridge_domain(UpdateBridgeDomainRequest(tenant="t", name="bd", subnet_scope="public", l3outs=[]),
                                  nautobot=fake)
    assert "never advertised" in result["deploy"]


def test_update_epg_dispatch():
    fake = _Recorder()
    update_epg(UpdateEpgRequest(tenant="t", application_profile="ap", name="web", bridge_domain="bd2"), nautobot=fake)
    assert fake.calls == [("update_epg", {
        "tenant": "t", "application_profile": "ap", "name": "web",
        "bridge_domain": "bd2", "description": None, "preferred_group_member": None,
    })]


def test_delete_tenant_object_dispatch():
    fake = _Recorder()
    delete_tenant_object(DeleteTenantObjectRequest(tenant="t", kind="route_control_profile", name="m", l3out="wan"),
                         nautobot=fake)
    assert fake.calls == [("delete_tenant_object", {
        "tenant": "t", "kind": "route_control_profile", "name": "m", "application_profile": None, "l3out": "wan",
    })]


def test_delete_fabric_object_dispatch():
    fake = _Recorder()
    delete_fabric_object(DeleteFabricObjectRequest(kind="vlan_pool", name="pool1"), nautobot=fake)
    assert fake.calls == [("delete_fabric_object", {"kind": "vlan_pool", "name": "pool1", "location": None})]


def test_unbind_epg_contract_dispatch():
    fake = _Recorder()
    unbind_epg_contract(UnbindEpgContractRequest(tenant="t", application_profile="ap", epg="web", contract="c",
                                                 relation="consumed"), nautobot=fake)
    assert fake.calls[0] == ("unbind_epg_contract", {
        "tenant": "t", "application_profile": "ap", "epg": "web", "contract": "c", "relation": "consumed"})


def test_unbind_epg_domain_dispatch():
    fake = _Recorder()
    unbind_epg_domain(UnbindEpgDomainRequest(tenant="t", application_profile="ap", epg="web", domain="vmm1",
                                             domain_type="vmm"), nautobot=fake)
    assert fake.calls[0] == ("unbind_epg_domain", {
        "tenant": "t", "application_profile": "ap", "epg": "web", "domain": "vmm1", "domain_type": "vmm"})


def test_delete_tenant_dispatches_only_the_name_not_the_confirmation():
    fake = _Recorder()
    delete_tenant(DeleteTenantRequest(name="ACI:old", confirm="ACI:old"), nautobot=fake)
    assert fake.calls == [("delete_tenant", {"args": ("ACI:old",)})]



# ---------------------------------------------------------------------------
# Port-channel / vPC / node management tools (2026-10-12).
# ---------------------------------------------------------------------------

import pytest  # noqa: E402

from mcp_server.schemas.aci_access import (  # noqa: E402
    CreateInbandMgmtEpgRequest,
    CreateLacpPolicyRequest,
    CreateNodeMgmtAddressRequest,
    CreatePcVpcPolicyGroupRequest,
    CreateVpcDomainPolicyRequest,
    CreateVpcDomainRequest,
    DeleteNodeMgmtAddressRequest,
    UnbindEpgStaticPathRequest,
    UpdateInbandMgmtEpgRequest,
    UpdateLacpPolicyRequest,
    UpdateNodeMgmtAddressRequest,
    UpdatePcVpcPolicyGroupRequest,
    UpdateVpcDomainPolicyRequest,
    UpdateVpcDomainRequest,
)
from mcp_server.tools.aci_access import (  # noqa: E402
    create_inband_mgmt_epg,
    create_lacp_policy,
    create_node_mgmt_address,
    create_pc_vpc_policy_group,
    create_vpc_domain,
    create_vpc_domain_policy,
    delete_node_mgmt_address,
    unbind_epg_static_path,
    update_inband_mgmt_epg,
    update_lacp_policy,
    update_node_mgmt_address,
    update_pc_vpc_policy_group,
    update_vpc_domain,
    update_vpc_domain_policy,
)


@pytest.mark.parametrize("tool,request_obj,method,expected_args", [
    (create_lacp_policy, CreateLacpPolicyRequest(name="L", mode="passive", max_links=4),
     "create_lacp_policy", (None, "L", "passive", None, 4, None)),
    (create_vpc_domain, CreateVpcDomainRequest(name="v", domain_id=10, node1=101, node2=102),
     "create_vpc_domain", (None, "v", 10, 101, 102, None)),
    (create_vpc_domain, CreateVpcDomainRequest(name="v", domain_id=10, node1=101, node2=102,
                                               vpc_domain_policy="vPC_Dead_300"),
     "create_vpc_domain", (None, "v", 10, 101, 102, "vPC_Dead_300")),
    (update_vpc_domain, UpdateVpcDomainRequest(name="v", domain_id=20),
     "update_vpc_domain", (None, "v", 20, None, None, None)),
    (update_vpc_domain, UpdateVpcDomainRequest(name="v", vpc_domain_policy="default"),
     "update_vpc_domain", (None, "v", None, None, None, "default")),
    (create_vpc_domain_policy, CreateVpcDomainPolicyRequest(name="vPC_Dead_300", peer_dead_interval=300),
     "create_vpc_domain_policy", (None, "vPC_Dead_300", 300, "")),
    (update_vpc_domain_policy, UpdateVpcDomainPolicyRequest(name="vPC_Dead_300", peer_dead_interval=400),
     "update_vpc_domain_policy", (None, "vPC_Dead_300", 400, None)),
    (create_pc_vpc_policy_group, CreatePcVpcPolicyGroupRequest(name="G", bundle_type="vpc", aep="A", lacp_policy="L"),
     "create_pc_vpc_policy_group", (None, "G", "vpc", "A", "L", "", None, None)),
    (create_pc_vpc_policy_group, CreatePcVpcPolicyGroupRequest(name="G", bundle_type="vpc", aep="A",
                                                               lacp_policy="system-static-on", cdp_policy="Enable_CDP",
                                                               lldp_policy="Enable_LLDP"),
     "create_pc_vpc_policy_group", (None, "G", "vpc", "A", "system-static-on", "", "Enable_CDP", "Enable_LLDP")),
    (update_pc_vpc_policy_group, UpdatePcVpcPolicyGroupRequest(name="G", aep="A2"),
     "update_pc_vpc_policy_group", (None, "G", "A2", None, None, None, None)),
    (update_pc_vpc_policy_group, UpdatePcVpcPolicyGroupRequest(name="G", cdp_policy="Enable_CDP", lldp_policy="default"),
     "update_pc_vpc_policy_group", (None, "G", None, None, None, "Enable_CDP", "default")),
    (create_inband_mgmt_epg, CreateInbandMgmtEpgRequest(name="inb", encap_vlan=99),
     "create_inband_mgmt_epg", (None, "inb", 99, "inb")),
    (update_inband_mgmt_epg, UpdateInbandMgmtEpgRequest(name="inb", encap_vlan=100),
     "update_inband_mgmt_epg", (None, "inb", 100, None)),
    (create_node_mgmt_address, CreateNodeMgmtAddressRequest(node="101", type="out_of_band",
                                                            address="10.48.0.101/24", gateway="10.48.0.1"),
     "create_node_mgmt_address", ("101", "out_of_band", "10.48.0.101/24", "10.48.0.1", None, None)),
    (update_node_mgmt_address, UpdateNodeMgmtAddressRequest(node="101", type="out_of_band", gateway="10.48.0.254"),
     "update_node_mgmt_address", ("101", "out_of_band", None, "10.48.0.254", None, None)),
    (delete_node_mgmt_address, DeleteNodeMgmtAddressRequest(node="leaf101", type="out_of_band"),
     "delete_node_mgmt_address", ("leaf101", "out_of_band")),
])
def test_access_tool_dispatch(tool, request_obj, method, expected_args):
    fake = _Recorder()
    tool(request_obj, nautobot=fake)
    assert fake.calls == [(method, {"args": expected_args})]


def test_update_lacp_policy_dispatch():
    fake = _Recorder()
    update_lacp_policy(UpdateLacpPolicyRequest(name="L", mode="active"), nautobot=fake)
    assert fake.calls == [("update_lacp_policy", {"args": (None, "L"), "mode": "active", "min_links": None,
                                                  "max_links": None, "controls": None})]


def test_unbind_epg_static_path_dispatches_the_path_identity():
    fake = _Recorder()
    unbind_epg_static_path(UnbindEpgStaticPathRequest(tenant="t", application_profile="ap", epg="e", node_id=101,
                                                      path_type="port_channel", policy_group="PC1"), nautobot=fake)
    assert fake.calls == [("unbind_epg_static_path", {"args": ("t", "ap", "e", {
        "path_type": "port_channel", "pod_id": 1, "node_id": 101, "policy_group": "PC1"})})]



# ---------------------------------------------------------------------------
# Fabric-wide policy tools (2026-10-13).
# ---------------------------------------------------------------------------

from mcp_server.schemas.aci_fabric import (  # noqa: E402
    CreateDnsDomainRequest,
    CreateDnsServerRequest,
    CreateNtpServerRequest,
    CreateSnmpCommunityRequest,
    DeleteDnsDomainRequest,
    DeleteDnsServerRequest,
    DeleteNtpServerRequest,
    DeleteSnmpCommunityRequest,
    ResetFabricPolicyRequest,
    SetCoopPolicyRequest,
    SetFaultLifecyclePolicyRequest,
    SetIsisPolicyRequest,
    SetNtpPolicyRequest,
    SetSnmpPolicyRequest,
    SetSyslogMessagePolicyRequest,
    SetSyslogRateLimitRequest,
    UpdateDnsDomainRequest,
    UpdateDnsServerRequest,
    UpdateNtpServerRequest,
)
from mcp_server.tools.aci_fabric import (  # noqa: E402
    create_dns_domain,
    create_dns_server,
    create_ntp_server,
    create_snmp_community,
    delete_dns_domain,
    delete_dns_server,
    delete_ntp_server,
    delete_snmp_community,
    reset_fabric_policy,
    set_coop_policy,
    set_fault_lifecycle_policy,
    set_isis_policy,
    set_ntp_policy,
    set_snmp_policy,
    set_syslog_message_policy,
    set_syslog_rate_limit,
    update_dns_domain,
    update_dns_server,
    update_ntp_server,
)


@pytest.mark.parametrize("tool,request_obj,method,expected_args", [
    (set_ntp_policy, SetNtpPolicyRequest(admin_state="enabled"), "set_ntp_policy", (None, "enabled")),
    (create_ntp_server, CreateNtpServerRequest(address="10.0.0.1", preferred=True), "create_ntp_server", (None, "10.0.0.1", True, 4, 6)),
    (update_ntp_server, UpdateNtpServerRequest(address="10.0.0.1", max_poll=8), "update_ntp_server", (None, "10.0.0.1", None, None, 8)),
    (delete_ntp_server, DeleteNtpServerRequest(address="10.0.0.1"), "delete_ntp_server", (None, "10.0.0.1")),
    (create_dns_server, CreateDnsServerRequest(address="10.0.0.53"), "create_dns_server", (None, "10.0.0.53", False)),
    (update_dns_server, UpdateDnsServerRequest(address="10.0.0.53", preferred=True), "update_dns_server", (None, "10.0.0.53", True)),
    (delete_dns_server, DeleteDnsServerRequest(address="10.0.0.53"), "delete_dns_server", (None, "10.0.0.53")),
    (create_dns_domain, CreateDnsDomainRequest(name="corp.example.com", is_default=True), "create_dns_domain", (None, "corp.example.com", True)),
    (update_dns_domain, UpdateDnsDomainRequest(name="corp.example.com", is_default=False), "update_dns_domain", (None, "corp.example.com", False)),
    (delete_dns_domain, DeleteDnsDomainRequest(name="corp.example.com"), "delete_dns_domain", (None, "corp.example.com")),
    (set_snmp_policy, SetSnmpPolicyRequest(contact="noc"), "set_snmp_policy", (None, None, "noc", None)),
    (create_snmp_community, CreateSnmpCommunityRequest(ref="ro"), "create_snmp_community", (None, "ro")),
    (delete_snmp_community, DeleteSnmpCommunityRequest(ref="ro"), "delete_snmp_community", (None, "ro")),
    (set_coop_policy, SetCoopPolicyRequest(type="strict"), "set_coop_policy", (None, "strict")),
    (set_isis_policy, SetIsisPolicyRequest(mtu=1492), "set_isis_policy", (None, 1492, None)),
    (set_fault_lifecycle_policy, SetFaultLifecyclePolicyRequest(retain=7200), "set_fault_lifecycle_policy", (None, None, 7200, None)),
    (set_syslog_message_policy, SetSyslogMessagePolicyRequest(admin_state="monitor"), "set_syslog_message_policy", (None, "monitor")),
    (set_syslog_rate_limit, SetSyslogRateLimitRequest(enabled=False), "set_syslog_rate_limit", (None, False, None)),
    (reset_fabric_policy, ResetFabricPolicyRequest(policy="ntp"), "reset_fabric_policy", (None, "ntp")),
])
def test_fabric_tool_dispatch(tool, request_obj, method, expected_args):
    fake = _Recorder()
    tool(request_obj, nautobot=fake)
    assert fake.calls == [(method, {"args": expected_args})]


# --- BGP route reflector policy / pod assignment (2026-10-14) -----------------

from mcp_server.schemas.aci_fabric import (  # noqa: E402
    AssignPodPolicyGroupRequest,
    CreateBgpRouteReflectorNodeRequest,
    DeleteBgpRouteReflectorNodeRequest,
    SetBgpRouteReflectorPolicyRequest,
)
from mcp_server.tools.aci_fabric import (  # noqa: E402
    assign_pod_policy_group,
    create_bgp_route_reflector_node,
    delete_bgp_route_reflector_node,
    set_bgp_route_reflector_policy,
)


@pytest.mark.parametrize("tool,request_obj,method,expected_args", [
    (set_bgp_route_reflector_policy, SetBgpRouteReflectorPolicyRequest(asn=65099), "set_bgp_route_reflector_policy", (None, 65099)),
    (create_bgp_route_reflector_node, CreateBgpRouteReflectorNodeRequest(node="spine1001", pod_id=1),
     "create_bgp_route_reflector_node", (None, "spine1001", 1)),
    (delete_bgp_route_reflector_node, DeleteBgpRouteReflectorNodeRequest(node_id=1001), "delete_bgp_route_reflector_node", (None, 1001)),
    (assign_pod_policy_group, AssignPodPolicyGroupRequest(policy_group="pg1"), "assign_pod_policy_group", (None, "pg1")),
])
def test_route_reflector_tool_dispatch(tool, request_obj, method, expected_args):
    fake = _Recorder()
    tool(request_obj, nautobot=fake)
    assert fake.calls == [(method, {"args": expected_args})]


# --- ESG / vzAny (2026-10-15) ---------------------------------------------------

from mcp_server.schemas.aci_security import (  # noqa: E402
    CreateEsgEpgSelectorRequest,
    CreateEsgIpSubnetSelectorRequest,
    CreateEsgRequest,
    CreateEsgTagSelectorRequest,
    DeleteEsgSelectorRequest,
    EsgContractRequest,
    UpdateEsgRequest,
    VzAnyContractRequest,
)
from mcp_server.tools.aci_security import (  # noqa: E402
    bind_esg_contract,
    bind_vzany_contract,
    create_esg,
    create_esg_epg_selector,
    create_esg_ip_subnet_selector,
    create_esg_tag_selector,
    delete_esg_selector,
    unbind_esg_contract,
    unbind_vzany_contract,
    update_esg,
)


@pytest.mark.parametrize("tool,request_obj,method,expected", [
    (create_esg, CreateEsgRequest(tenant="t", application_profile="ap", name="g", vrf="v", shutdown=True),
     "create_esg", {"args": ("t", "ap", "g", "v", None, None, None, True)}),
    (update_esg, UpdateEsgRequest(tenant="t", name="g", intra_esg_isolation=True),
     "update_esg", {"args": ("t", "g", None, None, True, None)}),
    (create_esg_epg_selector, CreateEsgEpgSelectorRequest(tenant="t", esg="g", application_profile="ap", epg="e"),
     "create_esg_epg_selector", {"args": ("t", "g", "ap", "e", None)}),
    (create_esg_ip_subnet_selector, CreateEsgIpSubnetSelectorRequest(tenant="t", esg="g", subnet="10.1.1.0/24"),
     "create_esg_ip_subnet_selector", {"args": ("t", "g", "10.1.1.0/24", None)}),
    (create_esg_tag_selector, CreateEsgTagSelectorRequest(tenant="t", esg="g", key="app", value="web"),
     "create_esg_tag_selector", {"args": ("t", "g", "app", "web", "equals", None)}),
    (delete_esg_selector, DeleteEsgSelectorRequest(tenant="t", esg="g", selector_type="ip_subnet", subnet="10.1.1.0/24"),
     "delete_esg_selector", {"args": ("t", "g", "ip_subnet"), "application_profile": None, "epg": None,
                             "subnet": "10.1.1.0/24", "key": None, "value": None}),
    (bind_esg_contract, EsgContractRequest(tenant="t", esg="g", contract="c", relation="provided"),
     "bind_esg_contract", {"args": ("t", "g", "c", "provided")}),
    (unbind_esg_contract, EsgContractRequest(tenant="t", esg="g", contract="c", relation="consumed"),
     "unbind_esg_contract", {"args": ("t", "g", "c", "consumed")}),
    (bind_vzany_contract, VzAnyContractRequest(tenant="t", vrf="v", contract="c", relation="consumed"),
     "bind_vzany_contract", {"args": ("t", "v", "c", "consumed")}),
    (unbind_vzany_contract, VzAnyContractRequest(tenant="t", vrf="v", contract="c", relation="provided"),
     "unbind_vzany_contract", {"args": ("t", "v", "c", "provided")}),
])
def test_security_tool_dispatch(tool, request_obj, method, expected):
    fake = _Recorder()
    tool(request_obj, nautobot=fake)
    assert fake.calls == [(method, expected)]


# --- L3Out depth (2026-10-16) ---------------------------------------------------

from mcp_server.schemas.aci_l3out_depth import (  # noqa: E402
    CreateBfdInterfacePolicyRequest,
    CreateBgpBestPathPolicyRequest,
    CreateBgpRouteSummarizationPolicyRequest,
    CreateBgpTimersPolicyRequest,
    CreateL3OutStaticRouteRequest,
    CreateL3OutVpcSviRequest,
    CreateOspfTimersPolicyRequest,
    CreateRouteTagPolicyRequest,
    DeleteL3OutStaticRouteRequest,
    DeleteL3OutVpcSviRequest,
    L3OutLoopbackRequest,
    SetExternalSubnetRouteSummarizationRequest,
    SetL3OutBgpPoliciesRequest,
    UpdateL3OutStaticRouteRequest,
)
from mcp_server.tools.aci_l3out_depth import (  # noqa: E402
    create_bfd_interface_policy,
    create_bgp_best_path_policy,
    create_bgp_route_summarization_policy,
    create_bgp_timers_policy,
    create_l3out_loopback,
    create_l3out_static_route,
    create_l3out_vpc_svi,
    create_ospf_timers_policy,
    create_route_tag_policy,
    delete_l3out_loopback,
    delete_l3out_static_route,
    delete_l3out_vpc_svi,
    set_external_subnet_route_summarization,
    set_l3out_bgp_policies,
    update_l3out_static_route,
)

_NODE = dict(tenant="t", l3out="o", node_profile="np", node_id=101)
_VPC = dict(tenant="t", l3out="o", node_profile="np", interface_profile="ifp", node_id=101, node_id2=102, policy_group="g")


@pytest.mark.parametrize("tool,request_obj,method,expected", [
    (create_bfd_interface_policy, CreateBfdInterfacePolicyRequest(tenant="t", name="b", detect_multiplier=3),
     "create_bfd_interface_policy", {"tenant": "t", "name": "b", "admin_state": None, "detect_multiplier": 3,
                                     "min_rx_interval": None, "min_tx_interval": None, "echo_admin_state": None,
                                     "echo_rx_interval": None, "description": None}),
    (create_bgp_timers_policy, CreateBgpTimersPolicyRequest(tenant="t", name="bt", keepalive_interval=30),
     "create_bgp_timers_policy", {"tenant": "t", "name": "bt", "keepalive_interval": 30, "hold_interval": None,
                                  "stale_interval": None, "graceful_restart_helper": None, "max_as_limit": None,
                                  "description": None}),
    (create_bgp_best_path_policy, CreateBgpBestPathPolicyRequest(tenant="t", name="bp", as_path_multipath_relax=True),
     "create_bgp_best_path_policy", {"tenant": "t", "name": "bp", "as_path_multipath_relax": True, "description": None}),
    (create_bgp_route_summarization_policy, CreateBgpRouteSummarizationPolicyRequest(tenant="t", name="s"),
     "create_bgp_route_summarization_policy", {"tenant": "t", "name": "s", "as_set": None, "description": None}),
    (create_ospf_timers_policy, CreateOspfTimersPolicyRequest(tenant="t", name="ot", max_ecmp=8),
     "create_ospf_timers_policy", {"tenant": "t", "name": "ot", "reference_bandwidth": None, "distance": None,
                                   "max_ecmp": 8, "spf_initial_delay": None, "spf_hold_interval": None,
                                   "spf_max_interval": None, "description": None}),
    (create_route_tag_policy, CreateRouteTagPolicyRequest(tenant="t", name="rt", tag=7),
     "create_route_tag_policy", {"tenant": "t", "name": "rt", "tag": 7, "description": None}),
    (create_l3out_static_route, CreateL3OutStaticRouteRequest(**_NODE, prefix="10.9.0.0/16", next_hops=[{"ip": "10.9.1.1"}]),
     "create_l3out_static_route", {**_NODE, "prefix": "10.9.0.0/16", "next_hops": [{"ip": "10.9.1.1", "preference": None}],
                                   "preference": None, "bfd": None, "description": None}),
    (delete_l3out_static_route, DeleteL3OutStaticRouteRequest(**_NODE, prefix="10.9.0.0/16"),
     "delete_l3out_static_route", {**_NODE, "prefix": "10.9.0.0/16"}),
    (update_l3out_static_route, UpdateL3OutStaticRouteRequest(**_NODE, prefix="0.0.0.0/0", bfd=True),
     "update_l3out_static_route", {**_NODE, "prefix": "0.0.0.0/0", "preference": None, "bfd": True, "description": None}),
    (create_l3out_loopback, L3OutLoopbackRequest(**_NODE, ip="10.9.254.1"), "create_l3out_loopback", {**_NODE, "ip": "10.9.254.1"}),
    (delete_l3out_loopback, L3OutLoopbackRequest(**_NODE, ip="10.9.254.1"), "delete_l3out_loopback", {**_NODE, "ip": "10.9.254.1"}),
    (create_l3out_vpc_svi, CreateL3OutVpcSviRequest(**_VPC, vlan=9, side_a_ip="10.9.2.2/24", side_b_ip="10.9.2.3/24"),
     "create_l3out_vpc_svi", {**_VPC, "vlan": 9, "side_a_ip": "10.9.2.2/24", "side_b_ip": "10.9.2.3/24", "pod_id": 1,
                              "mtu": None, "location": None}),
    (delete_l3out_vpc_svi, DeleteL3OutVpcSviRequest(**_VPC), "delete_l3out_vpc_svi", dict(_VPC)),
    (set_l3out_bgp_policies, SetL3OutBgpPoliciesRequest(tenant="t", l3out="o", bgp_best_path_policy="bp"),
     "set_l3out_bgp_policies", {"tenant": "t", "l3out": "o", "bgp_timers_policy": None, "bgp_best_path_policy": "bp"}),
    (set_external_subnet_route_summarization,
     SetExternalSubnetRouteSummarizationRequest(tenant="t", l3out="o", external_epg="e", ip="10.9.0.0/16", policy="s"),
     "set_external_subnet_route_summarization", {"tenant": "t", "l3out": "o", "external_epg": "e", "ip": "10.9.0.0/16", "policy": "s"}),
])
def test_l3out_depth_tool_dispatch(tool, request_obj, method, expected):
    fake = _Recorder()
    tool(request_obj, nautobot=fake)
    assert fake.calls == [(method, expected)]


def test_bfd_binding_can_be_cleared_but_not_set_to_default():
    from pydantic import ValidationError

    from mcp_server.schemas.aci import BindL3OutInterfaceProfilePoliciesRequest
    base = dict(tenant="t", l3out="o", node_profile="np", interface_profile="ifp")
    assert BindL3OutInterfaceProfilePoliciesRequest(**base, bfd_interface_policy="").bfd_interface_policy == ""
    with pytest.raises(ValidationError):
        BindL3OutInterfaceProfilePoliciesRequest(**base, bfd_interface_policy="default")


# --- get_plan_changes (2026-10-18) ---------------------------------------------------

from mcp_server.schemas.aci_lifecycle import GetPlanChangesRequest  # noqa: E402
from mcp_server.tools.aci_lifecycle import get_plan_changes  # noqa: E402

_PLAN_LOG = """\
2026-10-18T19:00:00.000001Z 01O Terraform will perform the following actions:
2026-10-18T19:00:00.000002Z 01O   # aci_vrf.this["sales/approval-demo"] will be created
2026-10-18T19:00:00.000003Z 01O   # aci_contract.this["sales/old_ct"] will be destroyed
2026-10-18T19:00:00.000004Z 01O Plan: 1 to add, 0 to change, 1 to destroy.
"""
_MODULE = '''\
# NOT-SETTABLE[NS-10]: further VRF attributes not modelled.
resource "aci_vrf" "this" {
}
# NOT-SETTABLE[NS-11]: renaming.
resource "aci_bridge_domain" "this" {
}
'''


class _PlanGitLab:
    """Three pipelines, newest first: 72 waits on the EVPN apply only, 71 waits on
    the ACI apply, 70 is older. Records every call."""

    def __init__(self, plan_status="success", module=_MODULE):
        self.plan_status, self.module = plan_status, module
        self.calls: list[tuple] = []
        self._jobs = {
            72: [{"id": 720, "name": "terraform_plan", "status": "success"},
                 {"id": 721, "name": "terraform_apply", "status": "success"},
                 {"id": 722, "name": "evpn_terraform_apply", "status": "manual"}],
            71: [{"id": 710, "name": "terraform_plan", "status": plan_status},
                 {"id": 711, "name": "terraform_apply", "status": "manual"}],
            70: [{"id": 700, "name": "terraform_plan", "status": "success"}],
        }

    def recent_run_pipelines(self, limit=20, domain=None):
        assert domain == "aci", "an ACI tool must read the ACI run, not an EVPN one"
        return [{"id": p, "status": "manual", "ref": "main", "sha": f"sha{p}", "web_url": f"u/{p}"} for p in (72, 71, 70)]

    def pipeline(self, pipeline_id, domain=None):
        assert domain == "aci", "an ACI tool must read the ACI run, not an EVPN one"
        return {"id": pipeline_id, "status": "manual", "ref": "main", "sha": f"sha{pipeline_id}", "web_url": "u"}

    def pipeline_jobs(self, pipeline_id):
        return self._jobs.get(pipeline_id, [])

    def job_trace(self, job_id):
        self.calls.append(("job_trace", job_id))
        return _PLAN_LOG

    def repository_file(self, path, ref):
        self.calls.append(("repository_file", path, ref))
        return self.module


def test_get_plan_changes_picks_the_pipeline_whose_aci_apply_awaits_approval():
    """72 has an EVPN apply waiting, not the ACI one -- it must be skipped."""
    gitlab = _PlanGitLab()
    result = get_plan_changes(GetPlanChangesRequest(), gitlab=gitlab)
    assert result["pipeline"]["id"] == 71 and result["awaiting_approval"] is True
    assert [(c["action"], c["key"]) for c in result["changes"]] == [("create", "sales/approval-demo"), ("delete", "sales/old_ct")]
    assert result["consistent"] is True


def test_get_plan_changes_reads_the_module_at_the_pipelines_own_commit():
    gitlab = _PlanGitLab()
    result = get_plan_changes(GetPlanChangesRequest(pipeline_id=71), gitlab=gitlab)
    assert ("repository_file", "platform/terraform/aci/main.tf", "sha71") in gitlab.calls
    assert result["markers"] == {"aci_vrf.this": {"evidence": [], "not_settable": [
        {"id": "NS-10", "title": result["markers"]["aci_vrf.this"]["not_settable"][0]["title"]}]}}
    assert "aci_bridge_domain.this" not in result["markers"], "only resources that change carry their caveats"
    assert result["markers"]["aci_vrf.this"]["not_settable"][0]["title"].startswith("Further VRF")


def test_get_plan_changes_does_not_summarise_a_plan_that_did_not_succeed():
    gitlab = _PlanGitLab(plan_status="failed")
    result = get_plan_changes(GetPlanChangesRequest(pipeline_id=71), gitlab=gitlab)
    assert "there is no plan to summarise" in result["reason"]
    assert "changes" not in result and gitlab.calls == []


def test_unreadable_module_means_caveats_unknown_not_absent():
    result = get_plan_changes(GetPlanChangesRequest(pipeline_id=71), gitlab=_PlanGitLab(module=None))
    assert result["markers"] == {} and "caveats unknown, not absent" in result["warning"]


def test_an_older_pipeline_is_flagged_as_superseded_by_a_newer_plan():
    """Live finding 2026-10-18: GitLab's pipeline cancel does not cancel a
    waiting manual job, so pipeline 64 stayed approvable after 65 planned the
    same branch. Approving 64 would apply an outdated plan."""
    gitlab = _PlanGitLab()
    result = get_plan_changes(GetPlanChangesRequest(pipeline_id=70), gitlab=gitlab)
    assert result["superseded_by"] == 71


def test_the_newest_plan_is_not_superseded_and_an_older_waiting_one_is():
    """71 waits for approval, but 72 planned (and applied) the same branch
    after it: 71's plan is outdated even though it is the one waiting."""
    gitlab = _PlanGitLab()
    assert get_plan_changes(GetPlanChangesRequest(pipeline_id=72), gitlab=gitlab)["superseded_by"] is None
    assert get_plan_changes(GetPlanChangesRequest(), gitlab=gitlab)["superseded_by"] == 72


# ---------------------------------------------------------------------------
# CDP / LLDP interface policies (2026-10-30).
# ---------------------------------------------------------------------------

from mcp_server.schemas.aci_access import (  # noqa: E402
    CreateCdpInterfacePolicyRequest,
    CreateLldpInterfacePolicyRequest,
    UpdateLeafInterfacePolicyGroupRequest,
)
from mcp_server.tools.aci_access import (  # noqa: E402
    create_cdp_interface_policy,
    create_lldp_interface_policy,
    update_leaf_interface_policy_group,
)


@pytest.mark.parametrize("tool,request_obj,method,expected_args", [
    (create_cdp_interface_policy, CreateCdpInterfacePolicyRequest(name="Enable_CDP"),
     "create_cdp_interface_policy", (None, "Enable_CDP", "enabled", "")),
    (create_lldp_interface_policy, CreateLldpInterfacePolicyRequest(name="L", transmit_state="disabled", description="rx only"),
     "create_lldp_interface_policy", (None, "L", "enabled", "disabled", "rx only")),
    (update_leaf_interface_policy_group, UpdateLeafInterfacePolicyGroupRequest(name="ExtL3_IPG", lldp_policy="Enable_LLDP"),
     "update_leaf_interface_policy_group", (None, "ExtL3_IPG", None, None, "Enable_LLDP")),
])
def test_cdp_lldp_tool_dispatch(tool, request_obj, method, expected_args):
    fake = _Recorder()
    tool(request_obj, nautobot=fake)
    assert fake.calls == [(method, {"args": expected_args})]


def test_add_bridge_domain_subnet_dispatch():
    fake = _Recorder(returns={"add_bridge_domain_subnet": {"added": "10.0.5.0/24"}})
    result = add_bridge_domain_subnet(
        AddBridgeDomainSubnetRequest(tenant="sales", bridge_domain="DB_BD", gateway_ip="10.0.5.254/24"),
        nautobot=fake)
    assert fake.calls == [("add_bridge_domain_subnet", {
        "tenant": "sales", "bridge_domain": "DB_BD", "gateway_ip": "10.0.5.254/24",
        "subnet_scope": "private", "description": "",
    })]
    assert result == {"added": "10.0.5.0/24"}


def test_add_bridge_domain_subnet_warns_about_a_public_subnet():
    """public alone advertises nothing: the BD also needs an L3Out."""
    fake = _Recorder(returns={"add_bridge_domain_subnet": {"deploy": "x"}})
    result = add_bridge_domain_subnet(
        AddBridgeDomainSubnetRequest(tenant="sales", bridge_domain="DB_BD", gateway_ip="10.0.5.254/24",
                                     subnet_scope="public"), nautobot=fake)
    assert "L3Out" in result["deploy"]


def test_remove_bridge_domain_subnet_dispatch():
    fake = _Recorder()
    remove_bridge_domain_subnet(
        RemoveBridgeDomainSubnetRequest(tenant="sales", bridge_domain="DB_BD", gateway_ip="10.0.5.254/24"),
        nautobot=fake)
    assert fake.calls == [("remove_bridge_domain_subnet", {
        "tenant": "sales", "bridge_domain": "DB_BD", "gateway_ip": "10.0.5.254/24",
    })]


# ---------------------------------------------------------------------------
# Approved adoption of GUI changes (2026-11-12, ADR-023).
# ---------------------------------------------------------------------------

import json as _json  # noqa: E402

from mcp_server.errors import ValidationError as _AdoptRefused  # noqa: E402
from mcp_server.schemas.aci_adoption import AdoptGuiChangeRequest, ListGuiChangesRequest  # noqa: E402
from mcp_server.tools.aci_adoption import adopt_gui_change, list_gui_changes  # noqa: E402

_SUBNET_CHANGE = {
    "id": "aaaaaaaaaa", "kind": "added", "class": "fvSubnet", "dn": "uni/tn-sales/BD-DB_BD/subnet-[10.0.5.254/24]",
    "changed_side": "apic", "description": "fvSubnet ...: on the APIC, not in Nautobot", "attributes": {},
    "adoptable": True, "not_adoptable_reason": "",
    "proposal": {"tool": "add_bridge_domain_subnet", "arguments": {
        "tenant": "sales", "bridge_domain": "DB_BD", "gateway_ip": "10.0.5.254/24", "subnet_scope": "public"}},
}
_REPORT_ONLY = {**_SUBNET_CHANGE, "id": "bbbbbbbbbb", "adoptable": False, "proposal": None,
                "not_adoptable_reason": "no MCP tool can express this vzEntry change yet"}


class _AdoptGitLab:
    """Pipelines 98 (older) and 99; each has an ansible_owner_plan job with a report."""

    def __init__(self, changes=(_SUBNET_CHANGE, _REPORT_ONLY), apply_status="manual", report=True, newer=True):
        self._changes, self._apply, self._report = list(changes), apply_status, report
        self._ids = [99, 98] if newer else [98]

    def latest_run_pipeline(self, domain=None):
        return self.pipeline(self._ids[0], domain)

    def pipeline(self, pipeline_id, domain=None):
        assert domain == "aci", "an ACI tool must read the ACI run, not an EVPN one"
        return {"id": pipeline_id, "status": "manual", "ref": "work", "sha": "s", "web_url": "u"} \
            if pipeline_id in self._ids else None

    def recent_run_pipelines(self, limit=20, domain=None):
        return [self.pipeline(i, domain) for i in self._ids]

    def pipeline_jobs(self, pipeline_id):
        return [{"id": pipeline_id * 10, "name": "ansible_owner_plan", "stage": "plan", "status": "success", "web_url": "u"},
                {"id": pipeline_id * 10 + 1, "name": "terraform_apply", "stage": "apply", "status": self._apply, "web_url": "u"}]

    def job_artifact_file(self, job_id, path):
        assert path == "gui-changes.json"
        if not self._report:
            return None
        return _json.dumps({"version": 1, "changes": self._changes, "summary": {}})


def test_list_gui_changes_reads_the_latest_pipelines_report():
    result = list_gui_changes(ListGuiChangesRequest(), gitlab=_AdoptGitLab())
    assert result["found"] and result["pipeline_id"] == 99 and result["can_adopt_from_this_report"] is True
    assert [(c["id"], c["adoptable"]) for c in result["changes"]] == [("aaaaaaaaaa", True), ("bbbbbbbbbb", False)]


def test_list_gui_changes_says_so_when_a_pipeline_kept_no_report():
    result = list_gui_changes(ListGuiChangesRequest(pipeline_id=99), gitlab=_AdoptGitLab(report=False))
    assert result["found"] is False and "gui-changes.json" in result["reason"]


def test_adopt_gui_change_calls_exactly_the_proposed_tool_with_the_proposed_arguments():
    fake = _Recorder(returns={"add_bridge_domain_subnet": {"deploy": "A Prefix does NOT fire the tenant webhook."}})
    result = adopt_gui_change(AdoptGuiChangeRequest(pipeline_id=99, change_id="aaaaaaaaaa", approved_by="G. K."),
                              nautobot=fake, gitlab=_AdoptGitLab())
    assert fake.writes == [("add_bridge_domain_subnet", {
        "tenant": "sales", "bridge_domain": "DB_BD", "gateway_ip": "10.0.5.254/24",
        "subnet_scope": "public", "description": "",
    })]
    assert result["adopted"] is True and result["approved_by"] == "G. K."
    assert result["written_with"] == "add_bridge_domain_subnet"
    # Found live 2026-11-13: a subnet write fires no webhook. Since 2026-11-18 the tenant is marked
    # once after the write (tenant_signal.py), and that Tenant update starts the pipeline.
    assert fake.marks == [("sales", "add_bridge_domain_subnet")]
    assert "marked tenant 'sales' as changed" in result["next"] and "Do not start another one" in result["next"]
    assert "start_pipeline" not in result["next"]


@pytest.mark.parametrize("request_kw, gitlab_kw, expected", [
    ({"change_id": "bbbbbbbbbb"}, {}, "cannot be adopted"),                       # report-only difference
    ({"change_id": "cccccccccc"}, {}, "no difference with id"),                    # unknown id
    ({"pipeline_id": 98}, {}, "newer pipeline 99"),                                # outdated report
    ({}, {"apply_status": "success"}, "already applied"),                          # the run already decided
    ({}, {"report": False}, "gui-changes.json"),                                   # no report at all
])
def test_adopt_gui_change_refuses_and_writes_nothing(request_kw, gitlab_kw, expected):
    fake = _Recorder()
    kw = {"pipeline_id": 99, "change_id": "aaaaaaaaaa", "approved_by": "G. K.", **request_kw}
    with pytest.raises(_AdoptRefused, match=expected):
        adopt_gui_change(AdoptGuiChangeRequest(**kw), nautobot=fake, gitlab=_AdoptGitLab(**gitlab_kw))
    assert fake.calls == []


@pytest.mark.parametrize("proposal, expected", [
    ({"tool": "delete_tenant", "arguments": {"name": "sales", "confirm": "sales"}}, "not an adoption tool"),
    ({"tool": "add_bridge_domain_subnet", "arguments": {"tenant": "sales", "bridge_domain": "DB_BD",
                                                        "gateway_ip": "not-an-ip"}}, "do not fit"),
    ({"tool": "add_bridge_domain_subnet", "arguments": {"tenant": "sales", "bridge_domain": "DB_BD",
                                                        "gateway_ip": "10.0.5.254/24", "surprise": 1}}, "do not fit"),
])
def test_adopt_gui_change_never_trusts_the_report_beyond_its_tool_list_and_schemas(proposal, expected):
    """The report is a pipeline artifact: treat it as input, not as an instruction."""
    fake = _Recorder()
    change = {**_SUBNET_CHANGE, "proposal": proposal}
    with pytest.raises(_AdoptRefused, match=expected):
        adopt_gui_change(AdoptGuiChangeRequest(pipeline_id=99, change_id="aaaaaaaaaa", approved_by="G. K."),
                         nautobot=fake, gitlab=_AdoptGitLab(changes=(change,)))
    assert fake.calls == []


_EPG_CHANGE = {
    **_SUBNET_CHANGE, "id": "dddddddddd", "class": "fvAEPg", "dn": "uni/tn-sales/ap-eCommerce_AP/epg-ByHand",
    "proposal": {"tool": "create_epg",
                 "arguments": {"tenant": "sales", "application_profile": "eCommerce_AP", "name": "ByHand",
                               "bridge_domain": "DB_BD"},
                 "needs_from_approver": {"vid": "VLAN ID (1-4094)"}},
}


def test_adopt_gui_change_takes_the_vlan_id_a_hand_made_epg_needs_from_the_approver():
    fake = _Recorder()
    result = adopt_gui_change(
        AdoptGuiChangeRequest(pipeline_id=99, change_id="dddddddddd", approved_by="G. K.", vlan_id=250),
        nautobot=fake, gitlab=_AdoptGitLab(changes=(_EPG_CHANGE,)))
    (name, kwargs), = fake.writes
    assert name == "create_epg" and kwargs["vid"] == 250 and kwargs["name"] == "ByHand"
    assert fake.marks == [("sales", "create_epg")], "an EPG is a VLAN record: the tenant is marked once"
    assert result["arguments"]["vid"] == 250


@pytest.mark.parametrize("change, request_kw, expected", [
    (_EPG_CHANGE, {"change_id": "dddddddddd"}, "needs vlan_id"),                   # the approver did not give it
    (_SUBNET_CHANGE, {"vlan_id": 250}, "takes no vlan_id"),                        # given where it has no meaning
    ({**_EPG_CHANGE, "proposal": {**_EPG_CHANGE["proposal"], "needs_from_approver": {"tenant": "x"}}},
     {"change_id": "dddddddddd", "vlan_id": 250}, "only a VLAN ID"),               # a report asking for more
])
def test_adopt_gui_change_is_strict_about_what_the_approver_supplies(change, request_kw, expected):
    fake = _Recorder()
    kw = {"pipeline_id": 99, "change_id": "aaaaaaaaaa", "approved_by": "G. K.", **request_kw}
    with pytest.raises(_AdoptRefused, match=expected):
        adopt_gui_change(AdoptGuiChangeRequest(**kw), nautobot=fake, gitlab=_AdoptGitLab(changes=(change,)))
    assert fake.calls == []


# ---- start_pipeline: a person confirmed; the pipeline still stops at the approval gate ----

from mcp_server.schemas.aci_adoption import StartPipelineRequest  # noqa: E402
from mcp_server.tools.aci_adoption import start_pipeline  # noqa: E402

_TRIGGER = {"url": "http://gl/api/v4/projects/1/trigger/pipeline?token=SECRET", "ref": "work"}


class _StartGitLab:
    def __init__(self, statuses=("manual", "success")):
        self._statuses, self.triggered = statuses, []

    def recent_run_pipelines(self, limit=20, domain=None):
        assert domain == "aci", "an EVPN pipeline must not hold up the ACI one"
        return [{"id": 99 - i, "status": s, "ref": "work", "sha": "s", "web_url": "u"}
                for i, s in enumerate(self._statuses)]

    def trigger_pipeline(self, trigger_url, ref, variables):
        self.triggered.append((trigger_url, ref, variables))
        return {"id": 100, "status": "created", "ref": ref, "web_url": "http://gl/p/100", "sha": "s"}


def test_start_pipeline_uses_the_webhooks_trigger_and_records_who_confirmed():
    gitlab = _StartGitLab()
    result = start_pipeline(StartPipelineRequest(confirmed_by="G. K."),
                            nautobot=_Recorder(returns={"pipeline_trigger": _TRIGGER}), gitlab=gitlab)
    assert gitlab.triggered == [(_TRIGGER["url"], "work", {"TRIGGER_SOURCE": "mcp_start_pipeline",
                                                           "CONFIRMED_BY": "G. K."})]
    assert result["started"] is True and result["pipeline_id"] == 100 and result["confirmed_by"] == "G. K."
    assert result["ref"] == "work" and "approval gate" in result["next"]
    assert "SECRET" not in _json.dumps(result) and "trigger/pipeline" not in _json.dumps(result)


@pytest.mark.parametrize("status", ["created", "pending", "running", "preparing", "waiting_for_resource"])
def test_start_pipeline_refuses_while_one_is_still_running_on_the_branch(status):
    gitlab = _StartGitLab(statuses=("manual", status))
    with pytest.raises(_AdoptRefused, match="pipeline 98 is still"):
        start_pipeline(StartPipelineRequest(confirmed_by="G. K."),
                       nautobot=_Recorder(returns={"pipeline_trigger": _TRIGGER}), gitlab=gitlab)
    assert gitlab.triggered == []


def test_a_pipeline_waiting_at_the_gate_does_not_block_a_new_one():
    gitlab = _StartGitLab(statuses=("manual", "manual", "failed", "canceled"))
    start_pipeline(StartPipelineRequest(confirmed_by="G. K."),
                   nautobot=_Recorder(returns={"pipeline_trigger": _TRIGGER}), gitlab=gitlab)
    assert len(gitlab.triggered) == 1


def test_adopt_gui_change_tells_the_agent_to_ask_when_the_tenant_mark_failed():
    class _MarkFails(_Recorder):
        def mark_tenant_changed(self, tenant, tool):
            raise RuntimeError("Nautobot unreachable")
    result = adopt_gui_change(AdoptGuiChangeRequest(pipeline_id=99, change_id="aaaaaaaaaa", approved_by="G. K."),
                              nautobot=_MarkFails(), gitlab=_AdoptGitLab())
    assert "NO pipeline starts by itself" in result["next"]
    assert "start_pipeline" in result["next"] and "ASK the person" in result["next"]


# ---- get_plan_changes: the Ansible half of an owner-split plan (ADR-023) ----
# Found live 2026-11-13 (pipeline 111): the tool said "0 changes" while Ansible was about to write.

from mcp_server.tools.aci_lifecycle import parse_ansible_plan  # noqa: E402

_ANSIBLE_CHECK = """
PLAY [Ansible executor (Ansible-owned ACI classes, full declared set)] *********

TASK [BD subnets] **************************************************************
ok: [localhost] => (item=sales/Backup_BD 10.0.9.254/24)
changed: [localhost] => (item=sales/Backup_BD 10.0.19.254/24)

TASK [EPGs] ********************************************************************
ok: [localhost] => (item=sales/eCommerce_AP/Web_EPG)
skipping: [localhost] => (item=x)

TASK [One thing without a loop] ************************************************
changed: [localhost]

PLAY RECAP *********************************************************************
localhost                  : ok=31   changed=2    unreachable=0    failed=0    skipped=3    rescued=0    ignored=0
"""
_PRUNE_PLAN = {"prune": [{"class": "fvSubnet", "dn": "uni/tn-sales/BD-DB_BD/subnet-[10.0.3.254/24]"}],
               "foreign": [{"class": "fvRsPathAtt", "dn": "uni/tn-sales/ap-A/epg-E/rspathAtt-[x]"}],
               "adopt": [{"class": "fvSubnet", "dn": "uni/tn-sales/BD-Backup_BD/subnet-[10.0.19.254/24]"}]}


def test_parse_ansible_plan_lists_what_would_be_written_deleted_and_left_alone():
    a = parse_ansible_plan(_ANSIBLE_CHECK, _json.dumps(_PRUNE_PLAN), _json.dumps({"summary": {"total": 1, "hand_made": 1, "adoptable": 0}}))
    assert a["would_write"] == [{"task": "BD subnets", "item": "sales/Backup_BD 10.0.19.254/24"},
                                {"task": "One thing without a loop", "item": ""}]
    assert a["recap"] == {"ok": 31, "changed": 2, "failed": 0} and a["consistent"] is True
    assert [o["dn"] for o in a["would_delete"]] == ["uni/tn-sales/BD-DB_BD/subnet-[10.0.3.254/24]"]
    assert len(a["hand_made_left_unmanaged"]) == 1 and len(a["label_only"]) == 1
    assert a["hand_made_changes"] == {"total": 1, "hand_made": 1, "adoptable": 0}


def test_parse_ansible_plan_says_when_its_list_does_not_match_ansibles_own_count():
    a = parse_ansible_plan(_ANSIBLE_CHECK.replace("changed=2", "changed=5"), _json.dumps(_PRUNE_PLAN), None)
    assert a["consistent"] is False and a["hand_made_changes"] is None


def test_parse_ansible_plan_reports_failed_tasks():
    text = _ANSIBLE_CHECK.replace("ok: [localhost] => (item=sales/eCommerce_AP/Web_EPG)",
                                  "failed: [localhost] (item=sales/eCommerce_AP/Web_EPG)")
    assert parse_ansible_plan(text, None, None)["failed"] == [{"task": "EPGs", "item": "sales/eCommerce_AP/Web_EPG"}]


class _OwnerSplitGitLab(_PlanGitLab):
    def __init__(self, ansible_status="success", files=None, **kw):
        super().__init__(**kw)
        self._jobs[71].append({"id": 712, "name": "ansible_owner_plan", "status": ansible_status})
        self._files = {"ansible-check.txt": _ANSIBLE_CHECK, "ansible-prune-plan.json": _json.dumps(_PRUNE_PLAN),
                       "gui-changes.json": _json.dumps({"summary": {"total": 0, "hand_made": 0, "adoptable": 0}})} \
            if files is None else files

    def job_artifact_file(self, job_id, path):
        assert job_id == 712
        return self._files.get(path)


def test_get_plan_changes_includes_the_ansible_half_of_the_plan():
    result = get_plan_changes(GetPlanChangesRequest(pipeline_id=71), gitlab=_OwnerSplitGitLab())
    a = result["ansible"]
    assert a["found"] is True and a["job"] == {"id": 712, "status": "success"}
    assert [w["item"] for w in a["would_write"]][0] == "sales/Backup_BD 10.0.19.254/24"
    assert len(a["would_delete"]) == 1


@pytest.mark.parametrize("gitlab, expected", [
    (_PlanGitLab(), "has no ansible_owner_plan job"),                          # a pipeline not split by owner
    (_OwnerSplitGitLab(ansible_status="failed"), "UNKNOWN"),                   # the dry run failed
    (_OwnerSplitGitLab(files={}), "UNKNOWN"),                                  # artifacts expired
])
def test_get_plan_changes_never_reports_an_unread_ansible_plan_as_empty(gitlab, expected):
    a = get_plan_changes(GetPlanChangesRequest(pipeline_id=71), gitlab=gitlab)["ansible"]
    assert a["found"] is False and expected in a["reason"] and "would_write" not in a


_UPDATE_LOG = """\
2026-11-19T10:00:00.000001Z 01O Terraform will perform the following actions:
2026-11-19T10:00:00.000002Z 01O   # aci_bridge_domain.this["sales/Presales_BD"] will be updated in-place
2026-11-19T10:00:00.000003Z 01O   ~ resource "aci_bridge_domain" "this" {
2026-11-19T10:00:00.000004Z 01O       ~ arp_flooding = "no" -> "yes"
2026-11-19T10:00:00.000005Z 01O         id           = "uni/tn-sales/BD-Presales_BD"
2026-11-19T10:00:00.000006Z 01O     }
2026-11-19T10:00:00.000007Z 01O Plan: 0 to add, 1 to change, 0 to destroy.
"""


class _UpdateGitLab(_OwnerSplitGitLab):
    def job_trace(self, job_id):
        return _UPDATE_LOG


def test_get_plan_changes_returns_each_terraform_setting_before_and_after():
    result = get_plan_changes(GetPlanChangesRequest(pipeline_id=71), gitlab=_UpdateGitLab())
    (change,) = result["changes"]
    assert change["action"] == "update"
    assert change["attributes"] == [{"name": "arp_flooding", "before": "no", "after": "yes"}]


_ANSIBLE_DIFF = {"objects": [{"action": "update", "class": "fvSubnet",
                              "dn": "uni/tn-sales/BD-Presales_BD/subnet-[10.0.1.254/24]", "item": "tenant=sales",
                              "settings": [{"name": "scope", "before": "private", "after": "shared"}], "children": []}]}


def test_get_plan_changes_returns_each_ansible_setting_before_and_after():
    files = {"ansible-check.txt": _ANSIBLE_CHECK, "ansible-prune-plan.json": _json.dumps(_PRUNE_PLAN),
             "ansible-diff.json": _json.dumps(_ANSIBLE_DIFF)}
    a = get_plan_changes(GetPlanChangesRequest(pipeline_id=71), gitlab=_OwnerSplitGitLab(files=files))["ansible"]
    assert a["details"] == _ANSIBLE_DIFF["objects"]
    assert "details_reason" not in a


def test_get_plan_changes_says_ansible_settings_are_unknown_when_the_file_is_missing():
    """A pipeline from before 2026-11-19 has no ansible-diff.json: unknown, never 'nothing changes'."""
    a = get_plan_changes(GetPlanChangesRequest(pipeline_id=71), gitlab=_OwnerSplitGitLab())["ansible"]
    assert a["details"] is None and "unknown" in a["details_reason"]
    assert a["would_write"], "the objects are still listed without their settings"


class _BrokenDiffGitLab(_OwnerSplitGitLab):
    """GitLab answered the missing ansible-diff.json of a pre-2026-11-19 pipeline
    with a broken connection, not a 404 (live, pipeline 226, 2026-11-20)."""

    def job_artifact_file(self, job_id, path):
        if path == "ansible-diff.json":
            from mcp_server.errors import GitLabError
            raise GitLabError("could not read artifact ansible-diff.json of job 712: Connection broken: IncompleteRead")
        return super().job_artifact_file(job_id, path)


def test_an_unreadable_ansible_diff_leaves_the_rest_of_the_plan_report_intact():
    """The settings detail is optional: failing to read it must not fail the report the approver needs."""
    result = get_plan_changes(GetPlanChangesRequest(pipeline_id=71), gitlab=_BrokenDiffGitLab())
    a = result["ansible"]
    assert a["found"] is True and a["would_write"]
    assert a["details"] is None and "unknown" in a["details_reason"] and "IncompleteRead" in a["details_reason"]


def test_the_ansible_half_is_reported_even_when_the_terraform_plan_failed():
    result = get_plan_changes(GetPlanChangesRequest(pipeline_id=71), gitlab=_OwnerSplitGitLab(plan_status="failed"))
    assert "there is no plan to summarise" in result["reason"] and result["ansible"]["found"] is True


# ---- adoption group 2: remove ONE filter entry, ONE subject, ONE external subnet ----

from mcp_server.schemas.aci_lifecycle import (  # noqa: E402
    DeleteContractSubjectRequest,
    DeleteFilterEntryRequest,
    RemoveExternalEpgSubnetRequest,
)
from mcp_server.tools.aci_adoption import ADOPTION_TOOLS  # noqa: E402
from mcp_server.tools.aci_lifecycle import (  # noqa: E402
    delete_contract_subject,
    delete_filter_entry,
    remove_external_epg_subnet,
)


def test_the_single_object_removal_tools_pass_their_identifiers_through():
    fake = _Recorder()
    delete_filter_entry(DeleteFilterEntryRequest(tenant="sales", filter_name="web", entry_name="http"), nautobot=fake)
    delete_contract_subject(DeleteContractSubjectRequest(tenant="sales", contract="Web_Ct", name="s2"), nautobot=fake)
    remove_external_epg_subnet(RemoveExternalEpgSubnetRequest(tenant="sales", l3out="L", external_epg="E", ip="10.1.0.0/16"),
                               nautobot=fake)
    assert fake.calls == [
        ("delete_filter_entry", {"tenant": "sales", "filter_name": "web", "entry_name": "http"}),
        ("delete_contract_subject", {"tenant": "sales", "contract": "Web_Ct", "subject": "s2"}),
        ("remove_external_epg_subnet", {"tenant": "sales", "l3out": "L", "external_epg": "E", "ip": "10.1.0.0/16"}),
    ]


def test_the_removal_tools_say_that_the_tenant_webhook_starts_the_pipeline():
    from mcp_server.clients.nautobot import NautobotClient
    from mcp_server.clients.nautobot_lifecycle import DEPLOY_VIA_TENANT
    assert "tenant webhook starts a pipeline" in DEPLOY_VIA_TENANT
    for method in ("delete_filter_entry", "delete_contract_subject", "remove_external_epg_subnet"):
        assert "DEPLOY_VIA_TENANT" in __import__("inspect").getsource(getattr(NautobotClient, method))


def test_the_three_removal_tools_may_be_called_by_an_adoption():
    assert {"delete_filter_entry", "delete_contract_subject", "remove_external_epg_subnet"} <= ADOPTION_TOOLS


def test_adoption_does_not_ask_to_start_a_pipeline_when_the_write_starts_one():
    change = {**_SUBNET_CHANGE, "id": "dddddddddd", "proposal": {
        "tool": "delete_filter_entry", "arguments": {"tenant": "sales", "filter_name": "web", "entry_name": "http"}}}
    result = adopt_gui_change(AdoptGuiChangeRequest(pipeline_id=99, change_id="dddddddddd", approved_by="G. K."),
                              nautobot=_Recorder(returns={"delete_filter_entry": {
                                  "deploy": "Stored on the Tenant, so Nautobot's tenant webhook starts a pipeline; ..."}}),
                              gitlab=_AdoptGitLab(changes=(change,)))
    assert "tenant webhook starts a pipeline" in result["next"] and "start_pipeline" not in result["next"]


# ---- multi-step adoption: a whole hand-made contract (group 3) ----

_CONTRACT_CHANGE = {
    "id": "eeeeeeeeee", "kind": "added", "class": "vzBrCP", "dn": "uni/tn-sales/brc-ByHand", "changed_side": "apic",
    "description": "vzBrCP uni/tn-sales/brc-ByHand: on the APIC, not in Nautobot", "attributes": {}, "adoptable": True,
    "not_adoptable_reason": "",
    "proposal": {"tool": "create_contract",
                 "arguments": {"tenant": "sales", "name": "ByHand", "filter_name": "Web_Fltr", "scope": "context"},
                 "then": [{"tool": "create_contract_subject", "arguments": {
                               "tenant": "sales", "contract": "ByHand", "name": "Web", "filters": ["Web_Fltr"],
                               "apply_both_directions": True, "reverse_filter_ports": True}},
                          {"tool": "delete_contract_subject", "arguments": {
                              "tenant": "sales", "contract": "ByHand", "name": "ByHand-subj"}}]},
}


def _adopt_contract(change=_CONTRACT_CHANGE, fake=None):
    fake = fake or _Recorder()
    return fake, lambda: adopt_gui_change(
        AdoptGuiChangeRequest(pipeline_id=99, change_id="eeeeeeeeee", approved_by="G. K."),
        nautobot=fake, gitlab=_AdoptGitLab(changes=(change,)))


def test_a_multi_step_adoption_runs_every_step_in_order_under_one_approval():
    fake, run = _adopt_contract()
    result = run()
    assert [name for name, _ in fake.calls] == ["create_contract", "create_contract_subject", "delete_contract_subject"]
    assert result["adopted"] is True and result["written_with"] == "create_contract"
    assert [s["tool"] for s in result["steps"]] == ["create_contract", "create_contract_subject", "delete_contract_subject"]
    assert all("result" in s for s in result["steps"])


@pytest.mark.parametrize("bad_step, expected", [
    ({"tool": "delete_tenant", "arguments": {"name": "sales"}}, "not an adoption tool"),
    ({"tool": "delete_contract_subject", "arguments": {"tenant": "sales", "contract": "ByHand"}}, "do not fit"),
    ({"tool": "delete_contract_subject", "arguments": {"tenant": "sales", "contract": "ByHand", "name": "x", "extra": 1}},
     "do not fit"),
    ("not a step", "malformed"),
])
def test_every_step_is_checked_before_the_first_one_is_written(bad_step, expected):
    change = {**_CONTRACT_CHANGE, "proposal": {**_CONTRACT_CHANGE["proposal"],
                                               "then": [_CONTRACT_CHANGE["proposal"]["then"][0], bad_step]}}
    fake, run = _adopt_contract(change)
    with pytest.raises(_AdoptRefused, match=expected):
        run()
    assert fake.calls == [], "a later step was invalid, so nothing may be written"


def test_a_step_that_fails_midway_says_exactly_what_is_already_in_nautobot():
    class _FailsOnSecond(_Recorder):
        def __getattr__(self, name):
            method = super().__getattr__(name)
            if name == "create_contract_subject":
                def boom(*a, **k):
                    from mcp_server.errors import NautobotError
                    raise NautobotError("Nautobot unreachable")
                return boom
            return method

    fake, run = _adopt_contract(fake=_FailsOnSecond())
    with pytest.raises(_AdoptRefused) as exc:
        run()
    message = str(exc.value)
    assert "step 2 of 3 (create_contract_subject) failed" in message and "Nautobot unreachable" in message
    assert "ALREADY in Nautobot: create_contract" in message and "NOT written: create_contract_subject, delete_contract_subject" in message
    assert [name for name, _ in fake.calls] == ["create_contract"]


def test_create_contract_may_be_called_by_an_adoption():
    assert "create_contract" in ADOPTION_TOOLS


# ---- create_whole_l3out, BGP password references, whole-L3Out adoption (2026-11-17) ----

import copy as _copy  # noqa: E402

from mcp_server.schemas.aci_l3out_whole import CreateWholeL3OutRequest  # noqa: E402
from mcp_server.tools.aci_l3out_whole import create_whole_l3out  # noqa: E402

_WHOLE_L3OUT = {"tenant": "sales", "l3out": {
    "name": "ByHand_L3Out", "vrf": "Presales_VRF", "domain": "ExtL3Dom", "protocol": "bgp",
    "external_epgs": [{"name": "ext", "subnets": [{"ip": "0.0.0.0/0", "scope": ["import-security"]}],
                       "provided_contracts": ["FileServices_Ct"]}],
    "node_profiles": [{"name": "np", "nodes": [{"node_id": 101, "pod_id": 1, "router_id": "10.9.9.9",
                                                "router_id_as_loopback": False}],
                       "interface_profiles": [{"name": "ifp", "interfaces": [{
                           "node_id": 101, "module": 1, "port": 9, "pod_id": 1, "ip": "172.16.9.1/30", "svi": True,
                           "vlan": 99, "mode": "regular", "mtu": "inherit", "interface_key": "101/1/9",
                           "bgp_peers": [{"ip": "172.16.9.2", "remote_as": 65010, "local_as": 65001,
                                          "interface_key": "101/1/9"}]}]}]}]}}


def _walk(value):
    yield value
    if isinstance(value, dict):
        for v in value.values():
            yield from _walk(v)
    elif isinstance(value, list):
        for v in value:
            yield from _walk(v)


def test_create_whole_l3out_writes_it_once_in_the_stored_shape():
    fake = _Recorder(returns={"create_whole_l3out": {"tenant": "sales", "l3out": "ByHand_L3Out"}})
    result = create_whole_l3out(CreateWholeL3OutRequest(**_copy.deepcopy(_WHOLE_L3OUT)), nautobot=fake)
    ((name, kwargs),) = fake.calls
    assert name == "create_whole_l3out" and kwargs["tenant"] == "sales"
    stored = kwargs["l3out"]
    assert not [v for v in _walk(stored) if v is None or v == []], "no None and no empty list is stored"
    intf = stored["node_profiles"][0]["interface_profiles"][0]["interfaces"][0]
    assert stored["node_profiles"][0]["nodes"][0]["router_id_as_loopback"] is False, "False is a setting and stays"
    assert intf["svi"] is True and intf["bgp_peers"][0]["admin_state"] is True and "password_ref" not in intf["bgp_peers"][0]
    assert "tenant webhook starts a pipeline" in result["deploy"]


def test_create_bgp_peer_passes_a_password_reference_through():
    fake = _Recorder()
    create_bgp_peer(CreateBgpPeerRequest(tenant="sales", l3out="o", node_profile="np", interface_profile="ifp",
                                         interface_key="101/1/4", ip="172.16.1.6", remote_as=65002, local_as=65003,
                                         password_ref="isp-a-bgp"), nautobot=fake)
    ((_, kwargs),) = fake.calls
    assert kwargs["password_ref"] == "isp-a-bgp" and "password" not in kwargs


_L3OUT_CHANGE = {
    "id": "ffffffffff", "kind": "added", "class": "l3extOut", "dn": "uni/tn-sales/out-ByHand_L3Out",
    "changed_side": "apic", "description": "l3extOut uni/tn-sales/out-ByHand_L3Out: on the APIC, not in Nautobot",
    "attributes": {}, "adoptable": True, "not_adoptable_reason": "",
    "proposal": {"tool": "create_whole_l3out", "arguments": _WHOLE_L3OUT,
                 "may_take_from_approver": {"bgp_password_refs": "for peers 172.16.9.2: ..."}},
}


def _adopt_l3out(**kw):
    fake = _Recorder(returns={"create_whole_l3out": {"tenant": "sales", "l3out": "ByHand_L3Out",
                                                     "deploy": "Stored on the Tenant, so Nautobot's tenant webhook starts a pipeline; ..."}})
    gitlab = _AdoptGitLab(changes=(_copy.deepcopy(_L3OUT_CHANGE), _SUBNET_CHANGE))
    result = adopt_gui_change(AdoptGuiChangeRequest(pipeline_id=99, approved_by="G. K.", **kw), nautobot=fake, gitlab=gitlab)
    return fake, result


def test_a_whole_hand_made_l3out_is_adopted_with_one_write():
    assert "create_whole_l3out" in ADOPTION_TOOLS
    fake, result = _adopt_l3out(change_id="ffffffffff")
    ((name, kwargs),) = fake.calls
    assert name == "create_whole_l3out" and kwargs["l3out"]["name"] == "ByHand_L3Out"
    assert "password_ref" not in _peer_l3out(kwargs["l3out"])
    assert "tenant webhook starts a pipeline" in result["next"] and "start_pipeline" not in result["next"]


def _peer_l3out(l3out):
    return l3out["node_profiles"][0]["interface_profiles"][0]["interfaces"][0]["bgp_peers"][0]


def test_the_approver_may_name_each_peers_password_reference():
    fake, _ = _adopt_l3out(change_id="ffffffffff", bgp_password_refs={"172.16.9.2": "isp-a-bgp"})
    ((_, kwargs),) = fake.calls
    assert _peer_l3out(kwargs["l3out"])["password_ref"] == "isp-a-bgp"
    assert "password_ref" not in _peer_l3out(_L3OUT_CHANGE["proposal"]["arguments"]["l3out"]), "the report is not changed"


@pytest.mark.parametrize("kw, expected", [
    ({"change_id": "ffffffffff", "bgp_password_refs": {"10.9.9.9": "isp-a-bgp"}}, "not BGP peers of this L3Out"),
    ({"change_id": "ffffffffff", "bgp_password_refs": {"172.16.9.2": "my password"}}, "do not fit"),
    ({"change_id": "aaaaaaaaaa", "bgp_password_refs": {"172.16.9.2": "isp-a-bgp"}}, "takes no bgp_password_refs"),
])
def test_password_references_are_refused_where_they_do_not_belong(kw, expected):
    fake = _Recorder()
    with pytest.raises(_AdoptRefused, match=expected):
        adopt_gui_change(AdoptGuiChangeRequest(pipeline_id=99, approved_by="G. K.", **kw), nautobot=fake,
                         gitlab=_AdoptGitLab(changes=(_copy.deepcopy(_L3OUT_CHANGE), _SUBNET_CHANGE)))
    assert fake.calls == []


# ---- one adoption, one pipeline (tenant_signal.py, 2026-11-18) ----

def test_an_adoption_whose_steps_include_a_tenant_write_marks_nothing():
    """The Tenant write already fires the webhook; a mark on top would start a second pipeline."""
    from mcp_server.clients.nautobot_lifecycle import DEPLOY_VIA_TENANT
    change = {**_SUBNET_CHANGE, "proposal": {**_SUBNET_CHANGE["proposal"], "then": [
        {"tool": "delete_tenant_object", "arguments": {"tenant": "sales", "kind": "contract", "name": "old"}}]}}
    fake = _Recorder(returns={"delete_tenant_object": {"deploy": DEPLOY_VIA_TENANT}})
    result = adopt_gui_change(AdoptGuiChangeRequest(pipeline_id=99, change_id="aaaaaaaaaa", approved_by="G. K."),
                              nautobot=fake, gitlab=_AdoptGitLab(changes=(change,)))
    assert [n for n, _ in fake.writes] == ["add_bridge_domain_subnet", "delete_tenant_object"]
    assert fake.marks == []
    assert result["deploy"] == DEPLOY_VIA_TENANT and "Do not start another one" in result["next"]


def test_an_adoption_of_several_vlan_or_prefix_steps_marks_the_tenant_once():
    change = {**_SUBNET_CHANGE, "proposal": {**_SUBNET_CHANGE["proposal"], "then": [
        {"tool": "remove_bridge_domain_subnet", "arguments": {"tenant": "sales", "bridge_domain": "DB_BD",
                                                              "gateway_ip": "10.0.6.254/24"}}]}}
    fake = _Recorder()
    adopt_gui_change(AdoptGuiChangeRequest(pipeline_id=99, change_id="aaaaaaaaaa", approved_by="G. K."),
                     nautobot=fake, gitlab=_AdoptGitLab(changes=(change,)))
    assert len(fake.writes) == 2 and fake.marks == [("sales", "add_bridge_domain_subnet")]


# --- get_apic_readback (2026-11-20) ---------------------------------------------------------

from mcp_server.schemas.aci_lifecycle import GetApicReadbackRequest  # noqa: E402
from mcp_server.tools.aci_lifecycle import get_apic_readback  # noqa: E402

_READBACK = {"version": 1, "read_at": "2026-11-20T15:00:00+00:00", "pipeline_id": "231",
             "summary": {"objects": 3, "found": 2, "missing": 1, "unreadable": 0, "with_faults": 1,
                         "by_owner": {"ansible": 2, "terraform": 1}},
             "objects": [
                 {"dn": "uni/infra/vlanns-[Sales_PhyPool]-static", "owner": "terraform", "found": True,
                  "class": "fvnsVlanInstP", "attributes": {"name": "Sales_PhyPool", "allocMode": "static"}},
                 {"dn": "uni/tn-sales/ap-eCommerce_AP/epg-Web_EPG", "owner": "ansible", "found": True,
                  "class": "fvAEPg", "attributes": {"name": "Web_EPG"},
                  "faults": [{"code": "F0467", "severity": "minor", "descr": "x", "lc": "raised"}]},
                 {"dn": "uni/tn-sales/brc-WebServices_Ct", "owner": "ansible", "found": False},
             ]}


class _ReadbackGitLab:
    """Pipelines 232 (no read-back: not applied) and 231 (read back)."""

    def __init__(self, report=_READBACK, broken=False):
        self._report, self._broken = report, broken

    def pipeline(self, pipeline_id, domain=None):
        assert domain == "aci"
        return {"id": pipeline_id, "status": "success", "ref": "work", "sha": "s", "web_url": f"u/{pipeline_id}"} \
            if pipeline_id in (231, 232) else None

    def recent_run_pipelines(self, limit=20, domain=None):
        assert domain == "aci"
        return [self.pipeline(232, domain), self.pipeline(231, domain)]

    def pipeline_jobs(self, pipeline_id):
        jobs = [{"id": pipeline_id * 10, "name": "terraform_apply", "stage": "apply", "status": "success", "web_url": "u"}]
        if pipeline_id == 231:
            jobs.append({"id": 2311, "name": "apic_readback", "stage": "verify", "status": "success", "web_url": "u"})
        return jobs

    def job_artifact_file(self, job_id, path):
        assert (job_id, path) == (2311, "apic-readback.json")
        if self._broken:
            from mcp_server.errors import GitLabError
            raise GitLabError("could not read artifact: IncompleteRead")
        return _json.dumps(self._report) if self._report is not None else None


def test_get_apic_readback_reads_the_newest_pipeline_that_read_the_apic_back():
    result = get_apic_readback(GetApicReadbackRequest(), gitlab=_ReadbackGitLab())
    assert result["found"] is True and result["pipeline_id"] == 231 and result["read_at"].startswith("2026-11-20")
    assert result["summary"]["missing"] == 1 and result["matched"] == 3 and result["truncated"] is False
    assert [o["dn"] for o in result["objects"]][0] == "uni/infra/vlanns-[Sales_PhyPool]-static"


def test_get_apic_readback_filters_by_dn_text_case_insensitively():
    result = get_apic_readback(GetApicReadbackRequest(contains="WEB_epg"), gitlab=_ReadbackGitLab())
    assert [o["dn"] for o in result["objects"]] == ["uni/tn-sales/ap-eCommerce_AP/epg-Web_EPG"]


def test_get_apic_readback_problems_only_returns_missing_and_faulted_objects():
    result = get_apic_readback(GetApicReadbackRequest(problems_only=True), gitlab=_ReadbackGitLab())
    assert {o["dn"] for o in result["objects"]} == {"uni/tn-sales/ap-eCommerce_AP/epg-Web_EPG",
                                                    "uni/tn-sales/brc-WebServices_Ct"}


def test_get_apic_readback_says_when_it_cut_the_list():
    result = get_apic_readback(GetApicReadbackRequest(limit=1), gitlab=_ReadbackGitLab())
    assert len(result["objects"]) == 1 and result["truncated"] is True and "contains" in result["note"]


def test_get_apic_readback_explains_a_pipeline_without_a_readback():
    result = get_apic_readback(GetApicReadbackRequest(pipeline_id=232), gitlab=_ReadbackGitLab())
    assert result["found"] is False and "apic_readback" in result["reason"]


def test_get_apic_readback_reports_an_unreadable_artifact_instead_of_failing():
    result = get_apic_readback(GetApicReadbackRequest(pipeline_id=231), gitlab=_ReadbackGitLab(broken=True))
    assert result["found"] is False and "IncompleteRead" in result["reason"]


def test_update_contract_passes_only_what_was_given():
    from mcp_server.schemas.aci_lifecycle import UpdateContractRequest
    from mcp_server.tools.aci_lifecycle import update_contract
    fake = _Recorder()
    update_contract(UpdateContractRequest(tenant="sales", name="WebServices_Ct", scope="tenant"), nautobot=fake)
    update_contract(UpdateContractRequest(tenant="sales", name="WebServices_Ct", description="d"), nautobot=fake)
    assert fake.calls == [
        ("update_contract", {"tenant": "sales", "name": "WebServices_Ct", "scope": "tenant", "description": None}),
        ("update_contract", {"tenant": "sales", "name": "WebServices_Ct", "scope": None, "description": "d"}),
    ]


def test_update_l4l7_device_passes_only_what_was_given():
    from mcp_server.schemas.aci import UpdateL4L7DeviceRequest
    from mcp_server.tools.aci import update_l4l7_device
    fake = _Recorder()
    update_l4l7_device(UpdateL4L7DeviceRequest(tenant="sales", name="FW", device_type="PHYSICAL", physical_domain="FW_PhyDom"), nautobot=fake)
    assert fake.calls == [("update_l4l7_device", {"tenant": "sales", "name": "FW", "device_type": "PHYSICAL",
                                                  "physical_domain": "FW_PhyDom", "vmm_domain": None, "description": None})]


def test_update_pbr_policy_passes_only_the_fields_given():
    from mcp_server.schemas.aci import UpdatePbrPolicyRequest
    from mcp_server.tools.aci import update_pbr_policy
    fake = _Recorder()
    update_pbr_policy(UpdatePbrPolicyRequest(tenant="sales", name="DB_PBR", description="Through FW",
                                             destinations=[{"ip": "10.0.2.253", "description": "ASA Po1 (DB)"}]), nautobot=fake)
    assert fake.calls == [("update_pbr_policy", {"tenant": "sales", "name": "DB_PBR", "description": "Through FW",
                                                 "destinations": [{"ip": "10.0.2.253", "description": "ASA Po1 (DB)"}]})]


def test_update_vlan_pool_and_logical_interface_dispatch():
    from mcp_server.schemas.aci import UpdateL4L7LogicalInterfaceRequest, UpdateVlanPoolRequest
    from mcp_server.tools.aci import update_l4l7_logical_interface, update_vlan_pool
    fake = _Recorder()
    update_vlan_pool(UpdateVlanPoolRequest(name="FW_PhyPool", alloc_mode="static"), nautobot=fake)
    update_l4l7_logical_interface(UpdateL4L7LogicalInterfaceRequest(tenant="sales", device="FW", name="db_int",
                                                                    encap="vlan-200"), nautobot=fake)
    assert fake.calls == [("update_vlan_pool", {"location": None, "name": "FW_PhyPool", "alloc_mode": "static"}),
                          ("update_l4l7_logical_interface", {"tenant": "sales", "device": "FW", "name": "db_int",
                                                             "encap": "vlan-200"})]


@pytest.mark.parametrize("graph", [None, "", "FW_SGT"])
def test_create_contract_subject_passes_the_service_graph_through(graph):
    fake = _FakeNautobotClient()
    request = CreateContractSubjectRequest(tenant="sales", contract="FW_Ct", name="Sql_Subj",
                                           filters=["Sql_Fltr"], service_graph=graph)
    create_contract_subject(request, nautobot=fake)
    name, kwargs = fake.calls[0]
    assert name == "create_contract_subject"
    assert kwargs["service_graph"] == graph
    assert "service_graph" not in kwargs["subject"]


def test_create_service_graph_passes_the_connector_bridge_domains_through():
    fake = _FakeNautobotClient()
    create_service_graph(
        CreateServiceGraphRequest(tenant="sales", name="FW_PBR_SGT", contract="DB-Backup", device="FW",
                                  consumer_logical_interface="FW_OneArm", consumer_redirect_policy="FW_PBR",
                                  provider_logical_interface="FW_OneArm", provider_redirect_policy="FW_PBR",
                                  consumer_bridge_domain="FW_SVC_BD", provider_bridge_domain="FW_SVC_BD"),
        nautobot=fake,
    )
    assert fake.calls[0][1]["consumer_bridge_domain"] == "FW_SVC_BD"
    assert fake.calls[0][1]["provider_bridge_domain"] == "FW_SVC_BD"
