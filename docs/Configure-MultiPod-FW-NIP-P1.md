# Configure the Multi-Pod Internet Perimeter — P1 (Anycast Cluster) — Network Implementation Plan (NIP)

*Cisco ACI · tenant sales · MP_IT_EPG and MP_WEB_EPG → Internet through the ASA cluster MP_PERIM_FW, one unit per pod, one-arm, inter-VRF anycast PBR*

|  |  |
|---|---|
| Document | Network Implementation Plan (NIP) |
| Change | Internet access for the multi-pod IT clients and web servers, all of it inspected by a dedicated perimeter ASA cluster stretched across two pods, with the Internet edge in its own VRF |
| Variant | **Perimeter P1**: one cluster unit per pod (1 + 1), spanned EtherChannel, one-arm, anycast redirect between the servers' VRF and the Internet VRF. Deployed on the base Prepare-MultiPod-FW-Base-NIP, beside the east-west model (Configure-MultiPod-FW-NIP-A1): the two firewalls together are the integrated solution. Other perimeters (P2–P6) replace P1 on the same base, one at a time. |
| Version / date | 1.5 · 17 December 2026 (revision history: Section 4.5) |
| Prepared by | Network Platform Engineering |
| Reference | ACI Multi-Pod — Anycast PBR to an ASA Cluster (design document v13), Section 13.3, option P1. Where this document differs from it, this document prevails (Section 4). |
| Implemented through | The Network Platform Engineering Platform: intent in Nautobot, deployment by the GitLab pipeline. No configuration is entered on the APIC by hand. |
| Not in this document | The base's objects (its own NIP); the east-west firewall MP_FW (Model A1's NIP); the ASA cluster's own configuration, including its public NAT; the Internet routers; the Inter-Pod Network; credentials of any kind |

> **Anycast toward an L3Out is supported (measured).** Cisco's anycast guidance neither allows nor forbids an L3Out external EPG as the contract's provider. On 12 December 2026 the APIC (6.2) was asked directly, on a throwaway tenant with this design's shape: it accepted the anycast redirect, applied the service graph and raised no fault; with anycast switched off it programmed exactly the same rules. As in Model A1, there is no IP SLA tracking, no health group and no threshold (decision D8).

## 1  Introduction

### 1.1  Purpose

This document deploys **perimeter option P1** of the multi-pod design: a dedicated ASA cluster for the Internet edge, whose two units sit in different pods, each attached by a spanned EtherChannel (a vPC) to its pod's leaf pair. The Internet edge has its own VRF, MP_Internet_VRF, with the L3Out MP_INET_L3Out on all four leaves. All traffic between the multi-pod servers (MP_IT_EPG and MP_WEB_EPG, in Presales_VRF) and the Internet is redirected to **one anycast destination**, 10.0.32.253 / 00:50:56:00:00:CC, which both units answer: each pod's traffic goes to its local unit.

### 1.2  Scope

**In scope:** the perimeter firewall's ports and access policies (pool, domain, AAEP, four vPC policy groups) and the Internet links' (L3 domain, AAEP, access policy group), P1's own interface and switch profiles, the VRF MP_Internet_VRF with the firewall's service BD, the contract MP_PERIM_Ct, the L3Out MP_INET_L3Out with its external EPG, the cluster control link, the anycast redirect policy MP_PERIM_PBR, the L4-L7 device MP_PERIM_FW with its concrete devices PERIM-DC1 (pod 1) and PERIM-DC2 (pod 2), the service graph MP_PERIM_PBR_SGT, four changes to the base's objects (C1–C4), and BFD on P1's own four default routes where version 1.1 built them without it (C5).

**Out of scope:** the base's objects other than C1–C4; the east-west firewall MP_FW and its models; perimeters P2–P6; the ASA configuration and its NAT; the Internet routers; the IPN and pod 2's spines; the system tenants; the objects of the other labs (Section 4.3).

### 1.3  Starting point

**The multi-pod base is in place** (Prepare-MultiPod-FW-Base-NIP, every step Present): leaf-c and leaf-d, Leaf201-202_vPC, MultiPod_AP with MP_IT_EPG (MP_IT_BD, 10.0.30.254/24) and MP_WEB_EPG (MP_WEB_BD, 10.0.31.254/24), both subnets private, and the filter MP_Any_Flt. No other perimeter is deployed. An east-west model (A1) may or may not be deployed: P1 does not depend on it.

## 2  Design overview

### 2.1  Topology

| Pod | Leaves | Cluster unit | Data (spanned EtherChannel) | Cluster control link | Internet link |
|---|---|---|---|---|---|
| 1 | leaf-a, leaf-b (101–102) | PERIM-DC1 | eth1/24 on both, MP_PERIM_DATA_Pod1_vPC | eth1/25 on both, MP_PERIM_CCL_DC1_vPC | eth1/12 on both, routed, to INET-RTR-1 |
| 2 | leaf-c, leaf-d (201–202) | PERIM-DC2 | eth1/24 on both, MP_PERIM_DATA_Pod2_vPC | eth1/25 on both, MP_PERIM_CCL_DC2_vPC | eth1/12 on both, routed, to INET-RTR-2 |

The two concrete devices are path holders, one per pod; the cluster is a single logical firewall MP_PERIM_FW with one cluster interface PERIM_OneArm on vlan-230, in the service BD MP_PERIM_SVC_BD (MP_Internet_VRF). The cluster control link is stretched across the pods in the Layer 2 bridge domain MP_PERIM_CCL_BD on vlan-239.

### 2.2  How the redirect works

MP_IT_EPG and MP_WEB_EPG (Presales_VRF) consume the contract MP_PERIM_Ct; the external EPG MP_INET_ExtEPG of MP_INET_L3Out (MP_Internet_VRF) provides it. The contract has scope tenant, because consumer and provider are in different VRFs, and one subject, Redirect_PERIM, which sends **all IP** to the service graph MP_PERIM_PBR_SGT. Its node N1 (MP_PERIM_FW, routed, GoTo) has both connectors on PERIM_OneArm in MP_PERIM_SVC_BD with the redirect policy MP_PERIM_PBR: one anycast destination.

Routing between the VRFs is leaked by the contract: 0.0.0.0/0 (shared route control on the external EPG) becomes the servers' default route in Presales_VRF; the servers' subnets, made "shared between VRFs" (C1, C2), become routes in MP_Internet_VRF for the replies. The external EPG classifies the Internet as 0.0.0.0/1 and 128.0.0.0/1, because 0.0.0.0/0 itself cannot classify a PBR provider's traffic.

### 2.3  With Model A1: the integrated firewall solution

| Traffic | Contract | Firewall | Service BD (VRF) |
|---|---|---|---|
| IT clients → web servers: SSH, HTTP, HTTPS | MP_IT-Web_Ct, subject Redirect_FW | MP_FW (A1) | MP_FW_SVC_BD (Presales_VRF) |
| IT clients → web servers: everything else | MP_IT-Web_Ct, subject Permit_Direct | none | — |
| IT clients and web servers ↔ Internet: all IP | MP_PERIM_Ct, subject Redirect_PERIM | MP_PERIM_FW (P1) | MP_PERIM_SVC_BD (MP_Internet_VRF) |

The two firewalls never see each other's traffic: the contracts have different providers (MP_WEB_EPG and MP_INET_ExtEPG), so no packet is inspected twice. Each has its own service BD (anycast requires a dedicated one each), ports, VLANs, cluster link and reset. If a unit of either cluster fails, its pod's traffic goes to the same cluster's unit in the other pod (anycast).

## 3  Addressing, naming and parameters

### 3.1  The firewall and the routers (reference — configured on the devices, not by this change)

| Item | Value |
|---|---|
| Cluster data address / MAC | 10.0.32.253 / 00:50:56:00:00:CC (both units), gateway 10.0.32.254 |
| Cluster control link | the units' own network, VLAN 239 |
| Public NAT | on the Internet routers or by the provider, not on the cluster: replies to a NAT address on the cluster would have no way back (Section 4.2) |
| INET-RTR-1 (pod 1) | 10.0.40.2 (to leaf-a), 10.0.40.6 (to leaf-b) |
| INET-RTR-2 (pod 2) | 10.0.40.10 (to leaf-c), 10.0.40.14 (to leaf-d) |
| BFD for the static routes (since 1.2) | On INET-RTR-1 toward 10.0.40.1 and 10.0.40.5, on INET-RTR-2 toward 10.0.40.9 and 10.0.40.13, single-hop, timers compatible with the fabric's default (50 ms × 3). **Required before C5 on a real fabric**: without a BFD neighbour the leaves withdraw their default routes. |

### 3.2  Fabric addresses

| Object | Address |
|---|---|
| MP_PERIM_SVC_BD gateway | 10.0.32.254/24 |
| MP_INET_L3Out, leaf-a / leaf-b eth1/12 | 10.0.40.1/30, 10.0.40.5/30 |
| MP_INET_L3Out, leaf-c / leaf-d eth1/12 | 10.0.40.9/30, 10.0.40.13/30 |
| Router IDs in MP_Internet_VRF | 10.0.40.101, .102, .201, .202 |

### 3.3  VLANs and ports

| VLAN / port | Use |
|---|---|
| vlan-230 | PERIM_OneArm (data), MP_PERIM_PhyPool |
| vlan-239 | Cluster control link, MP_PERIM_PhyPool |
| eth1/24 (all four leaves) | Data vPCs |
| eth1/25 (all four leaves) | Cluster control link vPCs |
| eth1/12 (all four leaves) | Routed links to the Internet routers |

## 4  Design decisions

### 4.1  Deviations from the reference lab guide

All values below are decided. D3–D7 were proposed in draft 0.9 and confirmed by the change owner on 12 December 2026; D11 was decided on 14 December 2026 (version 1.2).

| # | The reference design | This design | Reason |
|---|---|---|---|
| D1 | Discusses sharing the east-west firewall for the Internet edge | **A separate perimeter firewall, MP_PERIM_FW** | Change-owner decision, 11 December 2026; the design's own recommendation (Section 13.3.4). |
| D2 | One firewall model at a time | **P1 beside the east-west model (A1), as its own layer on the base** | Change-owner decision, 12 December 2026: an integrated firewall solution. P1 depends only on the base, so it can also sit beside Models B or C, and each has its own reset. |
| D3 | PERIM_SVC_BD leg on vlan-30 | **vlan-230** (leg) and **vlan-239** (cluster control link) in a new pool **MP_PERIM_PhyPool**, 230–239 (change-owner decision, 12 December 2026) | vlan-30 lies in the lab's Sales_PhyPool (10–30); 230–239 is in no pool. The design gives the cluster control link no VLAN. |
| D4 | No ports given for the perimeter cluster | Data **eth1/24**, cluster control link **eth1/25**, in P1's own **MP_P1_Pod1/Pod2_IntProf** and **SwProf** (change-owner decision, 12 December 2026) | eth1/20–21 are A1's; eth1/22 is reserved for Model B's failover link. Own profiles let P1's reset remove exactly its ports. |
| D5 | INET_L3Out on eth1/12 with vlan-230 | **Routed interfaces** on eth1/12, no VLAN; L3 domain **MP_INET_L3Dom** without a pool (change-owner decision, 12 December 2026) | Each leaf has its own /30 to its router: a routed port. vlan-230 is now the firewall's leg (D3). |
| D6 | Static 0.0.0.0/0 per border leaf, or eBGP | **Static 0.0.0.0/0 per border leaf**; router IDs 10.0.40.101/.102/.201/.202 (change-owner decision, 12 December 2026) | The simpler option the design names first; no router configuration in this lab. The design gives no router IDs. |
| D7 | PERIM_SVC_BD 10.0.30.254/24, destination 10.0.30.253 | **10.0.32.254/24**, destination **10.0.32.253** (change-owner decision, 12 December 2026) | 10.0.30.0/24 is now the base's MP_IT_BD. Same host addresses in the next free /24. |
| D8 | (P1 as Model A: IP SLA and health group on the anycast destination) | **No IP SLA, no health group, no threshold** | APIC 6.2 refuses IP SLA tracking and health groups with anycast (HTTP 400, measured 11 December 2026); without tracking a threshold never acts. Failover comes from the fabric's anycast forwarding and the cluster. |
| D9 | Protected tier DB_EPG (10.0.2.0/24 leaked) | **MP_IT_EPG and MP_WEB_EPG**, both consumers; their subnets shared (C1–C4) | Change-owner decision, 12 December 2026: both multi-pod tiers reach the Internet. DB_EPG belongs to the single-pod PBR lab. |
| D10 | Internet_VRF, INET_L3Out, INET_ExtEPG, PERIM_SVC_BD, PERIM_PBR, PERIM_Ct | **MP_Internet_VRF**, **MP_INET_L3Out**, **MP_INET_ExtEPG**, **MP_PERIM_SVC_BD**, **MP_PERIM_PBR**, **MP_PERIM_Ct** | The MP_ prefix on every multi-pod object (change-owner decision, 11 December 2026). |
| D11 | (Not addressed: static routes or eBGP, no failure detection) | **BFD on the four static 0.0.0.0/0 routes, at the default BFD timers (50 ms × 3)**; IP SLA tracking of the static routes later | Change-owner decision, 14 December 2026. A hung router, or a link that stays up but no longer forwards, is detected in about 150 ms instead of never; link-down was already covered. IP SLA, which would also catch a router's provider failure (all of a pod's exits share one router), cannot be set by the platform yet (NS-28). BFD timers other than the default can be set since 14 December 2026 (a BFD interface policy bound on MP_INET_IP); this NIP keeps the default, as decided. eBGP with BFD stays the alternative to D6, but the platform cannot yet set BFD on a BGP peer (NS-29). |

### 4.2  Design rules

- **Replies to public NAT addresses on the cluster would have no way back in this design, so the NAT is not done there (found and decided 17 December 2026).** MP_Internet_VRF has no route for the NAT pools (only 0.0.0.0/0 toward the routers, the service BD and the servers' copied subnets), and no contract rule lets the Internet reach the firewall itself. Traffic to the servers' own addresses works. The P3 NIP settles this as its decision D10, and it applies here: the public NAT is done on the Internet routers or by the provider, and the cluster only inspects (this design as written, no ACI change). Where the NAT must be on the firewall, a perimeter with an L3Out to the firewall replaces this one. The pools as subnets of MP_PERIM_SVC_BD were measured and are not chosen.
- **No protocol or policy defaults are configured explicitly** (rule R6): the policy groups set only their AAEP (and LACP policy for the vPCs); no static-route preference; the CCL EPG's domain immediacy is not set.
- **One anycast destination** for the whole cluster; no pod-aware redirection (not allowed with anycast).
- **The firewall's interface lives only in MP_PERIM_SVC_BD**, in the provider VRF, never in a server BD.
- **Only 0.0.0.0/0 is leaked into Presales_VRF**; the Internet's own prefixes stay in MP_Internet_VRF.
- **Every static default route is tracked with BFD** (D11), at the fabric's default BFD timers: no BFD interface policy is bound to MP_INET_IP.
- **What the platform can and cannot set for BFD** (14 December 2026; full table in the NIP authoring runbook):
  - **Can:** BFD on a static route (this NIP, C5); a BFD interface policy (timers, admin state, echo) bound on an L3Out interface profile, should the change owner want timers other than the default.
  - **Cannot yet:** BFD on a BGP peer (NS-29), so the eBGP alternative to D6 would detect a failed router only at the BGP hold timer; BFD on OSPF (NS-30); BFD authentication or multihop (NS-27); IP SLA tracking (NS-28).
  - **In this lab:** the simulator forms no BFD session. The APIC holds the setting (verified, `rtCtrl=bfd`), but the failover time of test T5 can only be shown on a real fabric with INET-RTR-1/2 running BFD.

### 4.3  Coexistence with the other labs

As in the base's Section 4.3. **Shared with the PBR lab and Model A1**, created only if missing: LACP_Active and Leaf101-102_vPC. While P1 is deployed the PBR lab's reset stops at those two; reset P1 first.

**Default route in Presales_VRF.** The leaked 0.0.0.0/0 is installed on every leaf where Presales_VRF is deployed, but only EPGs bound to MP_PERIM_Ct may use it. Presales_VRF also holds the transit-routing lab's BGP_L3Out and OSPF_L3Out; they export only explicitly listed prefixes, so 0.0.0.0/0 is not advertised to the Nexus or the Catalyst.

**The base's check while P1 is deployed.** The base NIP's Steps 13 and 14 expect the subnets private: they read Different (shared) until P1's reset runs. Expected.

**Clash check:** eth1/12, eth1/24 and eth1/25 are used by no other lab on any leaf; vlan-230–239 by no other pool; 10.0.32.0/24 and 10.0.40.0/28 by no other object; no other VRF named MP_Internet_VRF.

### 4.4  Changes to existing objects

| # | Object | Attribute | From | To | Source |
|---|---|---|---|---|---|
| C1 | Bridge domain MP_IT_BD (the base's), subnet 10.0.30.254/24 | Scope | private | **shared** | D9 |
| C2 | Bridge domain MP_WEB_BD (the base's), subnet 10.0.31.254/24 | Scope | private | **shared** | D9 |
| C3 | EPG MP_IT_EPG (the base's) | Consumed contracts | MP_IT-Web_Ct | + **MP_PERIM_Ct** | D9 |
| C4 | EPG MP_WEB_EPG (the base's) | Consumed contracts | none | + **MP_PERIM_Ct** | D9 |
| C5 | L3Out MP_INET_L3Out (P1's own, as version 1.1 built it), static route 0.0.0.0/0 on leaves 101, 102, 201, 202 | BFD | off | **on** | D11 |

### 4.5  Revision history

| Version | Date | Change | Deployed by |
|---|---|---|---|
| 0.9 | 12 December 2026 | Draft; D3–D7 in Section 4.1 proposed. | Not deployed |
| 1.0 | 12 December 2026 | D3–D7 confirmed by the change owner. | Pipeline 532: stopped at the APIC (MP_PERIM_PBR's description held an apostrophe, which the APIC refuses); the rest of Terraform's part created, Ansible's not run |
| 1.1 | 12 December 2026 | Change set: MP_PERIM_PBR's description without the apostrophe. | Pipeline 535 (with 532's objects); verified 22/22 rows; 12 faults, all pod 2 |
| 1.2 | 14 December 2026 | D11: BFD on the four static default routes (Step 20; C5 where 1.1 is deployed). Section 7: cancel the older gates before approving the newest. | Deployed 14 December 2026 by pipeline 560 / child 561 (a full rebuild after an APIC restart): C5 verified, `rtCtrl=bfd` on all four routes |
| 1.3 | 14 December 2026 | Documentation only: what the platform can and cannot set for BFD (Section 4.2), D11's reason corrected (BFD interface policies are settable since 14 December 2026; BGP-peer BFD is not, NS-29). No change to the design or the change set. | Nothing to deploy |
| 1.4 | 17 December 2026 | Documentation only: the return path for the cluster's public NAT addresses is open (Section 4.2), as in the P3 NIP. No change to the change set's objects. | Nothing to deploy |
| 1.5 | 17 December 2026 | Documentation only: the return path for public NAT, decided in the P3 NIP: NAT on the Internet routers or by the provider, not on the cluster (Section 4.2). | Nothing to deploy |

## 5  Implementation rules

| Rule | Requirement |
|---|---|
| R1 — Through the platform only | Enter every object as intent in the source of truth through the platform. |
| R2 — Verify before configuring | Check every step against the source of truth; report Present / Missing / Different; make no change. |
| R3 — Configure only what is missing | After approval, create only what is Missing, in order, and read each back. |
| R4 — Change only C1–C5 | Never modify an existing object except C1–C5, each only if the change owner approved it. |
| R5 — Stay in scope | Do not touch the system tenants or the objects of Section 4.3. |
| R6 — Defaults stay unset | A setting this document does not give is not written. |
| R7 — Deployment belongs to the engineer | Do not start, retry, approve or cancel a pipeline. |
| R8 — No assumptions | If a value is missing, ask. |
| R9 — Base first, one perimeter | Implement only when the base is Present and no other perimeter is deployed. An east-west model may be deployed. |

## 6  Implementation procedure

| Phase | Objects | Depends on |
|---|---|---|
| 6.1 Shared | LACP_Active, Leaf101-102_vPC | — |
| 6.2 Access policies | MP_PERIM_PhyPool → MP_PERIM_PhyDom → MP_PERIM_AAEP; MP_INET_L3Dom → MP_INET_AAEP | — |
| 6.3 Ports | four vPC policy groups, MP_INET_IPG → P1's interface and switch profiles | 6.1, 6.2 |
| 6.4 Internet edge | MP_Internet_VRF → MP_PERIM_SVC_BD → MP_PERIM_Ct → MP_INET_L3Out | base, 6.2 |
| 6.5 Cluster control link | MP_PERIM_CCL_BD → MP_PERIM_CCL_EPG → domain → two vPC paths | base, 6.3, 6.4 |
| 6.6 L4-L7 service | MP_PERIM_PBR → MP_PERIM_FW → PERIM-DC1, PERIM-DC2 → MP_PERIM_PBR_SGT → Redirect_PERIM | 6.3, 6.4 |
| 6.7 The base's servers | C1–C4 | 6.4 |
| 6.8 Failure detection on the default routes | C5 | 6.4 |

### 6.1  Shared with the PBR lab and Model A1

#### Step 1 — LACP policy LACP_Active (shared)

| Setting | Value |
|---|---|
| Mode | active |

#### Step 2 — vPC protection group Leaf101-102_vPC (shared)

| Setting | Value |
|---|---|
| ID / switches | 100 / 101 and 102 |

### 6.2  Access policies

#### Step 3 — VLAN pool MP_PERIM_PhyPool

| Setting | Value |
|---|---|
| Allocation / range | static / vlan-230 – vlan-239 (role external) |

#### Step 4 — Physical domain MP_PERIM_PhyDom

| Setting | Value |
|---|---|
| VLAN pool | MP_PERIM_PhyPool |

#### Step 5 — AAEP MP_PERIM_AAEP

| Setting | Value |
|---|---|
| Domains | MP_PERIM_PhyDom |

#### Step 6 — L3 domain MP_INET_L3Dom

| Setting | Value |
|---|---|
| VLAN pool | none (routed interfaces, D5) |

#### Step 7 — AAEP MP_INET_AAEP

| Setting | Value |
|---|---|
| Domains | MP_INET_L3Dom (L3) |

### 6.3  The ports

#### Step 8 — vPC policy group MP_PERIM_DATA_Pod1_vPC

| Setting | Value |
|---|---|
| AAEP / port channel policy | MP_PERIM_AAEP / LACP_Active |

#### Step 9 — vPC policy group MP_PERIM_DATA_Pod2_vPC

| Setting | Value |
|---|---|
| AAEP / port channel policy | MP_PERIM_AAEP / LACP_Active |

#### Step 10 — vPC policy group MP_PERIM_CCL_DC1_vPC

| Setting | Value |
|---|---|
| AAEP / port channel policy | MP_PERIM_AAEP / LACP_Active |

#### Step 11 — vPC policy group MP_PERIM_CCL_DC2_vPC

| Setting | Value |
|---|---|
| AAEP / port channel policy | MP_PERIM_AAEP / LACP_Active |

#### Step 12 — Access policy group MP_INET_IPG

| Setting | Value |
|---|---|
| AAEP | MP_INET_AAEP |

#### Step 13 — Interface profile MP_P1_Pod1_IntProf

| Selector | Ports | Policy group |
|---|---|---|
| MP_PERIM_Data | 1/24 | MP_PERIM_DATA_Pod1_vPC |
| MP_PERIM_CCL | 1/25 | MP_PERIM_CCL_DC1_vPC |
| MP_INET | 1/12 | MP_INET_IPG |

#### Step 14 — Switch profile MP_P1_Pod1_SwProf

| Setting | Value |
|---|---|
| Nodes / interface profile | 101–102 / MP_P1_Pod1_IntProf |

#### Step 15 — Interface profile MP_P1_Pod2_IntProf

| Selector | Ports | Policy group |
|---|---|---|
| MP_PERIM_Data | 1/24 | MP_PERIM_DATA_Pod2_vPC |
| MP_PERIM_CCL | 1/25 | MP_PERIM_CCL_DC2_vPC |
| MP_INET | 1/12 | MP_INET_IPG |

#### Step 16 — Switch profile MP_P1_Pod2_SwProf

| Setting | Value |
|---|---|
| Nodes / interface profile | 201–202 / MP_P1_Pod2_IntProf |

### 6.4  The Internet edge

#### Step 17 — VRF MP_Internet_VRF

| Setting | Value |
|---|---|
| Description | Multi-pod Internet edge |

#### Step 18 — Bridge domain MP_PERIM_SVC_BD

| Setting | Value |
|---|---|
| VRF | MP_Internet_VRF |
| Subnet | 10.0.32.254/24, private |
| ARP flooding / IP data-plane learning | on / off |

#### Step 19 — Contract MP_PERIM_Ct

| Setting | Value |
|---|---|
| Scope | tenant |
| Subject / filter | Redirect_PERIM / MP_Any_Flt (the base's: all IP) |

#### Step 20 — L3Out MP_INET_L3Out

| Setting | Value |
|---|---|
| VRF / domain / routing | MP_Internet_VRF / MP_INET_L3Dom / static |
| Node profile MP_INET_NP | 101 (router ID 10.0.40.101, 0.0.0.0/0 via 10.0.40.2), 102 (10.0.40.102, via 10.0.40.6), 201 (10.0.40.201, via 10.0.40.10), 202 (10.0.40.202, via 10.0.40.14); BFD on each 0.0.0.0/0 (D11) |
| Interface profile MP_INET_IP | routed eth1/12: 101 10.0.40.1/30, 102 10.0.40.5/30, 201 10.0.40.9/30, 202 10.0.40.13/30 |
| External EPG MP_INET_ExtEPG | 0.0.0.0/1 and 128.0.0.0/1: external subnets for the external EPG + shared security import; 0.0.0.0/0: shared route control |
| Provided contract | MP_PERIM_Ct |

### 6.5  The cluster control link

#### Step 21 — Bridge domain MP_PERIM_CCL_BD

| Setting | Value |
|---|---|
| VRF | MP_Internet_VRF |
| Subnet | none |
| Unicast routing | off (Layer 2 only) |
| L2 unknown unicast / ARP flooding | flood / on |

#### Step 22 — EPG MP_PERIM_CCL_EPG

| Setting | Value |
|---|---|
| Application profile / bridge domain | MultiPod_AP / MP_PERIM_CCL_BD |

#### Step 23 — MP_PERIM_CCL_EPG on the physical domain MP_PERIM_PhyDom

#### Step 24 — MP_PERIM_CCL_EPG on MP_PERIM_CCL_DC1_vPC

| Setting | Value |
|---|---|
| Path | pod 1, vPC 101–102, MP_PERIM_CCL_DC1_vPC |
| Encapsulation | vlan-239 |

#### Step 25 — MP_PERIM_CCL_EPG on MP_PERIM_CCL_DC2_vPC

| Setting | Value |
|---|---|
| Path | pod 2, vPC 201–202, MP_PERIM_CCL_DC2_vPC |
| Encapsulation | vlan-239 |

### 6.6  The L4-L7 service

#### Step 26 — Redirect policy MP_PERIM_PBR

| Setting | Value |
|---|---|
| Destination type | L3 |
| Anycast endpoint | enabled |
| Threshold | none (D8) |
| Destination | 10.0.32.253 / 00:50:56:00:00:CC |
| IP SLA / health group | none (D8) |

#### Step 27 — L4-L7 device MP_PERIM_FW

| Setting | Value |
|---|---|
| Type / service / function / context | Physical / Firewall / GoTo / single |
| Domain | MP_PERIM_PhyDom |
| Cluster interface | PERIM_OneArm, vlan-230 |

#### Step 28 — Concrete device PERIM-DC1

| Setting | Value |
|---|---|
| Interface | PERIM-DC1-Data → PERIM_OneArm, pod 1, vPC 101–102, MP_PERIM_DATA_Pod1_vPC |

#### Step 29 — Concrete device PERIM-DC2

| Setting | Value |
|---|---|
| Interface | PERIM-DC2-Data → PERIM_OneArm, pod 2, vPC 201–202, MP_PERIM_DATA_Pod2_vPC |

#### Step 30 — Service graph MP_PERIM_PBR_SGT

| Setting | Value |
|---|---|
| Node | N1 on MP_PERIM_FW, firewall routed |
| Consumer and provider connector | PERIM_OneArm, MP_PERIM_SVC_BD, MP_PERIM_PBR |
| Contract | MP_PERIM_Ct |

#### Step 31 — Service graph on the subject Redirect_PERIM

| Setting | Value |
|---|---|
| Subject / filter | Redirect_PERIM / MP_Any_Flt |
| Service graph | MP_PERIM_PBR_SGT |

### 6.7  The base's servers (C1–C4)

#### Step 32 — MP_IT_BD subnet shared between VRFs (C1)

| Setting | Value |
|---|---|
| Subnet / scope | 10.0.30.254/24 / shared |

#### Step 33 — MP_WEB_BD subnet shared between VRFs (C2)

| Setting | Value |
|---|---|
| Subnet / scope | 10.0.31.254/24 / shared |

#### Step 34 — MP_IT_EPG consumes MP_PERIM_Ct (C3)

#### Step 35 — MP_WEB_EPG consumes MP_PERIM_Ct (C4)

### 6.8  Failure detection on the default routes (C5)

#### Step 36 — BFD on the four static default routes (C5)

Only where version 1.1 is deployed (its routes have no BFD); a new build gets BFD in Step 20.

| Setting | Value |
|---|---|
| Routes | MP_INET_L3Out / MP_INET_NP, 0.0.0.0/0 on nodes 101, 102, 201, 202 |
| BFD | on (route control BFD); next hops, preference and description unchanged |
| Precondition (real fabric) | INET-RTR-1/2 run BFD for these static routes (Section 3.1) |

## 7  Deployment (engineer)

Carried out by the engineer (rule R7). Tenant writes start pipelines by themselves; only the **newest** carries the complete change.

#### Step 37 — Pre-change checks

- The base is Present (check the multi-pod base NIP; with P1 deployed its Steps 13–14 read Different, Section 4.3) and no other perimeter is deployed.
- The lab containers are running; `bootstrap_nautobot.py --verify` prints OK.
- For C5 on a real fabric: INET-RTR-1/2 already run BFD for the static routes toward the four leaves (Section 3.1).

#### Step 38 — Review and approve the newest pipeline

**Expected plan, new build:** creations only, plus C1–C4: the two subnets' scope (Ansible) and two new contract bindings. Nothing removed or replaced.

**Expected plan, 1.1 → 1.2 (C5 only):** Terraform no change; Ansible changes the four static routes (BFD on), nothing created or removed. C5 is four writes, so four pipelines; only the newest carries all four routes.

**First** cancel the terraform_apply job of every older pipeline, **then** approve the newest one's. In the other order GitLab treats the older jobs as outdated deployments and refuses to cancel them (knowledge/runbooks/Nautobot-Pipeline-Webhook.md).

## 8  Verification

### 8.1  Configuration on the APIC

| APIC location | Expected |
|---|---|
| Fabric > Access Policies > Pools > VLAN | MP_PERIM_PhyPool, static, 230–239 |
| Fabric > Access Policies > Physical and External Domains | MP_PERIM_PhyDom (MP_PERIM_PhyPool), L3 domain MP_INET_L3Dom |
| Fabric > Access Policies > Policies > Global > Attachable Access Entity Profiles | MP_PERIM_AAEP (MP_PERIM_PhyDom), MP_INET_AAEP (MP_INET_L3Dom) |
| Fabric > Access Policies > Interfaces > Leaf Interfaces > Policy Groups | VPC: MP_PERIM_DATA_Pod1/Pod2_vPC, MP_PERIM_CCL_DC1/DC2_vPC (MP_PERIM_AAEP, LACP_Active); Leaf Access Port: MP_INET_IPG (MP_INET_AAEP) |
| Fabric > Access Policies > Interfaces > Leaf Interfaces > Profiles | MP_P1_Pod1_IntProf and MP_P1_Pod2_IntProf: MP_PERIM_Data 1/24, MP_PERIM_CCL 1/25, MP_INET 1/12 |
| Fabric > Access Policies > Switches > Leaf Switches > Profiles | MP_P1_Pod1_SwProf (101–102), MP_P1_Pod2_SwProf (201–202) |
| Tenants > sales > Networking > VRFs | MP_Internet_VRF |
| Tenants > sales > Networking > Bridge Domains > MP_PERIM_SVC_BD | MP_Internet_VRF, 10.0.32.254/24, ARP flooding, no IP data-plane learning |
| Tenants > sales > Networking > Bridge Domains > MP_IT_BD, MP_WEB_BD | Subnets 10.0.30.254/24 and 10.0.31.254/24 shared between VRFs (C1, C2) |
| Tenants > sales > Networking > L3Outs > MP_INET_L3Out | MP_Internet_VRF, MP_INET_L3Dom; nodes 101, 102, 201, 202 with a static 0.0.0.0/0; routed eth1/12 |
| … > MP_INET_L3Out > Logical Node Profiles > MP_INET_NP > Configured Nodes > (each node) > Static Routes > 0.0.0.0/0 | Route Control: BFD checked (C5) |
| Tenants > sales > Networking > L3Outs > MP_INET_L3Out > External EPGs > MP_INET_ExtEPG | 0.0.0.0/1 and 128.0.0.0/1 external subnets + shared security import; 0.0.0.0/0 shared route control; provides MP_PERIM_Ct |
| Tenants > sales > Contracts > Standard > MP_PERIM_Ct | Scope tenant; Redirect_PERIM (MP_Any_Flt) with MP_PERIM_PBR_SGT |
| Tenants > sales > Application Profiles > MultiPod_AP | MP_IT_EPG and MP_WEB_EPG consume MP_PERIM_Ct (C3, C4); MP_PERIM_CCL_EPG on MP_PERIM_PhyDom, vPCs in pod 1 and 2 on vlan-239 |
| Tenants > sales > Networking > Bridge Domains > MP_PERIM_CCL_BD | Unicast routing off, L2 unknown unicast flood, ARP flooding |
| Tenants > sales > Services > L4-L7 > Devices > MP_PERIM_FW | Physical, MP_PERIM_PhyDom, GoTo, single; PERIM_OneArm vlan-230; PERIM-DC1 (pod 1), PERIM-DC2 (pod 2) |
| Tenants > sales > Policies > Protocol > L4-L7 Policy-Based Redirect > MP_PERIM_PBR | Anycast endpoint enabled, no threshold, destination 10.0.32.253 / 00:50:56:00:00:CC |
| Tenants > sales > Services > L4-L7 > Service Graph Templates > MP_PERIM_PBR_SGT | Node N1 on MP_PERIM_FW, routed, redirect |

### 8.2  Platform checks

Expected fault families, all from the pod that does not exist in this lab: **"Node Cannot Deploy EPG, Node belongs to different POD"** (F1298) and **"Node Not Leaf For Infra Policies"** (F0699 / F1299) on nodes 201 and 202, as for Model A1; the L3Out's pod-2 border leaves are expected to raise the same family (not yet measured). With BFD on the static routes (C5), whether the simulator raises a fault for a BFD session that has no neighbour is not yet measured; a new fault there is a lab effect, not a configuration error. The rest of the design was measured on a throwaway tenant with the same shape, pod 1 only (12 December 2026): anycast accepted, the device without configuration issue, the graph instance applied, no fault.

### 8.3  Functional tests (with real pods, firewalls and routers)

| # | Command | Expected |
|---|---|---|
| T1 | From an IT client and from a web server: curl an Internet address | Success, through the perimeter cluster (its connection table shows the session, NAT applied) |
| T2 | With A1 deployed, from an IT client: curl http://web | Through MP_FW only, never through MP_PERIM_FW |
| T3 | Fail PERIM-DC1's data link | Pod 1's Internet traffic still reaches the cluster (spanned EtherChannel, other leaf) |
| T4 | Fail PERIM-DC1 | Pod 1's Internet traffic goes to PERIM-DC2 (anycast) |
| T5 | On INET-RTR-1, stop forwarding toward leaf-a with the link up (or stop its BFD toward 10.0.40.1) | Within about 150 ms leaf-a withdraws its 0.0.0.0/0; pod 1 leaves through leaf-b. Restored: the route returns. |

### 8.4  Limits of the lab simulator

Single pod: the APIC stores pod 2's border leaves, paths and concrete device and deploys none of them. No traffic flows, no router answers, no route is learned. The simulator does not render inter-VRF L3Out rules completely (measured 12 December 2026: with the graph, the leaf showed the Internet → server redirect but no server → Internet rule; with a plain permit contract, no rule at all), so the leaves' zoning rules are no evidence for this design here; the APIC's acceptance is.

## 9  Rollback

- **APIC:** restore the pre-apply backup (knowledge/runbooks/ACI-Restore-From-Pre-Apply-Backup.md).
- **C5 alone:** `update_l3out_static_route` with BFD off on the four routes; the next pipeline clears BFD on the APIC.
- **Source of truth:** the demo reset Configure-MultiPod-FW-NIP-P1.demo-reset.yaml turns the base's subnets back to private, unbinds MP_PERIM_Ct from the base's EPGs and removes everything P1 added, back to the base. An east-west model stays as it is.

## Appendix A — Object checklist in dependency order

| Object | Type | Key values | Step |
|---|---|---|---|
| LACP_Active, Leaf101-102_vPC | Shared | active; ID 100 | 1–2 |
| MP_PERIM_PhyPool, MP_PERIM_PhyDom, MP_PERIM_AAEP | Access policies | static 230–239 | 3–5 |
| MP_INET_L3Dom, MP_INET_AAEP | Access policies | no pool | 6–7 |
| MP_PERIM_DATA_Pod1/Pod2_vPC, MP_PERIM_CCL_DC1/DC2_vPC | vPC policy groups | MP_PERIM_AAEP, LACP_Active | 8–11 |
| MP_INET_IPG | Access policy group | MP_INET_AAEP | 12 |
| MP_P1_Pod1_IntProf / SwProf | Profiles | 1/24, 1/25, 1/12; nodes 101–102 | 13–14 |
| MP_P1_Pod2_IntProf / SwProf | Profiles | 1/24, 1/25, 1/12; nodes 201–202 | 15–16 |
| MP_Internet_VRF | VRF | — | 17 |
| MP_PERIM_SVC_BD | Bridge domain | 10.0.32.254/24, no IP learning | 18 |
| MP_PERIM_Ct | Contract | tenant; Redirect_PERIM (MP_Any_Flt) | 19 |
| MP_INET_L3Out | L3Out | four border leaves, static 0/0 with BFD, MP_INET_ExtEPG | 20 |
| MP_PERIM_CCL_BD, MP_PERIM_CCL_EPG | Cluster control link | Layer 2; vlan-239, pods 1 and 2 | 21–25 |
| MP_PERIM_PBR | Redirect policy | anycast, 10.0.32.253 | 26 |
| MP_PERIM_FW, PERIM-DC1, PERIM-DC2 | L4-L7 device | physical, PERIM_OneArm vlan-230 | 27–29 |
| MP_PERIM_PBR_SGT | Service graph | N1 routed; PERIM_OneArm / MP_PERIM_SVC_BD / MP_PERIM_PBR | 30–31 |
| MP_IT_BD, MP_WEB_BD, MP_IT_EPG, MP_WEB_EPG | The base's | subnets shared; consume MP_PERIM_Ct (C1–C4) | 32–35 |
| MP_INET_L3Out's four 0.0.0.0/0 | P1's own (1.1) | BFD on (C5) | 36 |

## Appendix B — Using this document with the platform's AI agent

The agent implements the change set Configure-MultiPod-FW-NIP-P1.changeset.yaml, never the prose. In VS Code, persona Network Platform Operator:

| You type | The agent |
|---|---|
| Check the multi-pod P1 NIP | Reports what is Present, Missing or Different, and asks C1–C5 as yes/no questions. Writes nothing. |
| Yes, implement it | Creates what is missing and C1–C5 where approved, in order, reads each back, and names the pipeline to review. |
| Is the APIC as the NIP says? | After the approved apply, checks Section 8.1 against the APIC's read-back. |
