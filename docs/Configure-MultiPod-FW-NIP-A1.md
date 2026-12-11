# Configure the Multi-Pod Firewall — Model A1 (Anycast Cluster) — Network Implementation Plan (NIP)

*Cisco ACI · tenant sales · MP_IT_EPG → MP_WEB_EPG through the ASA cluster MP_FW, one unit per pod, one-arm, anycast PBR*

|  |  |
|---|---|
| Document | Network Implementation Plan (NIP) |
| Change | Policy-based redirect of SSH, HTTP and HTTPS between the IT clients and the web servers through an ASA cluster stretched across two pods, with one anycast destination |
| Variant | **Model A1**: one cluster unit per pod (1 + 1), spanned EtherChannel, one-arm. Deployed on the base Prepare-MultiPod-FW-Base-NIP. Other models (A2, B, C) replace it on the same base, one at a time. |
| Version / date | 1.0 · 11 December 2026 (revision history: Section 4.5) |
| Prepared by | Network Platform Engineering |
| Reference | ACI Multi-Pod — Anycast PBR to an ASA Cluster (design document v13), Model A. Where this document differs from it, this document prevails (Section 4). |
| Implemented through | The Network Platform Engineering Platform: intent in Nautobot, deployment by the GitLab pipeline. No configuration is entered on the APIC by hand. |
| Not in this document | The base's objects (its own NIP); the ASA cluster's own configuration; the Inter-Pod Network; credentials of any kind |

> **No IP SLA tracking and no health group (decision D5).** The reference design's Phase 3 tracks the anycast destination with an IP SLA policy and a health group. APIC 6.2 refuses both on an anycast redirect policy (measured: HTTP 400, "IPSLA tracking and Anycast is not supported"), as Cisco's anycast guidance states. The cluster's health is the cluster's own job (its control link and spanned EtherChannel). If a unit fails, its link goes down and the fabric withdraws that pod's copy of the anycast endpoint; the spines then use the other pod's copy, which Cisco's anycast guidance says is installed "only … when the local instance of the service goes down". For the same reason the redirect policy has no threshold (decision D6): with no tracking, a threshold never acts.

## 1  Introduction

### 1.1  Purpose

This document deploys **Model A1** of the multi-pod firewall design: one ASA cluster whose two units sit in different pods, each attached by a spanned EtherChannel (a vPC) to its pod's leaf pair. The fabric redirects SSH, HTTP and HTTPS from MP_IT_EPG to MP_WEB_EPG to **one anycast destination**, 10.0.20.10 / 00:50:56:AA:00:10, which both units answer: each pod's traffic goes to its local unit. All other traffic between the two tiers stays direct.

### 1.2  Scope

**In scope:** the firewall's ports (four vPC policy groups and A1's own interface and switch profiles), the cluster control link (a Layer 2 bridge domain and EPG on both pods' vPCs), the anycast redirect policy MP_FW_PBR, the L4-L7 device MP_FW with its concrete devices FW-DC1 (pod 1) and FW-DC2 (pod 2), the service graph MP_FW_PBR_SGT, and its attachment to the base's subject Redirect_FW (change C1).

**Out of scope:** the base's objects; Models A2, B and C; the ASA configuration; the IPN and pod 2's spines; the system tenants; the objects of the other labs (Section 4.3).

### 1.3  Starting point

**The multi-pod base is in place** (Prepare-MultiPod-FW-Base-NIP, every step Present): leaf-c and leaf-d, MP_FW_PhyPool / MP_FW_PhyDom / MP_FW_AAEP, Leaf201-202_vPC, MP_FW_SVC_BD, MultiPod_AP with MP_IT_EPG and MP_WEB_EPG, and MP_IT-Web_Ct with its subject Redirect_FW without a service graph. No other model is deployed.

## 2  Design overview

### 2.1  Topology

| Pod | Leaves | Cluster unit | Data (spanned EtherChannel) | Cluster control link |
|---|---|---|---|---|
| 1 | leaf-a, leaf-b (101–102) | FW-DC1 | eth1/20 on both, MP_FW_DATA_Pod1_vPC | eth1/21 on both, MP_FW_CCL_DC1_vPC |
| 2 | leaf-c, leaf-d (201–202) | FW-DC2 | eth1/20 on both, MP_FW_DATA_Pod2_vPC | eth1/21 on both, MP_FW_CCL_DC2_vPC |

The two concrete devices are path holders, one per pod; the cluster is a single logical firewall MP_FW with one cluster interface FW_OneArm on vlan-220. The cluster control link (192.168.255.0/24, the units' own network) is stretched across the pods in the Layer 2 bridge domain MP_FW_CCL_BD on vlan-229.

### 2.2  How the redirect works

The contract MP_IT-Web_Ct's subject Redirect_FW carries the service graph MP_FW_PBR_SGT. Its node N1 (MP_FW, routed, GoTo) has both connectors on FW_OneArm in MP_FW_SVC_BD with the redirect policy MP_FW_PBR: one anycast destination. The ingress leaf rewrites the destination MAC to 00:50:56:AA:00:10 and forwards the packet in MP_FW_SVC_BD; the firewall inspects it and routes it back out of the same interface to its gateway 10.0.20.1. IP addresses are not changed.

### 2.3  What is permitted directly, and what is dropped

SSH, HTTP and HTTPS from MP_IT_EPG to MP_WEB_EPG pass the firewall. All other IP traffic between them is permitted directly (Permit_Direct). If the firewall unit in one pod fails, the redirected traffic goes to the unit in the other pod (anycast); a hung unit whose link stays up is the cluster's to detect, not the fabric's.

## 3  Addressing, naming and parameters

### 3.1  The firewall (reference — configured on the ASA, not by this change)

| Item | Value |
|---|---|
| Cluster data address / MAC | 10.0.20.10 / 00:50:56:AA:00:10 (Po10.220, both units), gateway 10.0.20.1 |
| Cluster control link | 192.168.255.1 (FW-DC1), 192.168.255.2 (FW-DC2), VLAN 229 |

### 3.2  VLANs and ports

| VLAN / port | Use |
|---|---|
| vlan-220 | FW_OneArm (data), MP_FW_PhyPool |
| vlan-229 | Cluster control link, MP_FW_PhyPool |
| eth1/20 (all four leaves) | Data vPCs |
| eth1/21 (all four leaves) | Cluster control link vPCs |

## 4  Design decisions

### 4.1  Deviations from the reference lab guide

| # | The reference design | This design | Reason |
|---|---|---|---|
| D1 | Data on eth1/3, CCL on eth1/4 | Data on **eth1/20**, CCL on **eth1/21** | eth1/3 is the ESXi host's vPC (Server_IPG) and leaf-a eth1/4 the transit lab's Ext_Nexus. |
| D2 | vlan-10 (data), vlan-999 (CCL) | **vlan-220** and **vlan-229** from MP_FW_PhyPool | The base's pool (its decision D4). |
| D3 | Selectors in Leaf101-102_IntProf and Leaf201-202_IntProf | A1's own **MP_A1_Pod1_IntProf / MP_A1_Pod1_SwProf** and **MP_A1_Pod2_IntProf / MP_A1_Pod2_SwProf** | The platform removes a whole interface profile, never one selector: a model's own profiles let its reset remove exactly its ports. |
| D4 | Device FW, policy FW_PBR, graph FW_PBR_SGT, concrete interfaces FW_concrete-DC1-Data / -DC2-Data | **MP_FW**, **MP_FW_PBR**, **MP_FW_PBR_SGT**, **FW-DC1-Data** / **FW-DC2-Data** | FW is the PBR lab's firewall; MP_ prefix (change-owner decision, 11 December 2026). |
| D5 | IP SLA FW_SLA and health group FW_HG on the anycast destination | **Neither** | APIC 6.2 refuses IP SLA tracking and health groups with anycast (HTTP 400, measured 11 December 2026); the platform refuses them before writing. |
| D6 | Threshold enabled, no percentages given | **No threshold** | Without IP SLA tracking the APIC never marks the anycast destination down, so a threshold would never act: it would suggest a protection that does not exist. Failover comes from the fabric's anycast forwarding and the cluster (D5). |

### 4.2  Design rules

- **No protocol or policy defaults are configured explicitly** (rule R6): the policy groups set only their AAEP and LACP policy; the CCL EPG's domain immediacy is not set.
- **One anycast destination** for the whole cluster; no pod-aware redirection (not allowed with anycast).
- **The firewall's interface lives only in MP_FW_SVC_BD**, never in a server BD.

### 4.3  Coexistence with the other labs

As in the base's Section 4.3. **Shared with the PBR lab**, created only if missing: LACP_Active and Leaf101-102_vPC. While A1 is deployed the PBR lab's reset stops at those two (they are in use); reset A1 first.

**Clash check:** eth1/20–21 are used by no other lab on any leaf; vlan-220 and 229 by no other pool; no new prefix.

### 4.4  Changes to existing objects

| # | Object | Attribute | From | To | Source |
|---|---|---|---|---|---|
| C1 | Subject Redirect_FW of MP_IT-Web_Ct (the base's) | Service graph | none | **MP_FW_PBR_SGT** | This design |

### 4.5  Revision history

| Version | Date | Change | Deployed by |
|---|---|---|---|
| 1.0 | 11 December 2026 | First edition. | Not deployed |

## 5  Implementation rules

| Rule | Requirement |
|---|---|
| R1 — Through the platform only | Enter every object as intent in the source of truth through the platform. |
| R2 — Verify before configuring | Check every step against the source of truth; report Present / Missing / Different; make no change. |
| R3 — Configure only what is missing | After approval, create only what is Missing, in order, and read each back. |
| R4 — Change only C1 | Never modify an existing object except C1, and only if the change owner approved it. |
| R5 — Stay in scope | Do not touch the system tenants or the objects of Section 4.3. |
| R6 — Defaults stay unset | A setting this document does not give is not written. |
| R7 — Deployment belongs to the engineer | Do not start, retry, approve or cancel a pipeline. |
| R8 — No assumptions | If a value is missing, ask. |
| R9 — Base first, one model | Implement only when the base is Present and no other model is deployed. |

## 6  Implementation procedure

| Phase | Objects | Depends on |
|---|---|---|
| 6.1 Shared | LACP_Active, Leaf101-102_vPC | — |
| 6.2 Ports | four vPC policy groups → A1's interface and switch profiles | base, 6.1 |
| 6.3 Cluster control link | MP_FW_CCL_BD → MP_FW_CCL_EPG → domain → two vPC paths | base, 6.2 |
| 6.4 L4-L7 service | MP_FW_PBR → MP_FW → FW-DC1, FW-DC2 → MP_FW_PBR_SGT → Redirect_FW (C1) | base, 6.2 |

### 6.1  Shared with the PBR lab

#### Step 1 — LACP policy LACP_Active (shared)

| Setting | Value |
|---|---|
| Mode | active |

#### Step 2 — vPC protection group Leaf101-102_vPC (shared)

| Setting | Value |
|---|---|
| ID / switches | 100 / 101 and 102 |

### 6.2  The firewall's ports

#### Step 3 — vPC policy group MP_FW_DATA_Pod1_vPC

| Setting | Value |
|---|---|
| AAEP / port channel policy | MP_FW_AAEP / LACP_Active |

#### Step 4 — vPC policy group MP_FW_DATA_Pod2_vPC

| Setting | Value |
|---|---|
| AAEP / port channel policy | MP_FW_AAEP / LACP_Active |

#### Step 5 — vPC policy group MP_FW_CCL_DC1_vPC

| Setting | Value |
|---|---|
| AAEP / port channel policy | MP_FW_AAEP / LACP_Active |

#### Step 6 — vPC policy group MP_FW_CCL_DC2_vPC

| Setting | Value |
|---|---|
| AAEP / port channel policy | MP_FW_AAEP / LACP_Active |

#### Step 7 — Interface profile MP_A1_Pod1_IntProf

| Selector | Ports | Policy group |
|---|---|---|
| MP_FW_Data | 1/20 | MP_FW_DATA_Pod1_vPC |
| MP_FW_CCL | 1/21 | MP_FW_CCL_DC1_vPC |

#### Step 8 — Switch profile MP_A1_Pod1_SwProf

| Setting | Value |
|---|---|
| Nodes / interface profile | 101–102 / MP_A1_Pod1_IntProf |

#### Step 9 — Interface profile MP_A1_Pod2_IntProf

| Selector | Ports | Policy group |
|---|---|---|
| MP_FW_Data | 1/20 | MP_FW_DATA_Pod2_vPC |
| MP_FW_CCL | 1/21 | MP_FW_CCL_DC2_vPC |

#### Step 10 — Switch profile MP_A1_Pod2_SwProf

| Setting | Value |
|---|---|
| Nodes / interface profile | 201–202 / MP_A1_Pod2_IntProf |

### 6.3  The cluster control link

#### Step 11 — Bridge domain MP_FW_CCL_BD

| Setting | Value |
|---|---|
| VRF | Presales_VRF |
| Subnet | none |
| Unicast routing | off (Layer 2 only) |
| L2 unknown unicast / ARP flooding | flood / on |

#### Step 12 — EPG MP_FW_CCL_EPG

| Setting | Value |
|---|---|
| Application profile / bridge domain | MultiPod_AP / MP_FW_CCL_BD |

#### Step 13 — MP_FW_CCL_EPG on the physical domain MP_FW_PhyDom

#### Step 14 — MP_FW_CCL_EPG on MP_FW_CCL_DC1_vPC

| Setting | Value |
|---|---|
| Path | pod 1, vPC 101–102, MP_FW_CCL_DC1_vPC |
| Encapsulation | vlan-229 |

#### Step 15 — MP_FW_CCL_EPG on MP_FW_CCL_DC2_vPC

| Setting | Value |
|---|---|
| Path | pod 2, vPC 201–202, MP_FW_CCL_DC2_vPC |
| Encapsulation | vlan-229 |

### 6.4  The L4-L7 service

#### Step 16 — Redirect policy MP_FW_PBR

| Setting | Value |
|---|---|
| Destination type | L3 |
| Anycast endpoint | enabled |
| Threshold | none (D6) |
| Destination | 10.0.20.10 / 00:50:56:AA:00:10 |
| IP SLA / health group | none (D5) |

#### Step 17 — L4-L7 device MP_FW

| Setting | Value |
|---|---|
| Type / service / function / context | Physical / Firewall / GoTo / single |
| Domain | MP_FW_PhyDom |
| Cluster interface | FW_OneArm, vlan-220 |

#### Step 18 — Concrete device FW-DC1

| Setting | Value |
|---|---|
| Interface | FW-DC1-Data → FW_OneArm, pod 1, vPC 101–102, MP_FW_DATA_Pod1_vPC |

#### Step 19 — Concrete device FW-DC2

| Setting | Value |
|---|---|
| Interface | FW-DC2-Data → FW_OneArm, pod 2, vPC 201–202, MP_FW_DATA_Pod2_vPC |

#### Step 20 — Service graph MP_FW_PBR_SGT

| Setting | Value |
|---|---|
| Node | N1 on MP_FW, firewall routed |
| Consumer and provider connector | FW_OneArm, MP_FW_SVC_BD, MP_FW_PBR |
| Contract | MP_IT-Web_Ct |

#### Step 21 — Service graph on the subject Redirect_FW (C1)

| Setting | Value |
|---|---|
| Subject / filter | Redirect_FW / MP_Web_Redirect_Flt |
| Service graph | MP_FW_PBR_SGT |

## 7  Deployment (engineer)

Carried out by the engineer (rule R7). Tenant writes start pipelines by themselves; only the **newest** carries the complete change.

#### Step 22 — Pre-change checks

- The base is Present (check the multi-pod base NIP) and no other model is deployed.
- The lab containers are running; `bootstrap_nautobot.py --verify` prints OK.

#### Step 23 — Review and approve the newest pipeline

**Expected plan:** creations only, plus C1 as a change of Redirect_FW's graph. Nothing removed or replaced. Approve its terraform_apply job; cancel that job in older pipelines.

## 8  Verification

### 8.1  Configuration on the APIC

| APIC location | Expected |
|---|---|
| Fabric > Access Policies > Interfaces > Leaf Interfaces > Policy Groups > VPC Interface | MP_FW_DATA_Pod1_vPC, MP_FW_DATA_Pod2_vPC, MP_FW_CCL_DC1_vPC, MP_FW_CCL_DC2_vPC with MP_FW_AAEP and LACP_Active |
| Fabric > Access Policies > Interfaces > Leaf Interfaces > Profiles | MP_A1_Pod1_IntProf and MP_A1_Pod2_IntProf: MP_FW_Data 1/20, MP_FW_CCL 1/21 |
| Fabric > Access Policies > Switches > Leaf Switches > Profiles | MP_A1_Pod1_SwProf (101–102), MP_A1_Pod2_SwProf (201–202) |
| Tenants > sales > Networking > Bridge Domains > MP_FW_CCL_BD | Unicast routing off, L2 unknown unicast flood, ARP flooding |
| Tenants > sales > Application Profiles > MultiPod_AP > MP_FW_CCL_EPG | MP_FW_PhyDom; static paths pod 1 and pod 2 vPCs on vlan-229 |
| Tenants > sales > Services > L4-L7 > Devices > MP_FW | Physical, MP_FW_PhyDom, GoTo, single; FW_OneArm vlan-220; FW-DC1 (pod 1), FW-DC2 (pod 2) |
| Tenants > sales > Policies > Protocol > L4-L7 Policy-Based Redirect > MP_FW_PBR | Anycast endpoint enabled, no threshold, destination 10.0.20.10 / 00:50:56:AA:00:10 |
| Tenants > sales > Services > L4-L7 > Service Graph Templates > MP_FW_PBR_SGT | Node N1 on MP_FW, routed, redirect |
| Tenants > sales > Contracts > Standard > MP_IT-Web_Ct | Redirect_FW with MP_FW_PBR_SGT |

### 8.2  Platform checks

Expected fault families, all from the pod that does not exist in this lab: **"Node Cannot Deploy EPG, Node belongs to different POD"** (F1298) and **"Node Not Leaf For Infra Policies"** (F0699 / F1299) on nodes 201 and 202, and F0749 for Leaf201-202_vPC. Measured with the same design on a throwaway tenant (11 December 2026): no other fault; the device had no configuration issue and the graph instance was applied.

### 8.3  Functional tests (with real pods and firewalls)

| # | Command | Expected |
|---|---|---|
| T1 | From an IT client: curl http://web, ssh web | Success, through the firewall (its connection table shows the session) |
| T2 | From an IT client: ping web | Success, direct (Permit_Direct) |
| T3 | Fail FW-DC1's data link | Pod 1 traffic still reaches the cluster (spanned EtherChannel, other leaf) |

### 8.4  Limits of the lab simulator

Single pod: the APIC stores pod 2's paths and concrete device and deploys none of them. No traffic flows.

## 9  Rollback

- **APIC:** restore the pre-apply backup (knowledge/runbooks/ACI-Restore-From-Pre-Apply-Backup.md).
- **Source of truth:** the demo reset Configure-MultiPod-FW-NIP-A1.demo-reset.yaml detaches the graph from Redirect_FW (SSH, HTTP and HTTPS then pass directly) and removes everything A1 added, back to the base.

## Appendix A — Object checklist in dependency order

| Object | Type | Key values | Step |
|---|---|---|---|
| LACP_Active, Leaf101-102_vPC | Shared | active; ID 100 | 1–2 |
| MP_FW_DATA_Pod1_vPC, MP_FW_DATA_Pod2_vPC | vPC policy groups | MP_FW_AAEP, LACP_Active | 3–4 |
| MP_FW_CCL_DC1_vPC, MP_FW_CCL_DC2_vPC | vPC policy groups | MP_FW_AAEP, LACP_Active | 5–6 |
| MP_A1_Pod1_IntProf / SwProf | Profiles | 1/20, 1/21; nodes 101–102 | 7–8 |
| MP_A1_Pod2_IntProf / SwProf | Profiles | 1/20, 1/21; nodes 201–202 | 9–10 |
| MP_FW_CCL_BD | Bridge domain | Layer 2 only | 11 |
| MP_FW_CCL_EPG | EPG | MP_FW_PhyDom; vPC paths pod 1 and 2, vlan-229 | 12–15 |
| MP_FW_PBR | Redirect policy | anycast, 10.0.20.10 | 16 |
| MP_FW | L4-L7 device | physical, FW_OneArm vlan-220 | 17 |
| FW-DC1, FW-DC2 | Concrete devices | pod 1, pod 2 | 18–19 |
| MP_FW_PBR_SGT | Service graph | N1 routed; FW_OneArm / MP_FW_SVC_BD / MP_FW_PBR | 20 |
| Redirect_FW | Subject | + MP_FW_PBR_SGT (C1) | 21 |

## Appendix B — Using this document with the platform's AI agent

The agent implements the change set Configure-MultiPod-FW-NIP-A1.changeset.yaml, never the prose. In VS Code, persona Network Platform Operator:

| You type | The agent |
|---|---|
| Check the multi-pod A1 NIP | Reports what is Present, Missing or Different, and asks C1 as a yes/no question. Writes nothing. |
| Yes, implement it | Creates what is missing and C1 if approved, in order, reads each back, and names the pipeline to review. |
| Is the APIC as the NIP says? | After the approved apply, checks Section 8.1 against the APIC's read-back. |
