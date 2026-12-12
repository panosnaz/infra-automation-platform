"""Every attribute the generator writes into the NetAsCode YAML must be read
by the Terraform resource that deploys it -- otherwise the intent stops at the
YAML, the plan shows nothing and every tool reports success.

Found live 2026-10-18 (pipeline 70): `aci_vrf.this` had never set
`description` -- not since the module's first commit -- so `create_vrf` /
`update_vrf` descriptions reached Nautobot and the YAML and never the APIC.
Its block even said "exactly like `description` above already does", which is
why a text search for the word passed: comments are stripped below.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

_MAIN_TF = Path(__file__).resolve().parents[2] / "platform" / "terraform" / "aci" / "main.tf"

# Keys the generator itself emits on each object kind (transformer.py), and
# the resource that deploys that kind.
GENERATED = {
    "aci_tenant.this": ("description",),
    "aci_vrf.this": ("description",),
    "aci_application_epg.this": ("description",),
    # Named CDP / LLDP interface policies (2026-10-30): the intent keys are the
    # provider's own (non-deprecated) attribute names.
    "aci_cdp_interface_policy.named": ("name", "admin_state", "description"),
    "aci_lldp_interface_policy.named": ("name", "receive_state", "transmit_state", "description"),
}


def _resource_body(address: str) -> str:
    rtype, name = address.split(".")
    text = _MAIN_TF.read_text(encoding="utf-8")
    match = re.search(rf'^resource "{rtype}" "{name}" {{\n(.*?)^}}', text, re.S | re.M)
    assert match, f"{address} not found in main.tf"
    return "\n".join(line.split("#", 1)[0] for line in match.group(1).splitlines())


@pytest.mark.parametrize("address", sorted(GENERATED))
def test_generated_keys_are_assigned_by_their_resource(address):
    body = _resource_body(address)
    missing = [key for key in GENERATED[address] if not re.search(rf"^\s*{key}\s*=", body, re.M)]
    assert missing == [], f"{address} never assigns {missing}: the YAML carries it, the APIC never gets it"


def test_comments_do_not_count_as_assignments():
    assert "description" not in "\n".join(line.split("#", 1)[0] for line in ["  # like `description` above"])


def test_a_policy_group_selects_the_named_cdp_and_lldp_policies():
    body = _resource_body("aci_leaf_access_port_policy_group.this")
    for rtype, key in (("aci_cdp_interface_policy", "cdp_policy"), ("aci_lldp_interface_policy", "lldp_policy")):
        assert f"{rtype}.named[each.value.{key}]" in body, f"the group never uses {rtype}.named"


def test_the_bgp_protocol_profile_exists_only_for_explicit_bgp_policies():
    """A BGP L3Out without a timers or best-path policy must not get a BGP
    Protocol Profile (bgpProtP): the APIC default timers apply without one, and
    the change owner asked that none be created unless timers differ
    (2026-10-30). Until then every BGP L3Out got an empty profile."""
    body = _resource_body("aci_l3out_bgp_protocol_profile.this")
    for_each = re.search(r"^\s*for_each\s*=(.*?)^\s*logical_node_profile_dn", body, re.S | re.M).group(1)
    assert "bgp_timers_policy" in for_each and "bgp_best_path_policy" in for_each, for_each


def test_every_vpc_domain_gets_a_vpc_domain_policy_default_unless_named():
    """2026-11-30, the user's rule: the policy is always set -- 'default' unless the domain names
    another. Unset, APIC resolves to 'default' but the GUI shows an empty field."""
    body = _resource_body("aci_vpc_explicit_protection_group.this")
    assert re.search(r"^\s*vpc_domain_policy\s*=", body, re.M), "vpc_domain_policy is never assigned"
    assert 'lookup(each.value, "vpc_domain_policy", "default")' in body
    assert "aci_vpc_domain_policy.this[each.value.vpc_domain_policy]" in body


def test_a_named_vpc_domain_policy_sets_its_dead_interval_and_description():
    body = _resource_body("aci_vpc_domain_policy.this")
    assert re.search(r"^\s*dead_intvl\s*=.*peer_dead_interval", body, re.M)
    assert re.search(r"^\s*description\s*=", body, re.M)


def test_a_pc_vpc_group_sets_lacp_cdp_and_lldp_only_when_named():
    """2026-11-30, the user's rule: a relation the NIP does not state stays unset (the GUI field
    empty); a named one is a declared policy or one of APIC's built-ins, 'default' included, by DN."""
    body = _resource_body("aci_leaf_access_bundle_policy_group.this")
    for kind, dn, resource in (("lacp", "lacplagp", "aci_lacp_policy.this"),
                               ("cdp", "cdpIfP", "aci_cdp_interface_policy.named"),
                               ("lldp", "lldpIfP", "aci_lldp_interface_policy.named")):
        attr = {"lacp": "relation_infra_rs_lacp_pol", "cdp": "relation_infra_rs_cdp_if_pol",
                "lldp": "relation_infra_rs_lldp_if_pol"}[kind]
        block = re.search(rf"^\s*{attr}\s*=\s*\((.*?)^\s*\)", body, re.S | re.M)
        assert block, f"{attr} is never assigned"
        text = block.group(1)
        assert f'lookup(each.value, "{kind}_policy", null) == null ? null' in text, f"{attr}: unset must stay unset"
        assert f"local.apic_builtin_policies.{kind}" in text and f'"uni/infra/{dn}-$' in text, attr
        assert f"{resource}[each.value.{kind}_policy]" in text, attr
        assert '"default")' not in text, f"{attr} must not fall back to an explicit default"


def test_an_access_port_group_leaves_cdp_and_lldp_unset_unless_named():
    body = _resource_body("aci_leaf_access_port_policy_group.this")
    assert '"uni/infra/cdpIfP-default"' not in body and '"uni/infra/lldpIfP-default"' not in body
    assert "local.apic_builtin_policies.cdp" in body and "local.apic_builtin_policies.lldp" in body


def test_the_service_graph_node_gets_the_same_template_type_as_the_graph():
    """Found by the user in the APIC GUI 2026-12-03: FW_SGT's node N1 showed an empty "Firewall:" field.
    The graph's `template_type` reached the template (uiTemplateType) and never the node, whose
    funcTemplateType stayed at the APIC's default, OTHER -- valid, so no fault ever showed it."""
    body = _resource_body("aci_function_node.this")
    match = re.search(r"^\s*func_template_type\s*=\s*lookup\((.*?)^\s*\)", body, re.S | re.M)
    assert match, "func_template_type is never assigned"
    assert "local.graph_node_template_types" in match.group(1) and '"template_type"' in match.group(1)


def test_every_one_node_graph_template_maps_to_a_node_template_type():
    text = _MAIN_TF.read_text(encoding="utf-8")
    block = re.search(r"graph_node_template_types = \{(.*?)\n  \}", text, re.S)
    assert block, "local.graph_node_template_types is missing"
    mapping = dict(re.findall(r"^\s*(\w+)\s*=\s*\"(\w+)\"", block.group(1), re.M))
    assert mapping == {
        "FW_ROUTED": "FW_ROUTED", "ONE_NODE_FW_ROUTED": "FW_ROUTED",
        "FW_TRANS": "FW_TRANS", "ONE_NODE_FW_TRANS": "FW_TRANS",
        "ONE_NODE_ADC_ONE_ARM": "ADC_ONE_ARM", "ONE_NODE_ADC_ONE_ARM_L3EXT": "ADC_ONE_ARM",
        "ONE_NODE_ADC_TWO_ARM": "ADC_TWO_ARM",
    }


def test_a_logical_interface_sets_its_vlan_from_the_intent():
    body = _resource_body("aci_l4_l7_logical_interface.this")
    assert re.search(r'^\s*encap\s*=\s*lookup\(each.value, "encap", null\)', body, re.M)


def test_a_subject_lets_go_of_its_graph_when_the_intent_drops_it():
    """Found 2026-12-12 (perimeter P1 anycast test, isolated state): removing `service_graph` from a
    kept subject destroyed the graph and left vzRsSubjGraphAtt behind, `missing-target` -- and a
    subject in that state deploys no rules at all. aci_contract_subject set the relation to null,
    which the provider treats as "not managed". Like the route-summarization relation, the link is
    now a resource of its own, deleted with the intent."""
    subject = _resource_body("aci_contract_subject.this")
    assert not re.search(r"^\s*relation_vz_rs_subj_graph_att\s*=", subject, re.M), \
        "the subject still sets its graph relation: null leaves a removed graph's link on the APIC"
    link = _resource_body("aci_rest_managed.subject_graph")
    assert re.search(r'^\s*class_name\s*=\s*"vzRsSubjGraphAtt"', link, re.M)
    assert re.search(r'^\s*dn\s*=\s*"\$\{aci_contract_subject\.this\[each\.key\]\.id\}/rsSubjGraphAtt"', link, re.M)
    assert re.search(r'lookup\(s, "service_graph", null\) != null', link), "one link per subject that names a graph"
    assert "tnVnsAbsGraphName = aci_l4_l7_service_graph_template.this[" in link
