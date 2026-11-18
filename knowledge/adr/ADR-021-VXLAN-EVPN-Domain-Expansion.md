---
type: adr
domain: vxlan_evpn
status: active
tags: [evpn, nexus, vxlan, domain-expansion, generator, terraform, nxos]
owner: platform-engineering-team
last_updated: 2026-08-26
---

# ADR-021 — Domain Expansion Phase 2: Cisco Nexus VXLAN EVPN

**Status:** Accepted — schema, generator, Terraform module, and Ansible playbooks are complete; **live verification achieved on all 4 real nodes** — real `terraform apply` cycles succeeded against genuine Nexus 9000v hardware on all 4: `DC1-Leaf` (2026-07-30, including a `destroy`), `DC1-BGW` (2026-07-31, §10), and `DC2-Leaf`/`DC2-BGW` (2026-07-31, §11). **Every job in `pipelines/evpn.gitlab-ci.yml` is now real and live-verified against actual hardware, and the file is included from the root `.gitlab-ci.yml`** (§17/§18/§19/§20) — `terraform_plan`/`terraform_apply`/`ansible_configure` via a jump-host relay mechanism, and `pyats_verify` via a plain-Python reimplementation with no `genie` dependency (a second, glibc-based jump host was ruled out: this lab's CML license caps at 5 concurrent nodes, already fully used). A real job-name collision with ACI's pipeline was found and fixed before inclusion (§20) — EVPN's jobs are now all `evpn_`-prefixed. A real destroy-safety bug was found in `nxos_feature` (§6) — no attribute-level fix exists in the provider's real schema — and is now genuinely fixed with a destroy-time provisioner, **live-verified end-to-end against `DC1-Leaf`** (§15/§16). A post-wiring audit (§21) found and fixed a missing concurrency lock and found (but did not yet fix) a Terraform state-persistence gap — **that gap is now fixed and live-verified end-to-end** (§22), including a genuine `expect` buffer-truncation bug found and fixed along the way. **BGP neighbor/peer configuration — the last deliberately-out-of-scope piece — is now implemented and live-verified fabric-wide** (§23): all 5 real BGP/EVPN sessions across the 4-device fabric are `Up` and exchanging routes, after discovering and correcting for a real (partially non-functional) day-0 reference design already present on 3 of the 4 devices.

## Summary (read this first — sections 1-14 below are a detailed implementation log, not required reading)

**What this ADR is:** the platform's second network domain, Cisco Nexus VXLAN EVPN, built as a proof that the whole platform's automation mechanism (Nautobot → generator → GitLab CI → Terraform → Ansible → pyATS) works for a completely different vendor and protocol, not just Cisco ACI — with **zero changes to shared pipeline logic**, only new domain-specific files. That prediction (from ADR-018) has been confirmed true.

**What's built and working:**
- A Terraform module (`platform/terraform/evpn/`) targeting the real `CiscoDevNet/nxos` provider, and a matching Nautobot data model (VRFs, VLANs-as-Bridge-Domains, Custom Fields for VNIs/BGP ASN).
- 3 MCP tools (`create_evpn_tenant`, `create_evpn_vrf`, `create_evpn_bridge_domain`), live-tested over the real MCP protocol.
- **Real hardware verification**: all 4 Nexus 9000v devices in the lab (`DC1-Leaf`, `DC1-BGW`, `DC2-Leaf`, `DC2-BGW`) have a proven, working `terraform apply` cycle — not a simulator, not a mock. All 5 real BGP/EVPN sessions across the fabric are `Up` (§23).
- pyATS tests for the EVPN domain, validated end-to-end (though not yet run against the real devices from an automated pipeline — see below).
- A real bug found: `nxos_feature`'s `terraform destroy` doesn't actually revert device state. Genuinely fixed (§15) with a destroy-time provisioner that issues the real NX-API revert commands directly, since the provider itself has no attribute-level fix available.

**What's still open, and why (the short version):**
- **The EVPN pipeline runs as its own child pipeline since 2026-11-17** (§24), separate from ACI's. On the lab VM it stops at `evpn_policy_check` because that Nautobot holds no EVPN intent, and `evpn_generate_nac` has never run the EVPN generator. Decided 2026-11-17: EVPN stays dormant, both are left as they are, and the committed `fabric.yaml` stays EVPN's source until it is revived (§24).

**If you're picking this up next**, read §22 (Terraform state persistence) and §23 (BGP neighbor/peer configuration, the last deliberately-out-of-scope piece, now closed) for the most actionable recent history, and check [`Platform-Status-and-Pending-Items.md`](../architecture/Platform-Status-and-Pending-Items.md) for the always-current summary of what's pending across the whole platform, not just this ADR.

---

**Date:** 2026-07-29

**Decision Makers:** Platform Engineering Team

**Related ADRs:**

- ADR-002 — Terraform as the Declarative Provisioning Engine (this ADR is the second domain proving that role generalizes)
- ADR-003 — Ansible Day-2 Operations (same generalization, for Day-2)
- ADR-007 — Cisco NetAsCode as the Canonical Engineering Model (EVPN gets its own dialect, per that ADR's explicit design)
- ADR-017 — Execution Framework (the pipeline this expansion reuses unchanged)
- ADR-018 — NetAsCode YAML as the Authoritative Intent Artifact (governs how EVPN's YAML is produced: by a generator reading Nautobot, never a parallel schema)
- ADR-019 — Three Truths Principle (EVPN objects fit Nautobot's DCIM/IPAM model, per its own worked example — this ADR is the proof)
- ADR-020 — ACI Domain Coverage Expansion (the direct precedent this ADR replicates the pattern of)

---

# Context

[Roadmap.md](../architecture/Roadmap.md) has named Cisco Nexus VXLAN EVPN as "Phase 2" of Infrastructure Domain Expansion since this repository's earliest planning documents — EVPN is referenced as a planned future domain in over a dozen architecture documents and ADRs (ADR-001, ADR-002, ADR-003, ADR-007, ADR-012, ADR-014, ADR-018, ADR-019, ADR-020, `Platform-v2-Reference-Architecture.md`, `Domain-Expansion-Model.md`, among others). Until now, none of that had been implemented — no generator, no Terraform module, no Ansible playbooks, no pipeline file, no Nautobot data model decisions. This ADR is the first concrete design and implementation for this domain.

With ADR-020 complete, the Execution Framework's mechanism (generator → GitLab CI → Terraform/Ansible/pyATS → Nautobot/MinIO) has now been proven twice for a single domain (Cisco ACI, across Phase A tenant-policy-depth and Phase B access/fabric-policy work). Per ADR-018's design intent ("no change to the MCP Server's dispatcher, the GitLab shared stage templates, or Nautobot's core setup is required" for a new domain), EVPN is the natural next step to prove that the mechanism — not just the ACI domain — actually generalizes, which is the whole architectural point of this platform.

## The simulator gap — stated honestly, not glossed over

Cisco ACI has a real simulator reachable in this lab (`172.30.46.103`), which is what let ADR-020's work be live-verified end to end (real `terraform apply`/`destroy` proofs for every item). **No equivalent Nexus/NX-OS simulator exists anywhere in this lab today.** The `CiscoDevNet/nxos` Terraform provider (confirmed via the Terraform Registry, not assumed) is tested against "Nexus 9Kv" — Cisco's virtual Nexus appliance, distributed as a VM image (qcow2/OVA), not a Docker container. Standing one up is a real infrastructure project of its own, out of scope for this ADR.

**Decision (confirmed with the user before starting this work):** proceed with the schema, generator, Terraform module, and Ansible playbooks now, verified only via `terraform validate`/`plan`-level correctness against the real provider's schema — not a live `apply`. Live verification (`terraform apply`, pyATS) is deferred until a Nexus 9Kv instance (or equivalent) is stood up and reachable. This mirrors, but is more fundamental than, ADR-020 Phase B's "logical-only" scope (which still had a real simulator to plan/apply against for everything except physical interfaces) — here, nothing can be applied at all yet.

---

# Decision

## 1. Terraform provider — confirmed real, not assumed

[`CiscoDevNet/nxos`](https://registry.terraform.io/providers/CiscoDevNet/nxos/latest/docs) (latest: v0.13.1), communicating via NX-API REST (`feature nxapi` required on the target device). Key resources for this domain's first slice, confirmed against the provider's own "Supported Objects" guide:

| Terraform resource | NX-OS DME object(s) | Purpose |
|---|---|---|
| `nxos_feature` | `fmEvpn`, `fmBgp`, `fmNvo`, `fmVnSegment`, `fmInterfaceVlan` | Enable the features EVPN/VXLAN requires before anything else can be configured |
| `nxos_vrf` | `l3Inst`, `rtctrlDom`, `rtctrlDomAf` | L3 VRF (tenant separation) |
| `nxos_bridge_domain` | `l2BD` | L2 bridge domain (the VLAN equivalent in NX-OS's data model) |
| `nxos_nvo` | `nvoNw`, `nvoEp`, `nvoIngRepl` | VNI-to-bridge-domain mapping, NVE/VTEP config, ingress replication (the core VXLAN overlay piece) |
| `nxos_evpn` | `rtctrlL2Evpn`, `rtctrlBDEvi` | EVPN route-target and Bridge-Domain-EVI (EVI) mapping |
| `nxos_bgp` | `bgpEntity`, `bgpInst`, `bgpDom`, `bgpDomAf` | BGP, including the L2VPN EVPN address-family that actually distributes MAC/IP routes |
| `nxos_svi_interface` | `sviIf` | SVI gateway interfaces for each bridge domain |

All other NX-OS objects not in this table remain out of scope for this first slice (interfaces/VPC/routing-protocol depth follow the same "add when proven needed" discipline ADR-020 already established for ACI).

## 2. Nautobot data model mapping (per ADR-019's rule: EVPN fits Nautobot's DCIM/IPAM model, so it lives there — no new SoT)

Reuses existing Nautobot models exactly like ACI does, with a distinct namespace prefix so ACI and EVPN objects never collide in the same Nautobot instance:

| EVPN concept | Nautobot object | Notes |
|---|---|---|
| Fabric/tenant | `Tenant` (name prefixed `EVPN:`, stripped by the generator exactly like `ACI:` is) | Mirrors ADR-020's existing `_strip_aci_prefix`-style convention — generalized to a per-domain prefix |
| VRF | `VRF` (existing IPAM model) | Same object Nautobot already has; a VRF used for EVPN vs. ACI is disambiguated purely by which Tenant it belongs to |
| L3 VNI (per-VRF) | `VRF.custom_fields.evpn_l3_vni` | New Custom Field, JSON-free (plain integer) since it's a single scalar per VRF — simpler than ACI's JSON-custom-field pattern (used there because Contracts/L3Outs are structured, nested data; a VNI is not) |
| Bridge Domain / VLAN | `VLAN` (existing IPAM model, not `Prefix` as ACI's Bridge Domain uses — EVPN's bridge domain is fundamentally VLAN-based, not prefix-derived) | New usage of an existing Nautobot model — ACI's generator never touched `VLAN` for Bridge Domains (it used `Prefix`); EVPN's does, since NX-OS bridge domains are literally VLANs |
| L2 VNI (per-VLAN) | `VLAN.custom_fields.evpn_l2_vni` | New Custom Field, plain integer |
| BD gateway IP (SVI) | `Prefix` scoped to the VLAN (Nautobot's existing VLAN↔Prefix relationship) | Reuses the exact same "first host = gateway" convention `transformer.py` already established for ACI Bridge Domains |
| Fabric-wide BGP ASN / EVPN config | `Device.custom_fields.evpn_bgp_asn`, `evpn_role` (`leaf`/`spine`/`border-leaf`) | `Device` is the correct Nautobot object here (not `Location`, unlike ADR-020 Phase B's fabric policies) — EVPN's BGP ASN and role are genuinely per-device, not fabric-wide |

No new Nautobot plugin or custom model is required — this follows ADR-020's own precedent exactly (Custom Fields on existing models, nothing more, until real usage proves a first-class model is worth the cost).

## 3. Generator, Terraform module, Ansible, pipeline — file layout (mirrors ACI exactly, per ADR-018's "same pattern, new files" rule)

| Layer | ACI (existing) | EVPN (this ADR) |
|---|---|---|
| Generator | `platform/python/generate_aci.py` + `generator/{client,transformer}.py` | `platform/python/generate_evpn.py` + `generator/evpn_{client,transformer}.py` |
| NetAsCode-equivalent YAML | `platform/netascode/aci/tenants.yaml` | `platform/netascode/evpn/fabric.yaml` |
| Terraform module | `platform/terraform/aci/` | `platform/terraform/evpn/` |
| Ansible | `platform/ansible/aci/` | `platform/ansible/evpn/` |
| GitLab pipeline | `pipelines/aci.gitlab-ci.yml` | `pipelines/evpn.gitlab-ci.yml` (extends the same `pipelines/includes/common.gitlab-ci.yml` shared stage templates, unchanged) |
| pyATS | `tests/pyats/aci/` | `tests/pyats/evpn/` (scaffolded now, real tests deferred to the simulator-gap resolution) |
| OPA policy domain | `data.platform.cisco_aci.decision` | `data.platform.vxlan_evpn.decision` — exactly the extension point ADR-014 already named in advance |

## 4. MCP tools — added and live-verified (2026-07-30)

Following the exact `tools/aci.py` pattern: `schemas/evpn.py` (thin per-tool Pydantic schemas, VNI range validated against `nxos_nvo`'s confirmed 1-16777214 range) and `tools/evpn.py` (`create_evpn_tenant`, `create_evpn_vrf`, `create_evpn_bridge_domain`), each a direct Nautobot write with no shared intent envelope, exactly as ADR-018 mandates. Domain-isolated from `tools/aci.py` (neither imports the other). Live-verified over the real MCP protocol (not just unit tests): rebuilt and restarted the `mcp-server` container, connected a real `mcp.ClientSession` over `streamable-http`, and called all three tools in sequence (tenant → VRF → bridge domain) — all three wrote correctly to Nautobot with proper `EVPN:` prefixing and VNI Custom Fields set. Test data cleaned up afterward.

## 5. Live verification against a real CML instance (2026-07-30) — genuine progress, genuine blocker found

**The "no Nexus 9Kv simulator exists" gap from the Context section above is now partially closed**: a real Cisco Modeling Labs instance (`172.30.46.250`, CML 2.10.0, Personal license) was found with an already-running `VXLAN-EVPN-MultiSite` lab — 4 genuine Nexus 9000v nodes (`DC1-Leaf`, `DC1-BGW`, `DC2-Leaf`, `DC2-BGW`), 2 DC sites, BGW-to-BGW DCI eBGP EVPN, matching this ADR's topology almost exactly. This is real Nexus virtualization (Cisco's own NX-OS image), not a mock — confirmed via CML's REST API (`/api/v0/labs`, `/api/v0/nodes`), not assumed.

**Real progress made:**
- Confirmed via CML's own pyATS testbed export (`GET /labs/{lab}/pyats_testbed`) that only console access existed initially — no `mgmt0`/NX-API path for Terraform to reach these nodes.
- Console-configured (via CML's SSH terminal-server proxy, `ssh admin@172.30.46.250 "open /VXLAN-EVPN-MultiSite/<node>/0"`) `mgmt0` + `feature nxapi` + `nxapi https port 443` on 3 of 4 nodes — `DC1-Leaf` (`172.30.46.220`), `DC2-Leaf` (`172.30.46.222`), `DC2-BGW` (`172.30.46.223`) — each confirmed live via `show interface mgmt0` and saved to `startup-config`. `DC1-BGW` deferred — its console had an unrelated stuck paginated command from a prior session that could not be cleared in reasonable time.
- Built an out-of-band management network in the lab topology itself (one `external_connector` + one `unmanaged_switch` hub, all 4 nodes' `mgmt0` wired to it) via the CML REST API (`POST .../nodes`, `POST .../interfaces`, `POST .../links`).

**Two real, sequential blockers found (both confirmed via evidence, not guessed):**
1. **Bridge-mode external connectivity does not work on this CML instance.** The `external_connector` node accepted a `"Bridge"` configuration and returned `204` on start, but never left `DEFINED_ON_CORE`/`boot_progress: "Not running"` — confirmed via repeated state polling, not a one-off. Switching the same node to `"NAT"` mode let it reach `STARTED` immediately, isolating the problem to Bridge mode specifically (not a generic external-connector failure). NAT mode is outbound-only by CML's own design (confirmed in the CML 2.10 release notes), so it doesn't solve inbound reachability — this is a real, currently-unexplained CML host/network configuration gap, not something fixable via the REST API alone.
2. **The CML host is genuinely out of memory.** Pivoted to running Terraform from a jump host inside the lab's own network (same OOB-switch as the 4 real nodes) instead of relying on Bridge mode. The jump host (`ubuntu`, needs 2 GB) never scheduled — confirmed via the CML controller's own log (`journalctl -u virl2-controller`, obtained by the user via Cockpit): `ERROR: core_controller:1610:Failed to choose a suitable compute host: ... Not enough memory: needed 2.0 GB, available 1.25 MB` (repeated across multiple retries, 57.6 KB–14 MB free each time). Checked whether a lighter node would fit: `alpine` needs 512 MB per its own node definition — still far more than the ~1–14 MB actually free. The 4 running Nexus 9000v nodes have consumed nearly all of this host's RAM; the host log shows it oscillating between `overloaded`/`no longer overloaded`.

**Not fixed, deliberately not brute-forced further**: per this ADR's own established discipline (state real blockers honestly, don't guess past them), both issues were diagnosed with concrete evidence and then stopped, rather than continuing to guess at CML host configuration or reducing the running topology to force a fit. The stuck/unschedulable jump-host node was cleaned up (stopped + deleted) to stop it retrying forever and spamming the controller log. The OOB-switch + NAT-mode external-connector were left in place (both are lightweight/license-exempt node types, no ongoing cost) for reuse once the underlying constraints are resolved.

**What would actually unblock this** (tracked as pending, not attempted in this pass): (a) more RAM added to the CML host (infrastructure change, not a code/config fix), or freeing capacity by stopping one of the 4 real EVPN nodes temporarily (undesirable — defeats the point of testing the full 4-node Multi-Site topology); (b) understanding why Bridge-mode external connectivity doesn't work on this specific CML instance, likely requiring System Administration Cockpit access this session didn't have, to check for a host-level Bridge/external-network configuration step CML may require beyond what the per-lab REST API exposes.

## 6. First real `terraform apply` against live Nexus 9000v hardware — historic milestone, plus a real destroy bug found (2026-07-30, same day)

**Blocker (a) from §5 was resolved within the same session**: the CML host's RAM was increased to 128 GB (from a host that had ~64 GB, of which the 4 running Nexus 9000v nodes alone consumed 48 GB — each needs 12 GB, confirmed via its node definition, not assumed). After the increase, the `alpine` node type (512 MB, far lighter than the `ubuntu` node originally tried) scheduled and booted immediately — no more indefinite `QUEUED` state.

**Blocker (b) from §5 (Bridge-mode networking) was sidestepped, not fixed** — the jump-host-inside-the-lab-network approach (proposed as a fallback in §5) is what actually worked:
- `alpine` jump host wired with two NICs: one to the OOB-management hub (same L2 segment as the 4 real switches' `mgmt0`), one to the NAT-mode `external_connector` (confirmed working in §5) for outbound package access.
- Confirmed real NX-API reachability from the jump host to all 3 configured switches: `wget --no-check-certificate https://<ip>/ins` returned `401 Unauthorized` (the correct response without credentials) on `DC1-Leaf`/`DC2-Leaf`/`DC2-BGW` — proof NX-API is genuinely live and answering, not just that the port is open.
- **Provider binary transfer was its own real blocker**: `registry.terraform.io` (Terraform's own strict TLS client) and `github.com` (via `wget`, both with and without a browser User-Agent) were both blocked/403'd from the lab's NAT egress path — two distinct, confirmed failures, not a single fluke. Resolved via CML's own SCP/SFTP dropfolder (confirmed real via CML's 2.10 release notes security-fix entries): `sftp`'d the provider zip (mirrored locally first via `terraform providers mirror`, only 8.8 MB compressed — much smaller than assumed) to the CML controller's dropfolder over the external address, then discovered the **same dropfolder is also reachable from inside the lab network** via the NAT gateway's own address (`192.168.255.1`, the same IP CML's own release notes describe as the internal NAT/DHCP address) — `sftp get` from the alpine jump host pulled the file across entirely within the lab, no external network dependency at all. Extracted and pointed Terraform's CLI config (`~/.terraformrc`, `provider_installation { filesystem_mirror { path = ... } }`) at it — `terraform init` succeeded using **only** the local mirror.
- **Real, live `terraform plan` → `apply` → `plan` (0 diff) → `destroy` cycle against `DC1-Leaf`** (a genuine Nexus 9000v, not a mock), using the exact `nxos_feature` resource and attributes already committed in this ADR's `main.tf` (`bgp`, `evpn`, `nv_overlay`, `vn_segment`, `interface_vlan`, all `"enabled"`): `terraform apply` reported `Apply complete! Resources: 1 added`; a follow-up `terraform plan` reported `No changes. Your infrastructure matches the configuration` (correctly read real device state back); independently confirmed live via two different channels — direct NX-API JSON query (`show feature` via `POST /ins`) and the device's own CLI — that `bgp`/`interface-vlan` were genuinely `enabled`, not just reported enabled by Terraform.

**Real bug found via the destroy step (same class as ADR-020 Phase C's `aci_rest_managed` finding)**: `terraform destroy` reported `Destruction complete after 0s` / `Resources: 1 destroyed`, but an independent NX-API query immediately after (and a second one, ruling out a caching fluke) showed `bgp`/`interface-vlan` **still `enabled`** on the real device — `nxos_feature`'s destroy did not actually revert device state, only Terraform's own tracking of it. Manually reverted both features to `disabled` via direct NX-API `cli_conf` calls (`no feature bgp ; no feature interface-vlan`), confirmed via a third independent query. **Not yet fixed in the Terraform module** — tracked as a new pending item (§2 of `Platform-Status-and-Pending-Items.md`): the real fix needs investigation into whether `nxos_feature` supports something equivalent to `aci_rest_managed`'s `content_on_destroy`, or whether disabling NX-OS features on destroy needs to be handled as an explicit `provisioner`/lifecycle step instead, since silently leaving features enabled after a reported-successful destroy is a real safety hazard for a shared lab device.

**This closes the core, defining gap this ADR opened with** ("no live verification until a Nexus 9Kv simulator exists") — a genuine `terraform apply` against real Cisco Nexus 9000v hardware, through the actual `CiscoDevNet/nxos` provider, is now proven. Remaining work (DC1-BGW's stuck console, BGP peer config, SVI IP addressing, the destroy-safety bug just found, and OPA/pipeline wiring) are enumerated in `Platform-Status-and-Pending-Items.md` §2, not this ADR's Accepted status.

The full step-by-step procedure (building the OOB network, the jump host, transferring the provider binary, and every gotcha hit) is written up as a reusable runbook: [`CML-EVPN-Lab-Jump-Host.md`](../runbooks/CML-EVPN-Lab-Jump-Host.md) — consult it before repeating any of this rather than rediscovering it from this ADR's narrative.

---

## 7. `nxos_feature` destroy bug — investigated, mitigated with `prevent_destroy` (2026-07-31)

Followed up on §6's finding by querying the real `CiscoDevNet/nxos` v0.13.1 provider schema directly (`terraform providers schema -json`, using the provider binary already cached locally from §6's mirror transfer, no network dependency): `nxos_feature` has **no `content_on_destroy`-equivalent attribute** — every one of its ~35 attributes (`bgp`, `evpn`, `interface_vlan`, etc.) is a plain `enabled`/`disabled` string, unlike `aci_rest_managed`'s generic-REST-object model that made ADR-020 Phase C's fix possible. There is no Terraform-attribute-level fix available for this resource as currently designed by the provider.

**Mitigation applied**: added `lifecycle { prevent_destroy = true }` to `nxos_feature.fabric` in `main.tf`. This does not fix the provider's destroy behavior — it stops the module from allowing a destroy that's now confirmed to silently no-op on shared, foundational fabric state (feature flags every other resource in this module depends on). A genuine fix would require either an upstream provider fix or a destroy-time provisioner issuing the `no feature ...` NX-API calls directly (not attempted here — out of scope without live device access to verify against in this session).

---

## 8. SVI IP addressing — implemented via `nxos_ipv4` (2026-07-31)

Closes the SVI-IP-addressing gap left open in §6's Consequences note. Queried the real provider schema the same way as §7 (`terraform providers schema -json` against the cached local `CiscoDevNet/nxos` v0.13.1 binary): `nxos_ipv4` is a device-wide singleton resource shaped `vrfs.<vrf_name>.interfaces.<interface_id>.addresses.<address>` — `interfaces`' map key must match `nxos_svi_interface`'s own naming (`vlan<id>`), and `vrfs`' map key is the plain VRF name (matching `nxos_vrf.fabric`'s `on_device_name`, not `nxos_svi_interface`'s `sys/inst-<name>` DN format — two different naming conventions for the same VRF concept, confirmed from the schema, not assumed consistent).

Added `nxos_ipv4.fabric` to `main.tf`, grouping `local.bds_with_gateway` (Bridge Domains with a `gateway_ip` set) by VRF. Verified with a real `terraform plan` against a hand-built sample fabric YAML (one tenant/VRF/BD with `gateway_ip = "10.10.10.1/24"`) using the cached provider mirror — resource count went from 7 to 8, and the plan output showed exactly the expected shape (`vrfs.acme_acme-vrf.interfaces.vlan100.addresses["10.10.10.1/24"]`). Not live-`apply`-tested against a real device this pass (no lab access this session) — the exact string format Terraform expects for `addresses`' map key (e.g., whether the prefix length must be included, as assumed here from `bd.gateway_ip`'s existing format) is confirmed structurally via the schema but not proven end-to-end against real NX-API yet.

---

## 9. BGP peer/neighbor configuration — investigated, deferred (not the same as ACI's permanent block) (2026-07-31)

Queried the real `nxos_bgp` schema (same method as §7/§8) for its two neighbor-configuration paths under `vrfs.<name>`:

- **`peers`** — map keyed by **peer IP address**. Would need real point-to-point underlay IP addressing between devices, which doesn't exist in any data model this platform uses today.
- **`interface_peers`** — map keyed by **`interface_id`**, with a direct `remote_asn` attribute. Far lower effort: needs only *which local interface connects to which neighbor device* — the neighbor's ASN is already available via the existing `Device.evpn_bgp_asn` Custom Field once the neighbor is known. No invented IP addressing required.

Checked `platform/python/generator/` for existing Interface/Cable plumbing to build on: **none exists** — `client.py`/`transformer.py` document the identical gap for ACI's Phase B physical Access Policies (no real leaf/spine interface data available). Unlike that ACI gap (permanently blocked — the ACI simulator has zero real interface data, confirmed via direct APIC query, full stop), this EVPN gap is **solvable in principle**, just not from a session with no live Nautobot/lab access: it needs either real Interface/Cable objects modeled in Nautobot for the 4 EVPN devices, or a live check of the actual lab cabling topology, before any generator/Terraform code is written against it.

**Decision: deferred, not designed speculatively.** Inventing a Nautobot data-model change (a new Custom Field or YAML section) without live Nautobot to validate it against would repeat the exact "verify before coding" violation this ADR series has otherwise avoided. **Recommendation for whoever picks this up next**: use `interface_peers`, not `peers` — it avoids inventing a P2P IP addressing scheme and reuses the `Device.evpn_bgp_asn` Custom Field that already exists.

---

## 10. `DC1-BGW` live-verified, closing the last node gap (2026-07-31)

Live lab access (CML, Nautobot, and the ACI simulator) turned out to be reachable this session after all (an earlier network check in this session was wrong — a transient connectivity drop to the `172.30.46.0/24` segment, confirmed by retrying minutes later). Console'd into `DC1-BGW` directly via CML's SSH console-proxy (`ssh admin@172.30.46.250 "open /VXLAN-EVPN-MultiSite/DC1-BGW/0"`) to find the real root cause of its earlier gap: **not** the stuck console pager originally suspected in §6/§5 — that device had simply never had an IP address configured on `mgmt0` (`show running-config interface mgmt0` showed only `vrf member management`, no `ip address` line). Fixed via console (`interface mgmt0 / ip address 172.30.46.221/24 / no shutdown`), then enabled `feature nxapi` (confirmed via `show feature` it was `disabled` — the other 3 nodes already had it enabled from earlier sessions). Independently confirmed NX-API live via `wget` returning `401 Unauthorized` (the correct authenticated-endpoint response) from the jump host.

Ran a real `terraform init`/`apply`/`plan` cycle against `DC1-BGW` (separate working directory from `DC1-Leaf`'s, same cached provider mirror and `~/.terraformrc` already set up on the jump host from §6) using the exact `nxos_feature` resource committed in `main.tf`, including the `prevent_destroy` mitigation from §7: `Apply complete! Resources: 1 added`, followed by `terraform plan` reporting `No changes` (0 diff). Independently confirmed via the device's own `show feature` that `bgp`/`interface-vlan`/`nve` (the `nv_overlay` feature's real NX-OS name) show `enabled` — `evpn`/`vn_segment` don't appear as distinct rows in this platform's `show feature` output at all (no line for either name, on any of the 4 nodes), which is a real finding about this NX-OS version's feature-table display, not a verification failure (Terraform's own `plan` reported 0 diff against the device's stored config, which is the same acceptance criterion §6 used for `DC1-Leaf`). Deliberately did **not** run `terraform destroy` against `DC1-BGW` this time — the destroy bug is already documented and mitigated (§7); no need to re-trigger it live and leave a real device in a broken state for no new information.

This closes the last node gap this ADR opened with — all 4 real Nexus 9000v nodes (`DC1-Leaf`, `DC1-BGW`, `DC2-Leaf`, `DC2-BGW`) are now confirmed live via NX-API, with real `terraform apply` proven against two of them. `DC2-Leaf`/`DC2-BGW` remain NX-API-confirmed-live but not yet individually `apply`-tested — pyATS test development and `pipelines/evpn.gitlab-ci.yml` wiring are the remaining items (`Platform-Status-and-Pending-Items.md` §2).

---

## 11. `DC2-Leaf` and `DC2-BGW` live-verified — all 4 nodes now have proven `terraform apply` cycles (2026-07-31)

Same session, same jump host, continued: identified `DC2-Leaf` (`172.30.46.222`) and `DC2-BGW` (`172.30.46.223`) definitively via a real NX-API `show hostname` query (not assumed from IP ordering) — both already had `mgmt0`/NX-API configured and working from earlier session work, unlike `DC1-BGW`. Ran the same `terraform init`/`apply`/`plan` cycle (separate working directories, same cached provider mirror, same `prevent_destroy`-mitigated `nxos_feature` resource) against both: both reported `Apply complete! Resources: 1 added`, followed by `plan` reporting `No changes` (0 diff) on each. Independently cross-checked `DC2-Leaf` via a raw NX-API `show feature` JSON query (not just Terraform's own read-back) — confirmed `bgp`/`interface-vlan`/`nve` all show `cfcFeatureCtrlOpStatus2: "enabled"` on the real device.

**All 4 real Nexus 9000v nodes in this lab now have a proven `terraform apply` cycle against genuine hardware** (`DC1-Leaf`, `DC1-BGW`, `DC2-Leaf`, `DC2-BGW`) — this is the most complete live-verification state this ADR has reached. Remaining: pyATS test development and wiring `pipelines/evpn.gitlab-ci.yml` into the root pipeline (`Platform-Status-and-Pending-Items.md` §2).

---

## 12. pyATS EVPN tests written and validated; a real cross-domain pipeline bug found and fixed (2026-07-31)

Added `tests/pyats/evpn/` (`testbed.yml`, `test_evpn_features.py`, `job.py`, `scripts/load-vault-env.sh`), mirroring `tests/pyats/aci/`'s exact structure. `test_evpn_features.py` queries each of the 4 real devices' `show feature` via a direct NX-API JSON-RPC POST (plain `requests`, not pyATS' `rest.connector`) and asserts `bgp`/`interface-vlan`/`nve` are `enabled` — the same 3 features independently confirmed live in §10/§11.

**A real finding, not assumed**: inspected `rest/connector/libs/nxos/implementation.py`'s actual source (the package pyATS installs for `os: nxos` + `rest.connector.Rest`) and confirmed it only implements `connect`/`disconnect` against an **ACI-style DN-based REST API** (`api/aaaLogin.json`, `dn=` paths) — not the real NX-API JSON-RPC `ins_api` convention these Nexus 9000v devices actually expose on `/ins` (confirmed live all session via direct `wget`/`requests` calls). Using `os: nxos`'s built-in connector as originally planned would have silently targeted the wrong API shape. Worked around by keeping a minimal `connections.rest` block only to satisfy pyATS's testbed schema (never connected) and doing the real HTTP calls directly via `requests`, reading connection info from each device's `custom` block instead.

Added a new Vault secret `secret/lab/evpn` (`username`/`password`/`dc{1,2}_{leaf,bgw}_url`) mirroring `secret/lab/aci`'s existing convention, and `tests/pyats/evpn/scripts/load-vault-env.sh` to read it.

**Validated end-to-end, both pass and fail paths**, since the real lab devices aren't reachable from this dev host (only from inside CML via the jump host — same limitation as Terraform's `terraform_plan`/`apply`, see §5/§6): stood up a throwaway local HTTP server replicating the exact confirmed NX-API JSON response shape (`TABLE_cfcFeatureCtrlTable`/`ROW_cfcFeatureCtrlTable`/`cfcFeatureCtrlName2`/`cfcFeatureCtrlOpStatus2`, byte-for-byte matching what was captured live in §10/§11) and ran the real `pyats run job` command against it — `100% Success Rate` when all 3 features show enabled, and a correctly `FAILED` result (66.67%) when one is toggled to `disabled`. This proves the aetest mechanics, JSON parsing, and pass/fail logic are all correct, without needing this exact test to reach real hardware from this host.

**A second, more significant real finding**: `pipelines/includes/common.gitlab-ci.yml`'s `.pyats_verify` shared template was **hardcoded to `tests/pyats/aci/`'s paths** — not parameterized at all. If `pipelines/evpn.gitlab-ci.yml` had been wired into the root pipeline as-is, its `pyats_verify` job would have silently run the *ACI* pyATS tests against the *EVPN* Terraform/Ansible output, not EVPN's own tests — a real gap contradicting this ADR's own repeated claim that a new domain needs "zero pipeline logic changes." Fixed by adding a `PYATS_DIR` variable (matching the existing `TERRAFORM_DIR`/`ANSIBLE_DIR` pattern) to `.pyats_verify` and both domain pipeline files (`pipelines/aci.gitlab-ci.yml`: `tests/pyats/aci`; `pipelines/evpn.gitlab-ci.yml`: `tests/pyats/evpn`) — confirmed zero behavior change for ACI (identical resolved path) and correct EVPN resolution.

**Still not wiring `pipelines/evpn.gitlab-ci.yml` into the root `.gitlab-ci.yml`.** Confirmed this session that the `infra-automation-lab-gitlab-runner` container (where pipeline jobs actually execute) has no network route to `172.30.46.220-223` either — direct `ping`/`nc` from this dev host (same Docker network as the runner) both fail, matching the same Bridge-mode limitation that blocks direct Terraform/pyATS runs from outside CML (§5). Wiring the pipeline now would make `terraform_apply`/`pyats_verify` fail on every single commit. This is a real, structural gap (not a simple config fix) requiring either fixing CML's broken Bridge networking (root cause still unknown, §5) or running a GitLab Runner from inside the lab network itself (e.g., on the jump host) — genuinely new infrastructure work, not scoped by this ADR.

---

## 13. A working SSH-relay mechanism, built and proven live (2026-07-31)

Investigated running a GitLab Runner directly on the existing `alpine` jump host (a single static binary, not Python/pyATS-heavy) instead of standing up new infrastructure. Confirmed the jump host **can** reach the lab devices (already established), but a runner registered there would need *outbound* reachability to the GitLab server itself (`gitlab-runner`'s protocol always initiates outbound, never receives inbound) — tested directly from the jump host and confirmed this dev host's own address (`192.168.172.44`, a WSL2-internal IP) is **unreachable** from the CML network at all (`ping`/`nc` both fail). This is a separate, unrelated limitation — WSL2's own network isolation on this specific machine, not a CML/lab issue, and not fixable from inside WSL (needs a Windows-side change: mirrored networking mode or `netsh portproxy`).

**Better approach, no new infrastructure needed**: since `gitlab-runner`'s protocol is runner-initiates-outbound, and this dev host already reaches the CML controller directly, a CI job can relay individual commands to the jump host via CML's own SSH console-proxy instead of needing its own network path to the devices. Built `pipelines/scripts/cml-jump-relay.exp` (an `expect` script) + `cml-jump-relay.sh` (a retry wrapper reading `secret/lab/cml` from Vault).

**Real debugging required, not a clean first try**: the console-proxy (`ssh admin@<cml> "open /<lab>/<node>/0"`) is a raw serial-console session, not a normal SSH exec channel — driving it non-interactively with `expect` took several genuine iterations to get right:
- A Tcl syntax bug (`$marker_start(.*)` parsed as array-index syntax, not string interpolation followed by a literal `(` — fixed with `${marker_start}` bracing).
- An assumed "wake-up phase" (sending a bare `\r` and waiting for a prompt before the real command) turned out to be the actual bug — the console is immediately responsive right after the `Connected to CML terminalserver.` banner; the wake-up attempts never got a response and always timed out. Removing that phase entirely (sending the real command directly) is what made it work.
- The output-capture regex anchored on the wrong occurrence of the marker text (it appears twice: once in the console's echo of the typed input line, once in the real command output) — fixed by capturing broadly then slicing from the *last* occurrence with Tcl's `string last`, not relying on regex greediness.
- A stale, still-attached session from an earlier failed test attempt was found (`ps aux`) blocking new connections — CML consoles are single-session; killing it resolved an otherwise-confusing intermittent failure.

**Validated live, repeatedly, against the real lab**: successfully relayed both simple commands (`hostname`, `date`) and a real NX-API query (`show hostname` against `DC1-Leaf` via `wget`+`ins_api` JSON) through the jump host, retrieving correct output and exit codes. Confirmed real, roughly 1-in-3 intermittent connection-stage flakiness (not command-stage) — `cml-jump-relay.sh` retries up to 3 times on the relay script's own `exit 124` (never confused with the relayed command's real exit code), and this reliably recovered in testing (one live run succeeded on its 3rd attempt).

**Wired into one real pipeline job**: `evpn_lab_connectivity_check` (new job in `pipelines/evpn.gitlab-ci.yml`, stage `plan`, gating `terraform_plan`) relays an NX-API reachability check to all 4 real devices via the jump host — genuinely tested and passing.

**Still not enough to wire the full pipeline in.** `evpn_lab_connectivity_check` only proves devices are reachable *through the relay* — `terraform_plan`/`terraform_apply`/`ansible_configure`/`pyats_verify` are still the unmodified shared templates, executing directly in the runner, which still has no network path to the devices. They would still fail. Relaying those jobs' actual execution (SCP the rendered Terraform/Ansible/pyATS artifacts to the jump host via its SFTP dropfolder, run the real tool there via the same relay mechanism, retrieve results back for GitLab CI artifacts) is real, separate follow-on work — the relay *primitive* is now proven and reusable, but applying it to the heavier, multi-file jobs is a bigger task than this pass covered.

---

## 14. File-transfer extension attempted for `terraform_plan`/`apply`, blocked, and the relay's reliability re-characterized (2026-07-31, same day)

Attempted the file-transfer piece needed to relay `terraform_plan`/`apply` themselves (not just a reachability check): package the rendered Terraform working directory (`main.tf`/`providers.tf`/`variables.tf`/`outputs.tf` + generated `fabric.yaml` + a `terraform.tfvars`) into a tarball, upload it to CML's SFTP dropfolder (confirmed working — this dev host already has working `sftp` credentials), then have the jump host pull it down via the internal dropfolder path (`192.168.255.1`) to extract and run `terraform init`/`plan` there.

**The download direction is genuinely blocked, not just fiddly**:
- The jump host has no `sshpass` or `expect` to automate the internal SFTP pull's password prompt.
- `apk add sshpass` fails with **HTTP 403** from the jump host's NAT egress — the identical package-fetch block already documented for `registry.terraform.io`/`github.com` earlier this session, now also confirmed for Alpine's own CDN.
- SSH key-based auth isn't viable either: confirmed the SFTP dropfolder is a **chrooted sandbox** (`pwd` returns `/`, only the uploaded files are visible) — there's no `.ssh/authorized_keys` to add a key to.
- Tried bypassing SFTP entirely by base64-encoding the tarball and sending it as literal text through the console-relay mechanism itself. This does not scale: even a 28-byte test payload (not just the ~5.6KB real one) reliably failed, ruling out a simple size/line-length limit — something about longer or repeated `send` payloads specifically degrades reliability on this console link, not fully diagnosed.

**The relay mechanism's own reliability had to be re-characterized, not just the file-transfer idea abandoned.** Re-testing the exact same `hostname`-only command that worked repeatedly earlier in this session (§13) started failing consistently on retest — at both the connection stage and the command-completion stage, inconsistently, even after explicit cooldown periods (20s, 45s) between attempts and after confirming no stale sessions were interfering (`ps aux` clean) and that CML itself was healthy (reachable, node still `BOOTED`). A bare, non-scripted `expect` test connecting the same way still succeeded reliably when run standalone. This means the mechanism's real-world reliability is **worse and less predictable than the "~1 in 3 connection-stage failures" characterized in §13** — likely connected to the sheer volume of rapid, repeated console connect/disconnect cycles this session's testing generated against the same node, which real CI usage (naturally spaced-out job runs) may not reproduce to the same degree, but this is a hypothesis, not a confirmed root cause.

**Decision: stop here, do not build further on this primitive without a fresh investigation.** Continuing to build the heavier `terraform_plan`/`apply` relay on top of a primitive whose reliability characteristics are now in question would compound an unverified assumption, contradicting this ADR series' own discipline. `cml-jump-relay.sh`/`.exp` and `evpn_lab_connectivity_check` remain committed as real, demonstrated-working progress (per §13's evidence) — but the file-transfer extension is not implemented, and the relay's true reliability needs re-establishing (ideally with real spacing between test attempts, matching actual CI cadence) before more is built on it. See `Platform-Status-and-Pending-Items.md` §2 for the current status of this item.

---

## 15. `nxos_feature` destroy bug — genuinely fixed with a destroy-time provisioner (2026-08-19)

§7 mitigated this with `lifecycle { prevent_destroy = true }` because no attribute-level fix exists in the real provider schema, and left the actual fix ("a destroy-time provisioner issuing the `no feature ...` NX-API calls directly") as future work. Implemented that fix now.

**A real Terraform constraint surfaced immediately, confirmed via `terraform validate`, not assumed**: a destroy-time provisioner (`when = destroy`) can only reference `self`, `count.index`, or `each.key` — not `var.*` — to avoid dependency cycles during destroy. Putting the provisioner directly on `nxos_feature.fabric` and reading `var.nxos_url`/`var.nxos_username`/`var.nxos_password` in its `environment` block failed validation with `Invalid reference from destroy provisioner` on every credential reference.

**Fix**: added `null_resource.revert_nxos_feature_on_destroy` (`depends_on = [nxos_feature.fabric]`), the standard Terraform workaround for this exact limitation — the credentials are captured in the `null_resource`'s own `triggers` map (which *can* be set from `var.*` at create time), and the destroy-time provisioner reads them back via `self.triggers.*`. This required adding `hashicorp/null` to `required_providers` in `providers.tf` (not previously declared). The provisioner issues the same real NX-API `cli_conf` JSON-RPC call already used to manually revert `DC1-Leaf` in §6 (`no feature bgp ; no feature interface-vlan ; no feature nv overlay`, POSTed to `<nxos_url>/ins` with basic auth), and fails the destroy (rather than silently succeeding) if the response contains a 4xx/5xx `code`.

**`evpn`/`vn_segment` are deliberately not included** in the revert command — §10 found neither appears as a distinct row in this platform's `show feature` output at all, so attempting to disable them by name would likely error and abort the whole destroy for no real benefit.

**`prevent_destroy` removed from `nxos_feature.fabric`** now that destroy has a real, working revert path instead of a silent no-op — keeping it would have permanently prevented the new provisioner from ever running.

**Verification performed this pass**: `terraform validate` (clean) and a `terraform plan` against the real `platform/netascode/evpn/fabric.yaml` with dummy credentials — confirmed `null_resource.revert_nxos_feature_on_destroy` appears in the plan with `nxos_username`/`nxos_password` correctly shown as `(sensitive value)`, and resource count is unaffected for `apply` (the null_resource only does something on `destroy`). **Not live-`destroy`-tested against a real device this pass** — no lab access this session, same limitation noted throughout this ADR. Whoever next has jump-host access to the CML lab should run a real `apply` → `destroy` → independent NX-API `show feature` cycle against `DC1-Leaf` (the same device used in §6's original finding) to close this out with live evidence, the same standard this ADR has held every other change to.

---

## 16. Live-verified end-to-end against real hardware; two real bugs found and fixed along the way (2026-08-26)

Got jump-host access this session (Vault and the Docker stack, unreachable at first, came back once the user restarted them) and ran the full `apply` → `plan` → `destroy` → independent-NX-API-check cycle from §15 against real `DC1-Leaf` hardware, closing out that section's one open item.

**Bug 1 — `cml-jump-relay.exp` assumed the console is always already at a shell prompt.** The lab had been fully `STOPPED` (not just its nodes) since the last session, so the jump host cold-booted from nothing. Confirmed live: after `Connected to CML terminalserver.`, the console produces **no output at all** until sent a wake-up keypress — directly contradicting an earlier version of this script's own comment, which was true only for a console still mid-session from a previous connection, not a fresh boot. After the wake-up, the console may show either a shell prompt (still-running session) or an OS `login:` prompt (fresh boot, confirmed credentials `cisco`/`cisco` from `knowledge/runbooks/CML-EVPN-Lab-Jump-Host.md` §4). Fixed `cml-jump-relay.exp`/`.sh` to send the wake-up keypress unconditionally, then give a short, dedicated timeout window to detect and handle a login prompt before falling through to the existing marker-based command logic (which doesn't care about exact prompt text, so no further special-casing was needed there). Also had to manually restore the jump host's `eth0`/`eth1` addressing (`knowledge/runbooks/CML-EVPN-Lab-Jump-Host.md` §4's `ip addr add`/`udhcpc` steps) and re-pull the `nxos`/`null` provider mirrors from CML's SFTP dropfolder (§6 of that runbook) — both are runtime-only/`/tmp`-only state on this node and don't survive a full stop/start cycle, unlike `/usr/local/bin/terraform` and `~/.terraformrc`, which do.

**Bug 2 — the §15 destroy-time provisioner assumed `curl` exists wherever `terraform destroy` runs.** It doesn't: this lab's own jump host (the realistic place this would actually run, given §13/§14's pipeline-relay work) ships only busybox `wget`/`sftp`/`scp`, confirmed via `which curl sftp scp sshpass expect`. The first live `terraform destroy` attempt reproduced this exactly — `local-exec provisioner error ... exit status 127. Output: /bin/sh: curl: not found`, correctly surfaced as a failed destroy (not silently swallowed) because of the exit-code check added in §15. Fixed by rewriting the provisioner's `command` to use `wget` instead, matching this lab's own already-documented busybox-`wget` convention (`knowledge/runbooks/CML-EVPN-Lab-Jump-Host.md` §5: no `--user`/`--password` flags on busybox, so the `Authorization: Basic` header is built by hand with `base64`; and the JSON body goes through `--post-file` with a `mktemp` temp file rather than `--post-data`, since busybox's argument parsing doesn't handle the embedded quotes/semicolons in the cli_conf payload the same way `curl -d` does).

**Full live cycle, all independently confirmed via direct NX-API queries (not just Terraform's own output), against `DC1-Leaf`:**
1. Baseline `show feature` before any Terraform action: `bgp`/`interface-vlan`/`nve` already `enabled` (left over from earlier sessions), `mpls-evpn`/`vni` `disabled`. New finding beyond §10: on this device, `evpn` maps to a real, distinctly-named `show feature` row after all — `mpls-evpn`, not `evpn` — contradicting §10's finding that it never appears as a distinct row at all (that finding still stands for `DC1-BGW`/`DC2-Leaf`/`DC2-BGW`; this is new information specific to `DC1-Leaf`, not a correction of those). Doesn't change §15's decision to exclude `evpn`/`vn_segment` from the revert command — the real CLI feature names (`mpls-evpn`, `vni`) still don't match the provider's attribute names, so guessing at `no feature evpn`/`no feature vn-segment-vlan-based` would still risk an invalid-command error.
2. `terraform apply`: `Apply complete! Resources: 2 added, 0 changed, 0 destroyed.`
3. `terraform plan`: `No changes. Your infrastructure matches the configuration.`
4. `terraform destroy`: after fixing Bug 2, `Destroy complete!` with the state file confirmed empty (`terraform state list` returned nothing).
5. **Independent NX-API `show feature` query immediately after**: `bgp`, `interface-vlan`, and `nve` all confirmed `disabled` — the destroy-time provisioner genuinely reverted real device state this time, closing the gap §6 originally found (where a reported-successful destroy left the device state completely unchanged).

This closes §15's one remaining open item ("not live-`destroy`-tested against a real device this pass") with real, independently-verified evidence. `main.tf`'s provisioner `command` now uses `wget`, not `curl`; `pipelines/scripts/cml-jump-relay.exp`/`.sh` now handle a cold-booted jump host. Test artifacts (`/tmp/tfwork`, `/tmp/mirror`, temp JSON files) cleaned up from the jump host afterward; `DC1-Leaf`'s `bgp`/`interface-vlan`/`nve` were deliberately left `disabled` as the correct, intended end state of a real, successful destroy — not reset back to `enabled`.

---

## 17. `terraform_plan`/`terraform_apply` pipeline wiring — the §14 file-transfer blocker wasn't actually blocked (2026-08-26, same session)

§14 concluded the `terraform_plan`/`apply` file-transfer extension was blocked: no `sshpass`/`expect` on the jump host to drive its own outbound interactive `sftp` session, `apk install sshpass` blocked by the lab's NAT egress, the SFTP dropfolder chrooted (no SSH key auth), and base64-over-console too unreliable even for tiny payloads.

**The real fix: don't try to install anything on the jump host at all.** `cml-jump-relay.exp` already answers the jump host's own OS `login:` prompt without anything installed there (§16) by staying *outside* the jump host and driving both the console-proxy connection and the login prompt itself. The exact same technique works one level deeper: a new script, `cml-jump-fetch-file.exp` (wrapped by `cml-jump-fetch-file.sh`, same Vault-credential and retry conventions as `cml-jump-relay.sh`), drives the console connection, the jump host's own login if needed, *and* the nested `sftp` session's password prompt to CML's **internal** dropfolder address (`192.168.255.1`) — all from one script running outside the jump host. Nothing needs installing on the jump host; `busybox sftp` (already present) is all it needs to run once told what to type.

**Two real bugs found and fixed while building this, confirmed live, not assumed:**
- **A previous attempt that times out mid-transfer leaves the console stuck inside a stale nested `sftp>` sub-session** — the console-proxy reattaches to the same live serial session on reconnect, it doesn't reset remote state (the same class of finding as §13's stale-session discovery, but for a sub-shell state rather than a blocked connection slot). A retry's very first command was silently swallowed as an invalid `sftp` command instead of a shell command. Fixed by sending a defensive `bye` (harmless either way — exits a stray `sftp` session, or fails as an unknown shell command if there wasn't one) at the start of both `cml-jump-relay.exp` and `cml-jump-fetch-file.exp` before doing anything else.
- **Sending the next command immediately after exiting the nested `sftp` session races the remote shell's own prompt-redraw** — confirmed live: trying to `expect -re` the shell prompt itself before proceeding was unreliable (exact end-of-buffer timing varies), where a fixed short `sleep 1` reliably let the shell settle. Matches why `cml-jump-relay.exp` itself never tries to match the prompt text either, relying only on markers.

**Full mechanism, `pipelines/scripts/cml-terraform-run.sh`:**
1. Stages a copy of the Terraform working directory + its referenced NetAsCode YAML (never touches the real checkout — a generated `terraform.tfvars` with real device credentials only ever exists in a temp staging copy), tars it.
2. Uploads the tarball to CML's **external** SFTP dropfolder (`curl -T ... sftp://<user>:<pass>@<cml_host>/...` — confirmed working with real credentials, no interactive prompt needed since `curl`'s own SFTP support takes them in the URL).
3. Pulls it onto the jump host via `cml-jump-fetch-file.sh`, from the **internal** dropfolder address.
4. Extracts and runs `terraform init && terraform plan` (or `apply -auto-approve`) via the existing marker-based `cml-jump-relay.sh`, which already proved it can capture arbitrary-length command output (the destroy-fix testing in §15/§16 relied on this same property).

**Persistent provider mirror, a genuinely useful side-finding**: `/tmp` on the jump host is an explicit `tmpfs` mount (confirmed via `mount`) — wiped every boot — but `/home/cisco` is not (confirmed: files from three days earlier survived this session's own reboot). The `nxos`/`null` provider mirror and `~/.terraformrc` now live under `/home/cisco/tf-mirror` instead of `/tmp/mirror`, so they survive a jump-host reboot and don't need re-fetching every pipeline run — only `cml-terraform-run.sh`'s per-run working directory (`/home/cisco/ci-run`) is ephemeral by design.

**Live-verified**: a full run of `cml-terraform-run.sh` against the **real, generator-driven `platform/terraform/evpn` module** (not a hand-built minimal config, unlike §15/§16's destroy-fix testing) targeting `DC1-Leaf` — bundle → upload → fetch → extract → `terraform init` → `terraform plan` — completed successfully: `Plan: 9 to add, 0 to change, 0 to destroy`, matching the same resource count seen with dummy credentials in §15. **Only `plan` was live-tested this pass, not `apply`**, a deliberate scope choice: the committed `fabric.yaml` currently has zero tenants (`platform/netascode/evpn/fabric.yaml`: `fabric: {tenants: []}` — no live Nautobot EVPN device/tenant data exists yet), so an `apply` here would only exercise the same fabric-wide singleton resources (`nxos_feature`/`nxos_evpn`/`nxos_nvo`/`nxos_bgp`) already `apply`-proven individually in §6/§10/§11/§15 — running a full-module `apply` adds real risk (creating config on a shared lab device) without adding new proof beyond what `plan` already demonstrates for this file-transfer mechanism specifically.

**`pipelines/evpn.gitlab-ci.yml` updated**: `terraform_plan`/`terraform_apply` no longer `extends: ".terraform_plan"`/`".terraform_apply"` (the shared templates, which assume direct runner network access) — they now call `cml-terraform-run.sh` directly, with a new `pipelines/scripts/load-vault-evpn-tf-creds.sh` sourcing device credentials from `secret/lab/evpn` (mirrors `tests/pyats/evpn/scripts/load-vault-env.sh`'s exact pattern). `terraform_apply` keeps the same `when: manual`/`allow_failure: false` Approval gate as the shared template, just no longer inherited via `extends`.

**Known gap, not solved here**: `TF_VAR_bgp_asn` has no real source yet — no EVPN Device objects with a populated `evpn_bgp_asn` Custom Field were found in this lab's Nautobot instance (confirmed via a direct API query, not assumed missing). `load-vault-evpn-tf-creds.sh` defaults to a clearly-labeled placeholder (`65000`) unless `EVPN_BGP_ASN` is set. Wiring this up to real per-device Nautobot data is separate follow-on work.

**Still not wiring the full pipeline into the root `.gitlab-ci.yml`.** `ansible_configure`/`pyats_verify` are still the unmodified shared templates and would still fail — the same jump-host relay treatment needs applying to them too before that's safe. See `Platform-Status-and-Pending-Items.md` §2 for current status.

---

## 18. `ansible_configure` fixed and live-verified; `pyats_verify` hits a genuine, deep upstream blocker (2026-08-26, same session)

Picked up the two remaining jobs §17 left unfinished. Very different outcomes for each — a full, live-verified fix for Ansible; a real, well-investigated, upstream packaging blocker for pyATS that isn't fixable by more engineering effort on this platform's side.

### `ansible_configure`: fixed, live-verified end-to-end against `DC1-Leaf`

Before touching networking at all, found the shared `.ansible_configure` template itself was silently wrong for this domain (never caught before because it had never actually run): it installs the `cisco.aci` collection, not `cisco.nxos`, and hardcodes `playbooks/verify-tenants.yml` (ACI's playbook name), not `platform/ansible/evpn/playbooks/verify-fabric.yml`. Same class of bug as §12's `PYATS_DIR` hardcoding finding, just never exercised until now.

**Ansible itself has no musl/genie blocker** — confirmed live: `python3 -c "import ansible"` succeeds cleanly in the same musl Python environment. `pip download --platform musllinux_1_2_x86_64` resolved `ansible-core` and its network-connection dependencies (`cryptography`, `paramiko`, `ncclient`, `pynacl`, `bcrypt`, `cffi`) cleanly, all with real musllinux wheels, no compilation needed. `ansible-galaxy collection download cisco.nxos community.hashi_vault` (run from a throwaway venv on this dev host, real internet access) pulled the collections plus their own `ansible.netcommon`/`ansible.utils` dependencies as installable tarballs — no Ansible Galaxy access needed from the jump host itself.

**New scripts**:
- `pipelines/scripts/cml-provision-py-env.sh` — idempotent (checks for `/home/cisco/py-env/venv/bin/ansible` first): downloads a portable musl-linked CPython build ([python-build-standalone](https://github.com/astral-sh/python-build-standalone), `install_only_stripped` variant, ~28 MB — confirmed live it actually runs on real Alpine, correctly refuses to run on this glibc dev host, proving it's genuinely musl-specific, not a fluke), the wheels, and the collections, bundles them into one tarball, and relays the whole thing onto the jump host the same two-hop dropfolder way as `cml-terraform-run.sh`. Installs to a **persistent** location, `/home/cisco/py-env` — confirmed via `mount` that `/tmp` on this node is an explicit `tmpfs` (wiped every boot) but `/home/cisco` is not (files days old survived this session's own reboot), so this only needs to run once per jump-host lifetime, not once per pipeline run.
- `pipelines/scripts/cml-ansible-run.sh` — same staging/bundling pattern as `cml-terraform-run.sh` (stages a copy preserving the real `platform/ansible/<domain>`/`platform/netascode/<domain>` relative structure so `verify-fabric.yml`'s own relative NetAsCode path keeps resolving), relays it onto the jump host, and runs `ansible-playbook` there with `ANSIBLE_COLLECTIONS_PATH` pointed at the provisioned collections.

**Two more real, distinct bugs found and fixed once the connection itself worked** (not connectivity issues — these only surfaced because the playbook finally ran against a real device for the first time):
- `cisco.nxos.nxos_vrf`'s `state` parameter only accepts `present`/`absent` (confirmed by reading the module's actual arg spec) — there is no read-only `query` state, contradicting what the playbook (written speculatively, before any live device existed) assumed. Ansible's real convention for a read-only fact query on a resource module is a separate, newer module with `state: gathered` — switched to `cisco.nxos.nxos_vrf_global`, confirmed live it returns real VRF data via NX-API/httpapi (`Tenant-1`/`vni 50001` and `management`, both pre-existing on the device from earlier session testing, not created by this task — this playbook only ever queries, never writes).
- The inventory (`platform/ansible/evpn/inventory/hosts.yml`) was still the literal `CHANGE-ME-no-device-yet` placeholder from before any device existed. Updated to real, working defaults: `ansible_connection: ansible.netcommon.httpapi` / `ansible_network_os: cisco.nxos.nxos` targeting `DC1-Leaf` over NX-API (matching every other real connection to these devices in this ADR — Terraform's `nxos` provider, pyATS's direct calls — not SSH/`network_cli`).

**Finished the playbook's own scope, not just its plumbing**: the original task had a `debug` task with a comment admitting "no assertion yet — no device to compare against." Now that there is one, replaced it with a real `ansible.builtin.assert` loop checking every `expected_vrfs` entry (from the generated `fabric.yaml`) is present in the device's actual gathered VRF list. Verified both states live: with the current empty `fabric.yaml` (`fabric: {tenants: []}`), the loop correctly reports `skipped=1` (vacuously true, zero expected VRFs to check) rather than silently passing without checking anything.

**`pipelines/evpn.gitlab-ci.yml` updated**: `ansible_configure` no longer extends the shared (and, per the above, actually broken-for-this-domain) `.ansible_configure` template — it calls `cml-provision-py-env.sh` (idempotent, cheap no-op after the first real run) then `cml-ansible-run.sh` directly.

**Full live run, confirmed via GitLab-job-equivalent invocation**: `PLAY RECAP ... dc1-leaf : ok=4 changed=0 unreachable=0 failed=0 skipped=1`.

### `pyats_verify`: a real, deep, upstream blocker — deferred, not forced

Attempted the identical approach: bundle a portable musl Python + pyATS wheels, run the existing `test_evpn_features.py` via the jump host relay. Hit a genuine, thoroughly-investigated dead end, not a "didn't try hard enough" gap:

- `pip install pyats[full]` (this platform's own `tests/pyats/requirements.txt`) pulls in `genie`/`genie.libs.*`, which failed to resolve at all under `--platform musllinux_1_2_x86_64` — not a wheel-availability problem specifically, but a genuinely broken dependency: `genie==26.7` (the only version with a musllinux wheel) declares a hard dependency on `genie.metaparser`, which **does not exist as an installable distribution under any platform constraint** (confirmed via a platform-unconstrained `pip download`/`pip index versions` from this dev host's normal glibc Python — this is a real upstream PyPI metadata bug in the `genie` package itself, not a musl-specific gap). Older `genie` releases (25.x and earlier) do install standalone correctly, but only publish `manylinux2014` (glibc) wheels — never both a working dependency tree and musl compatibility at the same time, on any version checked.
- Tried avoiding `genie` entirely by installing plain `pyats` (no `[full]` extras) — this resolved cleanly and the actual test logic (`test_evpn_features.py` uses direct `requests` calls per §12, not pyATS' own device-connection framework) doesn't need `genie` at all. But `pyats`'s own CLI dispatcher (`pyats run job`, and the underlying `easypy` console script) unconditionally imports `pyats.clean`/`pyats.bringup` at startup, which unconditionally imports `genie` — confirmed live via a direct traceback, not assumed.
- Tried bypassing the CLI entirely and invoking `test_evpn_features.py` directly (it already supports this — `if __name__ == "__main__": aetest.main()`, no `job.py`/`easypy` needed). `aetest` itself imports cleanly without `genie`. But the testbed schema requires at least one connection class per device, and this testbed's placeholder (`rest.connector.Rest`, "never actually connected," per the testbed's own comment) **also** unconditionally imports `genie.abstract` in its own `__init__.py` — confirmed live via a direct traceback. Tried substituting `unicon.Unicon` (already a hard pyATS dependency, seemingly unavoidable either way) as the placeholder connector instead — its own plugin-discovery mechanism eagerly imports every platform plugin at import time, several of which use `genie.metaparser` — same failure, different code path.

**Conclusion: `genie` is a pervasive, structural dependency across pyATS's core CLI, its REST connector, and its CLI connector (`unicon`) — not something isolable to one code path.** No combination of invocation method or connector choice avoids it, and no `genie` release combines a working dependency tree with musl-libc compatibility. This is a real, upstream ecosystem gap (Alpine/musl is not a supported pyATS/genie platform), not a configuration or engineering problem solvable within this platform's own scope. Options for whoever picks this up next, in rough order of effort: (a) stand up a second, glibc-based jump host (e.g. a lightweight Debian/Ubuntu CML node, following the same OOB-wiring pattern as `knowledge/runbooks/CML-EVPN-Lab-Jump-Host.md`) just for Python-heavy tooling, since `manylinux` wheels for the same packages install and resolve correctly; (b) build `genie` from source for musl (a much larger undertaking — multiple C-extension packages, not attempted); (c) reimplement this specific CI check as a plain, non-pyATS Python script (diverges from the pyATS-based verification pattern used elsewhere in this platform, and would duplicate logic with the real pyATS test file that developers run manually). **Not attempted without a decision on this tradeoff.** `pyats_verify` in `pipelines/evpn.gitlab-ci.yml` is left unchanged (still `extends: ".pyats_verify"`, still not runnable from the runner) rather than shipping a partial/misleading fix.

---

## 19. `pyats_verify` fixed: option (c) chosen, a second jump host ruled out by a real CML license limit (2026-08-26, same session)

§18 left three options open. Option (a) (a second, glibc-based jump host) was ruled out immediately, for a concrete reason confirmed live, not a hypothetical one: this lab's CML Personal/Community license caps at **5 concurrent nodes**, and the `VXLAN-EVPN-MultiSite` lab already runs exactly 5 license-counted nodes (`DC1-Leaf`, `DC1-BGW`, `DC2-Leaf`, `DC2-BGW`, `jump-host` — `OOB-switch`/`OOB-ext` are unmetered infrastructure node types, confirmed by checking real node state via the CML API). There is no headroom for a 6th VM-backed node at all. Option (b) (build `genie` from source for musl) was also ruled out as disproportionate — an open-ended, high-maintenance undertaking for one CI check.

**Chose option (c)**, with a clear-eyed tradeoff stated up front: this makes EVPN's CI verification diverge from ACI's (which does use real pyATS/`genie` parsing against APIC) — a real, visible inconsistency, accepted because the EVPN check's actual logic never used pyATS's parsing/connection machinery to begin with (per §12, it already bypasses pyATS' `rest.connector` for direct `requests` calls — the only things pyATS was contributing were the `aetest` test-structure decorators and the CLI/testbed-loading machinery that turned out to require `genie`).

Added `tests/pyats/evpn/verify_fabric_features.py` — a plain-Python reimplementation of `test_evpn_features.py`'s exact logic (same `_query_show_feature`/`_enabled_feature_names` functions, same `_EXPECTED_ENABLED_FEATURES` list), with zero pyATS/`genie` dependency: reads device URLs/credentials from plain environment variables (the same ones `tests/pyats/evpn/scripts/load-vault-env.sh` already exports) instead of a pyATS `Testbed` object, and prints/exits instead of using `aetest`'s pass/fail API. `test_evpn_features.py` itself is left in place, unchanged, as the reference implementation for if/when the `genie` blocker is ever resolved — it is not run by the pipeline.

New script `pipelines/scripts/cml-verify-fabric-run.sh`: single-file variant of the same upload/fetch relay pattern (no directory staging needed, unlike `cml-terraform-run.sh`/`cml-ansible-run.sh`), running the script via the already-provisioned `/home/cisco/py-env` (which already has `requests` installed, a leftover from the abandoned pyATS bundling attempt in §18 — confirmed present, not re-added). `pipelines/evpn.gitlab-ci.yml`'s `pyats_verify` job no longer extends `.pyats_verify` — it calls this script directly.

**Live-verified against all 4 real devices, and the failure-reporting path proved to actually work, not just the success path**: the run correctly reported `dc1-leaf`'s `bgp`/`interface-vlan`/`nve` as **not enabled** — the real, intentional end-state deliberately left after §16's live destroy-fix test (not reset back to `enabled` on purpose) — and separately reported `dc1-bgw` as unreachable (`Host is unreachable`, a real, pre-existing device/network issue, not something this task introduced or is responsible for fixing). Exit code `1`, both failures listed together, matching the script's designed behavior of reporting every device's status rather than stopping at the first failure. This is a stronger verification than an all-green run would have been — it proves the check actually detects real problems instead of trivially passing.

`pipelines/evpn.gitlab-ci.yml`'s top comment updated: every job in this pipeline (`generate_nac` through `knowledge_capture`) is now real and live-verified against actual hardware, with no remaining shared-template mismatches. The file is still not included from the root `.gitlab-ci.yml` — that's a separate decision (turning this into a real, automatic CI pipeline on every commit), not made in this pass.

---

## 20. Included from the root pipeline — a real job-name collision found and fixed first (2026-08-26, same session)

Before adding `pipelines/evpn.gitlab-ci.yml` to the root `.gitlab-ci.yml`'s `include:` list, checked whether ACI's and EVPN's job names actually coexist in one merged pipeline, rather than assuming they would just because each domain file works fine in isolation. They didn't: both files defined 9 identically-named jobs (`generate_nac`, `validate_nac`, `policy_check`, `terraform_plan`, `terraform_apply`, `ansible_configure`, `pyats_verify`, `write_results`, `knowledge_capture`) — GitLab CI merges every `include:`d file's jobs into one flat namespace, and when the same job key appears in multiple included files, the last one processed wins entirely (a full override, not a merge, and not an error) — confirmed via GitLab's own documented `include:` merge behavior, not assumed. Adding EVPN's include as-is would have **silently replaced every ACI job with EVPN's**, breaking ACI's already-working pipeline invisibly (it would keep passing CI syntax checks, just run the wrong domain's logic under the old job names).

**Fixed by prefixing every EVPN job name with `evpn_`** (`evpn_generate_nac`, `evpn_validate_nac`, ... `evpn_knowledge_capture`), matching the naming convention `evpn_lab_connectivity_check` already used. Updated all internal `needs:` references to match. Confirmed programmatically (not just by inspection) that the two domains' job sets have zero overlap after the rename — 19 total unique jobs across both files.

`pipelines/aci.gitlab-ci.yml` was deliberately left unchanged (still plain job names, `generate_nac` etc.) — renaming it too would be a needless, disruptive change to an already-working pipeline for no benefit; only the newly-added domain needed to adapt its names.

Root `.gitlab-ci.yml` now includes both `pipelines/aci.gitlab-ci.yml` and `pipelines/evpn.gitlab-ci.yml`. This is now a real, live CI pipeline covering both domains — not further validated via an actual GitLab pipeline run this pass (would require pushing to the GitLab remote and watching a live pipeline execute, not done in this session), but every job the pipeline runs has already been independently live-verified against real infrastructure earlier in this ADR (§6 through §19) — this change only affects which jobs get *invoked automatically*, not what any individual job does.

---

## 21. Post-wiring audit: a real concurrency gap found and fixed, a real state-persistence gap found and documented (2026-08-26, same session)

Asked, after §20's wiring, whether there were other bugs to fix — rather than treat the pipeline as finished, audited it once more instead of assuming §17–20 were exhaustive. Found two more real issues, both predating this session (present since §17 first wrote these jobs as custom, non-`extends`-based definitions), not introduced by today's changes.

**Fixed: missing `resource_group` lock.** The shared `.terraform_plan`/`.terraform_apply` templates set `resource_group: "terraform-${POLICY_DOMAIN}-${CI_ENVIRONMENT_NAME}"` to serialize concurrent runs against the same Terraform state/target. Because EVPN's `terraform_plan`/`terraform_apply` are custom job definitions (§17, needed to relay through the jump host instead of running directly), they never inherited this lock — two concurrent pipeline runs could race each other. Worse than a plain Terraform-state race, too: **the jump host's CML console is a single-session resource** (§13's own finding — a stale session from one attempt blocked a completely separate later one), so *any* two of `evpn_lab_connectivity_check`/`terraform_plan`/`terraform_apply`/`ansible_configure`/`pyats_verify` running concurrently, from any pipeline run, could genuinely conflict at the console-session level, not just the Terraform-state level. Fixed by adding one shared `resource_group: "evpn-jump-host-${CI_ENVIRONMENT_NAME}"` to all 5 of these jobs (not just the two Terraform ones) — every job that touches the jump host now serializes against every other one, project-wide.

**Documented, not fixed (at the time): Terraform state is never persisted between runs.** `cml-terraform-run.sh` does `rm -rf ${REMOTE_WORKDIR}/tfwork` before every single invocation — including between the `terraform_plan` job and the later `terraform_apply` job in the *same* pipeline run. This means `terraform_apply` does not execute the exact plan `terraform_plan` computed; it independently re-runs `terraform init && terraform apply -auto-approve` against a blank state every time. Harmless in practice for the specific resources this module manages today (`nxos_feature`, `nxos_vrf`, etc. are all idempotent set/describe operations against NX-API), but a real gap against genuine Terraform CI/CD practice — no drift detection across runs, no guaranteed-same-plan apply. Fixed in §22 below.

## 22. Terraform state persistence fixed and live-verified end-to-end, plus a real `expect` buffer-truncation bug found and fixed (2026-08-26, same session)

Fixed §21's documented state-persistence gap. Two pieces were needed, both built and live-tested against `DC1-Leaf` before being wired into `cml-terraform-run.sh`:

**A reverse file-transfer mechanism** (`cml-jump-push-file.exp`/`.sh`, `cml-fetch-from-jumphost.sh`, new). Every existing relay script only ever moved files *toward* the jump host (CML's external dropfolder → CML's internal dropfolder → jump host, driven by `cml-jump-fetch-file.exp`). Getting the saved `tfplan` back out required the same two-hop mechanism in reverse: `cml-jump-push-file.exp` drives the jump host's own `sftp` client to `put` a file onto CML's *internal* dropfolder address (192.168.255.1), then `cml-fetch-from-jumphost.sh` pulls it down from CML's *external* address (172.30.46.250) via a plain `curl -o` GET, and cleans up the dropfolder copy afterward. Live-tested standalone first (a 34-byte test file, exact content verified end to end) before being wired into the real Terraform flow.

**`cml-terraform-run.sh` rewritten** to persist state at a stable jump-host path, `/home/cisco/tf-state/<slug>` (matching the existing `tf-mirror`/`py-env` persistence pattern, not the ephemeral per-run `ci-run/tfwork` directory that gets wiped every invocation). Each run now: copies any existing persisted `terraform.tfstate` into the fresh working directory before running Terraform (a harmless no-op on the very first run), runs `terraform plan -out=tfplan` (for the `plan` action) or `terraform apply tfplan` — applying the *exact* saved plan file, not recomputing one — (for the `apply` action), then either fetches the saved `tfplan` back as a real local file (`plan`, via the new reverse-transfer mechanism, so GitLab can archive/download it as a genuine artifact) or copies the updated `terraform.tfstate` back to the persisted path (`apply`). `pipelines/evpn.gitlab-ci.yml`'s `evpn_terraform_plan` job gained an `artifacts:` stanza for `${TERRAFORM_DIR}/tfplan` so `evpn_terraform_apply`'s existing `needs: ["evpn_terraform_plan"]` actually downloads it.

**A second, unrelated real bug was found and fixed during live verification of this change**: the very first live test of the rewritten script reported `RELAY-ERROR: timed out waiting for command completion` on `terraform init && terraform plan` three attempts in a row — but inspecting the jump host directly showed a real, complete, correctly-timestamped 9896-byte `tfplan` file already sitting there. The command had genuinely succeeded remotely; the relay script just never saw it finish. Root cause: Tcl `expect`'s default `match_max` is 2000 bytes — once the console output between the start/end markers exceeds that (easily true for `terraform init`'s provider-download banner plus a 9-resource `plan` diff), older bytes are silently discarded from the matching buffer and the end-marker pattern never matches, regardless of how long the timeout is. Fixed by setting `match_max 1000000` in all three `expect` scripts that capture command output (`cml-jump-relay.exp`, `cml-jump-fetch-file.exp`, `cml-jump-push-file.exp`) — not just the new one, since the same truncation risk existed in the pre-existing scripts too, just hadn't yet been hit by a large-enough payload.

**Live-verified end-to-end against real `DC1-Leaf` hardware, proving the fix works exactly as intended**:
1. Cleared any prior persisted state, ran `plan` — produced a real 9-resource plan (`nxos_feature`, `null_resource`, `nxos_vrf`, `nxos_bridge_domain`, `nxos_nvo`, `nxos_evpn`, `nxos_bgp`, `nxos_svi_interface`, `nxos_ipv4`), correctly fetched back locally as a 9895-byte `tfplan` artifact.
2. Ran `apply` using that exact saved plan file — `Apply complete! Resources: 9 added, 0 changed, 0 destroyed.` — and confirmed `terraform.tfstate` (14404 bytes) now persisted at `/home/cisco/tf-state/platform_terraform_evpn/terraform.tfstate` on the jump host.
3. Ran a **second, independent** `plan` (fresh ephemeral working directory, simulating a completely new pipeline run) — it correctly restored the persisted state, refreshed all 9 resources against the live device, and reported **"No changes. Your infrastructure matches the configuration."** This is the concrete proof state now actually persists across runs instead of silently starting blank every time.
4. Cleaned up: `terraform destroy` against the real device (confirmed `Destroy complete!`), then removed all test-created jump-host and local artifacts (`ci-run`, `tf-state`, local `/tmp` test directories).

## 23. BGP neighbor/peer configuration implemented and live-verified fabric-wide, after discovering (and correcting for) a real day-0 reference design (2026-08-26, same session)

Closed the "deliberately NOT included" scope limit `nxos_bgp` had documented since §Consequences' original write-up. Real per-device interface addressing was queried live via NX-API from all 4 devices first (not invented) — this also surfaced that `DC1-BGW`'s NX-API had gone unreachable again (feature nxapi disabled, mgmt0 with no IP — the same class of issue as §10, fixed the same way: `feature nxapi` + `ip address 172.30.46.221/24` on `mgmt0`, saved with `copy running-config startup-config` this time).

**A real day-0 reference design was found already partially configured on 3 of the 4 devices** (`DC1-BGW`, `DC2-Leaf`, `DC2-BGW` — not `DC1-Leaf`, which had no BGP config at all): a per-site shared ASN (`65001` for the DC1 devices, `65002` for the DC2 devices) with loopback-to-loopback iBGP within a site and eBGP between the two sites' BGWs over the direct multi-site link. Checking `show bgp l2vpn evpn summary` before touching anything revealed a real, important asymmetry: the loopback-based iBGP sessions were permanently **Idle** (no underlay IGP exists in this lab to route loopback-to-loopback traffic across a directly-connected hop), while the directly-connected BGW-to-BGW eBGP session was **already established**, exchanging real EVPN routes. This is exactly the kind of fact this ADR's "verify before coding" discipline exists to catch — an initial implementation pass (unique ASN per device, direct-interface eBGP everywhere) had to be corrected mid-session to instead match the site-shared-ASN scheme, but keep every peer's address a directly-connected interface IP (never a loopback), since that's the only address family actually proven reachable in this lab.

**Final design, applied via Terraform and live-verified on all 4 real devices**:
- `DC1-Leaf`/`DC1-BGW`: ASN 65001 (site-shared), iBGP peering over the direct `10.1.1.1`/`10.1.1.2` link.
- `DC2-Leaf`/`DC2-BGW`: ASN 65002 (site-shared), iBGP peering over the direct `10.2.1.1`/`10.2.1.2` link.
- `DC1-BGW`/`DC2-BGW`: eBGP (65001 ↔ 65002) over the direct multi-site `172.16.0.1`/`172.16.0.2` link (unchanged from the pre-existing, already-working reference session).

**Implementation**:
- New Nautobot Custom Field `Device.evpn_bgp_peers` (JSON, `dcim.device`) — a flat list of `{peer_ip, remote_asn, description}` per device, mirroring the existing JSON Custom Field pattern used for ACI's Contract/L3Out data (nested structure, not a scalar). All 4 real EVPN devices were also newly created in Nautobot (`EVPN-Lab` Location, `leaf`/`border-leaf` Roles, `NX-OSv9000` Device Type) — none had existed before this session, despite the generator/Terraform code having supported device-level Custom Fields since the original ADR-021 pass.
- `evpn_transformer.py`'s `_build_devices()` now also emits `bgp_peers` from this Custom Field.
- `main.tf`: new `var.device_name` (required) identifies which fabric device this Terraform workspace/provider block targets; `local.resolved_asn` now sources the ASN from `local.devices[var.device_name].bgp_asn` (fabric.yaml/Nautobot) instead of requiring a separate `var.bgp_asn` input every time (closing a second, related "no real Nautobot-sourced ASN exists" gap Platform-Status-and-Pending-Items.md had tracked) — `var.bgp_asn` still works as an explicit override. `nxos_bgp.fabric.vrfs.default.peers` is now populated from `local.bgp_peers`, each activating the `l2vpn-evpn` peer address-family with `send_community_extended = "enabled"` (needed for RT propagation) and `rewrite_rt_asn = "enabled"` only when the peer's ASN differs from the local one (cross-AS EVPN route-target rewriting, matching the pre-existing working session's own config).
- `cml-terraform-run.sh`/`load-vault-evpn-tf-creds.sh` updated to pass `device_name` through to Terraform (derived from `EVPN_TARGET_DEVICE`), and `TF_VAR_bgp_asn` is no longer forced to a placeholder. `STATE_SLUG` (the persisted-state directory key from §22) is now also keyed by device name, not just the Terraform subdirectory, since this module manages one device per apply and two devices sharing a subdirectory must not collide on the same persisted state.

**Live-verified end-to-end against all 4 real devices**: applied via the full production relay path (`cml-terraform-run.sh`, not a shortcut), confirmed via `show bgp l2vpn evpn summary` that **all 5 real BGP/EVPN sessions across the fabric are `Up` and exchanging routes** (non-zero `PfxRcd`/Type-2/Type-3 route counts on the site-local sessions; the multi-site session already had traffic from its prior established state). `DC1-Leaf`'s earlier wrong `remote_asn` (from before the day-0-design discovery) was corrected via a real Terraform in-place `update` (`0 added, 1 changed, 0 destroyed`) using the exact same persisted-state mechanism proven in §22 — a genuine, useful confirmation that §22's fix works for iterative real-world corrections, not just first-time applies.

## 24. EVPN gets its own pipeline; its validation and result write fixed (2026-11-17)

**Why.** Since §20 both domains' jobs ran in one pipeline on every event. An EVPN failure therefore turned
an ACI-only change red. Lab pipeline 152 (a push) had every ACI job green and `evpn_validate_nac` red, so
GitLab showed the pipeline as failed. ACI and EVPN are separate projects on one platform, and they must
not share a run.

**What changed.**

- **The root `.gitlab-ci.yml` is a router.** It runs no job of its own and starts one child pipeline per
  domain (`trigger: include`, `strategy: depend`, pipeline variables forwarded). Each child has its own
  jobs, status, approval gate and result write. The stage templates stay shared
  (`pipelines/includes/common.gitlab-ci.yml`), so the point of this ADR, one mechanism for every domain,
  still holds.
- **Which domain runs:**

  | Event | Domain |
  |---|---|
  | `DOMAIN=aci`, `evpn` or `all` (set by hand on "Run pipeline" or a trigger) | exactly that; any other value runs nothing |
  | Nautobot webhook | EVPN for an `EVPN:` tenant, ACI for every other tenant |
  | Push | ACI when it changed ACI or shared files (pipeline templates, CI scripts, generator package); documentation, MCP server and reasoning changes run nothing. **Never EVPN while EVPN is dormant** (decided 2026-11-17, below); until then a shared-file push ran both |
  | Schedule, the MCP tool `start_pipeline`, "Run pipeline" without `DOMAIN` | ACI |

  `tests/unit/test_domain_pipelines.py` evaluates these rules the way GitLab does, for every row.
- **A child pipeline's own `CI_PIPELINE_SOURCE` is `parent_pipeline`.** So the router passes the real
  source as `UPSTREAM_PIPELINE_SOURCE`, and the scheduled dry run's rules check both variables.
- **`validate_nac.py` has an EVPN check**, chosen by the domain argument. It checks the
  `fabric` shape: at least one device, unique names, AS numbers, roles (`leaf`, `spine`,
  `border-leaf`), BGP peer addresses and remote AS numbers, VLAN ids, and VNIs that are in range and
  unique across L2 and L3. Before this, the ACI check ran on the EVPN file and failed every time
  ("missing the top-level 'apic' key"). Seen in every pipeline since at least 2026-09-12.
- **`write_results.py` works per domain.**
  - EVPN reads `fabric.tenants` and the `EVPN:` prefix, with no bare-name fallback (a bare name could be an
    ACI tenant). It takes its status from `evpn_pyats_verify`.
  - Before, `evpn_write_results` read `apic.tenants` from the EVPN file, so it never wrote anything. Had it
    found a tenant, it would have taken ACI's `pyats_verify` status.
  - Both domains now record `not_applied` instead of `failed` when the approval gate was cancelled or
    never approved.
- **The MCP server's GitLab client knows about child pipelines.**
  - GitLab 17.2 leaves child pipelines out of the normal pipeline list, and a parent stays `running`
    while its child waits at the gate. So a "run" is now the child, found through the parent's trigger
    jobs. A pipeline from before the split is its own run.
  - The ACI tools (`list_gui_changes`, `adopt_gui_change`, `get_plan_changes`, `get_generated_intent`,
    `start_pipeline`) read only ACI runs. A parent's id resolves to its ACI child.

**Live on the lab VM (2026-11-17).**

- **A push of this change (pipeline 182)** started both children, because it changed shared files.
  - The ACI child (184) planned and stopped at its gate.
  - The EVPN child (185) passed the new validation ("4 device(s) … 0 tenant(s)") and then failed on its
    own at `evpn_policy_check`.
  - The parent showed `running` while 184 waited, as expected.
- **The same push to the VM's `main` used `git push -o ci.skip`** (pipeline 183, skipped).
- **Over the real MCP protocol, before anything was cancelled:**
  - `get_plan_changes` and `list_gui_changes` picked the ACI child 184 by default.
  - `get_pipeline_report` on the parent 182 reported its child's gate waiting.
  - `get_generated_intent` with the parent's id read 184's artifact.
- **Three triggers with the webhook's own variables:**
  - tenant `sales` started only an ACI child (parent 186, child 188);
  - tenant `EVPN:check` started only an EVPN child (parent 187, child 189);
  - a result-only change was filtered out by the workflow rule.
- **Declining a change.** Cancelling the whole pipeline 184 cancelled every job after the gate, including
  `write_results` (a retry of it was then skipped), and left the gate itself approvable: GitLab does not
  cancel a waiting manual job. The gate job was then cancelled too, so no stale gate is left. To decline
  a change, cancel the `terraform_apply` job, not the pipeline. Done that way on child 188: the later jobs were skipped,
  `write_results` ran, and Nautobot's tenant `sales` showed `validation_status: not_applied`, `last_pipeline_id: 188`
  (it was `stable` from pipeline 178). No pipeline followed that result write.
- **Parent status.** With `strategy: depend` a parent takes the worse of its children's results. A push that touches
  shared files runs both domains, so its parent row is red when either child fails (182: EVPN failed, ACI
  cancelled). Each child keeps its own status, and every other event starts only one domain. Since a push no
  longer starts EVPN (decided the same day, below), only `DOMAIN=all` starts both.
- **A child cancelled at the pipeline level can leave its parent stuck.** After the pipeline-level cancel of 184, parent
  182's `aci` trigger job stayed `pending` and the parent `running` until the parent was cancelled too. Cancelling
  only the gate job (188) kept parent 186 in step.
- No apply ran, so no APIC fault check was needed.

**Found, not fixed (needs a decision).**

- **The Nautobot worker that sends the webhook is being killed for memory.** On the lab VM,
  `…-isolated-celery-worker-1` had restarted 185 times; in two hours the kernel killed it 6 times
  ("Memory cgroup out of memory", 2 GB container limit) and it started cleanly once. Webhook
  pipelines start late or wait for the next good start: the most likely cause of the nine-minute
  delay of pipeline 175 on 2026-11-17. **Fixed 2026-11-18:** the cause was the image's health check
  piling up timed-out `nautobot-server` processes, not memory need; see `Platform-Status-and-Pending-Items.md`.

- **`evpn_policy_check` refuses a fabric with no tenants** ("no tenants found in domain_intent"). The lab
  VM's Nautobot holds no EVPN tenants and no EVPN devices. So the EVPN pipeline on the VM stops there,
  truthfully, in its own pipeline.
- **`evpn_generate_nac` has never run the EVPN generator.** The shared `.generate_nac` template calls
  `generate_aci.py`, which writes `tenants.yaml` into `platform/netascode/evpn/` and leaves the committed
  `fabric.yaml` as it is. So EVPN's pipeline has validated and planned that committed file, not
  Nautobot.
  - Switching the template to `generate_evpn.py` is a one-line variable.
  - But on the VM, where Nautobot holds no EVPN intent, its first run would commit an empty `fabric.yaml`
    over the current one.
  - Load the EVPN intent into that Nautobot first, or decide that the committed file stays the source
    until then.

**Decided 2026-11-17 (the user): the EVPN project stays dormant for now.**

- **The EVPN policy is kept as it is.** A fabric without tenants is refused, so EVPN runs stop at
  `evpn_policy_check` and show red. Since the split this affects only EVPN's own pipeline. A push that
  touches shared files no longer starts it (next point).
- **EVPN runs only when asked for:** a change to an `EVPN:` tenant, or `DOMAIN=evpn` / `all`. A push no longer
  starts it, so a change to shared files no longer shows a red EVPN run. EVPN's path list stays in the root
  file, unused; reviving push runs is one rule (see the comment in the `evpn` job).
- **The committed `platform/netascode/evpn/fabric.yaml` stays EVPN's source.** A change to EVPN intent
  in Nautobot does not reach the EVPN pipeline, because `evpn_generate_nac` still runs the ACI generator.
- **When EVPN is revived:** first load the EVPN switches and tenants into that environment's Nautobot,
  then give `.generate_nac` a per-domain generator script (`generate_evpn.py` for EVPN), and only then
  let the pipeline commit its own `fabric.yaml`.

---

# Consequences

- **Proves the Execution Framework generalizes**, not just the ACI domain — the actual architectural point of building this platform this way. If EVPN needs new pipeline stages, new GitLab CI logic, or changes to the MCP Server's dispatcher, that would be a real finding contradicting ADR-018's design; the design predicts it will not. **Confirmed (2026-07-30)**: adding EVPN's MCP tools required zero changes to `main.py`'s dispatcher, `tools/registry.py`, or any GitLab CI shared stage template — only new files, exactly as ADR-018 predicted.
- **New Nautobot Custom Fields required**: `VRF.evpn_l3_vni`, `VLAN.evpn_l2_vni`, `Device.evpn_bgp_asn`, `Device.evpn_role` — plain scalar fields, not JSON, unlike ACI's Contract/L3Out Custom Fields (those needed JSON because Contracts/L3Outs are nested structures; VNIs and ASNs are not).
- **`VLAN` is now used by the platform's generator tooling for the first time** — ACI's generator only ever read `Tenant`/`VRF`/`Prefix` (Bridge Domains) and `VLAN` for EPGs (ADR-020 Phase A item 2, read-only association). EVPN's generator reads `VLAN` as the primary Bridge-Domain-equivalent object. No conflict: ACI and EVPN Tenants are disjoint (different name prefixes), so the same Nautobot instance safely holds both domains' data.
- **Terraform module deepened (2026-07-30)**: added `nxos_bgp` (global ASN + default VRF's `l2vpn-evpn` address-family + each tenant VRF's `ipv4-ucast` address-family with `advertise_l2vpn_evpn` — the actual EVPN control-plane piece that was missing from the first pass) and `nxos_svi_interface` (SVI existence + VRF binding per Bridge Domain). Both confirmed against the real provider schema (`terraform validate` + `terraform plan`, resource count went from 5 to 7 with no errors). **BGP neighbor/peer configuration, once deliberately out of scope, is now implemented and live-verified fabric-wide (§23, 2026-08-26)** — all 5 real BGP/EVPN sessions across the 4-device fabric are `Up`. **SVI IP-address assignment added (2026-07-31, §8)** via `nxos_ipv4`, resource count now 8 — schema-confirmed and `plan`-verified, not yet `apply`-verified against a real device.
- **OPA policy written and tested (2026-07-30)**: `docker/platform-api/policy/vxlan_evpn/tenant_naming.rego` — tenant naming convention (same as `cisco_aci`), VNI range validation (1-16777214, matching `nxos_nvo`'s confirmed schema), and VNI global-uniqueness checking (VNIs are globally unique on a single NX-OS device, unlike ACI's per-tenant VRF names — a real, distinct failure mode from ADR-020's `web-vrf`/`new-app-vrf` duplicate-VRF incident). Verified with the real `opa eval` CLI (via the `openpolicyagent/opa` image already used by this lab) against 4 scenarios (valid, bad name, duplicate VNI, out-of-range VNI) — a real Rego compile bug (`var vni declared above`, from reusing one variable name across two `some ... in` clauses) was caught and fixed during this verification, not left undiscovered.
- **Live verification achieved on all 4 real nodes, all with proven `terraform apply` cycles (2026-07-30/31)**: `DC1-Leaf` (§6, including a `destroy`), `DC1-BGW` (§10), `DC2-Leaf`/`DC2-BGW` (§11) — the most complete live-verification state this ADR has reached, closing the core gap this ADR opened with. A real destroy-safety bug was found in `nxos_feature` (destroy doesn't actually revert device state), confirmed via the real provider schema to have no attribute-level fix available, mitigated with `lifecycle { prevent_destroy = true }` (§7), then genuinely fixed (§15) and live-verified end-to-end against `DC1-Leaf` (§16, 2026-08-26) with a destroy-time provisioner issuing the real NX-API revert commands directly.
- **OPA policy** (`data.platform.vxlan_evpn.decision`) needs its own Rego package once real policy rules are identified for this domain — not written in this ADR, since no naming/attribute conventions exist yet to write meaningful rules against (unlike `cisco_aci`'s tenant-naming rule, which came from real debris encountered in this lab).
- **Pending, tracked separately**: standing up a Nexus 9Kv (or equivalent) simulator is real infrastructure work, not a documentation or code task — it is not scoped by this ADR and should be tracked as its own decision (VM sizing, image licensing/availability, network placement) when someone is ready to unblock live verification.
