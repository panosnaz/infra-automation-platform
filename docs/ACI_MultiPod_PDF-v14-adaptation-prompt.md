# Prompt: adapt the multi-pod firewall design document (v13 → v14) to the lab implementation

Copy everything below the line into a new Claude conversation and attach `ACI_MultiPod_Anycast_PBR_FW_Cluster-v13.pdf` (73 pages).

---

You are editing a technical design document: **"ACI Multi-Pod — Anycast PBR to an ASA Cluster", version 13** (attached PDF, 73 pages). It describes firewall deployment models for a two-pod Cisco ACI fabric: Models A (stretched ASA cluster with anycast PBR), B (active/standby pair per pod), C (active/standby pair stretched across pods), one-arm and two-arm variants, and Internet perimeter architectures P1–P6.

The design is now being **implemented in a lab through an automation platform** (intent in Nautobot, deployment by a GitLab pipeline). The implementation uses **different object names, addresses, VLANs, ports and EPGs** from v13, and it found **one point where v13 is wrong for APIC 6.2**. Your job is to produce **version 14**: the same document, with every name, address and configuration step matching what the lab configures, and the error corrected. The theory, explanations, figures' meaning, packet walks and decision guidance stay. Only what the lab does differently changes.

## Rules

1. **Change only what the tables below cover.** Keep structure, section numbering, explanations and figure references. Do not rewrite for style.
2. **Apply every rename everywhere**: body text, tables, configuration steps, CLI examples (`show endpoint`, `show coop ...`, ASA config), figure captions, the table of contents, and the references section.
3. **Never invent a value.** Where this prompt says a value is open, write the v13 value followed by **[to confirm]** and list it in the change log. Do not pick a new number yourself.
4. Figures (images) cannot be edited: where a figure shows an old name, keep the figure and add a short note under its caption, e.g. *"In the lab: DB_EPG → MP_IT_EPG, Backup_EPG → MP_WEB_EPG; see Appendix L."*
5. Add **Appendix L — Lab implementation** (Section "Appendix L" below), and a **revision history** row for 14.
6. Deliver: (a) the full v14 document as a Word file (.docx) with the same headings, and (b) a **change log**: one line per change, with section/page, old text, new text. List every **[to confirm]** separately at the end.

## 1. Global renames (all models)

| v13 | v14 (lab) | Note |
|---|---|---|
| Tenant Sales | tenant **sales** | Lower case: the platform's naming policy. |
| Sales_VRF | **Presales_VRF** | The lab's VRF. Where v13 already says Presales_VRF, keep it. |
| DB_EPG (consumer) | **MP_IT_EPG** (consumer) | IT clients. Application profile **MultiPod_AP**. |
| Backup_EPG (provider) | **MP_WEB_EPG** (provider) | Web servers. |
| DB_BD, 10.0.2.0/24, gateway 10.0.2.254 | **MP_IT_BD**, **10.0.30.0/24**, gateway **10.0.30.254** | |
| Backup_BD, 10.0.9.0/24, gateway 10.0.9.254 | **MP_WEB_BD**, **10.0.31.0/24**, gateway **10.0.31.254** | |
| DB-01 10.0.2.1, DB-02 10.0.2.2 | **IT-01 10.0.30.1**, **IT-02 10.0.30.2** | Example hosts. |
| BK-01 10.0.9.1, BK-02 10.0.9.2 | **WEB-01 10.0.31.1**, **WEB-02 10.0.31.2** | Example hosts. |
| Contract DB-Backup (scope VRF) | **MP_IT-Web_Ct** (scope VRF) | Consumer MP_IT_EPG, provider MP_WEB_EPG. |
| Subjects Redirect_FW, Permit_Direct | **Redirect_FW**, **Permit_Direct** (unchanged) | Permit_Direct uses filter **MP_Any_Flt** (all IP). |
| Filter FW_Redirect_Flt (tcp 80, 443, 22) | **MP_Web_Redirect_Flt** (tcp 22, 80, 443) | Same ports. |
| FW_SVC_BD 10.0.20.0/24, gateway 10.0.20.1 | **MP_FW_SVC_BD**, same addresses | ARP flooding on, IP data-plane learning off (unchanged). |
| FW_CCL_BD / FW_CCL_EPG, vlan-999 | **MP_FW_CCL_BD** / **MP_FW_CCL_EPG**, **vlan-229** | Layer 2 only. 192.168.255.0/24 unchanged. |
| FW_FOL_BD / FW_FOL_EPG, vlan-998 | **MP_FW_FOL_BD** / **MP_FW_FOL_EPG**, **vlan-228** | Models B, C. 192.168.254.0/30 unchanged. |
| FW_VLAN_Pool (vlan-10, vlan-999) | **MP_FW_PhyPool**, static, **220–229** | |
| Sales_PhyDom (firewall domain) | **MP_FW_PhyDom** | |
| FW_AAEP | **MP_FW_AAEP** | |
| Firewall data VLAN vlan-10 | **vlan-220** | Cluster interface FW_OneArm keeps its name. |
| L4-L7 device FW | **MP_FW** | The lab's existing single-pod firewall is called FW; the multi-pod one is a separate device. |
| PBR policy FW_PBR | **MP_FW_PBR** | |
| Service graph FW_PBR_SGT | **MP_FW_PBR_SGT** | Node **N1**, firewall routed. |
| Concrete devices FW-DC1, FW-DC2 | unchanged | |
| Concrete interfaces FW_concrete-DC1-Data / -DC2-Data | **FW-DC1-Data** / **FW-DC2-Data** | |
| Leaf-101/102, Leaf-201/202 | **leaf-a (101), leaf-b (102)** in pod 1; **leaf-c (201), leaf-d (202)** in pod 2 | Node IDs unchanged. |
| vPC protection groups 101-102, 201-202 | **Leaf101-102_vPC (ID 100)**, **Leaf201-202_vPC (ID 200)** | |
| Firewall data ports eth1/3 | **eth1/20** (all four leaves) | eth1/3 is the ESXi host's port in the lab. |
| Firewall CCL ports eth1/4 | **eth1/21** (all four leaves) | |
| vPC policy groups FW_DATA_Pod1_vPC, FW_DATA_Pod2_vPC, FW_CCL_DC1_vPC, FW_CCL_DC2_vPC | **MP_FW_DATA_Pod1_vPC**, **MP_FW_DATA_Pod2_vPC**, **MP_FW_CCL_DC1_vPC**, **MP_FW_CCL_DC2_vPC** | AAEP MP_FW_AAEP, port-channel policy LACP_Active. |
| Interface profiles Leaf101-102_IntProf, Leaf201-202_IntProf (firewall selectors) | **MP_A1_Pod1_IntProf** / **MP_A1_Pod1_SwProf** (nodes 101–102) and **MP_A1_Pod2_IntProf** / **MP_A1_Pod2_SwProf** (nodes 201–202), selectors **MP_FW_Data** (1/20) and **MP_FW_CCL** (1/21) | Each model has its own profiles, so that removing a model removes exactly its ports. |
| Servers on static ports (eth1/10, eth1/11, DB01_vPC, Server_IPG) | Servers are **virtual machines** on the VMM domain **vCenter_VMM** (Immediate / Immediate); no static server ports | Rewrite the server-attachment sentences accordingly. |
| pcTag values (e.g. 32771, 49153) | write "pcTag (assigned by the APIC)" | The numbers are dynamic. |

**Naming rule** (state it once in Section 1 and in Appendix L): every object of the multi-pod demo carries the prefix **MP_**, except the cluster interface FW_OneArm, the concrete devices FW-DC1/FW-DC2, the subjects and the fabric's shared objects.

## 2. Model A: the correction (mandatory)

v13 Model A **Phase 3** configures IP SLA **FW_SLA** and health group **FW_HG** on the anycast destination. **APIC 6.2 refuses this.** Measured on APIC 6.2(1g): posting either relation on a redirect policy with Anycast Endpoint enabled returns HTTP 400 — "IPSLA tracking and Anycast is not supported" and "Health Group / IPSLA tracking is not supported with Anycast". Cisco's guidance agrees ("Cisco APIC and Anycast Services": the anycast PBR node uses no IP SLA tracking, no health group and no pod-aware redirection, and its bridge domain must not be the consumer or provider BD).

Rewrite Model A Phase 3 as:

1. **No IP SLA policy and no health group** for Model A. Explain why in two or three sentences, with the reference.
2. PBR policy **MP_FW_PBR** (L3): Anycast Endpoint **enabled**, pod-aware **off**, threshold **disabled**. (Without IP SLA tracking the APIC never marks the anycast destination down, so a threshold would never act; remove any v13 threshold setting from Model A.)
3. One destination only: **10.0.20.10 / 00:50:56:AA:00:10**, with **no health group**.

Then go through **every** Model A section that relies on IP SLA (failure analysis, verification commands such as `show ip sla`, "IP SLA marks the destination down", comparison tables with Models B and C) and correct it: for Model A, failure handling relies on the ASA cluster itself (cluster control link, spanned EtherChannel / LACP) and on the fabric's endpoint learning, not on PBR tracking. **Do not invent new behaviour**: where v13's Model A failure analysis depended on IP SLA and you cannot state the replacement behaviour from the document itself, write what v13 said, mark it **[to confirm: no IP SLA with anycast]**, and list it in the change log. Models B and C **keep** IP SLA and their health groups (anycast is off for them).

## 3. Model A as configured in the lab (A1: one cluster unit per pod, one-arm)

Make the Model A configuration procedure match exactly:

| Phase | Lab configuration |
|---|---|
| Access policies | MP_FW_PhyPool static 220–229 → MP_FW_PhyDom → MP_FW_AAEP; LACP_Active; vPC pairs Leaf101-102_vPC (ID 100) and Leaf201-202_vPC (ID 200); policy groups MP_FW_DATA_Pod1_vPC, MP_FW_DATA_Pod2_vPC, MP_FW_CCL_DC1_vPC, MP_FW_CCL_DC2_vPC; profiles MP_A1_Pod1_IntProf/SwProf and MP_A1_Pod2_IntProf/SwProf with MP_FW_Data 1/20 and MP_FW_CCL 1/21. CDP/LLDP not set on the firewall policy groups. |
| Tenant networking | MP_FW_SVC_BD (Presales_VRF, 10.0.20.1/24, ARP flooding, IP data-plane learning off); MP_FW_CCL_BD (Layer 2 only: no subnet, unicast routing off, L2 unknown unicast flood, ARP flooding); MP_FW_CCL_EPG (MultiPod_AP, MP_FW_PhyDom, static paths: pod 1 vPC MP_FW_CCL_DC1_vPC and pod 2 vPC MP_FW_CCL_DC2_vPC, both vlan-229); MP_IT_BD/MP_IT_EPG and MP_WEB_BD/MP_WEB_EPG on vCenter_VMM. |
| PBR policy | Section 2 above. |
| L4-L7 device | MP_FW: physical, unmanaged, firewall, GoTo, single context, domain MP_FW_PhyDom. Concrete devices FW-DC1 (FW-DC1-Data on pod 1 vPC 101–102, MP_FW_DATA_Pod1_vPC) and FW-DC2 (FW-DC2-Data on pod 2 vPC 201–202, MP_FW_DATA_Pod2_vPC). Cluster interface FW_OneArm, vlan-220, listing both. |
| Service graph | MP_FW_PBR_SGT: one node N1 on MP_FW, firewall routed, redirect. Consumer and provider connectors: FW_OneArm, bridge domain MP_FW_SVC_BD, redirect policy MP_FW_PBR. |
| Contract | MP_IT-Web_Ct (scope VRF): subject **Permit_Direct** (MP_Any_Flt, no graph) and subject **Redirect_FW** (MP_Web_Redirect_Flt, service graph MP_FW_PBR_SGT). MP_IT_EPG consumes, MP_WEB_EPG provides. |
| ASA | Data interface Po10.220 (was Po10.10), 10.0.20.10, MAC 0050.56aa.0010, gateway 10.0.20.1; CCL on VLAN 229 (was 999). Update the ASA configuration examples accordingly. |

## 4. Models B and C, two-arm, and the perimeter (P1–P6)

These are **not configured in the lab yet**. Apply the global renames of Section 1 everywhere in them. Then:

- **Models B and C**: keep their addresses (10.0.20.11/.12 standby .21/.22; Model C 10.0.20.10 standby .20), virtual MACs, IP SLA and health groups HG_Pod1 / HG_Pod2. Rename FW_FOL_* as in Section 1. Policy groups and concrete devices: apply the MP_ prefix (e.g. FW_A_vPC → MP_FW_A_vPC, FW-P1-A unchanged) and mark them **[to confirm]**. Their ports: write "eth1/20 (data), eth1/22 (failover link) [to confirm]".
- **Two-arm**: FW_IN_BD → MP_FW_SVC_BD (inside, 10.0.20.0/24, vlan-220); FW_OUT_BD → **MP_FW_OUT_BD**, 10.0.21.0/24, **vlan-221 [to confirm]**; FW_PBR_IN / FW_PBR_OUT → **MP_FW_PBR_IN** / **MP_FW_PBR_OUT [to confirm]**.
- **Perimeter (Section 13.3, P1–P6)**: **address clash.** v13 gives PERIM_SVC_BD **10.0.30.254/24** and destinations **10.0.30.11/.12**; in the lab 10.0.30.0/24 is now MP_IT_BD. Keep the v13 values but mark every one **[to confirm: clashes with MP_IT_BD 10.0.30.0/24]**. Also mark **[to confirm]**: vlan-30 (inside the lab's Sales_PhyPool 10–30), INET_L3Out vlan-230 and vlan-241, the perimeter object prefix (PERIM_ as in v13, or MP_PERIM_), and the protected tier (v13 leaks 10.0.2.0/24 = DB_BD; in the lab the multi-pod tiers are 10.0.30.0/24 and 10.0.31.0/24). Internet_VRF does not exist in the lab yet: keep it as designed.
- The perimeter firewall will be a **separate device** from MP_FW (decision of 11 December 2026): say so where v13 implies one firewall serves both roles.

## 5. Appendix L — Lab implementation (new)

Add an appendix with:

1. **The lab**: a single-pod ACI simulator (APIC 6.2). It stores and validates the pod-2 objects (leaf-c/leaf-d have no serial: planned, not commissioned) but deploys nothing to pod 2, and no traffic flows. Expected APIC faults from the missing pod: F1298 "Node Cannot Deploy EPG, Node belongs to different POD", F0699/F1299 "Node Not Leaf For Infra Policies" on nodes 201–202, F0749 "Both Nodes in VPC Not in Fabric". No IPN, no pod-2 spines or TEP pool in the lab.
2. **How the models are deployed**: as two layers, each a Network Implementation Plan with a change set and a reset: the **Base** (shared by A, B and C: pod-2 leaves, MP_FW_PhyPool/PhyDom/AAEP, Leaf201-202_vPC, MP_IT/MP_WEB BDs and EPGs, MP_FW_SVC_BD, MP_IT-Web_Ct with Redirect_FW without a graph), and one **model** on top (A1 today). Resetting a model returns to the Base; resetting the Base returns to the lab without the demo. One model at a time.
3. **The rename table** of Section 1 (old → new), as the reader's map between the theory chapters and the lab.
4. **Coexistence**: the lab also runs a single-pod PBR demo (firewall FW, DB_EPG/Backup_EPG, contract FW_Ct) and transit-routing and VRF-leaking demos; the multi-pod demo shares only tenant sales, Presales_VRF, leaf-a/leaf-b, LACP_Active, Leaf101-102_vPC and the VMM domain vCenter_VMM.

## 6. Revision history row

| 14 | 11 December 2026 | Adapted to the lab implementation: object names (MP_ prefix), IT/Web tiers (10.0.30.0/24, 10.0.31.0/24), VLANs 220–229, ports eth1/20–21, VMM-attached servers. Model A Phase 3 corrected: no IP SLA, health group or threshold with anycast (IP SLA and health group refused by APIC 6.2; a threshold never acts without tracking). Appendix L added. |

Before you start, list any place where these instructions are ambiguous or contradict the document, and ask. Then produce the v14 document and the change log.
