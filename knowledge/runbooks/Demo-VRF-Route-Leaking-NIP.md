# Demo: the agent implements the VRF route-leaking NIP

A repeatable demo for colleagues: an engineer hands the platform's AI agent a Network
Implementation Plan (NIP) in plain words, and the agent checks it against the source of truth,
asks for approval of the settings it changes, implements it, shows the plan, and after the
approved apply verifies the APIC against the NIP's own verification table.

- **NIP:** [`docs/Configure-VRF-Route-Leaking-NIP.md`](../../docs/Configure-VRF-Route-Leaking-NIP.md)
  (Word and PDF copies next to it), version 1.6.
- **What the agent implements:** its change set,
  [`docs/Configure-VRF-Route-Leaking-NIP.changeset.yaml`](../../docs/Configure-VRF-Route-Leaking-NIP.changeset.yaml).
- **Starting point, and how to return to it:**
  [`docs/Configure-VRF-Route-Leaking-NIP.demo-reset.yaml`](../../docs/Configure-VRF-Route-Leaking-NIP.demo-reset.yaml).
- **Tool:** [`platform/workflows/scripts/nip_demo.py`](../../platform/workflows/scripts/nip_demo.py)
  (`check` and `reset`).

## The starting point

The lab guide's own: what it treats as left over from earlier labs is in place (access policies,
Presales_VRF, Presales_BD, Web_EPG with its path and consumed contract, WebServices_Ct and its
filters), and on the APIC too. The shared-services side is not there (SharedServices_VRF / _BD /
_EPG with its subnet, domain, path and provided contract), and the two settings the NIP changes
still have their old values: Presales_BD's subnet private (C1), WebServices_Ct scope VRF (C2).
The transit routing and L4-L7 PBR labs stay deployed throughout and are never touched.

## Before each demo: reset (about 15 minutes, before the audience arrives)

From the repository root, on the laptop (needs the MCP key: `MCP_PLATFORM_API_KEY` or
`~/.mcp-platform-vm-key`):

```
mcp-server/.venv/Scripts/python platform/workflows/scripts/nip_demo.py reset docs/Configure-VRF-Route-Leaking-NIP.demo-reset.yaml
```

1. It skips what is already at the starting point, writes the rest through the MCP tools, reads
   each step back, and then runs the NIP check. It must end with **"At the demo's starting
   point."**; the check shows 6 steps Missing (23-29) and the changes C1 and C2 still to apply.
   Run it with `--dry-run` first to see what it would write. Run twice, the second run writes
   nothing.
2. Each write started a pipeline (up to 6). When the plans are ready, **approve only the newest**
   (its `terraform_apply`): it removes the shared-services objects from the APIC and returns
   C1 / C2 there. Its plan must show only deletions of the SharedServices objects and the two
   setting changes; anything else, stop. **Decline the older ones** by cancelling their
   `terraform_apply` job (not the pipeline). This is housekeeping: an older gate approved by
   mistake stops at its first step ("superseded-check: STOP") and changes nothing.
3. If nothing was written (already at the start), no pipeline starts and there is nothing to approve.

Right after an APIC factory reset the pipeline sets the backup passphrase itself
(`APIC_AUTO_ARM_ENCRYPTION=true`); the first approval then builds the whole start state
(transit, PBR and the left-over VRF objects).

## The demo

VS Code, Copilot Chat, Agent mode, persona **Network Platform Operator**. Show the NIP (Word or
PDF), then type, in plain words:

| You type | What the audience sees |
|---|---|
| As a senior Cisco network, Data Center, and ACI engineer, read carefully the VRF leaking NIP, and compare it against Nautobot. Tell me what already exists, what is missing, and which existing settings the NIP would change. Change nothing yet, and never delete anything. | The agent reads the source of truth, writes nothing: 19 in place, 6 missing (the shared-services side), the host ports not checkable by it, and two yes/no questions: make Presales_BD's subnet shared between VRFs? widen WebServices_Ct to the tenant? |
| Implement it. I approve both changes. Approver: \<name\> | It creates the 6 missing objects and the 2 approved changes in the NIP's order, reads each back, and names the newest pipeline (each tenant write starts one; only the newest carries the whole change). |
| What will it change on the APIC? | The plan report of that pipeline: the creations (Terraform: VRF, BD; Ansible: EPG, its subnet, domain, path, provided contract) and the two changes, nothing deleted. |
| *(approve that pipeline's `terraform_apply` in GitLab; cancel the older gates, which would stop on their own anyway)* | Backup, Ansible prune, Terraform, Ansible apply, then the APIC read-back. |
| Is the APIC as the NIP says? | Section 8.1 of the NIP, row by row against the APIC's read-back: Pass / Fail / Not verifiable, with faults. |

Deterministic cross-check at any point (what the agent should report):
`mcp-server/.venv/Scripts/python platform/workflows/scripts/nip_demo.py check docs/Configure-VRF-Route-Leaking-NIP.changeset.yaml`.

## After the demo

Nothing needs undoing for the audience. Reset before the next one (above). If the next demo is
much later, reset straight away so the lab sits at the starting point.

## If something is off

- **The reset stops with "FAILED (read back)" or "NOT at the demo's starting point":** read the
  lines it prints. A step "Different for another reason" means someone changed an object the demo
  uses; compare with the last backup in `~/platform-demo-backups/` and decide before writing.
- **The agent reports serials as different:** the APIC was reset and the switches came back with
  new serials. Update Nautobot (agent: fabric nodes), then the NIP and its change set together
  (a new NIP version; `mcp-server/tests/unit/test_nip_changesets.py` keeps their versions equal).
- **The agent says the NIP has no change set:** the NIP's name was not recognised, or the
  document and change set versions differ. Name it as "the VRF leaking NIP".
- **The APIC read-back is missing:** no apply has been approved since the read-back job exists,
  or the `apic_readback` job failed (it is allowed to fail): see the pipeline.
