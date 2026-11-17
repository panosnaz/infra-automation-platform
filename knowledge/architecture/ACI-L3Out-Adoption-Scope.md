---
title: "Adopting a whole hand-made L3Out: scope"
description: "Proposed scope for adopting an L3Out someone built by hand on the APIC into Nautobot, as one approved change."
ms.date: "2026-11-17"
type: architecture
domain: cisco_aci
status: built
tags: [adoption, l3out, ansible, nautobot]
---
# Adopting a whole hand-made L3Out: scope

**Status: built and live-verified on 2026-11-17** (see "Built" at the end). It extends
the approved adoption of [ADR-023](../adr/ADR-023-Config-Ownership-Per-ACI-Class.md) (step 3, "what can
be adopted") from single objects and whole contracts to a whole L3Out.

## What happens today

Someone builds an L3Out by hand in the APIC GUI. The next pipeline's `ansible_owner_plan` finds every
object of it without the platform label and lists each one separately in `gui-changes.json`:
the L3Out, its external EPG, each subnet, the node profile, the node, the interface profile, the
interface, each BGP peer, and so on. None of them can be adopted, except the external subnets. Those
are offered with "adopt the external EPG first", and the external EPG can't be adopted, so that is a
dead end. Approving the pipeline leaves the L3Out on the APIC, unmanaged. Nothing is deleted
(the prune never touches an object without the label).

## What a hand-made L3Out looks like on the APIC

Read live on 2026-11-17, read-only, from the two L3Outs in the lab tenant `sales` (`BGP_L3Out`: 24
objects; `OSPF_L3Out`: 27 objects):

| Class | What it is | Where Nautobot holds it (`aci_l3outs` JSON) |
|---|---|---|
| `l3extOut` | the L3Out | `name`, `description` |
| `l3extRsEctx` | its VRF | `vrf` |
| `l3extRsL3DomAtt` | its L3 domain | `domain` |
| `bgpExtP` / `ospfExtP` | the routing protocol | `protocol`; for OSPF the area and area type go in `ospf_interfaces` |
| `l3extInstP` | external EPG | `external_epgs[].name`, `description` |
| `l3extSubnet` | its subnets | `external_epgs[].subnets[]` (`ip`, `scope`, `aggregate`) |
| `fvRsProv` / `fvRsCons` | its contracts | `provided_contracts` / `consumed_contracts` |
| `l3extRsInstPToProfile` | its route-control profile | `external_epgs[].route_control_profiles[]` |
| `l3extLNodeP` | node profile | `node_profiles[].name` |
| `l3extRsNodeL3OutAtt` | border leaf | `nodes[]` (`pod_id`, `node_id`, `router_id`, `router_id_as_loopback`) |
| `ipRouteP` / `ipNexthopP` | static route and next hops | `nodes[].static_routes[]` |
| `l3extLIfP` | interface profile | `interface_profiles[].name` |
| `l3extRsPathL3OutAtt` | interface on one port | `interfaces[]` (`ip`, `svi`, `vlan`, `mode`, `mtu`, port) |
| `bgpPeerP` + `bgpAsP` + `bgpLocalAsnP` | BGP peer on that interface | `interfaces[].bgp_peers[]` |
| `ospfIfP` + `ospfRsIfPol` | OSPF on the interface profile | `ospf_interfaces[]` (`policy`) |
| `rtctrlProfile`, `rtctrlCtxP`, `rtctrlRsCtxPToSubjP` | route-control profile, its contexts and match rule | `route_control_profiles[]` |

The APIC also creates, by itself, relation objects with **no target**: `l3extRsArpIfPol`,
`l3extRsNdIfPol`, the two QoS DPP relations, `l3extRsLIfPCustQosPol`, `fvRsCustQosPol` and
`bgpRsPeerPfxPol`. Empty, they are defaults, not settings. With a target, they are a setting
Nautobot can't hold.

Nautobot's copy of these two L3Outs matched the APIC field for field (including
`allowed_self_as_count: 3` and every subnet scope). That gives a real test case: rebuilt from what the
APIC holds, they must come out equal to Nautobot's entries.

## Proposed design

The same five steps as the adoption that exists today. Only steps 2 and 3 are new.

### 1. One entry per hand-made L3Out

In `drift.py`, a hand-made `l3extOut` gets one entry with one proposal. Every hand-made object
inside it is marked "adopted together with its L3Out [id]", the way a contract's subjects already
are. The dead-end subnet offer goes away.

### 2. Rebuild the L3Out from the APIC

One subtree read of the L3Out (`query-target=subtree&rsp-prop-include=config-only`), mapped by the
table above into **one `aci_l3outs` entry, in exactly the shape Nautobot stores**. The generator
passes that JSON almost unchanged into the YAML the executor runs (only an SVI `trunk` mode and a
`shared-security` subnet scope are normalised), so the entry can be checked by the executor's
own code before anything is offered.

### 3. Check before offering: the whole L3Out or nothing

Refused with the first reason found, never adopted in part, just as for a contract:

1. **An unknown class** anywhere in the subtree (EIGRP, a loopback, a vPC or floating SVI, BFD, PIM,
   IGMP, a node-level BGP peer, a static route with IP SLA tracking, and so on): "the L3Out holds X,
   which Nautobot cannot hold".
2. **A setting Nautobot has no place for, not at its APIC default.** For example the L3Out's
   `enforceRtctrl` other than `export`, a target DSCP, an external EPG's preferred group or QoS
   class, BGP peer controls or a peer prefix policy, OSPF authentication on the interface, a
   route-control set rule. If such a setting were adopted, it would stay on the APIC, invisible to
   Nautobot and to every later plan.
3. **A reference Nautobot doesn't declare.** The VRF, the L3 domain, each contract, the OSPF
   interface policy and each match rule must already be in Nautobot. The message names what to
   adopt or create first. The executor itself refuses an undeclared L3 domain or OSPF policy, and
   an unknown contract would leave a faulted binding.
4. **An object inside that already carries the platform label.** In that case this isn't a
   hand-made L3Out, and the report says so.
5. **The executor would refuse it.** The rebuilt entry is run through `yaml_delta.l3outs()` as if it
   were a new L3Out. Any "unsupported" line refuses the adoption with that line as the reason. This
   check is what guarantees that adopting the L3Out cannot stop later pipelines.

### 4. Write it into Nautobot: one write, not many

**Recommended: one new MCP tool, `create_whole_l3out`.** It takes one L3Out in the stored shape,
with a strict schema (the keys `yaml_delta` accepts; anything else is rejected) and refuses a name
that already exists. It is one Nautobot write, so it fires the webhook once, starts one pipeline,
and can't leave half an L3Out behind. `adopt_gui_change` calls it exactly like today's single-tool
proposals. The tool is useful on its own, too: it can recreate an L3Out from a backup or another
tenant.

*Alternative: the existing tools as ordered steps* (`create_bgp_l3out` / `create_ospf_l3out`,
`create_l3out_node_profile`, `create_l3out_interface_profile`, `create_ospf_interface`,
`create_route_control_profile`, ...), like the whole-contract adoption. That needs no new tool, but
an L3Out takes three to seven writes. Each write fires the webhook, so three to seven pipelines start
and only the newest is the one to review. A failure partway leaves a partial L3Out in Nautobot.
Several of these tools also take their nested parts (external EPGs, nodes, interfaces) as unchecked
dictionaries.

### 5. The normal run follows

The pipeline that the write starts should plan **only the owner label** on the L3Out's objects:
Terraform "No changes", the Ansible dry run labels only, prune 0. That is the acceptance check, live,
for every adopted L3Out.

## In scope for the first version

| Part | Adopted |
|---|---|
| L3Out | VRF, L3 domain, description; BGP, OSPF or no routing protocol |
| External EPGs | name, description; subnets with scope and aggregate; provided and consumed contracts; route-control profile per direction |
| Node profiles | border leaves with router ID and router-ID-as-loopback; static routes with preference, BFD and next hops |
| Interface profiles | interfaces on a single port: routed, sub-interface or SVI, IP, VLAN, mode, MTU |
| BGP | peers on an interface: address, remote AS, local AS, admin state, TTL, weight, allowed self-AS count |
| OSPF | area and area type; the interface policy per interface profile |
| Route control | profiles with contexts (order, action, match rule); no set rules |

This is exactly what the Ansible executor runs today, and it covers both lab L3Outs.

## Not in the first version

Each of these is refused with its reason in the report. Each could be a later step:

- Anything the executor refuses (see ADR-023, "Not covered yet"): EIGRP, loopbacks, vPC and
  floating-SVI interfaces, BFD / PIM / IGMP / custom-QoS interface policies, set rules.
- **Hand-made parts inside an L3Out Nautobot already declares** (a node, an interface, a BGP peer
  or a static route added by hand). Tools exist for most of these, but a part needs its own
  checks. This is the next step after this one.
- **A declared L3Out changed by hand** (a setting edited): reported, not adopted.
- **A whole L3Out deleted by hand.** `delete_tenant_object` with kind `l3out` exists, but a
  bridge domain that still links to it would then point at nothing. That needs its own check.
- A hand-made match rule used by the L3Out's route control: it must be created in Nautobot first.
  No adoption exists yet for `rtctrlSubjP`.

## Secrets

The APIC never returns a BGP peer password or an OSPF key, so the report can't see them. Decided
2026-11-17: Nautobot stores a **reference** to each peer's password (`password_ref`), never the
password, which is in Vault; the approver may name the reference when adopting
(`bgp_password_refs`). See [the runbook](../runbooks/ACI-BGP-Peer-Passwords.md). OSPF authentication
on the interface is visible (`authType`) and is refused unless it is `none`.

## How it will be tested

- **Unit tests:** the two lab L3Outs, captured read-only from the APIC on 2026-11-17 (no secret is
  in that data), rebuilt and compared with Nautobot's entries; one test per refusal in step 3;
  whole-or-nothing (one bad part refuses all of it); the empty-target default relations ignored, a
  set target refused; and a positive and negative test for the report's grouping. For the new
  tool, the schema test and the dispatch test (Definition of Done 1).
- **Live, on the lab VM**, with an APIC fault snapshot before and a compare after: a throwaway BGP
  L3Out built by hand in tenant `sales` (one leaf, one SVI, one peer, one external EPG with a subnet
  and a contract); the report offers one proposal; `adopt_gui_change` writes it; the next pipeline
  plans the owner label only and is applied; the L3Out is then removed from Nautobot and the
  following pipeline's prune deletes exactly it. Fault counts must not change at any step.

## Decided (2026-11-17)

1. One new tool, `create_whole_l3out`.
2. Nautobot stores a reference to each BGP peer's password; the password stays in Vault.

## Built

- `drift.py`: the rebuild, the checks of step 3, and the grouping; `create_whole_l3out` (MCP), added
  to the adoption tools; `adopt_gui_change` takes `bgp_password_refs`.
- BGP peer passwords end to end: `password_ref` on `create_bgp_peer` and in `create_whole_l3out`, the
  executor (`yaml_delta.py`, `apply.yml`), Vault loading (`load-vault-creds.sh`). `create_bgp_peer`
  now replaces a peer of the same address instead of adding a second one.
- Live-verified on a throwaway BGP L3Out (pipelines 171, 174, 175, 177, 178); the evidence is in
  [ADR-023](../adr/ADR-023-Config-Ownership-Per-ACI-Class.md). The first live run (pipeline 171) refused
  the L3Out on a static route's `fromPfxLen` `0`, an APIC default the object model had not shown;
  fixed the same day. OSPF L3Outs, route control and the refusals are unit-tested only.
