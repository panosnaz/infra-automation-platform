# Demo: the agent implements the PBR NIP (FW_Physical)

A repeatable demo: an engineer hands the platform's AI agent the NIP for policy-based redirect through
a physical firewall, in plain words; the agent checks it against the source of truth, asks for the
three changes to existing objects, implements it, shows the plan, and after the approved apply checks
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

The state before FW_Physical was first implemented: the PBR lab with FW as a **virtual** device
without a concrete device, FW_SGT, the redirect policies, FW_Ct with scope VRF and its one subject,
Backup_BD with the left-over 10.0.19.254/24. Not there: the vPC to the ESXi host, the firewall's
vPCs and access policies, the concrete device, Basic_Fltr, SSH_Subj. The check then shows **15
Missing** and asks **C1** (remove the left-over subnet), **C2** (FW_Ct scope Tenant) and **C3** (FW
physical). The VRF leaking and transit labs are never touched.

Kept at reset, because no tool removes one domain from an AAEP: vCenter_VMM on HOST_AAEP (the check
shows it Present).

## Before each demo: reset (about 30 minutes, before the audience arrives)

From the repository root, on the laptop (needs the MCP key: `MCP_PLATFORM_API_KEY` or
`~/.mcp-platform-vm-key`):

```
mcp-server/.venv/Scripts/python platform/workflows/scripts/nip_demo.py reset docs/Configure-PBR-NIP-FW_Physical.demo-reset.yaml --dry-run
mcp-server/.venv/Scripts/python platform/workflows/scripts/nip_demo.py reset docs/Configure-PBR-NIP-FW_Physical.demo-reset.yaml
```

1. It skips what is already at the starting point, writes the rest through the MCP tools, reads each
   step back and runs the NIP check. It must end with **"At the demo's starting point."** A second
   run writes nothing.
2. The tenant writes started pipelines; the fabric writes did not. When the newest pipeline's plan is
   ready, its `terraform_plan` **stops at the replace check**: turning FW back into a virtual device
   replaces it. Check the list is exactly `aci_l4_l7_device.this["sales/FW"]`,
   `aci_l4_l7_logical_interface.this["sales/FW/backup_int"]`, `aci_l4_l7_logical_interface.this["sales/FW/db_int"]`;
   then run a pipeline (branch `copilot/aci-platform-comparison`) with the CI variable
   `TF_ALLOW_REPLACE` set to those three, comma-separated.
3. Its plan must show only: the FW replacement, the deletions of the concrete device, the vPC chain
   and the firewall's access policies (Terraform), and in `ansible-prune-plan.txt` the selectors
   Server / FW_DB / FW_Backup, Basic_Fltr and SSH_Subj; plus 10.0.19.254/24 and FW_Ct's scope back.
   Anything else: stop. Approve that pipeline's `terraform_apply`; older gates stop by themselves.

The reset's own order matters: FW_Ct and FW_SGT refer to each other, so the reset removes the subject
FW_Ct-subj first (SSH_Subj keeps the contract non-empty). It therefore expects the state FW_Physical
leaves; from another state the first refusal stops it, and the printed lines say which object is in
the way.

## The demo

VS Code, Copilot Chat, a new chat, persona **Network Platform Operator**:

| You type | What the audience sees |
|---|---|
| As a senior Cisco network, Data Center, and ACI engineer, read carefully the PBR NIP FW_Physical, and compare it against Nautobot. Tell me what already exists, what is missing, and which existing settings the NIP would change or remove. Change nothing yet. | 17 in place, 15 missing, 2 not checkable, 2 created automatically, and three yes/no questions: C1 (removes the subnet), C2, C3 (FW becomes physical; Terraform will replace it). |
| Implement it. I approve the three changes. Approver: \<name\> | Creates the missing objects and C1–C3 in order, reads each back, names the newest pipeline. |
| What will it change on the APIC? | 23 added, 5 changed, 3 replaced (FW and its two logical interfaces); the prune removes only 10.0.19.254/24. The plan stops at the replace check. |
| *(run the pipeline with `TF_ALLOW_REPLACE` = the three addresses; approve its `terraform_apply`)* | Backup, prune, Terraform, Ansible apply, then the APIC read-back. |
| Is the APIC as the NIP says? | Section 8.1 row by row: 21 pass. FW physical, graph instance applied, the vPCs up on both leaves. |

Deterministic cross-check at any point:
`mcp-server/.venv/Scripts/python platform/workflows/scripts/nip_demo.py check docs/Configure-PBR-NIP-FW_Physical.changeset.yaml`.

## If something is off

- **"FAILED (read back)" or a refusal in the first reset step:** the tenant is not in the state
  FW_Physical leaves (for example FW_Ct has no SSH_Subj, so FW_Ct-subj is its last subject). Read the
  refusal; fix that one object by hand through the agent, then run the reset again.
- **The FW_Physical pipeline of the demo stops at owner_split or loses a write:** both were fixed on
  2026-11-27 (ADR-020); check the VM runs `9070f21` or later and the MCP server was rebuilt.
- **Never** use leaf-a eth1/41 for anything: in this lab it is the APIC's own port.
