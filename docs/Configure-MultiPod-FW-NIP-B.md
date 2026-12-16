# Configure the Multi-Pod Firewall — Model B (Active/Standby Pair per Pod) — Network Implementation Plan (NIP)

*Cisco ACI · tenant sales · MP_IT_EPG → MP_WEB_EPG through two ASA failover pairs, one per pod, one-arm, symmetric PBR with tracking*

|  |  |
|---|---|
| Document | Network Implementation Plan (NIP) |
| Change | Policy-based redirect of SSH, HTTP and HTTPS between the IT clients and the web servers through two independent ASA Active/Standby pairs, one in each pod, with two tracked destinations |
| Variant | **Model B**: one Active/Standby failover pair per pod, one-arm, no anycast. Deployed on the base Prepare-MultiPod-FW-Base-NIP **after Model A1 has been reset** (decision D10). Models A1, B and C replace each other on the same base, one at a time. |
| Version / date | 1.0 · 15 December 2026 (revision history: Section 4.5) |
| Prepared by | Network Platform Engineering |
| Reference | ACI Multi-Pod — Anycast PBR to an ASA Cluster (design document v14), section 8 (Model B). Where this document differs from it, this document prevails (Section 4). |
| Implemented through | The Network Platform Engineering Platform: intent in Nautobot, deployment by the GitLab pipeline. No configuration is entered on the APIC by hand. |
| Not in this document | The base's objects (its own NIP); the perimeter firewall (Configure-MultiPod-FW-NIP-P1); the ASA failover configuration; the Inter-Pod Network; credentials of any kind |

> **No location-based (pod-aware) redirection, by design.** The two pairs share no connection state. Model B's traffic is east-west, and an IT client and a web server can sit in different pods: with pod-aware redirection the request would be redirected to one pod's pair and the reply to the other's, and the second firewall would drop the reply as a connection it never saw. Model B therefore redirects to both pairs from every leaf with the same symmetric hash, so both directions of a flow reach the same pair wherever they enter the fabric. The price: about half of the redirected flows cross the IPN to the other pod's pair (reference, section 8.3).

## 1  Introduction

### 1.1  Purpose

This document deploys **Model B** of the multi-pod firewall design: two independent ASA failover pairs, one in each pod. The fabric redirects SSH, HTTP and HTTPS from MP_IT_EPG to MP_WEB_EPG to **two destinations**, 10.0.20.11 (the pod-1 pair) and 10.0.20.12 (the pod-2 pair), each tracked by an IP SLA probe. The leaf hashes every flow to one of them, the same way in both directions. All other traffic between the two tiers stays direct.

### 1.2  Scope

**In scope:** the firewalls' ports (four data vPC policy groups, one access policy group for the failover links, and Model B's own interface and switch profiles), each pair's failover link through the fabric (one Layer 2 bridge domain and EPG per pod), the IP SLA policy MP_FW_SLA, the health groups MP_HG_Pod1 and MP_HG_Pod2, the redirect policy MP_FW_PBR with two tracked destinations, the L4-L7 device MP_FW with its four concrete devices, the service graph MP_FW_PBR_SGT, and its attachment to the base's subject Redirect_FW (change C1).

**Out of scope:** the base's objects; Models A1 and C; the perimeter options (P1 may stay deployed, Section 4.3); the ASA configuration; the IPN and pod 2's spines; the system tenants; the objects of the other labs.

### 1.3  Starting point

**The multi-pod base is in place** (Prepare-MultiPod-FW-Base-NIP, every step Present): leaf-c and leaf-d, MP_FW_PhyPool (220–229) / MP_FW_PhyDom / MP_FW_AAEP, Leaf201-202_vPC, MP_FW_SVC_BD (10.0.20.0/24), MultiPod_AP with MP_IT_EPG and MP_WEB_EPG, and MP_IT-Web_Ct with its subject Redirect_FW without a service graph. **Model A1 has been reset** (Configure-MultiPod-FW-NIP-A1.demo-reset.yaml): no MP_FW, MP_FW_PBR, MP_FW_PBR_SGT, cluster control link or A1 port. The perimeter P1 may be deployed; Model B does not depend on it.

## 2  Design overview

### 2.1  Topology

| Pod | Leaves | Pair | Active unit: data vPC | Standby unit: data vPC | Failover link (one port per unit) |
|---|---|---|---|---|---|
| 1 | leaf-a, leaf-b (101–102) | FW-P1-A / FW-P1-S | eth1/20 on both, MP_FW_P1A_vPC | eth1/22 on both, MP_FW_P1S_vPC | FW-P1-A leaf-a eth1/23, FW-P1-S leaf-b eth1/23 |
| 2 | leaf-c, leaf-d (201–202) | FW-P2-A / FW-P2-S | eth1/20 on both, MP_FW_P2A_vPC | eth1/22 on both, MP_FW_P2S_vPC | FW-P2-A leaf-c eth1/23, FW-P2-S leaf-d eth1/23 |

Each unit has its own data vPC (Po10) to its pod's leaf pair. The four concrete devices are path holders; the L4-L7 device MP_FW is one logical firewall with one cluster interface FW_OneArm on vlan-220 that lists all four. Each pair's failover and state link (the units' own network, 192.168.254.0/30) runs through the fabric in its own pod's Layer 2 bridge domain on vlan-228: MP_FW_FOL_Pod1_BD in pod 1, MP_FW_FOL_Pod2_BD in pod 2. The two pairs never share a flood domain.

### 2.2  How the redirect works

The contract MP_IT-Web_Ct's subject Redirect_FW carries the service graph MP_FW_PBR_SGT. Its node N1 (MP_FW, routed, GoTo) has both connectors on FW_OneArm in MP_FW_SVC_BD with the redirect policy MP_FW_PBR: two destinations, 10.0.20.11 / 00:00:0C:9F:F0:11 (pod-1 pair) and 10.0.20.12 / 00:00:0C:9F:F0:12 (pod-2 pair). The ingress leaf hashes source IP, destination IP and protocol (the APIC's default hash) to choose one, rewrites the destination MAC and forwards the packet in MP_FW_SVC_BD; the firewall inspects it and routes it back out of the same interface to its gateway 10.0.20.1. Every leaf holds the same destination list and the same hash, so the reply of a flow reaches the same pair as its request. IP addresses are not changed.

Inside a pair, the active unit owns the pair's virtual IP and MAC; after a failover the standby unit takes both over, so the PBR destination stays valid and the pair's connection table (copied over the state link) survives.

### 2.3  Tracking, and what happens when a firewall fails

Each destination belongs to its own health group (MP_HG_Pod1, MP_HG_Pod2) and is probed by the IP SLA policy MP_FW_SLA (ICMP every 2 s, down after 3 missed probes).

| Failure | Result |
|---|---|
| The active unit of a pair | Its standby unit takes over the pair's IP and MAC. The destination stays up; flows continue (state link). |
| A whole pair | Its destination is marked down. Resilient hashing moves only that pair's flows to the other pair; they reset there (no shared state). The other pair's flows are not moved. |
| Both pairs | Fewer than 1 % of the destinations are up: the threshold's down action **Deny** drops the redirected traffic (SSH, HTTP, HTTPS). Other traffic stays permitted (Permit_Direct). The policy returns to service as soon as one pair is up again (49 %). |

## 3  Addressing, naming and parameters

### 3.1  The firewalls (reference — configured on the ASAs, not by this change)

| Item | Pod-1 pair (FW-P1-A primary, FW-P1-S secondary) | Pod-2 pair (FW-P2-A primary, FW-P2-S secondary) |
|---|---|---|
| Data address / standby address | 10.0.20.11 / 10.0.20.21 (Po10.220) | 10.0.20.12 / 10.0.20.22 (Po10.220) |
| Virtual MAC / standby MAC | 0000.0c9f.f011 / 0000.0c9f.f021 | 0000.0c9f.f012 / 0000.0c9f.f022 |
| Gateway | 10.0.20.1 | 10.0.20.1 |
| Failover and state link | Te0/7, untagged, 192.168.254.1 / .2 | Te0/7, untagged (its own network, in its own pod's BD) |

The rule base is identical on both pairs.

### 3.2  VLANs and ports

| VLAN / port | Use |
|---|---|
| vlan-220 | FW_OneArm (data), MP_FW_PhyPool |
| vlan-228 | Failover links, both pods, MP_FW_PhyPool (separate EPGs and BDs per pod) |
| eth1/20 (all four leaves) | Active units' data vPCs |
| eth1/22 (all four leaves) | Standby units' data vPCs |
| eth1/23 (all four leaves) | Failover links, one unit per leaf |

### 3.3  Tracking and redirect parameters

| Item | Value |
|---|---|
| IP SLA MP_FW_SLA | ICMP, frequency 2 s; detect multiplier 3 (the APIC default, not written) |
| Health groups | MP_HG_Pod1 (10.0.20.11), MP_HG_Pod2 (10.0.20.12) |
| Redirect policy MP_FW_PBR | anycast off, pod-aware off, no pod ID on the destinations, hashing source IP / destination IP / protocol (the APIC default, not written), resilient hashing on, threshold on: minimum 1 %, maximum 49 %, down action Deny |

## 4  Design decisions

### 4.1  Deviations from the reference lab guide

| # | The reference design | This design | Reason |
|---|---|---|---|
| D1 | Standby units' data ports eth1/4 [to confirm] | **eth1/22** on all four leaves | eth1/4 is the cluster control link's port in the reference and leaf-a eth1/4 is the transit lab's Ext_Nexus; eth1/22 is free on every leaf. Change-owner decision, 15 December 2026. Active units keep eth1/20 (as Model A1, whose ports are freed by its reset). |
| D2 | Failover link "back-to-back between the two units, or through a pod-local EPG" | **Through the fabric**, a pod-local EPG per pod on **vlan-228** | Makes each pair's failover link visible and verifiable in the lab. vlan-228 is the base pool's value kept for it. Change-owner decision, 15 December 2026. |
| D3 | No leaf port for the failover link (the ASA's Te0/7) | **One access port per unit, eth1/23**: FW-P1-A leaf-a, FW-P1-S leaf-b, FW-P2-A leaf-c, FW-P2-S leaf-d; access policy group **MP_FW_FOL_IPG** (MP_FW_AAEP) | Matches the reference's single Te0/7 per unit (no EtherChannel); each unit of a pair on a different leaf. eth1/23 is free on every leaf. Change-owner decision, 15 December 2026. |
| D4 | One failover EPG (the reference names MP_FW_FOL_BD / MP_FW_FOL_EPG for Model C's single pair) | **One bridge domain and EPG per pod**: MP_FW_FOL_Pod1_BD / MP_FW_FOL_Pod1_EPG and MP_FW_FOL_Pod2_BD / MP_FW_FOL_Pod2_EPG | The pairs are independent: each pair's failover hellos stay in its own pod and flood domain. Change-owner decision, 15 December 2026. |
| D5 | Te0/7 configured as a plain interface (no subinterface) | The failover EPGs' static ports are **untagged** (access) on vlan-228 | The ASA sends the failover link untagged (reference section 8.2, step 8). A tagged port would need a subinterface on the ASA. |
| D6 | Selectors in Leaf101-102_IntProf and Leaf201-202_IntProf | Model B's own **MP_B_Pod1_IntProf / MP_B_Pod1_SwProf** and **MP_B_Pod2_IntProf / MP_B_Pod2_SwProf** | The platform removes a whole interface profile, never one selector: a model's own profiles let its reset remove exactly its ports (as Model A1's decision D3). |
| D7 | Concrete devices' interfaces not named | **FW-P1-A-Data**, **FW-P1-S-Data**, **FW-P2-A-Data**, **FW-P2-S-Data** | The platform needs a name for each concrete interface; the pattern of Model A1 (FW-DC1-Data). |
| D8 | "Threshold enabled, down action Deny", no percentages | **Minimum 1 %, maximum 49 %**, down action Deny | With two destinations the share of live destinations is 0, 50 or 100 %. 1 / 49 denies only when both pairs are down and returns to service as soon as one is up, whichever way the APIC compares at the boundary (the APIC requires minimum strictly below maximum). Change-owner decision, 15 December 2026. |
| D9 | Destination MACs 00:00:0C:9F:F0:11 / :12 (standby :21 / :22) | **Kept** | They are in Cisco's HSRPv2 virtual-MAC range (0000.0c9f.f000–ffff). Nothing runs HSRP in MP_FW_SVC_BD, so they do not collide; noted so that a MAC table showing them is not mistaken for HSRP. Change-owner decision, 15 December 2026. |
| D10 | Models are alternatives | **Model A1 is reset before Model B is deployed**; same object names as Model A1 (MP_FW, MP_FW_PBR, MP_FW_PBR_SGT) | One east-west model at a time on the base; the names stay those of the reference. The perimeter P1 may stay (its decision D2). Change-owner decision, 15 December 2026. |

### 4.2  Design rules

- **No protocol or policy defaults are configured explicitly** (rule R6): the IP SLA policy's detect multiplier (3) and the redirect policy's hashing algorithm (source IP, destination IP, protocol) are the APIC's defaults and are not written; the policy groups set only their AAEP and, for the vPCs, the LACP policy; the failover EPGs' domain immediacy is not set.
- **No anycast, no pod-aware redirection, no pod ID** on the destinations (reference section 8.2: "not valid for east-west across pods").
- **Every destination is tracked**: an IP SLA policy on the redirect policy and a health group per destination. An untracked destination keeps receiving traffic after it dies.
- **The firewalls' data interface lives only in MP_FW_SVC_BD**, never in a server BD.
- **Each pair's failover link stays in its own pod**: its BD and EPG are deployed only on that pod's two leaves.

### 4.3  Coexistence with the other labs

As in the base's Section 4.3. **Shared with the PBR lab and P1**, created only if missing: LACP_Active and Leaf101-102_vPC. While Model B is deployed the PBR lab's reset stops at those two (they are in use); reset Model B first. **P1** (eth1/12, eth1/24–25, MP_PERIM_*) may be deployed: it uses none of Model B's ports, VLANs or names. Its redirect in the integrated solution goes to MP_PERIM, not to MP_FW.

**Clash check:** eth1/20, eth1/22 and eth1/23 are used by no other lab on any leaf (eth1/20–21 are freed by Model A1's reset); vlan-220 and vlan-228 by no other pool; no new prefix (the service BD is the base's). The two failover EPGs both use vlan-228, on different leaves.

### 4.4  Changes to existing objects

| # | Object | Attribute | From | To | Source |
|---|---|---|---|---|---|
| C1 | Subject Redirect_FW of MP_IT-Web_Ct (the base's) | Service graph | none | **MP_FW_PBR_SGT** | This design |

### 4.5  Revision history

| Version | Date | Change | Deployed by |
|---|---|---|---|
| 1.0 | 15 December 2026 | First edition. | Pipeline 650 (child of 648), 15 December 2026, after A1's reset by pipeline 599. Verified: every row as the NIP says; new faults only pod 2's (nodes 201/202, absent in the lab) |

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
| R9 — Base first, one east-west model | Implement only when the base is Present and no other east-west model (A1, C) is deployed. The perimeter P1 may be deployed. |

## 6  Implementation procedure

| Phase | Objects | Depends on |
|---|---|---|
| 6.1 Shared | LACP_Active, Leaf101-102_vPC | — |
| 6.2 Ports | four data vPC policy groups and the failover access policy group → Model B's interface and switch profiles | base, 6.1 |
| 6.3 Failover links | per pod: BD → EPG → domain → two untagged ports | base, 6.2 |
| 6.4 L4-L7 service | MP_FW_SLA → MP_HG_Pod1, MP_HG_Pod2 → MP_FW_PBR → MP_FW → four concrete devices → MP_FW_PBR_SGT → Redirect_FW (C1) | base, 6.2 |

### 6.1  Shared with the PBR lab and P1

#### Step 1 — LACP policy LACP_Active (shared)

| Setting | Value |
|---|---|
| Mode | active |

#### Step 2 — vPC protection group Leaf101-102_vPC (shared)

| Setting | Value |
|---|---|
| ID / switches | 100 / 101 and 102 |

### 6.2  The firewalls' ports

#### Step 3 — vPC policy group MP_FW_P1A_vPC

| Setting | Value |
|---|---|
| AAEP / port channel policy | MP_FW_AAEP / LACP_Active |
| Used by | FW-P1-A data, leaf-a and leaf-b eth1/20 |

#### Step 4 — vPC policy group MP_FW_P1S_vPC

| Setting | Value |
|---|---|
| AAEP / port channel policy | MP_FW_AAEP / LACP_Active |
| Used by | FW-P1-S data, leaf-a and leaf-b eth1/22 |

#### Step 5 — vPC policy group MP_FW_P2A_vPC

| Setting | Value |
|---|---|
| AAEP / port channel policy | MP_FW_AAEP / LACP_Active |
| Used by | FW-P2-A data, leaf-c and leaf-d eth1/20 |

#### Step 6 — vPC policy group MP_FW_P2S_vPC

| Setting | Value |
|---|---|
| AAEP / port channel policy | MP_FW_AAEP / LACP_Active |
| Used by | FW-P2-S data, leaf-c and leaf-d eth1/22 |

#### Step 7 — Access policy group MP_FW_FOL_IPG

| Setting | Value |
|---|---|
| AAEP | MP_FW_AAEP |
| Used by | the four failover ports, eth1/23 |

#### Step 8 — Interface profile MP_B_Pod1_IntProf

| Selector | Ports | Policy group |
|---|---|---|
| MP_FW_Active | 1/20 | MP_FW_P1A_vPC |
| MP_FW_Standby | 1/22 | MP_FW_P1S_vPC |
| MP_FW_FOL | 1/23 | MP_FW_FOL_IPG |

#### Step 9 — Switch profile MP_B_Pod1_SwProf

| Setting | Value |
|---|---|
| Nodes / interface profile | 101–102 / MP_B_Pod1_IntProf |

#### Step 10 — Interface profile MP_B_Pod2_IntProf

| Selector | Ports | Policy group |
|---|---|---|
| MP_FW_Active | 1/20 | MP_FW_P2A_vPC |
| MP_FW_Standby | 1/22 | MP_FW_P2S_vPC |
| MP_FW_FOL | 1/23 | MP_FW_FOL_IPG |

#### Step 11 — Switch profile MP_B_Pod2_SwProf

| Setting | Value |
|---|---|
| Nodes / interface profile | 201–202 / MP_B_Pod2_IntProf |

### 6.3  The failover links

#### Step 12 — Bridge domain MP_FW_FOL_Pod1_BD

| Setting | Value |
|---|---|
| VRF | Presales_VRF |
| Subnet | none |
| Unicast routing | off (Layer 2 only) |
| L2 unknown unicast / ARP flooding | flood / on |

#### Step 13 — EPG MP_FW_FOL_Pod1_EPG

| Setting | Value |
|---|---|
| Application profile / bridge domain | MultiPod_AP / MP_FW_FOL_Pod1_BD |

#### Step 14 — MP_FW_FOL_Pod1_EPG on the physical domain MP_FW_PhyDom

#### Step 15 — MP_FW_FOL_Pod1_EPG on leaf-a eth1/23 (FW-P1-A)

| Setting | Value |
|---|---|
| Path | pod 1, node 101, eth1/23 |
| Encapsulation / mode | vlan-228 / untagged (D5) |

#### Step 16 — MP_FW_FOL_Pod1_EPG on leaf-b eth1/23 (FW-P1-S)

| Setting | Value |
|---|---|
| Path | pod 1, node 102, eth1/23 |
| Encapsulation / mode | vlan-228 / untagged (D5) |

#### Step 17 — Bridge domain MP_FW_FOL_Pod2_BD

| Setting | Value |
|---|---|
| VRF | Presales_VRF |
| Subnet | none |
| Unicast routing | off (Layer 2 only) |
| L2 unknown unicast / ARP flooding | flood / on |

#### Step 18 — EPG MP_FW_FOL_Pod2_EPG

| Setting | Value |
|---|---|
| Application profile / bridge domain | MultiPod_AP / MP_FW_FOL_Pod2_BD |

#### Step 19 — MP_FW_FOL_Pod2_EPG on the physical domain MP_FW_PhyDom

#### Step 20 — MP_FW_FOL_Pod2_EPG on leaf-c eth1/23 (FW-P2-A)

| Setting | Value |
|---|---|
| Path | pod 2, node 201, eth1/23 |
| Encapsulation / mode | vlan-228 / untagged (D5) |

#### Step 21 — MP_FW_FOL_Pod2_EPG on leaf-d eth1/23 (FW-P2-S)

| Setting | Value |
|---|---|
| Path | pod 2, node 202, eth1/23 |
| Encapsulation / mode | vlan-228 / untagged (D5) |

### 6.4  The L4-L7 service

#### Step 22 — IP SLA policy MP_FW_SLA

| Setting | Value |
|---|---|
| Type | ICMP |
| Frequency | 2 s |
| Detect multiplier | 3 (APIC default, not written) |

#### Step 23 — Redirect health group MP_HG_Pod1

#### Step 24 — Redirect health group MP_HG_Pod2

#### Step 25 — Redirect policy MP_FW_PBR

| Setting | Value |
|---|---|
| Destination type | L3 |
| Anycast endpoint / pod-aware redirection | off / off |
| Hashing | source IP, destination IP, protocol (APIC default, not written) |
| Resilient hashing | on |
| IP SLA policy | MP_FW_SLA |
| Threshold | on: minimum 1 %, maximum 49 %, down action Deny (D8) |
| Destination 1 | 10.0.20.11 / 00:00:0C:9F:F0:11, health group MP_HG_Pod1, no pod ID |
| Destination 2 | 10.0.20.12 / 00:00:0C:9F:F0:12, health group MP_HG_Pod2, no pod ID |

#### Step 26 — L4-L7 device MP_FW

| Setting | Value |
|---|---|
| Type / service / function / context | Physical / Firewall / GoTo / single |
| Domain | MP_FW_PhyDom |
| Cluster interface | FW_OneArm, vlan-220 |

#### Step 27 — Concrete device FW-P1-A

| Setting | Value |
|---|---|
| Interface | FW-P1-A-Data → FW_OneArm, pod 1, vPC 101–102, MP_FW_P1A_vPC |

#### Step 28 — Concrete device FW-P1-S

| Setting | Value |
|---|---|
| Interface | FW-P1-S-Data → FW_OneArm, pod 1, vPC 101–102, MP_FW_P1S_vPC |

#### Step 29 — Concrete device FW-P2-A

| Setting | Value |
|---|---|
| Interface | FW-P2-A-Data → FW_OneArm, pod 2, vPC 201–202, MP_FW_P2A_vPC |

#### Step 30 — Concrete device FW-P2-S

| Setting | Value |
|---|---|
| Interface | FW-P2-S-Data → FW_OneArm, pod 2, vPC 201–202, MP_FW_P2S_vPC |

#### Step 31 — Service graph MP_FW_PBR_SGT

| Setting | Value |
|---|---|
| Node | N1 on MP_FW, firewall routed |
| Consumer and provider connector | FW_OneArm, MP_FW_SVC_BD, MP_FW_PBR |
| Contract | MP_IT-Web_Ct |

#### Step 32 — Service graph on the subject Redirect_FW (C1)

| Setting | Value |
|---|---|
| Subject / filter | Redirect_FW / MP_Web_Redirect_Flt |
| Service graph | MP_FW_PBR_SGT |

## 7  Deployment (engineer)

Carried out by the engineer (rule R7). Tenant writes start pipelines by themselves; only the **newest** carries the complete change.

#### Step 33 — Pre-change checks

- The base is Present (check the multi-pod base NIP), Model A1 has been reset (its NIP check reports its Steps 3–20 Missing) and Model C is not deployed.
- The lab containers are running; `bootstrap_nautobot.py --verify` prints OK.

#### Step 34 — Review and approve the newest pipeline

**Expected plan:** creations only, plus C1 as a change of Redirect_FW's graph. Nothing removed or replaced. Cancel the terraform_apply job of every older pipeline first, then approve the newest one's.

## 8  Verification

### 8.1  Configuration on the APIC

| APIC location | Expected |
|---|---|
| Fabric > Access Policies > Interfaces > Leaf Interfaces > Policy Groups > VPC Interface | MP_FW_P1A_vPC, MP_FW_P1S_vPC, MP_FW_P2A_vPC, MP_FW_P2S_vPC with MP_FW_AAEP and LACP_Active |
| Fabric > Access Policies > Interfaces > Leaf Interfaces > Policy Groups > Leaf Access Port | MP_FW_FOL_IPG with MP_FW_AAEP |
| Fabric > Access Policies > Interfaces > Leaf Interfaces > Profiles | MP_B_Pod1_IntProf and MP_B_Pod2_IntProf: MP_FW_Active 1/20, MP_FW_Standby 1/22, MP_FW_FOL 1/23 |
| Fabric > Access Policies > Switches > Leaf Switches > Profiles | MP_B_Pod1_SwProf (101–102), MP_B_Pod2_SwProf (201–202) |
| Tenants > sales > Networking > Bridge Domains > MP_FW_FOL_Pod1_BD, MP_FW_FOL_Pod2_BD | Unicast routing off, L2 unknown unicast flood, ARP flooding |
| Tenants > sales > Application Profiles > MultiPod_AP > MP_FW_FOL_Pod1_EPG | MP_FW_PhyDom; static ports leaf-a and leaf-b eth1/23, vlan-228, untagged |
| Tenants > sales > Application Profiles > MultiPod_AP > MP_FW_FOL_Pod2_EPG | MP_FW_PhyDom; static ports leaf-c and leaf-d eth1/23, vlan-228, untagged |
| Tenants > sales > Policies > Protocol > IP SLA > IP SLA Monitoring Policies > MP_FW_SLA | ICMP, frequency 2 s, detect multiplier 3 |
| Tenants > sales > Policies > Protocol > L4-L7 Redirect Health Groups | MP_HG_Pod1 and MP_HG_Pod2 |
| Tenants > sales > Policies > Protocol > L4-L7 Policy-Based Redirect > MP_FW_PBR | Anycast off, pod-aware off, hashing sip-dip-prototype, resilient hashing on, IP SLA MP_FW_SLA, threshold on (1 % / 49 %, Deny); destinations 10.0.20.11 (MP_HG_Pod1) and 10.0.20.12 (MP_HG_Pod2) |
| Tenants > sales > Services > L4-L7 > Devices > MP_FW | Physical, MP_FW_PhyDom, GoTo, single; FW_OneArm vlan-220; FW-P1-A, FW-P1-S (pod 1), FW-P2-A, FW-P2-S (pod 2) |
| Tenants > sales > Services > L4-L7 > Service Graph Templates > MP_FW_PBR_SGT | Node N1 on MP_FW, routed, redirect |
| Tenants > sales > Contracts > Standard > MP_IT-Web_Ct | Redirect_FW with MP_FW_PBR_SGT |

### 8.2  Platform checks

Expected fault families from the pod that does not exist in this lab, as for Model A1: **"Node Cannot Deploy EPG, Node belongs to different POD"** (F1298) and **"Node Not Leaf For Infra Policies"** (F0699 / F1299) on nodes 201 and 202, and F0749 for Leaf201-202_vPC.

**Measured with the same design on a throwaway tenant (15 December 2026):** the APIC accepted the four concrete devices on one device with no configuration issue, the graph instance was applied, and the IP SLA and health-group relations were formed. The leaves monitor both destinations and report them **service-down** (nothing answers the probes in the lab), without raising a fault for it. The only new faults were the pod-2 families above: F1298 for the service EPG and the pod-2 failover EPG, F0699 / F1299 for Model B's pod-2 policy groups and profile. In a Terraform-only run the failover EPGs also raised F0467 ("no domain"); it cleared once their domain binding (Steps 14 and 19, written by the pipeline's Ansible) was in place. After removal the APIC was back to its fault count before.

### 8.3  Functional tests (with real pods and firewalls)

| # | Command | Expected |
|---|---|---|
| T1 | From IT clients in both pods: curl http://web, ssh web | Success, through a firewall; each flow's request and reply in the same pair's connection table |
| T2 | From an IT client: ping web | Success, direct (Permit_Direct) |
| T3 | Fail FW-P1-A | FW-P1-S takes over 10.0.20.11 and its MAC; open sessions continue |
| T4 | Fail the whole pod-1 pair | 10.0.20.11 marked down (about 6 s); only its flows move to the pod-2 pair and reset; the pod-2 pair's flows are untouched |
| T5 | Fail both pairs | SSH, HTTP and HTTPS dropped (Deny); ping still passes |
| T6 | Leaf: `show service redir info` | One destination group, two destinations each with its health group, resilient hashing on |

### 8.4  Limits of the lab simulator

Single pod: the APIC stores pod 2's paths and concrete devices and deploys none of them. No traffic flows, and nothing answers the IP SLA probes: the leaves report both destinations service-down (measured), so the threshold's Deny state is what the lab can show, not a working redirect. T1–T6 need real pods and firewalls.

## 9  Rollback

- **APIC:** restore the pre-apply backup (knowledge/runbooks/ACI-Restore-From-Pre-Apply-Backup.md).
- **Source of truth:** the demo reset Configure-MultiPod-FW-NIP-B.demo-reset.yaml detaches the graph from Redirect_FW (SSH, HTTP and HTTPS then pass directly) and removes everything Model B added, back to the base.

## Appendix A — Object checklist in dependency order

| Object | Type | Key values | Step |
|---|---|---|---|
| LACP_Active, Leaf101-102_vPC | Shared | active; ID 100 | 1–2 |
| MP_FW_P1A_vPC, MP_FW_P1S_vPC, MP_FW_P2A_vPC, MP_FW_P2S_vPC | vPC policy groups | MP_FW_AAEP, LACP_Active | 3–6 |
| MP_FW_FOL_IPG | Access policy group | MP_FW_AAEP | 7 |
| MP_B_Pod1_IntProf / SwProf | Profiles | 1/20, 1/22, 1/23; nodes 101–102 | 8–9 |
| MP_B_Pod2_IntProf / SwProf | Profiles | 1/20, 1/22, 1/23; nodes 201–202 | 10–11 |
| MP_FW_FOL_Pod1_BD, MP_FW_FOL_Pod1_EPG | BD, EPG | Layer 2 only; leaf-a, leaf-b eth1/23, vlan-228 untagged | 12–16 |
| MP_FW_FOL_Pod2_BD, MP_FW_FOL_Pod2_EPG | BD, EPG | Layer 2 only; leaf-c, leaf-d eth1/23, vlan-228 untagged | 17–21 |
| MP_FW_SLA | IP SLA policy | ICMP, 2 s | 22 |
| MP_HG_Pod1, MP_HG_Pod2 | Health groups | — | 23–24 |
| MP_FW_PBR | Redirect policy | 10.0.20.11, 10.0.20.12; tracked; resilient; threshold 1/49 Deny | 25 |
| MP_FW | L4-L7 device | physical, FW_OneArm vlan-220 | 26 |
| FW-P1-A, FW-P1-S, FW-P2-A, FW-P2-S | Concrete devices | pod 1, pod 1, pod 2, pod 2 | 27–30 |
| MP_FW_PBR_SGT | Service graph | N1 routed; FW_OneArm / MP_FW_SVC_BD / MP_FW_PBR | 31 |
| Redirect_FW | Subject | + MP_FW_PBR_SGT (C1) | 32 |

## Appendix B — Using this document with the platform's AI agent

The agent implements the change set Configure-MultiPod-FW-NIP-B.changeset.yaml, never the prose. In VS Code, persona Network Platform Operator:

| You type | The agent |
|---|---|
| Check the multi-pod Model B NIP | Reports what is Present, Missing or Different, and asks C1 as a yes/no question. Writes nothing. |
| Yes, implement it | Creates what is missing and C1 if approved, in order, reads each back, and names the pipeline to review. |
| Is the APIC as the NIP says? | After the approved apply, checks Section 8.1 against the APIC's read-back. |
