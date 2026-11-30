# Demo: the agent implements the PBR NIP (FW_Physical)

A repeatable demo: an engineer hands the platform's AI agent the NIP for policy-based redirect through
a physical firewall, in plain words; the agent checks it against the source of truth, asks for the
objects it finds missing, implements them, shows the plan, and after the approved apply checks
the APIC against the NIP's verification table.

- **NIP:** [`docs/Configure-PBR-NIP-FW_Physical.md`](../../docs/Configure-PBR-NIP-FW_Physical.md)
  (Word and PDF next to it), version 1.2. The variant with the guide's virtual ASAv is
  `Configure-PBR-NIP-FW_Virtual`; this demo uses FW_Physical.
- **What the agent implements:** its change set,
  [`docs/Configure-PBR-NIP-FW_Physical.changeset.yaml`](../../docs/Configure-PBR-NIP-FW_Physical.changeset.yaml).
- **Starting point, and how to return to it:**
  [`docs/Configure-PBR-NIP-FW_Physical.demo-reset.yaml`](../../docs/Configure-PBR-NIP-FW_Physical.demo-reset.yaml).
- **Tool:** [`platform/workflows/scripts/nip_demo.py`](../../platform/workflows/scripts/nip_demo.py) (`check`, `reset`).

## The starting point

The PBR lab **without its L4-L7 service**: no firewall FW, no service graph FW_SGT, no redirect
policies, no contract FW_Ct, no Basic_Fltr; none of the vPC chain to the ESXi host and none of the
firewall's vPCs and access policies. Kept: the VMM pool and domain, DB_BD and Backup_BD, DB_EPG and
Backup_EPG with their VMM domain, Web_Fltr. Backup_BD has only 10.0.9.254/24 (no left-over
10.0.19.254/24). The check then shows **20 Missing** and asks **no question**: C1 is already done,
and C2 and C3 change objects that do not exist yet, so FW_Ct is created with scope Tenant and FW
directly as a physical device. The VRF leaking and transit labs are never touched.

Kept at reset, because no tool removes one domain from an AAEP: vCenter_VMM on HOST_AAEP (the check
shows it Present).

## Before each demo: reset (about 20 minutes, before the audience arrives)

From the repository root, on the laptop (needs the MCP key: `MCP_PLATFORM_API_KEY` or
`~/.mcp-platform-vm-key`):

```
mcp-server/.venv/Scripts/python platform/workflows/scripts/nip_demo.py reset docs/Configure-PBR-NIP-FW_Physical.demo-reset.yaml --dry-run
mcp-server/.venv/Scripts/python platform/workflows/scripts/nip_demo.py reset docs/Configure-PBR-NIP-FW_Physical.demo-reset.yaml
```

1. It skips what is already at the starting point, writes the rest through the MCP tools, reads each
   step back and runs the NIP check. It must end with **"At the demo's starting point."** A second
   run writes nothing.
2. The tenant writes started pipelines; the fabric writes did not. Review the newest pipeline's plan:
   it must only **delete** (Terraform: FW and its concrete device, FW_SGT and its contexts and
   connections, DB_PBR, Backup_PBR, the vPC pair, Server_IPG, FW_DB_vPC, FW_Backup_vPC, LACP_Active,
   the profiles Leaf101-102_IntProf / _SwProf, FW_AAEP, FW_PhyDom, FW_PhyPool; Ansible prune: FW_Ct
   and its subjects, Basic_Fltr, the selectors Server / FW_DB / FW_Backup). Nothing replaced, nothing
   added, nothing of the other labs. Anything else: stop. Enable_CDP and Enable_LLDP stay: Server_IPG
   selects them (NIP 1.4), but they are shared with the VRF route-leaking and transit labs. Redeploying
   FW_Physical after the reset recreates FW_DB_vPC and FW_Backup_vPC with their CDP and LLDP policy
   set explicitly to `default` (until then the APIC GUI shows those two fields empty).
3. Approve that pipeline's `terraform_apply`; older gates stop by themselves.

The reset's own order matters: FW_Ct and FW_SGT refer to each other, so the reset removes the subject
FW_Ct-subj first (SSH_Subj keeps the contract non-empty). It therefore expects the state FW_Physical
leaves; from another state the first refusal stops it, and the printed lines say which object is in
the way.

## The demo

VS Code, Copilot Chat, a new chat, persona **Network Platform Operator**:

| You type | What the audience sees |
|---|---|
| As a senior Cisco network, Data Center, and ACI engineer, read carefully the PBR NIP FW_Physical, and compare it against Nautobot. Tell me what already exists, what is missing, and which existing settings the NIP would change or remove. Change nothing yet. | 14 in place, 20 missing, 2 not checkable, 2 created automatically; no change to an existing object to ask (C1 already done). |
| Implement it. | Creates the 20 missing objects (the vPCs, the firewall's access policies, FW as a physical device with its concrete device on the two vPCs, the redirect policies, FW_SGT, Basic_Fltr, FW_Ct with scope Tenant, SSH_Subj) in order; reads each back; names the newest pipeline. |
| What will it change on the APIC? | Only creations: nothing replaced, nothing removed. |
| *(approve that pipeline's `terraform_apply`)* | Backup, prune, Terraform, Ansible apply, then the APIC read-back. |
| Is the APIC as the NIP says? | Section 8.1 row by row: FW physical, graph instance applied, the vPCs up on both leaves. |

Deterministic cross-check at any point:
`mcp-server/.venv/Scripts/python platform/workflows/scripts/nip_demo.py check docs/Configure-PBR-NIP-FW_Physical.changeset.yaml`.

## If something is off

- **"FAILED (read back)" or a refusal in the first reset step:** the tenant is not in the state
  FW_Physical leaves (for example FW_Ct has no SSH_Subj, so FW_Ct-subj is its last subject). Read the
  refusal; fix that one object by hand through the agent, then run the reset again.
- **The FW_Physical pipeline of the demo stops at owner_split or loses a write:** both were fixed on
  2026-11-27 (ADR-020); check the VM runs `9070f21` or later and the MCP server was rebuilt.
- **Never** use leaf-a eth1/41 for anything: in this lab it is the APIC's own port.
