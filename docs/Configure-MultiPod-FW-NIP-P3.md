# Configure the Multi-Pod Internet Perimeter — P3 (Active/Standby Pair per Pod) — Network Implementation Plan (NIP)

*Cisco ACI · tenant sales · MP_IT_EPG and MP_WEB_EPG → Internet through the perimeter pair of the server's own pod, one-arm, inter-VRF pod-aware PBR*

|  |  |
|---|---|
| Document | Network Implementation Plan (NIP) |
| Change | Internet access for the multi-pod IT clients and web servers, all of it inspected by the perimeter ASA Active/Standby pair of the server's own pod, with the Internet edge in its own VRF |
| Variant | **Perimeter P3**: two independent ASA failover pairs, one per pod, one-arm, two tracked destinations with **pod-aware (location-based) redirection**, between the servers' VRF and the Internet VRF. Deployed on the base Prepare-MultiPod-FW-Base-NIP **after P1 has been reset** (decision D9). Perimeters P1–P6 replace each other on the same base, one at a time; an east-west model (A1, B or C) may sit beside it. |
| Version / date | 1.6 · 17 December 2026 (revision history: Section 4.5) |
| Status | **Deployed 16 December 2026** (pipelines 751 and 754): every row of Section 8.1 verified on the APIC; the lab's faults are those of Section 8.2. **D10 decided** (17 December 2026): the public NAT is done on the Internet routers or by the provider, so P3 stays as built; NAT on the firewall pairs would need an L3Out perimeter instead |
| Prepared by | Network Platform Engineering |
| Reference | ACI Multi-Pod — Anycast PBR to an ASA Cluster (design document v14), Sections 13.3.2 and 13.3.7, option P3. Where this document differs from it, this document prevails (Section 4). |
| Implemented through | The Network Platform Engineering Platform: intent in Nautobot, deployment by the GitLab pipeline. No configuration is entered on the APIC by hand. |
| Not in this document | The base's objects (its own NIP); the east-west firewall MP_FW and its models; the ASA failover configuration and the public NAT; the Internet routers' configuration (Section 3.1 lists what they need); the Inter-Pod Network; credentials of any kind |

> **Static routing instead of host routes, by decision (D1).** The reference's P3 advertises the servers' /32 host routes so that inbound traffic enters the pod where each server lives. This design keeps P1's static default routes with BFD and advertises nothing: every published service has its own address in its own pod, so the Internet routers reach the right pod by static routes of their own. That holds only under the three conditions of Section 4.2. If one fails, the reference's design (eBGP and host routes) is the one to use, and BFD on the BGP peers cannot be set by the platform yet (NS-29).

> **Decision D10 (17 December 2026): where the public NAT is done.** A reply to a public NAT address can only come back if the fabric knows where that address lives. P3 gives MP_Internet_VRF no route for NAT pools on the pairs and no rule letting the Internet reach the firewall itself, so: **the public NAT is done on INET-RTR-1 / INET-RTR-2 or by the provider** (option 1), and the pairs only inspect. P3 works for this as built, with no ACI change. **If the NAT has to be on the firewall pairs**, P3 is not the right perimeter: use one where the firewall is reached over an L3Out (option 3; P2 or P6), Cisco's documented design for NAT on a firewall. Option 2 (the pools inside the service BD) was measured and is not chosen. Section 4.2 sets out the three options.

> **Pod-aware redirection with the L3Out in a separate VRF is accepted (measured).** Cisco documents location-based PBR with the L3Out in the servers' VRF; the reference asked to validate the separate MP_Internet_VRF first. On 16 December 2026 the APIC (6.2) was asked directly, on a throwaway tenant with this design's shape: it accepted the pod-aware policy with pod IDs 1 and 2, IP SLA and health groups, applied the service graph and left no fault on the policy, the device or the graph. The same day it was deployed in tenant sales and read back with `programLocalPodOnly` yes and pod IDs 1 and 2 (Section 8.2).

## 1  Introduction

### 1.1  Purpose

This document deploys **perimeter option P3** of the multi-pod design: a dedicated Internet perimeter made of two independent ASA failover pairs, one in each pod. Each unit has its own data vPC to its pod's leaf pair; each pair's failover link runs through the fabric inside its own pod. The Internet edge has its own VRF, MP_Internet_VRF, with the L3Out MP_INET_L3Out on all four leaves. All traffic between the multi-pod servers (MP_IT_EPG and MP_WEB_EPG, in Presales_VRF) and the Internet is redirected to **two tracked destinations**, 10.0.32.11 (the pod-1 pair) and 10.0.32.12 (the pod-2 pair), with **pod-aware redirection**: each leaf sends the traffic of its servers to its own pod's pair.

### 1.2  Scope

**In scope:** the perimeter firewalls' access policies (pool, domain, AAEP, four data vPC policy groups, one access policy group for the failover links) and the Internet links' (L3 domain, AAEP, access policy group), P3's own interface and switch profiles, the VRF MP_Internet_VRF with the firewalls' service BD, the contract MP_PERIM_Ct, the L3Out MP_INET_L3Out with its external EPG and its BFD-tracked static default routes, each pair's failover link (one Layer 2 bridge domain and EPG per pod), the IP SLA policy MP_PERIM_SLA, the health groups MP_PERIM_HG_Pod1 and MP_PERIM_HG_Pod2, the pod-aware redirect policy MP_PERIM_PBR, the L4-L7 device MP_PERIM_FW with its four concrete devices, the service graph MP_PERIM_PBR_SGT, and four changes to the base's objects (C1–C4, the same as P1's).

**Out of scope:** the base's objects other than C1–C4; the east-west firewall MP_FW and its models; perimeters P1, P2, P4–P6; the ASA configuration and its NAT; the Internet routers; the IPN and pod 2's spines; the system tenants; the objects of the other labs (Section 4.3).

### 1.3  Starting point

**The multi-pod base is in place** (Prepare-MultiPod-FW-Base-NIP, every step Present): leaf-c and leaf-d, Leaf201-202_vPC, MultiPod_AP with MP_IT_EPG (MP_IT_BD, 10.0.30.254/24) and MP_WEB_EPG (MP_WEB_BD, 10.0.31.254/24), both subnets private, and the filter MP_Any_Flt. **P1 has been reset** (Configure-MultiPod-FW-NIP-P1.demo-reset.yaml): no MP_PERIM_FW, MP_PERIM_PBR, MP_PERIM_Ct, MP_INET_L3Out, MP_Internet_VRF or P1 port, and the base's subnets private again. No other perimeter is deployed. An east-west model may or may not be deployed: P3 does not depend on it.

## 2  Design overview

### 2.1  Topology

| Pod | Leaves | Pair | Active unit: data vPC | Standby unit: data vPC | Failover link (one port per unit) | Internet link |
|---|---|---|---|---|---|---|
| 1 | leaf-a, leaf-b (101–102) | PERIM-P1-A / PERIM-P1-S | eth1/24 on both, MP_PERIM_P1A_vPC | eth1/26 on both, MP_PERIM_P1S_vPC | PERIM-P1-A leaf-a eth1/25, PERIM-P1-S leaf-b eth1/25 | eth1/12 on both, routed, to INET-RTR-1 |
| 2 | leaf-c, leaf-d (201–202) | PERIM-P2-A / PERIM-P2-S | eth1/24 on both, MP_PERIM_P2A_vPC | eth1/26 on both, MP_PERIM_P2S_vPC | PERIM-P2-A leaf-c eth1/25, PERIM-P2-S leaf-d eth1/25 | eth1/12 on both, routed, to INET-RTR-2 |

The four concrete devices are path holders; the L4-L7 device MP_PERIM_FW is one logical firewall with one cluster interface PERIM_OneArm on vlan-230 that lists all four, in the service BD MP_PERIM_SVC_BD (MP_Internet_VRF). Each pair's failover and state link runs through the fabric in its own pod's Layer 2 bridge domain on vlan-239: MP_PERIM_FOL_Pod1_BD in pod 1, MP_PERIM_FOL_Pod2_BD in pod 2. The two pairs never share a flood domain.

### 2.2  How the redirect works

MP_IT_EPG and MP_WEB_EPG (Presales_VRF) consume the contract MP_PERIM_Ct; the external EPG MP_INET_ExtEPG of MP_INET_L3Out (MP_Internet_VRF) provides it. The contract has scope tenant, because consumer and provider are in different VRFs, and one subject, Redirect_PERIM, which sends **all IP** to the service graph MP_PERIM_PBR_SGT. Its node N1 (MP_PERIM_FW, routed, GoTo) has both connectors on PERIM_OneArm in MP_PERIM_SVC_BD with the redirect policy MP_PERIM_PBR: two destinations, 10.0.32.11 / 00:00:0C:9F:F0:31 in pod 1 and 10.0.32.12 / 00:00:0C:9F:F0:32 in pod 2.

In this inter-VRF contract the redirect is applied on the server's leaf in both directions, whichever border leaf the Internet traffic enters through. With **pod-aware redirection** each leaf uses only its own pod's destination: a server in pod 1 is always inspected by the pod-1 pair, outbound and inbound, so both directions of a flow meet the same pair. This is what makes the two independent pairs safe here, and why Model B (east-west, where the two ends of a flow can sit in different pods) must not use it.

Routing between the VRFs is leaked by the contract, as in P1: 0.0.0.0/0 (shared route control on the external EPG) becomes the servers' default route in Presales_VRF; the servers' subnets, made "shared between VRFs" (C1, C2), become routes in MP_Internet_VRF for the replies. Each border leaf has one static 0.0.0.0/0 to its Internet router, tracked with BFD.

### 2.3  Tracking, and what happens when a firewall fails

Each destination belongs to its own health group (MP_PERIM_HG_Pod1, MP_PERIM_HG_Pod2) and is probed by the IP SLA policy MP_PERIM_SLA (ICMP every 2 s, down after 3 missed probes).

| Failure | Result |
|---|---|
| The active unit of a pair | Its standby unit takes over the pair's IP and MAC. The destination stays up; flows continue (state link). |
| A whole pair | Its destination is marked down; one of two destinations is still up (50 %), above the threshold's minimum, so the policy stays in service. Which destination that pod's leaves then use is not measured in this lab [to confirm on a real fabric, test T5]: either the other pod's pair (whose sessions start anew) or none. |
| Both pairs | Fewer than 1 % of the destinations are up: the threshold's down action **Deny** drops the redirected traffic, all of it Internet traffic. The policy returns to service as soon as one pair is up again (49 %). |
| An Internet router or a border-leaf link | BFD withdraws that leaf's default route within about 150 ms; the pod leaves through its other border leaf (as P1). |

## 3  Addressing, naming and parameters

### 3.1  The firewalls and the routers (reference — configured on the devices, not by this change)

| Item | Pod-1 pair (PERIM-P1-A primary, PERIM-P1-S secondary) | Pod-2 pair (PERIM-P2-A primary, PERIM-P2-S secondary) |
|---|---|---|
| Data address | 10.0.32.11 (Po10.230); standby address [to confirm] | 10.0.32.12 (Po10.230); standby address [to confirm] |
| Virtual MAC | 0000.0c9f.f031 | 0000.0c9f.f032 |
| Gateway | 10.0.32.254 | 10.0.32.254 |
| Failover and state link | untagged, its own network [to confirm], in pod 1's BD | untagged, its own network [to confirm], in pod 2's BD |
| Public NAT | the pod-1 services' public addresses, translated on INET-RTR-1 or by the provider, not on the pair (D10) | the pod-2 services' public addresses, translated on INET-RTR-2 or by the provider, not on the pair (D10) |

| Router | Needs (outside ACI) |
|---|---|
| INET-RTR-1 (pod 1) | 10.0.40.2 (to leaf-a), 10.0.40.6 (to leaf-b); BFD toward 10.0.40.1 and 10.0.40.5 for the static routes; **static routes for the pod-1 services' public prefixes (or /32s) toward the pod-1 border leaves** (D1) |
| INET-RTR-2 (pod 2) | 10.0.40.10 (to leaf-c), 10.0.40.14 (to leaf-d); BFD toward 10.0.40.9 and 10.0.40.13; **static routes for the pod-2 services' public prefixes (or /32s) toward the pod-2 border leaves** (D1) |

The rule base is identical on both pairs; each pair publishes only its own pod's services.

### 3.2  Fabric addresses

| Object | Address |
|---|---|
| MP_PERIM_SVC_BD gateway | 10.0.32.254/24 |
| PBR destinations | 10.0.32.11 (pod 1), 10.0.32.12 (pod 2) |
| MP_INET_L3Out, leaf-a / leaf-b eth1/12 | 10.0.40.1/30, 10.0.40.5/30 |
| MP_INET_L3Out, leaf-c / leaf-d eth1/12 | 10.0.40.9/30, 10.0.40.13/30 |
| Router IDs in MP_Internet_VRF | 10.0.40.101, .102, .201, .202 |

### 3.3  VLANs and ports

| VLAN / port | Use |
|---|---|
| vlan-230 | PERIM_OneArm (data), MP_PERIM_PhyPool |
| vlan-239 | Failover links, both pods, MP_PERIM_PhyPool (separate EPGs and BDs per pod) |
| eth1/24 (all four leaves) | Active units' data vPCs |
| eth1/25 (all four leaves) | Failover links, one unit per leaf |
| eth1/26 (all four leaves) | Standby units' data vPCs |
| eth1/12 (all four leaves) | Routed links to the Internet routers |

### 3.4  Tracking and redirect parameters

| Item | Value |
|---|---|
| IP SLA MP_PERIM_SLA | ICMP, frequency 2 s; detect multiplier 3 (the APIC default, not written) |
| Health groups | MP_PERIM_HG_Pod1 (10.0.32.11), MP_PERIM_HG_Pod2 (10.0.32.12) |
| Redirect policy MP_PERIM_PBR | anycast off, **pod-aware on**, pod ID 1 and 2 on the destinations, hashing source IP / destination IP / protocol (the APIC default, not written), resilient hashing on, threshold on: minimum 1 %, maximum 49 %, down action Deny |

## 4  Design decisions

### 4.1  Deviations from the reference lab guide

All values below are decided by the change owner (15 and 16 December 2026).

| # | The reference design | This design | Reason |
|---|---|---|---|
| D1 | MP_INET_L3Out advertises /32 host routes of the servers from the pod where each lives (or per-pod NAT pools) | **P1's static 0.0.0.0/0 per border leaf with BFD; no eBGP, no host-route advertisement.** The Internet routers carry static routes of their own for each pod's published services | Change-owner decision, 15 December 2026, under the conditions of Section 4.2. Every published service has its own address in its own pod, so there is nothing for host routes to tell the routers. Static routes with BFD are live-verified (P1, pipelines 560/561); BFD on a BGP peer is not settable by the platform yet (NS-29). |
| D2 | No ports given for the pairs | Active units **eth1/24**, failover links **eth1/25**, standby units **eth1/26**, on all four leaves | Change-owner decision, 16 December 2026. eth1/24–25 are P1's, freed by its reset; eth1/26 is free on every leaf; eth1/20, 22, 23 are Model B's. |
| D3 | Failover link not described for P3 | **Through the fabric**, as Model B: one untagged access port per unit (access policy group **MP_PERIM_FOL_IPG**), one Layer 2 bridge domain and EPG per pod (**MP_PERIM_FOL_Pod1/Pod2_BD/EPG**, in MP_Internet_VRF) on **vlan-239** | Change-owner decision, 16 December 2026. vlan-239 was P1's cluster control link, freed by its reset. Each pair's failover hellos stay in its own pod. |
| D4 | Destinations 10.0.30.11 / 10.0.30.12 [to confirm: clash with MP_IT_BD] | **10.0.32.11 / 10.0.32.12** in MP_PERIM_SVC_BD (10.0.32.0/24) | Change-owner decision, 15 December 2026. 10.0.30.0/24 is the base's MP_IT_BD; same host addresses in the service BD's /24. |
| D5 | No MAC addresses given | **00:00:0C:9F:F0:31** (10.0.32.11) and **00:00:0C:9F:F0:32** (10.0.32.12) | Change-owner decision, 16 December 2026: Model B's pattern, distinct from Model B's :11 / :12. In Cisco's HSRPv2 virtual-MAC range; nothing runs HSRP in MP_PERIM_SVC_BD. Placeholders until the real ASAs' virtual MACs are known (`update_pbr_policy` changes them in place). |
| D6 | "IP SLA and health groups" | **P3's own IP SLA MP_PERIM_SLA** (ICMP, 2 s), a health group per pod, **resilient hashing**, **threshold 1 % / 49 %, Deny** | Change-owner decision, 16 December 2026: Model B's tracking, with its own IP SLA so that resetting Model B never touches P3. |
| D7 | No profiles given | P3's own **MP_P3_Pod1_IntProf / MP_P3_Pod1_SwProf** and **MP_P3_Pod2_IntProf / MP_P3_Pod2_SwProf** | The platform removes a whole interface profile, never one selector: a perimeter's own profiles let its reset remove exactly its ports (as P1 and Model B). |
| D8 | Concrete devices not named | **PERIM-P1-A, PERIM-P1-S, PERIM-P2-A, PERIM-P2-S** with interfaces **PERIM-P1-A-Data** etc. | The platform needs a name for each concrete device and interface; Model B's pattern. |
| D9 | Perimeters are alternatives | **P1 is reset before P3 is deployed**; the same object names as P1 (MP_PERIM_FW, MP_PERIM_PBR, MP_PERIM_PBR_SGT, MP_PERIM_Ct, MP_INET_L3Out, MP_Internet_VRF, MP_PERIM_SVC_BD) | Change-owner decision, 15 December 2026. One perimeter at a time on the base; the common building blocks keep the reference's names. |
| D10 | The servers' own /32 host routes are advertised by MP_INET_L3Out, so the Internet reaches the servers' real addresses; per-pod NAT pools are named only as an alternative, without saying how replies to them return | **Decided 17 December 2026 (change owner):** the public NAT is done on the Internet routers or by the provider (option 1 of Section 4.2): P3 as built, no ACI change. Where the NAT must be on the firewall, option 3: a perimeter with an L3Out to the firewall, which replaces P3. Option 2 is not chosen: not a Cisco-documented design | Found 17 December 2026, after deployment. D1 removed the host routes while Section 3.1 kept public NAT on the pairs; nothing then routes a reply to a NAT address back to the pair that translated it. |

### 4.2  Design rules

- **Static routing holds only under three conditions (D1).** They are prerequisites of this design, not of the fabric:
  1. **Each pod's services have their own prefixes**, or a /32 static route per published service on the routers. Two services of the same stretched /24 in different pods cannot be told apart by a static route for that /24.
  2. **Each service is published (NAT) by its own pod's pair.** A pod-2 server published through the pod-1 pair would have its replies redirected to the pod-2 pair (pod-aware), which never saw the session.
  3. **No workload moves between pods.** A moved server keeps its address but sits behind the other pair: its sessions break and its published address points to the wrong pod.

  If any of them cannot be kept, use the reference's design (eBGP and host routes).
- **Replies to NAT addresses on the pairs would have no way back, so the NAT is not done there (D10, decided).** As built, MP_Internet_VRF holds three kinds of route: the static 0.0.0.0/0 toward the routers, the service BD 10.0.32.0/24, and the servers' subnets copied in by "Shared between VRFs" (C1, C2). A reply addressed to a server's own address (10.0.30.x, 10.0.31.x) follows the copied subnet to the server's leaf, which redirects it to its own pod's pair: that works. A reply addressed to a public NAT address matches only 0.0.0.0/0 and is sent back to the router. The contract does not help either: leaf-a's rules in MP_Internet_VRF permit the Internet toward the servers' copied subnets and the firewall toward the Internet, never the Internet toward the firewall (read on the lab APIC 17 December 2026; this simulator has shown inter-VRF rules incompletely before, so the missing rule is a strong sign, the missing route a certainty). The problem and the three options, hop by hop: Configure-MultiPod-FW-NIP-P3-diagrams/P3-D10-NAT-return-path.drawio. The three options, and what D10 decided for each:
  1. **No NAT on the pairs.** The servers' addresses are translated upstream (by INET-RTR-1/2 or the provider), or the published services use routable addresses. The fabric is already right for this; the routers need a static route per published service toward its own pod's border leaves (condition 1 above). No ACI object changes; Section 3.1 changes. **Chosen** (D10) wherever the NAT is done on the routers or by the provider.
  2. **NAT on the pairs, the public pools inside the fabric — not chosen (D10).** Each pair's public pool becomes a subnet of MP_PERIM_SVC_BD, which the ASA answers ARP for, and the Internet must be allowed to reach the firewall's addresses. **Measured 17 December 2026** on the lab APIC, in a throwaway tenant with this NIP's exact shape (applied, read, destroyed; no fault left), hop by hop in Configure-MultiPod-FW-NIP-P3-diagrams/P3-D10-option2-measured.drawio:
     - *The route works.* The APIC accepts each pool as a further subnet of MP_PERIM_SVC_BD, and both leaves of the BD program it in MP_Internet_VRF as a pervasive route; the service graph stays applied. The fabric takes one address of each pool as the BD gateway, which the ASA's NAT must not use.
     - *The permit has two candidates.* (a) **vzAny** of MP_Internet_VRF providing and consuming a permit-IP contract: the APIC programs *any → any: permit* in that VRF and leaves the redirect rules alone, but it opens the whole VRF, the firewalls' own data addresses included. (b) An **ESG with a service EPG selector** (APIC 5.2(4) and later), providing a contract that MP_INET_ExtEPG consumes: it opens only Internet → firewall. The APIC refuses the service EPG as an ordinary EPG selector; the selector points at the device selection policy's connectors, and in this one-arm design **both** connectors must be selected together, since with only one the graph fails to apply (F0758, F1690). When applied, the firewall's class ID changes and the redirect rules are re-keyed to it: Cisco warns of traffic loss at that moment, so it is a maintenance-window step. This simulator renders no zoning rule for any ESG contract (a control ESG behind an ordinary EPG rendered none either), so the rule (b) would produce is not yet seen; the platform cannot yet set a service EPG selector.
     - *Not a Cisco-documented design.* Its parts are documented (several subnets in a BD, vzAny including the service EPG, the ESG service EPG selector), but not a firewall that translates behind PBR with its public pools in the service BD. For a NAT on a PBR node, Cisco's PBR white paper uses an L3Out (option 3). Option 2 therefore needs Cisco's confirmation (TAC or the account team) before it is used in a customer network.
  3. **A different perimeter.** The pools are routed to the firewall over an L3Out that peers with it (P2, P5 or P6), where routing toward the firewall is part of the design. This replaces P3. **Chosen** (D10) wherever the NAT must be on the firewall: a separate perimeter NIP, with P3 reset first.
- **Inbound traffic through the "wrong" pod is not dropped for that reason:** the redirect is applied on the server's leaf, so it still reaches the server's pod's pair, across the IPN (reasoned from how ACI applies an inter-VRF contract; the lab forwards no traffic).
- **No protocol or policy defaults are configured explicitly** (rule R6): the IP SLA policy's detect multiplier (3) and the redirect policy's hashing algorithm are the APIC's defaults and are not written; the policy groups set only their AAEP (and LACP policy for the vPCs); no static-route preference; the failover EPGs' domain immediacy is not set.
- **Pod-aware redirection, a pod ID on every destination, no anycast.** Every destination is tracked: an IP SLA policy on the redirect policy and a health group per destination.
- **The firewalls' data interface lives only in MP_PERIM_SVC_BD**, in the provider VRF, never in a server BD.
- **Only 0.0.0.0/0 is leaked into Presales_VRF**; the Internet's own prefixes stay in MP_Internet_VRF.
- **Each pair's failover link stays in its own pod**: its BD and EPG are deployed only on that pod's two leaves.

### 4.3  Coexistence with the other labs

As in the base's Section 4.3. **Shared with the PBR lab and the east-west models**, created only if missing: LACP_Active and Leaf101-102_vPC. While P3 is deployed the PBR lab's reset stops at those two; reset P3 first.

**Beside Model B.** Model B (eth1/20, 22, 23; vlan-220, 228; MP_FW_*) uses none of P3's ports, VLANs or names. Its traffic is east-west (MP_IT-Web_Ct, provider MP_WEB_EPG); P3's is north-south (MP_PERIM_Ct, provider MP_INET_ExtEPG), so no packet is inspected by both. Model B redirects without pod awareness, P3 with it: each is right for its own traffic (Section 2.2).

**Default route in Presales_VRF.** As P1: the leaked 0.0.0.0/0 is installed wherever Presales_VRF is deployed, but only EPGs bound to MP_PERIM_Ct may use it; the transit lab's L3Outs export only listed prefixes, so 0.0.0.0/0 is not advertised to the Nexus or the Catalyst.

**The base's check while P3 is deployed.** The base NIP's Steps 13 and 14 expect the subnets private: they read Different (shared) until P3's reset runs. Expected.

**Clash check:** eth1/12, eth1/24, eth1/25 and eth1/26 are used by no other lab on any leaf (eth1/12, 24, 25 are freed by P1's reset); vlan-230–239 by no other pool; 10.0.32.0/24 and 10.0.40.0/28 by no other object. The two failover EPGs both use vlan-239, on different leaves.

### 4.4  Changes to existing objects

| # | Object | Attribute | From | To | Source |
|---|---|---|---|---|---|
| C1 | Bridge domain MP_IT_BD (the base's), subnet 10.0.30.254/24 | Scope | private | **shared** | as P1 |
| C2 | Bridge domain MP_WEB_BD (the base's), subnet 10.0.31.254/24 | Scope | private | **shared** | as P1 |
| C3 | EPG MP_IT_EPG (the base's) | Consumed contracts | MP_IT-Web_Ct | + **MP_PERIM_Ct** | as P1 |
| C4 | EPG MP_WEB_EPG (the base's) | Consumed contracts | none | + **MP_PERIM_Ct** | as P1 |

### 4.5  Revision history

| Version | Date | Change | Deployed by |
|---|---|---|---|
| 1.0 | 16 December 2026 | First edition. D1 decided 15 December 2026, D2–D6 on 16 December 2026. | Pipeline 751 (child of 742): stopped at the APIC (MP_PERIM_PBR's description held an apostrophe, which the APIC refuses, as in P1 1.0); 46 of Terraform's 51 objects created, the redirect policy and the 4 objects that depend on it not, Ansible's part not run |
| 1.1 | 16 December 2026 | Change set: MP_PERIM_PBR's description without the apostrophe (Steps 35 and 36). No change to the design. | Deployed 16 December 2026 by pipeline 754 (child of 753, with 751's objects): Terraform add 5, Ansible 57 writes (C1–C4 included), drift none; verified, every row as the NIP says; 14 new faults, all on pod 2's nodes 201/202 (F1298 x6, F0699 x8) |
| 1.2 | 16 December 2026 | Documentation only: deployment status (header), the deployment's results and the faults seen in the lab (Section 8.2), what to do when an apply stops at the APIC and the description characters it refuses (Step 48). No change to the design or the change set. | Nothing to deploy |
| 1.3 | 17 December 2026 | Documentation only: open decision D10 (the return path for traffic the pairs translate), with its three options in Section 4.2; Section 3.1's NAT row and T1 depend on it. No change to the change set's objects. | Nothing to deploy |
| 1.4 | 17 December 2026 | Documentation only: option 2 of D10 measured on a throwaway tenant (the route works; two ways to permit Internet → firewall, with what each costs), diagram P3-D10-option2-measured.drawio. D10 stays open. | Nothing to deploy |
| 1.5 | 17 December 2026 | Documentation only: option 2 of D10 is marked as not a Cisco-documented design, needing Cisco's confirmation before use in a customer network. D10 stays open. | Nothing to deploy |
| 1.6 | 17 December 2026 | Documentation only: D10 decided by the change owner. The public NAT is done on the Internet routers or by the provider (option 1, P3 as built); where it must be on the firewall, an L3Out perimeter (option 3) replaces P3; option 2 is not chosen. Section 3.1's NAT row and T1 follow. | Nothing to deploy |

## 5  Implementation rules

| Rule | Requirement |
|---|---|
| R1 — Through the platform only | Enter every object as intent in the source of truth through the platform. |
| R2 — Verify before configuring | Check every step against the source of truth; report Present / Missing / Different; make no change. |
| R3 — Configure only what is missing | After approval, create only what is Missing, in order, and read each back. |
| R4 — Change only C1–C4 | Never modify an existing object except C1–C4, each only if the change owner approved it. |
| R5 — Stay in scope | Do not touch the system tenants or the objects of Section 4.3. |
| R6 — Defaults stay unset | A setting this document does not give is not written. |
| R7 — Deployment belongs to the engineer | Do not start, retry, approve or cancel a pipeline. |
| R8 — No assumptions | If a value is missing, ask. |
| R9 — Base first, one perimeter | Implement only when the base is Present and no other perimeter (P1, P2, P4–P6) is deployed. An east-west model may be deployed. |

## 6  Implementation procedure

| Phase | Objects | Depends on |
|---|---|---|
| 6.1 Shared | LACP_Active, Leaf101-102_vPC | — |
| 6.2 Access policies | MP_PERIM_PhyPool → MP_PERIM_PhyDom → MP_PERIM_AAEP; MP_INET_L3Dom → MP_INET_AAEP | — |
| 6.3 Ports | four data vPC policy groups, MP_PERIM_FOL_IPG, MP_INET_IPG → P3's interface and switch profiles | 6.1, 6.2 |
| 6.4 Internet edge | MP_Internet_VRF → MP_PERIM_SVC_BD; MP_PERIM_Ct → MP_INET_L3Out | base, 6.2 |
| 6.5 Failover links | per pod: BD → EPG → domain → two untagged ports | 6.3, 6.4 |
| 6.6 L4-L7 service | MP_PERIM_SLA → MP_PERIM_HG_Pod1, MP_PERIM_HG_Pod2 → MP_PERIM_PBR → MP_PERIM_FW → four concrete devices → MP_PERIM_PBR_SGT → Redirect_PERIM; then C1–C4 | 6.3, 6.4 |

### 6.1  Shared with the PBR lab and the east-west models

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
| Allocation / range | static / 230–239 (role external) |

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
| VLAN pool | none (routed interfaces only) |

#### Step 7 — AAEP MP_INET_AAEP

| Setting | Value |
|---|---|
| Domains | MP_INET_L3Dom (L3) |

### 6.3  The ports

#### Step 8 — vPC policy group MP_PERIM_P1A_vPC

| Setting | Value |
|---|---|
| AAEP / port channel policy | MP_PERIM_AAEP / LACP_Active |
| Used by | PERIM-P1-A data, leaf-a and leaf-b eth1/24 |

#### Step 9 — vPC policy group MP_PERIM_P1S_vPC

| Setting | Value |
|---|---|
| AAEP / port channel policy | MP_PERIM_AAEP / LACP_Active |
| Used by | PERIM-P1-S data, leaf-a and leaf-b eth1/26 |

#### Step 10 — vPC policy group MP_PERIM_P2A_vPC

| Setting | Value |
|---|---|
| AAEP / port channel policy | MP_PERIM_AAEP / LACP_Active |
| Used by | PERIM-P2-A data, leaf-c and leaf-d eth1/24 |

#### Step 11 — vPC policy group MP_PERIM_P2S_vPC

| Setting | Value |
|---|---|
| AAEP / port channel policy | MP_PERIM_AAEP / LACP_Active |
| Used by | PERIM-P2-S data, leaf-c and leaf-d eth1/26 |

#### Step 12 — Access policy group MP_PERIM_FOL_IPG

| Setting | Value |
|---|---|
| AAEP | MP_PERIM_AAEP |
| Used by | the four failover ports, eth1/25 |

#### Step 13 — Access policy group MP_INET_IPG

| Setting | Value |
|---|---|
| AAEP | MP_INET_AAEP |
| Used by | the four Internet links, eth1/12 |

#### Step 14 — Interface profile MP_P3_Pod1_IntProf

| Selector | Ports | Policy group |
|---|---|---|
| MP_PERIM_Active | 1/24 | MP_PERIM_P1A_vPC |
| MP_PERIM_FOL | 1/25 | MP_PERIM_FOL_IPG |
| MP_PERIM_Standby | 1/26 | MP_PERIM_P1S_vPC |
| MP_INET | 1/12 | MP_INET_IPG |

#### Step 15 — Switch profile MP_P3_Pod1_SwProf

| Setting | Value |
|---|---|
| Nodes / interface profile | 101–102 / MP_P3_Pod1_IntProf |

#### Step 16 — Interface profile MP_P3_Pod2_IntProf

| Selector | Ports | Policy group |
|---|---|---|
| MP_PERIM_Active | 1/24 | MP_PERIM_P2A_vPC |
| MP_PERIM_FOL | 1/25 | MP_PERIM_FOL_IPG |
| MP_PERIM_Standby | 1/26 | MP_PERIM_P2S_vPC |
| MP_INET | 1/12 | MP_INET_IPG |

#### Step 17 — Switch profile MP_P3_Pod2_SwProf

| Setting | Value |
|---|---|
| Nodes / interface profile | 201–202 / MP_P3_Pod2_IntProf |

### 6.4  The Internet edge

#### Step 18 — VRF MP_Internet_VRF

| Setting | Value |
|---|---|
| Description | Multi-pod Internet edge |

#### Step 19 — Bridge domain MP_PERIM_SVC_BD

| Setting | Value |
|---|---|
| VRF / subnet | MP_Internet_VRF / 10.0.32.254/24, private |
| ARP flooding / IP data-plane learning | on / off |

#### Step 20 — Contract MP_PERIM_Ct

| Setting | Value |
|---|---|
| Scope | tenant |
| Subject / filter | Redirect_PERIM / MP_Any_Flt (all IP) |

#### Step 21 — L3Out MP_INET_L3Out

| Setting | Value |
|---|---|
| VRF / domain | MP_Internet_VRF / MP_INET_L3Dom |
| Border leaves | 101, 102 (pod 1), 201, 202 (pod 2); router IDs 10.0.40.101, .102, .201, .202, not as loopback |
| Interfaces (MP_INET_IP) | routed eth1/12: 10.0.40.1/30, 10.0.40.5/30, 10.0.40.9/30, 10.0.40.13/30 |
| Static routes (MP_INET_NP) | 0.0.0.0/0 per leaf via 10.0.40.2, .6, .10, .14, **BFD on** (D1) |
| Routing protocol / host routes | none / none (D1) |
| External EPG MP_INET_ExtEPG | 0.0.0.0/1 and 128.0.0.0/1 import- and shared-security; 0.0.0.0/0 shared route control; provides MP_PERIM_Ct |

### 6.5  The failover links

#### Step 22 — Bridge domain MP_PERIM_FOL_Pod1_BD

| Setting | Value |
|---|---|
| VRF | MP_Internet_VRF |
| Subnet | none |
| Unicast routing | off (Layer 2 only) |
| L2 unknown unicast / ARP flooding | flood / on |

#### Step 23 — EPG MP_PERIM_FOL_Pod1_EPG

| Setting | Value |
|---|---|
| Application profile / bridge domain | MultiPod_AP / MP_PERIM_FOL_Pod1_BD |

#### Step 24 — MP_PERIM_FOL_Pod1_EPG on the physical domain MP_PERIM_PhyDom

#### Step 25 — MP_PERIM_FOL_Pod1_EPG on leaf-a eth1/25 (PERIM-P1-A)

| Setting | Value |
|---|---|
| Path | pod 1, node 101, eth1/25 |
| Encapsulation / mode | vlan-239 / untagged (D3) |

#### Step 26 — MP_PERIM_FOL_Pod1_EPG on leaf-b eth1/25 (PERIM-P1-S)

| Setting | Value |
|---|---|
| Path | pod 1, node 102, eth1/25 |
| Encapsulation / mode | vlan-239 / untagged (D3) |

#### Step 27 — Bridge domain MP_PERIM_FOL_Pod2_BD

| Setting | Value |
|---|---|
| VRF | MP_Internet_VRF |
| Subnet | none |
| Unicast routing | off (Layer 2 only) |
| L2 unknown unicast / ARP flooding | flood / on |

#### Step 28 — EPG MP_PERIM_FOL_Pod2_EPG

| Setting | Value |
|---|---|
| Application profile / bridge domain | MultiPod_AP / MP_PERIM_FOL_Pod2_BD |

#### Step 29 — MP_PERIM_FOL_Pod2_EPG on the physical domain MP_PERIM_PhyDom

#### Step 30 — MP_PERIM_FOL_Pod2_EPG on leaf-c eth1/25 (PERIM-P2-A)

| Setting | Value |
|---|---|
| Path | pod 2, node 201, eth1/25 |
| Encapsulation / mode | vlan-239 / untagged (D3) |

#### Step 31 — MP_PERIM_FOL_Pod2_EPG on leaf-d eth1/25 (PERIM-P2-S)

| Setting | Value |
|---|---|
| Path | pod 2, node 202, eth1/25 |
| Encapsulation / mode | vlan-239 / untagged (D3) |

### 6.6  The L4-L7 service

#### Step 32 — IP SLA policy MP_PERIM_SLA

| Setting | Value |
|---|---|
| Type | ICMP |
| Frequency | 2 s |
| Detect multiplier | 3 (APIC default, not written) |

#### Step 33 — Redirect health group MP_PERIM_HG_Pod1

#### Step 34 — Redirect health group MP_PERIM_HG_Pod2

#### Step 35 — Redirect policy MP_PERIM_PBR

| Setting | Value |
|---|---|
| Destination type | L3 |
| Anycast endpoint / pod-aware redirection | off / **on** |
| Hashing | source IP, destination IP, protocol (APIC default, not written) |
| Resilient hashing | on |
| IP SLA policy | MP_PERIM_SLA |
| Threshold | on: minimum 1 %, maximum 49 %, down action Deny (D6) |
| Destination 1 | 10.0.32.11 / 00:00:0C:9F:F0:31, **pod 1**, health group MP_PERIM_HG_Pod1 |
| Destination 2 | 10.0.32.12 / 00:00:0C:9F:F0:32, **pod 2**, health group MP_PERIM_HG_Pod2 |

#### Step 36 — L4-L7 device MP_PERIM_FW

| Setting | Value |
|---|---|
| Type / service / function / context | Physical / Firewall / GoTo / single |
| Domain | MP_PERIM_PhyDom |
| Cluster interface | PERIM_OneArm, vlan-230 |

#### Step 37 — Concrete device PERIM-P1-A

| Setting | Value |
|---|---|
| Interface | PERIM-P1-A-Data → PERIM_OneArm, pod 1, vPC 101–102, MP_PERIM_P1A_vPC |

#### Step 38 — Concrete device PERIM-P1-S

| Setting | Value |
|---|---|
| Interface | PERIM-P1-S-Data → PERIM_OneArm, pod 1, vPC 101–102, MP_PERIM_P1S_vPC |

#### Step 39 — Concrete device PERIM-P2-A

| Setting | Value |
|---|---|
| Interface | PERIM-P2-A-Data → PERIM_OneArm, pod 2, vPC 201–202, MP_PERIM_P2A_vPC |

#### Step 40 — Concrete device PERIM-P2-S

| Setting | Value |
|---|---|
| Interface | PERIM-P2-S-Data → PERIM_OneArm, pod 2, vPC 201–202, MP_PERIM_P2S_vPC |

#### Step 41 — Service graph MP_PERIM_PBR_SGT

| Setting | Value |
|---|---|
| Node | N1 on MP_PERIM_FW, firewall routed |
| Consumer and provider connector | PERIM_OneArm, MP_PERIM_SVC_BD, MP_PERIM_PBR |
| Contract | MP_PERIM_Ct |

#### Step 42 — Service graph on the subject Redirect_PERIM

| Setting | Value |
|---|---|
| Subject / filter | Redirect_PERIM / MP_Any_Flt |
| Service graph | MP_PERIM_PBR_SGT |

#### Step 43 — MP_IT_BD's subnet shared between VRFs (C1)

#### Step 44 — MP_WEB_BD's subnet shared between VRFs (C2)

#### Step 45 — MP_IT_EPG consumes MP_PERIM_Ct (C3)

#### Step 46 — MP_WEB_EPG consumes MP_PERIM_Ct (C4)

## 7  Deployment (engineer)

Carried out by the engineer (rule R7). Tenant writes start pipelines by themselves; only the **newest** carries the complete change.

#### Step 47 — Pre-change checks

- The base is Present (check the multi-pod base NIP), P1 has been reset (its NIP check reports its Steps 3–31 Missing) and no other perimeter is deployed.
- The three conditions of Section 4.2 hold, and INET-RTR-1/2 carry the static routes and BFD of Section 3.1 (on a real fabric).
- The lab containers are running; `bootstrap_nautobot.py --verify` prints OK.

#### Step 48 — Review and approve the newest pipeline

**Expected plan:** creations only, plus C1–C4: the two subnets' scope (Ansible) and two new contract bindings. Nothing removed or replaced.

**First** cancel the terraform_apply job of every older pipeline, **then** approve the newest one's. In the other order GitLab treats the older jobs as outdated deployments and refuses to cancel them (knowledge/runbooks/Nautobot-Pipeline-Webhook.md).

**If the apply stops at the APIC** (as pipeline 751 did), what it created stays and Ansible's part does not run. Correct the intent through the platform; the correction starts a new pipeline whose plan shows only what is still missing (751 → 754: Terraform 5 creations, Ansible's part unchanged). Approve that one, after the same check.

**Descriptions:** the APIC refuses `"` `'` `<` `=` `>` `[` `]` `^` `` ` `` and tab in a description, and more than 128 characters. Since 16 December 2026 the platform refuses them when the intent is written; before that, an apostrophe in Step 35 stopped pipeline 751 (and P1's pipeline 532).

## 8  Verification

### 8.1  Configuration on the APIC

| APIC location | Expected |
|---|---|
| Fabric > Access Policies > Pools > VLAN | MP_PERIM_PhyPool, static, 230–239 |
| Fabric > Access Policies > Physical and External Domains | MP_PERIM_PhyDom (MP_PERIM_PhyPool), L3 domain MP_INET_L3Dom |
| Fabric > Access Policies > Policies > Global > Attachable Access Entity Profiles | MP_PERIM_AAEP (MP_PERIM_PhyDom), MP_INET_AAEP (MP_INET_L3Dom) |
| Fabric > Access Policies > Interfaces > Leaf Interfaces > Policy Groups | VPC: MP_PERIM_P1A/P1S/P2A/P2S_vPC (MP_PERIM_AAEP, LACP_Active); Leaf Access Port: MP_PERIM_FOL_IPG (MP_PERIM_AAEP), MP_INET_IPG (MP_INET_AAEP) |
| Fabric > Access Policies > Interfaces > Leaf Interfaces > Profiles | MP_P3_Pod1_IntProf and MP_P3_Pod2_IntProf: MP_PERIM_Active 1/24, MP_PERIM_FOL 1/25, MP_PERIM_Standby 1/26, MP_INET 1/12 |
| Fabric > Access Policies > Switches > Leaf Switches > Profiles | MP_P3_Pod1_SwProf (101–102), MP_P3_Pod2_SwProf (201–202) |
| Tenants > sales > Networking > VRFs | MP_Internet_VRF |
| Tenants > sales > Networking > Bridge Domains > MP_PERIM_SVC_BD | MP_Internet_VRF, 10.0.32.254/24, ARP flooding, no IP data-plane learning |
| Tenants > sales > Networking > Bridge Domains > MP_PERIM_FOL_Pod1_BD, MP_PERIM_FOL_Pod2_BD | Unicast routing off, L2 unknown unicast flood, ARP flooding |
| Tenants > sales > Networking > Bridge Domains > MP_IT_BD, MP_WEB_BD | Subnets 10.0.30.254/24 and 10.0.31.254/24 shared between VRFs (C1, C2) |
| Tenants > sales > Networking > L3Outs > MP_INET_L3Out | MP_Internet_VRF, MP_INET_L3Dom; nodes 101, 102, 201, 202 with a static 0.0.0.0/0, Route Control BFD checked; routed eth1/12 |
| Tenants > sales > Networking > L3Outs > MP_INET_L3Out > External EPGs > MP_INET_ExtEPG | 0.0.0.0/1 and 128.0.0.0/1 external subnets + shared security import; 0.0.0.0/0 shared route control; provides MP_PERIM_Ct |
| Tenants > sales > Contracts > Standard > MP_PERIM_Ct | Scope tenant; Redirect_PERIM (MP_Any_Flt) with MP_PERIM_PBR_SGT |
| Tenants > sales > Application Profiles > MultiPod_AP | MP_IT_EPG and MP_WEB_EPG consume MP_PERIM_Ct (C3, C4); MP_PERIM_FOL_Pod1_EPG on leaf-a and leaf-b eth1/25, MP_PERIM_FOL_Pod2_EPG on leaf-c and leaf-d eth1/25, vlan-239 untagged, MP_PERIM_PhyDom |
| Tenants > sales > Policies > Protocol > IP SLA > IP SLA Monitoring Policies > MP_PERIM_SLA | ICMP, frequency 2 s, detect multiplier 3 |
| Tenants > sales > Policies > Protocol > L4-L7 Redirect Health Groups | MP_PERIM_HG_Pod1 and MP_PERIM_HG_Pod2 |
| Tenants > sales > Policies > Protocol > L4-L7 Policy-Based Redirect > MP_PERIM_PBR | Anycast off, **Pod Aware Redirection on**, hashing sip-dip-prototype, resilient hashing on, IP SLA MP_PERIM_SLA, threshold on (1 % / 49 %, Deny); destinations 10.0.32.11 (pod 1, MP_PERIM_HG_Pod1) and 10.0.32.12 (pod 2, MP_PERIM_HG_Pod2) |
| Tenants > sales > Services > L4-L7 > Devices > MP_PERIM_FW | Physical, MP_PERIM_PhyDom, GoTo, single; PERIM_OneArm vlan-230; PERIM-P1-A, PERIM-P1-S (pod 1), PERIM-P2-A, PERIM-P2-S (pod 2) |
| Tenants > sales > Services > L4-L7 > Service Graph Templates > MP_PERIM_PBR_SGT | Node N1 on MP_PERIM_FW, routed, redirect |

### 8.2  Platform checks

Expected fault families, all from the pod that does not exist in this lab: **"Node Cannot Deploy EPG, Node belongs to different POD"** (F1298) and **"Node Not Leaf For Infra Policies"** (F0699 / F1299) on nodes 201 and 202, as for P1 and Model B.

**Deployed (16 December 2026, pipelines 751 and 754).** `nip_demo.py verify --pipeline 754`: all 26 rows as Section 8.1 says, including `programLocalPodOnly` yes. The pipeline's fault check (`verify_apic_faults`) was red on 14 new faults, all on nodes 201 and 202: F1298 ×6 (the pod-2 failover EPG, the external EPG MP_INET_ExtEPG and the firewall's service EPG) and F0699 ×8 (the four pod-2 policy groups on each leaf); F1299 ×2 (MP_P3_Pod2_SwProf) had been raised during 751 and so counted as existing. On the leaves 101 and 102, outside what the fault check reads:

| Fault | Where | Meaning in this lab | On a real fabric |
|---|---|---|---|
| F2995 (major) ×4 | leaf-a and leaf-b, health groups MP_PERIM_HG_Pod1 (10.0.32.11) and MP_PERIM_HG_Pod2 (10.0.32.12) | Destination tracked as down: nothing answers the IP SLA probes. Model B's destinations show the same. | A real alarm: the pair does not answer ICMP from the fabric. |
| F110344 (warning) | leaf-a and leaf-b | A traffic-statistics threshold (TCA) the simulator raises on many objects. | Not configuration. |

Each pod-1 leaf tracks both destinations, its own pod's and the other's; which one it would use after a whole pair fails is still T5's question (Section 2.3).

**Measured with the same design on a throwaway tenant (16 December 2026, fixture `l4l7-pbr-p3-multipod.yaml`):** the APIC accepted the pod-aware redirect policy in this inter-VRF shape (`programLocalPodOnly` yes, pod IDs 1 and 2 on the destinations), with the IP SLA and both health-group relations formed; the device with its four concrete devices had no configuration issue and the graph instance was applied. Device and graph faults raised during creation cleared within a minute. The leaves 101 and 102 programmed both destinations with their pod IDs and report them operationally down (nothing answers in the lab) without a fault. The only lasting new faults were the pod-2 families above; in a Terraform-only run the server EPGs also raised F0467 ("no domain"), which the pipeline's Ansible domain binding prevents. After removal the APIC was back to its fault count before (1179).

### 8.3  Functional tests (with real pods, firewalls and routers)

| # | Command | Expected |
|---|---|---|
| T1 | From an IT client and a web server in pod 1: curl an Internet address | Success, through the pod-1 pair (its connection table shows the session; no NAT on the pair, D10: it shows the server's own address); nothing on the pod-2 pair |
| T2 | The same from servers in pod 2 | Through the pod-2 pair only |
| T3 | From the Internet: open a pod-1 published service through INET-RTR-2 (the "wrong" pod) | Still inspected by the pod-1 pair (redirect on the server's leaf), via the IPN |
| T4 | Fail PERIM-P1-A | PERIM-P1-S takes over 10.0.32.11 and its MAC; open sessions continue |
| T5 | Fail the whole pod-1 pair | 10.0.32.11 marked down (about 6 s); record where pod 1's Internet traffic goes (Section 2.3) |
| T6 | Fail both pairs | All redirected Internet traffic dropped (Deny) |
| T7 | On INET-RTR-1, stop forwarding toward leaf-a with the link up | Within about 150 ms leaf-a withdraws its 0.0.0.0/0; pod 1 leaves through leaf-b |
| T8 | Leaf: `show service redir info` | Two destinations with pod IDs 1 and 2 and their health groups, resilient hashing on |

### 8.4  Limits of the lab simulator

Single pod: the APIC stores pod 2's border leaves, paths and concrete devices and deploys none of them. No traffic flows, no router answers, nothing answers the IP SLA probes, and the simulator does not render inter-VRF L3Out zoning rules completely (measured 12 December 2026 for P1), so which pair a leaf would pick is not observable here; the APIC's acceptance is. T1–T8 need real pods, firewalls and routers.

## 9  Rollback

- **APIC:** restore the pre-apply backup (knowledge/runbooks/ACI-Restore-From-Pre-Apply-Backup.md).
- **Source of truth:** the demo reset Configure-MultiPod-FW-NIP-P3.demo-reset.yaml turns the base's subnets back to private, unbinds MP_PERIM_Ct from the base's EPGs and removes everything P3 added, back to the base. An east-west model stays as it is.

## Appendix A — Object checklist in dependency order

| Object | Type | Key values | Step |
|---|---|---|---|
| LACP_Active, Leaf101-102_vPC | Shared | active; ID 100 | 1–2 |
| MP_PERIM_PhyPool, MP_PERIM_PhyDom, MP_PERIM_AAEP | Access policies | static 230–239 | 3–5 |
| MP_INET_L3Dom, MP_INET_AAEP | Access policies | no pool | 6–7 |
| MP_PERIM_P1A_vPC, MP_PERIM_P1S_vPC, MP_PERIM_P2A_vPC, MP_PERIM_P2S_vPC | vPC policy groups | MP_PERIM_AAEP, LACP_Active | 8–11 |
| MP_PERIM_FOL_IPG, MP_INET_IPG | Access policy groups | MP_PERIM_AAEP; MP_INET_AAEP | 12–13 |
| MP_P3_Pod1_IntProf / SwProf | Profiles | 1/24, 1/25, 1/26, 1/12; nodes 101–102 | 14–15 |
| MP_P3_Pod2_IntProf / SwProf | Profiles | 1/24, 1/25, 1/26, 1/12; nodes 201–202 | 16–17 |
| MP_Internet_VRF | VRF | — | 18 |
| MP_PERIM_SVC_BD | Bridge domain | 10.0.32.254/24, no IP learning | 19 |
| MP_PERIM_Ct | Contract | tenant; Redirect_PERIM (MP_Any_Flt) | 20 |
| MP_INET_L3Out | L3Out | four border leaves, static 0/0 with BFD, no host routes, MP_INET_ExtEPG | 21 |
| MP_PERIM_FOL_Pod1_BD, MP_PERIM_FOL_Pod1_EPG | BD, EPG | Layer 2 only; leaf-a, leaf-b eth1/25, vlan-239 untagged | 22–26 |
| MP_PERIM_FOL_Pod2_BD, MP_PERIM_FOL_Pod2_EPG | BD, EPG | Layer 2 only; leaf-c, leaf-d eth1/25, vlan-239 untagged | 27–31 |
| MP_PERIM_SLA | IP SLA policy | ICMP, 2 s | 32 |
| MP_PERIM_HG_Pod1, MP_PERIM_HG_Pod2 | Health groups | — | 33–34 |
| MP_PERIM_PBR | Redirect policy | pod-aware; 10.0.32.11 (pod 1), 10.0.32.12 (pod 2); tracked; resilient; threshold 1/49 Deny | 35 |
| MP_PERIM_FW | L4-L7 device | physical, PERIM_OneArm vlan-230 | 36 |
| PERIM-P1-A, PERIM-P1-S, PERIM-P2-A, PERIM-P2-S | Concrete devices | pod 1, pod 1, pod 2, pod 2 | 37–40 |
| MP_PERIM_PBR_SGT | Service graph | N1 routed; PERIM_OneArm / MP_PERIM_SVC_BD / MP_PERIM_PBR | 41–42 |
| MP_IT_BD, MP_WEB_BD, MP_IT_EPG, MP_WEB_EPG | The base's | subnets shared; consume MP_PERIM_Ct (C1–C4) | 43–46 |

## Appendix B — Using this document with the platform's AI agent

The agent implements the change set Configure-MultiPod-FW-NIP-P3.changeset.yaml, never the prose. In VS Code, persona Network Platform Operator:

| You type | The agent |
|---|---|
| Check the multi-pod P3 NIP | Reports what is Present, Missing or Different, and asks C1–C4 as yes/no questions. Writes nothing. |
| Yes, implement it | Creates what is missing and C1–C4 where approved, in order, reads each back, and names the pipeline to review. |
| Is the APIC as the NIP says? | After the approved apply, checks Section 8.1 against the APIC's read-back. |
