# Prepare the Multi-Pod Firewall Base — Network Implementation Plan (NIP)

*Cisco ACI · tenant sales · the objects every multi-pod firewall model shares: pod-2 leaves, the firewall's access policies, the IT and web tiers, the service bridge domain and the contract MP_IT-Web_Ct*

|  |  |
|---|---|
| Document | Network Implementation Plan (NIP) |
| Change | The base of the multi-pod firewall demo: everything Models A, B and C have in common, without a firewall |
| Variant | Base layer. A firewall model is deployed on top of it by its own NIP: Configure-MultiPod-FW-NIP-A1 (anycast cluster, one firewall per pod); Models A2, B and C follow. One model at a time. |
| Version / date | 1.1 · 23 December 2026 (revision history: Section 4.5) |
| Prepared by | Network Platform Engineering |
| Reference | ACI Multi-Pod — Anycast PBR to an ASA Cluster (design document v13). Where this document differs from it, this document prevails (Section 4). |
| Implemented through | The Network Platform Engineering Platform: intent in Nautobot, deployment by the GitLab pipeline. No configuration is entered on the APIC by hand. |
| Not in this document | A firewall, its ports, a redirect policy or a service graph (the model NIPs); the Inter-Pod Network and the second pod's spines and TEP pool; the firewalls' own configuration; credentials of any kind |

> **Base only.** After this change the IT clients and the web servers talk directly through the fabric, all traffic permitted by the contract MP_IT-Web_Ct. Its subject Redirect_FW selects SSH, HTTP and HTTPS but carries no service graph yet: a model NIP attaches one, and its reset detaches it again.

## 1  Introduction

### 1.1  Purpose

This document prepares the **multi-pod firewall demo**: the objects that every firewall deployment model of the reference design needs, so that a model (A, B or C) can be deployed, removed and replaced by another without touching them. It adds the second pod's two leaves to the inventory, the firewall's VLAN pool, physical domain and AAEP, the second pod's vPC pair, the IT and web tiers with their bridge domains, the firewall's service bridge domain, and the contract between the tiers.

### 1.2  Scope

**In scope:**

- Fabric inventory: leaf-c (201) and leaf-d (202) in pod 2, planned (no serial, decision D3); leaf-a and leaf-b shared.
- Access policies: VLAN pool MP_FW_PhyPool (static, 220–229), physical domain MP_FW_PhyDom, AAEP MP_FW_AAEP, vPC protection group Leaf201-202_vPC (ID 200, pod 2).
- Tenant networking: bridge domains MP_IT_BD (10.0.30.254/24), MP_WEB_BD (10.0.31.254/24) and the service bridge domain MP_FW_SVC_BD (10.0.20.1/24); the application profile MultiPod_AP with the EPGs MP_IT_EPG and MP_WEB_EPG on the VMM domain vCenter_VMM.
- The contract MP_IT-Web_Ct (scope VRF) with the subjects Permit_Direct (all IP) and Redirect_FW (SSH, HTTP, HTTPS; no service graph), and the filters MP_Any_Flt and MP_Web_Redirect_Flt.

**Out of scope:**

- Any firewall, its ports and policy groups, its cluster or failover link, its redirect policy and service graph: the model NIPs.
- The Inter-Pod Network, pod 2's spines, its TEP pool and the multi-pod fabric setup: this lab's APIC has one pod (Section 8.4).
- The PBR lab's firewall FW and everything of Section 4.3.
- The ACI system tenants common, infra and mgmt.

### 1.3  Starting point

**Nothing in this document is assumed to exist**, except what other labs share (Section 4.3). The source of truth may already hold some of these objects from an earlier run; Section 5 defines how the implementer handles that.

## 2  Design overview

### 2.1  Topology

Two pods: pod 1 with leaf-a and leaf-b (vPC pair Leaf101-102_vPC, the PBR lab's), pod 2 with leaf-c and leaf-d (vPC pair Leaf201-202_vPC, this change). The IT clients (MP_IT_EPG) and the web servers (MP_WEB_EPG) are virtual machines on the VMM domain vCenter_VMM; the fabric is their default gateway in both pods (10.0.30.254 and 10.0.31.254). The firewall's service bridge domain MP_FW_SVC_BD (10.0.20.1/24) is prepared for the model NIPs: the firewall's data interface will live there, never in a server bridge domain.

### 2.2  What a model adds

| Model | Firewalls | Redirect | Deployed by |
|---|---|---|---|
| A1 | ASA cluster, one unit per pod, spanned EtherChannel, one-arm | One anycast destination 10.0.20.10 for the whole cluster | Configure-MultiPod-FW-NIP-A1 |
| A2, B, C | Larger cluster; an active/standby pair per pod; a stretched pair | See the reference design | Later NIPs, on this base |

### 2.3  What is permitted, and what is dropped

Between MP_IT_EPG (consumer) and MP_WEB_EPG (provider) all IP traffic is permitted (Permit_Direct). SSH, HTTP and HTTPS match Redirect_FW as well, which without a service graph also permits them directly. Between these EPGs and any EPG of the other labs nothing is permitted (no contract).

## 3  Addressing, naming and parameters

### 3.1  Fabric nodes

| Node | ID | Pod | Serial | Status |
|---|---|---|---|---|
| leaf-a | 101 | 1 | TEP-1-101 | shared, registered |
| leaf-b | 102 | 1 | TEP-1-102 | shared, registered |
| leaf-c | 201 | 2 | — | planned (D3) |
| leaf-d | 202 | 2 | — | planned (D3) |

### 3.2  Endpoint groups and prefixes

| EPG | Application profile | Bridge domain | Gateway | Domain | VLAN ID (Nautobot) |
|---|---|---|---|---|---|
| MP_IT_EPG | MultiPod_AP | MP_IT_BD | 10.0.30.254/24 | vCenter_VMM | 40 |
| MP_WEB_EPG | MultiPod_AP | MP_WEB_BD | 10.0.31.254/24 | vCenter_VMM | 41 |
| — (service BD) | — | MP_FW_SVC_BD | 10.0.20.1/24 | — | — |

### 3.3  VLAN plan

| VLAN | Use | Pool |
|---|---|---|
| 220 | Firewall data (one-arm), model NIPs | MP_FW_PhyPool, static |
| 228 | Firewall failover link (Models B, C) | MP_FW_PhyPool, static |
| 229 | Firewall cluster control link (Model A) | MP_FW_PhyPool, static |
| 100–199 | VMM (dynamic) | vCenter_VMM_Pool (shared) |

## 4  Design decisions

### 4.1  Deviations from the reference lab guide

| # | The reference design | This design | Reason |
|---|---|---|---|
| D1 | Tenant Sales, VRF Sales_VRF | Tenant **sales**, VRF **Presales_VRF** | The platform's naming policy (lower-case tenants); Presales_VRF is the lab's VRF. |
| D2 | DB_EPG / Backup_EPG in DB_BD (10.0.2.0/24) and Backup_BD (10.0.9.0/24), contract DB-Backup | **MP_IT_EPG** / **MP_WEB_EPG** in their own **MP_IT_BD** (10.0.30.0/24) and **MP_WEB_BD** (10.0.31.0/24), application profile **MultiPod_AP**, contract **MP_IT-Web_Ct** | The PBR lab already redirects DB_EPG ↔ Backup_EPG through FW; separate EPGs, BDs and contract keep the two demos independent. Change-owner decision, 11 December 2026. |
| D3 | Pod 2 with leaves 201 and 202, IPN, spines and TEP pool 10.1.0.0/16 | leaf-c and leaf-d in pod 2, **planned, without serial**; no IPN, no pod-2 spines | This lab's APIC has one pod. Without a serial the pipeline does not register the switches, while the intent (vPC pair, paths) can name pod 2. |
| D4 | FW_VLAN_Pool (vlan-10, vlan-999), Sales_PhyDom, FW_AAEP | **MP_FW_PhyPool** (static 220–229), **MP_FW_PhyDom**, **MP_FW_AAEP** | vlan-10 lies in the lab's Sales_PhyPool and FW_AAEP is the PBR lab's; an own pool, domain and AAEP keep the demos independent and every reset clean. |
| D5 | Names without prefix | Prefix **MP_** on every object of the multi-pod demo | Shows at a glance on the APIC what belongs to the demo. Change-owner decision, 11 December 2026. |
| D6 | MP_IT_EPG and MP_WEB_EPG on vCenter_VMM with resolution immediacy **Immediate** | Resolution immediacy **Pre-provision**, deployment immediacy Immediate | This lab's vCenter_VMM has no vCenter and no hosts. With Immediate an EPG is deployed only on a leaf where the controller reports a host, so both EPGs were deployed on no leaf, and no model's redirect was programmed (measured 23 December 2026). Pre-provision deploys them on every port of the domain's AAEP, HOST_AAEP: on leaf-a and leaf-b the ports of Host_Access_IPG and Server_IPG. On a fabric with a vCenter, Immediate is the usual choice. Change-owner decision, 23 December 2026. |

### 4.2  Design rules

- **No protocol or policy defaults are configured explicitly** (rule R6).
- **The fabric stays the default gateway** of both tiers in both pods.
- **The firewall's address is never in a server bridge domain**: MP_FW_SVC_BD is its only bridge domain (an anycast redirect requires it).
- **One model at a time** on this base.

### 4.3  Coexistence with the other labs

| Lab | Its objects (do not touch) |
|---|---|
| PBR (FW_Physical) | FW, FW_SGT, FW_Ct, DB_PBR, Backup_PBR, Web_Fltr, Basic_Fltr, DB_EPG, Backup_EPG, FW_PhyPool, FW_PhyDom, FW_AAEP, FW_DB_vPC, FW_Backup_vPC, Server_IPG, Leaf101-102_IntProf, Leaf101-102_SwProf |
| Transit routing | OSPF_L3Out, BGP_L3Out, DB_BD's 10.0.3.254/24, FileServices_Ct, ExtL3_Pool, ExtL3Dom, EXTERNAL_SWITCH_AAEP, ExtL3_IPG |
| VRF route leaking | SharedServices_VRF, SharedServices_BD, SharedServices_EPG, Web_EPG, Presales_BD, WebServices_Ct, Sales_PhyPool, Sales_PhyDom, Host_Access_IPG |

**Shared** — created only if missing, never changed: leaf-a, leaf-b, tenant sales, Presales_VRF, vCenter_VMM_Pool and vCenter_VMM.

**Clash check:**

- 10.0.20.0/24, 10.0.30.0/24 and 10.0.31.0/24 overlap no prefix in the tenant (`nip_demo.py check`).
- VLANs 220–229 are in no other pool (Sales_PhyPool 10–30, ExtL3_Pool 51–60, vCenter_VMM_Pool 100–199, FW_PhyPool 200–219).
- vPC ID 200 and nodes 201–202 are used by no other pair (Leaf101-102_vPC is ID 100).
- No leaf port is configured by this NIP. Pre-provision (D6) deploys the two EPGs' VLANs, taken by the APIC from vCenter_VMM_Pool, on the existing ports of HOST_AAEP's policy groups Host_Access_IPG and Server_IPG on leaf-a and leaf-b.

### 4.4  Changes to existing objects

Version 1.0 only added objects. Version 1.1 changes two of this document's own objects where 1.0 is already deployed:

| # | Object | Attribute | From | To | Source |
|---|---|---|---|---|---|
| C1 | MP_IT_EPG on vCenter_VMM (Step 17) | Resolution immediacy | Immediate | Pre-provision | D6 |
| C2 | MP_WEB_EPG on vCenter_VMM (Step 19) | Resolution immediacy | Immediate | Pre-provision | D6 |

### 4.5  Revision history

| Version | Date | Change | Deployed by |
|---|---|---|---|
| 1.0 | 11 December 2026 | First edition. | Pipeline 438 (child 448), 11 December 2026 |
| 1.1 | 23 December 2026 | Steps 17 and 19: resolution immediacy Pre-provision (D6, C1, C2), so that the EPGs and a model's redirect are deployed on the leaves without a vCenter. | Pipeline 793 (child 795), 23 December 2026 |

## 5  Implementation rules

| Rule | Requirement |
|---|---|
| R1 — Through the platform only | Enter every object as intent in the source of truth through the platform. Do not configure the APIC directly. |
| R2 — Verify before configuring | Check every step of Section 6 against the source of truth and mark it Present, Missing or Different. Report and make no change. |
| R3 — Configure only what is missing | After the change owner approves, create only what is Missing, in the order of Section 6, one object at a time, and read each back. |
| R4 — No changes to existing objects | This document changes no existing object except C1 and C2 (Section 4.4), each only after the change owner approves it. Any other difference is reported and left as it is. |
| R5 — Stay in scope | Do not touch the system tenants or any object of Section 4.3. Shared objects are created only if missing. |
| R6 — Defaults stay unset | A setting this document does not give is not written, even with its default value. |
| R7 — Deployment belongs to the engineer | Do not start, retry, approve or cancel a pipeline. |
| R8 — No assumptions | If a value needed for a step is not in this document, ask. |
| R9 — Base before model | A model NIP is implemented only when this base is Present in full. |

## 6  Implementation procedure

| Phase | Objects | Depends on |
|---|---|---|
| 6.1 Fabric inventory | leaf-a, leaf-b (shared), leaf-c, leaf-d | — |
| 6.2 Access policies | MP_FW_PhyPool → MP_FW_PhyDom → MP_FW_AAEP; Leaf201-202_vPC | 6.1 |
| 6.3 Tenant networking and EPGs | sales, Presales_VRF, the VMM domain (shared) → MP_IT_BD, MP_WEB_BD, MP_FW_SVC_BD → MP_IT_EPG, MP_WEB_EPG | — |
| 6.4 Contract | filters → MP_IT-Web_Ct with Permit_Direct → Redirect_FW → EPG bindings | 6.3 |

### 6.1  Fabric inventory

#### Step 1 — Leaf leaf-a (shared)

| Setting | Value |
|---|---|
| Node ID / pod / role / serial | 101 / 1 / leaf / TEP-1-101 |

#### Step 2 — Leaf leaf-b (shared)

| Setting | Value |
|---|---|
| Node ID / pod / role / serial | 102 / 1 / leaf / TEP-1-102 |

#### Step 3 — Leaf leaf-c (pod 2, planned)

| Setting | Value |
|---|---|
| Node ID / pod / role | 201 / 2 / leaf |
| Serial | not set (D3) |

#### Step 4 — Leaf leaf-d (pod 2, planned)

| Setting | Value |
|---|---|
| Node ID / pod / role | 202 / 2 / leaf |
| Serial | not set (D3) |

### 6.2  Access policies of the multi-pod firewall

#### Step 5 — VLAN pool MP_FW_PhyPool

| Setting | Value |
|---|---|
| Allocation | static |
| Range | 220–229, external |

#### Step 6 — Physical domain MP_FW_PhyDom

| Setting | Value |
|---|---|
| VLAN pool | MP_FW_PhyPool |

#### Step 7 — AAEP MP_FW_AAEP

| Setting | Value |
|---|---|
| Domains | MP_FW_PhyDom |

#### Step 8 — vPC protection group Leaf201-202_vPC

| Setting | Value |
|---|---|
| ID | 200 |
| Switches | 201 and 202 (pod 2) |
| vPC domain policy | default |

### 6.3  Tenant networking and EPGs

#### Step 9 — Tenant sales (shared)

#### Step 10 — VRF Presales_VRF (shared)

#### Step 11 — VLAN pool vCenter_VMM_Pool (shared)

| Setting | Value |
|---|---|
| Allocation / range | dynamic / 100–199 |

#### Step 12 — VMM domain vCenter_VMM (shared)

| Setting | Value |
|---|---|
| Vendor / VLAN pool | VMware / vCenter_VMM_Pool |

#### Step 13 — Bridge domain MP_IT_BD

| Setting | Value |
|---|---|
| VRF | Presales_VRF |
| Subnet | 10.0.30.254/24, private |

#### Step 14 — Bridge domain MP_WEB_BD

| Setting | Value |
|---|---|
| VRF | Presales_VRF |
| Subnet | 10.0.31.254/24, private |

#### Step 15 — Service bridge domain MP_FW_SVC_BD

| Setting | Value |
|---|---|
| VRF | Presales_VRF |
| Subnet | 10.0.20.1/24, private (the firewall's gateway) |
| ARP flooding | on |
| IP data-plane learning | off (the firewall's address is shared by several devices) |

#### Step 16 — EPG MP_IT_EPG

| Setting | Value |
|---|---|
| Application profile / bridge domain | MultiPod_AP / MP_IT_BD |

#### Step 17 — MP_IT_EPG on the VMM domain vCenter_VMM

| Setting | Value |
|---|---|
| Resolution / deployment immediacy | Pre-provision / Immediate (D6) |

#### Step 18 — EPG MP_WEB_EPG

| Setting | Value |
|---|---|
| Application profile / bridge domain | MultiPod_AP / MP_WEB_BD |

#### Step 19 — MP_WEB_EPG on the VMM domain vCenter_VMM

| Setting | Value |
|---|---|
| Resolution / deployment immediacy | Pre-provision / Immediate (D6) |

### 6.4  Contract

#### Step 20 — Filter MP_Web_Redirect_Flt

| Entry | Protocol | Destination port |
|---|---|---|
| ssh | tcp | 22 |
| http | tcp | 80 |
| https | tcp | 443 |

#### Step 21 — Filter MP_Any_Flt

| Entry | Ether type |
|---|---|
| ip | ip (all IP traffic) |

#### Step 22 — Contract MP_IT-Web_Ct with the subject Permit_Direct

| Setting | Value |
|---|---|
| Scope | VRF |
| Subject Permit_Direct | MP_Any_Flt, no service graph |

#### Step 23 — Subject Redirect_FW

| Setting | Value |
|---|---|
| Filter | MP_Web_Redirect_Flt |
| Service graph | none (a model NIP attaches one) |

#### Step 24 — MP_IT_EPG consumes MP_IT-Web_Ct

#### Step 25 — MP_WEB_EPG provides MP_IT-Web_Ct

## 7  Deployment (engineer)

Carried out by the engineer, not the AI agent (rule R7). Every write that changes tenant sales starts a pipeline within seconds; fabric-wide writes (Steps 1–8, 11–12) do not. Only the **newest** pipeline carries the complete change.

#### Step 26 — Pre-change checks

- The lab containers are running, and `python platform/workflows/scripts/bootstrap_nautobot.py --verify` prints OK.
- The APIC is reachable.

#### Step 27 — Review and approve the newest pipeline

Review its plan (`review-plan`, the Terraform plan, `ansible-check.txt`, `ansible-prune-plan.txt`). **Expected:** only creations: the pool, domain, AAEP and vPC pair Leaf201-202_vPC (with its pod 2), the three bridge domains, the EPGs, filters and contract. Nothing removed or replaced. Approve its terraform_apply job; cancel that job in older pipelines.

## 8  Verification

### 8.1  Configuration on the APIC

| APIC location | Expected |
|---|---|
| Fabric > Access Policies > Pools > VLAN | MP_FW_PhyPool, static, 220–229 |
| Fabric > Access Policies > Physical and External Domains | MP_FW_PhyDom with MP_FW_PhyPool |
| Fabric > Access Policies > Policies > Global > AAEP | MP_FW_AAEP with MP_FW_PhyDom |
| Fabric > Access Policies > Policies > Switch > Virtual Port Channel default | Leaf201-202_vPC, ID 200, switches 201 and 202 in pod 2 |
| Tenants > sales > Networking > Bridge Domains | MP_FW_SVC_BD (10.0.20.1/24, ARP flooding, IP data-plane learning off), MP_IT_BD (10.0.30.254/24), MP_WEB_BD (10.0.31.254/24) |
| Tenants > sales > Application Profiles > MultiPod_AP | MP_IT_EPG (consumes MP_IT-Web_Ct) and MP_WEB_EPG (provides it), both on vCenter_VMM, resolution Pre-provision, deployment Immediate |
| Tenants > sales > Application Profiles > MultiPod_AP > MP_IT_EPG (and MP_WEB_EPG) > Operational > Configured Access Policies | Deployed on leaf-a and leaf-b, on the ports of Host_Access_IPG and Server_IPG, each EPG on one VLAN of vCenter_VMM_Pool (100–199, chosen by the APIC) |
| Tenants > sales > Contracts > Standard > MP_IT-Web_Ct | Scope VRF; Permit_Direct (MP_Any_Flt) and Redirect_FW (MP_Web_Redirect_Flt), no service graph |

### 8.2  Platform checks

The pipeline's fault comparison shows the faults of a pod that does not exist: **"Both Nodes in VPC Not in Fabric"** (F0749) for Leaf201-202_vPC. Everything else: no new configuration fault.

### 8.3  Functional tests

With real switches and virtual machines: an IT client reaches a web server on any port, through the fabric only. Not runnable in this lab (Section 8.4).

### 8.4  Limits of the lab simulator

The APIC is a single-pod simulator: it stores the pod-2 vPC pair and never deploys it. No traffic flows. There is no vCenter: the two EPGs are on the leaves only because of Pre-provision (D6), and no virtual machine exists, so no endpoint is learned.

## 9  Rollback

- **APIC:** every apply is preceded by a configuration backup (pipeline artifact apic-backup.json); restore with knowledge/runbooks/ACI-Restore-From-Pre-Apply-Backup.md.
- **Source of truth:** the demo reset Prepare-MultiPod-FW-Base-NIP.demo-reset.yaml removes everything this NIP added except leaf-c and leaf-d. Reset the model first.

## Appendix A — Object checklist in dependency order

| Object | Type | Key values | Step |
|---|---|---|---|
| leaf-a, leaf-b | Fabric nodes | 101, 102, pod 1 — shared | 1–2 |
| leaf-c, leaf-d | Fabric nodes | 201, 202, pod 2, no serial | 3–4 |
| MP_FW_PhyPool | VLAN pool | static 220–229 | 5 |
| MP_FW_PhyDom | Physical domain | MP_FW_PhyPool | 6 |
| MP_FW_AAEP | AAEP | MP_FW_PhyDom | 7 |
| Leaf201-202_vPC | vPC protection group | ID 200, 201–202, pod 2 | 8 |
| sales, Presales_VRF, vCenter_VMM_Pool, vCenter_VMM | Shared | — | 9–12 |
| MP_IT_BD, MP_WEB_BD | Bridge domains | 10.0.30.254/24, 10.0.31.254/24 | 13–14 |
| MP_FW_SVC_BD | Bridge domain | 10.0.20.1/24, ARP flooding, no IP learning | 15 |
| MP_IT_EPG, MP_WEB_EPG | EPGs | MultiPod_AP, vCenter_VMM | 16–19 |
| MP_Web_Redirect_Flt, MP_Any_Flt | Filters | ssh/http/https; ip | 20–21 |
| MP_IT-Web_Ct | Contract | VRF; Permit_Direct, Redirect_FW | 22–23 |
| EPG bindings | Consumed / provided | MP_IT_EPG / MP_WEB_EPG | 24–25 |

## Appendix B — Using this document with the platform's AI agent

The agent implements the change set Prepare-MultiPod-FW-Base-NIP.changeset.yaml, never the prose. In VS Code, persona Network Platform Operator:

| You type | The agent |
|---|---|
| Check the multi-pod base NIP | Reports what is Present, Missing or Different. Writes nothing. |
| Yes, implement it | Creates what is missing, in order, reads each back, and names the pipeline to review. |
| Is the APIC as the NIP says? | After the approved apply, checks Section 8.1 against the APIC's read-back. |
