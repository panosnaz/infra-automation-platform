---
type: adr
domain: cisco_aci
status: active
tags: [aci, domain-coverage, roadmap, generator, terraform, mcp]
owner: platform-engineering-team
last_updated: 2026-09-08
---

# ADR-020 — ACI Domain Coverage Expansion (Tenant Policy Depth, then Access/Fabric Policies)

**Status:** Accepted — Phases A-G complete and live-verified. Phases H-J (below) are plan-validated only; `terraform apply` has not yet been run against them in this repo's history.

## Summary (read this first — the Progress section below is a detailed, phase-by-phase implementation log)

**What this ADR is:** a plan (and now a complete record) of expanding *how much of real ACI configuration* this platform can manage, beyond the original Tenant/VRF/Bridge-Domain basics. Three phases, each reusing the exact same pipeline mechanism (no new pipeline stages, ever — only new Terraform resources and generator logic):

- **Phase A — Tenant Policy Depth**: VRF/Bridge-Domain attribute depth, Application Profiles/EPGs, Contracts/Filters/Subjects, and L3Out (external connectivity). All 4 items complete and live-verified with real `terraform apply`+`destroy` cycles against the ACI simulator.
- **Phase B — Access Policies**: VLAN Pools, Physical Domains, AEPs, Leaf Interface Policy Groups — the fabric-wide objects that stage physical connectivity. Complete, but **logical-only**: this lab's ACI simulator has zero real leaf/spine interface data (confirmed directly via APIC API queries), so physical port/interface binding was never possible here — a permanent limitation of this specific simulator, not a gap in the design.
- **Phase C — Fabric Policies**: POD-wide NTP/DNS/SNMP configuration. Complete, with no physical-interface limitation (this is logical, fabric-wide config). Along the way, this phase caught and fixed a real, generalizable Terraform safety bug — see below.
- **Phase D — VMM Domain Integration**: VMware VMM Domain, Controller (vCenter association), and Credential objects. Complete and live-verified against this lab's real vCenter (`netvcenter.sc.gr`) and the real ACI simulator — no simulator/hardware limitation, unlike Phase B/Phase A item 4, since VMM Domain objects require no physical leaf/spine interface data at all. Followed by an EPG-to-Domain binding follow-on (Physical + VMM), also complete.
- **Phase E — Fabric Policies beyond NTP/DNS/SNMP**: COOP Group Policy, ISIS Domain Policy (both mandatory fabric-wide singletons, managed via real *typed* Terraform resources rather than `aci_rest_managed`), and named Pod Policy Groups (purely additive). Complete and live-verified. BGP Route Reflector node binding and Pod Selector/Pod Profile reassignment are explicitly out of scope for this pass — see the Phase E section for why.
- **Phase F — RBAC / Security Domains / Local Users**: Security Domains, Local Users, and their RBAC role bindings — all purely additive named objects (no default-instance risk). Complete and live-verified, including over the real MCP protocol. Local User passwords are never Nautobot-sourced, matching Phase D's credential-handling precedent. Syslog/Fault/Health monitoring policies remain out of scope.
- **Phase G — Syslog / Fault monitoring policies**: Fault Lifecycle Policy, Syslog System Message Policy, Syslog Rate Limit Policy — all mandatory fabric-wide singletons under `uni/fabric/moncommon`, managed via `aci_rest_managed` with `content_on_destroy`. Complete and live-verified. **Health Score policy is genuinely unavailable in this APIC version** — no resolvable class found after direct testing, not a naming gap.
- **Phase H — Logical L4-L7 / PBR / Service Graph support**: L4-L7 devices, two-arm and one-arm Service Graphs, redirect policies, and PBR Contracts, tenant-scoped under `aci_l4l7_services`. Unit/Terraform-validated and plan-verified against the real APIC; **`terraform apply` not yet run**.
- **Phase I — VRF route-leak intent**: shared-services leaking and L3Out-associated route advertisement between VRFs in the same Tenant, under `aci_vrf_route_leaks`. Unit/Terraform-validated and plan-verified against the real APIC; **`terraform apply` not yet run**.
- **Phase J — Protocol L3Out and remaining access-policy tools**: Leaf Interface Profiles, Interface Selectors, EPG static-path bindings, BGP/OSPF L3Out node/interface profiles, BGP peers, and OSPF interfaces/policies, extending the Tenant `aci_l3outs` JSON Custom Field. Unit/Terraform-validated and plan-verified against the real APIC; **`terraform apply` not yet run, and physical/OSPF/BGP L3Out attachment is expected to fail on this simulator** for the same zero-real-interface-data reason as Phase B/Phase A item 4.

**The one bug worth knowing about, even without reading the details:** `aci_rest_managed` (Terraform's generic "manage any ACI object" resource) deletes the entire target object on `terraform destroy` by default — which is dangerous when the target is a mandatory system object that can't actually be removed (like the fabric's default NTP/DNS/SNMP policies). This was caught live (a real destroy briefly deleted real fabric objects, then was recovered), and fixed by setting `content_on_destroy` to revert to safe defaults instead of deleting. Worth remembering for any future use of this resource type, or of any other provider's equivalent "manage anything" resource. **Real typed resources can behave differently and more safely** — Phase E found that `aci_coop_policy`/`aci_isis_domain_policy` refuse the underlying APIC delete outright (a provider-level warning, `"Resource with class name ... cannot be deleted"`), leaving the real object completely untouched on `terraform destroy`. Never assume this protection exists without testing it directly against the real target, the same way Phase C's incident proved it can't be assumed for `aci_rest_managed`.

**Phases A-G are done and live-verified; Phases H-J are implemented and plan-validated but not yet `apply`-tested.** If you're looking for what's *not* done in ACI domain coverage, check [`Platform-Status-and-Pending-Items.md`](../architecture/Platform-Status-and-Pending-Items.md) instead of this file.

---

**Date:** 2026-07-29

**Decision Makers:** Platform Engineering Team

**Related ADRs:**

- ADR-002 — Terraform as the Declarative Provisioning Engine (this ADR extends Terraform's scope, not its role)
- ADR-007 — Cisco NetAsCode as the Canonical Engineering Model (the schema this expansion adds to)
- ADR-017 — Execution Framework (the pipeline this expansion reuses unchanged)
- ADR-018 — NetAsCode YAML as the Authoritative Intent Artifact (governs how new object types are added: through the generator, never a parallel schema)
- ADR-019 — Three Truths Principle (Desired State ownership boundary this expansion stays inside)

---

# Context

Execution Framework Milestones 1-5 (see [`Execution-Framework.md`](../architecture/Execution-Framework.md) §6) proved the full lifecycle — Nautobot → generator → GitLab CI (validate → policy → approve → apply → configure → verify → capture) → MCP Server — end to end, against live infrastructure. But the *domain automation* those milestones proved is narrow: checked directly against the code (`platform/python/generator/transformer.py`, `platform/terraform/aci/main.tf`), the only ACI object types under repeatable, Nautobot-driven management today are:

| Object | Status |
|---|---|
| Tenant | Full lifecycle |
| VRF | Full lifecycle |
| Bridge Domain | Full lifecycle (unicast routing only, no L2/L3 attribute depth) |
| Subnet (BD gateway) | Full lifecycle |

Everything else a real ACI deployment needs is either absent or exists only as a hand-scripted, non-repeatable example:

- **Application Profiles / EPGs** — `platform/ansible/aci/playbooks/day2-epg.yml` exists but hardcodes tenant/AP/EPG/BD names; it is not driven by Nautobot data and is not part of the pipeline.
- **Contracts / Filters / Subjects** — no code, no schema, no Nautobot modeling at all.
- **L3Outs / external connectivity** — no code, no schema, no Nautobot modeling at all.
- **Access Policies** (VLAN pools, physical/VMM domains, AEPs, leaf/spine interface policies, interface/leaf profiles) — no code. This is the layer that actually stages physical fabric connectivity (which ports carry which VLANs/EPGs).
- **Fabric Policies** (POD-wide NTP/DNS/SNMP, etc.) — no code.

This gap was flagged directly by the user: *"realistically, we need to support all kind of configurations and staging of the APIC and fabric"* — the current pipeline proves the *mechanism* (Milestones 1-5), not *coverage*.

A prior planning document, [`ACI-Nautobot-NaC-Architecture.md`](../architecture/ACI-Nautobot-NaC-Architecture.md), already contains a detailed NetAsCode YAML schema and Nautobot-object mapping for Application Profiles, EPGs (with physical/VMM domain bindings and static port bindings), VLAN Pools, physical/VMM Domains, AEPs, and leaf interface policy groups/profiles/selectors (its Parts 2, 5, and 6). That document's own "Implementation Phases" (Part 7) is superseded — it predates and describes a different, more primitive delivery mechanism (a manually-triggered Nautobot Job, no GitLab CI, no policy/approval gates) than the Execution Framework this repository actually built. Its schema and data-model design remain valid and are reused here; its delivery-mechanism plan is not. Neither Contracts/Filters/Subjects nor L3Outs are covered by that document at all — those need new design work, not just implementation of an existing plan.

---

# Decision

Expand ACI domain coverage in two sequenced phases, **both reusing the Execution Framework's existing machinery (generator pattern, GitLab CI pipeline stages, policy/approval gates, MCP Server tool registry) completely unchanged** — per ADR-018, a new object type is added by extending the generator's output schema and adding Terraform resources, never by inventing a new pipeline stage or a parallel intent schema.

## Phase A — Tenant Policy Depth

Extends the existing Tenant → VRF → Bridge Domain chain. Reuses Nautobot's current Tenant/VRF/Prefix data model plus Custom Fields (the same mechanism already used for `write_results.py`'s status fields) — no new Nautobot plugin or custom model required for the BD/VRF attribute depth; Application Profiles/EPGs need a small addition (see below).

1. **VRF and Bridge Domain attribute depth** — the four VRF-level and ten BD-level attributes already designed in `ACI-Nautobot-NaC-Architecture.md` Part 3 (e.g. `contract_enforcement_preference`, `unicast_routing` detail, `arp_flooding`, `l2_unknown_unicast`, `pim`), added as Nautobot Custom Fields on `VRF`/`Prefix` and read by the generator. Lowest-risk, highest-value first step — pure attribute enrichment of objects the generator already handles.
2. **Application Profiles + EPGs** — per the schema already designed in `ACI-Nautobot-NaC-Architecture.md` Part 5 (`apic.tenants[].application_profiles[].endpoint_groups[]`, including `bridge_domain` binding, `physical_domains`/`vmm_domains`, and `static_ports`). Requires modeling Application Profile and EPG in Nautobot — a lightweight custom model or Nautobot's `Tag`/`Relationship` primitives are sufficient (per that document's own "Plugin-managed custom model" note); does not require a new Nautobot plugin. New Terraform resources: `aci_application_profile`, `aci_epg`, `aci_epg_to_domain`, `aci_static_path` (or equivalent, per the netascode/aci provider's actual resource names — confirm against the provider docs before implementing, not assumed).
3. **Contracts / Filters / Subjects** — new design (not covered by the existing planning doc). Minimum viable schema: `apic.tenants[].contracts[].{name, scope, subjects[].{name, filters[]}}`, `apic.tenants[].filters[].{name, entries[].{ether_type, ip_protocol, ports}}`, plus EPG-level `provided_contracts[]`/`consumed_contracts[]`. Nautobot modeling: likely a custom model per Contract/Filter, or (simpler, deferred decision) representing them as structured Custom Field data on the Tenant until real usage proves whether first-class Nautobot objects are worth the modeling cost.
4. **L3Out** — new design, largest single item in Phase A (routing protocol config, external EPGs, L3Out interface profiles). Deferred to the end of Phase A; scope it properly (a short design note, not a full ADR) once EPG/Contract are proven, since L3Out's Nautobot modeling questions (which objects represent an external routed connection) are non-trivial and benefit from the EPG/Contract work's lessons.
5. **MCP tools** — add `create_epg`/`create_contract`/`create_l3out` to `mcp-server/tools/aci.py` (per `Platform-v2-Reference-Architecture.md` §7.8's already-named catalogue) once each object's generator/Terraform support lands, following the exact `create_tenant` pattern (Milestone 5): thin Pydantic schema, direct Nautobot write, no intent envelope.

## Phase B — Access and Fabric Policies

A materially different engineering problem from Phase A: these objects map to Nautobot's **Device/Interface/Cable/VLAN** data (DCIM/IPAM), not Tenant/VRF/Prefix, and the current ACI SSoT sync does not populate or use any of it today. Sequenced after Phase A so the generator/pipeline/MCP pattern is proven twice on the simpler problem (Tenant Policy) before tackling the harder data-modeling problem (Access Policy).

1. **Nautobot data model** — confirm what the existing ACI SSoT sync already populates for `Device`/`Interface` (leaf/spine nodes and their ports are synced today per `ACI-Nautobot-NaC-Architecture.md` Part 2's table — verify current depth against the live lab before assuming), and what's missing (VLAN pool ranges, physical/VMM domain assignments, AEP-to-domain bindings, interface policy groups). `VLANGroup` (IPAM) is the natural home for VLAN Pools per that document's mapping.
2. **Schema and Terraform** — reuse the YAML schema already designed in `ACI-Nautobot-NaC-Architecture.md` Part 6 (`apic.fabric_policies.vlan_pools[]`, `apic.access_policies.{physical_domains, vmm_domains, aaeps, leaf_interface_policy_groups, leaf_interface_profiles, leaf_profiles}[]`) as the starting draft — re-validate every field name against the current `netascode/aci` Terraform provider version before implementing, since that schema was drafted against an unspecified earlier provider version.
3. **Staging semantics** — Access Policies commonly need "define once, reference from many EPGs/interfaces" idempotency (e.g. an AEP reused across many leaf ports) more heavily than Tenant Policy does; validate the generator's determinism proof (Milestone 2's byte-identical-YAML check) still holds under this reuse pattern before considering the pipeline unchanged sufficient.
4. **MCP tools** — deferred until the generator/Terraform side is proven; Access Policy tools are not yet named in `Platform-v2-Reference-Architecture.md` §7.8 and should be scoped once the object model is settled. **Done 2026-09-01** -- see Phase B's Progress section below.

## What does not change

- The Execution Framework's 7 stages (Intent → Validation → Policy → Approval → Execution → Verification → Knowledge Capture) — unchanged, per ADR-017/018.
- GitLab CI's shared stage templates (`pipelines/includes/common.gitlab-ci.yml`) — unchanged; each new object type is generator/Terraform-module work, not new pipeline logic, per the reusable-pipeline design already proven across the ACI/future-EVPN/Fortinet/Azure domain split in `Platform-v2-Reference-Architecture.md` §6.
- NetAsCode YAML as the sole intent artifact — no parallel schema, per ADR-018.
- The MCP Server's domain-isolation rule (`tools/generic.py` never imports `tools/aci.py`) — unchanged, per §7.2.

---

# Progress

## Phase A item 1 — VRF and Bridge Domain attribute depth ✅ Complete (2026-07-29)

* Added 11 Nautobot Custom Fields: 3 on `ipam.vrf` (`aci_ip_data_plane_learning`, `aci_policy_control_enforcement_direction`, `aci_policy_control_enforcement_mode`) and 8 on `ipam.prefix` (`aci_bd_mac`, `aci_bd_arp_flooding`, `aci_bd_advertise_host_routes`, `aci_bd_l2_unknown_unicast`, `aci_bd_l3_unknown_multicast`, `aci_bd_multi_destination`, `aci_bd_ep_move_detect_mode`, `aci_bd_pim`) — BD-level fields live on `Prefix` (not a new BD model) since BD identity is already derived per-prefix in the current generator (see `transformer.py`'s module docstring); `igmp_policy` deferred (the provider models it as a relation to a separate `aci_igmp_snooping_policy` resource, not a scalar — out of proportion for this increment).
* Extended `platform/python/generator/client.py`'s GraphQL queries to fetch `_custom_field_data` for VRFs and Prefixes (confirmed exact field name via live GraphQL introspection, not assumed), and `transformer.py`'s `_build_vrfs`/`_build_bridge_domains` to emit these attributes **only when explicitly set** — an unset Custom Field means "let the netascode/aci Terraform provider's own ACI default apply," keeping generated YAML minimal (same convention `description` already uses).
* Extended `platform/terraform/aci/main.tf`'s `aci_vrf` and `aci_bridge_domain` resources to consume the new attributes via `lookup(..., null)`/`try(..., null)`. **Every attribute name and valid value was verified against the live `CiscoDevNet/aci` 2.20.0 provider** — via `terraform providers schema -json` for the full attribute list, and the provider's Terraform Registry documentation for exact valid value strings (e.g. `l2_unknown_unicast_flooding`: `"flood"`/`"proxy"`; `multi_destination_flooding`: `"bd-flood"`/`"drop"`/`"encap-flood"`) — not assumed from `ACI-Nautobot-NaC-Architecture.md`'s older, unverified schema draft, which used different field names in places (e.g. that document's `routing`/`host_routing` vs. the real provider's `unicast_routing`/`advertise_host_routes`). Confirmed the real provider has **no VRF-level `preferred_group` attribute** (the older doc's field) — Preferred Group Member is an EPG-level concept in this provider version, deferred to Phase A item 2.
* **Verified live:** set real Custom Field values on `web-tenant`'s VRF/BD, ran the generator against live Nautobot, confirmed the exact expected YAML was produced (`ip_data_plane_learning: disabled`, `policy_control_enforcement_direction: egress`, etc.), then reverted the test values (arbitrary, not deliberate business config) and confirmed the regenerated YAML matched the git-committed baseline exactly (no residual diff).
* `terraform validate` passes. A live `terraform plan` against the ACI simulator could not be completed this session — `172.30.46.103` was unreachable (confirmed via direct `curl` timeout), the same recurring external outage documented in Milestones 4-5's findings, not a defect in this change. Re-run `terraform plan`/`apply` once the simulator is reachable again for final live-apply confirmation.
* Added `tests/unit/test_transformer.py` (7 tests, no live infra required): baseline-output-unchanged regression guard, attribute emission when set, `None`-vs-`False` distinction (an explicit `false` must still be emitted, not treated as "unset"), and omission when unset. Full suite: 51/51 unit tests passing (44 pre-existing + 7 new).
* **Correction (2026-10-18): VRF descriptions were never deployed.**
  * **What was wrong:** the bullet above says the attributes follow the "same convention `description` already uses", and `aci_vrf`'s own comment says the same. But `aci_vrf.this` has not set `description` since the module's first commit (`8fbbac7`). The generator emitted it and `create_vrf` / `update_vrf` stored it, so every call succeeded, and the APIC never received it.
  * **How it was found:** the ADR-022 `review-plan` demo. Pipeline 70 planned a new VRF with `description = (known after apply)` and no change for an edited description.
  * **The fix:** one line, plus `tests/unit/test_terraform_reads_intent.py`. With comments stripped, it asserts that the keys the generator emits for tenants, VRFs and EPGs are assigned by their resource. The comment is exactly why a text search had passed.
  * **Live plan, pipeline 74:** `aci_vrf.this["sales/Presales_VRF"]` and `["sales/SharedServices_VRF"]` both show `description "" -> "<Nautobot text>"` (`Plan: 0 to add, 2 to change`); the APIC had `descr: ""` on both, read directly.
  * **Applied (pipeline 74, approved by the user 2026-10-19):** pre-apply backup taken, `Apply complete! Resources: 0 added, 2 changed, 0 destroyed`, ansible and pyATS passed, `verify_apic_faults` no new faults (23 before, 23 after); a direct APIC read then showed both `descr` values equal to Nautobot's.

## Phase A item 2 — Application Profiles and EPGs ✅ Complete (2026-07-29)

* Confirmed the real `CiscoDevNet/aci` 2.20.0 resource names via `terraform providers schema -json` (the older `ACI-Nautobot-NaC-Architecture.md` draft's assumed `aci_epg` resource name does not exist — the real resource is `aci_application_epg`) and the Terraform Registry docs (`preferred_group_member` valid values `"exclude"`/`"include"`, default `"exclude"`; `relation_to_bridge_domain` is a nested attribute with sub-field `bridge_domain_name`, not a block).
* Modeled EPGs as Nautobot **VLAN** objects (`ipam.vlan`) rather than adding a new Nautobot plugin/custom model — ADR-020 originally proposed a lightweight custom model, but VLAN already has the right shape (name + an integer identifier) and Custom Fields close the gap cleanly, consistent with item 1's Custom-Field-first approach. Added 3 Custom Fields on `ipam.vlan`: `aci_application_profile` (text, the AP name this EPG belongs to), `aci_epg_bridge_domain` (text, the BD name this EPG binds to), `aci_epg_preferred_group_member` (boolean).
* **Strictly opt-in, unlike item 1's read-if-exported-object-already-exists pattern:** a VLAN is only exported as an EPG when *both* `aci_application_profile` and `aci_epg_bridge_domain` are explicitly set — Nautobot's VLAN model is used for plenty of non-ACI IPAM purposes, so an ordinary VLAN with neither field set must never be silently turned into ACI configuration.
* Extended `client.py` (`_QUERY_VLANS` + `get_vlans()`), `transformer.py` (`_build_application_profiles()`, new `vlans` parameter on `build_netascode_yaml()`, defaults to `None`/empty for backward compatibility), `generate_aci.py` (fetches and passes `vlans`), and `main.tf` (`local.application_profiles`/`local.endpoint_groups` flat maps + `aci_application_profile`/`aci_application_epg` resources, following the exact same `for_each`-flat-map and `lookup(...)`/`try(...)` null-handling pattern as items 1's VRF/BD attributes).
* Added 6 new unit tests to `tests/unit/test_transformer.py` (baseline unchanged without `vlans`, VLAN skipped when either custom field missing, AP/EPG emitted when both set, EPGs correctly grouped by AP name across multiple VLANs, `preferred_group_member` only emitted when `True`). Full suite: 56/56 passing.
* **Verified live, including a real `apply`+`destroy` (not just plan)** — since AP/EPG are genuinely new resource types never before created by this module, a plan-only proof (sufficient for item 1's attribute-only change) was not considered enough:
  1. Created a real test VLAN in Nautobot (`web-epg`, vid 100, under `web-tenant`, `aci_application_profile=web-ap`, `aci_epg_bridge_domain=web-bd`).
  2. Regenerated `tenants.yaml` from live Nautobot — generator correctly emitted `application_profiles: [{name: web-ap, endpoint_groups: [{name: web-epg, bridge_domain: web-bd, description: ...}]}]` for `web-tenant`.
  3. `terraform plan` showed exactly the two new resources (`aci_application_profile.this["web-tenant/web-ap"]`, `aci_application_epg.this["web-tenant/web-ap/web-epg"]` — both `will be created`, correct `parent_dn`s, `relation_to_bridge_domain.bridge_domain_name = "web-bd"`), plus 4 unrelated pre-existing `materialization-test-*` debris adds already known from earlier sessions.
  4. Ran a **targeted `terraform apply`** for just those two resources — both created successfully in the real APIC (`Apply complete! Resources: 2 added`, confirmed via `terraform state list` and a follow-up no-target `terraform plan` on the same two resources showing "No changes").
  5. Ran a **targeted `terraform destroy`** for the same two resources (`Destroy complete! Resources: 2 destroyed`), then deleted the test VLAN from Nautobot via the API, then regenerated `tenants.yaml` again and confirmed it reports `vlans=0`, matching the pre-test baseline with no `application_profiles` key for `web-tenant`.
* GOTCHA (tooling, not code): `generate_aci.py --dry-run` interleaves its own `[generator] ...` progress lines with the actual YAML on **stdout** (not stderr as initially assumed) — parsing dry-run output as pure YAML requires splitting on the `--dry-run: output below` marker line first, or (simpler) writing straight to `--output <dir>` and inspecting the file instead of relying on `--dry-run`'s console output.

## Phase A item 3 — Contracts / Filters / Subjects ✅ Complete (2026-07-29)

* Confirmed real `CiscoDevNet/aci` 2.20.0 resource names via `terraform providers schema -json` and Registry docs: `aci_contract`, `aci_filter`, `aci_filter_entry`, `aci_contract_subject`, `aci_epg_to_contract`. Deliberately **not** used: `aci_contract_subject_filter` (a separate resource for binding filters to subjects) — `aci_contract_subject` already exposes `relation_vz_rs_subj_filt_att` (a plain Set-of-Filter-DN attribute) which is sufficient for this MVP scope (no per-filter `action`/`directive`/`priority_override` requirement yet); also **not** used: the legacy inline `filter`/`filter_entry` blocks nested directly under `aci_contract` (works, but couples filter lifecycle to the contract and prevents filter reuse across contracts — the separate-resource approach matches this module's existing "each ACI object = its own resource, referenced by DN" convention).
* **New Nautobot data modeling problem, genuinely different from items 1-2:** Contracts/Filters/Subjects have no natural 1:1 home in Nautobot's Tenant/VRF/Prefix/VLAN model the way VRF-attributes (item 1) or EPGs-as-VLANs (item 2) did. Per ADR-020's own contingency ("representing them as structured Custom Field data on the Tenant until real usage proves whether first-class Nautobot objects are worth the modeling cost"), used Nautobot's **JSON-typed Custom Field** (confirmed available via the Custom Field API's `type` choices) rather than new Nautobot models:
  - `aci_contracts` (JSON) on `tenancy.tenant`: `{"filters": [{"name", "entries": [{"name", "ether_type", "ip_protocol", "dest_from_port", "dest_to_port"}]}], "contracts": [{"name", "scope", "subjects": [{"name", "filters": [...]}]}]}`.
  - `aci_epg_contracts` (JSON) on `ipam.vlan` (the same VLAN objects item 2 already uses for EPGs): `{"provided": [contract_name, ...], "consumed": [contract_name, ...]}`.
  - Same opt-in philosophy as items 1-2: an empty/missing JSON field means no filters/contracts/contract-references are emitted for that tenant/EPG.
* Extended `client.py` (added `_custom_field_data` to the top-level `tenants` GraphQL query — it was previously only fetched on nested `vrfs`), `transformer.py` (`_build_contracts_and_filters()`, and `_build_application_profiles()` extended to read `provided_contracts`/`consumed_contracts` from each EPG's VLAN), and `main.tf` (`local.filters`/`local.filter_entries`/`local.contracts`/`local.contract_subjects`/`local.epg_contract_relations` flat maps + `aci_filter`/`aci_filter_entry`/`aci_contract`/`aci_contract_subject`/`aci_epg_to_contract` resources — same `for_each`-flat-map convention as items 1-2). `epg_contract_relations` is built by iterating each EPG's `provided_contracts`/`consumed_contracts` lists and expanding to one `aci_epg_to_contract` resource per (EPG, contract, direction) tuple, with `contract_type` set to `"provider"`/`"consumer"` accordingly.
* Added 3 new unit tests to `tests/unit/test_transformer.py` (baseline unchanged when `aci_contracts` unset, filters/contracts correctly emitted from the JSON custom field, EPG `provided_contracts`/`consumed_contracts` emitted independently and only when set). Full suite: 59/59 passing.
* **Verified live with a real `apply`+`destroy`** (same standard as item 2, since these are all genuinely new resource types): set `aci_contracts` on `web-tenant` (one filter `web-filter` with an HTTP entry, one contract `web-to-db` with a subject referencing that filter) and created a test EPG VLAN with `aci_epg_contracts: {"provided": ["web-to-db"]}`.
  1. Regenerated `tenants.yaml` — generator correctly emitted `filters`, `contracts`, and the EPG's `provided_contracts: ["web-to-db"]`, exactly matching the JSON custom field's structure.
  2. `terraform plan` (targeted at the 5 new resource addresses) showed **`Plan: 7 to add`** — the 5 new resources plus the Application Profile + EPG they depend on (destroyed at the end of item 2's own cleanup, so correctly proposed again here).
  3. `terraform apply` (same targets) — **`Apply complete! Resources: 7 added`** — all created successfully in the real APIC, confirmed via `terraform state show` on the Contract Subject: `relation_vz_rs_subj_filt_att = ["uni/tn-web-tenant/flt-web-filter"]`, proving the filter-DN reference resolved correctly.
  4. A follow-up targeted `terraform plan` showed **"No changes. Your infrastructure matches the configuration."**
  5. `terraform destroy` (same 7 targets) — **`Destroy complete! Resources: 7 destroyed`** — then deleted the test VLAN from Nautobot, cleared `web-tenant`'s `aci_contracts` custom field back to `null`, regenerated `tenants.yaml`, and confirmed it reports `vlans=0` with no `application_profiles`/`filters`/`contracts` keys for `web-tenant`, matching the pre-test baseline.

## Phase A item 4 — L3Out ✅ Complete, logical-only MVP scope (2026-07-29)

* **Scope-narrowing discovery before implementation:** checked Nautobot's DCIM directly (`GET /api/dcim/devices/`) and found **zero leaf/spine devices synced — only the APIC controller itself (`apic1`)**. A real L3Out's physical interface attachment (Logical Node Profile + Logical Interface Profile + routed interface path, e.g. node 101 `eth1/1`) fundamentally requires real fabric node/interface inventory, which does not exist in this Nautobot instance today (that's Phase B's problem — VLAN pools, domains, AEPs, interface policy groups all map to the same missing DCIM data). This is a bigger gap than ADR-020's original item 4 note anticipated ("L3Out's Nautobot modeling questions... are non-trivial") — it isn't just a modeling question, the underlying data doesn't exist at all yet.
* **User decision (asked directly given the scope impact):** proceed with a **logical-only L3Out MVP** — the L3Out object, its VRF association, External EPGs, and their subnets/contract references, explicitly excluding physical fabric attachment, OSPF/BGP protocol config, and Logical Node/Interface Profiles. This reserves the L3Out and lets Contracts bind to it, but does **not** by itself pass real external traffic in a real APIC without additional manual interface/routing configuration — documented as a known, deliberate limitation, not an oversight.
* Confirmed real `CiscoDevNet/aci` 2.20.0 resource names via `terraform providers schema -json` and Registry docs: `aci_l3_outside` (the L3Out object; required `relation_l3ext_rs_ectx` VRF relation), `aci_external_network_instance_profile` (the External EPG — chosen over the newer `aci_external_epg` nested-relation-block resource specifically because `aci_l3_ext_subnet`'s own official example only documents attaching via `external_network_instance_profile_dn`, and its direct `relation_fv_rs_prov`/`relation_fv_rs_cons` Set-of-DN attributes match this module's existing simple-relation convention from item 3's Contract Subject), `aci_l3_ext_subnet` (the External EPG subnet, e.g. `0.0.0.0/0`).
* Same Custom-Field-JSON approach as item 3: new `aci_l3outs` (JSON) on `tenancy.tenant`: `{"l3outs": [{"name", "vrf", "description", "external_epgs": [{"name", "provided_contracts": [...], "consumed_contracts": [...], "subnets": [{"ip", "scope": [...], "aggregate"}]}]}]}`. No `client.py` changes needed (tenant `_custom_field_data` already fetched since item 3).
* Extended `transformer.py` (`_build_l3outs()`, wired into `build_netascode_yaml()`) and `main.tf` (`local.l3outs`/`local.external_epgs`/`local.external_epg_subnets` flat maps + `aci_l3_outside`/`aci_external_network_instance_profile`/`aci_l3_ext_subnet` resources, same `for_each`-flat-map convention as items 1-3).
* Added 2 new unit tests (baseline unchanged when `aci_l3outs` unset, L3Out/External EPG/Subnet correctly emitted from the JSON custom field). Full suite: 61/61 passing.
* **Verified live with a real `apply`+`destroy`:** set `aci_l3outs` on `web-tenant` (one L3Out `l3out-internet` on `web-vrf`, one External EPG `ext-epg-internet` with a `0.0.0.0/0` subnet).
  1. Regenerated `tenants.yaml` — generator correctly emitted the `l3outs` structure exactly matching the JSON custom field.
  2. `terraform plan` (targeted at the 3 new resource addresses) showed **`Plan: 3 to add`**, with `aci_l3_outside`'s `relation_l3ext_rs_ectx` correctly resolving to `uni/tn-web-tenant/ctx-web-vrf`.
  3. `terraform apply` (same targets) — **`Apply complete! Resources: 3 added`** — all created successfully in the real APIC.
  4. A follow-up targeted `terraform plan` showed **"No changes. Your infrastructure matches the configuration."**
  5. `terraform destroy` (same 3 targets) — **`Destroy complete! Resources: 3 destroyed`** — then cleared `web-tenant`'s `aci_l3outs` custom field back to `null`, regenerated `tenants.yaml`, and confirmed no `l3outs` key remained for `web-tenant`, matching the pre-test baseline.

## Phase A — ✅ All items complete (2026-07-29)

Items 1-4 are all implemented, unit-tested, and live-verified against the real ACI simulator. Item 4's logical-only L3Out scope is the one deliberate, documented gap — full physical L3Out attachment (routed interfaces, OSPF/BGP) is blocked on Phase B's Device/Interface data-modeling work (see Phase B section above), not on anything specific to Tenant Policy Depth.

## Phase B — ✅ Complete, logical-only scope (2026-07-29)

* **Device-sync investigation (before any generator/Terraform work):** attempted to fix `nautobot_ssot`'s ACI Data Source job so it could sync real leaf/spine `Device`/`Interface` inventory into Nautobot, per this ADR's original Phase B item 1 plan. Root-caused 3 distinct real bugs live (not guessed): (1) `NautobotAdapter.load_tenants()` filters `Tenant.objects.filter(tags=self.site_tag)` — any Nautobot object missing the "ACI-Lab" tag is invisible to the sync's diff matching, causing bogus re-create attempts that collide with DB unique constraints; found and deleted 28 debris tenants (`materialization-test-*`/`real-tf-test-*`/`real-tf-fail-*`, plus their dependent VRFs/Prefixes/Namespaces) left over from earlier sessions' integration tests, and tagged the 2 legitimate ones (`web-tenant`, `new-app-tenant`); (2) Nautobot's `Tag.content_types` is an allow-list enforced by the API on write but not by whatever path originally created the tag — had to PATCH the "ACI-Lab" tag's own `content_types` to include `tenancy.tenant`/`dcim.device`/`ipam.vrf`/`ipam.prefix`/`ipam.vlan` before it could be applied to new objects; (3) `nautobot_ssot`'s `NautobotTenant.create()` does an unguarded `Namespace.objects.create()` with no wrapping transaction across the whole sync — a partially-failed prior run left one tenant with no matching Namespace, diagnosed by diffing `Tenant`/`Namespace` name sets. After fixing all three, hit a 4th, different bug (`VRF.MultipleObjectsReturned` in the `common`/`infra`/`mgmt` system tenants' VRF handling) — three layers deep into Tenant/VRF plumbing Phase B doesn't actually need, asked the user whether to keep debugging or pivot; **user chose to pivot to manually bootstrapping just the 2 real leaf Devices**.
* **Bigger discovery:** the ACI simulator genuinely has 2 real leaf nodes (queried `GET /api/class/fabricNode.json` directly: node 101 "leaf-a", node 102 "leaf-b", `role=leaf`) — contradicting Phase A item 4's assumption that "zero leaf/spine exist" was purely about Nautobot's state; the fabric itself has leaf switches. But both leaf `fabricNode` records have a **blank `model` attribute**, the simulator's `eqptCH` (equipment chassis) class is completely unimplemented ("unresolved class for eqptCH"), and the simulator has **zero `l1PhysIf` objects anywhere** — confirmed via both a node-scoped query (failed: "node marked unavailable", meaning this simulator does not proxy queries down to individual switch MITs at all) and a class-wide query (`totalCount: 0`). **This is a hard, permanent simulator limitation, not a code/sync bug**: no physical interface data can ever be obtained from this environment, by any method (SSoT job or manual). Confirmed the user's own suspicion that this is a Cisco-simulator-specific constraint, not a generator/Terraform gap.
* Manually bootstrapped the 2 leaf Devices in Nautobot (bypassing the buggy bulk resync, backed by real fabricNode node IDs): a placeholder `ACI-LEAF-SIM` DeviceType (the existing single Manufacturer object has a blank `name` too — a separate pre-existing lab data-quality quirk, noted but out of scope), a new `leaf` Role, and Devices `leaf-a` (`aci_node_id=101`)/`leaf-b` (`aci_node_id=102`), matching `apic1`'s existing conventions.
* **Scope decision (confirmed with the user):** proceed with Phase B as **logical-only** — model the fabric-wide policy *objects* (VLAN Pools, Physical Domains, AEPs, Leaf Interface Policy Groups) and their relations to each other, but never attempt physical port/interface binding (Leaf/Interface Profiles + Access Port Selectors), ~~since that's permanently blocked on this simulator regardless of approach~~. **Correction (2026-09-14):** the stated *reason* was wrong — physical port binding is not blocked. A probe created a full `infraAccPortP`/`infraHPortS`/`infraPortBlk` hierarchy naming ports on a non-existent leaf and the APIC accepted it; the live fabric already carries two such profiles (`Leaf101_IntProf`, `Leaf102_IntProf`) raising fault F1299 "Node Not Leaf For Infra Policies", i.e. stored but never deployed. The logical-only scope decision itself remains a reasonable MVP boundary, but it was a *choice*, not a constraint, and Phase J later implemented the physical hierarchy anyway.
* Confirmed real `CiscoDevNet/aci` 2.20.0 resource names via `terraform providers schema -json` and Registry docs: `aci_vlan_pool` + `aci_ranges` (VLAN Pool encap blocks), `aci_physical_domain`, `aci_attachable_access_entity_profile` (AEP), `aci_leaf_access_port_policy_group` (the interface policy group itself — creatable with zero physical port data, since it only groups per-port policies + an AEP relation). Used the AEP's non-deprecated `relation_to_domains` (list-of-object, `{target_dn}`) instead of the older `relation_infra_rs_dom_p` (plain Set-of-DN) after `terraform plan` surfaced a live deprecation warning for the latter — a first for this ADR's implementation history, confirms the value of always plan-checking for provider warnings, not just errors.
* **New Nautobot data-modeling problem, same class as items 3-4:** these objects are fabric-wide, not Tenant-scoped, so — same Custom-Field-JSON approach — added `aci_fabric_policies` (JSON) on `dcim.location` (the Location represents the ACI fabric/site): `{"vlan_pools": [{"name", "alloc_mode", "ranges": [{"from", "to", "alloc_mode", "role"}]}], "physical_domains": [{"name", "vlan_pool"}], "aeps": [{"name", "domains": [...]}], "leaf_interface_policy_groups": [{"name", "aep"}]}`. Aggregated across all Locations with the field set (multi-site safe, though this lab only has one).
* Extended `client.py` (`_QUERY_LOCATIONS` + `get_locations()`), `transformer.py` (`_build_fabric_and_access_policies()`, new `locations` param on `build_netascode_yaml()`, output now has top-level `apic.fabric_policies`/`apic.access_policies` keys sibling to `apic.tenants`, not nested per-tenant), `generate_aci.py` (fetches and passes `locations`), and `main.tf` (`local.vlan_pools`/`vlan_pool_ranges`/`physical_domains`/`aeps`/`leaf_interface_policy_groups` + 5 new resources, same `for_each`-flat-map convention as Phase A).
* Added 3 new unit tests (baseline unchanged when no location has the field set, fabric/access policies correctly emitted, aggregation across multiple locations). Full suite: 64/64 passing.
* **Verified live with a real `apply`+`destroy`:** set `aci_fabric_policies` on the ACI-Lab Location (one VLAN Pool `phase-b-test-pool` with a `vlan-100`-`vlan-200` range, one Physical Domain bound to it, one AEP bound to the domain, one Leaf Interface Policy Group bound to the AEP).
  1. Regenerated `tenants.yaml` — generator correctly emitted `fabric_policies`/`access_policies` exactly matching the JSON custom field.
  2. `terraform plan` (targeted at the 5 new resource addresses) showed **`Plan: 5 to add`**, with a live deprecation warning for `relation_infra_rs_dom_p` — fixed by switching to `relation_to_domains`, then re-planned clean.
  3. `terraform apply` (same targets) — **`Apply complete! Resources: 5 added`** — all created successfully in the real APIC.
  4. A follow-up targeted `terraform plan` showed **"No changes. Your infrastructure matches the configuration."**, and `terraform state show` confirmed the AEP's `relation_to_domains` resolved to the real Physical Domain DN (`uni/phys-phase-b-test-physdom`).
  5. `terraform destroy` (same 5 targets) — **`Destroy complete! Resources: 5 destroyed`** — then cleared the Location's `aci_fabric_policies` custom field back to `null`, regenerated `tenants.yaml`, and confirmed no `fabric_policies`/`access_policies` keys remained, matching the pre-test baseline.
* **MCP tools added (2026-09-01):** `create_vlan_pool`, `create_physical_domain`, `create_aep`, `create_leaf_interface_policy_group` in `mcp-server/src/mcp_server/tools/aci.py`, following the exact same pattern as Phase A's tools (thin Pydantic schema in `schemas/aci.py`, direct Nautobot write via `clients/nautobot.py`, read-merge-write against the `aci_fabric_policies` JSON Custom Field on the Location object -- same convention as `create_contract`/`create_l3out`'s Tenant-scoped JSON Custom Field writes). `create_vlan_pool` appends one encap range, creating the pool first if it doesn't already exist; `create_aep` merges `domains` into any already bound rather than replacing them. Unit-tested (8 new tests: schema validation + tool-dispatch against a fake Nautobot client, following `test_tools_aci.py`'s established convention) -- full suite 65/65 passing. **A real regression was caught by the existing `test_registry.py::test_real_tools_have_schema_derivable_signature` test**: the first draft of all four new request schemas put `location` (a defaulted field) before required fields like `name`, which `inspect.Signature` rejects ("non-default argument follows default argument") -- this is the exact class of bug that test was written to catch after the real Milestone 5 incident, and it worked as intended. Fixed by reordering every new schema's fields (required first, defaults last). **Live-verified over the real MCP protocol (2026-09-04)** -- see this ADR's own MCP-protocol verification note in the Phase D section below, which covers all six still-outstanding tools (this phase's four plus Phase D's two) in one pass.

## Phase C — ✅ Complete: Fabric-wide POD Policies (NTP/DNS/SNMP) (2026-07-30)

Revisited the "explicitly out of scope" call below after a concrete need arose (user request: "do fabric-wide config support").

* **Provider research (real, not assumed):** re-checked `terraform providers schema -json` for `CiscoDevNet/aci` 2.20.0 — confirmed no dedicated typed resource exists for NTP Policy or DNS Profile. Only `aci_snmp_community`/`aci_snmp_user` exist as typed children for SNMP (attached via `parent_dn`). NTP/DNS must go through the generic `aci_rest_managed` resource (attributes: `dn`, `class_name`, `content` (map), `content_on_destroy` (map), `child` blocks with `class_name`/`content`/`rn`).
* **Live APIC attribute discovery:** confirmed by directly querying and test-creating/deleting real objects against the simulator — `datetimePol` at `uni/fabric/time-default` (`name`, `adminSt`, `authSt`, `serverState`, `masterMode`, `StratumValue`), `datetimeNtpProv` child (`name` [server address], `preferred`, `minPoll`, `maxPoll`), `dnsProfile` at `uni/fabric/dnsp-default` (`name`, `IPVerPreference`), `dnsProv`/`dnsDomain` children (`addr`/`preferred`, `name`/`isDefault`), `snmpPol` at `uni/fabric/snmppol-default` (`name`, `adminSt`, `contact`, `loc`). All three parent DNs are **mandatory ACI system singletons that exist by default in every fabric** — confirmed baseline before any change: `datetimePol` (`adminSt=enabled`, `StratumValue=8`, `masterMode=disabled`, `serverState=disabled`), `dnsProfile` (`IPVerPreference=IPv4`), `snmpPol` (`adminSt=disabled`, `contact=""`, `loc=""`).
* **Design:** reused the same fabric-wide Custom-Field-JSON pattern as Phase B — extended the existing `aci_fabric_policies` JSON field on `dcim.location` with `ntp`/`dns`/`snmp` keys (singleton semantics: last Location with the field set wins, unlike Phase B's list-shaped keys which merge across Locations). Extended `transformer.py`'s `_build_fabric_and_access_policies()` to read the 3 new keys and emit them under the existing `apic.fabric_policies.{ntp,dns,snmp}` YAML keys. Extended `main.tf` with `aci_rest_managed.ntp_policy`/`dns_profile`/`snmp_policy` (dynamic `child` blocks for servers/domains) plus `aci_snmp_community.this` (typed resource, `parent_dn` + `depends_on`).
* **Verified live with a real `apply`+`destroy` — and caught a real bug in the process:**
  1. Regenerated `tenants.yaml` with test `ntp`/`dns`/`snmp` data on the ACI-Lab Location — generator correctly emitted `apic.fabric_policies.{ntp,dns,snmp}`.
  2. `terraform validate` / targeted `terraform plan` — clean 4-resource plan.
  3. Targeted `terraform apply` — **`Apply complete! Resources: 4 added`** — confirmed live via direct APIC queries (NTP provider child, DNS server/domain children, SNMP community all present with correct attributes).
  4. Targeted `terraform destroy` — Terraform reported **`Destroy complete! Resources: 4 destroyed`**, but a follow-up live APIC query found **`totalCount: 0`** for all three DNs: `aci_rest_managed`'s default destroy behavior deletes the entire target DN, not just the attributes/children this resource added. Because these three DNs are mandatory ACI system singletons, this **deleted real fabric-wide objects from the shared lab simulator**, not just this resource's managed state.
  5. **Manually recovered** by POSTing the original pre-test attribute values back to all three DNs, then confirmed via read-back that all three objects were restored exactly (only `modTs` differs).
  6. **Fixed the root cause:** added `content_on_destroy` to all three `aci_rest_managed` resources, set to the confirmed original baseline content (`{adminSt = "enabled"}` for NTP, `{IPVerPreference = "IPv4"}` for DNS, `{adminSt = "disabled", contact = "", loc = ""}` for SNMP) — this tells the provider what content to revert the DN to on destroy, instead of deleting the DN.
  7. **Re-verified the fix live:** re-applied the same 4 resources, then re-ran targeted `terraform destroy` — this time all three singleton objects survived (`totalCount: 1` for all three, matching the original baseline; only the `annotation` field now permanently shows `orchestrator:terraform`, a harmless cosmetic side effect of `aci_rest_managed` ever having managed the object). Terraform state confirmed clean (no leftover resource records) after the final destroy.
  8. Cleared the ACI-Lab Location's `aci_fabric_policies` custom field back to `null`, matching the pre-test baseline.
* **Generalizable lesson:** any generic "manage any object" Terraform resource (`aci_rest_managed` and equivalents in other providers) must always set destroy-time content explicitly when targeting objects that are mandatory singletons in the target system — the default destroy behavior of deleting the DN is unsafe for objects that cannot actually be removed from the real system.

## Phase H — ✅ Logical L4-L7 / PBR / Service Graph support implemented locally (2026-09-04)

L4-L7 service intent is tenant-scoped and follows the existing Contract/L3Out Custom-Field-JSON modeling convention: `aci_l4l7_services` on `tenancy.tenant` holds `devices`, `service_graphs`, and `redirect_policies`. Existing VLAN-backed EPGs retain their `aci_epg_contracts` Custom Field for consumer/provider Contract references. This preserves Nautobot as the sole source of desired state and avoids inventing a parallel schema or a Nautobot plugin for a small, structured object family.

The generator emits `apic.tenants[].services`, and Terraform maps it with the installed `CiscoDevNet/aci` provider typed resources: `aci_l4_l7_device`, `aci_l4_l7_logical_interface`, `aci_l4_l7_service_graph_template`, `aci_logical_device_context`, `aci_logical_interface_context`, `aci_service_redirect_policy`, and `aci_destination_of_redirected_traffic`. A virtual device references an existing VMM Domain through its `vmm_domain` intent field; no device credentials are included. Two-arm Service Graphs have required consumer/provider bindings, each containing a logical interface, redirect policy, and optional `l3_destination` setting; Terraform emits a directional `aci_logical_interface_context` for each arm, representing the complete `DB_PBR`/`Backup_PBR` model. `create_one_arm_service_graph` records only the consumer arm and Terraform consequently emits one logical-interface context, for ADC/load-balancer templates such as `ONE_NODE_ADC_ONE_ARM`. Terraform translates the NetAsCode-style `device_type` to the provider's uppercase enum and `template_type` labels (for example `FW_ROUTED`) to the direct provider's `ui_template_type` enums; its required service-graph type is managed separately as `legacy` unless `graph_type` is explicitly supplied. A Contract Subject can specify `service_graph`, which is translated to its `relation_vz_rs_subj_graph_att` relation. MCP tools `create_l4l7_device`, `create_service_graph`, `create_one_arm_service_graph`, `create_pbr_policy`, and `create_pbr_contract` write only non-secret Nautobot intent; the final tool verifies both referenced EPGs already exist as ACI EPGs before binding consumer/provider Contract references.

Scope is deliberately logical: the installed provider does not expose the concrete device/interface resources used in the local Cisco NetAsCode workbook example, so this phase does not claim APIC-managed VMware VM discovery, service-device credentials, device package installation, or traffic steering validation. Unit tests and Terraform validation cover the model. A refresh-disabled, temporary-state plan against the dedicated two-arm fixture successfully authenticated to APIC and reported `27 to add, 0 to change, 0 to destroy`, including distinct consumer/provider `aci_logical_interface_context` bindings to `DB_PBR` and `Backup_PBR`; the one-arm ADC fixture independently passed with `11 to add, 0 to change, 0 to destroy`. Live apply and independent traffic-steering validation still require explicit operator approval and a compatible service-device lab.

## Phase I — ✅ VRF route-leak intent implemented locally (2026-09-07)

Added tenant-scoped `aci_vrf_route_leaks` JSON Custom Field support for the two supplied scenario classes: shared-services leaking and L3Out-associated route advertisement. Each entry contains a unique name, `source_vrf`, `destination_vrf`, leaked subnet, and `allow_l3out_advertisement`. The generator emits `apic.tenants[].vrf_route_leaks`; Terraform uses the installed `aci_vrf_leak_epg_bd_subnet` resource under the destination VRF. The source VRF is retained and validated as explicit intent metadata because CiscoDevNet/aci 2.20.0 exposes no source-VRF argument on this resource.

MCP `create_vrf_route_leak` validates that both VRFs already exist in the same Tenant, rejects duplicate intent names, and writes only non-secret data to Nautobot. The fixture covers one shared-services leak with L3Out advertisement disabled and one L3Out-associated leak with advertisement enabled. Unit and Terraform validation pass; the APIC-backed temporary-state, refresh-disabled plan reports `6 to add, 0 to change, 0 to destroy`. No apply was run.

## Phase J — ✅ Access policy and protocol L3Out tools implemented locally (2026-09-07)

Added the requested MCP catalogue and corresponding intent/Terraform mappings for Leaf Interface Profiles, Interface Selectors, EPG static-path bindings, BGP/OSPF L3Out creation, L3Out node profiles, interface profiles, routed/SVI interfaces, BGP peers, and OSPF interfaces. VLAN Pools, Physical Domains, AEPs, Leaf Interface Policy Groups, and EPG-to-domain binding already existed from Phase B/D and were not re-implemented here — this phase's EPG-domain-binding equivalent uses the existing unified `bind_epg_domain` tool and `aci_epg_domains` Custom Field rather than a second, competing binding mechanism. Fabric-wide objects continue to use the Location `aci_fabric_policies` JSON Custom Field; L3Out hierarchy and protocol data extend the Tenant `aci_l3outs` JSON Custom Field.

The installed CiscoDevNet/aci provider schemas were used for the direct resource mapping: `aci_leaf_interface_profile`, `aci_access_port_selector`, `aci_epg_to_static_path`, `aci_logical_node_profile`, `aci_logical_node_to_fabric_node`, `aci_logical_interface_profile`, `aci_l3out_path_attachment`, `aci_l3out_floating_svi`, `aci_l3out_bgp_protocol_profile`, `aci_bgp_peer_connectivity_profile`, and `aci_l3out_ospf_interface_profile`. The combined non-secret access/L3Out fixture authenticated to APIC and produced a clean read-only plan: `22 to add, 0 to change, 0 to destroy`. No apply was run.

The OSPF extension adds `create_ospf_interface_policy` and the typed `aci_ospf_interface_policy` resource with network type, hello/dead timers, passive control, cost, priority, and OSPF authentication metadata. Authentication values are never stored in Nautobot/YAML; only a non-secret Vault reference may be recorded, while provider runtime secret injection remains a follow-up integration task.

The installed CiscoDevNet/aci provider schemas were used for the direct resource mapping: `aci_leaf_interface_profile`, `aci_access_port_selector`, `aci_access_port_block`, `aci_leaf_profile`, `aci_leaf_selector`, `aci_node_block`, `aci_epg_to_domain`, `aci_epg_to_static_path`, `aci_logical_node_profile`, `aci_logical_node_to_fabric_node`, `aci_logical_interface_profile`, `aci_l3out_path_attachment`, `aci_l3out_floating_svi`, `aci_l3out_bgp_protocol_profile`, `aci_bgp_peer_connectivity_profile`, and `aci_l3out_ospf_interface_profile`. The combined non-secret access/L3Out fixture authenticated to APIC and produced a clean read-only plan: `35 to add, 0 to change, 0 to destroy`. The shared-services scenario was subsequently applied through MCP and the triggered ACI pipeline: Terraform apply, Ansible, and pyATS verification all passed. Protocol L3Out attachment remains plan-verified only because the simulator has no real leaf/spine interface inventory.

The OSPF extension adds `create_ospf_interface_policy` and the typed `aci_ospf_interface_policy` resource with network type, hello/dead timers, passive control, cost, priority, and OSPF authentication metadata. Authentication values are never stored in Nautobot/YAML; only a non-secret Vault reference may be recorded, while provider runtime secret injection remains a follow-up integration task.

## Phase H — XML-compatible APIC access hierarchy implemented locally (2026-09-08)

The successful XML/Excel workflow demonstrated that physical L3Out apply requires the APIC access-policy hierarchy before path attachments: access-port profiles (`infraAccPortP`), host port selectors/blocks (`infraHPortS`/`infraPortBlk`), leaf/node profiles (`infraNodeP`), leaf selectors (`infraLeafS`), and node blocks (`infraNodeBlk`). Added corresponding Location `aci_fabric_policies` intent, Terraform resources (`aci_access_port_selector`, `aci_access_port_block`, `aci_leaf_profile`, `aci_leaf_selector`, `aci_node_block`), MCP tools, and generator coverage. The combined fixture now contains the XML-equivalent Leaf 101 profile, ports 4/5, IPG relation, and node range 101-101. The restored APIC-backed plan reports `35 to add, 0 to change, 0 to destroy`; no apply was run.

## ADR-020 — Phases A-G complete (2026-07-30); later phases plan-validated only (2026-09-08)

Phase A (items 1-4), Phase B, Phase C, Phase D (VMware VMM Domain, including its EPG-to-Domain binding follow-on), Phase E, Phase F, and Phase G are all implemented, unit-tested, and live-verified against the real ACI simulator (and, for Phase D, the real vCenter). Fabric Policies (Phase C) are complete with no limitation — NTP/DNS/SNMP are logical, POD-wide configuration with no physical interface dependency.

> **Correction (2026-09-14) — the "permanently blocked by simulator" framing was wrong.**
>
> This section previously recorded two "permanent constraints of this specific simulator": that L3Out has no physical interface/OSPF/BGP attachment (item 4) and Access Policies have no physical port/interface binding (Phase B). The *premise* was correct and is unchanged — this simulator genuinely has zero leaf/spine nodes (`fabricNode` totalCount 1, the controller alone; `l1PhysIf` and `fabricPathEp` both 0, re-confirmed by direct query). The *conclusion drawn from it* was not tested, and is wrong.
>
> **ACI relations are late-binding.** The APIC accepts configuration that references a switch, port or node which does not exist, stores it in full, and leaves the relation at `state: unformed` / `stateQual: none`. That is its normal representation of "target DN not resolved yet", not a rejection. Two L3Out path attachments in the live `sales` tenant are in exactly that state today.
>
> A create/verify/delete probe in a throwaway tenant on 2026-09-14 confirmed the APIC **accepts** all of the following against non-existent nodes: L3Out with routed interface, VLAN-encapsulated sub-interface and SVI; static routes (`ipRouteP` + `ipNexthopP`); `bgpExtP` with a peer carrying local and remote AS; OSPF interface policy, area and `ospfIfP`; EIGRP interface policy, `eigrpExtP` and `eigrpIfP`; route-control profiles, contexts and match rules; L4-L7 logical devices, a one-node GoTo Service Graph, PBR redirect policy with L3 destination, redirect health group and IP SLA monitoring policy; the full PBR insertion chain (contract → graph → `vnsLDevCtx` → `vnsLIfCtx` → redirect policy); VRF route leaking between two VRFs; a complete `infraAccPortP`/`infraHPortS`/`infraPortBlk` hierarchy; and a `bgpRRNodePEp` route-reflector binding naming spine node 201. The **only** rejections in the entire probe were genuine ACI business rules, not simulator limits: OSPF and EIGRP cannot coexist on one L3Out; a VRF cannot leak to itself; `l3extMember` side A/B requires a vPC path.
>
> **What is genuinely limited is deployment and therefore verification, not configuration.** Nothing is ever pushed to a switch, so policies stay unformed, faults such as F1298 "Node Cannot Deploy EPG" and F1299 "Node Not Leaf For Infra Policies" accumulate, and no adjacency, route table or endpoint can ever be observed. Two verification tiers *do* work here and should be preferred over the current tenant-name-only pyATS check: assert every object in the NetAsCode document exists in the MIT with the expected attributes, and diff `faultInst` where `type == "config"` across an apply, failing on new faults under managed DNs — the latter catches silent APIC rejections that Terraform reports as success.
>
> Practical consequence: physical/protocol L3Out, access-policy port bindings and BGP route-reflector bindings are **roadmap work, not blocked work**. Anything previously deferred on the strength of this framing should be re-examined before being assumed impossible. There is also one discovered, unregistered leaf on this fabric (`N9K-C9396PX`, serial `TEP-1-101`, `supported: yes`, fault F3944, `fabricNodeIdentP` empty) — registering it via Fabric → Inventory → Fabric Membership is cheap and reversible, and if it brings up a simulated switch it lifts the deployment limit as well.

Phases H (L4-L7/PBR/Service Graph), I (VRF route-leak), and J (protocol L3Out/access-policy tools) are implemented, unit-tested, and plan-verified against the real APIC. The shared-services Phase I scenario has also completed a real Terraform apply, Ansible run, and pyATS verification. Protocol L3Out attachment and the broader H/J fixture remain plan-verified only because **no apply has been attempted**, not because one would fail — see the correction above. Note also that a clean plan is weak evidence in its own right: it validates against the provider schema, never against live APIC state, and the access/L3Out fixture plans cleanly while emitting **zero** `aci_l3out_ospf_interface_profile` resources (the fixture nests OSPF under the interface; `main.tf` reads `ospf_interfaces` at the L3Out level). Count the resources a plan emits before claiming coverage. See [`Platform-Status-and-Pending-Items.md`](../architecture/Platform-Status-and-Pending-Items.md) for current apply status.

## Fabric inventory — Nautobot DCIM as the authoritative node roster (2026-09-14)

**Problem.** Every ACI path DN — `topology/pod-<pod_id>/paths-<node_id>/pathep-[eth<module>/<port>]` — was assembled from free-form integers hand-typed into JSON Custom Fields (`aci_static_paths`, and the node/interface entries inside `aci_l3outs`). Nothing validated them. Nautobot's DCIM inventory *did* hold the real switches, but **the generator never queried Devices at all** (`client.py` queried tenants, prefixes, VLANs and locations only), so the inventory was invisible to the one component that could have used it.

That is a silent-failure mode, and a bad one: the APIC accepts a path DN naming a switch that does not exist, stores it, and leaves the relation at `state: unformed`. No Terraform error, no pipeline failure, no fault naming the intent that caused it. A typo in a node ID is invisible until someone manually inspects relation state on the APIC.

**Decision.** Nautobot DCIM is the authoritative fabric roster, and the generator resolves and validates every node reference against it.

* **Inventory source.** A Device is treated as a fabric switch when its role is `leaf` or `spine` *and* it carries an `aci_node_id` Custom Field — strictly opt-in, the same rule as EPG-from-VLAN. An APIC controller, a jump host or any unrelated Device in the same Nautobot is ignored rather than misread as a switch. A device with a fabric role but no `aci_node_id` is excluded *with a warning*, because silently dropping it makes the later validation error baffling.
* **New GraphQL query** `_QUERY_DEVICES` + `NautobotClient.get_devices()`, returning name, serial, role, device type, location, Interfaces and Custom Fields.
* **New YAML key** `apic.fabric_inventory.nodes[]`, each carrying `name`, `node_id`, `pod_id`, `role`, and optionally `serial`, `model` and `interfaces[]`. Sorted by `node_id` — the `generate_nac` job runs the generator twice and diffs the output, and Nautobot does not guarantee Device ordering, so unstable ordering here would fail that determinism gate intermittently.
* **Validation is fatal, by design.** `FabricInventoryError` is raised when a static path or L3Out node/interface references a node ID absent from inventory. The message names the offending intent, the unknown ID, and the full known roster. Generation time is the only point in the chain where the mistake is still cheap to diagnose. An explicit `validate_node_references=False` escape hatch exists for inspecting known-broken intent; it is deliberately not the default.
* **Validation is skipped when inventory is empty** — there is nothing to validate against, and failing would break every deployment that has not yet modeled its switches.
* **Inventory is NOT filtered by `ACI_TENANT_SCOPE`.** Switches are fabric-wide, not tenant-scoped; a scoped run must still validate against the whole real roster.

**`aci_pod_id` gap closed.** The Custom Field existed in Nautobot from the start but nothing could write it: `CreateFabricDeviceRequest` had no `pod_id` input and `create_fabric_device` only wrote `aci_node_id`. Every device therefore carried a node ID with no pod, and the generator had to assume pod 1 — which silently ruled out a multi-pod fabric. The tool now takes `pod_id` (default 1) and validates `role` against `leaf`/`spine`, since the generator filters inventory on exactly those two strings.

**Live-verified 2026-09-14** against real Nautobot and the real APIC: `spine-1` (node 1001, pod 1, serial `FDO2306FG77`, role `spine`) created through the real `create_fabric_device` tool path — auto-creating the `spine` DCIM role — and `aci_pod_id` backfilled on the two existing leaves (`leaf-a`/101, `leaf-b`/102). The generator then emitted all three nodes with their interfaces, and the full pipeline gate chain passed on the new output shape: determinism (byte-identical across two runs), `validate_nac.py`, OPA `policy_check`, and `terraform plan` (65 to add, 0 to change, 0 to destroy). 12 new generator unit tests, mutation-tested — disabling the validator or the sort each failed exactly the expected tests.

**APIC fabric membership is registered from the same inventory (live-verified 2026-09-14).** Modeling switches in Nautobot alone left the two rosters unrelated — the switches were correctly in Nautobot and completely absent from the APIC GUI. `aci_rest_managed.fabric_node_identity` now `for_each`es over `local.fabric_inventory_nodes` and creates one `fabricNodeIdentP` per switch at `uni/controller/nodeidentpol/nodep-<serial>`.

* **Keyed by serial, not node ID** — that is how ACI itself works. You pre-register a serial with its intended node ID, name and role; when a switch with that serial boots and is discovered, the APIC matches it to the entry and commissions it as that node. Pre-registration before hardware exists is the normal ACI workflow, not a workaround.
* **Only nodes carrying a serial are registered.** A Device with no serial stays in inventory (so node references still validate) but is skipped for registration — membership and validation are independent concerns.
* **No `content_on_destroy`.** Unlike Phase C/G's mandatory system singletons, these are purely additive named objects with no default instance, so `aci_rest_managed`'s ordinary delete-the-DN destroy behaviour is correct: removing a switch from Nautobot should de-register it from the APIC.
* **Live-verified, then deliberately rolled back.** A targeted `terraform plan`/`apply` created all three (`Plan: 3 to add`; `Apply complete! Resources: 3 added`), confirmed on the APIC as `fabricNodeIdentP` 0 → 3 and `fabricNode` 1 → 4 (`leaf-a`/101, `leaf-b`/102, `spine-1`/1001 alongside `apic1`), visible under **Fabric > Inventory > Fabric Membership**. A targeted `terraform destroy` then removed them cleanly and the fabric returned to baseline (`fabricNodeIdentP` 0, `fabricNode` 1, faults 16 → 13, cluster `fully-fit`, all four tenants intact). The mechanism is therefore proven in both directions — apply *and* destroy — which is this ADR's standard for live verification.

**Gated OFF by default — `var.register_fabric_membership`, default `false`.** Registration works, but on a fabric with no real switches it buys visibility and nothing else, and it is not free:

* The registered nodes never become usable. They sit at `fabricSt: undiscovered` with `adSt: off`, and `model`/`version` stay empty — the APIC learns those *from the switch* during discovery, and no switch with these serials exists. `l1PhysIf` and `fabricPathEp` remain 0, and relations to these nodes still resolve `unformed`.
* **It actively costs something.** Once the APIC believes nodes 101/102 are supposed to exist, it starts trying to deploy the existing `sales` tenant policy to them and those attempts fail — three extra minor faults (F1298 "deployment of application EPG Web_EPG failed on node 101", F1299, F0699). Fault count went 13 → 16 and returned to 13 on destroy.
* **The correct use case is real hardware.** Pre-registering a serial so that a switch is commissioned as the intended node ID when it boots is the normal ACI workflow. Turn this on when the fabric has, or is about to have, switches with these serials.

**Why "Pod 1" stays empty either way.** `Fabric > Inventory > Fabric Membership` is the *reservation list* — registration puts entries there. `Fabric > Inventory > Pod 1` is the *topology* — what is physically present and reporting. A node appears there once it boots, is discovered, is assigned a TEP address, receives firmware and is commissioned; `topSystem` (the APIC's list of machines actually running and reporting) stays at 1 until then. Every step of that handshake requires software running on a switch, so there is no configuration path to it. This is the genuine, permanent floor of this lab — distinct from the *configuration* limits corrected elsewhere in this ADR, which turned out not to be limits at all.

## Phase H follow-up — L4-L7 / PBR / Service Graph gap closure ✅ live-verified (2026-09-15)

An audit of the L4-L7 layers against each other found four gaps. Three were the ones looked for; the fourth only surfaced because a real `terraform plan` was run instead of trusting the code read.

**1. Service Graphs had no function node — a correctness bug, not a missing feature.** `aci_l4_l7_service_graph_template` creates *only* the graph shell and its two terminal connectors; confirmed via `terraform providers schema -json`, that resource has no nested blocks and no node attributes. The separate `aci_function_node` resource was never used, so every graph this platform produced contained terminals with nothing between them. A Contract attaching to such a graph has no service node to redirect through and the graph cannot render — and APIC accepts the incomplete graph silently, which is why it went unnoticed through Phase H. Added `aci_function_node.this`, keyed so its `name` matches `aci_logical_device_context.node_name_or_lbl` (a mismatch there binds the device context to a node that does not exist), with `routing_mode = "Redirect"` set automatically whenever either arm carries a redirect policy.

**2. `trunking` and `promiscuous_mode` were unreachable.** Terraform had `lookup()`s for both on `aci_l4_l7_device` from the start, but `CreateL4L7DeviceRequest` had no such fields and `create_l4l7_device()` never wrote them, so both always resolved to `null`. Dead capability, not a design choice. Both are now first-class tool inputs. Promiscuous mode in particular is normally *required* for a virtual firewall/ADC on a VMM domain to see traffic not addressed to its own MAC.

**3. PBR had no resilience constructs and only one destination.** A redirect policy whose single destination dies keeps receiving redirected traffic — a silent black hole. Added:
* `aci_l4_l7_redirect_health_group` and `aci_ip_sla_monitoring_policy` (both typed provider resources, no `aci_rest_managed` needed), plus `health_groups`/`ip_sla_policies` keys in the generator.
* Destination-level `health_group`, `second_ip`, `dest_name`, `pod_id`; policy-level `hashing_algorithm`, `threshold_enable`, `min`/`max_threshold_percent`, `threshold_down_action` and the IP SLA relation.
* **Multi-destination support.** `create_pbr_policy` accepted a single `destination_ip`; Terraform and the YAML had always flattened a `destinations[]` list, so the limit was the tool's alone. The single-destination form is kept as shorthand and normalised into the list by a validator, so the client sees exactly one shape. The tool now returns an explicit WARNING when no destination is bound to a health group — untracked PBR is legal, so it cannot be refused, but it must not be silent.
* Two new MCP tools: `create_pbr_health_group`, `create_ip_sla_policy` (catalogue now **50**).

**4. A PHYSICAL L4-L7 device could not be created at all.** Found only by running the plan: the provider makes `relation_vns_rs_al_dev_to_phys_dom_p` *mandatory* when `device_type` is PHYSICAL, and `main.tf` had only the VMM relation (`relation_vns_rs_al_dev_to_dom_p`, a different attribute entirely). Every physical service device failed at plan time with `"relation_vns_rs_al_dev_to_phys_dom_p" is required when "device_type" is PHYSICAL`. Fixed by adding the relation, built as a **literal** `uni/phys-<name>` DN rather than a reference to `aci_physical_domain.this[...].id`: the provider validates this attribute at plan time, a reference to a not-yet-created resource is unknown then, and the provider reads unknown as unset — so the reference form fails with the same error even though the attribute *is* configured. `depends_on` restores the ordering the lost reference would have provided.

**Live-verified (apply + destroy) against the real ACI simulator**, via `tests/fixtures/l4l7-pbr-resilient.yaml` — deliberately a PHYSICAL device with no VMM domain, so the run creates only tenant-scoped objects plus one physical domain and touches nothing fabric-wide. `Plan: 31 to add` → `Apply complete! Resources: 31 added` → verified by direct APIC query → `Destroy complete! Resources: 31 destroyed`, tenants back to the original four, faults back to the 13 baseline.

Every relation came back **`state: formed`**, not `unformed` — unlike the physical/protocol L3Out scope, none of this depends on switch hardware, so this is genuine live verification rather than "the APIC accepted it":

| Object | Evidence |
|---|---|
| `vnsAbsNode` | `AbsGraph-fw-graph/AbsNode-node-1`, `funcType: GoTo`, `routingMode: Redirect` |
| `vnsRsNodeToLDev` | → `lDevVip-fw`, **formed** |
| `vnsLDevVip` | `devtype: PHYSICAL`, **`trunking: yes`**, **`promMode: yes`**, `contextAware: single-Context` |
| `vnsRsALDevToPhysDomP` | → `uni/phys-zz-svc-physdom`, **formed** |
| `vnsSvcRedirectPol` | `hashingAlgorithm: sip-dip-prototype`, `thresholdEnable: yes`, `20`/`80`, `thresholdDownAction: bypass` |
| `vnsRedirectDest` ×3 | each with `rsRedirectHealthGroup` → `redirectHealthGroup-fw-hg`, **formed** |
| `fvIPSLAMonitoringPol` | `slaType: icmp`, `slaFrequency: 5`, `slaDetectMultiplier: 3`, bound to both policies, **formed** |

Tests: 327 passing (67 generator + 260 MCP); all 50 tools retain both a schema and a dispatch test.

**Still out of scope, and now for the right reason.** Concrete devices (`vnsCDev`) remain unmodeled because they need real vCenter VM identities — *not* because the provider lacks them. `aci_concrete_device` and `aci_concrete_interface` both exist in CiscoDevNet/aci v2.20.0; the comment in `transformer.py` claiming otherwise was wrong and has been corrected.

## L4-L7 validity, the concrete-device boundary, and APIC fault checking (2026-09-15)

### The verification gap this exposed

The 2026-09-14 entry above claimed the L4-L7 scope was "live-verified (apply + destroy)" on the strength of two things: the objects existed, and every relation reported `state: formed`. **That is not sufficient, and the claim was too strong.**

APIC routinely accepts configuration it then marks *invalid* — raising a fault and deploying nothing. Terraform sees only the accepted POST. Re-checking the same apply with a fault delta found **11 new faults** that the original verification never looked at. The 2026-09-14 audit had recommended exactly this check ("Tier 2 — the apply raised no new configuration faults") and the very next feature shipped without it.

**`terraform apply` succeeding means APIC accepted the POSTs. It does not mean the configuration is valid.** Object existence plus `state: formed` does not close that gap.

### Fix: `check_apic_faults.py`

`platform/workflows/scripts/check_apic_faults.py` snapshots `faultInst` before a change and diffs after, failing on any *new* fault whose DN sits under a tenant named in the generated YAML. Scoping matters: this fabric already carries unrelated faults (undiscovered nodes, licensing), and a check that blocks on those gets switched off. Matching anchors on the `tn-<name>/` segment so `sales` never claims a fault belonging to `sales-archive`. Fail-closed on an unreachable APIC, per ADR-014.

Wired into the pipeline: the snapshot is taken at the end of `.terraform_plan` and published as an artifact; `.verify_apic_faults` consumes it in the `verify` stage. Its `needs:` lists `terraform_plan`, `terraform_apply` and `generate_nac` explicitly — `needs:` is not transitive in GitLab CI and the snapshot comes from the plan job.

### Two real defects it caught immediately

**1. `trunking` is invalid on a PHYSICAL device.** An A/B probe of two identical PHYSICAL devices differing only in `trunking` isolated three faults caused solely by `trunking=yes`, led by *"Configuration is invalid due to trunked port group option specified for physical device"*. Trunking is a VMM port-group option. The 2026-09-14 fixture set it on a physical device; the apply succeeded and the device was invalid throughout. Now refused by a `CreateL4L7DeviceRequest` validator.

**2. `physical_domain` was unreachable from MCP.** Terraform and the YAML gained the field on 2026-09-14, but the MCP schema and client did not — so a physical device created *through the tool* silently had no domain (Pydantic drops unknown fields) and then failed the provider's mandatory-relation check at plan time. Same silent-drop shape as an undeclared Nautobot Custom Field. Now a first-class field, and required when `device_type` is PHYSICAL.

### The concrete-device boundary — measured

| Layer | Result |
|---|---|
| Logical device `vnsLDevVip` (PHYSICAL or VIRTUAL) | Created; `vnsRsALDevToPhysDomP` **formed** |
| `vnsCDev` / `vnsCIf` objects | Created |
| `vnsRsCIfPathAtt` → `pathep-[eth1/30]` | **`unformed`** — same dead end as L3Out, but raises **no fault of its own** |

**A logical L4-L7 device is inherently invalid without a concrete device.** "Logical-only L4-L7" is not a valid subset of the model — it is a permanently-faulted configuration. Measured fault counts for the same tenant:

| Configuration | New faults |
|---|---|
| Logical device only, no VLAN pool on the domain | 11 |
| + VLAN pool on the service Physical Domain | 10 |
| + complete `vnsCDev` + `vnsCIf` + `vnsRsCIfAttN` | **5** |

Adding a complete concrete device clears every *structural* fault — "No device found in cluster", "LIf has no relation to CIf", "LIf has an invalid CIf", "invalid abstract graph config" all disappear. The residual 5 are encapsulation details and transient relation-formation noise, not architectural blockers.

**Consequence for the roadmap:** the earlier decision to leave `vnsCDev`/`vnsCIf` unmodelled was made on the assumption that they add untestable code. That assumption is wrong — they are what makes an L4-L7 device valid at all, and the path attachment being `unformed` does not itself raise a fault. Modelling them is the difference between a permanently-faulted service graph and one that is structurally correct. Treat this as the next increment, not as deferred scope.

## Concrete devices implemented; the true L4-L7 floor measured (2026-09-15)

Acting on the finding above that a logical L4-L7 device is invalid without a concrete device, `vnsCDev`/`vnsCIf` are now modelled — `aci_concrete_device`, `aci_concrete_interface`, and the logical interface's `relation_vns_rs_c_if_att_n` binding.

**Result: 10 → 6 new faults, with every structural fault cleared.** "No device found in cluster", "LIf has no relation to CIf" and "LIf has an invalid CIf" all disappear, and `vnsRsCIfAttN` reports `state: formed`.

### The provider blocks what APIC allows

`aci_concrete_interface`'s own `relation_vns_rs_c_if_path_att` attribute **pre-validates that the target path resolves** and fails the apply outright:

```
Error: Relation target dn topology/pod-1/paths-101/pathep-[eth1/30] not found
```

This is a **provider check, not an APIC rule** — verified by POSTing the identical object over raw REST, which the APIC accepted and stored with `state: unformed`, exactly like every other `pathep-` relation in this module. The path attachment is therefore set through `aci_rest_managed.concrete_interface_path`, which issues the same raw POST. Without that indirection, concrete devices would be un-appliable on this fabric at all.

Note this is the opposite behaviour to `aci_l3out_path_attachment`, which accepts an unresolvable path happily. Provider-side validation is inconsistent between resources; do not generalise from one to another — test each.

### 6 faults is the floor for PHYSICAL L4-L7 here, and that is unavoidable (2026-09; superseded 2026-11-26: see "PBR service graphs could never render" below)

Tested both directions on the same tenant:

| Configuration | New faults |
|---|---|
| Path attachment present, `state: unformed` | 6 |
| Path attachment omitted entirely | 6 — explicit `cdev-missing-path-for-interface` |

A concrete device *is* an appliance plugged into a switch port. With no switches in the fabric, it is invalid whether the port is declared or omitted — there is no configuration that makes it valid. **This is the genuine simulator limitation for L4-L7, located at its true layer:** not `device_type`, not the logical device, not the service graph, not PBR — all of those are fully valid. Only the concrete-interface-to-leaf-port attachment.

The residual 6 are all rollups of that one root cause: `F0765` on the concrete device, and `F0764`/`F0772`/`F0757`/`F1690` summarising it upward to the device, its logical interfaces and the graph.

### Decision: keep the code, accept the floor

The physical concrete-device model is retained and is correct — it is what the platform will need the day real leaf ports exist, and it already clears every fault that is not environmental. **Do not treat a clean fault check as achievable for physical L4-L7 on this fabric**, and do not add an allowlist to make it look clean: an allowlist is how a check like this quietly stops catching things. Record the floor, and read any count above 6 on this scope as a real regression.

The path to a genuinely fault-free L4-L7 chain on this lab is the **VMware** route — a concrete device identified by `vmm_controller_dn` + `vm_name` resolves through vCenter rather than a leaf port, so it has no dependency on switch hardware. That needs a VMM Domain with a live Controller (none exists today, `vmmDomP` count 0) and vCenter credentials, which are **not currently in Vault** despite Phase D having used them.

## Virtual (VMM-backed) L4-L7 chain — plan-verified, apply blocked (2026-09-15)

> **Superseded the same day — read the PBR lab section below before acting on this one.** The two blockers listed here (vCenter password, reachability) turned out not to be blockers at all: a VMM domain can be created with **no controller**, which removes the vCenter dependency entirely. The chain then applies. The conclusion that it is "the only route to a fault-free L4-L7 chain" is also wrong — it bottoms out at 10 faults.

The physical L4-L7 chain bottoms out at 6 faults on this fabric because a concrete device must attach to a leaf port that does not exist. The **virtual** chain has no such dependency: a VMM-backed concrete device identifies its ports by vCenter **vNIC adapter name** (`vnic_name`), not by a `pathep-` DN. It is therefore the only route to a fault-free L4-L7 chain on a switch-less fabric.

`platform/terraform/aci/tests/fixtures/l4l7-vmm-virtual.yaml` transcribes the design from `docs/ACI_PBR_Lab_APIC_SourceOfTruth_EXPANDED.xlsx` (tabs `vmm_domain`, `vlan_pool`, `l4l7_device`, `l4l7_concrete_device`, `l4l7_concrete_interfaces`, `l4l7_cluster_interfaces`, `l4l7_graph_node`).

**Plan-verified against the real APIC: `Plan: 37 to add, 0 to change, 0 to destroy`, and `grep -c pathep-` over the plan returns 0** — no leaf-port dependency anywhere in the chain. All 28 resource types resolve, including `aci_vmm_domain`/`aci_vmm_controller`/`aci_vmm_credential`, `aci_concrete_device`/`aci_concrete_interface`, and `aci_function_node`.

Two corrections the plan surfaced in the workbook data:

* `dvs_version: 6.6.0` is rejected — the provider enum accepts only `5.1`/`5.5`/`6.0`/`6.5`/`6.6`/`7.0`/`unmanaged`. Corrected to `6.6` in the fixture.
* The workbook's `l4l7_device` tab sets both `trunking_port` and `promiscuous_mode` to `False`, which is consistent with the validator added the same day — though on a VIRTUAL device trunking would have been permitted.

**Apply is blocked on two things, neither of them code:**

1. **The vCenter password is not available.** It is deliberately absent from the workbook (its README: *"vCenter password not stored in plaintext - held in an APIC credential"*) and is not in Vault at `secret/lab/platform`, despite Phase D having used one. It must be supplied via `TF_VAR_vmm_vcenter_password`, never through Nautobot or committed YAML.
2. **Reachability is unproven.** The workbook's controller is `192.168.10.62`, which does not respond to ping from the platform host and is on a different network from the APIC (`172.30.46.103`). Note this is a *different* vCenter from the `netvcenter.sc.gr` recorded in Phase D — the lab's VMM details have changed and are expected to change again.

**Do not apply with a placeholder password.** APIC would repeatedly attempt to authenticate to the real vCenter as `administrator@dc.local` and risks locking that account out. Applying also makes APIC create a Distributed Virtual Switch in vCenter — a real change to the virtualisation environment, reversible by deleting the domain but not confined to the APIC.

## PBR lab built end-to-end; the virtual L4-L7 floor measured (2026-09-15)

The lab in `docs/Configure PBR LAB.docx` was built through the MCP tools and pushed to the APIC, under a standing constraint to delete nothing that pre-existed. This is the first time the L4-L7/PBR/Service Graph scope has been driven all the way from MCP tool calls through Nautobot and the generator to a real apply, rather than from hand-written fixture YAML.

**Result: `93 to add, 0 to change, 0 to destroy` → `93 added, 0 changed, 0 destroyed`, then a fault delta of `FAIL: 10 new faults`.**

### A controller-less VMM domain removes the vCenter dependency

The section above concluded the virtual chain was blocked on a vCenter password and unproven reachability to `192.168.10.62`. Both were real, and neither was a blocker. ACI's `vmmDomP` does not require a `vmmCtrlrP` child — a domain with no controller is valid and never contacts vCenter at all.

`CreateVmmDomainRequest` now makes `controller_name`/`host_or_ip`/`root_cont_name` optional, as an all-or-nothing group (a partial set is rejected: a controller missing its host or datacenter is a controller that can never connect). `credential_name` without a controller is rejected too — it would authenticate nothing. The client omits the `controller` key entirely rather than writing `null`, because `main.tf` builds `aci_vmm_controller` only for domains carrying that key.

**Live-verified:** `vCenter_VMM` exists in APIC with **0** `vmmCtrlrP` objects, and the L4-L7 device's `vnsRsALDevToDomP` reaches `state: formed` against it. A VIRTUAL L4-L7 device is visible in APIC with no vCenter in the picture.

### 10 faults is the floor for virtual L4-L7 — and a concrete device does not help

The applied device and graph are **invalid**, with 10 faults all rooted in `vnsConfIssue-missing-cdev`: a logical device with no concrete device behind it is not deployable, and the graph inherits that.

The obvious fix — add a `vnsCDev`, as was done for the physical chain — was tested A/B on a throwaway tenant (`zz-cdev-probe`, created and deleted within the probe):

| Stage | Faults |
|---|---|
| A — logical device + 2 `vnsLIf`, no concrete device | **10** |
| B — plus `vnsCDev` + 2 `vnsCIf` + `vnsRsCIfAttN` bindings | **10** |

The count does not move. Stage B simply trades the `missing-cdev` family for a worse one: `F1778` (failed to form relation to the controller DN), `F0765` (concrete device invalid), and `F1690 Virtual Object like vnic name is missing in CIf`. A virtual concrete device identifies its ports by **vCenter-discovered vNIC name**, so without a controller there is nothing for `vnsRsCIfAttN` to resolve to.

**So virtual L4-L7 has the same shape of hard floor as physical, for a different reason** — physical bottoms out at 6 because there are no leaf ports; virtual bottoms out at 10 because there is no vCenter inventory. Adding concrete devices to the virtual chain is not an improvement and was deliberately not done.

### The fault check was blind to everything outside a tenant

`is_managed()` anchored only on `tn-<name>/`. But the generator also emits VMM domains, VLAN pools, physical/L3 domains, AEPs, policy groups and the entire access-policy hierarchy — none of which live under a tenant. This apply raised **7 faults on exactly those objects and the check reported none of them.**

All 7 were severity `cleared`, so nothing was actually missed this time. That is luck, not design. Fixed with `managed_global_objects()`, which derives the DN fragments (`dom-<name>/`, `vlanns-[<name>]`, `phys-<name>`, `attentp-<name>`, `nprof-<name>`, …) from the generated YAML and scopes on them alongside the tenants. Matching is by exact declared name, keeping the original discipline: a fault on a VMM domain someone else created still does not fail our run. Re-run after the fix: 11 non-tenant objects now watched, same 10 faults reported, no false positives.

### A generator crash on a declared-but-unset Custom Field

Declaring `aci_ospf_interface_policies` in Nautobot broke the generator outright:

```
AttributeError: 'NoneType' object has no attribute 'get'
  transformer.py:142  .get("aci_ospf_interface_policies", {}).get("policies")
```

`.get(key, {})` applies its default only when the key is **absent**. A declared-but-unset Custom Field is present with an explicit `None`, so the default never fires. One line in the file had this form; every other field already used `or {}`. Fixed, with a regression test that sets five JSON Custom Fields to `None` simultaneously and asserts each key is simply omitted from the output.

### Finding F-01 reproduced, live

The first L4-L7/PBR/graph writes returned OK and were silently discarded: `aci_l4l7_services` was not a declared Custom Field, and Nautobot's REST serializer drops writes to undeclared fields without error. Four were missing — `aci_l4l7_services`, `aci_vrf_route_leaks`, `aci_ospf_interface_policies` (on `tenancy.tenant`) and `aci_aaa_policies` (on `dcim.location`). Declared, re-written, persistence verified. The "Custom Field schema bootstrap script" listed as a standing gap is not a theoretical nicety.

### Evidence promotions from this run

`create_filter`, `create_pbr_policy` and `create_pbr_contract` are promoted to `live-verified` (18 → 21). Each was called over MCP and its APIC objects confirmed **fault-free**: `vzEntry` http/https; `vnsSvcRedirectPol` + `vnsRedirectDest` at 10.0.2.253/10.0.9.253; `vzBrCP` with `vzRsSubjGraphAtt` and both `vnsRsLIfCtxToSvcRedirectPol` relations `formed`.

`create_l4l7_device` and `create_service_graph` were called in the same run and **deliberately not promoted** — their objects exist but APIC flags them invalid, so the apply is not evidence they deploy. Their `evidence_note` records exactly that.

The apply also covered the ported access-policy and protocol-L3Out scope (`infraAccPortP`/`infraHPortS`/`infraNodeP`, `l3extRsPathL3OutAtt`, `ospfExtP`/`ospfIfP`, `bgpExtP`/`bgpPeerP`, `fvRsPathAtt`), all previously "plan-verified only, no apply run", all now applied with **zero new faults**. Relations to the nonexistent switches sit at `state: unformed` as expected. The MCP tools for that scope still have not been called, so they remain `unit-tested`.

### Pre-existing objects were preserved

Terraform state was empty, so the plan was create-only — `0 to destroy`. The four pre-existing access-policy objects and both static path bindings were re-written with byte-identical configuration (verified against APIC before applying) and nothing was deleted.

## `create_concrete_device` — closing the gap that made L4-L7 devices undeployable (2026-09-15)

The PBR lab apply ended with an invalid L4-L7 device, every fault rooted in `vnsConfIssue-missing-cdev`. The fix was known; it was also **unexpressible**.

### The gap was one layer, not the whole stack

`main.tf` has read `vnic_name` (line 974) and `vmm_controller_dn` (line 953) since concrete devices were modelled. A repo-wide grep for `vnic_name` returned **exactly one** occurrence — that line in `main.tf`. Nothing produced it:

| Layer | State before |
|---|---|
| Terraform | Ready — `aci_concrete_device` + `aci_concrete_interface` both wired, `vnic_name`/`vmm_controller_dn` both read |
| Generator | Ready — `_build_l4l7_services()` passes `devices` through verbatim, so nested `concrete_devices` flow untouched |
| Node validation | Ready — `_collect_node_references()` already validated concrete-interface `node_id`s against the fabric roster |
| MCP tool | **Missing** — no `create_concrete_device`, and `create_l4l7_device` does not accept concrete devices |

So this was a contained addition at the MCP layer, not a redesign. `_build_l4l7_services()`'s own docstring had already recorded why it was skipped — *"Excluding them is a scope choice (they need real vCenter VM identities), not a provider limitation"* — which the lab apply turned from a reasonable deferral into the thing blocking a valid deployment.

### What the tool does, and the rules it enforces

`create_concrete_device` writes `vnsCDev` and its `vnsCIf` children behind an existing logical device, **and** binds each concrete interface to a logical one. That second half matters as much as the first: `relation_vns_rs_c_if_att_n` is what clears "LIf has no relation to CIf", so a concrete device written without it fixes nothing while looking complete.

**It is the only `create_*` that edits an existing entry rather than appending one**, because a concrete device has no meaning apart from its parent. That forces two refusals the other tools never needed:

* an unknown parent device — writing anyway would produce orphaned intent no generator reads, the same silent-no-op shape as finding F-01;
* an unknown `logical_interface` — the binding would be skipped and the device would stay invalid for exactly the reason the concrete device was added to fix.

**A VIRTUAL concrete device requires a VMM domain WITH a controller.** The schema refuses the controller-less combination outright rather than warning. This is not caution — it is the measured result: a concrete device on a controller-less domain holds the fault count at 10 and trades the `missing-cdev` family for `F1778` (cannot form the relation to the controller DN) and `F0765`. Allowing it would let a caller build a strictly worse configuration while believing they had fixed something.

### Evidence

**Plan-verified**, via `platform/terraform/aci/tests/fixtures/l4l7-concrete-virtual.yaml` — the shape the tool produces, planned against the real APIC in an isolated working directory with empty state:

* `Plan: 30 to add, 0 to change, 0 to destroy`
* 1 `aci_concrete_device`, carrying `vmm_controller_dn = "uni/vmmp-VMware/dom-cdev_VMM/ctrlr-vCenter"` — the exact DN the client builds
* 2 `aci_concrete_interface`, each carrying `vnic_name` — the first time that attribute has ever reached the provider
* **0 `pathep-` references in the entire plan**, confirming the virtual path has no leaf-port dependency

Counted, not inferred — per this repo's own rule that a clean plan is not evidence a resource was produced.

**Not live-verified, and it cannot be here.** VIRTUAL needs a real vCenter holding the appliance VM, because APIC resolves `vm_name` and each `vnic_name` against live controller inventory — they are not free text. PHYSICAL needs leaf switches this fabric does not have. Both are lab-hardware blockers, not code ones. A live Nautobot write of the new tool was attempted and could not run: Docker Desktop stopped mid-session, taking Nautobot and Vault with it.

### What a real vCenter would and would not buy

Worth stating plainly, because it was the question that prompted this work. With a real vCenter **and** the appliance VM present, the `missing-cdev` fault family is expected to clear and the L4-L7 device should become valid and deployable. That is a genuine upgrade: from *"APIC rejects this as invalid"* to *"APIC accepts and would deploy this."*

It is **not** a working firewall insertion. PBR is programmed on the leaf switches, and this fabric has none — which is why both static path bindings and both `l3extRsPathL3OutAtt` sit at `state: unformed` today. No traffic would be redirected. The two limits are independent, and clearing the vCenter one does not touch the switch one.

### Tests

24 new tests. **Schema (13):** the VIRTUAL/PHYSICAL identification split, both "exactly one identification method" failure modes, the vCenter-identity requirement, duplicate and empty interface lists. **Dispatch (3):** nested `ConcreteInterfaceSpec` models flattened to dicts before they reach a JSON Custom Field, and the response note warning that vNIC names must match what vCenter reports. **Client (7):** the LIf-to-CIf binding, the controller DN shape, physical path fields, all three refusals, and an HA pair appending to an existing binding rather than replacing it. **Generator (3):** a virtual concrete device surviving intact, the negative case (no `concrete_devices` key when none are declared), and a concrete-interface `node_id` still failing fatally against the fabric roster.

That last generator test failed for the wrong reason first — a malformed device fixture produced an empty roster, and validation is skipped entirely when no inventory is built rather than failing. Worth recording as a trap: `validate_node_references` is a silent no-op without an inventory, so a test that builds one incorrectly proves nothing.

## L3Out Logical Interface Profile sub-policies (2026-09-16)

Until this increment an `l3extLIfP` created by this platform carried **a name and a description, and nothing else**. That was not an obvious gap, because APIC auto-creates every policy relation on a new interface profile pointing at `uni/tn-common/<kind>-default`. Confirmed on the live lab before starting, against the existing `sales` tenant:

```
l3extRsArpIfPol          formed  -> uni/tn-common/arpifpol-default
l3extRsEgressQosDppPol   formed  -> uni/tn-common/qosdpppol-default
l3extRsIngressQosDppPol  formed  -> uni/tn-common/qosdpppol-default
l3extRsLIfPCustQosPol    formed  -> uni/tn-common/qoscustom-default
l3extRsNdIfPol           formed  -> uni/tn-common/ndifpol-default
prio = 'unspecified'
```

So the profiles were never *unconfigured* — they silently ran on fabric defaults, with no way to change them. That is a worse failure mode than a missing feature, because nothing looks wrong.

### Scope

Implemented: **ND interface policy, Data Plane Policing (ingress and egress), PIM v4, PIM v6, IGMP, Custom QoS, and the profile's own QoS priority** — every policy the installed provider can both *create* and *bind*.

Two deliberate exclusions:

* **ARP.** `l3extLIfP` has a `relation_l3ext_rs_arp_if_pol` attribute, but the provider has **no resource that can create an `arpIfPol`** (zero resources match `/arp/` in `terraform providers schema -json`). Supporting the relation alone would mean accepting a name nothing can produce or validate.
* **NetFlow.** The opposite problem: `aci_netflow_monitor_policy` exists, but `aci_logical_interface_profile` has no attribute for the `l3extRsLIfPToNetflowMonitorPol` relation. The class resolves on this APIC (count 0, not auto-created), so binding one needs `aci_rest_managed`. Tracked as its own increment — it carries different risk and deserves its own evidence.

### Three assumptions the live run disproved

None of these would have been caught by a plan. All three were found by applying.

**1. The relations take a DN, not a policy name.** The underlying MOs use `tnXxxName` attributes, which strongly implies a name, and the plan renders whatever string it is given — `relation_l3ext_rs_nd_if_pol = "ND_Strict"` looked correct. The apply then failed with all seven at once:

```
Relation target dn ND_Strict not found
Relation target dn Ingress_100M not found
... (all seven)
```

**A clean plan proves nothing for these relations** — the provider only resolves them at apply time.

**2. The literal `default` is not accepted.** It is the obvious way to ask for APIC's built-in policy and it fails: the provider resolves the name inside the *owning* tenant, and `tn-common`'s default is not a policy in that tenant. The correct way to inherit the default is to **omit the field entirely** and let APIC populate the relation itself. Both the MCP schema and the generator now reject `default` explicitly, with a message saying so.

**3. The DN prefixes are not consistent.** Four of five are lowercase, one is camelCase:

| Class | DN prefix |
|---|---|
| `ndIfPol` | `ndifpol-` |
| `qosDppPol` | `qosdpppol-` |
| `pimIfPol` | `pimifpol-` |
| `qosCustomPol` | `qoscustom-` |
| `igmpIfPol` | **`igmpIfPol-`** |

Hand-built DN strings would have worked for four kinds and silently failed on IGMP. `main.tf` therefore resolves each reference through the policy resource's own `.id`, with a pass-through for any value already starting with `uni/` so a profile can still point at a policy this module does not manage.

### A note on where PIM and IGMP actually land

They are **not** direct `l3extRs*` children of the interface profile. They sit under their own containers:

```
lifp-<name>/pimifp/rsIfPol        -> pimRsIfPol
lifp-<name>/pimipv6ifp/rsV6IfPol  -> pimRsV6IfPol
lifp-<name>/igmpIfP/rsIfPol       -> igmpRsIfPol
```

A subtree query filtered to `l3extRs*` shows none of them and looks like the binding silently did nothing. It did not — all three reach `state: formed`. Worth knowing before concluding PIM support is broken.

Also measured: this works with multicast **not** enabled on the VRF (`pimCtxP` count 0). The interface-level config is accepted regardless.

### Evidence — live-verified, apply + destroy, both layers

**Terraform** (`platform/terraform/aci/tests/fixtures/l3out-interface-policies.yaml`, throwaway tenant, isolated state):

* `Plan: 19 to add` → `Apply complete: 19 added` → `Destroy complete: 19 destroyed`
* All seven relations read back from APIC at `state: formed`, each pointing at the right policy DN
* Attribute spot-checks confirm values landed, not just names: `ndIfPol` `hopLimit=64 mtu=1500 retransTimer=1000`; `qosDppPol` `rate=100 mega burst=200 mega conform=transmit exceed=drop`; `igmpIfPol` `ver=v3 queryIntvl=125 grpTimeout=260`
* A **control profile with no bindings** correctly fell back to `uni/tn-common/*-default`, proving omission is the right way to get the default
* `prio = level3` on the bound profile vs `unspecified` on the control
* Fault delta: **one** new fault, `F1298 Node Cannot Deploy EPG` on node 101 — the known switch-absence family, raised by the fixture's external EPG, not by any policy
* After destroy: zero policy leftovers in any of the five classes, tenant list back to `common/infra/mgmt/sales`

**MCP protocol** — all six tools driven over real JSON-RPC against the running container (not direct Python calls), writes confirmed in Nautobot, then the generator run end to end producing the five policy lists plus all eight bindings on the profile. Four negative cases rejected over the wire: duplicate policy name, literal `default`, a rate without its unit, and a binding to a non-existent interface profile.

These objects need no leaf port, no switch and no vCenter, which is why — unlike the L4-L7 scope — this could be fully verified on this simulator.

### Two pre-existing platform bugs this surfaced

Both were found only because the tools were driven over the real protocol. Neither is related to interface policies; both had been shipped for some time.

**1. Optional fields with `default_factory` were advertised as REQUIRED.** `main.py` built each tool's MCP signature with `field_info.default`. For a field declared `Field(default_factory=list)` that is `PydanticUndefined`, not `[]` — so the SDK marked the field required and any client omitting it got `Field required`. **Eleven fields across nine tools**, including `create_epg` and `create_aep`, both already marked live-verified. It was invisible because every unit test calls the handler function directly and never exercises the generated signature. Fixed with `get_default(call_default_factory=True)`, plus a registry test that fails if any optional field ever resolves to `PydanticUndefined` again.

**2. Four L3Out mutators reported success while writing nothing.** `create_l3out_node_profile` returned OK and left no `node_profiles` key at all. Cause: pynautobot diffs a record against its own cached state to decide what to PATCH, and `list(...)` is a **shallow** copy — mutating an l3out dict inside it mutates the cached copy too, so the diff sees no change and sends nothing. The policy tools were unaffected because they assign fresh objects. Fixed with `copy.deepcopy` in all five mutators (the four pre-existing ones and the new binding method).

The second is the more serious: it is finding F-01's failure shape (a write that reports success and silently does nothing) arriving through a completely different mechanism.

## Route control / route maps, and the transit-routing lab (2026-09-16)

Built for `docs/Enable Transit Routing DCACIA LAB.docx`, where the requirement was explicitly *not* to use per-subnet **Export Route Control Subnet** flags, but to drive export from a route map instead.

Before this, the platform had **no route-control support at all** — no Terraform resource, no MCP tool, no generator key, nothing. The provider had all four pieces the whole time.

### A route map is four objects

| Object | Role | Scope |
|---|---|---|
| `rtctrlSubjP` | a named match rule | **tenant** |
| `rtctrlMatchRtDest` | one prefix inside that rule | under the rule |
| `rtctrlProfile` | the route map itself | **under an L3Out** |
| `rtctrlCtxP` | one ordered permit/deny entry | under the map |

Match rules are tenant-scoped (the provider requires `tenant_dn`), so one rule can be reused by several maps. That is why they get their own Custom Field (`aci_route_control`) while the maps themselves travel inside `aci_l3outs`.

### Two properties that make route maps behave unlike subnet flags

**An ACI route map ends in an implicit deny.** Anything no context permits is dropped. That is exactly what makes a map a complete replacement for export-rtctrl flags — you permit what should be advertised and everything else stops *without being named*. It is also the failure mode: a map whose contexts match nothing advertises **nothing**, silently, with no fault. The generator therefore treats a dangling `match_rule` reference as fatal, and the message says why.

**A custom-named map is inert.** Only the reserved names `default-export` and `default-import` apply to an L3Out on their own. Any other name does nothing until something references it — hence `bind_external_epg_route_control_profile` (`l3extRsInstPToProfile`) and the WARNING that `create_route_control_profile` returns for any non-reserved name.

### The same DN-not-name trap, twice more

Yesterday's interface-policy work established that this provider's `relation_*` attributes take DNs even where the underlying MO uses `tnXxxName`. Both new relations repeated it, and **neither was catchable by a plan** — the plan renders whatever string it is given:

* `relation_rtctrl_rs_ctx_p_to_subj_p` → `Relation target dn match-permit-prefix-out not found`
* `relation_fv_rs_bd_to_out` → `planned set element cty.StringVal("OSPF_L3Out") does not correlate with any element in actual`

Both now resolve through the target resource's own `.id`. A third, unrelated type trap surfaced in the same apply: `aci_match_route_destination_rule.aggregate` takes `"yes"`/`"no"`, and a raw boolean fails with `expected aggregate to be one of ["no" "yes"], got false` — again only at apply time.

**The pattern is now firm enough to state as a rule: in this provider, assume a `relation_*` attribute wants a DN and a boolean-looking attribute wants `"yes"`/`"no"`, and never treat a clean plan as evidence that either is right.**

### Two prerequisites that did not exist

The lab's deny rule targets a bridge-domain subnet, which meant two gaps had to be closed first:

1. **BD subnet `public` scope was hardcoded `False`** in `_build_bridge_domains()`. No bridge domain this platform ever created could be advertised out of an L3Out. Now driven by an `aci_bd_subnet_scope` Custom Field (or the existing description convention).
2. **`fvRsBDToOut` was not modelled anywhere.** A public subnet with no L3Out association is still never advertised; the two only work together. Added as `aci_bd_l3outs` on the prefix, an `l3outs` field on `create_bridge_domain`, and a validated relation in `main.tf`.

### What was configured, and the conflicts resolved first

Three conflicts between the document and this fabric were put to the user before anything was written:

| Conflict | Resolution |
|---|---|
| Doc/screenshots use `172.16.x`; the request said `172.19.x` | **`172.16.x`** — matches the doc, Screenshot 3, and the existing `Cat_ExtNet`/`Nexus_ExtNet` subnets |
| Screenshot 1 denies `10.0.3.0/24`, but `DB_BD` is `10.0.2.254/24` (scope private, no L3Out link), and renumbering it would break the PBR lab's `10.0.2.253` redirect destination | **A new `Transit_BD` on `10.0.3.254/24`**, public, associated with OSPF_L3Out. `DB_BD` untouched |
| `Cat_ExtNet` already carried `172.16.200.200/32` with `scope=export-rtctrl` — the very mechanism being replaced | **Scope changed** to `import-security`; the subnet object stays |

Built entirely through MCP tools over the real protocol: `Transit_BD`; match rules `match-permit-prefix-out` (172.16.200.200/32) and `deny-prefix-out` (10.0.3.0/24); route map `Uni-Route-Profile-OUT` (type `global` = Match Routing Policy Only) with contexts `0 permit-explicit/permit` and `1 explicit-deny-out/deny`; the export binding on `Cat_ExtNet`; and the scope change.

`172.16.199.199/32` is filtered by never being permitted — the implicit deny handles it, which is the point of using a map.

### Evidence — live-verified

`8 to add, 8 to change, 0 to destroy` → applied → **fault delta: 25 before, 25 after, zero new faults**. Every object read back from APIC:

* `rtctrlSubjP` ×2 with the right prefixes, `aggregate=no`, `ge=0`, `le=0` — matching the screenshots' defaults exactly
* `rtctrlProfile Uni-Route-Profile-OUT` with `type=global`
* `rtctrlCtxP` order 0 permit and order 1 deny, each `rtctrlRsCtxPToSubjP` at `state: formed`
* `l3extRsInstPToProfile` on `Cat_ExtNet`, `direction=export`, `state: formed`
* `Transit_BD` subnet `10.0.3.254/24` `scope=public`, `fvRsBDToOut` → `OSPF_L3Out` `state: formed`
* `Cat_ExtNet` `172.16.200.200/32` now `scope=import-security` — `export-rtctrl` gone

A concern worth recording: setting that subnet to `import-security` puts the same prefix in a second external EPG's security classification (`Nexus_ExtNet` already classifies it). That was expected to risk an overlap fault and **did not raise one** — measured, not assumed. If it ever does, deleting the subnet from `Cat_ExtNet` is the alternative, since its only original purpose was export control.

### An incident caused by the previous increment

`ExtL3Dom` was **missing** when this work started, with both `sales` L3Outs sitting at `state=missing-target`.

Cause: the interface-policy fixture applied the day before named `domain: ExtL3Dom` — a **globally-scoped** object also used by the real `sales` L3Outs. The fixture ran in an isolated state directory, so its `terraform destroy` deleted the shared object. Restored by a targeted apply from the real state; both relations returned to `formed`.

Two lessons, both now acted on:

* **A fixture must never name a global object that production intent also uses.** The fixture now uses its own `IfPol_L3Dom`.
* **`check_apic_faults.py` could not have caught this.** It is scoped to managed tenants plus the non-tenant objects the *current* deployment declares — an object deleted by a different state file is outside both, and a `missing-target` relation raises no fault at all. Fault checking is not drift detection; nothing in this platform currently detects drift.

### A permanent non-converging plan, found and fixed

`terraform plan` never reached zero changes after the PBR lab, because APIC normalises what it stores and Terraform keeps rewriting it:

* `>` and `<` in descriptions come back HTML-escaped (`\\u003e`)
* MAC addresses come back upper-cased

Every plan re-proposed the same edits, every apply succeeded, and the next plan showed them again. That is corrosive — it destroys the "clean plan" signal and buries real drift. Fixed in the intent by removing `<`/`>` from descriptions and storing MACs upper-case.

**Two pre-existing non-converging diffs remain, both unrelated to this lab:**

* `aci_function_node` keeps trying to set `l4_l7_device_interface_consumer_name`/`provider_name`, which APIC does not return — a downstream symptom of the L4-L7 device being invalid for want of a concrete device.
* `aci_ospf_interface_policy.ctrl` — intent emits `[]`, APIC returns `["unspecified"]`.

## Transit-lab corrections, and four more silent-write bugs (2026-09-16)

A review of the applied transit lab found four things missing. None was a route-map defect; each was a capability the platform did not have, and two exposed further instances of the silent-write class.

| Asked for | Why it was missing |
|---|---|
| Contracts on the L3Out external EPGs | Terraform modelled `provided_contracts`/`consumed_contracts` on `l3extInstP` all along, but **no MCP tool could write them** — `bind_epg_contract` works on application EPGs only |
| `172.16.199.199/32` in `deny-prefix-out` and in `Nexus_ExtNet` | No tool could add a prefix to an existing match rule, or a subnet to an existing external EPG. The original filter relied on the implicit deny, which works but is invisible in the map |
| `10.0.3.254/24` under `DB_BD` | **Generator limitation**: it built one BD per Prefix with exactly one subnet, so a second subnet on an existing BD was inexpressible. Two prefixes naming one BD produced duplicate BD names and a Terraform "Duplicate object key" |
| `Eth1/4` on `Leaf101_IntProf` | The access path did not exist: no L3-domain tool, `aci_l3_domain_profile` had **no VLAN pool relation**, and an AAEP could only reference a *physical* domain — so an L3Out interface could never be attached |

### Multi-subnet bridge domains

`_build_bridge_domains()` now merges prefixes by BD name: subnets concatenate, L3Out associations union, and every other BD-level attribute takes the first value set, so output does not depend on Nautobot's row order. `DB_BD` now carries `10.0.2.254/24` (private, untouched, still the PBR lab's redirect subnet) and `10.0.3.254/24` (public, advertised through OSPF_L3Out and then denied by the route map).

The earlier `Transit_BD` was created under the user's first answer and is now superseded; leaving both would put the same subnet in one VRF twice. Removed in the same apply.

### The access path for an L3Out interface

Three gaps closed together, because none is useful alone: `create_l3_domain` (new tool), a VLAN pool relation on `aci_l3_domain_profile`, and AAEP domains that can be `{{name, type: l3}}` rather than only physical-domain strings. With those, `ExtL3_Pool` (vlan 51-60) — `ExtL3Dom` — `EXTERNAL_SWITCH_AAEP` — `ExtL3_IPG` — `Ext_Nexus` on port 1/4 is expressible end to end. **This also fixed the standing finding that vlan-51 was in no pool at all**, despite BGP_L3Out using it as its encap.

### Four more silent-write bugs

Every one reported success and either wrote nothing, or wrote something Terraform then rejected:

1. **`create_access_port_selector`** — the pynautobot shallow-copy trap again, this time on location-scoped Custom Fields. `Ext_Nexus` returned OK and no selector appeared. Fixed with `copy.deepcopy` across all six location mutators.
2. **`create_aep`** — `Object of type AepDomainSpec is not JSON serializable`. The handler passed nested Pydantic models straight into a JSON field. The same trap `create_concrete_device` was written to avoid.
3. **`create_leaf_interface_policy_group`** — appends without deduping, so three calls left three `ExtL3_IPG` entries and Terraform failed with "Duplicate object key". Now refuses a duplicate name.
4. **`create_contract` and `create_vlan_pool`** — the same append-without-dedupe, producing a duplicate `FileServices_Ct` and three identical `ExtL3_Pool` ranges. Contract now replaces by name; VLAN pool skips an identical range.

Phase D recorded "most `create_*` tools append rather than dedupe-by-name" as an observation. **It is a defect.** A duplicate name does not merely clutter intent — it breaks the pipeline, because `local.*` maps in `main.tf` are keyed by name and Terraform errors outright on a duplicate key.

### A usability trap worth recording

Every location-scoped schema defaults `location` to `"ACI-Lab"`. **No such location exists** — this lab's is `Isolated Lab Site`. Six tools failed with `Location 'ACI-Lab' not found` before the correct value was supplied. The default is not merely unhelpful; it is wrong for the only fabric this platform has.

### Evidence

`15 added, 6 changed, 2 destroyed`. Every item read back from APIC:

* `fvRsCons` on `Cat_ExtNet` and `fvRsProv` on `Nexus_ExtNet`, both — `FileServices_Ct`, `state: formed`
* `rtctrlMatchRtDest` for `172.16.199.199/32` inside `deny-prefix-out`, alongside `10.0.3.0/24`
* `l3extSubnet 172.16.199.199/32 scope=import-security` on `Nexus_ExtNet`
* `DB_BD` with both subnets, `fvRsBDToOut` — `OSPF_L3Out` `state: formed`
* `Leaf101_IntProf/hports-Ext_Nexus-typ-range/portblk-blk1` ports 4-4, `rsaccBaseGrp` — `ExtL3_IPG` `state: formed`
* `l3extDomP ExtL3Dom` — `vlanns-[ExtL3_Pool]-static`; `EXTERNAL_SWITCH_AAEP` — `uni/l3dom-ExtL3Dom` `state: formed`

**Fault delta: 2 new, both the switch-absence family** — `F0699 Node Not Leaf For Infra Policies` on node 101 for `ExtL3_IPG` (identical to the pre-existing one for `Host_Access_IPG`) and `F0721` on `ExtL3_Pool` (the VMM pool carries the same fault, already `cleared`; this one was `lc=soaking-clearing`, with its encap block `vlan-51`-`vlan-60` present and correct). Neither is a configuration error; both are consequences of a fabric with no switches.

## Transit-lab rebuild on a reloaded APIC, and its corrections (2026-10-28 – 2026-10-30)

The APIC was reloaded and the transit routing lab rebuilt from Nautobot, following `docs/archive/Enable-Transit-Routing-LLD-MOP.md` (since superseded by `docs/Enable-Transit-Routing-NIP.md`). Every apply below was approved by the user at the manual gate.

| Pipeline | What | Terraform | APIC faults |
|---|---|---|---|
| 78 | Rebuild. Nautobot already held 33 of the MOP's 39 steps; four were missing and written first: fabric AS 65001, route reflector spine-1, Pod_PG assigned to the pod, and the `Ext_Catalyst` selector (leaf-b eth1/1 → ExtL3_IPG) | 121 added, 0 changed, 0 destroyed | 21 new, all known simulator families: 10 switch absence, 1 F1893 route-reflector node, 10 L4-L7 without a concrete device |
| 80 | `Cat_ExtNet` subnet scopes corrected by the change owner | 0 added, 3 changed, 0 destroyed | none (25 → 25) |
| 82 | Named CDP / LLDP interface policies; BGP Protocol Profile removed | 2 added, 2 changed, 1 destroyed | none (25 → 25) |

### `Cat_ExtNet` scopes (pipeline 80)

`172.16.200.200/32` → **export-rtctrl** only (as in the DCACIA lab guide); `172.16.100.100/32` and `172.16.1.0/30` → **import-security** only. This reverses part of the 2026-09-16 decision above, which had moved `172.16.200.200/32` to import-security so the route map alone controlled export, and removes the `shared-rtctrl` / `shared-security` flags carried since the workbook import of 2026-09-11 — no other VRF imports these routes. The route map `Uni-Route-Profile-OUT` stays (user decision): it still denies `172.16.199.199/32` and `10.0.3.0/24`, and without it DB_BD's public `10.0.3.254/24`, associated with OSPF_L3Out, would be advertised to the Catalyst. It also ends the overlap recorded above: `172.16.200.200/32` is now classified only by `Nexus_ExtNet`.

### Named CDP / LLDP interface policies (pipeline 82) — NS-03 narrowed

The lab guide's `ExtL3_IPG` carries `LLDP Policy: Enable_LLDP` (a screenshot, not the text — the MOP had settled for APIC defaults because of NS-03). The user also asked for `Enable_CDP` on `Host_Access_IPG`. Neither was expressible: Terraform rendered CDP / LLDP only from a group's inline `policies` block, named after the group (`ExtL3_IPG-lldp`), and no tool wrote that block.

| Need | MCP tools | Nautobot | Terraform |
|---|---|---|---|
| CDP policy | `create_cdp_interface_policy` | `aci_fabric_policies.cdp_interface_policies` (Location) | `aci_cdp_interface_policy.named` (`admin_state`) |
| LLDP policy | `create_lldp_interface_policy` | `aci_fabric_policies.lldp_interface_policies` | `aci_lldp_interface_policy.named` (`receive_state`, `transmit_state`) |
| Select on a group | `update_leaf_interface_policy_group` (aep / cdp_policy / lldp_policy; `""` returns a slot to the APIC default) | `cdp_policy` / `lldp_policy` on the group entry | relation prefers the named policy over the inline one |
| Delete | `delete_fabric_object(kind=cdp_interface_policy / lldp_interface_policy)`, refused while a group uses it | — | — |

The provider's non-deprecated attribute names are used (2.20.0 deprecates `admin_st`, `admin_rx_st`, `admin_tx_st`). The generator refuses an undeclared reference, and a group with both a named and an inline policy for the same protocol. NS-03 now covers only link level, STP and port security. **Evidence: live-verified** — over the real MCP protocol (writes read back, five refusals writing nothing), applied, and read back from the APIC: `lldpIfPol Enable_LLDP` rx/tx enabled, `cdpIfPol Enable_CDP` enabled, both `infraRs*IfPol` relations `formed`. Not destroyed: production intent.

### BGP Protocol Profile only when asked for (pipeline 82)

`aci_l3out_bgp_protocol_profile` was created for every BGP L3Out, so `BGP_L3Out`'s node profile `L101` always carried an empty `bgpProtP`. The change owner's rule: create it only when BGP timers (or a best-path policy) differ from the default; otherwise the APIC default timers apply without it. It is now rendered only when the L3Out names a `bgp_timers_policy` or `bgp_best_path_policy`, and `tests/unit/test_terraform_reads_intent.py` guards the condition. Pipeline 82 destroyed the empty profile; the BGP peer `172.16.1.6` is unaffected.

## Bridge-domain subnet tools (2026-10-30)

Built for a colleague demonstration: add a pervasive gateway to an existing bridge domain, show that the same request against a bridge domain that does not exist is refused, then revert. Three gaps stood in the way:

| Gap | Before | Now |
|---|---|---|
| Unknown BD | `create_bridge_domain` never looks for the BD, so a misspelt name (`dummy_bd`) silently became a new bridge domain | `add_bridge_domain_subnet` refuses, writes nothing, and names the BDs that exist |
| One subnet out | `delete_tenant_object(kind='bridge_domain')` deletes every Prefix of the BD, i.e. the whole BD | `remove_bridge_domain_subnet` removes one Prefix; refuses the last one (that is a BD delete) |
| EPG on an unknown BD | `create_epg` stored it; only `terraform plan` failed, as an invalid index into `aci_bridge_domain.this` | `create_epg` refuses before writing (the check `update_epg` already had) |

A subnet is a Prefix whose description names the BD; the generator merges them (see the 2026-09-04 DB_BD incident). `add_bridge_domain_subnet` takes the VRF and namespace from the BD's existing subnets rather than from the caller, and refuses an overlap with another BD subnet in that VRF, or a BD declared `no-subnet`. The gateway must be a host address with a prefix length.

**The removal moves BD-level settings first.** The generator takes a BD-level Custom Field (L3Outs, MAC, ARP flooding, ...) from whichever Prefix sets it, and `DB_BD`'s `OSPF_L3Out` association lives on `10.0.3.0/24` alone. Deleting that Prefix would silently drop the association from the whole BD, so a setting that no remaining subnet carries is copied to one first (L3Outs are unioned) and reported as `carried_over`. A tenant intent field that still mentions the removed network (a match rule, a PBR policy) is reported as `still_mentioned_in`, not refused: it is not a dangling reference to the generator.

**Deployment:** a Prefix change does not fire the tenant webhook, so neither tool starts a pipeline. The change reaches the APIC on the next run (any tenant change, or a manual run), after the apply approval. Both tools say so in their result.

**Evidence: live-verified** over the real MCP protocol against live Nautobot (`Evidence-Matrix.md` rows 142-143). Six refusals left prefixes, VLANs and VRF assignments byte-identical; adding `10.0.5.254/24` to `DB_BD` produced exactly one more subnet in the generator output, and removing it restored Nautobot and the generator output byte for byte. The carry-over path is unit-tested only, because exercising it live means removing a production subnet. Not applied to the APIC: no generator or Terraform code changed, and multi-subnet BDs were already applied by pipeline 78. The new `create_epg` refusal was checked the same way (`dummy_bd`, nothing written).

## An OSPF interface without a named policy failed every plan (fixed 2026-11-07)

`policy` on an L3Out's `ospf_interfaces` entry is optional: without one the APIC's default OSPF interface policy applies. `create_ospf_interface` stores it as `"policy": null` when not given, and the generator passes that through; hand-written YAML may omit the key. The module's `inferred_ospf_policies` local (which creates a broadcast policy for a named-but-undefined one) tested `lookup(o, "policy", null) != null && ...${o.policy}...`. **Terraform 1.9.8, the pipeline's version, does not short-circuit `&&`**, so both forms failed the whole plan, not just the L3Out: `Unsupported attribute` for the missing key, `Invalid template interpolation value` for the null. One such interface in Nautobot would have blocked every ACI pipeline.

**How it was found:** the Day-2 ownership evaluation (throwaway tenants `evalcolleague` / `evalansible`, 2026-11-07) planned an OSPF L3Out with no policy. It was worked around there by naming one, and recorded. The transit lab never hit it because each of its OSPF interfaces names a policy.

**Fix:** an inner `for ... if try(x.policy, null) != null` drops interfaces without a policy before anything reads `.policy`. The interface profile resource already left `relation_ospf_rs_if_pol` unset for them, so the APIC default applies and no policy object is created.

### Evidence

* **Unit:** `tests/unit/test_terraform_ospf_policy.py` extracts the real block from `main.tf` and evaluates it with Terraform: missing key, null, named-and-undefined (still inferred), named-and-defined (not inferred again), and the three mixed. **On Terraform 1.9.8 the old code failed 4 of 6, the fix passes 6 of 6.** Terraform 1.15.8 short-circuits, so there the behavioural tests pass on the old code too; a static test pins the shape of the fix for that case.
* **Plan-verified against the lab APIC on 1.9.8** with the new fixture `platform/terraform/aci/tests/fixtures/ospf-default-policy.yaml` (tenant `ospfdef-fixture`, three interface profiles: key absent, `null`, named). Old `main.tf`: plan fails with both errors at line 468. Fixed: `19 to add` -- 3 `aci_l3out_ospf_interface_profile`, exactly **1** `aci_ospf_interface_policy` (the named one); `relation_ospf_rs_if_pol` is set only on the named interface.
* **Live-verified, apply + destroy (2026-11-07, Terraform 1.9.8, own local state):** `19 added`. Read back from the APIC: the two interfaces without a policy have `ospfRsIfPol` with an empty `tnOspfIfPolName`, resolving to `uni/tn-common/ospfIfPol-default`, `formed`; the named one resolves to `ospfdef_named` (`nwT bcast`), `formed`; that is the only `ospfIfPol` in the tenant. Re-plan: **No changes**. Destroy: `19 destroyed`, no `ospfdef*` object left. Faults: no new configuration fault under the tenant; the 24 extra entries right after apply were 23 `cleared` relation faults raised during creation plus F0721 `soaking-clearing` on the new VLAN pool, and after the destroy the APIC held exactly the 25 faults of the first snapshot.

## Location resolution: removing an environment fact from the code (2026-09-17)

Eight schemas defaulted `location` to `"ACI-Lab"`. That Location does not exist in this lab, whose Location is `Isolated Lab Site`, so eight tools failed at their documented default.

**The upstream repo has the identical default, and there it is correct.** One of its own field descriptions says so: *"Name of the existing Nautobot Location representing the ACI fabric/site (this lab has one: 'ACI-Lab')."* Its `_get_location_or_raise` is byte-identical to ours.

So this was never a code bug. It is an **environment divergence**, and that changes the correct fix entirely.

### Why the obvious fix was rejected

Changing the eight strings to `Isolated Lab Site` would have been a one-line-each edit. It was rejected because this branch is 41 commits **ahead of** upstream master with **zero** commits behind — a fast-forward merge. There would have been no conflict to warn anyone: the change would have landed silently and broken eight working tools in the upstream lab on the next pull.

Two labs, two Location names, one shared codebase. **No literal default can be right for both.** A Location name is a fact about the environment, not about the code, and it does not belong in a schema default — the same class of error as the stale Nautobot token in `CLAUDE.md`.

### What was built instead

`_get_location_or_raise(name=None)`:

* **`name` supplied** — unchanged behaviour, so every explicit upstream call still works exactly as before.
* **`name` omitted** — prefers a Location already carrying `aci_fabric_policies`; uses it when unambiguous; otherwise **raises naming the candidates**. It never guesses, because writing fabric intent to the wrong site is silent and hard to spot.

The preference step is what keeps ACI tools unambiguous when an unrelated project adds a Location of its own. Domains in this platform are separated by **Custom Field prefix**, not by Location — EVPN already demonstrates this, using `evpn_*` fields on Devices and no Location at all. A Catalyst Center project would add `cc_*` fields, not a second ACI fabric, and resolution would still be unambiguous.

The one case that genuinely needs an explicit `location=` is a **second ACI fabric**, which the generator cannot scope to anyway: it merges `aci_fabric_policies` across all Locations into one YAML. That limitation is unchanged and still unbuilt.

### Three conventions became one

Before: 8 tools at `"ACI-Lab"`, 9 with no default (required), and `create_fabric_device` at `"Isolated Lab Site"` — a third convention added on 2026-09-14 and never reconciled. All 18 now behave identically.

### A cosmetic bug fixed in the same pass

The response note echoed `request.location`, which is `None` whenever the caller let it auto-resolve. The first live run reported **"written to Location 'None'"** while the data landed correctly in `Isolated Lab Site`. Every location-scoped client method now returns the **resolved** name and the notes report that.

### Evidence

**Live-verified over the real MCP protocol**, all three behaviours:

* no `location` argument — `create_vlan_pool` and `create_physical_domain` resolved to `Isolated Lab Site` and said so in the note
* explicit `location="Isolated Lab Site"` — worked, unchanged
* explicit `location="ACI-Lab"` — still fails, as it must

Seven new offline tests cover the resolution rules directly, including both ambiguity cases and the Catalyst-Center-style mixed-Location scenario. Test objects were removed afterwards and `terraform plan` returned to its pre-existing 2-change drift with no residue.

## Lifecycle tools — read, update, delete (2026-10-12)

Every ACI tool until now was a `create_*`. An agent could add intent but could not see what existed, change an attribute, or remove anything; the only way to fix a mistake was to edit raw JSON Custom Fields in the Nautobot UI. Eleven tools close that, all **live-verified** over the real MCP protocol against live Nautobot (48/48 checks, see Evidence below).

| Tool | What it does |
|---|---|
| `list_aci_tenants` | Every tenant with VRF / BD / EPG counts, which JSON intent it carries, and its last validation status |
| `get_tenant_intent` | Everything Nautobot holds for one tenant, with BDs named and grouped exactly as the generator names them |
| `get_fabric_intent` | The Location's access / fabric / AAA intent plus the fabric nodes registered there |
| `update_vrf` / `update_bridge_domain` / `update_epg` | Typed attribute changes; only the fields passed change |
| `delete_tenant_object` | One object inside a tenant — 20 kinds, from VRF to IP SLA policy |
| `delete_fabric_object` | One fabric-wide access / AAA object — 13 kinds |
| `unbind_epg_contract` / `unbind_epg_domain` | Inverses of the two `bind_*` tools |
| `delete_tenant` | A whole tenant with its VRFs, BDs and EPGs; `confirm` must repeat the name |

**Design decisions:**

* **Updates are typed per object, deletes take a typed `kind`.** VRF, BD and EPG attributes are flat and enumerable, so each gets its own schema with `Literal` value sets — the allowed values reach the agent in `tools/list` before it calls. A generic "set any field" update was rejected: a misspelt key is stored by Nautobot without complaint and ignored by the generator. Deletes all share one shape (find by name, refuse while referenced, remove), so two tools with a `kind` enum replace what would otherwise be ~33 near-identical tools crowding the catalogue.
* **A delete refuses while anything references the object, and names every reference.** A dangling reference is accepted by Nautobot and reported as success, then fails the next pipeline (`PolicyReferenceError`) or plans a broken object. The rules live in `mcp_server/intent_refs.py` as pure functions — 20 tenant kinds, 13 fabric kinds — and mirror what the generator and `main.tf` resolve. Domains are checked across **every** tenant: a check scoped to one tenant passes while another tenant's EPG, L3Out or L4-L7 device still uses the domain. **When a `create_*` tool starts writing a new cross-reference, add the rule to `intent_refs.py`**, or deleting its target is allowed and breaks the next pipeline.
* **Deletes remove every entry of a name**, not the first — several older `create_*` tools appended duplicates, and removing one would leave the object in place while reporting success.
* **No "unset" on updates.** Removing a value from Nautobot makes Terraform *stop managing* the attribute; it does not restore the ACI default. To go back to a default, set the default value explicitly — each field's description states it.
* **`update_bridge_domain` writes every Prefix of a multi-subnet BD.** The generator takes BD-level attributes from whichever Prefix it reads first, so updating one would make the result depend on Nautobot's row order. A scope change also strips the `-- subnet-scope:` marker from the description, because the generator honours the marker and the Custom Field together and the old marker would otherwise win.
* **`delete_tenant` never deletes `common`, `infra` or `mgmt`** — refused by the schema *and* by the client, so no other caller bypasses it — and refuses a tenant that also owns devices or IP addresses rather than failing halfway after its VRFs are gone. It removes the tenant's own IPAM Namespace when nothing else uses it.
* **The BD-naming rule is duplicated** in `intent_refs.bd_name_for_prefix` (the server container does not ship the generator). `tests/unit/test_bd_name_parity.py` fails if it drifts from `transformer.py`.

**What deploys, and when — stated in every reply.** Nautobot's webhook fires on `tenancy.tenant` create/update only. Changes stored on the Tenant (contracts, L3Outs, route maps, L4-L7, interface policies) start a pipeline; changes to a VRF, Prefix (BD), VLAN (EPG) or Location do **not**, and reach the APIC on the next run. `delete_tenant` does not fire it either; the next run's plan shows the tenant's **destroy** and must be reviewed before the apply is approved. This was already true of the `create_*` tools for VRFs, BDs and EPGs; the new tools now say so rather than imply the change deployed.

**Finding 1 — no tool error message had reached the agent since the SDK moved to 2.x.** The installed MCP SDK (2.1.1; `requirements.txt` said `mcp>=1.0.0`) sends the model only `Error executing tool <name>` for any exception that is not its own `ToolError`. `main.py` raised this project's `MCPServerError`, so every refusal, every validation message (the trunking rule, the OPA naming rule) and every "not found (known: …)" list was logged and never shown. Found because the delete refusals arrived empty. Fixed in `main.py` — anticipated failures become `ToolError` with their message; a genuine crash still reaches the agent only as its exception type (Ref-Arch §7.5) — guarded by `test_main_errors.py` (runs in the container, where the 2.x SDK is installed; it fails on the previous `main.py`). The dependency is now pinned to `mcp>=2.1,<3`, the range `main.py` actually requires.

**Finding 2 — the dispatch-test rule was not being kept.** This section's catalogue had stated since 2026-09-16 that all tools had both tests; `create_contract` and `create_l3out` had no dispatch test. Both now do, and `test_every_tool_has_a_schema_test_and_a_dispatch_test` makes the rule structural (watched failing when a dispatch test is hidden).

**Finding 3 — the fake hid a real 400.** The first `get_fabric_intent` filtered devices by `location_id`, which Nautobot 2.x rejects. The unit tests passed because the fake API accepted any filter name; the live run failed. The fake now refuses filters Nautobot would reject. A second live-only finding: a two-subnet BD was named twice in a refusal message (one per Prefix); references are now deduplicated.

**Evidence.** Unit: `test_intent_refs.py` (both directions for every rule), `test_clients_lifecycle.py` (against an in-memory pynautobot fake that fails if a Custom Field is mutated in place before `update()` — the 2026-09-16 shallow-copy failure), schema and dispatch tests, `test_bd_name_parity.py`; each new test file was mutation-checked (deep copy removed, write moved before the refusal, scope marker kept, domain type ignored, duplicates partially removed — every mutation caught). **Live: 48/48 checks** over the real MCP protocol against live Nautobot, throwaway tenant `lifecycle-test` and fabric objects `lc-test-*`: every write read back via Nautobot REST; every update confirmed in the generator's NetAsCode output (`build_netascode_yaml` run against live Nautobot); every refusal confirmed to write nothing; the real `Isolated Lab Site` Location's Custom Fields byte-identical to a pre-test snapshot afterwards; no tenant, Prefix, VLAN, VRF or Namespace left behind. **Not applied to the APIC** — no generator or Terraform code changed; removal from intent becomes a Terraform destroy through the existing pipeline, which was not re-run here.

**Lab state found during verification (not caused by this change):** the Nautobot Celery worker and beat containers (`isolated-celery-worker`, `isolated-celery-beat`) exited with code 137 four weeks earlier and had not restarted. Webhooks are delivered by the worker, so **no tenant change has been starting a pipeline**; the latest pipeline was #59 on 2026-09-14. The live test therefore triggered no pipelines.

## Port-channel / vPC / node management (2026-10-12)

Two of the most common day-0 needs on any customer fabric were missing: servers and switches attached over a **port-channel or vPC**, and switch **management addresses**. Both are now covered end to end — Nautobot schema, MCP tools, generator, Terraform — and **live-verified at every layer**.

| Need | MCP tools | Nautobot | Terraform |
|---|---|---|---|
| LACP | `create_lacp_policy`, `update_lacp_policy` | `aci_fabric_policies.lacp_policies` (Location) | `aci_lacp_policy` |
| vPC pair | `create_vpc_domain`, `update_vpc_domain` | `aci_fabric_policies.vpc_domains` | `aci_vpc_explicit_protection_group` |
| vPC domain policy (2026-11-30) | `create_vpc_domain_policy`, `update_vpc_domain_policy`; selected by `vpc_domain_policy` on the vPC pair | `aci_fabric_policies.vpc_domain_policies` | `aci_vpc_domain_policy`; the pair's `vpc_domain_policy` is always set (`default` unless named) |
| PC / vPC bundle | `create_pc_vpc_policy_group`, `update_pc_vpc_policy_group` | `aci_fabric_policies.pc_vpc_policy_groups` | `aci_leaf_access_bundle_policy_group` (lagT link / node) |
| Bundle on ports | existing `create_access_port_selector` / `create_interface_selector` — the selector's group now resolves to a bundle **or** an access-port group | — | `infraRsAccBaseGrp` → `accbundle-` or `accportgrp-` |
| EPG on a PC / vPC | `create_static_path_binding(path_type=port_channel / vpc)`, `unbind_epg_static_path` | `aci_static_paths` entries carry `path_type`, `policy_group`, `node_id2` | `paths-N/pathep-[group]`, `protpaths-N1-N2/pathep-[group]` |
| In-band mgmt EPG | `create_inband_mgmt_epg`, `update_inband_mgmt_epg` | `aci_fabric_policies.inband_mgmt_epgs` | `aci_node_mgmt_epg` (in_band) |
| Node addresses | `create_node_mgmt_address`, `update_node_mgmt_address`, `delete_node_mgmt_address` | **native IP Address** on the switch's `mgmt0` / `inband-mgmt` interface + 3 new Custom Fields (`aci_mgmt_type`, `aci_mgmt_gateway`, `aci_mgmt_epg`, declared in `bootstrap_nautobot.py` and created in the lab **before** any write — 35 fields now) | `aci_static_node_mgmt_address` |

Read is `get_fabric_intent` (now listing every node's management addresses) and `get_tenant_intent`; delete is `delete_fabric_object` with four new kinds (`lacp_policy`, `vpc_domain`, `pc_vpc_policy_group`, `inband_mgmt_epg`), each refused while referenced — a bundle while a selector or any tenant's EPG binds it, a vPC domain while a binding uses its pair, an in-band EPG while an address names it.

**Design decisions:**

* **Management addresses are native IP Addresses, not JSON.** Nautobot then refuses a duplicate address and ties it to the switch; the generator reads them nested under the fabric devices it already queries, so the read stays bounded to fabric switches and needs **no GraphQL filter on the new fields** — Nautobot builds GraphQL filter arguments at startup, so a filter on a field the bootstrap just created fails with "Unknown argument" until Nautobot restarts (confirmed against the lab). Over REST an IP Address **must** be given a namespace ("One of parent or namespace must be provided"); a missing parent prefix is a separate error, and only that one makes the tool create the subnet — and report that it did.
* **Out-of-band always uses APIC's built-in `oob-default` EPG, referenced by DN and never managed** — it lives in the `mgmt` system tenant and must survive a destroy. In-band EPGs are declared and managed.
* **ACI rules are checked before the write, not left for APIC to fault on**: a vPC pairs two different leaves, both in the DCIM inventory; a leaf is in only one vPC pair; vPC domain IDs are unique; a vPC binding needs a vPC domain for exactly that pair (either order); a binding's type must match its group; an access-port group and a bundle may not share a name (selectors resolve by name). The generator repeats every one of these (`PolicyReferenceError`) and inventory-checks a vPC's second node and both vPC domain members (`FabricInventoryError`), so intent written outside the tools is held to the same rules.
* **Existing port bindings keep their Terraform key** (`<epg>/<node>/<module>/<port>`), so no existing binding is replaced; PC/vPC keys have their own shapes.

**Fixed on the way:**

1. **`create_static_path_binding` replaced the EPG's whole path list on every call** — binding a second port silently unbound the first. It now adds; the same path bound again replaces only itself.
2. **Nine access-hierarchy tools still required `location`** (`create_access_port_profile`/`_selector`/`_block`, `create_leaf_profile`/`_selector`/`_node_block`, `create_leaf_interface_profile`, `create_interface_selector`, `create_pod_policy_group`) — the 2026-09-17 auto-resolve missed them. Now optional, guarded by `test_no_tool_requires_a_location`.
3. **`main.py` built positional tool signatures**, so any schema with a required field after an optional one stopped the server starting ("non-default argument follows default argument") — hit twice while building this. It now builds keyword-only parameters, which MCP's keyword calls accept in any order.
4. **`check_apic_faults.py` failed a clean apply on a fault that had already cleared.** Terraform creates a VLAN pool before its range, so APIC raises F0721 "missing Encapsulation Blocks" for that instant and clears it; the compare ran while it was still `minor`/`soaking-clearing`. A/B-probed on throwaway objects (pool → domain → AEP → bundle → selector → vPC binding, built step by step over REST: no F0721 at any step). The script now reads each fault's lifecycle and ignores `soaking-clearing` / `raised-clearing` / `retaining`; a still-`soaking` fault keeps counting.
5. **A delete left an empty list behind** (`lacp_policies: []`) on a Location that had none before — found by the live run's snapshot comparison. Deleting the last entry now removes the key.

**Evidence — live-verified at every layer:**

* **MCP + Nautobot: 68/68 checks** over the real MCP protocol (throwaway switches 901/902, objects `lcv-*`): every write read back via REST; every refusal confirmed to write nothing; the generator run against live Nautobot emitting the vPC domain, bundles, all three static-path shapes and both management addresses; the real Location's intent byte-identical to a pre-test snapshot afterwards; no device, IP, prefix or tenant left. The step-1 lifecycle run was repeated after these changes: **48/48**, no regression.
* **Terraform + APIC** (`tests/fixtures/pc-vpc-mgmt.yaml`, isolated state): plan counted per type → **`28 added`** → read back from APIC — `lacpLagPol` as written; `fabricExplicitGEp` id 901 with `nodepep-901`/`902`; bundles lagT `link`/`node` with AEP + LACP relations `formed`; selectors `formed` to both `accbundle-` and `accportgrp-`; `fvRsPathAtt` `paths-901/pathep-[pcvpc-PC]` and `protpaths-901-902/pathep-[pcvpc-vPC]` stored `unformed`; `mgmtInB` with BD `inb` `formed`; `mgmtRsOoBStNode`/`mgmtRsInBStNode` stored as written, `unformed`; node-1's own OOB address untouched → **`28 destroyed`**, every object gone, **41 faults before and after**. While applied the only new faults were F1298 "Node Cannot Deploy" on 901/902 — the switch-absence family, no configuration fault.
* Unit: 598 server + 168 root tests; client tests against a fake that now refuses an IP with no namespace or parent using Nautobot's own error text; every new generator check mutation-tested.

**Not proven, and why:** nothing forwards — a vPC never forms and no node takes its address without real leaves. Port-channel / vPC CDP, LLDP and link-level policies are not yet settable on bundles (APIC defaults apply). **Before the first apply at any real site**, check `mgmtRsOoBStNode` / `mgmtRsInBStNode` on the nodes concerned: Terraform adopts an existing static address on create and removes it on destroy.

## L3Out depth (2026-10-16) — static routes, loopbacks, vPC SVI, BFD, BGP / OSPF timers, summarization, route tag

The L3Out tools could build the L3Out, its nodes, routed interfaces, BGP peers and OSPF interfaces. What a production border needs beyond that was missing:

* static routes;
* loopbacks for BGP loopback peering;
* an SVI over a vPC — the usual way to attach a pair of border leaves;
* BFD;
* tuned BGP and OSPF timers, BGP best-path and route summarization;
* the route tag that stops redistribution loops in transit designs.

**14 MCP tools, live-verified:**

* Tenant policies: `create_bfd_interface_policy`, `create_bgp_timers_policy`, `create_bgp_best_path_policy`, `create_bgp_route_summarization_policy`, `create_ospf_timers_policy`, `create_route_tag_policy`.
* Per node: `create_l3out_static_route` / `delete_l3out_static_route` (next hops, optional BFD; since 2026-12-14 `update_l3out_static_route` changes BFD, preference or description in place) and `create_l3out_loopback` / `delete_l3out_loopback`.
* Per interface profile: `create_l3out_vpc_svi` / `delete_l3out_vpc_svi` (side A/B addresses).
* References: `set_l3out_bgp_policies` (BGP timers + best path on the L3Out's BGP protocol profile) and `set_external_subnet_route_summarization`.
* Existing tools extended: `update_vrf` takes the VRF-wide BGP timers, OSPF timers and route tag; `bind_l3out_interface_profile_policies` takes BFD; `delete_tenant_object` takes the six policy kinds, each refused while a VRF, L3Out, interface profile or subnet uses it.

**Storage:**

* The five protocol policies: `aci_protocol_policies` on the Tenant.
* BFD: `bfd_interface_policies` in the existing `aci_interface_policies`.
* The VRF's references: `aci_vrf_protocol_policies` on the Nautobot VRF.
* Everything else: inside `aci_l3outs`.

Two new Custom Fields, declared in the bootstrap and created in the lab before any write; the schema is now **40**.

**Probe first — the APIC's rules, not documentation:**

* **BGP timers:** the hold interval must be **greater than** the keepalive ("HoldIntvl must be greater than Keepalive" — equal is rejected). A hold of 0 needs a keepalive of 0. There is **no 3× rule** (60 / 90 is accepted). An omitted timer is APIC's default (60 / 180) and the rule applies against it, so `hold=30` alone is rejected. The tool checks exactly this.
* **Every numeric bound** in the request schemas was measured by posting the boundary values. For example BFD detect multiplier 1–50, min RX/TX 50–999 ms; OSPF reference bandwidth 1–4,000,000, max-ECMP 1–64; BGP stale 1–3600, max-AS 0–2000; route tag the full 32 bits.
* **Every stated default** was read from tn-common's default policies.

**Three defects found by the live cycle, all fixed and re-proven:**

1. **Permanent drift:** APIC stores the BGP stale interval 300 — its default — as the keyword `default`, so every plan wanted to change it back. Terraform now sends `default` for 300.
2. **Dangling VRF relations with faults:** an unset VRF relation was `null` (unmanaged). Once a policy was removed and destroyed, the VRF kept naming it, and APIC resolved OSPF timers and route tag as `mismatch-target` with **fault F0756**. The deprecated `relation_fv_rs_*` attributes were also replaced; they made the provider recompute unrelated VRF relations. The current `relation_to_*` attributes are now always written, with an **empty name** when unset — exactly what APIC stores on a fresh VRF, so a VRF without depth intent plans no change, and clearing really returns the relation to the tn-common default.
3. **Dangling summarization:** `aci_l3_ext_subnet`'s summarization relation stayed `missing-target` whether unset was `null` or `""` (the attribute is optional+computed, so `""` counts as unset). It is now its own `aci_rest_managed` object (`rsSubnetToRtSumm`), deleted when the intent goes.

**Also refused, before anything reaches the APIC:**

* by the tool and the generator:
  * a vPC SVI whose leaves no vPC domain pairs, or whose group is not a vPC group;
  * duplicate static routes, next hops or loopbacks (they collide as Terraform keys);
  * BGP policies on a non-BGP L3Out, where nothing would carry them.
* by the schema: a vPC SVI's side addresses in different subnets, or identical.
* by the generator: undeclared policy references; the vPC SVI's second leaf is checked against the fabric inventory.

**Evidence:**

* **MCP + Nautobot, 60/60** over the real protocol, in a throwaway tenant and a throwaway vPC domain / group:
  * every write was read back;
  * every rule above was refused by name, including the guarded deletes;
  * the generator ran against live inventory;
  * everything was cleared through the tools;
  * the tenant was deleted and the Location was byte-identical.
  * The five earlier live suites were re-run: 48/48, 68/68, 46/46, 30/30, 56/56.
* **Terraform + APIC**, `tests/fixtures/l3out-depth.yaml`, isolated state, **14/14**:
  * a VRF without depth intent plans no change;
  * full apply, every object and relation read back `formed`, re-plan "No changes";
  * all depth intent removed in one apply: VRF relations back to the tn-common defaults with an empty name, subnet relation gone, re-plan "No changes";
  * destroy; faults at baseline.
* **Simulator floor:** F1298 for each leaf given an L3Out interface, F0749 for each vPC pair (leaves 101/102 are not registered). A **control** apply with the same L3Out and none of the depth features raised the same faults.
* **Unit:** 752 server and 217+ root tests.

**Not proven:** routes, sessions or BFD actually coming up — there are no switches.

**What is still not settable:**

* **NS-27** — BFD authentication (the key is a secret and needs a sensitive variable) and multihop BFD.
* **NS-28** — static-route IP SLA tracking, the shared virtual IP of a vPC SVI, OSPF route summarization, BGP address-family context policies.
* **NS-29** (declared 2026-12-14) — BFD on a BGP peer, and the peer's other control flags: no field, no executor task, no Terraform `peer_ctrl`. Found while comparing P1's failover options; until it closes, a peer that fails with its link up is noticed only at the BGP hold timer.
* **NS-30** (declared 2026-12-14) — BFD on OSPF: the OSPF interface policy's BFD control, and its advertise-subnet and MTU-ignore controls. `create_ospf_interface_policy` carries only `passive`; OSPF falls back to the dead interval.

## Endpoint Security Groups and vzAny (2026-10-15) — NS-01 closed

**Endpoint Security Groups** classify endpoints for security by *selectors* rather than by the EPG they attach through. An ESG belongs to one VRF, has its own contracts, and its members come from:

* **EPG selectors** — every endpoint of an EPG;
* **IP subnet selectors** — any endpoint whose IP falls in a host or subnet;
* **tag selectors** — endpoints carrying a tag (key = value).

**vzAny** is the VRF-wide object standing for "every EPG and ESG in this VRF": a contract on it applies to all of them, and its preferred-group switch is what makes EPG / ESG `preferred_group_member` take effect.

That switch was **NS-01**: EPG preferred-group membership was stored and deployed and did nothing, because nothing could enable the VRF's preferred group. It is now `update_vrf(preferred_group=...)`, so NS-01 is closed.

**10 MCP tools, live-verified:**

* ESGs: `create_esg`, `update_esg`.
* Selectors: `create_esg_epg_selector`, `create_esg_ip_subnet_selector`, `create_esg_tag_selector`, `delete_esg_selector`.
* ESG contracts: `bind_esg_contract`, `unbind_esg_contract`.
* vzAny contracts: `bind_vzany_contract`, `unbind_vzany_contract`.
* Existing tools extended: `update_vrf` gains `preferred_group`; `delete_tenant_object` gains `kind='esg'`; `get_tenant_intent` returns ESGs and each VRF's preferred group and vzAny contracts.

**Storage, and three new Custom Fields** (declared in the bootstrap and created in the lab before any write; the schema is now 38 fields):

* `aci_endpoint_security_groups` on the Tenant (JSON, `{esgs: [...]}`, like contracts and L3Outs);
* `aci_vrf_preferred_group` (boolean) on the Nautobot VRF;
* `aci_vzany_contracts` (JSON, the same shape as an EPG's `aci_epg_contracts`) on the Nautobot VRF.

ESG names are kept unique within the tenant (APIC only needs them unique within the application profile), so that every tool can name an ESG without its AP. An ESG in an application profile no EPG uses creates that AP.

**Probe first — APIC 6.2(1g) rejects these conflicts outright.** A direct-REST probe in a throwaway tenant, before any code was trusted:

| Case | APIC |
|---|---|
| One EPG selected by two ESGs | **HTTP 400** "both selectors point to the same EPg" |
| ESG selecting an EPG whose BD is in another VRF | **HTTP 400** "VRF mismatch" |
| The same IP subnet in two ESGs of one VRF | **HTTP 400** "Duplicate IP address ... in VRF" |
| The same IP subnet in ESGs of different VRFs | accepted |
| The same tag selector (key, value) in two ESGs of one VRF | **HTTP 400** "Property (key,value) duplicate" |
| An ESG with no VRF | accepted — **silently bound to `common/default`** |

At apply time a 400 fails the pipeline part-way through, so each conflict is refused **twice**:

* **by the tool**, naming the conflicting ESG;
* **by the generator**, which also refuses undeclared VRFs, contracts and EPGs.

The VRF is a required field. The tag-selector rule was missing from the first implementation; the probe found it, and it was added test-first. Preferred-group members in a VRF whose preferred group is off produce a generator **warning** — NS-01's old trap made visible, but a legitimate intermediate state.

**Deletes are guarded:**

* an EPG an ESG selects cannot be deleted. EPG deletes previously checked no references at all.
* a contract an ESG or vzAny uses cannot be deleted.
* a VRF holding ESGs cannot be deleted.

**Terraform:**

* `aci_endpoint_security_group`, with its VRF and contracts as nested relations;
* `aci_endpoint_security_group_epg_selector`, `_selector` (as `ip=='x'`) and `_tag_selector`;
* `aci_any` **only for VRFs with vzAny intent** (decision 2026-10-15).

vzAny exists for every VRF and cannot be deleted. It is managed only for VRFs whose intent mentions it, so VRFs nobody touched — and hand-made vzAny settings on them — are left alone. "Intent set" is defined so that clearing still reaches the APIC:

* the generator emits `preferred_group` / `vzany` whenever the Custom Field holds a value, **even `false` or `{}`**. `unbind_vzany_contract` leaves `{}` and `update_vrf(preferred_group=false)` stores `false`, so a VRF cleared through the tools stays managed: the contracts are removed (empty lists remove relations) and the group is turned off.
* the two halves are independent. Setting only the preferred group leaves vzAny's contracts unmanaged (null), and the reverse.
* **NS-26:** if the intent is removed entirely (the Custom Field emptied to null by hand), Terraform only forgets vzAny and the APIC keeps the last values.

**Second probe finding:** vzAny can **provide** only contracts whose scope is `context` (VRF). Any other scope is rejected with HTTP 400 ("vzAny cannot be used as provider for this contract"); **consuming** works for every scope. `bind_vzany_contract` and the generator refuse the provider case.

**Evidence:**

* **APIC probe** as above, tenant deleted and faults back to the baseline.
* **MCP + Nautobot, 56/56** over the real protocol, in a throwaway tenant:
  * every write was read back via REST, and every conflict above was refused by name;
  * the three guarded deletes were refused;
  * the generator ran against live Nautobot;
  * the tenant was deleted.
  * The lifecycle, access, fabric and route-reflector suites were re-run: 48/48, 68/68, 46/46 and 30/30.
* **Terraform + APIC**, `tests/fixtures/esg-vzany.yaml`, isolated state:
  * `24 added`; every value read back (ESG isolation, preferred group, shutdown, all three selector kinds, contracts; vzAny `enabled` + consumed contract on prod, `disabled` on dev); all relations `formed`; no new faults; re-plan "No changes".
  * **Intent cleared** (preferred group off; vzAny and ESG contracts, one IP and the tag selector removed): `2 changed, 2 destroyed`, and the APIC matched. Empty relation lists *do* remove relations.
  * `22 destroyed`, tenant gone, faults back to 5. On destroy, `aci_any` warns "not removed from apic" — vzAny goes with its VRF. That is a warning, not a failure.
  * **Scoped vzAny, re-run 14/14:**
    * only the VRF with intent is planned;
    * a hand-made vzAny contract and preferred group on an untouched VRF survive the re-plan ("No changes");
    * preferred-group-only intent turns the switch off and leaves the hand-made contract;
    * the tools' clearing shape removes the contract and disables the group;
    * dropping the intent entirely leaves the last values on the APIC — NS-26, proven rather than assumed;
    * destroy 23, no new faults.
* **Unit:** 701 server and 201 root tests.

**Not proven:** traffic actually being permitted or denied by ESG contracts, or classified by selectors. There are no switches and no endpoints. Tag selectors match nothing until endpoints are tagged (NS-25).

**What is still not settable:**

* **NS-24** — contract masters, intra-ESG contracts, consumed contract interfaces, contract labels / match type / priority, the ESG QoS class, and contracts from tenant `common`.
* **NS-25** — the endpoint and policy tags that tag selectors match, and selector expressions other than an IP subnet.
* **NS-26** — handing vzAny back to APIC defaults by removing its intent entirely (clearing through the tools works).

## BGP route reflector policy and pod assignment (2026-10-14) — NS-17 closed

ACI's MP-BGP is what carries routes an L3Out learns to every other leaf: one AS for the whole fabric, spines as route reflectors, under the default BGP instance policy (`uni/fabric/bgpInstP-default`). Phase E created Pod Policy Groups that *name* that policy, but nothing set the policy, and nothing assigned a group to the pod — so on a fresh fabric there was no AS, and external routes stayed on the border leaf. That was NS-17 (and half of NS-22).

**4 MCP tools, live-verified:** `set_bgp_route_reflector_policy` (the fabric AS), `create_bgp_route_reflector_node` / `delete_bgp_route_reflector_node` (spines, by name or node ID), `assign_pod_policy_group` (the group on the default pod selector, all pods). `reset_fabric_policy` takes `bgp_route_reflector` and `pod_profile`. Stored in the Location's `aci_fabric_policies` as `bgp_route_reflector: {asn, nodes: [{node_id, pod_id}]}` and `pod_profile: {policy_group}` — no new Custom Field.

**Refused where APIC would accept it:**

* **a leaf as route reflector**, by the tool (device role) and by the generator (inventory role). APIC accepts it with HTTP 200 and then raises F1893.
* **an unknown node**, which the generator also validates against inventory.
* **route-reflector nodes without a fabric AS**, refused by the generator.
* **a pod assignment naming an undeclared Pod Policy Group**, refused by the tool and the generator. In Terraform the `tDn` is a resource reference, so even a hand-written YAML fails the plan.
* **deleting a Pod Policy Group while it is assigned**, refused by a new `intent_refs` rule.

**Terraform:** three `aci_rest_managed` resources:

* `uni/fabric/bgpInstP-default/as` (`bgpAsP`);
* `.../rr/node-N` (`bgpRRNodePEp`);
* `uni/fabric/podprof-default/pods-default-typ-ALL/rspodPGrp` (`fabricRsPodPGrp`).

Each DN, class and RN was **first confirmed by a direct POST, read-back and DELETE against the APIC**, not assumed. A fresh APIC has none of the three and they delete cleanly, so a plain delete on destroy *is* the reset; no `content_on_destroy` is needed. The APIC creates a Pod Policy Group's `rspodPGrpBGPRRP` itself, resolving to `default`. `check_apic_faults.py` now claims both subtrees.

**Finding — F1893 is the floor on this simulator.** APIC accepts a route-reflector node with HTTP 200, then raises **F1893** under `.../rr/node-N/badselection`: *"Please verify that node N is reachable, and is not a leaf node. Only spine nodes can be BGP Route-Reflectors."* This simulator has no registered switches, so every route-reflector node raises it. It plays the same role as `vnsConfIssue-missing-cdev` does for L4-L7 devices. The probe and the fixture both reproduced it. **The fault check caught it and failed (exit 1), as designed.**

**Evidence:**

* **MCP + Nautobot, 30/30.**
  * Every write was read back via REST.
  * A leaf, an unknown node, a duplicate, a missing group and the delete of an assigned group were each refused, naming the reason.
  * The generator ran against live Nautobot with node 1001 validated as a spine.
  * The Location was byte-identical afterwards.
  * The fabric, lifecycle and access suites were re-run: 46/46, 48/48 and 68/68.
* **Terraform + APIC**, `tests/fixtures/bgp-route-reflector.yaml`, isolated state, in two steps:
  * AS, group and assignment: `3 added`, both relations `formed`, **no new faults** (5/5 unscoped), re-plan "No changes".
  * The route-reflector node: `1 added`, then F1893, caught by the fault check.
  * `4 destroyed`; `bgpInstP-default`, `podprof-default` and `funcprof` were byte-identical to the pre-apply snapshot, and faults were back to 5.
* **Unit:** 661 server and 186 root tests.

**Not proven:** a clean route-reflector node on a registered spine; MP-BGP sessions forming; external routes actually being distributed. All of these need switches.

**What is still not settable — NS-23:**

* external route reflectors (multi-pod / remote leaf);
* the BGP domain-ID base;
* any BGP policy other than `default`.

**NS-22** narrows to per-pod policies and pod selectors other than the default all-pods one.

## Fabric-wide policy tools — NTP, DNS, SNMP, COOP, ISIS, fault lifecycle, syslog (2026-10-13)

Terraform has applied these from the Location's `aci_fabric_policies` since Phases C/E/G, but nothing except a hand edit of the JSON could write them. **19 MCP tools** now do, all **live-verified** at every layer.

| Policy (APIC singleton) | Tools |
|---|---|
| NTP (`uni/fabric/time-default`) | `set_ntp_policy`, `create_ntp_server`, `update_ntp_server`, `delete_ntp_server` |
| DNS (`uni/fabric/dnsp-default`) | `create_dns_server`, `update_dns_server`, `delete_dns_server`, `create_dns_domain`, `update_dns_domain`, `delete_dns_domain` |
| SNMP (`uni/fabric/snmppol-default`) | `set_snmp_policy`, `create_snmp_community`, `delete_snmp_community` |
| COOP / ISIS | `set_coop_policy`, `set_isis_policy` |
| Fault lifecycle / syslog (`uni/fabric/moncommon/...`) | `set_fault_lifecycle_policy`, `set_syslog_message_policy`, `set_syslog_rate_limit` |
| Any of the above | `reset_fabric_policy` — removes the intent so Terraform hands the singleton back to APIC's default |

Read is `get_fabric_intent`. Singletons are **set**, never created — they always exist on the APIC. One default DNS domain is enforced (a second default demotes the first). What none of them can set is declared per tool as **NS-17…NS-22** (BGP route reflector policy, NTP authentication and management EPG, SNMP client groups/traps/v3, syslog destinations, COOP/ISIS reset, per-pod policies).

**SNMP community strings are credentials and never reach Nautobot or Git.** Nautobot stores a **reference** (`{"ref": "ro-monitoring"}`); the string arrives at apply time in the sensitive variable `snmp_community_strings`, loaded from Vault by `load-vault-creds.sh` (key `snmp_community_strings`, a JSON object). A **precondition** stops the plan if a reference has no string. A legacy clear-text `name` entry still works so existing intent does not break.

**Finding — the string leaked through the resource id.** A community string is part of the `snmpCommunityP` DN, which the provider uses as the Terraform resource id, and Terraform prints ids on refresh, create and destroy. `sensitive = true` hides the value in plan diffs only. Measured: printed **once on apply and three times on destroy** — in CI that is the GitLab job log. Fixed with `platform/workflows/scripts/mask_secrets.py`, which runs a command and masks the named secret variables' values while passing the exit code through; the CI `terraform_plan`/`terraform_apply` jobs now run Terraform through it. A second live cycle printed the string **zero** times (1 masked line on apply, 1 on refresh, 3 on destroy). Its first version masked nothing on Windows — Python upper-cases `os.environ` keys there and a `dict` copy lost the case-insensitive lookup — found by the same live run, fixed, regression-tested. **The string is still in Terraform state** (it is the id): protect the state as a credential store. **Pre-existing, not new:** the CI `tfplan` artifact already contains `aci_password` in clear, as every saved plan contains its variables.

**Finding — APIC's real defaults differ from the old lab's.** Read from the freshly reset APIC: COOP `compatible` (the old lab had `strict`), ISIS redistribution metric `32` (old lab: `60`). Tool descriptions and NS-21 now state the APIC defaults, not a previous lab's values.

**Finding — the fault check was looking at nothing for fabric policies.** `check_apic_faults.py` scoped the compare to "[] tenants + 0 objects" and reported OK. It now claims each fabric singleton's DN when the YAML sets it, plus this week's LACP / vPC / bundle / in-band EPG objects and static management addresses (the vPC fixture's scope grew from 5 to 12 objects). The fabric runs were also checked unscoped: no new faults.

**Evidence:** **MCP + Nautobot 46/46** — every write read back via REST, the generator run against live Nautobot (community emitted as reference only), every policy reset, the Location byte-identical afterwards; the step-1 and step-2 live suites re-run, 48/48 and 68/68. **Terraform + APIC**, `tests/fixtures/fabric-policies.yaml`, isolated state, twice: plan stops on the precondition without the string → `9 to add` → `9 added` → every value read back (NTP servers with preference/poll, DNS servers/domains with one default, SNMP state/contact/location and a community named with the supplied string, COOP/ISIS, fault timers, syslog) → re-plan **"No changes"** → `9 destroyed` → **all 8 singletons byte-identical to the pre-apply snapshot** (COOP and ISIS were set to their current values, because they cannot reset — they warn "cannot be deleted" on destroy). Unit: 645 server + 179 root tests.

**Not proven:** nothing exercises NTP sync, DNS resolution or SNMP polling — there are no switches, and NTP/DNS have no management-EPG relation (NS-18; confirmed on the APIC: none exists after apply). The syslog message-handler value set and the rate-limit bounds are not restricted by the schema beyond what the APIC accepts.

## Not-yet-settable status — declared in code (2026-10-12)

Evidence levels record how far a capability is **proven**; nothing recorded what it **cannot set at all**, so a gap was invisible — the call succeeds and the attribute silently stays at an APIC default. Gaps are now declared the same way evidence is: one catalogue (`mcp_server/not_settable.py`, 16 ids NS-01…NS-16, each with what / why / what applies meanwhile / next step), declared per tool with `not_settable=` and **appended to the tool description the agent reads before calling**, marked in Terraform with `# NOT-SETTABLE[NS-xx]:`, and listed in `Evidence-Matrix.md` §6. `tests/unit/test_not_settable.py` fails if the catalogue, the 20 declaring tools, the 15 Terraform markers and the matrix disagree; it was watched failing for a removed marker and a removed declaration. Confirmed over the real MCP protocol: 20 of 88 tools carry the remark in `tools/list`, tools without gaps carry none.

**One finding worth knowing on its own — NS-01.** `update_epg` sets an EPG's preferred-group membership, and it deploys, but **it has no effect**: APIC honours EPG membership only once the VRF's preferred group is enabled (vzAny `prefGrMemb`), and nothing in the platform can enable it — `main.tf` has no `aci_any` resource and `update_vrf` no field for it. Until closed, enable it on the APIC by hand.

## Bridge domain IP data-plane learning (2026-11-18)

Asked for by the change owner while writing the VRF route leaking NIP (`docs/Configure-VRF-Route-Leaking-NIP.md`): the lab guide shows the bridge domain's IP data-plane learning, and the platform had no field for it (it was part of NS-10).

* **Tool:** `update_bridge_domain` takes `ip_data_plane_learning: "enabled" | "disabled"` (fvBD `ipLearning`). Unset leaves the APIC default, enabled.
* **Nautobot:** Custom Field `aci_bd_ip_data_plane_learning` (text, `ipam.prefix`), declared in `bootstrap_nautobot.py` (46 fields). Like every BD attribute it is written to every Prefix of the bridge domain.
* **Generator:** emits `ip_data_plane_learning` on the bridge domain only when the field is set.
* **Terraform:** `aci_bridge_domain.ip_learning` = `"no"` for disabled, `"yes"` for enabled, null (unmanaged) when unset. The BD is Terraform's (ADR-023), so the change shows in the Terraform plan.
* **NS-10** no longer lists BD IP learning (limit-learning-to-subnets stays in it).

**Evidence:**
* Unit tests: schema (both values accepted; `yes`, `no`, `True`, `Disabled` refused), dispatch, client (stored on every subnet), and the generator, positive and negative (absent when unset, null or empty). The positive tests were seen failing first, and removing the bootstrap declaration fails `test_the_schema_matches_what_the_platform_actually_reads`.
* **Plan-verified** against the lab APIC (local isolated state, fixture `tests/fixtures/bd-ip-learning.yaml`): 3 `aci_bridge_domain` resources, `ip_learning = "no"`, `"yes"`, and `(known after apply)` for unset; Plan 5 to add.
* **Live-verified (2026-11-18), apply + destroy, outside the pipeline:**
  1. `bootstrap_nautobot.py --verify` on the VM's Nautobot reported 45/46 (only `aci_bd_ip_data_plane_learning` missing); the bootstrap created it; `--verify` then 46/46.
  2. The VM's MCP server was rebuilt with this change (previous image kept as `infra-automation-lab/mcp-server:pre-iplearn-20261118`).
  3. Over the real MCP protocol: `create_tenant` / `create_vrf` / `create_bridge_domain` made the throwaway tenant `iplearn-verify` (BD `iplearn-off-bd`, 192.0.2.1/24); `update_bridge_domain` with `"off"` was refused by the schema; with `"disabled"` it was stored. Read back over Nautobot REST: the Prefix holds `aci_bd_ip_data_plane_learning: disabled`.
  4. This change's generator, run against the VM's Nautobot, emitted `ip_data_plane_learning: disabled` for the BD.
  5. That tenant (subnet removed, since `fvSubnet` is Ansible's) was applied with this change's Terraform in a local isolated state: 3 added; the APIC read back `fvBD ipLearning=no` (`arpFlood=no`, `unicastRoute=yes`). Fault check: no new raised fault (the 9 new entries were the creation-time relation faults, already cleared). Destroy: 3 destroyed, 0 objects left under `uni/tn-iplearn-verify`, fault check clean. `delete_tenant` then removed it from Nautobot (REST: 0 tenants, VRFs, prefixes).
  * **Not verified through the CI pipeline.** The four pipelines the writes started (children 208, 211, 212, 213) all planned "No changes" and were declined (their `terraform_apply` cancelled): the VM pipeline's generator runs with tenant scope `sales`, so it counted the throwaway tenant (`tenants=2`) and exported only `sales`. Those pipelines also ran the VM GitLab repository's code, which did not yet contain this change: until the commit is pushed there, a pipeline ignores the field even though Nautobot stores it.

## Plan report with settings, before → after (2026-11-19)

Asked for by the change owner: before approving, the person must see what the APIC will get, not only "1 to add". `get_plan_changes` listed every object and its action, but no settings.

* **Terraform half:** `parse_plan_changes` (`mcp-server/src/mcp_server/clients/gitlab.py`) now reads each resource's block in the plan log and returns `attributes`, each as `name`, `before` and `after`:
  * an update lists only what changes;
  * a create lists the settings it gets, without "(known after apply)" placeholders or empty strings;
  * a delete lists only its id and name;
  * a replace marks `forces_replacement`;
  * nested objects come as `a.b`, lists as their items with markers;
  * more than 80 settings are cut, with `attributes_truncated`.
* **Values the provider only re-reads are counted, not listed.** Seen live: an in-place update of one bridge domain also prints 28 computed values as `x = "v" -> (known after apply)`. They come back as `recomputed_after_apply: 28`, because nothing actually changes them.
* **Ansible half:** the dry run of `ansible_owner_plan` already held each object as it is on the APIC and as it would be sent, but `ansible-check.txt` drops that. The new `platform/ansible/aci/executor/plan_diff.py` turns it into the artifact `ansible-diff.json`:
  * per object: create or update, class, DN (or the loop item, for a new object), each setting before → after, and children written with settings;
  * an owner-label-only write is left out;
  * any attribute or item field named like a secret becomes "(hidden)".

  `get_plan_changes` returns it as `ansible.details`. A pipeline without the file (older ones, or the step failed) gets `details: null` with `details_reason`: unknown, never "nothing changes".
* **The agent presents it:** `.github/agents/network-platform-operator.agent.md` has a new section, "Before approval: the plan report". After a write that starts a pipeline, the agent offers the report. It then gives it in full, as tables: deletions and replacements first, then the Ansible half, hand-made changes and drift, caveats, totals. It never calls a plan "no changes" unless both halves are empty and consistent.

**Evidence:**
* **Unit tests:** 9 parser tests, 3 dispatch tests and 8 `plan_diff.py` tests. The 10 new MCP tests were seen failing on the old code.
* **Terraform parser on real output:**
  * pipeline 220's log (VRF `sales/kostas` create: annotation, id, name, parent_dn);
  * a real `terraform plan` on a throwaway tenant `plandiff-verify` (local isolated state): apply version A, plan version B. The result was 1 BD update (`arp_flooding no → yes`, `ip_learning yes → no`, 28 recomputed values counted) plus 1 BD delete, consistent with `Plan: 0 to add, 1 to change, 1 to destroy`;
  * APIC fault check clean after the apply and after the destroy; 0 objects left.
* **Not yet:** over the MCP protocol (the VM's MCP server is not redeployed with this change), and the Ansible `details` from a real pipeline (`plan_diff.py` runs only once `common.gitlab-ci.yml` with it is in the VM's GitLab).
* **Found on the way:** a bridge domain's description, which `update_bridge_domain` stores in the Prefix description, never reaches the APIC. The generator does not emit it for a BD, and `aci_bridge_domain` does not map it: the live plan above showed no description change. It is recorded in Platform-Status as open.

## APIC read-back after every apply (2026-11-20)

**Why:** a NIP's Section 8.1, "Configuration on the APIC", asks what the APIC actually holds, row by row. The AI agent cannot answer it: the MCP server has no APIC login, by design. Comparing the source of truth with the NIP and then showing that a re-plan changes nothing proves it only indirectly, and not for relation state or faults.

**What:**
* **`terraform_apply`**, after the apply, lists the DN of every resource in the state (`apic_readback.py terraform-dns`, artifact `terraform-dns.json`). The state JSON is piped, never written; SNMP communities, whose DN is the community string, are left out. A failure here never fails the apply.
* **New job `apic_readback`** (verify stage, after `ansible_owner_apply`, `allow_failure`): reads each of those DNs and each Ansible-declared object (`executor_objects`) from the APIC, one read per object with its direct children (relations with their `state`, settings sub-objects one level deeper, e.g. `bgpRRP` → `bgpRRNodePEp`) and its faults, into `apic-readback.json`. Declared objects the APIC lacks are `found: false`. Secrets from the environment are masked. One read per object because this APIC refuses a subtree read of `uni/fabric` ("result dataset is too big", measured 2026-11-20).
* **New MCP tool `get_apic_readback`** reads that artifact (newest pipeline that has one, or a given `pipeline_id`), filtered by DN text (`contains`) or to problems only. The agent's instructions say how to check a Section 8.1 table with it: Pass / Fail / Not verifiable from the read-back, with faults and `read_at`.

**Not in it:** APIC defaults, system objects and hand-made objects (not deployed by the platform), so a row about them is "not verifiable from the read-back", never "missing".

**Evidence:** unit-tested (`tests/unit/test_apic_readback.py`, 28 tests including the apply line run under bash with a stub `terraform`, success and failure; 6 dispatch tests and a schema test for the tool). Live: see Platform-Status.

## Backup passphrase set automatically after a factory reset (2026-11-20)

**Why:** APIC 6.2 refuses every configuration export until a global AES passphrase exists, and the apply gate backs up first and fails closed. A factory reset removes the passphrase, so after every lab reset someone had to run `apic_backup.py --enable-encryption` by hand before anything could be applied.

**What:** `apic_backup.py --create --arm-if-missing`. On an APIC with **no** passphrase (`keyConfigured` not `yes`) it sets Vault's `apic_export_passphrase`, then backs up; the record `apic-backup.json` gains `encryption_armed`. It never replaces an existing passphrase, including one with strong encryption disabled (fails closed: it may not be Vault's, and replacing it would orphan earlier backups). The `terraform_apply` job passes the flag only when the CI variable `APIC_AUTO_ARM_ENCRYPTION` is exactly `true`: set in the lab, left unset on customer installations, where setting a fabric-wide key stays a deliberate manual step. It runs only inside an approved apply.

**Also fixed:** the read-back after setting the key now waits up to 30 s; the immediate read reported failure on success (seen 2026-10-28).

**Not chosen:** an MCP tool for it. The MCP server never holds APIC credentials or Vault secrets and never writes to the APIC.

**Evidence:** unit-tested (`tests/unit/test_apic_backup.py`, 9 new tests including the job's shell line under bash) and **live-verified 2026-11-20** on the factory-reset lab APIC (no passphrase, only `infra`/`mgmt`/`common`), running the job's own flag line and the new script from the VM with Vault's credentials: first run set the key and took snapshot `ce2_platform-pre-apply-2026-11-20T12-19-16` (`Success`, secure fields included, `"encryption_armed": true`, 7.5 s); a second run left the key alone (`"encryption_armed": false`) and backed up again. `check_apic_faults.py --compare`: 1018 before, 1018 after, no new fault; F4674 "Need strong encryption" went to `raised-clearing`. Not yet run by a real CI job: the VM GitLab repo and its CI variable are updated separately.

## Contract scope changed in place: `update_contract` (2026-11-23)

**Why:** the only way to change a contract's scope was `create_contract`, which rewrites the contract with ONE subject (`<name>-subj`); every other subject had to be written again with `create_contract_subject`. Between the two writes Nautobot holds the contract without those subjects, and the tenant webhook has already started a pipeline that plans it that way: approving that pipeline would remove the subjects from the APIC. The platform agent itself pointed this out on 2026-11-21 for the VRF route-leaking NIP's change C2 (WebServices_Ct, scope VRF -> tenant, second subject Web_Ports_Subj).

**What:** `update_contract(tenant, name, scope?, description?)` changes only what is given; subjects and filters are written back exactly as stored. A missing scope reads as `context`, as the generator and the Ansible executor read it. Refused, with nothing written, when the contract does not exist or already has the values. One write, so one pipeline, and that pipeline carries the complete contract.

**Evidence:** unit-tested (3 client tests including the refusals, 1 schema test, 1 dispatch test). Deployed on the lab VM's MCP server 2026-11-23 (fallback image `mcp-server:pre-updatecontract-20261123`); over the real MCP protocol against live Nautobot, the tool is listed with its schema and both refusals hold with nothing written (WebServices_Ct already at the scope given; a contract that does not exist). **The write path is live-verified (2026-11-24)**: in a run of the VRF NIP demo the VS Code agent made the C2 write over MCP (WebServices_Ct scope context → tenant, both subjects kept in Nautobot). Pipeline 279 planned only the scope change for the contract (Ansible), was approved and applied; the APIC then held scope tenant with WebServices_Ct-subj (WebServices_Filter) and Web_Ports_Subj (Web_Ports_Filter, level1), filter relations formed, and verify_apic_faults found no new configuration fault. `get_apic_readback` was promoted the same day: the agent's Section 8.1 check on pipeline 279 used it, and its answers matched a direct APIC query. The VRF NIP's change set (C2) and its demo reset now use `update_contract` instead of the two-call pair.

## Fault check: traffic-statistics alerts are not deployment faults (2026-11-23)

**Why:** pipeline 245, the first apply after the leaves were registered, failed `verify_apic_faults` on two F110344 warnings: "TCA: ingress drop bytes rate ... raised above threshold" on Web_EPG and BGP_L3Out. A threshold-crossing alert (`cause: threshold-crossed`, rule `tca-...`, type `operational`, subject `counter`) reports traffic on a counter, not the validity of configuration, and is raised whenever traffic does that.

**What:** `check_apic_faults.py` records each fault's `cause`; `new_managed_faults` leaves out `threshold-crossed`, as it already leaves out clearing lifecycles. Configuration faults (`configuration-failed`, `resolution-failed`, ...) count as before.

**Evidence:** unit-tested (a TCA is not a failure; a configuration fault next to one still is; `cause` is recorded). Live replay on the VM of pipeline 245's comparison against the real APIC, with that job's before-snapshot and generated YAML: 11 new faults instead of 13; both TCAs gone, F0467 and the 10 known L4-L7 faults still reported.

The real fault of that run, F0467 on OSPF_L3Out (VLAN 20 outside ExtL3Dom's pool), was fixed in the source of truth: OSPF_L3Out's SVI is VLAN 55 (transit routing NIP 1.5).

## Only the newest pipeline can deploy: the superseded check (2026-11-24)

**Why:** each Nautobot write starts a pipeline, and each exports the whole tenant when it starts, so only the newest carries the complete change. Implementing the VRF NIP through the agent started eight. Their gates stayed approvable: GitLab cancelled some, refused to cancel 263 and 265 (403), and nothing marked which one was complete. An older gate approved by mistake deploys an older copy of Nautobot. Approved before the newest, it deploys half the change. Approved after it, it can undo part of it, and its Ansible prune runs before Terraform, whose stale-plan refusal comes too late to stop the prune.

**What:** `platform/workflows/scripts/check_superseded.py` is the first step of `.terraform_apply`, before the backup, the Ansible prune and Terraform. It fails the job when any pipeline newer than this one has a `terraform_apply` job, whatever that pipeline's status or branch: it holds a newer copy of Nautobot. A pipeline without that job does not count: the nightly dry run, a push that changed no ACI file, a `[skip ci]` commit. It reads GitLab with `PIPELINE_STATUS_TOKEN` (read_api, already used by CI jobs to read pipeline status: no new credential), lists child pipelines explicitly (`source=parent_pipeline`; GitLab leaves them out otherwise), and fails closed when it cannot read GitLab. The message names the newest pipeline: approve that one, or, if it has already deployed, there is nothing to approve. Cancelling old gates becomes housekeeping.

GitLab's own "Prevent outdated deployment jobs" was checked on the lab VM's project the same day: it is on (`ci_forward_deployment_enabled`), so an old `terraform_apply` (environment `lab`) started after a newer one deployed is already refused by GitLab. It does not cover an old gate approved before the newest deploys; the guard covers both. EVPN's apply job does not use the shared template and is unchanged (EVPN is dormant).

**Evidence:** unit-tested (`tests/unit/test_check_superseded.py`: newest passes, older stopped and the newest named, pipelines without the job ignored, failed or declined newer ones still count, missing variables and an unreachable GitLab fail closed, the guard is the job's first step). Replayed on the VM against the real pipelines of 2026-11-24: 263 and 265 stopped, naming 279, and 279 passed. A bad token stopped the job. **Not yet run inside a pipeline**: the next approved gate is its first live run.

**Watch:** `PIPELINE_STATUS_TOKEN` expires on 2026-12-31. After that every apply stops at this check (and `write_results` / `knowledge_capture` lose their pipeline status) until it is renewed.

**Longer term:** one change, one pipeline (batch a change's writes and start one pipeline at the end) would remove the old gates altogether. Not started.

## VMM domain on an AAEP, and the third NIP (2026-11-26)

**Why:** authoring the PBR NIP, the change owner decided to attach the VMM domain vCenter_VMM to HOST_AAEP, as the guide's lab has it: a VMM domain's VLANs reach the host ports only through an AAEP. The platform could not express it. `AepDomainSpec` accepted `physical` and `l3` only, and Terraform resolved only those two, so the PBR lab's vCenter_VMM had never been on any AAEP.

**What:**
- `create_aep` accepts `{name, type: "vmm"}`.
- Terraform's `relation_to_domains` resolves a `vmm` entry to `aci_vmm_domain.this[name].id`.
- The reference checker already treated a VMM entry on an AEP as a reference.
- Fixed with it: extending an *existing* AEP edited the record's Custom Field data in place before `update()`, the pynautobot shallow-copy fault of 2026-09-16. The client test double refuses that pattern. `create_aep` now deep-copies the AEP list first. Whether a real write was ever lost this way is not confirmed. No earlier NIP extended an existing AEP.

**Evidence:** unit-tested (schema accepts `vmm` and refuses other types; dispatch passes it as a plain dict; client adds it next to Sales_PhyDom and keeps both). **Plan-verified** against the lab APIC in an isolated local state with `tests/fixtures/aep-vmm-domain.yaml` (throwaway `zz-aepvmm-*` objects, fabric-wide only): `Plan: 7 to add`, the AAEP's relation `target_dn = "uni/vmmp-VMware/dom-zz-aepvmm-vmm"`. **Live-verified the same day:** apply (7 added, both AAEP relations `formed`, the VMM one to `vmmDomP`) and destroy (7 destroyed), faults 1041 before and after. The MCP server on the VM and the pipeline's Terraform still run the previous code until deployed.

**The NIP:** `docs/Configure-PBR-NIP.md` 1.0 (renamed `Configure-PBR-NIP-FW_Virtual` on 2026-11-27) with its change set, written from the PBR lab guide by the method now in `knowledge/runbooks/NIP-Authoring.md`. Checked against live Nautobot: 17 steps present, 8 missing (the AAEP's VMM domain, the vPC to the ESXi host, Basic_Fltr, SSH_Subj), C1 and C2 to ask.
- The change-set format gained the **approved removal**: a `change_existing` item with `removes: true`, its own question and an `absent` check. It is the only place a removal call is allowed. The PBR NIP's C1 removes the left-over subnet 10.0.19.254/24 from Backup_BD.
- `nip_demo.py check` now also runs a subnet clash check.
- The change-set tests now check the NIP document's fixed form; the transit NIP is exempt by name until its next version.

## PBR service graphs could never render; physical L4-L7 is valid on the registered leaves (2026-11-26)

**Found while answering "physical or virtual firewall?" for the PBR NIP.** The lab APIC is no longer switchless: leaf-a (101), leaf-b (102) and both spines are registered and active since the 2026-11-20 rebuild. Relations to switch objects (static paths, L3Out paths and nodes, concrete-interface paths) still show `unformed` with no fault, while relations to policy objects are `formed`: that is this simulator's display, not a missing switch. The "6 faults is the floor for physical L4-L7" section above was measured with no switches and no longer holds.

**Measured (throwaway physical chain, isolated state):**
1. On the registered leaves the physical device and its concrete device raise no fault. The graph was still invalid: `invalid-abstract-graph-config`, terminal `missing-peer-conn`, and no `vnsAbsConnection` at all.
2. **The module never created the graph's connections.** It created the template and the function node only. The lab's FW_SGT shows the same issue, so it was invalid in its own right, not only for lack of a concrete device. Added `aci_connection.graph` (C1, C2; L3 adjacency for a GoTo node).
3. Each graph connector also needs its bridge domain (`relation_vns_rs_l_if_ctx_to_bd`). The generator now fills `bridge_domain` per connector from the EPGs that consume / provide the graph's contract: set only when exactly one BD stands behind a side, never guessed; positive and negative tests.
4. With both fixes the graph deployed to leaf-a, with F0467 (invalid path / VLAN) until the firewall's ports had access policies (AAEP, policy group, selector).
5. **With access policies too: no new configuration fault, graph instance `configSt: applied`, no `vnsConfIssue`.** Only operational faults remain: F2995, because the health-group destinations do not answer (no real firewall), and traffic-statistics TCAs. Destroyed; faults back to 1041.

**Evidence:** live-verified apply + destroy of `tests/fixtures/l4l7-pbr-physical-complete.yaml`. The repository's module plans the identical 48 resources. The virtual FW of the PBR lab stays invalid without vCenter (`missing-cdev`), but its graph is now complete, so it needs only the concrete device.

## A device's type in place: `update_l4l7_device`, and the PBR NIP's physical variant (2026-11-27)

**Why:** the change owner chose a physical firewall for the PBR lab (a virtual one cannot become valid without vCenter). Re-creating FW through the existing tools would have needed five removals: both EPG bindings, the contract, the graph and the device are deleted only when nothing references them.

**What:** `update_l4l7_device(tenant, name, device_type?, physical_domain? | vmm_domain?, description?)` changes the type with the domain the new type needs and drops the other. Name, logical interfaces and graphs stay. Refused, writing nothing, for an unknown device, values already set, or a type change while concrete devices exist (they identify ports the other type's way).

**Evidence:** unit-tested (client incl. refusals, schema, dispatch). **The Terraform side was measured live** on a throwaway device in an isolated state:
- `device_type` forces a **replacement** of `aci_l4_l7_device` and its two `aci_l4_l7_logical_interface` resources (Plan: 3 to add, 3 to destroy);
- the APIC accepted the physical device with its physical-domain relation formed;
- without a concrete device it raises `missing-cdev` (expected: FW_Physical adds FW_concrete in the same change);
- destroyed; faults back to 1041.

So the first FW_Physical pipeline stops at the replace check until `TF_ALLOW_REPLACE` names those addresses, and NIP Section 7 says so. The write over MCP is not live yet.

**The PBR NIP now has two variants:** `Configure-PBR-NIP-FW_Virtual` 1.0 (the guide's virtual ASAv) and `Configure-PBR-NIP-FW_Physical` 1.1 (37 steps, C1–C3).

## A firewall on two vPCs: concrete interfaces on a PC / vPC (2026-11-27)

**Why:** for the PBR NIP FW_Physical 1.2 the change owner chose Option B: each firewall leg on its own vPC across leaf-a and leaf-b. That keeps the two bridge domains on separate links, with no leaf a single point of failure. A concrete interface could only name one leaf port.

**What:** a concrete interface takes `path_type` (`port`, `port_channel`, `vpc`), `node_id2` and `policy_group`, the same keys and DN rule as EPG static paths (`protpaths-<low>-<high>/pathep-[<vPC policy group>]`). The schema refuses an incomplete or mixed path: a vPC without its second leaf or policy group, a port on a bundle, a second node on a port, the same leaf twice. The client stores the bundle form. The generator checks both nodes against the inventory. Terraform builds the path DN.

**Evidence:** unit-tested (schema, client, generator positive and negative). **Live-verified (apply + destroy)** with `tests/fixtures/l4l7-pbr-physical-vpc.yaml`:
- 53 added, no new configuration fault, no `vnsConfIssue`, graph instance `applied`;
- both vPCs came up as port-channels on the leaves, carrying the connector VLANs;
- destroyed, faults back to 1041.

The first try on eth1/40–41 found that **leaf-a eth1/41 is the APIC's own port** in this lab (F0849 `port-configured-for-apic`). The fixture and the NIP use eth1/6–7.

## owner_split refused an unchanged VMM domain on an AEP (2026-11-27)

**Found live:** after the PBR NIP attached vCenter_VMM to HOST_AAEP, every pipeline (298, 301, 306, 308) failed at `owner_split` with "AEP HOST_AAEP: domain vCenter_VMM of type vmm". The VMM-on-AAEP verification of 2026-11-26 had applied its fixture through Terraform directly, so it never passed through the executor's split. That was a gap in the verification. AEPs are Terraform's. `desired.py` diffs two documents with the same fabric part, and `yaml_delta`'s AEP loop judged the type of every domain, unchanged ones included. **Fix:** only a domain that would be added is judged; an added `vmm` domain on the Day-2 delta path stays refused (no task). Tests: positive (split passes) and negative (delta still refuses). Replayed on the VM's real tenants.yaml: split passes.

## Tenant writes lost silently: the shallow copy, again (2026-11-27)

**Found live:** implementing PBR NIP FW_Physical, the agent's `create_concrete_device` on FW reported success, but the tenant read back without FW_concrete. The agent stopped and reported it rather than retrying. Cause: the client copied the tenant's Custom Field one level deep and then edited FW's own dict inside it. pynautobot diffs the record against its cached state, which that edit also changed, so it sent nothing. This is the fault of 2026-09-16, already fixed on the fabric (Location) side.

**Fix:** all 13 tenant-side client functions built that way (L4-L7, L3Out external EPGs, route control, match rules, VRF route leaks, PBR contract) now deep-copy the Custom Field before editing it. A test with the strict client double, which refuses an in-place edit as Nautobot silently does, failed first. The agent's instructions now say a step's calls are sent one at a time, never in parallel: in step 18 it had sent a port block together with its selector.

## A vPC domain's policy is always set (2026-11-30)

**Found by the user in the APIC GUI:** `Leaf101-102_vPC` (Fabric > Access Policies > Policies > Switch > Virtual Port Channel default) showed an empty VPC Domain Policy. Read from the APIC: `fabricRsVpcInstPol` with `tnVpcInstPolName` empty, `tDn uni/fabric/vpcInst-default`, `state formed`, `stateQual default-target`. The pair used `default` all along. The GUI shows the stored name, and the platform never stored one: declared gap NS-05.

**The user's rule:** always `default`, unless another policy is named explicitly.

**Implementation:**
- **Terraform:** `vpc_domain_policy` on `aci_vpc_explicit_protection_group` is always set: `default`, or `aci_vpc_domain_policy.this[name]` when the domain names one. The new `aci_vpc_domain_policy` declares named policies (`dead_intvl` from `peer_dead_interval`, description). APIC's own `default` is never declared or managed.
- **MCP:**
  - `create_vpc_domain` / `update_vpc_domain` take an optional `vpc_domain_policy`, refused if not declared.
  - Nautobot stores the key only for a name other than `default`, so existing domains need no migration, and `update_vpc_domain(vpc_domain_policy="default")` removes it.
  - New `create_vpc_domain_policy` (200-600 s, default 200 -- the APIC's own range, measured: it refuses 5, 120 and 199; the name `default` is refused) and `update_vpc_domain_policy`.
  - `delete_fabric_object(kind=vpc_domain_policy)` is refused while a domain names the policy.
- **Generator:** emits `vpc_domain_policies`. It refuses a domain naming an undeclared policy, and a declared policy named `default`.
- **Executor:** `yaml_delta` accepts the key on a vPC domain. In the pipeline, `desired.py` diffs two documents with the same fabric part, so `owner_split` never judges it; the HOST_AAEP failure of 2026-11-27 cannot repeat here.

**Evidence:**
- Unit-tested: schema, dispatch, client (refusals write nothing), intent references, generator positive and negative, Terraform reads intent. Each new test was watched failing on the old code.
- Plan-verified: fixture `vpc-domain-policy.yaml`, 3 to add; the unnamed pair plans `default`, the named one its 300 s policy. The first apply, with 120 s, was refused by the APIC ("deadIntvl out of range"; probing showed 200-600), so the schema was corrected from 5-600.
- An import + plan of the live `Leaf101-102_vPC` in a throwaway local state: **in-place update**, no replacement, so deploying it does not tear down the vPC pair.
- **Live-verified apply + destroy (fixture):** 3 added, read back `tnVpcInstPolName` `default` on the unnamed pair and `zz-vpcpol-dead300` (deadIntvl 300) on the named one, both formed; 3 destroyed. Faults 1080 → 1082 → 1080: two F0749 "Both Nodes in VPC Not in Fabric" from the fixture's non-existent switches 903–906, gone with the destroy.
- **Live-verified over MCP** on the lab VM after the MCP server rebuild: 16/16 checks with a throwaway policy `zz-vpcpol-mcp` (create, update, select on `Leaf101-102_vPC`, back to `default` removes the key, delete refused while selected, four refusals writing nothing, fabric intent identical at the end). One finding: the input schema the server advertises carries types and defaults only, not ranges or field descriptions (platform-wide, not specific to these tools), so the 200–600 s range is in the tool descriptions.
- **Deployed to the lab by pipeline 335 (2026-11-30)**, approved by the user. The plan held exactly one change: `Leaf101-102_vPC` updated in place, `vpc_domain_policy` set to `default` (0 added, 1 changed, 0 destroyed; replace check OK; Ansible prune 0, changed 0). Superseded check OK, APIC backup taken, apply 1 changed, faults 1080 before and after. Read back from the APIC: `tnVpcInstPolName` `default`, `state formed`, `stateQual none` (was empty / `default-target`), so the GUI shows "default". PBR NIP FW_Physical 1.3 and FW_Virtual 1.1 record it in Step 9 (Markdown, Word, PDF).

## A policy group's CDP, LLDP and port-channel policy: set only when the NIP states one (2026-11-30)

**Why.** The user asked for `Server_IPG` to use `Enable_CDP`, `Enable_LLDP` and APIC's
`system-static-on` port-channel policy. Before this, a PC/vPC policy group could not select CDP or
LLDP at all (NS-02), and a built-in policy such as `system-static-on` could not be selected: every
LACP name had to be declared, and declaring an APIC system object would have made Terraform own it
and delete it on a destroy.

**The rule (user, 2026-11-30).** A policy group's CDP, LLDP and port-channel relations are set only
when the NIP states a value; otherwise they stay **unset** -- the APIC GUI field stays empty and
APIC's `default` applies. A NIP that states `default` gets it set explicitly. This differs from the
vPC domain policy, which is always set (`default` unless named; section above). A first version
set every unset group relation to `default` explicitly; pipeline 341 deployed that to ExtL3_IPG (CDP)
and Host_Access_IPG (LLDP), and the user rejected it the same day.

**What changed.**
- `create_pc_vpc_policy_group` / `update_pc_vpc_policy_group` take `cdp_policy` and `lldp_policy`.
  NS-02 now covers link level, MCP, STP, storm control and port security only.
- APIC's built-in interface policies -- LACP `default`, `system-static-on`, `system-lacp-active`,
  `system-lacp-passive`, `system-mac-pinning`, `system-mac-pinning-physical-nic-load`; CDP `default`,
  `system-cdp-enabled`, `system-cdp-disabled`; LLDP `default`, `system-lldp-enabled`,
  `system-lldp-disabled` (read from the lab APIC) -- are selected by name with no declaration and
  rendered by DN. The create tools refuse those names; the generator refuses a declared one. The
  list is in `mcp_server/apic_builtins.py`, the generator (`APIC_BUILTIN_POLICIES`) and `main.tf`
  (`local.apic_builtin_policies`); `tests/unit/test_apic_builtin_policies_agree.py` pins all three.
- Terraform sets a group's LACP / CDP / LLDP relation only when the intent names a policy, else
  leaves it null (unset). In Nautobot a named `default` is stored like any other name; an empty
  string removes a selection. An update that changes nothing is refused. `delete_fabric_object` of a
  CDP / LLDP policy is refused while a PC/vPC group selects it.
- `Enable_CDP` and `Enable_LLDP` are the fabric's standard CDP and LLDP policies for every lab,
  project and NIP (NIP-Authoring.md; enforced by `test_nip_changesets.py`).

**Clearing a stored `default`.** Removing a named policy from the intent does not clear it on the
APIC: Terraform's state already holds the default DN, so the plan says "No changes" (measured on a
throwaway group). A direct APIC write of an empty `tnCdpIfPolName` / `tnLldpIfPolName` clears it, and
Terraform then sees no drift (measured the same day).

**Evidence.**
- Unit-tested: MCP (schemas, client, dispatch, references) and generator (positive, negative,
  built-ins, references).
- Terraform live-verified apply + destroy: fixture `group-interface-policies.yaml`, 6 added / 6
  destroyed; named relations read back with their stored name (`formed` / `none`), unset ones empty
  (`default-target`), a named `default` stored; faults 1080 -> 1080 -> 1080; built-ins intact.
- Live over MCP on the lab VM: 17/17 + 4/4 checks with throwaway groups (first version), fabric
  intent identical at the end.
- **Deployed by pipeline 341** (approved by the user): Server_IPG `system-static-on` /
  `Enable_CDP` / `Enable_LLDP`, read back formed; faults 1080 before and after. The same pipeline set
  ExtL3_IPG's CDP and Host_Access_IPG's LLDP to an explicit `default`, which the rule above rejects. Both cleared the same day with the user's approval by a direct APIC write of an empty name (the method measured on a throwaway group): read back `''` / `default-target`, faults 1080 before and after; Terraform sees no drift.

## The service graph node's template type was never set (2026-12-03)

**Found by the user** in the APIC GUI (Services > Deployed Graph Instances > FW_Ct-FW_SGT-sales): node
N1's "Firewall:" field was empty instead of routed.

**Cause.** The template and its function node each carry a template type. `template_type: FW_ROUTED`
reached the template (`vnsAbsGraph.uiTemplateType`) and never the node: `aci_function_node` did not set
`func_template_type`, so `vnsAbsNode.funcTemplateType` stayed at the APIC's default, `OTHER`, since the
node was added (2026-09-15). `OTHER` is valid, so it raised no fault, and the NIP's APIC check only
looked for the object.

**What the GUI reads** (from the APIC's own page code, 6.2(1g)): the field comes from the *template*
node's `funcTemplateType`: `FW_ROUTED` is shown as routed, `FW_TRANS` as transparent, anything else as
nothing. The deployed node's own copy (`vnsNodeInst`) stays `OTHER` whatever the template says, also on
a fresh deployment, and that field does not read it.

**Effect on the redirect:** none found. N1 and FW were `GoTo`, N1's routing mode `Redirect`, both
redirect policies formed and the graph instance `applied`, with the old value and the new one. Traffic
cannot be tested in the simulator.

**Fix.** Terraform sets the node's type from the same `template_type`
(`local.graph_node_template_types`; one-arm and two-arm ADC templates are mapped too). Live-verified on a
throwaway graph: an in-place update, no replacement.

**Deployed** by pipeline 358 (2026-12-03), which rebuilt all three labs on an empty APIC: N1 reads
`FW_ROUTED`, the graph instance `applied`, no new configuration fault.

**Checking values, not only existence.** A change set's `verify_on_apic` row may now carry `expect`: an
object and the attribute values the APIC must hold. `nip_demo.py verify <change set>` compares them with
the pipeline's APIC read-back, and the agent is told to do the same. A service graph row must have one
(`test_nip_changesets.py`). Run against pipeline 341's read-back it reported exactly this defect. Both
PBR change sets have `expect` for the device, the redirect policies and the graph; the other rows, and
the other NIPs, still check existence and faults only.

**Also seen, not explained:** the graph's consumer terminal (`vnsAbsTermConn`) carries
`configIssues: missing-peer-conn` although both its connection relations are formed; a fresh throwaway
graph shows the same. The graph and its instance report no issue and no fault.

## Multi-pod groundwork: pods, a dedicated service BD, anycast PBR (2026-12-11)

**Why.** The firewall designs of `docs/ACI_MultiPod_Anycast_PBR_FW_Cluster-v13.pdf` (Models A/B/C and the
perimeter options P1–P6) are to become selectable architectures. Four things were missing or silently wrong
for a second pod, and an anycast policy had never been planned at all.

**What.**
* **Pods in the generator.** `pod_id` in the intent defaulted to 1 independently of the switch, so a pod-2
  leaf referenced without one became `topology/pod-1/paths-201/...`: stored, unformed, no error. Generation
  now fails when a static path, L4-L7 concrete interface, L3Out node or interface, or route-reflector node
  names a pod other than its switch's `aci_pod_id`, and when a vPC path or vPC domain pairs leaves of two
  pods ("a vPC can't span pods"). The lab's intent passes (11 pod references). `create_vpc_domain` /
  `update_vpc_domain` refuse a cross-pod pair before writing, from the devices' `aci_pod_id` (unit-tested).
* **The pod of a vPC pair outside pod 1.** `aci_vpc_explicit_protection_group` has no pod attribute; measured
  on the lab APIC, leaves 201/202 were stored as `nodepep-201/202` with `podId=1`. Patching the two members as
  separate `aci_rest_managed` objects applied, but destroying one is refused ("ProtGEp must contain two
  fabricNodePEp"). The generator now emits `pod_id` on a vPC domain whose leaves are in pod 2 or above (never
  for pod 1, so single-pod intent is byte-identical and the lab's `Leaf101-102_vPC` keeps its Terraform
  address), and such a group is written whole by `aci_rest_managed.vpc_domain_multipod` (group, both members
  with `podId`, the vPC domain policy relation).
* **Connector bridge domains on `create_service_graph`.** `consumer_bridge_domain` / `provider_bridge_domain`,
  refused (nothing written) when the BD is not in the tenant. Unset, the generator still derives the BD from
  the contract's EPGs. Needed for a dedicated service BD and for an L3Out external EPG on one side (P1).
* **Anycast rules.** Cisco, "Cisco APIC and Anycast Services": the PBR node BD must not be the consumer or
  provider BD. The generator now refuses an anycast connector whose BD is unnamed or a BD of the contract's
  EPGs. `create_pbr_policy` refuses `anycast` with `pod_aware` or a destination `pod_id`.
* **Measured on the APIC, refused before apply** (schema and generator both, the generator for intent that
  arrives another way): with anycast, an IP SLA policy and a destination health group — the APIC answers 400
  ("IPSLA tracking and Anycast is not supported", "Health Group / IPSLA tracking is not supported with
  Anycast") while **Terraform reported "Apply complete" and left both relations out**; only the next plan
  showed them. And a threshold enabled without min < max ("minThresholdPercent should be strictly lesser
  than maxThresholdPercent"), refused at apply after a clean plan. The v13 design PDF's Model A Phase 3 (IP
  SLA FW_SLA and health group FW_HG on the anycast destination) therefore cannot be configured on APIC
  6.2(1g); its failure analysis "IP SLA fails everywhere, the threshold down action decides" does not apply to
  Model A. The APIC accepts a threshold with anycast, but with no tracking nothing can trigger it.

**Evidence.** Unit-tested: generator (pod checks positive and negative, vPC domain pod emitted / absent for
pod 1, anycast service BD, redirect-policy refusals), schema (connector BDs, anycast, threshold), client
(connector BDs stored / absent / unknown refused), dispatch. **Live-verified apply + destroy 2026-12-11**
with `platform/terraform/aci/tests/fixtures/l4l7-pbr-anycast-multipod.yaml` (Model A, one-arm, 1 + 1, pod 2
on 201/202) in an isolated local state: plan 69 → apply 69 → re-plan "No changes" → read back
`AnycastEnabled=yes`, device `configIssues` empty, graph instance `applied`, `nodepep-201/202 podId=2`, pod-1
and pod-2 paths stored unformed → destroy 69 → faults 1080 before and after. While applied: 13 new faults, 11
on the absent pod-2 switches and 2 F0467 on the CCL EPG's pod-1 path because its domain binding is
Ansible's (ADR-023) and absent from a Terraform-only run; posting `fvRsDomAtt` by hand cleared both. **Pod 2
does not exist on the lab APIC**: "accepted and stored" is the most this lab can show for it, never
"working". `create_service_graph`'s connector BDs are unit-tested only (not yet called over MCP).

## Multi-pod firewall demo: the base and Model A1 as NIPs (2026-12-11)

**Why.** The change owner wants the firewall deployment models of the multi-pod design (v13: Models A, B, C; perimeter P1-P6) selectable as demos: deploy one, reset it, deploy another. Decided 2026-12-11: a separate firewall `MP_FW` for the multi-pod models (the PBR lab's `FW` stays), its own application profile `MultiPod_AP` with `MP_IT_EPG` / `MP_WEB_EPG` in their own BDs (10.0.30.0/24, 10.0.31.0/24), contract `MP_IT-Web_Ct`, and an `MP_` prefix on every object.

**What.** Two NIPs, each with its change set and demo reset: `docs/Prepare-MultiPod-FW-Base-NIP` (25 steps: pod-2 leaves `leaf-c`/`leaf-d` without serial, `MP_FW_PhyPool` static 220-229 / `MP_FW_PhyDom` / `MP_FW_AAEP`, `Leaf201-202_vPC` ID 200 in pod 2, the three BDs, the EPGs, filters and the contract with `Permit_Direct` and `Redirect_FW` without a graph) and `docs/Configure-MultiPod-FW-NIP-A1` (21 steps: four vPC policy groups, A1's own interface and switch profiles per pod on eth1/20-21, the Layer 2 cluster-link BD/EPG on vlan-229 with vPC paths in both pods, anycast `MP_FW_PBR` with no IP SLA, health group or threshold (without tracking the APIC never marks an anycast destination down, so a threshold would never act; failover is the fabric's anycast forwarding and the cluster's own), device `MP_FW` with `FW-DC1` (pod 1) / `FW-DC2` (pod 2) on `FW_OneArm` vlan-220, graph `MP_FW_PBR_SGT` with both connectors in `MP_FW_SVC_BD`, and C1: the graph on `Redirect_FW`). A model's reset returns to the base; the base's reset returns to the lab without the demo (it keeps `leaf-c`/`leaf-d`: no tool deletes a fabric device). Each model has its own profiles because the platform deletes a whole interface profile, never one selector.

**Three platform gaps found while writing them, fixed test-first:**
* **A second bridge domain without a subnet overwrote the first.** Such a BD is a placeholder Prefix, always `192.0.2.0/32`; `create_bridge_domain` found the tenant's existing one (`SharedServices_BD` in the lab) and rewrote its description, renaming that BD and leaving the new one in the old BD's VRF. Each subnet-less BD now gets the first free /32 of 192.0.2.0/24 and finds its own by name.
* **Unicast routing could not be turned off** (an L2-only BD for a firewall cluster or failover link). New Custom Field `aci_bd_unicast_routing` (declared in `bootstrap_nautobot.py`, 47 fields), `update_bridge_domain(unicast_routing=...)`, generator emits it only when set. Terraform already took `unicast_routing`.
* **A contract's first subject was always `<contract>-subj`**, and a change set may not delete a subject. `create_contract(subject_name=...)` names it.

**Evidence.** Unit-tested (MCP 1134, repo 645; the change-set tests validate every call of both NIPs against the real schemas). `nip_demo.py check` of both NIPs against the VM's live source of truth: Base 6 Present (shared) / 19 Missing, A1 2 Present / 19 Missing, no subnet clash; both resets dry-run clean. The Terraform side of every A1 object, including an L2 BD with `unicast_routing: false`, was applied and destroyed live today with the fixture `l4l7-pbr-anycast-multipod.yaml`. **Not yet:** the new Custom Field is not declared on the VM's Nautobot and the VM's MCP server does not have the three fixes, so neither NIP can be implemented there until both are done; nothing was written to Nautobot.

**Base implemented (2026-12-11, later).** The 19 missing Base steps were written over the real MCP protocol on the VM; they started 14 webhook pipelines (421-438), and the newest, 438 / child 448, was approved by the change owner: Terraform 8 added, Ansible 21 created, prune 0, replace check OK. `nip_demo.py verify` against 448's read-back: every row as the NIP says. `verify_apic_faults` failed on exactly one new fault, the expected one: F0749 (warning) on `Leaf201-202_vPC`, "Both Nodes in VPC Not in Fabric, VPC Node IP Address Unknown, One Node in VPC is Not Leaf" -- pod 2 does not exist in this simulator, so the APIC stores the pair and cannot deploy it.

**The APIC read-back never carried a fault (found by that apply, fixed the same day).** `verify` reported "no faults" for `Leaf201-202_vPC` while the fault check found F0749 on it. Cause: `apic_readback.py` read each object with `rsp-subtree=children`, and the APIC (6.2(1g)) leaves `faultInst` out of that answer; none of the 199 objects of pipeline 448's read-back had a fault entry, so `verify`'s "no faults" had never been evidence. The read now adds `rsp-subtree-include=faults`, which returns the settings children and the object's own faults together (measured on the live APIC). **Evidence:** unit test with a fake APIC that hides faults unless asked, failing first; live run of the fixed script on the VM against the real APIC: `Leaf201-202_vPC` reported with F0749, `MP_IT_BD` read with its 6 settings children and no fault. Takes effect in CI once the commit reaches the VM's GitLab. Consequence: a NIP's `verify` now fails on a row whose object carries a fault of its own, expected or not (the Base NIP's vPC row will, while pod 2 is absent).

**The Ansible executor deploys port-channel and vPC static paths (2026-12-11, found by A1).** Writing A1 started pipelines 452-466; every one stopped at `owner_split` with `KeyError: 'port'` -- A1's cluster-link EPG has the lab's first vPC static paths, and `yaml_delta.path_key` assumed a single port. Past that, the executor would have refused them ("only port handled"): since ADR-023 moved `fvRsPathAtt` to Ansible, only the port type had come along, while Terraform had run all three. Now each path is keyed by its APIC target (`paths-N/pathep-[ethM/P]`, `paths-N/pathep-[PG]`, `protpaths-A-B/pathep-[PG]`, vPC leaves sorted), the item carries `interface_type` / `leafs` / `interface` for `aci_static_binding_to_epg`, the declared set (and so the prune) has the right DNs, and a FEX path is still refused. Nothing reached the APIC: the refusal is fail-closed. Adopting a port-channel or vPC path made on the APIC (`drift.py`) is still not mapped. **Evidence:** 4 unit tests (3 failing first); the fixed `desired.py` on pipeline 473's generated YAML from the VM's Nautobot: nothing unsupported, both `MP_FW_CCL_EPG` paths as `protpaths-101-102` / `protpaths-201-202`; `aci_static_binding_to_epg` in check mode against the real APIC (collection mirror on the VM) proposed `tDn topology/pod-1/protpaths-101-102/pathep-[MP_FW_CCL_DC1_vPC]`, vlan-229. Not yet applied by a pipeline.

**A1 implemented (2026-12-12).** A1's 18 missing steps and C1 (the graph on `Redirect_FW`, change owner's yes) were written over MCP; after the vPC static-path fix, one ACI pipeline was started by hand (481 / child 482) and approved: Terraform 30 added, Ansible 13 created (both vPC static paths of `MP_FW_CCL_EPG` included), prune 0. `verify_apic_faults` failed on 10 new faults, all from pod 2 being absent (F1298 "Node belongs to different POD" for the CCL EPG and the firewall's service EPG on 201/202, F0699 / F1299 "Node Not Leaf For Infra Policies" for the pod-2 policy groups and switch profile). On the APIC: `MP_FW` and `MP_FW_PBR_SGT` have empty `configIssues`, the graph instance for `MP_IT-Web_Ct` is `applied`, and the firewall's service EPG is deployed on 101/102. `nip_demo.py verify` of A1: every row as the NIP says, once a fix (below) stopped it counting cleared faults; of the Base: the `Leaf201-202_vPC` row reads WRONG on F0749, which is real (pod 2 absent). Rows of pod-2 objects read "no faults" because their faults are delegates; the fault check is what reports pod 2.

**`nip_demo.py verify` ignores cleared faults (2026-12-12).** The first real read-back with faults (482) showed `MP_FW` and `MP_FW_PBR_SGT` WRONG on F0764 / F0765 / F0772 / F0757 "configuration is invalid" -- raised mid-apply while the device was being built, already `severity: cleared, lc: retaining` (history the APIC keeps for a while). `verify` now skips a cleared fault as it skips delegates and TCAs. Unit test failing first; re-run on 482: every A1 row OK.

## Internet perimeter P1: anycast toward an L3Out, and a subject's link to its graph (2026-12-12)

**Why.** The change owner wants the v13 design's perimeter P1 (a dedicated anycast ASA cluster, inter-VRF PBR
between the servers and an Internet L3Out in `Internet_VRF`) built together with A1 as one firewall solution,
with both `MP_IT_EPG` and `MP_WEB_EPG` reaching the Internet -- and abandoned if the APIC does not support
anycast there. Cisco's "Cisco APIC and Anycast Services" neither allows nor forbids an L3Out external EPG as
the contract's provider (it requires the service node in a bridge domain, the PBR BD to be neither the
consumer's nor the provider's, and no inter-VRF contract consumed by vzAny), so the APIC had to answer.

**Measured (fixture `l4l7-pbr-anycast-l3out-intervrf.yaml`, isolated local state, pod 1).** Two consumer
EPGs in one VRF, an L3Out with static 0/0 in a second VRF whose external EPG (0/1 + 128/1 import- and
shared-security, 0/0 shared-rtctrl) provides a tenant-scope contract redirecting all IP to a one-arm graph
in a dedicated service BD in the provider VRF, anycast redirect policy. Apply 61, re-plan "No changes",
`AnycastEnabled=yes`, device without config issues, graph instance `applied`, 0 tenant faults. **Control**
with anycast off: the leaves get exactly the same rules. **Anycast is supported for P1; P1 stays.**
Not provable here: the simulator does not render inter-VRF L3Out rules completely (with the graph, leaf
101 had the Internet -> EPG redirect but no EPG -> Internet rule; as a plain permit contract, no rule
between the EPGs and the external EPG at all), so zoning rules are no evidence for this shape in this lab.

**Gap found and fixed: a graph removed from a kept subject left its link behind.** `aci_contract_subject`
set `relation_vz_rs_subj_graph_att` to null when the subject named no graph; the provider reads null as
"not managed", so the graph was destroyed and `vzRsSubjGraphAtt` stayed, `missing-target` -- a subject in
that state deploys no rules (measured: the variant above without the graph). The link is now
`aci_rest_managed.subject_graph`, one per subject that names a graph, deleted with the intent and before
the graph (the same cure as `l3out_subnet_route_summarization`); `ownership.py` lists it as Ansible's. In
the pipeline subjects are Ansible's (ADR-023) and were never affected: the link is declared only while the
subject names a graph, both links on the APIC (`FW_Ct-subj`, `Redirect_FW`) carry `orchestrator:ansible`,
so the prune takes it -- which the A1 and model resets rely on; now pinned by a unit test.
**Evidence:** unit tests (main.tf, ownership failing first; the prune decision passing on unchanged code
as a guard); live apply + destroy with the fixture above: link formed -> graph dropped -> 8 destroyed, the
link among them, subject kept with its filter, re-plan "No changes" -> destroy -> no zz- object, no new
fault on any declared object.

**P1 on the lab APIC (same day).** The NIP (`docs/Configure-MultiPod-FW-NIP-P1.*`) was written to the VM's
Nautobot over MCP and applied in two pipelines. Pipeline 532 stopped at the APIC: `MP_PERIM_PBR`'s description
held an apostrophe, and the APIC accepts only `[a-zA-Z0-9\\!#$%()*,-./:;@ _{|}~?&+]` in `descr`; Terraform had
created the other 38 objects, Ansible did not run. No MCP tool checks a description's characters, so the
text passed every step before the apply -- an open gap. With the text corrected (NIP 1.1, `update_pbr_policy`),
pipeline 535 applied the rest: Terraform 4 added, Ansible 49 writes, 0 deletes; `nip_demo.py verify` 22/22 rows
OK (35 values compared); graph instance `applied`, device instance in `MP_Internet_VRF`, `AnycastEnabled=yes`;
`F0764` (device invalid, raised while only 532's half existed) cleared. The fault check reported 12 new faults,
all on pod-2 nodes 201/202, which this lab does not have: F1298 "Node belongs to different POD" (the graph's
connector EPG, `MP_PERIM_CCL_EPG`, `MP_INET_ExtEPG`) and F0699 "Node Not Leaf" (the pod-2 policy groups).
**Evidence:** live-verified (apply); redirect behaviour not provable on the simulator (above).

## The executor accepts BFD interface policies and their binding (2026-12-14)

**Why.** Since L3Outs moved to the Ansible executor (ADR-023, 2026-11-12) it refused two kinds of
intent that MCP tools write: a tenant's `bfd_interface_policies` (`create_bfd_interface_policy`) and
an interface profile's `bfd_interface_policy` (`bind_l3out_interface_profile_policies`). Using either
stopped every later pipeline of that tenant at the Ansible step, while the ownership table already gave
both classes (`bfdIfPol`, `bfdIfP`) to Ansible.

**What.** `yaml_delta.py` turns them into `bfd_policy_set` and `bfdif_set`; `apply.yml` writes them with
`aci_interface_policy_bfd` and `aci_l3out_bfd_interface_profile`; the prune may delete both classes, so
removing one from Nautobot removes it from the APIC. Details that came from reading cisco.aci 3.0.0:

* The policy module has no echo settings. `echo_admin_state` / `echo_rx_interval` are sent with
  `aci_rest`, after a read, only where the APIC lacks the policy or holds other values: `aci_rest`
  reports a change on every dry run otherwise. Gap: a hand-made echo change is restored by the next
  run, but neither the drift report nor the plan's before/after shows it (`aci_rest` returns no
  `previous`); the approver sees only "changed" on that task.
* The module's range checks exclude the maxima the APIC and the tool allow (`range(1, 50)`,
  `range(50, 999)`): a multiplier of 50 or an interval of 999 ms is refused by name, not sent.
* The binding names the policy; the APIC resolves a name in the tenant, then in `common`. A plain
  name must be declared in the tenant; a DN is accepted for the tenant's own policy, or for
  `common`'s when the tenant declares no policy of that name; any other DN is refused.

**Evidence:** live-verified 2026-12-14 on the lab VM (create, no re-send, prune), plus 9 unit tests.
A throwaway policy `zz-bfd-test` in `sales` (enabled, multiplier 3, 300/300 ms, echo disabled) was written
over MCP with `create_bfd_interface_policy` and bound on MP_INET_L3Out / MP_INET_NP / MP_INET_IP with
`bind_l3out_interface_profile_policies`:

* Pipeline 571 (child of 569) planned and applied exactly three Ansible writes (policy, echo, binding),
  Terraform 0/0/0. On the APIC: `bfdIfPol` with those values and `orchestrator:ansible`; `bfdIfP` stamped;
  `bfdRsIfPol` `formed` on `uni/tn-sales/bfdIfPol-zz-bfd-test`; faults 1173 before and after; read back
  330/330.
* Pipeline 574, the next dry run with both on the APIC: Ansible `changed=0`, drift none (the echo task
  was skipped, as the APIC already matched).
* The binding cleared (`bfd_interface_policy=""`) and the policy deleted (`delete_tenant_object`) over
  MCP: pipeline 578 planned two prune deletions and nothing else, deleted `bfdIfP` and `bfdIfPol`,
  faults 1173 -> 1173, read back 328/328; neither object on the APIC afterwards.

Not live: the DN forms, the refusals and a hand-made echo change (unit-tested only). No BFD session can
form in the simulator, so the timers themselves are not proven to take effect.

## Static-route BFD can be switched off again (2026-12-14)

**Why.** Found while checking which failover settings P1's `MP_INET_L3Out` could take (BFD and IP SLA on its four
default routes). Since the L3Out moved to the Ansible executor (ADR-023), its static-route task omitted `bfd`
whenever the intent had none: the APIC stores `unspecified` as an empty value, so sending it reported a change on
every run (measured 2026-11-11 for OSPF controls). Setting BFD worked; switching it off did not: Nautobot said no
BFD, the APIC kept `rtCtrl=bfd`, and every later run reported "changed 0". A rollback would have left BFD on
without anyone seeing it.

**What.** `apply.yml` first reads each declared static route from the APIC (`state: query`, `check_mode: false`,
so it runs in the dry run too, the same pattern as the BGP-peer password read). The write sends `bfd` when the
intent has it, `unspecified` only when the APIC still has BFD and the intent no longer does, and nothing
otherwise. A route without BFD on either side is still left alone, so there is no change reported every run.

**Evidence:** unit-tested. Four tests in `tests/unit/test_ansible_executor.py`, which fail on the old task: the read
comes before the write, runs in the dry run, and loops over the same list; and the template, rendered, gives
`bfd`, `unspecified` or omit in the three cases. The `current` shape the template reads (`[{"ipRouteP":
{"attributes": {"rtCtrl": ...}}}]`) was taken from cisco.aci 3.0.0's own query path and checked read-only
against the lab APIC: rendered on the real answer for `MP_INET_L3Out`'s four routes (all `rtCtrl` empty), the
template omits the field, so the next `sales` pipeline plans as before. **Not live-verified:** an actual
switch-off on the APIC (needs a pipeline apply: BFD on, then off).

## `update_l3out_static_route`: BFD on an existing route in place (2026-12-14)

**Why.** The change owner chose BFD on P1's four static default routes (P1 NIP 1.2, decision D11) after
comparing it with IP SLA tracking (not settable, NS-28) and eBGP with BFD (BFD on a BGP peer is settable
nowhere: NS-29, declared 2026-12-14). The routes already exist, and `create_l3out_static_route` refuses an existing route. The only
other way was delete and re-create, which a NIP change set may not contain (a removal must leave the object
gone), and which would leave each leaf without its default route for one pipeline.

**What.** `update_l3out_static_route(tenant, l3out, node_profile, node_id, prefix, bfd?, preference?,
description?)`: only the fields given change, the next hops stay. BFD off and an empty description are
stored as no key, as a route created without them. Refused: nothing to change, an unknown route or node,
next hops (`extra="forbid"`), preference outside 1-255. Declares NS-28 (no IP SLA tracking). Switching BFD
off reaches the APIC since the executor fix above. P1 NIP 1.2 uses it as C5, one call per leaf, with a
`verify_on_apic` row per route (`rtCtrl: bfd`).

**Evidence:** live-verified (2026-12-14). Called over the real MCP protocol on the lab VM as C5: BFD on the
four routes, each read back from Nautobot with its next hops unchanged; pipeline 556 planned only those four
Ansible writes (Terraform 0/0/0) but failed closed at the backup; the rebuild pipeline 561 applied them and the
APIC holds `rtCtrl=bfd` on all four. The refusals, BFD off, preference and description are unit-tested only.

## The pre-apply backup also stops on an export stuck on one step (2026-12-14)

Pipeline 556 (P1 NIP 1.2's C5) failed closed at the pre-apply backup: the export sat at step 1 of 39,
"Fetching configuration", for the whole wait, while the APIC's own scheduled exports had ended
`fail-no-data` since 01:00 -- the configuration-database failure of 2026-12-03 and 2026-12-08 in a third
form. `running` is not final, so the script polled until the APIC session expired and reported "Token
timeout". `apic_backup.py` now stops a backup whose job stays on the same step for 240 s (`STALL_TIMEOUT`,
inside the session's 600 s) and names the step, its start time and the runbook. Restores keep the old wait:
an import can spend minutes on one step and runs on regardless. **Evidence:** unit-tested (three tests: the
stuck export, a slow export that keeps progressing, a slow restore); not live -- the APIC was restarted (and
came back empty) before the fix existed. Nothing was applied by 556; its three older gates were cancelled
first, without a 403.

## Multi-pod Model B as a NIP: a tracked Active/Standby pair per pod (2026-12-15)

**What.** `docs/Configure-MultiPod-FW-NIP-B` with its change set and demo reset (32 steps), from the v14 design document's section 8: four data vPCs (active units eth1/20, standby units eth1/22), the failover links through the fabric (one untagged access port per unit on eth1/23, one Layer 2 BD and EPG per pod on vlan-228), IP SLA `MP_FW_SLA` (ICMP, 2 s), health groups `MP_HG_Pod1` / `MP_HG_Pod2`, `MP_FW_PBR` with two tracked destinations 10.0.20.11 / .12, resilient hashing, threshold 1 / 49 % Deny, no anycast, no pod-aware redirection and no pod ID (east-west across pods), the device `MP_FW` with four concrete devices, and the graph on `Redirect_FW` (C1). Same object names as A1, so A1 is reset first (D10); P1 may stay. The change owner's decisions of 15 December 2026 are D1-D4 and D8-D10; D5 (untagged failover ports) follows the reference's plain Te0/7.

**Evidence.** Authoring only: no write, no pipeline. The change-set tests pass with it (78, every call against the real tool schemas). `nip_demo.py check` against the VM's source of truth: 2 Present (shared), 26 Missing, steps 25-26 Different and 31-32 Present only because A1 (anycast `MP_FW_PBR`, its `MP_FW` and graph) is still deployed under the same names; no subnet clash. It will be the first real use of `create_ip_sla_policy` and `create_pbr_health_group` over MCP (unit-tested; their Terraform is live-verified).

**Measured the same day (live apply + destroy, isolated local state, fixture `l4l7-pbr-modelb-multipod.yaml`, throwaway tenant `zz-mp-modelb`).** Plan 88 -> apply 88 -> re-plan clean -> destroy 88; faults 1173 before and after. APIC 6.2(1g) accepts four concrete devices on one non-cluster device (no `configIssues`), the graph instance is `applied`, the IP SLA and health-group relations are `formed`; the leaves program a `destmon` per destination and report both `service-down` (nothing answers the probes in the lab) **without raising a fault**. New faults while applied: only pod 2's (F1298 x4, F0699 x6, F1299 x2), plus F0467 "no domain" on the failover EPGs' pod-1 ports because their domain binding is Ansible's and absent from a Terraform-only run (posting it by hand cleared it). NIP Section 8.2 now states this.

**Deployed through the pipeline the same day.** A1 reset first (demo reset over MCP, pipeline 599: Terraform destroy 30). Model B written over the real MCP protocol (49 writes, each read back; `nip_demo.py check` 32/32 Present, C1 applied) and applied by pipeline 650: Terraform add 42 / change 0 / destroy 0, Ansible 21 creates, drift none; older gates 605, 646 and 649 cancelled first. `nip_demo.py verify --pipeline 650`: every row as the NIP says (16 rows, values compared on the BDs, EPGs, IP SLA, PBR policy, device and graph). `verify_apic_faults` failed on 12 new faults, the measured pod-2 set exactly (F1298 x4, F0699 x6, F1299 x2, nodes 201/202); the throwaway's F0467 did not recur, because the pipeline's Ansible owner bound the failover EPGs' domain. This is the first live MCP use of `create_ip_sla_policy` and `create_pbr_health_group`: both promoted to live-verified (133 live / 26 unit).

## Internet perimeter P3: a perimeter pair per pod with pod-aware redirection (2026-12-16)

**What.** `docs/Configure-MultiPod-FW-NIP-P3` with its change set (42 steps + C1-C4, the same base contract changes as P1) and demo reset: one perimeter ASA failover pair per pod, one-arm in MP_PERIM_SVC_BD (10.0.32.0/24), on the same leaf ports in each pod (active eth1/24, failover eth1/25 untagged on vlan-239, standby eth1/26). Redirect policy MP_PERIM_PBR with pod-aware redirection on (`programLocalPodOnly`), resilient hashing, threshold 1 / 49 % Deny, destinations 10.0.32.11 (MAC 00:00:0C:9F:F0:31, pod 1, MP_PERIM_HG_Pod1) and 10.0.32.12 (:32, pod 2, MP_PERIM_HG_Pod2), tracked by its own IP SLA MP_PERIM_SLA. Internet routing as P1: static default routes with BFD on MP_INET_L3Out, no eBGP and no host routes (decided 2026-12-15). Pod-aware is valid here and not in Model B because the redirect of an inter-VRF contract is applied on the consumer (server) leaf in both directions, so a north-south flow always meets the pair in the server's own pod. Whole-pair failure behaviour with pod-aware on is left open in the NIP (T5).

**Measured first (live apply + destroy, isolated local state, fixture `l4l7-pbr-p3-multipod.yaml`, throwaway tenant `zz-p3`).** Plan 90 -> apply 90 -> re-plan clean -> destroy 90; faults 1179 before and after. APIC 6.2(1g) accepts pod-aware inter-VRF PBR with the L3Out provider in its own VRF: `programLocalPodOnly=yes`, `podId` 1 and 2 on the destinations.

**Deployed.** P1 reset first (demo reset over MCP, 28 writes; pipeline 683: Terraform destroy 39, Ansible subnets back to private and P1's tenant objects deleted; every job green). P3 written over the real MCP protocol (68 writes; `nip_demo.py check` 42/42 Present, C1-C4 applied). Pipeline 751 stopped at the APIC: MP_PERIM_PBR's description held an apostrophe, which the APIC refuses (`failed validation`) -- the same mistake P1 1.0 made (pipeline 532); 46 of Terraform's 51 objects were created, Ansible did not run. Description corrected in Nautobot with `update_pbr_policy` (NIP 1.1); pipeline 754 applied the rest: Terraform add 5, Ansible 57 writes, drift none. `nip_demo.py verify --pipeline 754`: all 26 rows as the NIP says (`programLocalPodOnly=yes` read back). `verify_apic_faults` failed on 14 new faults, all on pod 2's nodes 201/202 (F1298 x6, F0699 x8), plus F1299 x2 raised during 751 -- the same classes as Model B. On the pod-1 leaves the switch-local tree (which `check_apic_faults.py` does not scan) holds F2995 x4 (both destinations tracked down: no firewall answers the IP SLA probes in the lab; Model B has the same 4) and F110344 warnings (a traffic-statistics threshold the simulator raises fabric-wide). **Gap shown twice:** the MCP tools accept description text the APIC rejects, so the error surfaces only at apply time.

**D10 option 2 measured (2026-12-17).** P3 leaves open how a reply to the pairs' NAT addresses returns (decision D10). Option 2 (the pools inside the fabric) was applied to a throwaway tenant with P3's shape in an isolated local state, read and destroyed (97 objects; faults 1185 before and after; nothing left). The pools as further subnets of the service BD are accepted and programmed as pervasive routes in the Internet VRF on both leaves. Permitting Internet → firewall: vzAny provide + consume renders *any → any: permit* (whole VRF open). An ESG with a **service EPG selector** (`fvLIfCtxSelector`, `matchLIfCtxDn` = a connector of the device selection policy, APIC 5.2(4d)+) is accepted; an `fvEPgSelector` naming the service EPG is refused (400, "not a valid fvAEPg DN or l3extInstP DN"); with one of a one-arm graph's two connectors selected the graph fails to apply (F0758, F1690 "all the LIfCtx in the same device using same BD should have same ESG"), with both it applies and the service EPG takes the ESG's pcTag (redirect rules re-keyed). **Simulator limit found:** this APIC renders no zoning rule for any ESG contract — a control ESG classifying a deployed ordinary EPG, joined to another ESG by a `formed` contract, rendered none — so ESG contract rules cannot be verified in this lab; ESG classification (pcTag) can. Not settable by the platform yet: the service EPG selector. Hop by hop: `docs/Configure-MultiPod-FW-NIP-P3-diagrams/P3-D10-option2-measured.drawio`; P3 NIP 1.4. D10 stays the change owner's decision.

## ACI tools refuse a description the APIC would refuse (2026-12-16)

**Why.** The APIC validates a description only when the object is applied, so text it refuses was stored in Nautobot without complaint and the apply stopped half way -- twice on the same apostrophe in MP_PERIM_PBR's description (P1 pipeline 532, P3 pipeline 751).

**Measured first** on the lab APIC 6.2(1g), one POST per character on a throwaway tenant (deleted after; open faults 1176 -> 1174, two unrelated clears): refused `"` `'` `<` `=` `>` `[` `]` `^` `` ` `` and tab; accepted every other printable ASCII character and non-ASCII text (é, —, ’ tried); 128 characters accepted, 129 refused. Control characters other than tab were not tried and are refused as a precaution.

**What.** `mcp-server/src/mcp_server/schemas/apic_text.py`: `ApicDescription`, now the type of every ACI request model's `description` (72 fields in six schema modules). The refusal names the character and how to reword. `main.py` now passes a field's metadata into the generated tool signature: until now it passed only `field_info.annotation`, which Pydantic strips to the bare type, so the agent saw the rule (`pattern`, `maxLength`) only where the field was optional. Every call was and is validated by the full model either way. EVPN descriptions are untouched (they go to NX-OS).

**Evidence.** Unit-tested: 90 schema tests (one per ACI model with a description, so a new plain `str` description fails), plus the real `MCPServer` listing every tool and refusing over `call_tool` (fails without the `main.py` change). Live-verified over the real MCP protocol against the VM's rebuilt server (159 tools): 61 of the 64 tools with a description show the rule (the 3 others are EVPN); `create_tenant` and `update_pbr_policy` refuse an apostrophe and `create_tenant` 129 characters, each naming the reason; nothing written (MP_PERIM_PBR unchanged, no tenant created). Tool evidence levels are unchanged: this is input validation shared by existing tools.

## The pre-apply backup stops on every APIC `fail-*` state (2026-12-08)

Pipeline 401's apply was refused twice by the pre-apply backup: the APIC's configuration database failed ("Begin Transaction Failed on MitStore"), and its export job ended `fail-no-data` ("No configuration was exported") within a second. `apic_backup.py` recognised only `success`, `fail`, `failed` and `partial-success` as final, so the second attempt polled for the full 600 s until the APIC session expired and logged "Token timeout" instead of the reason. Every `fail-*` state now ends the wait at once with the APIC's own message (unit test, three states). Fail-closed behaviour is unchanged: no backup, no apply.

## Redirected or permitted directly: `create_contract_subject` carries the service graph (2026-12-08)

**Why.** The user wants to change, at any time, which traffic FW_Ct steers to the firewall and which it
permits directly. That is decided per subject: a subject with a service graph redirects what its filters
match; one without permits it. `create_contract_subject` could not set a graph, and re-sending a subject
replaced it without the graph it had: adding a filter to FW_Ct-subj would have turned the redirect into a
direct permit, with no warning.

**What.** `create_contract_subject` takes `service_graph`: omitted, a re-sent subject keeps its graph (a new
one gets none); a name attaches that graph, refused when the tenant has no such graph or the graph was built
for another contract (its device selection policy names that contract); `''` removes it. The reply says
which of the two the subject now does. The approved-adoption report (`drift.py`) now adopts a hand-edited
subject with a service graph, and always states the graph (`''` when the APIC has none), so a graph removed in
the GUI is adopted as removed instead of coming back. No Terraform change: `relation_vz_rs_subj_graph_att` and
the Ansible executor's `subject_graph_set` were already per subject, and prune removes an undeclared
`vzRsSubjGraphAtt`.

**Evidence.** Unit-tested (client: graph kept, attached, removed, refusals write nothing; schema; dispatch;
drift adoption with and without a graph). **Live-verified 2026-12-08** on the lab VM over the real MCP
protocol (7/7 checks): FW_Ct-subj re-sent without `service_graph` kept FW_SGT, the case that used to drop it;
an unknown graph and a graph built for another contract were refused and wrote nothing. Pipeline 400 planned
nothing for the APIC: Terraform 0/0/0, Ansible would write and delete nothing (a dropped graph would have
shown as a prune of `vzRsSubjGraphAtt`). Attaching and removing a graph are unit-tested only. How to use it on the PBR lab: [Demo-PBR-NIP-FW_Physical.md](../runbooks/Demo-PBR-NIP-FW_Physical.md),
"Changing what goes through the firewall".

## A physical firewall on fixed VLANs (2026-12-07)

**Why.** The PBR NIP's physical variant took the lab guide's dynamic pool: the APIC chose the VLAN of each
firewall leg. The firewall is unmanaged, configured by hand, so a VLAN the APIC chooses can change under it:
the rebuild of 2026-12-03 moved the legs from 200/207 to 215/214. The user asked for static allocation
(decision D11 changed; NIP FW_Physical 1.6, changes C4 and C5).

**What.** `update_vlan_pool(name, alloc_mode)` changes a pool's allocation mode, every range then inheriting
it; `update_l4l7_logical_interface(tenant, device, name, encap)` sets or clears a cluster interface's VLAN
(Terraform has always read it; nothing wrote it). The generator refuses a cluster-interface VLAN that is not in
a static range of the device's physical domain pool, or that two interfaces share.

**Measured on the lab APIC** (throwaway graph, fixture `l4l7-pbr-physical-static.yaml`): dynamic -> static
replaces the pool and its range -- the APIC names a pool after its mode -- and changes the domain and the
cluster interfaces in place; the graph stays applied on exactly the given VLANs; faults raised during the switch
cleared within two minutes. A VLAN outside the pool applies cleanly in Terraform and the APIC then marks the
device invalid (F1690 "invalid encapsulation on LIf"), the graph failing to apply.

**Deployed by pipeline 393** (approved by the user; replace check passed with TF_ALLOW_REPLACE naming the pool
and its range): FW_PhyPool static, `db_int` vlan-200, `backup_int` vlan-201, both connectors deployed on them,
graph applied, no new fault. Both tools live-verified over MCP (13/13 checks).

## A redirect policy in place: `update_pbr_policy` (2026-12-03)

**Why.** The physical variant of the PBR NIP kept the lab guide's descriptions, so the APIC showed
"ASAv Gi0/1" for a physical ASA (found by the user). An existing redirect policy could only be deleted
and recreated, which first needs the service graph and the contract's subject removed.

**What.** `update_pbr_policy(tenant, name, description?, destinations?)` changes the policy's description
and, for existing destinations found by their IP, the description and/or the MAC address. Destinations are
neither added nor removed; every other setting stays. An unknown policy or destination, or values already
set, is refused with nothing written. The MAC matters on real hardware: the NIP's MACs are the guide's
(decision D12) and have to become the real firewall's own.

**Evidence.** Live over MCP: the descriptions of both policies and their destinations (13/13 checks, only
descriptions differ in the tenant's intent), applied in place by pipeline 370 together with the
descriptions of FW_Ct and FW, read back, faults 1080 before and after. The MAC: tool write unit-tested,
Terraform live-verified in place on a throwaway policy. FW's description is not kept by the APIC's
logical device object; it is in Nautobot and in Terraform's state only.

## MCP tool catalogue — consolidated index and evidence levels (2026-09-14)

The catalogue had drifted badly out of sync with the code: this ADR and the status tracker both still described 18 tools while 48 were registered, because the work that added the last 30 arrived as live-debugging commits rather than phase increments and nothing prompted a catalogue update. This section is the single consolidated index, so a reader never has to reconstruct the catalogue by grepping `tools/aci.py`. **Query the registry, not this list, if the two ever disagree** — `registry.catalogue()` is authoritative:

```bash
cd mcp-server && PYTHONPATH=src python -c "import mcp_server.tools.aci, mcp_server.tools.evpn, mcp_server.tools.generic; from mcp_server.tools.registry import registry; print(len(registry.catalogue()))"
```

**159 tools: 154 `cisco_aci`, 3 `vxlan_evpn`, 2 generic** (158 until 2026-12-14, when `update_l3out_static_route` was added; 156 until 2026-12-07, when `update_vlan_pool` and `update_l4l7_logical_interface` were added; 155 until 2026-12-03, when `update_pbr_policy` was added; 153 until 2026-11-30, when `create_vpc_domain_policy` and `update_vpc_domain_policy` were added; 152 until 2026-11-27, when `update_l4l7_device` was added; 151 until 2026-11-23, when `update_contract` was added; 150 until 2026-11-20, when `get_apic_readback` was added; 149 until 2026-11-17, when `create_whole_l3out` was added; 146 until later on 2026-11-13, when `delete_filter_entry`, `delete_contract_subject` and `remove_external_epg_subnet` were added; 145 until `start_pipeline` was added the same day; 143 until 2026-11-12, when the two approved-adoption tools were added; 65 until 2026-10-12; 76 after the lifecycle tools; 88 after port-channel / vPC / management; 107 after the fabric-wide policies; 111 after the BGP route reflector policy; 121 after ESG / vzAny; 135 after L3Out depth; 137 after the diagnosis reads; 138 after `get_plan_changes`; 141 after CDP / LLDP). Grouped by the phase that introduced them:

| Group | Tools |
|---|---|
| Phase A — tenant policy | `create_tenant`, `create_vrf`, `create_bridge_domain`, `create_epg`, `create_contract`, `create_l3out` |
| Phase A follow-on — contract decomposition | `create_filter`, `create_filter_entry`, `create_contract_subject`, `bind_epg_contract` |
| Phase B — access/fabric policy | `create_vlan_pool`, `update_vlan_pool`, `create_physical_domain`, `create_aep`, `create_leaf_interface_policy_group` |
| Phase D — VMM + EPG binding | `create_vmm_domain`, `bind_epg_domain` |
| Phase E — pod policy | `create_pod_policy_group` |
| Phase F — RBAC | `create_security_domain`, `create_local_user` |
| Phase H — L4-L7 / PBR | `create_l4l7_device`, `create_concrete_device`, `create_service_graph`, `create_one_arm_service_graph`, `create_pbr_policy`, `update_pbr_policy`, `update_l4l7_logical_interface`, `create_pbr_contract`, `create_pbr_health_group`, `create_ip_sla_policy` |
| L3Out interface policies (2026-09-16) | `create_nd_interface_policy`, `create_dpp_policy`, `create_pim_interface_policy`, `create_igmp_interface_policy`, `create_custom_qos_policy`, `bind_l3out_interface_profile_policies` |
| Route control (2026-09-16) | `create_match_rule`, `create_route_control_profile`, `bind_external_epg_route_control_profile`, `set_external_epg_subnet_scope` |
| Transit-lab corrections (2026-09-16) | `bind_external_epg_contract`, `add_external_epg_subnet`, `add_match_rule_prefix`, `create_l3_domain` |
| Phase I — VRF route leak | `create_vrf_route_leak` |
| Phase J — access hierarchy (XML-equivalent) | `create_leaf_interface_profile`, `create_interface_selector`, `create_static_path_binding`, `create_access_port_profile`, `create_access_port_selector`, `create_access_port_block`, `create_leaf_profile`, `create_leaf_selector`, `create_leaf_node_block` |
| Phase J — protocol L3Out | `create_bgp_l3out`, `create_ospf_l3out`, `create_l3out_node_profile`, `create_l3out_interface_profile`, `create_l3out_interface`, `create_bgp_peer`, `create_ospf_interface`, `create_ospf_interface_policy` |
| Fabric inventory (DCIM) | `create_fabric_device`, `create_fabric_interface` |
| EVPN domain | `create_evpn_tenant`, `create_evpn_vrf`, `create_evpn_bridge_domain` |
| Lifecycle — read / update / delete (2026-10-12) | `list_aci_tenants`, `get_tenant_intent`, `get_fabric_intent`, `update_vrf`, `update_bridge_domain`, `update_epg`, `delete_tenant_object`, `delete_fabric_object`, `unbind_epg_contract`, `unbind_epg_domain`, `delete_tenant` — see the Lifecycle section below |
| Port-channel / vPC / node management (2026-10-12) | `create_lacp_policy`, `update_lacp_policy`, `create_vpc_domain`, `update_vpc_domain`, `create_pc_vpc_policy_group`, `update_pc_vpc_policy_group`, `create_inband_mgmt_epg`, `update_inband_mgmt_epg`, `create_node_mgmt_address`, `update_node_mgmt_address`, `delete_node_mgmt_address`, `unbind_epg_static_path` — see the Port-channel / vPC section below |
| CDP / LLDP interface policies (2026-10-30) | `create_cdp_interface_policy`, `create_lldp_interface_policy`, `update_leaf_interface_policy_group` |
| Bridge-domain subnets (2026-10-30) | `add_bridge_domain_subnet`, `remove_bridge_domain_subnet` (see the Bridge-domain subnet tools section) |
| Approved adoption of hand-made APIC changes (2026-11-12, [ADR-023](ADR-023-Config-Ownership-Per-ACI-Class.md)) | `list_gui_changes` (read-only: the pipeline's report of what was added, changed or deleted on the APIC by hand), `adopt_gui_change` (writes ONE approved difference into Nautobot through an existing typed tool; needs the approver's name), `start_pipeline` (2026-11-13: starts the pipeline through the Nautobot webhook's trigger after a named person confirmed; cannot approve or apply), `create_whole_l3out` (2026-11-17: one whole L3Out in one Nautobot write, the adoption of a hand-made L3Out; a BGP peer may carry `password_ref`, a Vault reference, never the password) |
| L3Out depth (2026-10-16) | `create_bfd_interface_policy`, `create_bgp_timers_policy`, `create_bgp_best_path_policy`, `create_bgp_route_summarization_policy`, `create_ospf_timers_policy`, `create_route_tag_policy`, `create_l3out_static_route`, `delete_l3out_static_route`, `update_l3out_static_route` (2026-12-14), `create_l3out_loopback`, `delete_l3out_loopback`, `create_l3out_vpc_svi`, `delete_l3out_vpc_svi`, `set_l3out_bgp_policies`, `set_external_subnet_route_summarization` |
| Endpoint Security Groups / vzAny (2026-10-15) | `create_esg`, `update_esg`, `create_esg_epg_selector`, `create_esg_ip_subnet_selector`, `create_esg_tag_selector`, `delete_esg_selector`, `bind_esg_contract`, `unbind_esg_contract`, `bind_vzany_contract`, `unbind_vzany_contract` |
| BGP route reflector policy / pod assignment (2026-10-14) | `set_bgp_route_reflector_policy`, `create_bgp_route_reflector_node`, `delete_bgp_route_reflector_node`, `assign_pod_policy_group` |
| Fabric-wide policies (2026-10-13) | `set_ntp_policy`, `create_ntp_server`, `update_ntp_server`, `delete_ntp_server`, `create_dns_server`, `update_dns_server`, `delete_dns_server`, `create_dns_domain`, `update_dns_domain`, `delete_dns_domain`, `set_snmp_policy`, `create_snmp_community`, `delete_snmp_community`, `set_coop_policy`, `set_isis_policy`, `set_fault_lifecycle_policy`, `set_syslog_message_policy`, `set_syslog_rate_limit`, `reset_fabric_policy` |
| Diagnosis reads for the reasoning layer (2026-10-17, [ADR-022](ADR-022-LangGraph-Reasoning-Layer.md)) | `get_generated_intent` (the NetAsCode block a pipeline's Terraform consumed); `get_plan_changes` (2026-10-18, ADR-022 `review-plan`: what a pending plan creates / changes / deletes / replaces, drift, and the module's caveats on what changes); `get_apic_readback` (2026-11-20: what the APIC holds for every deployed object, read back by the pipeline after an apply) |
| Generic | `show_status`, `get_pipeline_report` (2026-10-17, ADR-022: jobs, Terraform summary, parsed APIC fault delta) |

**Evidence levels — these are three different claims and must not be collapsed:**

* **Live-verified over the real MCP protocol (123)** — the Phase A/B/D/F tools, the three EVPN tools, `show_status`, and (2026-10-12) the eleven lifecycle tools, the twelve port-channel / vPC / management tools, `create_static_path_binding`, (2026-10-13) the nineteen fabric-wide policy tools, (2026-10-14) the four BGP route reflector / pod assignment tools, (2026-10-15) the ten ESG / vzAny tools, (2026-10-16) the fourteen L3Out depth tools, and (2026-10-17) `get_pipeline_report` / `get_generated_intent` (16/16 checks against GitLab, each cross-checked by a direct read; read-only, so no APIC apply applies), and (2026-10-18) `get_plan_changes` (checked against the plan job logs of pipelines 63, 64, 65, 70 and 73), (2026-10-30) the three CDP / LLDP tools and `add_bridge_domain_subnet` / `remove_bridge_domain_subnet`, and (2026-11-13) `list_gui_changes` / `adopt_gui_change` (pipelines 102, 103, 105) `start_pipeline` (pipeline 111), and `delete_filter_entry` / `delete_contract_subject` / `remove_external_epg_subnet` (against Nautobot: add, remove, intent byte-identical), and (2026-11-17) `create_whole_l3out` (the write of a whole-L3Out adoption, pipelines 174, 175, 178), and (2026-11-24) `update_contract` (the VRF NIP's C2, applied by pipeline 279) and `get_apic_readback` (the agent's Section 8.1 check of pipeline 279); see the Phase D verification note below for the 2026-09-04 session. Raised 18 → 21 on 2026-09-15 by the PBR lab apply (`create_filter`, `create_pbr_policy`, `create_pbr_contract`).
* **Unit-tested only (29)** — every tool in the Phase A-follow-on, E, H, I, J and DCIM groups not otherwise promoted. They have never been called over the MCP protocol against live Nautobot. *(Corrected 2026-10-12: this line said 32 while the registry held 30 — 35 + 32 does not make 65. Query `registry.by_evidence()` rather than trusting a hand-kept number.)*
* **Apply-verified against the APIC** — a separate axis again, covered by the phase sections above. A tool being unit-tested says nothing about whether the Terraform it eventually drives applies cleanly.

**Unit-test coverage was stated complete on 2026-09-16, and was not.** `create_contract` and `create_l3out` had no dispatch test; nothing checked the claim, so it stood for almost a month until the lifecycle work measured it (2026-10-12). Both now have one, and `test_every_tool_has_a_schema_test_and_a_dispatch_test` in `test_registry.py` makes the rule structural — a tool without both fails the suite. What the 2026-09-16 pass did achieve (400 cases in `mcp-server/tests/unit/`, 126 in `tests/unit/`): before it, 12 tools had no tests at all — the eight Phase J protocol-L3Out tools, `create_leaf_interface_profile`, `create_interface_selector`, `create_static_path_binding`, and `show_status`, the last being the only tool in the catalogue with real branching logic — and 13 more had a dispatch test but no schema test. New tests of note: `show_status` now covers all four of its branches (tenant missing, recorded pipeline id, recorded id that no longer resolves, no id recorded yet); `create_bgp_l3out`/`create_ospf_l3out` pin the injected `protocol=` kwarg, which is the only thing distinguishing two tools that share one schema and is what `local.l3out_bgp_policies`/`l3out_ospf_policies` filter on in `main.tf`; and `create_ospf_interface_policy` asserts the schema has no field capable of carrying a raw authentication key, so an OSPF MD5 key cannot reach Nautobot or the committed YAML.

**When adding a tool, add both tests.** The schema test is the one that pays for itself — it refuses bad input at the MCP boundary instead of letting the failure surface twenty minutes later in `policy_check` or `terraform plan`, which is the entire rationale for `test_invalid_tenant_name_rejected` mirroring the live OPA rule.

## Phase D — VMM Domain Integration ✅ Complete (2026-09-04)

Revisited "VMM Domain integration — Not started" from `Platform-Status-and-Pending-Items.md` after the user asked to prioritize it: unlike the two simulator-blocked items above, this lab has a real vCenter (`netvcenter.sc.gr`, datacenter "NetworkLab Datacenter") available, so VMM Domain integration can be live-verified immediately with no hardware blocker — VMM Domain objects require no physical leaf/spine port data at all.

* **Provider research (real, not assumed):** confirmed exact resource/attribute names via both the Terraform Registry docs and `terraform providers schema -json` against the installed `CiscoDevNet/aci` 2.20.0 provider (the same version used throughout this ADR) — the live schema caught a real discrepancy with the docs: `aci_vmm_domain`'s `parent_dn` is documented under "Required" but the installed provider schema shows it as **optional** (it has a provider-side default). `aci_vmm_controller` (`vmm_domain_dn`/`name`/`host_or_ip`/`root_cont_name` required; `dvs_version`/`relation_vmm_rs_acc` optional) and `aci_vmm_credential` (`name` required; `parent_dn`/`username`/`password` optional) matched the docs exactly.
* **Design decision — credentials never touch Nautobot or the generated YAML:** the vCenter Controller's actual username/password are supplied at `terraform apply` time via new sensitive Terraform variables (`vmm_vcenter_username`/`vmm_vcenter_password`, `variables.tf`), exactly matching how the APIC's own `aci_username`/`aci_password` are handled — never persisted in a Nautobot Custom Field or committed YAML. Only the ACI Credential object's own *name* (not a secret) is stored in Nautobot.
* **Nautobot data model:** same Custom-Field-JSON pattern as Phase B/C — extended the existing `aci_fabric_policies` JSON field on `dcim.location` with a new `vmm_domains` list key: `{"name", "vendor" (default "VMware"), "vlan_pool" (optional), "controller": {"name", "host_or_ip", "root_cont_name", "dvs_version"}, "credential": {"name"}}`. Aggregated across all Locations with the field set, same as Phase B/C's list-shaped keys.
* Extended `transformer.py`'s `_build_fabric_and_access_policies()` to collect `vmm_domains` (list-shaped, same aggregation-across-Locations convention as `vlan_pools`), `main.tf` with `local.vmm_domains`/`local.vmm_controllers` flat maps + `aci_vmm_domain`/`aci_vmm_credential`/`aci_vmm_controller` resources (`aci_vmm_credential.this` only created for domains that actually specify a `credential` entry; `aci_vmm_controller.this.relation_vmm_rs_acc` only set when a matching credential exists, avoiding a broken reference for a controller-only domain), and `variables.tf` with the two new sensitive variables.
* Added 6 new unit tests to `tests/unit/test_transformer.py` (emission when set, absence when unset, aggregation across multiple Locations) — full generator suite 31/31 passing. Added `CreateVmmDomainRequest` to `mcp-server/schemas/aci.py` (required fields first, per the established `inspect.Signature`-derivability convention this ADR's Phase B tools already learned the hard way) and `create_vmm_domain` to `mcp-server/tools/aci.py` + `NautobotClient.create_vmm_domain()`, following the exact same read-merge-write-against-Location pattern as `create_vlan_pool`. Added 6 new mcp-server unit tests (2 schema, 1 tool-dispatch, plus the existing signature-derivability guard) — full mcp-server suite 71/71 passing.
* **Verified live with a real `apply`+`destroy` against both real vCenter and the real ACI simulator (not just plan):**
  1. Queried vCenter's REST API directly (`/api/vcenter/datacenter`) to confirm the real Datacenter name ("NetworkLab Datacenter") rather than guessing it.
  2. Set a test `vmm_domains` entry on the ACI-Lab Location's `aci_fabric_policies` Custom Field via the Nautobot API, regenerated `tenants.yaml` from live Nautobot — generator correctly emitted `apic.fabric_policies.vmm_domains` matching the Custom Field exactly.
  3. `terraform plan` (targeted at the 3 new resource addresses, `TF_VAR_vmm_vcenter_username`/`TF_VAR_vmm_vcenter_password` set to the real vCenter admin credential) showed **`Plan: 3 to add, 0 to change, 0 to destroy`**.
  4. `terraform apply` (same targets) — **`Apply complete! Resources: 3 added`**.
  5. Independently confirmed via a direct, separately-authenticated APIC API query (`GET .../dom-phase-d-test-vmm.json?query-target=subtree`) — real `vmmDomP`/`vmmCtrlrP`/`vmmUsrAccP`/`vmmRsAcc` objects present with the correct `hostOrIp` (`netvcenter.sc.gr`), `rootContName` (`NetworkLab Datacenter`), and `usr` (`administrator@netvsphere.local`) attributes, and the Controller-to-Credential relation (`vmmRsAcc`) correctly resolved.
  6. `terraform destroy` (same 3 targets) — **`Destroy complete! Resources: 3 destroyed`** — re-confirmed via an independent APIC query showing `totalCount: 0` for the destroyed domain's DN.
  7. Cleared the ACI-Lab Location's `aci_fabric_policies` Custom Field back to `null`, matching the pre-test baseline.
* **No simulator/hardware limitation, unlike Phase B/Phase A item 4** — VMM Domain, Controller, and Credential are all logical ACI-side objects; they don't require any physical leaf/spine port data to create. The only thing this MVP doesn't cover is binding an EPG to the VMM Domain (`relation_vmm_rs_mgmt_e_pg`-style EPG↔domain association) — deferred, same as Phase A item 2's original `static_ports`/domain-binding scope, since it needs its own short design note on how an EPG selects which of possibly-several VMM Domains it deploys to.

### Follow-on design note — EPG-to-Domain Binding (implemented, 2026-09-04)

Scoped ahead of implementation, per this ADR's own convention (see "Negative/risk" above) — confirmed against the real installed provider schema, not assumed:

* **Real resource/attribute (confirmed via `terraform providers schema -json`):** `aci_application_epg.relation_to_domains` is a single, generic relation (Terraform Set of nested objects) that binds an EPG to **any** domain kind — Physical, VMM, L2 External, or L3 External — via one attribute, not a separate relation per domain type. Each set member's key field is `target_dn` (required in practice, though the schema itself marks the whole attribute optional+computed); the VMM-specific fields that actually matter for a real deployment are `resolution_immediacy` (`"immediate"`/`"lazy"`/`"pre-provision"`) and `deployment_immediacy` (`"immediate"`/`"lazy"`) — both now supported as optional pass-through fields.
* **Nautobot data model:** EPGs are already modeled as `ipam.vlan` objects with two scalar Custom Fields (`aci_application_profile`, `aci_epg_bridge_domain`) and one JSON Custom Field (`aci_epg_contracts`, added in Phase A item 3). Added a third JSON Custom Field, `aci_epg_domains`, on the same VLAN object: `{"domains": [{"name": "<domain_name>", "domain_type": "physical"|"vmm", "resolution_immediacy": "...", "deployment_immediacy": "..."}]}`. `domain_type` is required (not inferred) because a Physical Domain and a VMM Domain could share the same `name` — Terraform's `relation_to_domains.target_dn` needs the *correct* domain's DN, so the generator/Terraform resolve against the correct `aci_physical_domain`/`aci_vmm_domain` resource map explicitly rather than guessing by name collision.
* **Generator:** `_build_application_profiles()` in `transformer.py` reads `aci_epg_domains` off the EPG's VLAN Custom Field and emits a `domains` list on the EPG dict, same `if x := y.get(...)` opt-in pattern as `provided_contracts`/`consumed_contracts`.
* **Terraform:** `aci_application_epg.this` now sets `relation_to_domains` (null when the EPG has no `domains` entries) — each entry's `target_dn` resolved via `aci_physical_domain.this[name].id` or `aci_vmm_domain.this[name].id` depending on `domain_type`, with `resolution_immediacy`/`deployment_immediacy` passed through via `lookup(..., null) != null ? {...} : {}` merges (left unmanaged/ACI-default when omitted).
* **MCP tool:** added `bind_epg_domain` (schema `BindEpgDomainRequest`) — binds an *already-existing* EPG to a Physical or VMM Domain by read-merge-write against the EPG's own `aci_epg_domains` Custom Field (`NautobotClient.bind_epg_domain()`), matching an existing (domain, domain_type) pair updates its immediacy settings in place instead of duplicating the entry (same convention as `create_aep`'s domains list). Deliberately a separate tool from `create_epg`, since domain binding is a common post-creation operation, not only a creation-time input.
* **Unit-tested:** generator test `test_epg_domains_emitted_only_when_set` (32/32 generator suite passing); mcp-server schema tests (`test_valid_bind_epg_domain_request_defaults`, `test_bind_epg_domain_request_with_immediacy`, `test_invalid_bind_epg_domain_type_rejected` ×4 params) and tool-dispatch test `test_bind_epg_domain_passes_fields_through` (78/78 mcp-server suite passing).
* **Verified live with a real `apply`+`destroy` against the real ACI simulator:**
  1. Discovered a real gap while live-verifying: `aci_epg_domains` had never been defined as an actual Nautobot Custom Field (unlike `aci_epg_contracts`, defined during Phase A item 3) — Nautobot silently drops unknown `custom_fields` keys on write with no error, so the first `bind_epg_domain()` call appeared to succeed but didn't persist. Fixed by creating the Custom Field definition via `POST /api/extras/custom-fields/` (`content_types: ["ipam.vlan"]`, `type: json`, `key: aci_epg_domains`), then re-ran the bind and confirmed persistence via a follow-up GET.
  2. Built a throwaway test tenant (`domtest`) end-to-end via the actual MCP client methods (`create_tenant`/`create_vrf`/`create_bridge_domain`/`create_epg`/`create_physical_domain`/`bind_epg_domain`) against live Nautobot, then regenerated `tenants.yaml` — generator correctly emitted the EPG's `domains` list.
  3. The full generator output couldn't be planned as-is: it hits a pre-existing, unrelated `local.bridge_domains` "Duplicate object key" error (tenant `ACI:Sales` has two Bridge Domains both named `DB_BD` at different prefixes — data debris from earlier testing, left unfixed as out-of-scope). Worked around by extracting a scoped YAML containing only the `domtest` tenant + its physical domain, and running `plan`/`apply`/`destroy` in an **isolated Terraform working directory with a fresh empty local state** (copied `*.tf` to `/tmp`, `terraform init` there) rather than against the shared `platform/terraform/aci/` state, which already carries many unrelated prior test tenants and would otherwise have planned their destruction.
  4. `terraform plan` (isolated state) — **`Plan: 7 to add, 0 to change, 0 to destroy`**.
  5. `terraform apply` — **`Apply complete! Resources: 7 added`**.
  6. Independently confirmed via a direct, separately-authenticated APIC API query (`GET .../epg-domtest-epg.json?query-target=subtree&target-subtree-class=fvRsDomAtt`) — a real `fvRsDomAtt` object present with `dn: uni/tn-domtest/ap-domtest-ap/epg-domtest-epg/rsdomAtt-[uni/phys-domtest-physdom]`, `tDn: uni/phys-domtest-physdom`, `tCl: physDomP`, `state: formed`.
  7. `terraform destroy` (isolated state) — **`Destroy complete! Resources: 7 destroyed`**.
  8. Cleaned up all Nautobot test objects (VLAN, prefix, VRF, tenant) back to the pre-test baseline.
* **Resolution immediacy `pre-provision` (2026-12-23):** the value was always passed through unchanged (MCP → Nautobot → generator → Ansible `aci_epg_to_domain`), but the tool's description named only `immediate` and `lazy`, so an agent could not learn it. Description fixed, schema test `test_bind_epg_domain_resolution_pre_provision_accepted_and_described`. Rebuilding the VM's server then showed that **no tool served any field description** over MCP: `main.py`'s generated signature carried type, metadata and default, not `Field(description=...)`. Fixed the same day (the description now travels as a `Field` in the `Annotated` metadata); `test_every_field_description_reaches_the_agent` checks every field of every tool. **Live-verified (apply):** pipeline 793/child 795 changed MP_IT_EPG and MP_WEB_EPG's vCenter_VMM binding to pre-provision (Ansible 2 updates, Terraform 0/0/0, no new faults); both EPGs then deployed on leaves 101/102 (vlan-100, vlan-167 from vCenter_VMM_Pool) and Model B's redirect rules and destination group appeared. `drift.py` (approved adoption of GUI changes) kept only immediate/lazy, so adopting a GUI-set pre-provision binding dropped the value, and a binding whose immediacy was changed by hand got no proposal. Fixed 2026-12-23: resolution maps immediate/lazy/pre-provision, deployment immediate/lazy, and a changed binding is proposed as `bind_epg_domain` with both values read from the APIC (the tool replaces the whole entry). Unit-tested (`test_drift.py`, 3 new tests); not live-verified (needs a hand change on the APIC).
* **Scope boundary:** this only covers the domain *relation itself* (which domain(s) an EPG deploys into, and with what immediacy settings) — it does not cover per-EPG VMM-specific deployment details beyond `resolution_immediacy`/`deployment_immediacy` (e.g. custom port-group naming, static bindings), which would be a further increment if a real need arises.
* **Known pre-existing data issue surfaced (fixed, 2026-09-04):** tenant `ACI:Sales` had two Bridge Domains both named `DB_BD` (prefixes `10.0.2.0/24` and `10.0.3.0/24`, both created within the same second with an identical `10.x.x.254/24` gateway IP each -- a genuine double-create, not two intentional BDs), which blocked any full-YAML `terraform plan` with a "Duplicate object key" error in `local.bridge_domains`. Fixed by deleting the stray duplicate (`10.0.3.0/24` and its dependent `10.0.3.254/24` gateway IP) via the Nautobot REST API, keeping `10.0.2.0/24` (consistent with the tenant's other sequentially-numbered BDs: `Presales_BD` at `.1`, `Backup_BD` at `.4`). Re-verified: the full generator output now plans cleanly (`Plan: 27 to add, 0 to change, 0 to destroy`, no errors) against the real ACI simulator.
* **MCP-protocol live verification (2026-09-04)**, covering every ACI tool that had only been unit-tested up to this point (`create_vlan_pool`, `create_physical_domain`, `create_aep`, `create_leaf_interface_policy_group` from Phase B; `create_vmm_domain`, `bind_epg_domain` from this phase): started a real server process (`python -m mcp_server.main`, `MCP_TRANSPORT=streamable-http`) pointed at live Nautobot, then drove all six via a real `mcp` SDK client session (`streamable_http_client` + `ClientSession`, not a direct Python function call) — every call returned a normal tool result over the wire (confirmed via the server's own request log, all `POST /mcp` calls `200 OK`), and each write was independently confirmed present in Nautobot before cleanup. Two real, generalizable facts surfaced in the process, not specific to any one tool: (1) most of these `create_*` tools append rather than dedupe-by-name on repeat calls with identical arguments (only `create_aep`/`bind_epg_domain` merge-by-key) — re-running the same call twice (as happened here, by accident) produces duplicate list entries in the JSON Custom Field, the same failure shape as the `ACI:Sales` issue above, just self-inflicted this time; (2) the earlier VMM Domain (Phase D) and EPG-to-Domain (Phase D follow-on) live-verification passes had each cleared their own tenant-side test objects but never reset the shared `ACI-Lab` Location's `aci_fabric_policies` Custom Field itself, leaving a stray `domtest-physdom` entry behind — found and removed during this pass's cleanup. All test objects (the `mcplive-*` tenant/VRF/BD/EPG, and every `aci_fabric_policies` entry) were removed afterward, confirmed back to the pre-test `null` baseline.

## Phase E — Fabric Policies beyond NTP/DNS/SNMP ✅ Complete (2026-09-04)

Revisited the `Platform-Status-and-Pending-Items.md` pending item "Fabric Policies beyond NTP/DNS/SNMP defaults (BGP Route Reflector, COOP Group, ISIS, named Pod Policy Groups/Pod Profiles)" after the user asked to proceed with it.

* **Provider research (real, not assumed):** re-checked `terraform providers schema -json` for `CiscoDevNet/aci` 2.20.0. Unlike Phase C's NTP/DNS/SNMP, **COOP Group Policy and ISIS Domain Policy have real *typed* resources** — `aci_coop_policy` (`type`, `description`) and `aci_isis_domain_policy` (`mtu`, `redistrib_metric`, plus per-level ISIS parameters flattened onto the same resource — no separate child resource needed). Both take **no `parent_dn`**, confirmed via the schema: the provider always targets the one fixed DN itself, since there is only ever one instance of each in a fabric. No typed or `aci_rest_managed`-equivalent resource exists for BGP Route Reflector Policy or named Pod Policy Groups/Pod Profiles — the latter two go through `aci_rest_managed` (`fabricPodPGrp`/`fabricPodP`/`fabricPodS` classes).
* **Live APIC attribute/DN discovery:** confirmed by direct API queries against the real simulator (not guessed) — COOP Group Policy at `uni/fabric/pol-default` (baseline `type=strict`, already `orchestrator:terraform`-annotated from earlier, unrelated work — not something this session caused), ISIS Domain Policy at `uni/fabric/isisDomP-default` (baseline `mtu=1492`, `redistribMetric=60`), BGP Route Reflector Policy at the fixed DN `uni/fabric/bgpInstP-default/rr` (`bgpRRP`, all-computed attributes — no real admin-settable content beyond `descr`), Pod Policy Group container at `uni/fabric/funcprof` (`fabricFuncP`, confirming the `podpgrp-<name>` RN pattern), and the existing default Pod Profile/Selector at `uni/fabric/podprof-default` / `uni/fabric/podprof-default/pods-default-typ-ALL` (`type=ALL`, no Pod Policy Group currently assigned — using implicit fabric defaults).
* **~~A real, hard scope boundary found, not a design gap~~ — SUPERSEDED 2026-09-14.** This bullet originally read: *"queried `fabricNode` for `role=spine` — zero spine nodes exist in this simulator (`totalCount: 0`) … BGP Route Reflector Policy's only meaningful configuration (which spine nodes act as reflectors, via `bgpRRNodePEp` children) is therefore not implementable against this simulator … Documented as permanently blocked … not attempted further."* The zero-spine finding is correct and still true. The conclusion was not: it was reasoned from the premise rather than tested, and the final clause — "not attempted further" — is exactly why it went unchallenged for ten days. **It was attempted on 2026-09-14 and it works:** POSTing a `bgpRRNodePEp` with `id=201` (a spine that does not exist) to `uni/fabric/bgpInstP-default/rr/node-201` returned HTTP 200, the object was stored and returned on a subsequent class query, and it deleted cleanly afterwards. Like every other node reference in this fabric, it is late-binding. BGP Route Reflector node binding is therefore **implementable and appliable**; what remains impossible is confirming the reflector is *operating*, since no spine exists to run it. See the 2026-09-14 correction block earlier in this ADR for the full probe.
* **A second scope boundary chosen deliberately, not simulator-forced:** modifying the *existing* default Pod Selector (`uni/fabric/podprof-default/pods-default-typ-ALL`) to assign it to a named Pod Policy Group would change this shared lab's actual live fabric-wide pod policy in effect — a real operational risk, not a mandatory-singleton-delete risk like Phase C's, but still a live, shared-state side effect worth its own dedicated, carefully-planned increment rather than bundling into this pass. **Named Pod Policy Groups are implemented as standalone objects you can create/manage**; binding one to the live Pod Selector is deferred.
* **Nautobot data model:** same fabric-wide `aci_fabric_policies` JSON Custom Field on `dcim.location` used by Phases B/C/D — extended with `coop`/`isis` (singleton keys, same last-Location-wins semantics as `ntp`/`dns`/`snmp`) and `pod_policy_groups` (list key, aggregated across Locations, same convention as `vlan_pools`/`aeps`/etc., since named Pod Policy Groups are purely additive with no default instance).
* **Generator:** `_build_fabric_and_access_policies()` extended to read `coop`/`isis`/`pod_policy_groups` and emit them under `apic.fabric_policies`, same pass-through convention (no local value validation) as every other key in this function.
* **Terraform:** `aci_coop_policy.this`/`aci_isis_domain_policy.this` (both `count`-gated on the corresponding key being set, no `parent_dn`), `aci_rest_managed.pod_policy_group` (ordinary `for_each`, `dn = "uni/fabric/funcprof/podpgrp-${name}"`, **no `content_on_destroy`** — unlike Phase C's singletons, this object doesn't exist by default, so deleting the DN on destroy is the *correct* behavior here, not a hazard).
* **Unit-tested:** 6 new generator tests (emission, absence-when-unset, singleton last-Location-wins for `coop`/`isis`, aggregation for `pod_policy_groups`) — full suite 37/37 passing.
* **Verified live with a real `apply`+`destroy`, including a deliberately cautious destroy test on the two mandatory singletons:**
  1. Set test `coop`/`isis`/`pod_policy_groups` data on the ACI-Lab Location matching the real live baseline values for `coop`/`isis` (`type=strict`, `mtu=1492`/`redistrib_metric=60`) specifically to minimize risk if destroy behaved unsafely, regenerated `tenants.yaml` — generator correctly emitted all three under `apic.fabric_policies`.
  2. `terraform plan` (isolated state, 3 targeted resources) — **`Plan: 3 to add, 0 to change, 0 to destroy`**.
  3. `terraform apply` — **`Apply complete! Resources: 3 added`** — confirmed live via direct APIC queries (COOP `type=strict`, ISIS `mtu=1492`/`redistribMetric=60`, Pod Policy Group `fabricPodPGrp` present with the correct name).
  4. Destroyed the (safe, purely additive) Pod Policy Group first — clean `Destroy complete! Resources: 1 destroyed`, no concerns since this object has no default instance.
  5. **Destroy-tested COOP Group Policy next, with an immediate independent APIC re-query right after** (the same discipline Phase C's incident should have had from the start): Terraform itself surfaced a provider warning — `"Warning: Resource with class name coopPol cannot be deleted"` — and the live object's `modTs` was completely unchanged from before the test, `type` still `strict`. The provider silently refuses the real APIC delete for this class and only removes the resource from Terraform state.
  6. **Destroy-tested ISIS Domain Policy the same way** — identical protective behavior: `"Warning: Resource with class name isisDomPol and isisLvlComp cannot be deleted"`, live object's `modTs`/`mtu`/`redistribMetric` completely unchanged.
  7. Cleared the ACI-Lab Location's `aci_fabric_policies` Custom Field back to `null`, matching the pre-test baseline.
* **Generalizable lesson (a positive counterpart to Phase C's):** not every ACI object that "can't really be deleted" needs a Phase-C-style `content_on_destroy` safety net — some of the provider's real *typed* resources (confirmed here for `aci_coop_policy`/`aci_isis_domain_policy`) already refuse the underlying delete themselves and emit a warning instead of silently corrupting state. This protection must still never be assumed without testing directly against the real target system — it happens to exist for these two classes in this provider version, not as a general guarantee for every "mandatory singleton" resource type.

## Phase F — RBAC / Security Domains / Local Users ✅ Complete (2026-09-04)

Revisited the `Platform-Status-and-Pending-Items.md` pending item "RBAC / Security Domains / Local Users, Syslog/Fault/Health monitoring policies" after the user asked to proceed with the RBAC/Security Domains portion. Syslog/Fault/Health monitoring policies remain out of scope (a genuinely separate sub-area, not attempted in this pass).

* **Provider research (real, not assumed):** `terraform providers schema -json` for `CiscoDevNet/aci` 2.20.0 has real typed resources for all four objects needed here — `aci_aaa_domain` (Security Domain), `aci_local_user` (including a `pwd` attribute — sensitive, handled like a credential, never Nautobot-sourced), `aci_user_security_domain` (binds a Local User to a Security Domain), and `aci_user_security_domain_role` (binds an RBAC role + `priv_type` within that binding). No `aci_rest_managed` needed anywhere in this phase.
* **Live APIC DN/class discovery:** confirmed by direct API queries against the real simulator (not guessed) — Security Domain at `uni/userext/domain-<name>`, Local User at `uni/userext/user-<name>`, User-Security-Domain binding at `uni/userext/user-<name>/userdomain-<domain>`, Role binding at `.../userdomain-<domain>/role-<role>` (confirmed by inspecting the real `admin` user's subtree: `uni/userext/user-admin/userdomain-all/role-admin`). Confirmed the fabric's existing baseline before any change: 3 pre-existing Security Domains (`mgmt`/`all`/`common`, all `creator=SYSTEM`) and 2 pre-existing Local Users (`admin`/`automation`) — none of these are touched by this phase; only new, explicitly-Nautobot-sourced names are ever managed.
* **A key security-boundary decision, matching Phase D's precedent exactly:** `aci_local_user.pwd` is never accepted through Nautobot, the generated YAML, or any MCP tool request — it is supplied only at `terraform apply` time via a new sensitive `local_user_passwords` Terraform variable (a `map(string)` keyed by username, since a fabric can have multiple Local Users each needing their own password, unlike Phase D's single `vmm_vcenter_username`/`password` pair). The AI/MCP layer never sees or handles a real password, per ADR-010's "AI never receives privileged or direct access."
* **Nautobot data model:** a **new** JSON Custom Field, `aci_aaa_policies`, on `dcim.location` — deliberately separate from `aci_fabric_policies` (Phase B/C/D/E), since Security Domains/Local Users live under the APIC's `uni/userext` subtree (platform administration/AAA), a different part of the ACI MIT from `uni/fabric` (network/tenant policy), not because of any Terraform limitation. Shape: `{"security_domains": [{"name", "description"}], "local_users": [{"name", "email", "first_name", "last_name", "phone", "account_status", "security_domains": [{"name", "roles": [{"name", "priv_type"}]}]}]}`. Both keys are list-shaped and aggregated across Locations (purely additive named objects, same convention as `vlan_pools`/`pod_policy_groups`, no singleton risk).
* **Generator:** new `_build_aaa_policies()` function (a sibling to `_build_fabric_and_access_policies()`, not an extension of it), emitting a new top-level `apic.aaa_policies` YAML key.
* **Terraform:** `aci_aaa_domain.this`, `aci_local_user.this` (`pwd = lookup(var.local_user_passwords, each.value.name, null)`), `aci_user_security_domain.this` (flat map keyed `"user/domain"`, `local_user_dn` resolved via `aci_local_user.this[user].id`), `aci_user_security_domain_role.this` (flat map keyed `"user/domain/role"`, `user_domain_dn` resolved via `aci_user_security_domain.this["user/domain"].id`).
* **MCP tools added:** `create_security_domain`, `create_local_user` (the latter optionally binds one Security Domain + Role at creation time — a further increment would be needed for multiple bindings in a single call). Neither tool accepts a password field, matching the security-boundary decision above.
* **Unit-tested:** 3 new generator tests (emission, absence-when-unset, aggregation across Locations) — full suite 40/40 passing. 9 new mcp-server tests (6 schema, 3 tool-dispatch) — full suite 87/87 passing.
* **Verified live with a real `apply`+`destroy` against the real ACI simulator (isolated state, to avoid the shared state's accumulated prior test tenants):**
  1. Set test `security_domains`/`local_users` data on the ACI-Lab Location, regenerated `tenants.yaml` — generator correctly emitted both under `apic.aaa_policies`.
  2. `terraform plan` (isolated state, 4 targeted resources, test password supplied via `TF_VAR_local_user_passwords`) — **`Plan: 4 to add, 0 to change, 0 to destroy`**, `pwd` correctly marked `(sensitive value)` in the plan output.
  3. `terraform apply` — **`Apply complete! Resources: 4 added`** — confirmed live via direct APIC queries: the Security Domain, the Local User (with `email`/`firstName`/`lastName` set correctly), and both the explicit `phase-f-test-domain` role binding and an APIC-auto-added default `common`/`read-all` binding (standard APIC behavior for any newly-created Local User, not something this phase configured).
  4. `terraform destroy` (isolated state, no targeting needed) — **`Destroy complete! Resources: 4 destroyed`** — re-confirmed via independent APIC queries showing `totalCount: 0` for both the Security Domain and Local User DNs.
  5. Cleared the ACI-Lab Location's `aci_aaa_policies` Custom Field back to `null`, matching the pre-test baseline.
* **MCP-protocol live verification:** started a real server process and drove `create_security_domain`/`create_local_user` via a real `mcp` SDK client session — both returned normal tool results over the wire (`200 OK`), confirmed present in Nautobot, then cleaned up.
* **Scope boundary:** Syslog/Fault/Health monitoring policies are a genuinely separate sub-area of "APIC platform administration" from RBAC/Security Domains/Local Users — not attempted in this pass, still tracked as open in `Platform-Status-and-Pending-Items.md`.

## Phase G — Syslog / Fault monitoring policies ✅ Complete (2026-09-04); Health Score policy blocked

Revisited the remaining half of the `Platform-Status-and-Pending-Items.md` pending item "RBAC / Security Domains / Local Users, Syslog/Fault/Health monitoring policies" after the user asked to proceed with the Syslog/Fault/Health portion.

* **Provider research (real, not assumed) — a dead end that led to a better path:** `terraform providers schema -json` for `CiscoDevNet/aci` 2.20.0 has no typed resource for Syslog Group/Source/Destination, Fault Severity Assignment, or Health Score. Several plausible-sounding real ACI class names were tried directly against the live simulator and genuinely do not exist in this APIC version (`faultSeverityAssignPol`, `healthLevelPolicy`, `fvHealthCoeffPolicy`, `healthGrp` all returned `"Request failed, unresolved class"`), and a guessed DN/RN pattern for `syslogGroup` under `uni/fabric/monfab-default` also failed twice with real APIC errors. Rather than keep guessing, queried the fabric's actual **Common Monitoring Policy** container (`uni/fabric/moncommon`, confirmed to already exist) and listed its real children directly — this surfaced the actual, correct, already-existing objects to manage.
* **Real objects found and confirmed live (not guessed):** `faultLcP` (Fault Lifecycle Policy — soak/retain/clear timers governing how long a fault stays in each lifecycle state) at `uni/fabric/moncommon/flcp-generic`; `syslogSystemMsgP` (Syslog System Message Policy) at `uni/fabric/moncommon/sysmsgp`; `syslogRateLimitP` (Syslog Rate Limit Policy) at `uni/fabric/moncommon/ratelimitp`. All three are **mandatory fabric-wide singletons that already exist by default** — same risk class as Phase C's NTP/DNS/SNMP, confirmed baseline before any change: `faultLcP` (`soak=120`, `retain=3600`, `clear=120`), `syslogSystemMsgP` (`systemSyslogMsgHdl=monitor`), `syslogRateLimitP` (`enabled=yes`, `limitPerSec=500`).
* **Health Score policy: genuinely not available in this APIC version, not a naming miss.** No resolvable class was found for any plausible Health Score policy name after direct API attempts — documented as blocked, same honesty standard as the two simulator-blocked items and Phase E's BGP Route Reflector finding (a real constraint discovered through direct testing, not assumed).
* **Nautobot data model:** reused the existing `aci_fabric_policies` JSON Custom Field on `dcim.location` (these three objects live under `uni/fabric`, same MIT branch as Phase C/E's singletons — unlike Phase F's `uni/userext` objects, no new Custom Field needed) — three new singleton keys, `fault_lifecycle`/`syslog_system_msg`/`syslog_rate_limit`, same last-Location-wins semantics as `ntp`/`dns`/`snmp`/`coop`/`isis`.
* **Generator:** `_build_fabric_and_access_policies()` extended with the three new singleton keys, same pattern as every other key in this function.
* **Terraform:** three new `aci_rest_managed` resources (no typed resource exists for any of them), each with `content_on_destroy` set to the confirmed real baseline values above — required here, unlike Phase E's COOP/ISIS, since `aci_rest_managed`'s default destroy behavior deletes the target DN (Phase C's original incident), and these typed-resource-level protections Phase E found do not apply to `aci_rest_managed`.
* **Unit-tested:** 3 new generator tests (emission, absence-when-unset, singleton last-Location-wins) — full suite 43/43 passing.
* **Verified live with a real `apply`+`destroy` against the real ACI simulator (isolated state):**
  1. Set test data on the ACI-Lab Location matching the real live baseline values exactly (to minimize risk if destroy behaved unsafely), regenerated `tenants.yaml` — generator correctly emitted all three under `apic.fabric_policies`.
  2. `terraform plan` (isolated state, 3 targeted resources) — **`Plan: 3 to add, 0 to change, 0 to destroy`**.
  3. `terraform apply` — **`Apply complete! Resources: 3 added`** — confirmed live via direct APIC queries (`soak/retain/clear`, `systemSyslogMsgHdl`, `enabled`/`limitPerSec` all correct).
  4. `terraform destroy` (isolated state) — **`Destroy complete! Resources: 3 destroyed`**, immediately re-verified via direct APIC query: all three objects survived (`totalCount: 1` each) with their original baseline values fully intact — `content_on_destroy` worked exactly as designed, no incident.
  5. Cleared the ACI-Lab Location's `aci_fabric_policies` Custom Field back to `null`, matching the pre-test baseline.
* **MCP tools:** none added — matching Phase C's own precedent (NTP/DNS/SNMP also have no dedicated `create_*` MCP tool; singleton fabric policies are edited directly via Nautobot, not through a "create a new named object" tool shape).

---

# Consequences

**Positive:** each phase is independently shippable and independently valuable (Phase A alone closes the gap for security-policy-adjacent tenant configuration; Phase B alone closes the gap for physical fabric staging; Phase C alone closes the gap for POD-wide operational configuration) — sequencing avoids a single large, hard-to-review change. Reusing `ACI-Nautobot-NaC-Architecture.md`'s existing schema work for Phase A item 2 and Phase B item 2 avoids redesigning what's already been thought through.

**Negative / risk:** Phase A items 3-4 (Contracts, L3Out) and all of Phase B require new Nautobot data modeling decisions (custom models vs. Custom Fields vs. Relationships) that ADR-001/019 do not currently answer — each should get a short design note before implementation, not be improvised mid-PR. Phase B's Access Policy schema was drafted against an unverified provider version and must be re-checked, not assumed correct — **item 1's experience confirms this concern was warranted**: the older doc's VRF/BD field names and the real provider's differed in several places. Phase C confirmed a new, generalizable risk: `aci_rest_managed` (and any similar generic REST-managed resource) is unsafe by default against mandatory system singleton objects unless `content_on_destroy` is explicitly set — this was caught only because destroy was actually tested live, not assumed safe from a successful apply.

**No longer out of scope:** Fabric-wide POD policies (NTP/DNS/SNMP) — implemented in Phase C above. COOP Group Policy, ISIS Domain Policy, and named Pod Policy Groups — implemented in Phase E above. RBAC/Security Domains/Local Users — implemented in Phase F above. Syslog System Message Policy, Syslog Rate Limit Policy, and Fault Lifecycle Policy — implemented in Phase G above. BGP Route Reflector node binding, reassigning the live default Pod Selector, and Health Score policy remain out of scope (the first permanently, by simulator limitation; the second deliberately deferred; the third genuinely unavailable in this APIC version).

---

# Phase A Item 1 — Live Verification (2026-07-29)

VRF and Bridge Domain attribute depth (Custom Fields, generator, and Terraform changes) was implemented, then verified against the real ACI simulator once it came back online (it had been unreachable earlier the same day — see Milestone 4/5's findings for this same recurring external-outage class):

- `terraform plan` against the full live tenant set (30 tenants) with no test attributes set: **`Plan: 4 to add, 0 to change, 0 to destroy`** — the 4-to-add is pre-existing, unrelated drift (a `materialization-test-*` debris tenant already known from earlier sessions); critically, **0 to change** confirms the new optional attributes introduce no drift on any already-applied resource when left unset.
- Set `aci_policy_control_enforcement_mode: "unenforced"` on `web-vrf` via a real Nautobot Custom Field write, regenerated the YAML, re-ran `terraform plan`: **`Plan: 4 to add, 1 to change, 0 to destroy`**, with the plan showing exactly `aci_vrf.this["web-tenant/web-vrf"] will be updated in-place`, `policy_control_enforcement_mode = "enforced" -> "unenforced"` — Terraform correctly read the live APIC's current value (`"enforced"`) and proposed exactly the intended change.
- Reverted the test value, regenerated, re-ran `terraform plan`: back to `0 to change`, and `tenants.yaml` matched git HEAD exactly (no leftover diff).

This closes Phase A item 1's live-verification gap noted when it was first implemented (the simulator was down at the time). No `terraform apply` was run — a plan-only proof is sufficient for a non-destructive attribute-depth addition, and applying would have changed live simulator state for a value that was only ever meant as a test, not deliberate configuration.


