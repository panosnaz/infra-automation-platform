# Configure VRF Route Leaking (Shared Services) — Network Implementation Plan (NIP)

*Cisco ACI · tenant sales · SharedServices_VRF → Presales_VRF, provider/consumer shared service*

|  |  |
|---|---|
| Document | Network Implementation Plan (NIP) |
| Change | VRF route leaking for a shared service (Scenario 1 of the lab guide), from the source of truth |
| Version / date | 1.8 · 8 December 2026 (revision history: Section 4.5) |
| Prepared by | Network Platform Engineering |
| Reference | Configure VRF Route Leaking in Shared Services Scenario — LAB, **Scenario 1 only**. Where this document differs from the guide, this document prevails (Section 4). |
| Implemented through | The Network Platform Engineering Platform: intent in Nautobot, deployment by the GitLab pipeline. No configuration is entered on the APIC by hand. |
| Not in this document | Scenario 2 of the guide (two-way consumer/provider, contract Block_Ct); credentials of any kind; configuration of the ESXi host and its virtual machines |

> **Security notice — Telnet and FTP are allowed.** The contract WebServices_Ct permits **all IP traffic** between Web_EPG and SharedServices_EPG, **including Telnet (TCP 23) and FTP (TCP 20 and 21)**, in both directions. This differs from the reference lab guide, which permits only ICMP, SSH, HTTP and HTTPS and expects Telnet and FTP to fail. It is the approved design (decision D3, Section 4.1): the contract has the two subjects of Section 2.3. It must not be "corrected" during implementation (rule R9).

## 1  Introduction

### 1.1  Purpose

This document specifies the design and the implementation procedure for **VRF route leaking in a shared services scenario**. A service in its own VRF, **SharedServices_VRF**, is offered to the web tier in **Presales_VRF**. The endpoint group that offers the service (SharedServices_EPG) provides a contract, the web endpoint group (Web_EPG) consumes it, and the subnets of the two sides are marked *Shared between VRFs*. The contract then does two things: it permits the traffic, and it makes the fabric leak each side's subnet into the other VRF.

The change is implemented through the platform. Every object below is entered as intent in the source of truth (Nautobot); the GitLab pipeline renders that intent, plans it, and applies it to the APIC after an engineer approves the plan.

### 1.2  Scope

**In scope** — everything Scenario 1 needs on the ACI side, in dependency order:

- Fabric inventory: the two leaves and their port eth1/5.
- Access policies for the host ports: VLAN pool, physical domain, AAEP, CDP interface policy, interface policy group, the interface selector Host_Ports on both leaves, switch profiles.
- Consumer side: tenant, Presales_VRF, Presales_BD with its subnet shared between VRFs, Web_EPG with its domain, static path and consumed contract.
- The contract WebServices_Ct with scope Tenant, its two subjects and two filters.
- Provider side: SharedServices_VRF, SharedServices_BD, SharedServices_EPG with its shared EPG subnet, domain, static path and provided contract.

**Out of scope:**

- **Scenario 2** of the guide (Steps 22–39): removing the EPG subnet, a BD subnet on SharedServices_BD, the contract Block_Ct. Not to be documented or applied in Nautobot or on the APIC.
- The ESXi host, its vSwitches, port groups and virtual machines (guide Steps 19–20). They are preconfigured; the relevant values are listed in Section 3.3 for reference only.
- The objects of the transit routing and L4-L7 PBR labs, listed in Section 4.3. They share the tenant and must not be changed by this work.
- The ACI system tenants common, infra and mgmt.

### 1.3  Starting point

**Nothing in this document is assumed to exist on the APIC.** Every object is listed, including those the guide treats as left over from earlier labs (Presales_VRF, Presales_BD, Web_EPG and its static path, WebServices_Ct, the physical domain and the access policies).

The source of truth may already hold some or all of these objects from an earlier build. Section 5 defines how the implementer handles that: verify first, add only what is missing, change only the attributes this document names as changes (Section 4.4).

## 2  Design overview

### 2.1  Topology

One ESXi host is attached to both leaves: standard vSwitch A over vmnic4 to **leaf-a eth1/5**, standard vSwitch B over vmnic5 to **leaf-b eth1/5**. The web server WEB_VM (10.0.1.1/24) sits in port group A_VLAN11 and is classified into **Web_EPG** by a static path on leaf-a with VLAN 11. The shared service BACKUP_VM (10.0.4.1/24) sits in port group B_VLAN13 and is classified into **SharedServices_EPG** by a static path on leaf-b with VLAN 13. The guide's drawing shows port e1/3; this plan uses eth1/5 on both leaves, as the guide's own Scenario 1 note instructs (decision D2).

![Figure 1 — Topology: leaves, host ports, the two VRFs and the virtual machines](Configure-VRF-Route-Leaking-NIP-diagrams/NIP-01-topology.png)

*Figure 1 — Topology: leaves, host ports, the two VRFs and the virtual machines.*

### 2.2  How the routes leak

Two VRFs never exchange routes by default. In this design the exchange is driven by the contract, and it happens only when all four conditions hold:

1. **The provider subnet is configured on the provider EPG**, not on its bridge domain, with scope *Shared between VRFs*: 10.0.4.254/24 on SharedServices_EPG. SharedServices_BD has no subnet of its own. An EPG that provides a shared service to other VRFs must carry the subnet itself; the subnet still acts as the pervasive gateway of the bridge domain.
2. **The consumer bridge-domain subnet is Shared between VRFs**: 10.0.1.254/24 on Presales_BD.
3. **The contract scope reaches across VRFs**: WebServices_Ct has scope **Tenant**. With the default scope, VRF, the contract would not apply between EPGs of different VRFs.
4. **SharedServices_EPG provides the contract and Web_EPG consumes it.**

When they hold, the APIC installs 10.0.4.0/24 into Presales_VRF and 10.0.1.0/24 into SharedServices_VRF, pointing at the fabric's spine proxy with the other VRF's rewrite VNID. The leaked routes are installed **only on the leaves that host an EPG of the contract**: 10.0.4.0/24 appears in Presales_VRF on leaf-a (Web_EPG) and not on leaf-b, and 10.0.1.0/24 appears in SharedServices_VRF on leaf-b. SharedServices_VRF itself is deployed only on leaf-b, the one leaf where SharedServices_EPG has a path.

![Figure 2 — Route leaking: the four conditions, and what each leaf's routing table holds](Configure-VRF-Route-Leaking-NIP-diagrams/NIP-02-route-leaking.png)

*Figure 2 — Route leaking: the four conditions, and what each leaf's routing table holds after the contract.*

### 2.3  How traffic is allowed

The same contract is the security policy between the two EPGs. WebServices_Ct has two subjects (decision D3):

- **WebServices_Ct-subj** with the filter **WebServices_Filter** — one entry, EtherType IP, IP protocol unspecified. It matches **every IP packet**.
- **Web_Ports_Subj** with the filter **Web_Ports_Filter** — HTTPS (TCP 443, stateful, established flag) and ICMP echo — with QoS priority level1.

Both subjects apply in both directions with reverse filter ports, so return traffic is permitted. Because WebServices_Filter matches all IP traffic, **every IP protocol is permitted between WEB_VM and BACKUP_VM**: ICMP, SSH, HTTP and HTTPS as in the guide, and also **Telnet (TCP 23) and FTP (TCP 20 and 21), which are allowed in both directions**. The guide expects Telnet and FTP to be denied; this design allows them (decision D3, tests T8 and T9 in Section 8.3). Web_Ports_Subj adds no permission of its own; it marks HTTPS and ICMP echo with QoS level1. Figure 3 shows the complete tenant policy of this change.

![Figure 3 — Tenant policy model: VRFs, bridge domains, EPGs, contract and filters](Configure-VRF-Route-Leaking-NIP-diagrams/NIP-03-tenant-policy-model.png)

*Figure 3 — Tenant policy model. [Terraform] / [Ansible] name the executor that writes each object to the APIC (ADR-023).*

## 3  Addressing, naming and parameters

### 3.1  Fabric nodes and ports

| Name | Role | Node ID | Pod | Serial | Model | Port used by this change |
|---|---|---|---|---|---|---|
| leaf-a | Leaf | 101 | 1 | TEP-1-101 | Nexus 9000v | eth1/5 → ESXi vmnic4 (vSwitch A) |
| leaf-b | Leaf | 102 | 1 | TEP-1-102 | Nexus 9000v | eth1/5 → ESXi vmnic5 (vSwitch B) |

### 3.2  Endpoint groups

| Parameter | Web_EPG (consumer) | SharedServices_EPG (provider) |
|---|---|---|
| Application profile | eCommerce_AP | eCommerce_AP |
| VRF / bridge domain | Presales_VRF / Presales_BD | SharedServices_VRF / SharedServices_BD |
| Gateway subnet | 10.0.1.254/24 on **Presales_BD**, Shared between VRFs | 10.0.4.254/24 on **the EPG**, Shared between VRFs |
| Physical domain | Sales_PhyDom, resolution Immediate, deployment Immediate | Sales_PhyDom, resolution Immediate, deployment Immediate |
| Static path | leaf-a (node 101) eth1/5, vlan-11, trunk (tagged) | leaf-b (node 102) eth1/5, vlan-13, trunk (tagged) |
| Contract | consumes WebServices_Ct | provides WebServices_Ct |
| Source-of-truth VLAN ID | 11 | 13 |
| Endpoint | WEB_VM 10.0.1.1/24 | BACKUP_VM 10.0.4.1/24 |

The source-of-truth VLAN ID is how the platform stores an EPG (as a VLAN record); it is not an APIC value. It equals the static path's VLAN by convention.

### 3.3  ESXi host (reference only — not configured by this change)

| vSwitch | Uplink | Port group | VLAN | Virtual machine |
|---|---|---|---|---|
| A | vmnic4 → leaf-a eth1/5 | A_VLAN11 | 11 | WEB_VM (web), 10.0.1.1/24, gateway 10.0.1.254 |
| B | vmnic5 → leaf-b eth1/5 | B_VLAN13 | 13 | BACKUP_VM (backup), 10.0.4.1/24, gateway 10.0.4.254 |

The guide's Step 20 moves BACKUP_VM's first network adapter to B_VLAN13. That is done in vCenter by the engineer before the functional tests (Section 8.3).

### 3.4  VLAN plan

| VLAN | Use | Pool / domain | Lab |
|---|---|---|---|
| 11 | Web_EPG static path, leaf-a eth1/5 | Sales_PhyPool 10–30, static / Sales_PhyDom | VRF route leaking (this document) |
| 13 | SharedServices_EPG static path, leaf-b eth1/5 | Sales_PhyPool 10–30, static / Sales_PhyDom | VRF route leaking (this document) |
| 51 | BGP_L3Out SVI, leaf-a eth1/4 | ExtL3_Pool 51–60 / ExtL3Dom | Transit routing |
| 55 | OSPF_L3Out SVI, leaf-b eth1/1 | ExtL3_Pool 51–60 / ExtL3Dom | Transit routing |
| 100–199 | Dynamic VMM encapsulation | vCenter_VMM_Pool / vCenter_VMM | L4-L7 PBR |

### 3.5  Prefixes and their policy

| Prefix | Configured on | Scope | VRF it is leaked into | Leaf where the leaked route appears |
|---|---|---|---|---|
| 10.0.1.0/24 (gateway 10.0.1.254) | Bridge domain Presales_BD | Shared between VRFs (not advertised externally) | SharedServices_VRF | leaf-b |
| 10.0.4.0/24 (gateway 10.0.4.254) | EPG SharedServices_EPG | Shared between VRFs (not advertised externally) | Presales_VRF | leaf-a |

## 4  Design decisions

### 4.1  Deviations from the reference lab guide

| # | The lab guide | This design | Reason |
|---|---|---|---|
| D1 | Tenant Sales; VRFs shown on the leaves as Sales:… | Tenant **sales** (lower case); the leaves show sales:Presales_VRF and sales:SharedServices_VRF | The platform's naming policy allows lower-case letters, digits and hyphens only. Same decision as the transit NIP. |
| D2 | Port e1/3 on both leaves | **eth1/5** on both leaves, with the interface selector **Host_Ports** under Leaf101_IntProf and Leaf102_IntProf | The guide's own Scenario 1 instruction. |
| D3 | One subject, WebServer_Subj, with the filters Basic_Fltr and Web_Fltr (Step 17 screenshot); ICMP, SSH, HTTP and HTTPS permitted, Telnet and FTP denied (Step 21) | **Two subjects**: WebServices_Ct-subj → WebServices_Filter (any IP) and Web_Ports_Subj → Web_Ports_Filter (HTTPS, ICMP echo; QoS level1) | Change-owner decision, 18 November 2026. **Consequence:** WebServices_Filter matches all IP traffic, so Telnet and FTP are permitted too (Section 8.3, T8–T9). |
| D4 | The bridge-domain step of the Create VRF wizard shows ARP Flooding enabled | ARP flooding **disabled** — the APIC default, so it is not set explicitly | Change-owner decision: ARP requests are resolved by unicast through the spine proxy (hardware proxy, with ARP glean for unknown endpoints) instead of being flooded in the bridge domain. |
| D5 | IP data-plane learning enabled (guide page 20) | IP data-plane learning **enabled** — the APIC default, so it is not set explicitly | Change-owner decision. The platform can set it (enabled / disabled) if a later change needs it disabled; see Section 4.2. |
| D6 | Add Physical Domain Association: only the domain is chosen | Domain association with resolution immediacy **Immediate** and deployment immediacy **Immediate** | Change-owner decision. Deployment Immediate programs the EPG's policy on the leaf at once, not when the first endpoint is learnt. |
| D7 | Static path: Deployment Immediacy On Demand, Mode Trunk | **Same**; immediacy not set (On Demand is the default), mode trunk (tagged) | As the guide's screenshot. |
| D8 | Presales_VRF, Presales_BD, Web_EPG, WebServices_Ct, Sales_PhyDom and the host access policies treated as preconfigured | **Every object specified**; nothing assumed | The APIC may be rebuilt from empty. |

### 4.2  Design rules

- **No protocol or policy defaults are configured explicitly.** A setting appears as a value in Section 6 only when it differs from the APIC default or the design depends on it. "Not set" means the APIC default applies. ARP flooding (disabled) and IP data-plane learning (enabled) are both defaults, so neither is stored.
- **The provider subnet lives on the provider EPG** (Scenario 1). SharedServices_BD carries no subnet. Moving it to the bridge domain is Scenario 2, out of scope.
- **Subnets are Shared between VRFs only.** Neither 10.0.1.254/24 nor 10.0.4.254/24 is Advertised Externally: no L3Out advertises them.
- **The contract decides where routes leak.** No other contract is provided or consumed across the two VRFs. vzAny and the APIC's per-VRF "leak routes" feature are not used.
- **IP data-plane learning of a bridge domain** can be set through the platform (enabled / disabled). This change does not use it: the default applies.

### 4.3  Coexistence with the other labs

The tenant also holds the objects of the transit routing and L4-L7 PBR labs. They are deployed by the same pipeline (the pipeline deploys everything the source of truth holds), but this change must not create, modify or delete any of them.

| Lab | Its objects (do not touch) |
|---|---|
| Transit routing | OSPF_L3Out, BGP_L3Out and everything under them; Cat_ExtNet, Nexus_ExtNet; DB_BD and both its subnets; FileServices_Fltr, FileServices_Ct; match rules and route map Uni-Route-Profile-OUT; ExtL3_Pool, ExtL3Dom, EXTERNAL_SWITCH_AAEP, ExtL3_IPG; selectors Ext_Nexus (leaf-a eth1/4) and Ext_Catalyst (leaf-b eth1/1); BGP route reflector, Pod_PG; spine-1. |
| L4-L7 PBR | vCenter_VMM, vCenter_VMM_Pool; DB_EPG, Backup_EPG, Backup_BD; FW_Ct and its filter Web_Fltr; the L4-L7 device, service graph FW_SGT and PBR policies. |

**Shared with the transit routing lab** — created by whichever change runs first, then left exactly as they are: tenant sales, Presales_VRF, leaf-a and leaf-b, the interface profiles Leaf101_IntProf and Leaf102_IntProf, the switch profiles Leaf101_SwProf and Leaf102_SwProf. **Shared with every lab:** Enable_CDP and Enable_LLDP, the fabric's standard CDP and LLDP policies, which every lab, project and NIP selects and none modifies or deletes; this change selects Enable_CDP on Host_Access_IPG (the transit NIP, its decision D10).

**Clash check:** VLANs 11 and 13 lie inside Sales_PhyPool and are used by no other lab. Port eth1/5 is used by no other lab (transit uses leaf-a eth1/4 and leaf-b eth1/1). The names of this change (SharedServices_VRF, SharedServices_BD, SharedServices_EPG, WebServices_Filter, Web_Ports_Filter, WebServices_Ct-subj, Web_Ports_Subj) do not exist in any other lab.

### 4.4  Changes to existing objects

The only attributes of existing objects this change may modify are listed here as **C1–C2**. Each is applied only after the change owner approves the pre-check (rule R4).

| # | Object | Attribute | From | To | Source |
|---|---|---|---|---|---|
| C1 | Presales_BD, subnet 10.0.1.254/24 | Scope | Private to VRF | **Shared between VRFs** | Guide Step 10 |
| C2 | Contract WebServices_Ct | Scope | VRF | **Tenant** | Guide Step 17 |

**Decisions taken by the change owner (18 November 2026)** — they replace the open questions of version 1.0:

| Question | Decision |
|---|---|
| Subjects of WebServices_Ct | The two subjects WebServices_Ct-subj and Web_Ports_Subj (D3). Basic_Fltr is not created. |
| IP data-plane learning on SharedServices_BD | Enabled (D5); the platform gained the enabled / disabled option. |
| Domain immediacy on both EPGs | Immediate / Immediate (D6). |
| ARP flooding on SharedServices_BD | Disabled (D4). |

### 4.5  Revision history

| Version | Date | Change | Deployed by |
|---|---|---|---|
| 1.0 | 18 November 2026 | First edition, Scenario 1 only. | Not deployed |
| 1.1 | 18 November 2026 | Change-owner decisions: contract subjects as stored (no Basic_Fltr, no WebServer_Subj); ARP flooding disabled; IP data-plane learning enabled; domain immediacy Immediate / Immediate. Changes C3 and C4 and the known differences K1–K4 withdrawn. Figures redrawn. | Not yet deployed |
| 1.2 | 18 November 2026 | States explicitly that Telnet and FTP are allowed between the two EPGs: security notice on the first page, Sections 2.3, Step 18 and 8.3, new rule R9. No configuration change. | Not yet deployed |
| 1.3 | 19 November 2026 | Figure 5 and Step 34 show both writers: the terraform_apply gate approves both, Ansible and Terraform; after approval the APIC backup, the Ansible prune, the Terraform apply and the Ansible apply, in that order; the read-only checks after them, and where the fault snapshot is taken. Figure 5 names the protocol of each step and shows every job that reads the APIC. No configuration change. | Not yet deployed |
| 1.4 | 20 November 2026 | Serial numbers of leaf-a and leaf-b (TEP-1-101, TEP-1-102): the values the APIC reports since its factory reset of 20 November 2026 (Sections 3.1 and 6.1, Appendix A); the source of truth already holds them. Appendix B: the agent implements the change set Configure-VRF-Route-Leaking-NIP.changeset.yaml, written with this document, and is asked in plain words; Prompts A–C withdrawn. No configuration change. | Not yet deployed |
| 1.5 | 23 November 2026 | Statements about what the source of truth held on a given date, or what the platform could do since a date, removed (security notice, Sections 1.3, 2.3, 4.1 D3/D5/D6, 4.2, 4.4, 7); Section 4.4 renamed Changes to existing objects. The document describes the change only; the pre-check reports the current state. No configuration change. Section 3.4: OSPF_L3Out's VLAN is 55 (transit routing NIP 1.5). | Pipeline 279 |
| 1.6 | 27 November 2026 | Sections 8.2 and 8.4: leaf-a, leaf-b and both spines are registered in the simulator; the fault families of unregistered switches (F1298 / F0699 / F1299 / F0749) no longer occur; relations to switch objects are shown unformed with no fault. No configuration change. | Not yet deployed |
| 1.7 | 30 November 2026 | Enable_CDP and Enable_LLDP are the fabric's standard CDP and LLDP policies, shared by every lab, project and NIP (change-owner rule): Section 4.3 and Step 7. No configuration change. | Not deployed (text only) |
| 1.8 | 8 December 2026 | No change to the design or the objects. Section 7: in the lab the pipeline re-arms the configuration backup itself (Step 31); after an APIC reload one pipeline rebuilds the whole configuration from the source of truth, and the plan to expect. Done on 8 December 2026, after the APIC's configuration database failed, and verified (Section 8.1, 13 of 13). | Pipeline 408 (rebuild) |

## 5  Implementation rules

These rules apply to whoever implements Section 6, whether an engineer or the platform's AI agent.

| Rule | Requirement |
|---|---|
| R1 — Through the platform only | Enter every object as intent in the source of truth through the platform. Do not configure the APIC directly. Do not edit the generated YAML, the Terraform code or the Ansible executor. |
| R2 — Verify before configuring | Before any change, check every step of Section 6 against the source of truth and mark each object **Present** (exists with the values given), **Missing** (does not exist) or **Different** (exists with another value: give both values, and name the C item of Section 4.4 if one matches). Report the result phase by phase, with a total, and make no change. |
| R3 — Configure only what is missing | After the change owner approves the pre-check, create only the objects marked Missing, in the order of Section 6, one object at a time. Read each object back after writing it: a successful response is not proof that it was stored. |
| R4 — Change only C1–C2 | Never modify or delete an existing object, except the attributes listed as C1–C2 in Section 4.4, and only if the change owner approved them. Any other difference is reported and left as it is until the owner decides. |
| R5 — Stay in scope | Do not touch the system tenants common, infra and mgmt, or any object of Section 4.3. Objects shared with the transit lab are created only if missing and otherwise left exactly as they are. Nothing from Scenario 2 is configured. |
| R6 — Defaults stay unset | A setting this document marks "not set" is not written, even with its default value. |
| R7 — Deployment belongs to the engineer | Do not start, retry, approve or cancel a pipeline. Writes through the platform start pipelines by themselves (Section 7); that is expected. |
| R8 — No assumptions | If a value needed for a step is not in this document, ask. Do not assume a default. |
| R9 — Telnet and FTP stay allowed | WebServices_Ct allows all IP traffic, Telnet and FTP included (D3). This is the approved design, not a defect: do not add, remove or change a subject, filter or filter entry to block Telnet or FTP, and do not report it as a difference. |

## 6  Implementation procedure

The steps follow the ACI dependency order: an object is configured only after every object it references.

| Phase | Objects | Depends on |
|---|---|---|
| 6.1 Fabric inventory | leaf-a, leaf-b; port eth1/5 on both | — |
| 6.2 Access policies | VLAN pool → physical domain → AAEP → CDP policy → policy group → selectors Host_Ports → switch profiles | 6.1 |
| 6.3 Consumer side and contract | Tenant → Presales_VRF → Presales_BD → filters → WebServices_Ct → Web_EPG → domain → static path → consumed contract | 6.2 |
| 6.4 Provider side | SharedServices_VRF → SharedServices_BD → SharedServices_EPG → domain → EPG subnet → static path → provided contract | 6.2, 6.3 |

### 6.1  Fabric inventory

The platform refuses a static path or a switch profile that names a node it does not know. Shared with the transit routing lab: create only what is missing.

#### Step 1 — Register the leaf leaf-a

| Setting | Value |
|---|---|
| Name | leaf-a |
| Node ID | 101 |
| Pod | 1 |
| Role | leaf |
| Serial number | TEP-1-101 |
| Model | Nexus 9000v |

#### Step 2 — Register the leaf leaf-b

| Setting | Value |
|---|---|
| Name | leaf-b |
| Node ID | 102 |
| Pod | 1 |
| Role | leaf |
| Serial number | TEP-1-102 |
| Model | Nexus 9000v |

#### Step 3 — Register the host ports

| Switch | Port | State | Connects to |
|---|---|---|---|
| leaf-a | eth1/5 | Enabled | ESXi vmnic4, vSwitch A |
| leaf-b | eth1/5 | Enabled | ESXi vmnic5, vSwitch B |

The other ports of these leaves (eth1/4 on leaf-a, eth1/1 on leaf-b) belong to the transit lab; leave them as they are.

### 6.2  Access policies

APIC location: Fabric > Access Policies. The chain runs from the VLAN to the port; Figure 4 shows it with the two EPGs that use it.

![Figure 4 — Access policies: from the VLAN pool to eth1/5, and the EPGs that use them](Configure-VRF-Route-Leaking-NIP-diagrams/NIP-04-access-policies.png)

*Figure 4 — Access policies: from the VLAN pool to eth1/5, and the EPGs that use them.*

#### Step 4 — Create the VLAN pool Sales_PhyPool

| Setting | Value |
|---|---|
| Name | Sales_PhyPool |
| Allocation mode | Static |
| Encapsulation block | VLAN 10 – 30 |
| Block role | External |

#### Step 5 — Create the physical domain Sales_PhyDom

| Setting | Value |
|---|---|
| Name | Sales_PhyDom |
| VLAN pool | Sales_PhyPool (static) |

#### Step 6 — Create the AAEP HOST_AAEP

| Setting | Value |
|---|---|
| Name | HOST_AAEP |
| Domain | Sales_PhyDom (physical domain) |

#### Step 7 — CDP interface policy Enable_CDP (the fabric's standard CDP policy, shared by every lab)

| Setting | Value |
|---|---|
| Name | Enable_CDP |
| Admin state | Enabled |

The fabric's standard CDP policy: every lab, project and NIP that needs CDP selects Enable_CDP, and none creates another. Created by whichever change runs first; create it only if it is missing, and never modify or delete it.

#### Step 8 — Create the leaf access-port policy group Host_Access_IPG

| Setting | Value |
|---|---|
| Name | Host_Access_IPG |
| Type | Leaf Access Port |
| AAEP | HOST_AAEP |
| CDP policy | Enable_CDP (transit NIP, its decision D10) |
| Other interface policies | not set (APIC defaults) |

#### Step 9 — Create the selector Host_Ports in the interface profile Leaf101_IntProf

| Setting | Value |
|---|---|
| Interface profile | Leaf101_IntProf (shared with the transit lab: create only if missing) |
| Interface selector | Host_Ports |
| Selector type | Range |
| Port block | blk1: card 1, port 5 to card 1, port 5 (eth1/5) |
| Policy group | Host_Access_IPG |

The profile already holds the transit lab's selector Ext_Nexus (eth1/4). Do not change it.

#### Step 10 — Create the selector Host_Ports in the interface profile Leaf102_IntProf

| Setting | Value |
|---|---|
| Interface profile | Leaf102_IntProf (shared with the transit lab: create only if missing) |
| Interface selector | Host_Ports |
| Selector type | Range |
| Port block | blk1: card 1, port 5 to card 1, port 5 (eth1/5) |
| Policy group | Host_Access_IPG |

The profile already holds the transit lab's selector Ext_Catalyst (eth1/1). Do not change it.

#### Step 11 — Switch profile Leaf101_SwProf (shared with the transit lab)

| Setting | Value |
|---|---|
| Switch profile | Leaf101_SwProf |
| Leaf selector | Leaf101_Sel, type Range |
| Node block | blk1: node 101 to node 101 |
| Interface profile | Leaf101_IntProf |

#### Step 12 — Switch profile Leaf102_SwProf (shared with the transit lab)

| Setting | Value |
|---|---|
| Switch profile | Leaf102_SwProf |
| Leaf selector | Leaf102_Sel, type Range |
| Node block | blk1: node 102 to node 102 |
| Interface profile | Leaf102_IntProf |

### 6.3  Consumer side and contract

APIC location: Tenants > sales.

#### Step 13 — Tenant sales (shared with the transit lab)

| Setting | Value |
|---|---|
| Name | sales |
| Description | Workbook PBR/L3Out inventory imported; ready for fresh Terraform plan |

#### Step 14 — VRF Presales_VRF (shared with the transit lab)

| Setting | Value |
|---|---|
| Tenant | sales |
| Name | Presales_VRF |
| Description | Presales consumer VRF |
| Other settings | not set (APIC defaults: policy control enforced, ingress) |

#### Step 15 — Bridge domain Presales_BD with its shared subnet (C1)

| Setting | Value |
|---|---|
| Tenant / VRF | sales / Presales_VRF |
| Name | Presales_BD |
| Unicast routing | Enabled |
| Subnet | 10.0.1.254/24 |
| Subnet scope | **Shared between VRFs** only (not Advertised Externally, not Private) |
| Subnet description | Presales consumer BD subnet shared between VRFs |
| Other settings | not set (APIC defaults) |

If Presales_BD exists with the subnet Private to VRF, the scope is the one attribute this step changes (C1, guide Step 10). On the consumer side the bridge-domain subnet must be shared so that it is leaked to the provider's VRF.

#### Step 16 — Filter WebServices_Filter

| Setting | Value |
|---|---|
| Name | WebServices_Filter |
| Description | not set |

| Entry | EtherType | IP protocol | Ports | Stateful |
|---|---|---|---|---|
| default | IP | unspecified (any) | — | No |

This entry matches every IP packet (D3).

#### Step 17 — Filter Web_Ports_Filter

| Setting | Value |
|---|---|
| Name | Web_Ports_Filter |
| Description | HTTPS + ICMP echo, created via MCP create_filter |

| Entry | EtherType | IP protocol | Destination ports | ICMP type | TCP flags | Stateful | Apply to fragments |
|---|---|---|---|---|---|---|---|
| https | IP | TCP | 443 – 443 | — | est (established) | Yes | No |
| icmp-echo | IP | ICMP | — | echo | — | No | No |

#### Step 18 — Contract WebServices_Ct (C2)

| Setting | Value |
|---|---|
| Name | WebServices_Ct |
| Scope | **Tenant** (C2) |
| QoS class | not set (Unspecified) |
| Description | Shared services route leaking contract |

| Subject | Filter | Apply both directions | Reverse filter ports | QoS priority |
|---|---|---|---|---|
| WebServices_Ct-subj | WebServices_Filter | not set (default: yes) | not set (default: yes) | not set |
| Web_Ports_Subj | Web_Ports_Filter | Yes | Yes | level1 |

The contract has exactly these two subjects, in this form. **Telnet and FTP are allowed by this contract**: WebServices_Ct-subj permits every IP protocol (D3). Do not add a subject, filter or entry to block them (R9). The tenant-wide scope is what lets the contract apply between EPGs of different VRFs (guide Step 17).

#### Step 19 — EPG Web_EPG

| Setting | Value |
|---|---|
| Application profile | eCommerce_AP (created with the first EPG if missing) |
| Name | Web_EPG |
| Bridge domain | Presales_BD |
| Source-of-truth VLAN ID | 11 |
| Description | Presales web consumer EPG |
| Other settings | not set (APIC defaults) |

#### Step 20 — Associate Web_EPG with the physical domain Sales_PhyDom

| Setting | Value |
|---|---|
| EPG | Web_EPG |
| Domain | Sales_PhyDom (physical) |
| Resolution immediacy | **Immediate** (D6) |
| Deployment immediacy | **Immediate** (D6) |

#### Step 21 — Static path of Web_EPG

| Setting | Value |
|---|---|
| Path type | Port |
| Node | leaf-a (node 101), pod 1 |
| Path | eth1/5 (card 1, port 5) |
| Port encapsulation | vlan-11 |
| Mode | Trunk (tagged) |
| Deployment immediacy | not set (On Demand) |

#### Step 22 — Web_EPG consumes WebServices_Ct

| Setting | Value |
|---|---|
| EPG | Web_EPG |
| Consumed contract | WebServices_Ct |
| Provided contracts | None |

### 6.4  Provider side — the shared service

These are the guide's Steps 2–9, 12 and 16.

#### Step 23 — Create the VRF SharedServices_VRF

| Setting | Value |
|---|---|
| Tenant | sales |
| Name | SharedServices_VRF |
| Description | Shared services VRF for route leaking scenario |
| Other settings | not set (APIC defaults: policy control enforced, ingress, IP data-plane learning enabled — as the guide's screenshot) |

#### Step 24 — Create the bridge domain SharedServices_BD

| Setting | Value |
|---|---|
| Tenant / VRF | sales / SharedServices_VRF |
| Name | SharedServices_BD |
| Unicast routing | Enabled |
| Subnet | **None** — the provider subnet is configured on the EPG (Step 27) |
| ARP flooding | **Disabled** — not set; disabled is the APIC default (D4) |
| IP data-plane learning | **Enabled** — not set; enabled is the APIC default (D5) |
| Other settings | not set (APIC defaults: L2 unknown unicast hardware proxy, BD MAC 00:22:BD:F8:19:FF) |

With ARP flooding disabled and L2 unknown unicast on hardware proxy, an ARP request for a known endpoint is forwarded as unicast, and one for an unknown endpoint goes to the spine proxy, which gleans it; ARP is not flooded in the bridge domain.

The platform stores a bridge domain without a subnet as a placeholder record. That is a platform detail; no subnet is rendered for it.

#### Step 25 — Create the EPG SharedServices_EPG

| Setting | Value |
|---|---|
| Application profile | eCommerce_AP |
| Name | SharedServices_EPG |
| Bridge domain | SharedServices_BD |
| Source-of-truth VLAN ID | 13 |
| Description | Shared services provider EPG |
| Other settings | not set (APIC defaults: QoS Level3, intra-EPG isolation unenforced, preferred group exclude, admin up — as the guide's screenshot) |

#### Step 26 — Associate SharedServices_EPG with the physical domain Sales_PhyDom

| Setting | Value |
|---|---|
| EPG | SharedServices_EPG |
| Domain | Sales_PhyDom (physical) |
| Resolution immediacy | **Immediate** (D6) |
| Deployment immediacy | **Immediate** (D6) |

The domain association specifies the physical resources the EPG can use (guide Step 7).

#### Step 27 — Create the EPG subnet 10.0.4.254/24

| Setting | Value |
|---|---|
| EPG | SharedServices_EPG |
| Default gateway IP | 10.0.4.254/24 |
| Scope | **Shared between VRFs** only (not Advertised Externally) |
| Treat as virtual IP / No default SVI gateway / Querier IP | not set |

The EPG subnet works as the pervasive gateway of SharedServices_BD, like a bridge-domain subnet. An EPG that provides a shared service to other VRFs must have its subnet under the EPG, not under the bridge domain (guide Step 9).

#### Step 28 — Static path of SharedServices_EPG

| Setting | Value |
|---|---|
| Path type | Port |
| Node | leaf-b (node 102), pod 1 |
| Path | eth1/5 (card 1, port 5) — the guide's eth1/3 (D2) |
| Port encapsulation | vlan-13 |
| Mode | Trunk (tagged) |
| Deployment immediacy | not set (On Demand, as the guide's screenshot) |
| PTP | not set (disabled) |

This is what deploys SharedServices_VRF to leaf-b: a VRF appears on a leaf only once an EPG of it has a path there (guide Steps 11–13).

#### Step 29 — SharedServices_EPG provides WebServices_Ct

| Setting | Value |
|---|---|
| EPG | SharedServices_EPG |
| Provided contract | WebServices_Ct |
| Consumed contracts | None |

From this step on, the four conditions of Section 2.2 hold and the routes are leaked (guide Step 18).

## 7  Deployment (engineer)

Carried out by the engineer, not the AI agent (rule R7). Commands run from the repository root. Figure 5 shows the path from intent to the APIC.

![Figure 5 — Implementation flow: intent in Nautobot, a pipeline per write, deployment after approval](Configure-VRF-Route-Leaking-NIP-diagrams/NIP-05-implementation-flow.png)

*Figure 5 — Implementation flow: intent in Nautobot, a pipeline per write, and after approval backup, Ansible prune, Terraform apply and Ansible apply, in that order. The blue labels name the protocol of each step.*

**Pipelines start by themselves.** Every platform write that changes tenant sales starts a pipeline within seconds: a change stored on the tenant fires Nautobot's webhook, and a write to a VRF, bridge domain, subnet or EPG marks the tenant so that it fires too. Each pipeline renders the whole tenant as it is in Nautobot when the pipeline starts, so only the **newest** one carries the complete change. A session of the agent can therefore leave several pipelines waiting at their approval gate. If the pre-check finds everything Present, the agent writes nothing and no pipeline starts.

#### Step 30 — Pre-change checks

- The lab containers are running: Nautobot with its worker, GitLab and its runner, Vault, OPA, MinIO and the MCP server. The worker sends the webhook; if it is down, no pipeline starts.
- The source-of-truth schema is complete: `python platform/workflows/scripts/bootstrap_nautobot.py --verify` prints OK.
- The APIC is reachable and its login, read from Vault, still works.

#### Step 31 — Re-arm the configuration backup (only after an APIC reload)

Every apply is preceded by an APIC configuration backup, and a reload removes the APIC's AES export passphrase. Without it the backup fails closed and nothing is applied. In the lab the pipeline does this itself (CI variable APIC_AUTO_ARM_ENCRYPTION=true, never set for a customer APIC); run the commands below only where that variable is not set.

```
source platform/terraform/aci/scripts/load-vault-creds.sh
python platform/workflows/scripts/apic_backup.py --enable-encryption
```

#### Step 32 — Identify the pipeline to review

Wait until the agent reports that it has finished. In GitLab, project root/nautobot-infra-automation > Build > Pipelines, the newest pipeline with source *trigger* is the one to review; its jobs and approval gate are in its ACI child pipeline. If the agent wrote nothing, or reported that marking the tenant failed ("NO pipeline starts by itself"), and the APIC must still be brought in line with the source of truth (for example after a rebuild), start one: Run pipeline on branch **copilot/aci-platform-comparison** with no variables (ACI only).

#### Step 33 — Review the plan

```
cd reasoning
$env:PYTHONPATH = 'src'
.venv/Scripts/python -m platform_reasoning review-plan
```

Without --pipeline it reviews the newest pipeline whose terraform_apply waits for approval, which is the one to review. Read also the Terraform plan and the artifacts `ansible-check.txt` and `ansible-prune-plan.txt` of the ansible_owner_plan job. Most of this change is written by Ansible (EPGs, subnets, static paths, domain associations, contracts, filters, selectors); Terraform writes the VRFs, the bridge domains and the access foundation.

**Expected:** creations for what the pre-check found Missing, and the approved C items as changes; nothing removed. On an APIC already in line with the source of truth: no change at all. No change or removal of any object of Section 4.3. Anything else: decline.

#### Step 34 — Approve the newest pipeline, decline the others

Approve the manual terraform_apply job of the newest pipeline. Despite its name, it is the single approval gate and **approves both writers, Ansible and Terraform**. After approval the APIC is changed in this order:

1. **APIC configuration backup** of the fabric as it is (artifact apic-backup.json). No completed backup, no apply.
2. **Ansible prune:** Ansible deletes the objects it owns that are no longer declared, exactly as listed in the ansible-prune-plan.txt you reviewed. Removals go first, so no Ansible object still uses a Terraform object that step 3 deletes.
3. **Terraform** applies its saved plan: the foundation classes (tenant, VRFs, bridge domains and the access foundation: VLAN pool, domain, AAEP, interface policies, interface and switch profiles).
4. **ansible_owner_apply:** Ansible creates and updates its objects: application profile, EPGs, BD and EPG subnets, domain bindings, static paths, filters, the contract and its subjects, provide / consume, and the interface selectors. For this change most objects are Ansible's.

After that the pipeline only reads: ansible_configure checks that every tenant of the generated YAML exists on the APIC (despite its name it configures nothing), pyats_verify checks independently that the tenants and VRFs exist, and verify_apic_faults compares the APIC faults with the snapshot taken in terraform_plan, before anything changed.

Decline every older pipeline of the session **by cancelling its terraform_apply job, not the pipeline**. Cancelling the job lets the pipeline record `not_applied` on the tenant; cancelling the whole pipeline leaves the gate approvable. Applies are serialized, never parallel.

#### Step 35 — Post-change checks

```
$env:PLATFORM_ENVIRONMENT = 'simulator'
.venv/Scripts/python -m platform_reasoning diagnose --tenant sales --environment simulator
```

Repeat with --object for SharedServices_VRF, SharedServices_BD, SharedServices_EPG, Web_EPG, Presales_BD and WebServices_Ct. See Section 8.2 for the expected result.

**If the APIC is reloaded or restored empty.** Nothing in this document is entered again. Once the APIC is back with its switches registered, one ACI pipeline started from the source of truth (Step 32) recreates the whole configuration: this change and the other labs of Section 4.3 together. In the plan (Step 33) expect creations, and in-place changes only to the registrations of the four switches: the APIC keeps them through a reload but drops the platform's label (annotation), which Terraform sets again; nothing removed, in Terraform or in ansible-prune-plan.txt. Measured on 8 December 2026, after the APIC's configuration database failed and the APIC was restarted empty: pipeline 408 created 67 objects through Terraform and 96 through Ansible, with no new configuration fault, and all 13 checks of Section 8.1 were OK. Procedure: knowledge/runbooks/Demo-Rebuild-From-Nautobot.md.

## 8  Verification

### 8.1  Configuration on the APIC

| APIC location | Expected |
|---|---|
| Fabric > Access Policies > Pools > VLAN | Sales_PhyPool, static, 10–30 |
| Fabric > Access Policies > Physical and External Domains > Physical Domains | Sales_PhyDom with Sales_PhyPool |
| Fabric > Access Policies > Policies > Global > AAEP | HOST_AAEP with Sales_PhyDom |
| Fabric > Access Policies > Interfaces > Leaf Interfaces > Policy Groups > Leaf Access Port | Host_Access_IPG with HOST_AAEP and CDP policy Enable_CDP |
| Fabric > Access Policies > Interfaces > Leaf Interfaces > Profiles | Leaf101_IntProf and Leaf102_IntProf each with selector Host_Ports (1/5) → Host_Access_IPG, next to the transit selectors |
| Tenants > sales > Networking > VRFs | Presales_VRF and SharedServices_VRF |
| Tenants > sales > Networking > Bridge Domains > Presales_BD > Subnets | 10.0.1.254/24, scope Shared between VRFs |
| Tenants > sales > Networking > Bridge Domains > SharedServices_BD | VRF SharedServices_VRF; ARP flooding disabled; IP data-plane learning enabled; no subnets |
| Tenants > sales > Application Profiles > eCommerce_AP > Web_EPG | BD Presales_BD; domain Sales_PhyDom (Immediate / Immediate); static port leaf-a eth1/5 vlan-11; Contracts: WebServices_Ct consumed, state formed |
| Tenants > sales > Application Profiles > eCommerce_AP > SharedServices_EPG | BD SharedServices_BD; subnet 10.0.4.254/24 Shared between VRFs; domain Sales_PhyDom (Immediate / Immediate); static port leaf-b eth1/5 vlan-13; Contracts: WebServices_Ct provided, state formed |
| Tenants > sales > Contracts > Standard > WebServices_Ct > Policy | Scope Tenant; subjects WebServices_Ct-subj (WebServices_Filter) and Web_Ports_Subj (Web_Ports_Filter, priority level1) |
| Tenants > sales > Contracts > Filters | WebServices_Filter (one entry, IP, unspecified); Web_Ports_Filter (https 443 stateful, icmp echo) |

### 8.2  Platform checks

Each diagnose run shows [ok] on layers 1 to 3 (intent, rendered YAML, deployment plan). The pipeline's verify_apic_faults job compares the faults before and after the apply: **no new fault** beyond the known simulator families:

- F0546 “port down” on leaf ports with nothing connected: not configuration faults (the fault check ignores them).
- The ten L4-L7 faults (missing-cdev, no vCenter) of the PBR lab, which the same pipeline deploys.

leaf-a and leaf-b are registered and active. This simulator nevertheless shows relations to switch objects (static paths, L3Out paths and nodes) as `unformed`, with no fault; relations to policy objects are `formed`. That is the simulator's display, not a missing switch.

On a physical fabric, a fault on Web_EPG or SharedServices_EPG such as F0467 (invalid path or VLAN) means a broken link in the chain of Figure 4 and must be investigated.

### 8.3  Functional tests (physical lab only)

These tests need real switches and the ESXi host, with BACKUP_VM's first adapter on B_VLAN13 (guide Step 20). They reproduce the guide's verification, with this plan's names (D1, D2) and contract (D3). Because the contract allows all IP traffic, **T8 (Telnet) and T9 (FTP) are expected to succeed**, where the guide expects them to fail.

| # | On | Command | Expected result |
|---|---|---|---|
| T1 | leaf-a, leaf-b | show vrf | sales:SharedServices_VRF on leaf-b only; sales:Presales_VRF on both |
| T2 | leaf-a | show ip route vrf sales:Presales_VRF | 10.0.4.0/24 attached, pervasive, via the spine proxy in overlay-1, with a rwVnid (leaked) |
| T3 | leaf-b | show ip route vrf sales:SharedServices_VRF | 10.0.4.0/24 and 10.0.4.254/32 local; 10.0.1.0/24 leaked with a rwVnid |
| T4 | leaf-b | show ip route vrf sales:Presales_VRF | No 10.0.4.0/24: the leak goes only to leaves with an EPG of the contract |
| T5 | web | ping backup | Success (10.0.4.1) |
| T6 | web | ssh backup | Password prompt |
| T7 | web | curl http://backup · curl -k https://backup | "Server IP address is 10.0.4.1" for both |
| T8 | web | telnet backup | **Reaches BACKUP_VM** (connection refused or a login prompt, depending on the server): permitted by WebServices_Filter. The guide expects a failure; this design permits all IP (D3). |
| T9 | web | ftp backup | **Reaches BACKUP_VM**, for the same reason. The guide expects a failure (D3). |

### 8.4  Limits of the lab simulator

The demo APIC is a simulator. leaf-a, leaf-b and both spines are registered, but they are simulated and pass no traffic. It stores and validates every object above, and shows relations to switch ports as unformed (Section 8.2). No leaked route can be checked on a leaf and no ping works, so the functional tests in Section 8.3 cannot be run in this lab. That is a property of the lab, not of the design or the platform.

## 9  Rollback

- **APIC:** every apply is preceded by a configuration backup, kept as the pipeline artifact apic-backup.json. Restore it with the runbook knowledge/runbooks/ACI-Restore-From-Pre-Apply-Backup.md.
- **Source of truth:** objects added under rule R3 and changes made under C1–C2 are reverted only on an explicit request from the change owner, never automatically. Reverting C2 or removing the provided or consumed contract stops the route leak at once.

## Appendix A — Object checklist in dependency order

One row per object, in the order of Section 6. Use it for the pre-check of rule R2.

| Object | Type | Key values | Step |
|---|---|---|---|
| leaf-a | Fabric node | 101, pod 1, leaf, TEP-1-101 | 1 |
| leaf-b | Fabric node | 102, pod 1, leaf, TEP-1-102 | 2 |
| leaf-a eth1/5, leaf-b eth1/5 | Fabric ports | enabled | 3 |
| Sales_PhyPool | VLAN pool | static, 10–30, external | 4 |
| Sales_PhyDom | Physical domain | Sales_PhyPool | 5 |
| HOST_AAEP | AAEP | Sales_PhyDom | 6 |
| Enable_CDP | CDP interface policy | admin state enabled — shared | 7 |
| Host_Access_IPG | Leaf access-port policy group | HOST_AAEP, CDP Enable_CDP | 8 |
| Leaf101_IntProf / Host_Ports | Interface profile / selector | 1/5, Host_Access_IPG | 9 |
| Leaf102_IntProf / Host_Ports | Interface profile / selector | 1/5, Host_Access_IPG | 10 |
| Leaf101_SwProf | Switch profile | node 101, Leaf101_IntProf — shared | 11 |
| Leaf102_SwProf | Switch profile | node 102, Leaf102_IntProf — shared | 12 |
| sales | Tenant | — shared | 13 |
| Presales_VRF | VRF | — shared | 14 |
| Presales_BD | Bridge domain + subnet | 10.0.1.254/24 Shared between VRFs (C1) | 15 |
| WebServices_Filter | Filter | default: IP, unspecified | 16 |
| Web_Ports_Filter | Filter | https 443 stateful est; icmp echo | 17 |
| WebServices_Ct | Contract | scope Tenant (C2); WebServices_Ct-subj → WebServices_Filter; Web_Ports_Subj → Web_Ports_Filter, level1 | 18 |
| Web_EPG | EPG | eCommerce_AP, Presales_BD, VLAN ID 11 | 19 |
| Web_EPG → Sales_PhyDom | Domain association | physical, Immediate / Immediate | 20 |
| Web_EPG static path | Static path | leaf-a eth1/5, vlan-11, trunk | 21 |
| Web_EPG → WebServices_Ct | Consumed contract | — | 22 |
| SharedServices_VRF | VRF | — | 23 |
| SharedServices_BD | Bridge domain | SharedServices_VRF, no subnet; ARP flooding and IP data-plane learning not set | 24 |
| SharedServices_EPG | EPG | eCommerce_AP, SharedServices_BD, VLAN ID 13 | 25 |
| SharedServices_EPG → Sales_PhyDom | Domain association | physical, Immediate / Immediate | 26 |
| 10.0.4.254/24 | EPG subnet | SharedServices_EPG, Shared between VRFs | 27 |
| SharedServices_EPG static path | Static path | leaf-b eth1/5, vlan-13, trunk | 28 |
| SharedServices_EPG → WebServices_Ct | Provided contract | — | 29 |

## Appendix B — Using this document with the platform's AI agent

The platform's AI agent does not interpret the prose of this document. It implements the **change set** written together with it, Configure-VRF-Route-Leaking-NIP.changeset.yaml: the same steps as data, each with the exact platform call and the values to check, at the same version as this document. Readers of this document need neither the change set nor any step or item numbers.

In VS Code Copilot Chat, Agent mode, persona Network Platform Operator, in plain words:

| You type | The agent |
|---|---|
| Check the VRF leaking NIP | Compares every step with the source of truth and reports what is already in place, what is missing and what is different. For each change to an existing setting (Section 4.4) it asks a yes/no question. It writes nothing. |
| Yes, implement it | Creates only what is missing and the changes you approved, in the order of Section 6, reads each one back, and names the pipeline to review. It never approves or cancels a pipeline: deployment stays with the engineer (Section 7). |
| What will it change on the APIC? | Shows the plan of that pipeline, before anyone approves it. |
| Is the APIC as the NIP says? | After the approved apply, checks the table of Section 8.1 against the APIC's read-back, row by row. |
