# Configure Policy-Based Redirect to an L4-L7 Service Node — FW_Physical — Network Implementation Plan (NIP)

*Cisco ACI · tenant sales · DB_EPG ↔ Backup_EPG through the physical firewall FW on two vPCs, service graph FW_SGT with PBR*

|  |  |
|---|---|
| Document | Network Implementation Plan (NIP) |
| Change | Policy-based redirect (PBR) of the web traffic between the DB and Backup tiers through an L4-L7 firewall, from the source of truth |
| Variant | **FW_Physical**: the firewall as a physical device on two vPCs across leaf-a and leaf-b (eth1/6 and eth1/7 on both). The variant with the guide's virtual ASAv is Configure-PBR-NIP-FW_Virtual (it needs vCenter). |
| Version / date | 1.7 · 8 December 2026 (revision history: Section 4.5) |
| Prepared by | Network Platform Engineering |
| Reference | Configure Policy-Based Redirect to Layer 4–Layer 7 Service Node — LAB (guide Steps 1–61). Where this document differs from the guide, this document prevails (Section 4). |
| Implemented through | The Network Platform Engineering Platform: intent in Nautobot, deployment by the GitLab pipeline. No configuration is entered on the APIC by hand. |
| Not in this document | vSphere, the VDS and the virtual machines; the firewall's own configuration; credentials of any kind; the guide's intermediate "all traffic" contract subject |

> **The firewall is a physical device (decision D5).** The guide runs the firewall as a virtual ASAv, which this lab cannot support without vCenter. This plan attaches a physical ASA through two vPCs, one per leg, each across leaf-a and leaf-b (DB leg on eth1/6, Backup leg on eth1/7), with its concrete device and access policies. Measured on the lab APIC with the same design: the configuration is complete and valid, and the APIC deploys the service graph to the leaf. Traffic needs the real ASA cabled to those four ports (Section 8.3).

## 1  Introduction

### 1.1  Purpose

This document specifies the design and the implementation procedure for **policy-based redirect (PBR) to an L4-L7 firewall**. Traffic between the DB tier (DB_EPG) and the Backup tier (Backup_EPG) is normally routed by the fabric, which is the default gateway of both. With PBR, the fabric bends the **web traffic (HTTP and HTTPS)** between the two tiers through the firewall FW (a physical Cisco ASA) in both directions, while **SSH and ICMP** are permitted directly by the fabric without the firewall. Everything else between the two tiers is dropped.

The change is implemented through the platform. Every object below is entered as intent in the source of truth (Nautobot); the GitLab pipeline renders that intent, plans it, and applies it to the APIC after an engineer approves the plan.

### 1.2  Scope

**In scope** — everything the redirect needs on the ACI side, in dependency order:

- Fabric inventory: the two leaves, their port eth1/3 (the ESXi host uplinks) and eth1/6 and eth1/7 on both leaves (the firewall's two vPCs).
- Access policies: the dynamic VLAN pool and the VMM domain vCenter_VMM, attached to the AAEP HOST_AAEP; the vPC to the ESXi host (the LACP policy, the shared CDP and LLDP policies Enable_CDP and Enable_LLDP, vPC protection group, vPC policy group Server_IPG, interface profile and switch profile for leaves 101–102); the firewall's two vPCs (static VLAN pool FW_PhyPool with the firewall's two fixed VLANs, physical domain FW_PhyDom, AAEP FW_AAEP, vPC policy groups FW_DB_vPC and FW_Backup_vPC, selectors FW_DB and FW_Backup on both leaves).
- Tenant networking: the bridge domains DB_BD and Backup_BD, the EPGs DB_EPG and Backup_EPG with their VMM domain association.
- The L4-L7 service: the logical device FW as a physical device with its concrete device FW_concrete, the redirect policies DB_PBR and Backup_PBR, the service graph template FW_SGT.
- The contract FW_Ct with two subjects: FW_Ct-subj (web traffic, through FW_SGT) and SSH_Subj (SSH and ICMP, direct), and the filters Web_Fltr and Basic_Fltr.
- One clean-up of an existing object: the subnet 10.0.19.254/24 is removed from Backup_BD (C1). The existing virtual FW becomes physical (C3).

**Out of scope:**

- vSphere: the VDS, PowerCLI, port groups and virtual-machine adapters (guide Steps 1–3, 18–19, 44–45). The VMM domain has no vCenter controller in this lab (decision D6).
- The firewall's own configuration (guide Steps 20 and 26 only read it). ACI does not manage it: the device is unmanaged. The values it must have are listed in Section 3.3 for reference.
- The guide's intermediate contract subject with no filter (Steps 34–35) and its removal (Step 54): this plan configures the guide's final state directly (decision D8).
- The deletions of Steps 6–7 and 9–11: the objects they delete do not exist in this design (decision D3).
- APP_EPG, Web_EPG and the tests that use them (Steps 12–13, 53, 59).
- The objects of the transit routing and VRF route-leaking labs, listed in Section 4.3, except where this document says they are shared.
- The ACI system tenants common, infra and mgmt.

### 1.3  Starting point

**Nothing in this document is assumed to exist on the APIC.** Every object is listed, including those the guide treats as left over from earlier labs (the VMM domain, DB_BD, DB_EPG, the vPC policy group, the filters Web_Fltr and Basic_Fltr).

The source of truth may already hold some or all of these objects from an earlier build. Section 5 defines how the implementer handles that: verify first, add only what is missing, change only what this document names as changes (Section 4.4).

## 2  Design overview

### 2.1  Topology

One ESXi host is attached to **both leaves on eth1/3 through a vPC** (Server_IPG, LACP active). Its distributed switch is the VMM domain **vCenter_VMM**: on a fabric with vCenter, the APIC creates a port group per EPG and assigns each a VLAN from the dynamic pool 100–199. The database server DB_VM (10.0.2.1/24) is in **DB_EPG**, the backup server BACKUP_VM (10.0.9.1/24) in **Backup_EPG**. The firewall has one leg in each tier: GigabitEthernet0/0 (10.0.2.253) towards DB and GigabitEthernet0/1 (10.0.9.253) towards Backup. Both tiers keep the fabric as their default gateway (10.0.2.254 and 10.0.9.254). In this variant the firewall is a **physical ASA on two vPCs** (decision D5): its DB leg (port-channel Po1) on eth1/6 of both leaves, its Backup leg (Po2) on eth1/7 of both leaves. Either leaf, or any one link, can fail without cutting a leg.

![Figure 1 — Topology: leaves, the vPC to the ESXi host, the two tiers and the firewall](Configure-PBR-NIP-FW_Physical-diagrams/NIP-01-topology.png)

*Figure 1 — Topology: leaves, the vPC to the ESXi host, the two tiers and the firewall.*

### 2.2  How the redirect works

DB_EPG **consumes** the contract FW_Ct and Backup_EPG **provides** it. The subject FW_Ct-subj matches HTTP and HTTPS (filter Web_Fltr) and carries the service graph **FW_SGT**: one function node, N1, on the firewall FW, routed (GoTo), with redirect enabled on both connectors.

- **DB → Backup.** A web packet from DB_VM to BACKUP_VM matches FW_Ct-subj. The leaf does not route it to Backup_BD; the redirect policy **DB_PBR** sends it to 10.0.2.253 (MAC 00:50:56:00:00:AA), the firewall's DB leg, on the consumer connector db_int. The firewall inspects it and routes it out of its Backup leg to BACKUP_VM.
- **Backup → DB.** The return traffic is redirected by **Backup_PBR** to 10.0.9.253 (MAC 00:50:56:00:00:BB) on the provider connector backup_int, so both directions pass the same firewall and its connection table stays symmetric.

For the two connectors the APIC creates *shadow EPGs* in DB_BD and Backup_BD and deploys them on the firewall's two vPCs, each on a fixed VLAN from the static pool FW_PhyPool: VLAN 200 for the DB leg, VLAN 201 for the Backup leg (D11), each on its own vPC, so each bridge domain has its own physical links. The guide's L3 Destination (VIP) is cleared on both connectors: with PBR it has no effect, and the redirect works either way.

![Figure 2 — The redirect: web traffic through the firewall, SSH and ICMP direct](Configure-PBR-NIP-FW_Physical-diagrams/NIP-02-pbr-flow.png)

*Figure 2 — The redirect: web traffic through the firewall in both directions; SSH and ICMP permitted directly by the fabric.*

### 2.3  What is permitted directly, and what is dropped

FW_Ct has a second subject, **SSH_Subj**, with the filter **Basic_Fltr** (SSH, TCP 22, and ICMP) and **no service graph**. That traffic is permitted and routed directly by the fabric; the firewall never sees it. Traffic that matches neither subject is dropped by the fabric.

| Traffic between DB_VM and BACKUP_VM | Subject | Path |
|---|---|---|
| HTTP (TCP 80), HTTPS (TCP 443) | FW_Ct-subj (Web_Fltr) | **Through the firewall**, both directions (the firewall's own access list then decides) |
| SSH (TCP 22), ICMP | SSH_Subj (Basic_Fltr) | **Direct**, routed by the fabric |
| Anything else (e.g. Telnet, FTP) | none | **Dropped** by the fabric |

Both subjects apply in both directions with reverse filter ports, the defaults. Figure 3 shows the complete tenant policy of this change.

**Changing the split later.** Which traffic goes through the firewall is decided per subject, so it can be changed without touching the firewall's objects:

| To | Change |
|---|---|
| Send one more port through the firewall | Add an entry to Web_Fltr |
| Send a new group of traffic through the firewall | Add a filter to FW_Ct-subj (the subject keeps its service graph FW_SGT) |
| Permit one more port directly | Add an entry to Basic_Fltr |
| Permit a new group of traffic directly | Add a filter to SSH_Subj, or a new subject without a service graph |
| Stop a port | Remove its entry; the fabric then drops it |

A port belongs in one of the two subjects only: in both, the two rules have the same priority and which one applies is not defined. A broad direct filter beside specific redirected ports is different: the specific rule wins. Each such change is a change to this design: approved by the change owner, written to the source of truth and deployed by the pipeline (Section 7).

![Figure 3 — Tenant policy model: bridge domains, EPGs, contract, service graph, device and redirect policies](Configure-PBR-NIP-FW_Physical-diagrams/NIP-03-tenant-policy-model.png)

*Figure 3 — Tenant policy model. [Terraform] / [Ansible] name the executor that writes each object to the APIC (ADR-023).*

## 3  Addressing, naming and parameters

### 3.1  Fabric nodes and ports

| Name | Role | Node ID | Pod | Serial | Model | Port used by this change |
|---|---|---|---|---|---|---|
| leaf-a | Leaf | 101 | 1 | TEP-1-101 | Nexus 9000v | eth1/3 → ESXi host, vPC member; eth1/6 → firewall Po1 (DB leg); eth1/7 → firewall Po2 (Backup leg) |
| leaf-b | Leaf | 102 | 1 | TEP-1-102 | Nexus 9000v | eth1/3 → ESXi host, vPC member; eth1/6 → firewall Po1 (DB leg); eth1/7 → firewall Po2 (Backup leg) |

### 3.2  Endpoint groups

| Parameter | DB_EPG (consumer) | Backup_EPG (provider) |
|---|---|---|
| Application profile | eCommerce_AP | eCommerce_AP |
| VRF / bridge domain | Presales_VRF / DB_BD | Presales_VRF / Backup_BD |
| Gateway subnet | 10.0.2.254/24 on DB_BD, private | 10.0.9.254/24 on Backup_BD, private (D2) |
| Domain | VMM vCenter_VMM, resolution Immediate, deployment Immediate (D7) | VMM vCenter_VMM, resolution Immediate, deployment Immediate (D7) |
| Contract | consumes FW_Ct | provides FW_Ct |
| Source-of-truth VLAN ID | 14 | 15 |
| Endpoint | DB_VM 10.0.2.1/24 | BACKUP_VM 10.0.9.1/24 (D2) |

The source-of-truth VLAN ID is how the platform stores an EPG (as a VLAN record); it is not an APIC value. With a VMM domain the encapsulation is assigned by the APIC from the dynamic pool.

### 3.3  The firewall (reference only — not configured by this change)

The firewall is a physical ASA and an unmanaged device: ACI programs the fabric around it and never configures it. It must have these values before the functional tests (Section 8.3).

| ASA interface | Members | nameif | Address | MAC (used by the PBR policy) | ACI vPC (both leaves) | Concrete interface | Cluster interface | Connector |
|---|---|---|---|---|---|---|---|---|
| Port-channel1 (LACP active) | two ports: one to leaf-a eth1/6, one to leaf-b eth1/6 | DB | 10.0.2.253/24 | 0050.5600.00aa (D12) | FW_DB_vPC | concrete_db_int | db_int | consumer (DB_EPG) |
| Port-channel2 (LACP active) | two ports: one to leaf-a eth1/7, one to leaf-b eth1/7 | Backup | **10.0.9.253/24** (guide: 10.0.4.253, D2) | 0050.5600.00bb (D12) | FW_Backup_vPC | concrete_backup_int | backup_int | provider (Backup_EPG) |

Each port-channel carries its leg's fixed VLAN (D11): **VLAN 200 on Port-channel1** (DB) and **VLAN 201 on Port-channel2** (Backup), for example as the subinterfaces Port-channel1.200 and Port-channel2.201 carrying the addresses above. ACI never changes these VLANs; the ASA is configured for them once. The ASA's access list web_ssh permits SSH, HTTP and HTTPS inbound on the DB interface (guide Step 20). With this design only HTTP and HTTPS reach it.

### 3.4  Virtual machines (reference only)

| VM | EPG | Address | Gateway |
|---|---|---|---|
| DB_VM (db) | DB_EPG | 10.0.2.1/24 | 10.0.2.254 |
| BACKUP_VM (backup) | Backup_EPG | **10.0.9.1/24** (guide: 10.0.4.1, D2) | **10.0.9.254** |

### 3.5  VLAN plan

| VLAN | Use | Pool / domain | Lab |
|---|---|---|---|
| 100–199 | Dynamic: the EPGs DB_EPG and Backup_EPG | vCenter_VMM_Pool, dynamic / vCenter_VMM | L4-L7 PBR (this document) |
| 200–219 | Static: **200** the DB connector on FW_DB_vPC, **201** the Backup connector on FW_Backup_vPC; 202–219 free | FW_PhyPool, static / FW_PhyDom | L4-L7 PBR (this document, D11) |
| 11, 13 | Web_EPG and SharedServices_EPG static paths, eth1/5 | Sales_PhyPool 10–30 / Sales_PhyDom | VRF route leaking |
| 51, 55 | BGP_L3Out and OSPF_L3Out SVIs | ExtL3_Pool 51–60 / ExtL3Dom | Transit routing |

### 3.6  Prefixes

| Prefix | Configured on | Scope | Note |
|---|---|---|---|
| 10.0.2.0/24 (gateway 10.0.2.254) | Bridge domain DB_BD | Private to VRF | DB tier |
| 10.0.3.0/24 (gateway 10.0.3.254) | Bridge domain DB_BD | Advertised externally | Transit routing lab: not changed |
| 10.0.9.0/24 (gateway 10.0.9.254) | Bridge domain Backup_BD | Private to VRF | Backup tier (D2) |
| 10.0.19.0/24 (gateway 10.0.19.254) | Bridge domain Backup_BD | Advertised externally | **Removed** (C1) |

## 4  Design decisions

### 4.1  Deviations from the reference lab guide

| # | The lab guide | This design | Reason |
|---|---|---|---|
| D1 | Tenant Sales | Tenant **sales** (lower case) | The platform's naming policy allows lower-case letters, digits and hyphens only. Same decision as the other NIPs. |
| D2 | Backup_BD 10.0.4.254/24; ASAv Gi0/1 10.0.4.253; BACKUP_VM 10.0.4.1 | Backup_BD **10.0.9.254/24**; Backup_PBR to **10.0.9.253**; the ASA's Port-channel2 10.0.9.253 and BACKUP_VM 10.0.9.1 (outside ACI) | 10.0.4.254/24 is SharedServices_EPG's subnet in the VRF route-leaking NIP, leaked into Presales_VRF. Change-owner decision, 26 November 2026. |
| D3 | Interface profiles LEAF101_IFP, LEAF102_IFP, LEAF101-102_IFP; protection group LEAF101-102_ProtectionGroup; Steps 6–7 delete the selector Server from the single-leaf profiles; Steps 9–11 delete the static paths of APP_EPG, DB_EPG and Web_EPG (leaf-a e1/3) | **Leaf101-102_IntProf**, **Leaf101-102_SwProf**, **Leaf101-102_vPC**, following the naming of the other NIPs. Steps 6–7 and 9–11 are not needed | The objects those steps delete do not exist in this design: the single-leaf profiles carry no Server selector, there is no APP_EPG, DB_EPG has no static path, and Web_EPG uses eth1/5 (VRF route-leaking NIP). |
| D4 | Server_IPG exists already; its port-channel policy is not shown | Server_IPG: vPC with the port-channel policy **system-static-on** (APIC's built-in static channel, mode on), CDP **Enable_CDP** and LLDP **Enable_LLDP** | Change-owner decisions, 26 and 30 November 2026 (until 30 November: LACP_Active, CDP and LLDP not set). Enable_CDP and Enable_LLDP are the fabric's standard CDP and LLDP policies, shared by every lab. A static channel runs no LACP: the ESXi side must be a static channel too. LACP_Active stays: the firewall's vPCs use it (D11). |
| D5 | FW is a virtual device with the concrete device FW_concrete on the VM ASAv (adapters 2 and 3) | FW is a **physical** device on FW_PhyDom with the concrete device **FW_concrete**: concrete_db_int on the vPC **FW_DB_vPC** (eth1/6 on both leaves) → db_int, concrete_backup_int on the vPC **FW_Backup_vPC** (eth1/7 on both leaves) → backup_int | The lab has no vCenter, so a virtual device can never become valid; a physical device on the registered leaves can (measured). One vPC per leg (Option B): each bridge domain on its own links, no leaf a single point of failure, no sub-interfaces on the ASA. Change-owner decisions, 27 November 2026 (FW_Virtual keeps the guide's virtual ASAv). |
| D6 | The VMM domain vCenter_VMM is connected to vCenter (VDS, credentials) | vCenter_VMM with its dynamic VLAN pool, **no controller and no credentials**; attached to **HOST_AAEP** | No vCenter in the lab. Attaching the VMM domain to the AAEP is what lets its VLANs reach the vPC on a real fabric (change-owner decision, 26 November 2026). |
| D7 | Add VMM Domain Association (Backup_EPG): Deploy On Demand, Resolution Pre-provision (the defaults) | **Immediate / Immediate** on DB_EPG and Backup_EPG | Change-owner decision, 26 November 2026: keep the values the source of truth holds. |
| D8 | FW_Ct first with one subject and no filter (all traffic redirected, Steps 34–35); later that subject is deleted (Step 54) and Web_Subj (Web_Fltr, FW_SGT) and SSH_Subj (Basic_Fltr, no graph) are added (Steps 55, 60) | The final state only: subject **FW_Ct-subj** (Web_Fltr, FW_SGT) and **SSH_Subj** (Basic_Fltr, no graph); scope **Tenant** (C2) | FW_Ct-subj keeps its existing name: renaming a subject means deleting and re-creating it (change-owner decision, 26 November 2026). The intermediate state is a lab exercise, not a target. |
| D9 | DB_BD, DB_EPG, the VMM domain, Server_IPG and the filters treated as preconfigured | **Every object specified**; nothing assumed | The APIC may be rebuilt from empty. |
| D10 | Basic_Fltr and Web_Fltr exist from earlier labs; their entries are not shown | Web_Fltr: HTTP (80) and HTTPS (443). Basic_Fltr: SSH (TCP 22) and ICMP | Taken from the guide's described results (Steps 57 and 61). |
| D11 | — (the guide's virtual device uses the VMM domain) | The firewall's vPCs: **static** VLAN pool **FW_PhyPool** 200–219 with the fixed VLANs **200** (db_int) and **201** (backup_int), physical domain **FW_PhyDom**, AAEP **FW_AAEP**, vPC policy groups **FW_DB_vPC** and **FW_Backup_vPC** (LACP_Active), selectors **FW_DB** (eth1/6) and **FW_Backup** (eth1/7) in Leaf101-102_IntProf | A physical device needs a domain on its ports. The firewall is unmanaged and configured by hand, so its VLANs are fixed in the configuration: from a dynamic pool the APIC chose them, and they changed when the fabric was rebuilt (C4, C5; change-owner decision, 7 December 2026). The vPC pair and the interface profile are the ESXi host's (Steps 9, 11, 12). Change-owner decision, 27 November 2026. |
| D12 | Redirect MACs 00:50:56:00:00:AA / BB, the ASAv's adapters | **Kept** | The guide's values. A real ASA has its own interface MACs: on a physical fabric they replace these before deployment (rule R8); the platform changes them in place. |

### 4.2  Design rules

- **No protocol or policy defaults are configured explicitly.** A setting appears as a value in Section 6 only when it differs from the APIC default or the design depends on it. "Not set" means the APIC default applies: the PBR hashing algorithm (source IP, destination IP and protocol), the LACP minimum and maximum links and control flags, trunking and promiscuous mode on FW (off), both directions and reverse filter ports on the subjects (on).
- **The fabric stays the default gateway** of both tiers. PBR changes the path of selected traffic, not the endpoints' gateways.
- **Only HTTP and HTTPS pass the firewall.** SSH and ICMP are permitted directly; nothing else is permitted.
- **The firewall is unmanaged.** ACI never configures the ASA; its addresses must match Section 3.3.

### 4.3  Coexistence with the other labs

The tenant also holds the objects of the transit routing and VRF route-leaking labs. The same pipeline deploys them (it deploys everything the source of truth holds), but this change must not create, modify or delete any of them, except the shared objects below.

| Lab | Its objects (do not touch) |
|---|---|
| Transit routing | OSPF_L3Out, BGP_L3Out and everything under them; DB_BD's second subnet 10.0.3.254/24 and its L3Out association; FileServices_Fltr, FileServices_Ct; the route map and match rules; ExtL3_Pool, ExtL3Dom, EXTERNAL_SWITCH_AAEP, ExtL3_IPG; selectors Ext_Nexus (leaf-a eth1/4) and Ext_Catalyst (leaf-b eth1/1); the BGP route reflector, Pod_PG. |
| VRF route leaking | SharedServices_VRF, SharedServices_BD, SharedServices_EPG, Web_EPG, Presales_BD; WebServices_Ct and its filters; Sales_PhyPool, Sales_PhyDom, Host_Access_IPG; selectors Host_Ports (eth1/5) on Leaf101_IntProf and Leaf102_IntProf. |

**Shared** — created by whichever change runs first, then left exactly as they are: tenant sales, Presales_VRF, leaf-a and leaf-b, and DB_BD with its subnet 10.0.2.254/24 (with the transit lab); and, with every lab, project and NIP, Enable_CDP and Enable_LLDP, the fabric's standard CDP and LLDP policies, which this change selects on Server_IPG (D4). The firewall's selectors go into this NIP's own Leaf101-102_IntProf; Leaf101_IntProf and Leaf102_IntProf are not touched. **HOST_AAEP** belongs to the VRF route-leaking lab; this change only adds the VMM domain vCenter_VMM to it and keeps Sales_PhyDom.

**Clash check:**

- Ports eth1/3 and eth1/6–7 (both leaves) are used by no other lab (transit: leaf-a eth1/4, leaf-b eth1/1; VRF leaking: eth1/5).
- VLANs 200–219 are used by no other pool.
- VLANs 100–199 are dynamic, used only by vCenter_VMM_Pool.
- 10.0.2.0/24 and 10.0.9.0/24 overlap no other prefix in Presales_VRF, including the leaked 10.0.4.0/24 (D2).
- vPC ID 100 and the names of this change are used by no other lab.

### 4.4  Changes to existing objects

The only changes this document makes to existing objects are listed here as **C1–C5**. Each is applied only after the change owner approves it (rule R4). C1 is a **removal**, the only one in this document.

| # | Object | Attribute | From | To | Source |
|---|---|---|---|---|---|
| C1 | Backup_BD, subnet 10.0.19.254/24 (advertised externally) | The subnet itself | Present | **Removed** | Not in the guide or this design: a left-over test object. Change-owner decision, 26 November 2026 |
| C2 | Contract FW_Ct | Scope | VRF | **Tenant** | Guide Step 60 screenshot |
| C3 | L4-L7 device FW | Device type and domain | Virtual, VMM domain vCenter_VMM | **Physical, physical domain FW_PhyDom** | Decision D5 |

Removing C1 removes only that subnet. Backup_BD and its subnet 10.0.9.254/24 stay. Nothing in this design uses 10.0.19.0/24.

| C4 | VLAN pool FW_PhyPool | Allocation mode | Dynamic | **Static** | Decision D11 (7 December 2026) |
| C5 | L4-L7 device FW, cluster interfaces db_int and backup_int | VLAN | Not set (allocated by the APIC) | **vlan-200** and **vlan-201** | Decision D11 (7 December 2026) |

C3 keeps FW's name, its two cluster interfaces and the service graph. On the APIC, Terraform cannot change a device's type in place: it **replaces** FW and its two logical interfaces, which the pipeline's replace check stops until the engineer allows it (Section 7).

C4: the APIC names a VLAN pool after its allocation mode, so Terraform **replaces** FW_PhyPool and its range, and points FW_PhyDom at the new pool; the firewall's VLANs drop for the seconds that apply takes. C5 then fixes the two VLANs (in place), and the ASA is configured for them (Section 3.3).

### 4.5  Revision history

| Version | Date | Change | Deployed by |
|---|---|---|---|
| 1.0 | 26 November 2026 | First edition, firewall virtual (now the variant Configure-PBR-NIP-FW_Virtual). Change-owner decisions D2, D4–D8 and C1–C2. | Not deployed |
| 1.1 | 27 November 2026 | Variant FW_Physical: the firewall FW as a physical device on leaf-a eth1/6 and eth1/7, with its concrete device FW_concrete and the access policies of its ports (D5, D11, D12); change C3. Steps 4 and 13–18, 28 added; later steps renumbered. | Not deployed |
| 1.2 | 27 November 2026 | The firewall on two vPCs, one per leg, across leaf-a and leaf-b (D5, D11; change-owner decision, Option B): vPC policy groups FW_DB_vPC and FW_Backup_vPC with selectors FW_DB and FW_Backup in Leaf101-102_IntProf replace FW_Access_IPG and the selector FW_Ports on leaf-a; the concrete interfaces sit on the two vPCs. Step 19 added; later steps renumbered. | Pipeline 319 |
| 1.3 | 30 November 2026 | Step 9: the vPC domain policy of Leaf101-102_vPC is set explicitly to default. Before, it was left unset: the pair used default either way, but the APIC GUI showed an empty VPC Domain Policy. The platform now always sets it, default unless another policy is named. | Pipeline 335 |
| 1.4 | 30 November 2026 | Server_IPG: port-channel policy system-static-on (APIC's built-in static channel), CDP policy Enable_CDP and LLDP policy Enable_LLDP (D4, change-owner decision). Steps 9 and 10 added for the shared policies Enable_CDP and Enable_LLDP; later steps renumbered. | Pipeline 341 |
| 1.5 | 3 December 2026 | Descriptions that still named the guide's virtual ASAv name the physical firewall: DB_PBR, Backup_PBR and their destinations (Steps 32, 33), FW_Ct (Step 37); the description of FW (Step 30) is now also written when an existing virtual FW is changed (C3). Wording in Sections 2.3, 4.1 (D2), 4.2 and Figure 2. Descriptions only: addresses, MACs and behaviour are unchanged. | Pipeline 370 |
| 1.6 | 7 December 2026 | The firewall's VLANs are fixed (D11, change-owner decision): FW_PhyPool is a static pool (Steps 15, 16; change C4) and the cluster interfaces carry VLAN 200 (db_int) and 201 (backup_int) (Step 30; change C5). Before, the APIC chose them from a dynamic pool, and they changed when the fabric was rebuilt. Section 3.3 gives the ASA engineer the two VLANs; Sections 2.2, 3.5, 4.1, 8.1, Appendix A and Figure 4 follow. | Pipeline 393 |
| 1.7 | 8 December 2026 | No change to the design or the objects. Section 2.3: how the split between the firewall and direct traffic is changed later. Section 7: the fabric is rebuilt from the source of truth after an APIC reload; done on 8 December 2026, after the APIC's configuration database failed, and verified (Section 8.1, 23 of 23). Section 9 corrected: removing the service graph from FW_Ct-subj permits the web traffic directly; it does not drop it. | Pipeline 408 (rebuild) |

## 5  Implementation rules

These rules apply to whoever implements Section 6, whether an engineer or the platform's AI agent.

| Rule | Requirement |
|---|---|
| R1 — Through the platform only | Enter every object as intent in the source of truth through the platform. Do not configure the APIC directly. Do not edit the generated YAML, the Terraform code or the Ansible executor. |
| R2 — Verify before configuring | Before any change, check every step of Section 6 against the source of truth and mark each object **Present** (exists with the values given), **Missing** (does not exist) or **Different** (exists with another value: give both values, and name the C item of Section 4.4 if one matches). Report the result phase by phase, with a total, and make no change. |
| R3 — Configure only what is missing | After the change owner approves the pre-check, create only the objects marked Missing, in the order of Section 6, one object at a time. Read each object back after writing it: a successful response is not proof that it was stored. |
| R4 — Change only C1–C3 | Never modify or delete an existing object, except C1, C2 and C3 of Section 4.4, and only if the change owner approved them. C1 is the only removal. Any other difference is reported and left as it is until the owner decides. |
| R5 — Stay in scope | Do not touch the system tenants common, infra and mgmt, or any object of Section 4.3. Shared objects are created only if missing and otherwise left exactly as they are. |
| R6 — Defaults stay unset | A setting this document marks "not set" is not written, even with its default value. |
| R7 — Deployment belongs to the engineer | Do not start, retry, approve or cancel a pipeline. Writes through the platform start pipelines by themselves (Section 7); that is expected. |
| R8 — No assumptions | If a value needed for a step is not in this document, ask. Do not assume a default. |
| R9 — No vCenter | Do not add a vCenter controller or credentials (D6). The firewall is physical (D5): its concrete device identifies leaf ports, never VM adapters. |

## 6  Implementation procedure

The steps follow the ACI dependency order: an object is configured only after every object it references.

| Phase | Objects | Depends on |
|---|---|---|
| 6.1 Fabric inventory | leaf-a, leaf-b; ports eth1/3, eth1/6 and eth1/7 on both | — |
| 6.2 Access policies | VLAN pool → VMM domain → AAEP → LACP, CDP and LLDP policies → vPC protection group → vPC policy group → interface profile → switch profile | 6.1 |
| 6.3 Firewall vPCs | VLAN pool → physical domain → AAEP → vPC policy groups → selectors FW_DB, FW_Backup | 6.1, 6.2 |
| 6.4 Tenant networking and EPGs | Tenant → Presales_VRF → DB_BD, Backup_BD → DB_EPG, Backup_EPG with their VMM domain | 6.2 |
| 6.5 L4-L7 service | Device FW (physical) → concrete device FW_concrete on the two vPCs → DB_PBR, Backup_PBR → service graph FW_SGT | 6.3, 6.4 |
| 6.6 Contract | Web_Fltr, Basic_Fltr → FW_Ct with FW_Ct-subj and both EPGs → SSH_Subj | 6.4, 6.5 |

### 6.1  Fabric inventory

The platform refuses a vPC or a switch profile that names a node it does not know. Shared with the other labs: create only what is missing.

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
| leaf-a | eth1/3 | Enabled | ESXi host uplink, vPC Server_IPG |
| leaf-b | eth1/3 | Enabled | ESXi host uplink, vPC Server_IPG |

The other ports of these leaves (eth1/1, eth1/4, eth1/5) belong to the other labs; leave them as they are.

#### Step 4 — Register the firewall ports

| Switch | Port | State | Connects to |
|---|---|---|---|
| leaf-a | eth1/6 | Enabled | Firewall Po1 (DB leg), vPC FW_DB_vPC |
| leaf-b | eth1/6 | Enabled | Firewall Po1 (DB leg), vPC FW_DB_vPC |
| leaf-a | eth1/7 | Enabled | Firewall Po2 (Backup leg), vPC FW_Backup_vPC |
| leaf-b | eth1/7 | Enabled | Firewall Po2 (Backup leg), vPC FW_Backup_vPC |

### 6.2  Access policies

APIC location: Fabric > Access Policies, and Virtual Networking for the VMM domain. Figure 4 shows the chain from the VLAN pool to the vPC.

![Figure 4 — Access policies: the VMM domain and the vPC to the ESXi host](Configure-PBR-NIP-FW_Physical-diagrams/NIP-04-access-policies.png)

*Figure 4 — Access policies: the VMM domain on HOST_AAEP and the vPC to the ESXi host.*

#### Step 5 — Create the VLAN pool vCenter_VMM_Pool

| Setting | Value |
|---|---|
| Name | vCenter_VMM_Pool |
| Allocation mode | Dynamic |
| Encapsulation block | VLAN 100 – 199, allocation dynamic |
| Block role | External |

#### Step 6 — Create the VMM domain vCenter_VMM

| Setting | Value |
|---|---|
| Name | vCenter_VMM |
| Vendor | VMware |
| VLAN pool | vCenter_VMM_Pool (dynamic) |
| vCenter controller, credentials | **None** in this lab (D6) |

#### Step 7 — Attach vCenter_VMM to the AAEP HOST_AAEP

| Setting | Value |
|---|---|
| AAEP | HOST_AAEP (VRF route-leaking lab: create it only if missing) |
| Domain added | vCenter_VMM (VMM domain) |
| Domains kept | Sales_PhyDom (physical domain) |

#### Step 8 — Create the LACP policy LACP_Active

| Setting | Value |
|---|---|
| Name | LACP_Active |
| Mode | **Active** (D11: the firewall's vPCs) |
| Minimum / maximum links, control flags | not set (APIC defaults: 1 / 16; fast select hot standby, graceful convergence, suspend individual) |

#### Step 9 — CDP interface policy Enable_CDP (the fabric's standard CDP policy, shared by every lab)

| Setting | Value |
|---|---|
| Name | Enable_CDP |
| Admin state | Enabled |

Selected on Server_IPG (D4). The fabric's standard CDP policy: every lab, project and NIP that needs CDP selects Enable_CDP, and none creates another. Created by whichever change runs first; create it only if it is missing, and never modify or delete it.

#### Step 10 — LLDP interface policy Enable_LLDP (the fabric's standard LLDP policy, shared by every lab)

APIC location: Fabric > Access Policies > Policies > Interface > LLDP Interface.

| Setting | Value |
|---|---|
| Name | Enable_LLDP |
| Receive state | Enabled |
| Transmit state | Enabled |

Selected on Server_IPG (D4). The fabric's standard LLDP policy: every lab, project and NIP that needs LLDP selects Enable_LLDP, and none creates another. Created by whichever change runs first; create it only if it is missing, and never modify or delete it.

#### Step 11 — Create the vPC protection group Leaf101-102_vPC

| Setting | Value |
|---|---|
| Name | Leaf101-102_vPC (guide: LEAF101-102_ProtectionGroup, D3) |
| Logical pair ID | 100 |
| Switch 1 / Switch 2 | leaf-a (101) / leaf-b (102) |
| vPC domain policy | **default**, set explicitly (APIC's built-in policy, peer dead interval 200 s) |

This makes leaves 101 and 102 a vPC pair (guide Step 5).

#### Step 12 — Create the vPC policy group Server_IPG

| Setting | Value |
|---|---|
| Name | Server_IPG |
| Type | vPC |
| AAEP | HOST_AAEP |
| Port channel policy | **system-static-on**: APIC's built-in policy, static channel (mode on), selected by name, never created (D4) |
| CDP policy | Enable_CDP (Step 9, D4) |
| LLDP policy | Enable_LLDP (Step 10, D4) |
| Other interface policies | not set (APIC defaults; NS-02) |
| Description | vPC to the ESXi host, leaf-a and leaf-b eth1/3 |

#### Step 13 — Create the interface profile Leaf101-102_IntProf with the selector Server

| Setting | Value |
|---|---|
| Interface profile | Leaf101-102_IntProf (guide: LEAF101-102_IFP, D3) |
| Interface selector | Server |
| Selector type | Range |
| Port block | blk1: card 1, port 3 to card 1, port 3 (eth1/3) |
| Policy group | Server_IPG |

#### Step 14 — Create the switch profile Leaf101-102_SwProf

| Setting | Value |
|---|---|
| Switch profile | Leaf101-102_SwProf |
| Leaf selector | Leaf101-102_Sel, type Range |
| Node block | blk1: node 101 to node 102 |
| Interface profile | Leaf101-102_IntProf |

### 6.3  Access policies for the firewall's two vPCs

APIC location: Fabric > Access Policies. Each leg of the firewall is its own vPC across leaf-a and leaf-b, on the vPC pair of Step 11; the connectors are deployed on them on the fixed VLANs 200 and 201 (Figure 4).

#### Step 15 — Create the VLAN pool FW_PhyPool

| Setting | Value |
|---|---|
| Name | FW_PhyPool |
| Allocation mode | **Static** (D11; C4 on an existing dynamic pool) |
| Encapsulation block | VLAN 200 – 219, allocation inherit (static) |
| Block role | External |

#### Step 16 — Create the physical domain FW_PhyDom

| Setting | Value |
|---|---|
| Name | FW_PhyDom |
| VLAN pool | FW_PhyPool (static) |

#### Step 17 — Create the AAEP FW_AAEP

| Setting | Value |
|---|---|
| Name | FW_AAEP |
| Domain | FW_PhyDom (physical domain) |

#### Step 18 — Create the vPC policy group FW_DB_vPC

| Setting | Value |
|---|---|
| Name | FW_DB_vPC |
| Type | vPC |
| AAEP | FW_AAEP |
| Port channel policy | LACP_Active (Step 8) |
| CDP, LLDP and other interface policies | not set (APIC defaults; NS-02) |
| Description | Firewall DB leg, leaf-a and leaf-b eth1/6 |

#### Step 19 — Create the vPC policy group FW_Backup_vPC

| Setting | Value |
|---|---|
| Name | FW_Backup_vPC |
| Type | vPC |
| AAEP | FW_AAEP |
| Port channel policy | LACP_Active (Step 8) |
| CDP, LLDP and other interface policies | not set (APIC defaults; NS-02) |
| Description | Firewall Backup leg, leaf-a and leaf-b eth1/7 |

#### Step 20 — Create the selector FW_DB in the interface profile Leaf101-102_IntProf

| Setting | Value |
|---|---|
| Interface profile | Leaf101-102_IntProf (Step 13; on leaves 101 and 102 through Leaf101-102_SwProf) |
| Interface selector | FW_DB |
| Selector type | Range |
| Port block | blk1: card 1, port 6 to card 1, port 6 (eth1/6) |
| Policy group | FW_DB_vPC |

#### Step 21 — Create the selector FW_Backup in the interface profile Leaf101-102_IntProf

| Setting | Value |
|---|---|
| Interface profile | Leaf101-102_IntProf |
| Interface selector | FW_Backup |
| Selector type | Range |
| Port block | blk1: card 1, port 7 to card 1, port 7 (eth1/7) |
| Policy group | FW_Backup_vPC |

### 6.4  Tenant networking and EPGs

APIC location: Tenants > sales.

#### Step 22 — Tenant sales (shared)

| Setting | Value |
|---|---|
| Name | sales |
| Description | Workbook PBR/L3Out inventory imported; ready for fresh Terraform plan |

#### Step 23 — VRF Presales_VRF (shared)

| Setting | Value |
|---|---|
| Tenant | sales |
| Name | Presales_VRF |
| Description | Presales consumer VRF |
| Other settings | not set (APIC defaults: policy control enforced, ingress) |

#### Step 24 — Bridge domain DB_BD (shared with the transit lab)

| Setting | Value |
|---|---|
| Tenant / VRF | sales / Presales_VRF |
| Name | DB_BD |
| Unicast routing | Enabled |
| Subnet | 10.0.2.254/24, private to VRF |
| Other settings | not set (APIC defaults) |

The transit lab adds the subnet 10.0.3.254/24 and the L3Out association to DB_BD. Create DB_BD only if it is missing; never change it.

#### Step 25 — Bridge domain Backup_BD (C1)

| Setting | Value |
|---|---|
| Tenant / VRF | sales / Presales_VRF |
| Name | Backup_BD |
| Unicast routing | Enabled |
| Subnet | **10.0.9.254/24**, private to VRF (D2) |
| Description | Backup tier BD -- PBR provider side |
| Other settings | not set (APIC defaults, as the guide's "default values") |

If Backup_BD also has the subnet 10.0.19.254/24, removing it is C1 (Section 4.4).

#### Step 26 — EPG DB_EPG

| Setting | Value |
|---|---|
| Application profile | eCommerce_AP (created with the first EPG if missing) |
| Name | DB_EPG |
| Bridge domain | DB_BD |
| Source-of-truth VLAN ID | 14 |
| Description | DB tier EPG -- PBR consumer |
| Other settings | not set (APIC defaults) |

#### Step 27 — Associate DB_EPG with the VMM domain vCenter_VMM

| Setting | Value |
|---|---|
| EPG | DB_EPG |
| Domain | vCenter_VMM (VMM) |
| Resolution immediacy | **Immediate** (D7) |
| Deployment immediacy | **Immediate** (D7) |

#### Step 28 — EPG Backup_EPG

| Setting | Value |
|---|---|
| Application profile | eCommerce_AP |
| Name | Backup_EPG |
| Bridge domain | Backup_BD |
| Source-of-truth VLAN ID | 15 |
| Description | Backup tier EPG -- PBR provider |
| Other settings | not set (APIC defaults) |

#### Step 29 — Associate Backup_EPG with the VMM domain vCenter_VMM

| Setting | Value |
|---|---|
| EPG | Backup_EPG |
| Domain | vCenter_VMM (VMM) |
| Resolution immediacy | **Immediate** (D7; guide: Pre-provision) |
| Deployment immediacy | **Immediate** (D7; guide: On Demand) |

### 6.5  The L4-L7 service

APIC location: Tenants > sales > Services > L4-L7, and Policies > Protocol > L4-L7 Policy-Based Redirect.

#### Step 30 — Create the L4-L7 device FW (C3)

| Setting | Value |
|---|---|
| Name | FW |
| Service type | Firewall |
| Device type | **Physical** (D5; C3 on an existing virtual FW) |
| Physical domain | FW_PhyDom |
| Managed | No (unmanaged: ACI does not configure the ASA) |
| Context aware | Single |
| Function type | GoTo |
| Trunking port, promiscuous mode | not set (off) |
| Cluster interfaces | db_int (consumer side) on **VLAN 200**, backup_int (provider side) on **VLAN 201** (D11; C5 on an existing FW) |
| Description | ASA physical firewall on two vPCs (FW_DB_vPC, FW_Backup_vPC) |

#### Step 31 — Create the concrete device FW_concrete

| Setting | Value |
|---|---|
| Device | FW |
| Concrete device | FW_concrete |
| Interface concrete_db_int | vPC FW_DB_vPC (leaf-a and leaf-b, eth1/6) → cluster interface db_int |
| Interface concrete_backup_int | vPC FW_Backup_vPC (leaf-a and leaf-b, eth1/7) → cluster interface backup_int |
| Encapsulation | from the cluster interfaces (Step 30): VLAN 200 and 201 |
| Description | ASA, Po1 on vPC FW_DB_vPC, Po2 on vPC FW_Backup_vPC |

#### Step 32 — Create the redirect policy DB_PBR

| Setting | Value |
|---|---|
| Name | DB_PBR |
| Destination type | L3 |
| L3 destination | IP 10.0.2.253, MAC 00:50:56:00:00:AA (D12), description ASA Po1 (DB) |
| Description | Redirect DB to Backup through the physical firewall FW |
| Hashing, anycast, resilient hashing, Pod-aware redirection, rewrite source MAC, IP SLA | not set (APIC defaults, as the guide's screenshot) |

#### Step 33 — Create the redirect policy Backup_PBR

| Setting | Value |
|---|---|
| Name | Backup_PBR |
| Destination type | L3 |
| L3 destination | IP **10.0.9.253** (D2), MAC 00:50:56:00:00:BB (D12), description ASA Po2 (Backup) |
| Description | Redirect Backup to DB through the physical firewall FW |
| Other options | not set (APIC defaults) |

#### Step 34 — Create the service graph template FW_SGT

| Setting | Value |
|---|---|
| Name | FW_SGT |
| Function node | N1 on the device FW |
| Firewall | Routed, route redirect enabled (template FW_ROUTED) |
| Consumer connector | cluster interface db_int, redirect policy DB_PBR, L3 destination (VIP) cleared |
| Provider connector | cluster interface backup_int, redirect policy Backup_PBR, L3 destination (VIP) cleared |
| Contract | FW_Ct (Step 37) |
| Description | Single-node FW service graph with PBR |

### 6.6  Contract

#### Step 35 — Filter Web_Fltr

| Setting | Value |
|---|---|
| Name | Web_Fltr |
| Description | HTTP/HTTPS only -- selective PBR redirect |

| Entry | EtherType | IP protocol | Destination ports | Stateful |
|---|---|---|---|---|
| http | IP | TCP | 80 – 80 | No |
| https | IP | TCP | 443 – 443 | No |

#### Step 36 — Filter Basic_Fltr

| Setting | Value |
|---|---|
| Name | Basic_Fltr |
| Description | SSH and ICMP -- permitted directly by ACI |

| Entry | EtherType | IP protocol | Destination ports | Stateful |
|---|---|---|---|---|
| ssh | IP | TCP | 22 – 22 | No |
| icmp | IP | ICMP | — | No |

#### Step 37 — Contract FW_Ct with the subject FW_Ct-subj (C2)

| Setting | Value |
|---|---|
| Name | FW_Ct |
| Scope | **Tenant** (C2, guide Step 60) |
| Description | Redirect only HTTP/HTTPS between DB and Backup through the physical firewall FW |
| Consumer / provider | DB_EPG consumes, Backup_EPG provides (Steps 38–39) |

| Subject | Filter | Service graph | Apply both directions | Reverse filter ports |
|---|---|---|---|---|
| FW_Ct-subj | Web_Fltr | FW_SGT | not set (default: yes) | not set (default: yes) |

The platform creates the contract, its subject with the service graph and both EPG associations in one call; the scope is then set to Tenant.

#### Step 38 — DB_EPG consumes FW_Ct

Created by Step 37.

#### Step 39 — Backup_EPG provides FW_Ct

Created by Step 37.

#### Step 40 — Subject SSH_Subj of FW_Ct

| Setting | Value |
|---|---|
| Contract | FW_Ct |
| Subject | SSH_Subj |
| Filter | Basic_Fltr, action permit |
| Service graph | **None**: permitted directly by the fabric |
| Apply both directions / reverse filter ports | not set (defaults: yes, as the guide's screenshot) |

## 7  Deployment (engineer)

Carried out by the engineer, not the AI agent (rule R7). Commands run from the repository root. Figure 5 shows the path from intent to the APIC.

![Figure 5 — Implementation flow: intent in Nautobot, a pipeline per write, deployment after approval](Configure-PBR-NIP-FW_Physical-diagrams/NIP-05-implementation-flow.png)

*Figure 5 — Implementation flow: intent in Nautobot, a pipeline per write, and after approval backup, Ansible prune, Terraform apply and Ansible apply, in that order.*

**Pipelines start by themselves.** Every platform write that changes tenant sales starts a pipeline within seconds; a fabric-wide write (Steps 5–21) does not. Each pipeline renders the whole source of truth as it is when the pipeline starts, so only the **newest** one carries the complete change. An older pipeline approved by mistake stops at its first step and changes nothing (superseded check). If the pre-check finds everything Present and C1–C2 already applied, the agent writes nothing and no pipeline starts.

#### Step 41 — Pre-change checks

- The lab containers are running: Nautobot with its worker, GitLab and its runner, Vault, OPA, MinIO and the MCP server.
- The source-of-truth schema is complete: `python platform/workflows/scripts/bootstrap_nautobot.py --verify` prints OK.
- The APIC is reachable and its login, read from Vault, still works.

#### Step 42 — Identify the pipeline to review

Wait until the agent reports that it has finished. The newest pipeline with source *trigger* is the one to review; its jobs and approval gate are in its ACI child pipeline. If the agent wrote only fabric-wide objects (Steps 5–21), no pipeline started: the agent asks before starting one.

#### Step 43 — Review the plan

```
cd reasoning
$env:PYTHONPATH = 'src'
.venv/Scripts/python -m platform_reasoning review-plan
```

Read also the Terraform plan and the artifacts `ansible-check.txt` and `ansible-prune-plan.txt` of the ansible_owner_plan job. Terraform writes the access policies, the VMM domain, the bridge domains and the L4-L7 device, redirect policies and service graph; Ansible writes the EPGs, their domain associations, the subnets, the filters, the contract and its subjects, and the interface selector.

**Expected:** creations for what the pre-check found Missing, and the approved C items: C2 as a change of FW_Ct's scope; C1 as **exactly one removal** in `ansible-prune-plan.txt`, the subnet 10.0.19.254/24 of Backup_BD; C3 as a **replacement** of the device FW and its two logical interfaces in the Terraform plan; C4 as a **replacement** of the VLAN pool FW_PhyPool and its range, with FW_PhyDom changed to point at it; and C5 as an in-place change of the VLANs of FW's two cluster interfaces. Nothing else removed or replaced.

**The plan job stops at the replace check** (C3, C4): it lists the addresses Terraform would replace. If they are exactly `aci_l4_l7_device.this["sales/FW"]` and its two `aci_l4_l7_logical_interface` entries (plus, if listed, objects that reference them inside FW_SGT) for C3, and `aci_vlan_pool.this["FW_PhyPool"]` and `aci_ranges.this["FW_PhyPool/200"]` for C4, run the pipeline again with the CI variable `TF_ALLOW_REPLACE` set to exactly those addresses, comma-separated. Anything else replaced: decline. No change to any object of Section 4.3. Anything else: decline.

#### Step 44 — Approve the newest pipeline

Approve the manual terraform_apply job of the newest pipeline. It approves both writers. After approval the APIC is changed in this order: configuration backup, Ansible prune (C1), Terraform apply, Ansible apply. Then the pipeline only reads: the tenant check, pyATS, the fault comparison and the APIC read-back.

Cancel the terraform_apply job of every older pipeline of the session (housekeeping; they would stop by themselves).

#### Step 45 — Post-change checks

```
$env:PLATFORM_ENVIRONMENT = 'simulator'
.venv/Scripts/python -m platform_reasoning diagnose --tenant sales --environment simulator
```

Repeat with --object for DB_EPG, Backup_EPG, Backup_BD, FW_Ct and FW. See Section 8.2 for the expected result.

**If the APIC is reloaded or restored empty.** Nothing in this document is entered again. Once the APIC is back with its switches registered, one ACI pipeline started from the source of truth recreates the whole configuration: this change and the other labs of Section 4.3 together. The pipeline first sets the APIC's backup passphrase again; approving its terraform_apply is the only manual step. Measured on 8 December 2026, after the APIC's configuration database failed and the APIC was restarted empty: pipeline 408 created 67 objects through Terraform and 96 through Ansible, with no new configuration fault; all 23 checks of Section 8.1 were OK, and the service graph was applied on VLANs 200 and 201. Procedure: knowledge/runbooks/Demo-Rebuild-From-Nautobot.md.

## 8  Verification

### 8.1  Configuration on the APIC

| APIC location | Expected |
|---|---|
| Fabric > Access Policies > Pools > VLAN | vCenter_VMM_Pool, dynamic, 100–199 |
| Virtual Networking > VMware > vCenter_VMM | VLAN pool vCenter_VMM_Pool; no vCenter controller (D6) |
| Fabric > Access Policies > Policies > Global > AAEP | HOST_AAEP with Sales_PhyDom and vCenter_VMM |
| Fabric > Access Policies > Policies > Interface > Port Channel | LACP_Active, mode active (the firewall's vPCs) |
| Fabric > Access Policies > Policies > Interface > CDP Interface | Enable_CDP, admin state enabled (shared) |
| Fabric > Access Policies > Policies > Interface > LLDP Interface | Enable_LLDP, receive and transmit enabled (shared) |
| Fabric > Access Policies > Policies > Switch > Virtual Port Channel default | Leaf101-102_vPC, ID 100, switches 101 and 102 |
| Fabric > Access Policies > Interfaces > Leaf Interfaces > Policy Groups > VPC Interface | Server_IPG with HOST_AAEP, port channel policy system-static-on, CDP policy Enable_CDP, LLDP policy Enable_LLDP |
| Fabric > Access Policies > Interfaces > Leaf Interfaces > Profiles | Leaf101-102_IntProf with selector Server (1/3) → Server_IPG |
| Fabric > Access Policies > Switches > Leaf Switches > Profiles | Leaf101-102_SwProf: nodes 101–102, Leaf101-102_IntProf |
| Tenants > sales > Networking > Bridge Domains > Backup_BD | VRF Presales_VRF; subnet 10.0.9.254/24 only (C1 removed 10.0.19.254/24) |
| Tenants > sales > Application Profiles > eCommerce_AP > DB_EPG | BD DB_BD; domain vCenter_VMM (Immediate / Immediate); FW_Ct consumed, state formed |
| Tenants > sales > Application Profiles > eCommerce_AP > Backup_EPG | BD Backup_BD; domain vCenter_VMM (Immediate / Immediate); FW_Ct provided, state formed |
| Fabric > Access Policies > Pools > VLAN | FW_PhyPool, static, 200–219 |
| Fabric > Access Policies > Physical and External Domains > Physical Domains | FW_PhyDom with FW_PhyPool |
| Fabric > Access Policies > Policies > Global > AAEP | FW_AAEP with FW_PhyDom |
| Fabric > Access Policies > Interfaces > Leaf Interfaces > Policy Groups > VPC Interface | FW_DB_vPC and FW_Backup_vPC, each with FW_AAEP and LACP_Active |
| Fabric > Access Policies > Interfaces > Leaf Interfaces > Profiles > Leaf101-102_IntProf | selectors FW_DB (1/6) → FW_DB_vPC and FW_Backup (1/7) → FW_Backup_vPC, next to Server |
| Tenants > sales > Services > L4-L7 > Devices > FW | Physical, FW_PhyDom, GoTo, single context; cluster interfaces db_int (VLAN 200) and backup_int (VLAN 201); concrete device FW_concrete on the vPCs FW_DB_vPC and FW_Backup_vPC; **no configuration issue** |
| Tenants > sales > Services > L4-L7 > Deployed Graph Instances | FW_Ct / FW_SGT, state **applied** |
| Tenants > sales > Policies > Protocol > L4-L7 Policy-Based Redirect | DB_PBR → 10.0.2.253 / 00:50:56:00:00:AA; Backup_PBR → 10.0.9.253 / 00:50:56:00:00:BB |
| Tenants > sales > Services > L4-L7 > Service Graph Templates > FW_SGT | Node N1 on FW, routed, redirect; consumer db_int / DB_PBR, provider backup_int / Backup_PBR |
| Tenants > sales > Contracts > Standard > FW_Ct > Policy | Scope Tenant; subjects FW_Ct-subj (Web_Fltr, service graph FW_SGT) and SSH_Subj (Basic_Fltr, no service graph) |
| Tenants > sales > Contracts > Filters | Web_Fltr (http 80, https 443); Basic_Fltr (ssh 22, icmp) |

### 8.2  Platform checks

Each diagnose run shows [ok] on layers 1 to 3 (intent, rendered YAML, deployment plan). The pipeline's verify_apic_faults job compares the faults before and after the apply: **no new fault** beyond the known lab families:

- No L4-L7 fault: FW, FW_concrete and FW_SGT are valid and the graph instance is applied (measured with the same design on a throwaway tenant).
- Port-down faults (F0546) on leaf ports with nothing connected: not configuration faults.

leaf-a and leaf-b are registered and active, and their ports exist. This simulator nevertheless shows relations to switch objects (static paths, L3Out paths and nodes) as `unformed`, with no fault; relations to policy objects are `formed`. That is the simulator's display, not a missing switch.

A configuration fault on FW, FW_concrete, FW_SGT, DB_EPG or Backup_EPG is a real problem and must be investigated: F0467 on a shadow EPG, for example, means a selector (FW_DB, FW_Backup) or the domain FW_PhyDom is missing from the firewall's vPCs. Do not move the firewall to leaf-a eth1/41: in this lab it is the APIC's own port (measured: F0849 port-configured-for-apic).

### 8.3  Functional tests (with the real firewall and hosts)

These tests need real switches, vCenter with the VDS and the ESXi host for the virtual machines, and the ASA cabled with two LACP port-channels, Po1 to eth1/6 and Po2 to eth1/7 of both leaves, with its interface MACs in the redirect policies (D12). The ASA and BACKUP_VM must use the addresses of Sections 3.3 and 3.4. They reproduce the guide's final verification (Steps 57–61) with this plan's addresses.

| # | On | Command | Expected result |
|---|---|---|---|
| T1 | db | ping 10.0.2.254 | Success (fabric gateway) |
| T2 | db | ping 10.0.2.253 | Fails: the firewall leg is not reachable directly (guide Step 47) |
| T3 | backup | ping 10.0.9.254 | Success (fabric gateway) |
| T4 | asa | ping 10.0.2.254 · ping 10.0.9.254 · ping 10.0.2.1 · ping 10.0.9.1 | Gateways reachable; the VMs not (guide Step 49) |
| T5 | db | curl http://backup · curl -k https://backup | Success, **through the firewall**: the ASA's web_ssh hit counts increase |
| T6 | db | ssh backup · ping backup | Success, **direct**: no session in the ASA's `show conn` (SSH_Subj) |
| T7 | db | telnet backup · ftp backup | Fail: matched by no subject, dropped by the fabric |
| T8 | backup | curl http://db | Fails: Web_Fltr's return direction only is redirected (guide Step 58) |
| T9 | app | ping db · ssh db | Unchanged by this design (guide Step 59): FW_Ct applies only between DB_EPG and Backup_EPG |

### 8.4  Limits of the lab simulator

The demo APIC is a simulator without vCenter. leaf-a, leaf-b and both spines are registered, but no traffic passes through them. It stores and validates every object above and deploys the service graph and the firewall's two vPCs to both leaves; relations to switch objects are shown unformed (Section 8.2). No traffic flows, so Section 8.3 cannot be run in this lab. That is a property of the lab, not of the design or the platform.

## 9  Rollback

- **APIC:** every apply is preceded by a configuration backup, kept as the pipeline artifact apic-backup.json. Restore it with the runbook knowledge/runbooks/ACI-Restore-From-Pre-Apply-Backup.md.
- **Source of truth:** objects added under rule R3 and changes made under C1–C3 are reverted only on an explicit request from the change owner, never automatically. Reverting C3 (`update_l4l7_device` back to virtual) first needs the concrete device removed. Removing the service graph from FW_Ct-subj stops the redirect at once: the web traffic is then permitted directly, without the firewall, because FW_Ct-subj still matches it. Removing the contract from either EPG drops all traffic between the two tiers.

## Appendix A — Object checklist in dependency order

One row per object, in the order of Section 6. Use it for the pre-check of rule R2.

| Object | Type | Key values | Step |
|---|---|---|---|
| leaf-a | Fabric node | 101, pod 1, leaf, TEP-1-101 — shared | 1 |
| leaf-b | Fabric node | 102, pod 1, leaf, TEP-1-102 — shared | 2 |
| leaf-a eth1/3, leaf-b eth1/3 | Fabric ports | enabled | 3 |
| leaf-a and leaf-b eth1/6, eth1/7 | Fabric ports | enabled, firewall vPCs | 4 |
| vCenter_VMM_Pool | VLAN pool | dynamic, 100–199, external | 5 |
| vCenter_VMM | VMM domain | VMware, vCenter_VMM_Pool, no controller | 6 |
| HOST_AAEP → vCenter_VMM | AAEP domain | VMM; Sales_PhyDom kept | 7 |
| LACP_Active | LACP policy | mode active | 8 |
| Enable_CDP | CDP interface policy | admin state enabled — shared | 9 |
| Enable_LLDP | LLDP interface policy | receive and transmit enabled — shared | 10 |
| Leaf101-102_vPC | vPC protection group | ID 100, nodes 101 and 102 | 11 |
| Server_IPG | vPC policy group | HOST_AAEP, system-static-on, Enable_CDP, Enable_LLDP | 12 |
| Leaf101-102_IntProf / Server | Interface profile / selector | 1/3, Server_IPG | 13 |
| Leaf101-102_SwProf | Switch profile | nodes 101–102, Leaf101-102_IntProf | 14 |
| FW_PhyPool | VLAN pool | static, 200–219, external (C4) | 15 |
| FW_PhyDom | Physical domain | FW_PhyPool | 16 |
| FW_AAEP | AAEP | FW_PhyDom | 17 |
| FW_DB_vPC | vPC policy group | FW_AAEP, LACP_Active | 18 |
| FW_Backup_vPC | vPC policy group | FW_AAEP, LACP_Active | 19 |
| Leaf101-102_IntProf / FW_DB | Selector | 1/6, FW_DB_vPC | 20 |
| Leaf101-102_IntProf / FW_Backup | Selector | 1/7, FW_Backup_vPC | 21 |
| sales | Tenant | — shared | 22 |
| Presales_VRF | VRF | — shared | 23 |
| DB_BD | Bridge domain + subnet | 10.0.2.254/24 private — shared | 24 |
| Backup_BD | Bridge domain + subnet | 10.0.9.254/24 private; 10.0.19.254/24 removed (C1) | 25 |
| DB_EPG | EPG | eCommerce_AP, DB_BD, VLAN ID 14 | 26 |
| DB_EPG → vCenter_VMM | Domain association | VMM, Immediate / Immediate | 27 |
| Backup_EPG | EPG | eCommerce_AP, Backup_BD, VLAN ID 15 | 28 |
| Backup_EPG → vCenter_VMM | Domain association | VMM, Immediate / Immediate | 29 |
| FW | L4-L7 device | physical, FW_PhyDom, GoTo, single; db_int, backup_int (C3) | 30 |
| FW_concrete | Concrete device | concrete_db_int on vPC FW_DB_vPC → db_int; concrete_backup_int on vPC FW_Backup_vPC → backup_int | 31 |
| DB_PBR | Redirect policy | 10.0.2.253, 00:50:56:00:00:AA | 32 |
| Backup_PBR | Redirect policy | 10.0.9.253, 00:50:56:00:00:BB | 33 |
| FW_SGT | Service graph template | N1 on FW, routed; db_int / DB_PBR; backup_int / Backup_PBR | 34 |
| Web_Fltr | Filter | http 80; https 443 | 35 |
| Basic_Fltr | Filter | ssh 22; icmp | 36 |
| FW_Ct | Contract | scope Tenant (C2); FW_Ct-subj → Web_Fltr, FW_SGT | 37 |
| DB_EPG → FW_Ct | Consumed contract | — | 38 |
| Backup_EPG → FW_Ct | Provided contract | — | 39 |
| FW_Ct / SSH_Subj | Contract subject | Basic_Fltr, no service graph | 40 |

## Appendix B — Using this document with the platform's AI agent

The platform's AI agent does not interpret the prose of this document. It implements the **change set** written together with it, Configure-PBR-NIP-FW_Physical.changeset.yaml: the same steps as data, each with the exact platform call and the values to check, at the same version as this document. Readers of this document need neither the change set nor any step or item numbers.

In VS Code Copilot Chat, Agent mode, persona Network Platform Operator, in plain words:

| You type | The agent |
|---|---|
| Check the PBR NIP FW_Physical | Compares every step with the source of truth and reports what is already in place, what is missing and what is different. For each change to an existing object (Section 4.4) it asks a yes/no question, and says plainly that C1 removes the subnet and that C3 makes the firewall physical. It writes nothing. |
| Yes, implement it | Creates only what is missing and the changes you approved, in the order of Section 6, reads each one back, and names the pipeline to review. It never approves or cancels a pipeline: deployment stays with the engineer (Section 7). |
| What will it change on the APIC? | Shows the plan of that pipeline, before anyone approves it. |
| Is the APIC as the NIP says? | After the approved apply, checks the table of Section 8.1 against the APIC's read-back, row by row. |
