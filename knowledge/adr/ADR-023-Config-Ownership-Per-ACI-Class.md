---
type: adr
domain: aci
status: accepted
tags: [ownership, terraform, ansible, day-2, drift]
owner: platform-engineering-team
last_updated: 2026-11-12
---

# ADR-023 — One Owner per ACI Class: Terraform Foundation, Ansible Leaves

**Status:** Accepted by the platform owner and adopted in the lab on 2026-11-12. The ACI pipeline
is wired by owner, and the leaf classes of tenant `sales` were moved out of the Terraform state
`cisco_aci-lab` (pipelines 96 and 98, verified by 99).

**Date:** 2026-11-12

**Related:** ADR-001 (Nautobot is the source of truth), ADR-003 (Ansible's role; this ADR widens
it for the classes listed here), ADR-018, ADR-019, ADR-020.

---

## Context

Every ACI object is written by Terraform today. The platform's users also want Day-2 changes
(static paths, EPGs, subnets, contracts, L3Out routing) applied by Ansible, and people will keep
making some changes in the APIC GUI.

Two trials preceded this decision:

- **2026-11-07, Ansible for Day-2 on objects Terraform also manages:** Terraform could not see
  Ansible's work; adopted objects showed as "will be created"; GUI edits were mislabelled.
- **2026-11-10, shared objects with a Terraform sync step after each Ansible run (five runs):** it
  worked, but only with six tolerated import artifacts of provider 2.20.0 and "adoption by create"
  for two resource types that cannot be imported safely. Each provider upgrade could change that
  list, and Terraform still ran after every change.

A separate risk applies to anything in a Terraform state: when the state and the APIC disagree
(provider or APIC upgrade, a value the APIC rewrites, a GUI edit), the next plan either reverts
the setting or **replaces** the object. In ACI a replace deletes every child. This was measured
here: an imported `aci_match_rule` was planned for replacement only because of how its state was
written.

## Decision

**Each ACI class has exactly one writer, for the object's whole life.** The table lives in code:
[`platform/ansible/aci/executor/ownership.py`](../../platform/ansible/aci/executor/ownership.py).

| Owner | Classes |
|---|---|
| **Terraform** | Tenant, VRF and its policy relations, vzAny (preferred group), VRF route leaks, bridge domain and its attributes, BGP / OSPF timers, route-tag, ND and DPP policies, L4-L7 devices, service graphs and PBR, VLAN pools, domains, AEPs, interface policies, policy groups, interface and switch profiles, vPC domains, everything under fabric, management and AAA |
| **Ansible** | BD subnets, the BD's link to an L3Out, application profiles, EPGs with their domain, static-path and contract bindings and subnets, filters and entries, contracts, subjects and their filters and service graph, vzAny's contract bindings, the whole L3Out subtree (external EPGs, subnets, node and interface profiles, interfaces, static routes, BGP peers, OSPF, route control), the tenant policies only L3Outs use (OSPF interface policy, match rules), interface selectors and port blocks |

Rules that decide a class:

1. Ownership flows downwards: a Terraform object may contain Ansible children, never the reverse.
2. References point to Terraform or stay inside Ansible.
3. A relation held as an attribute of a Terraform resource is Terraform's, unless the resource
   leaves it undeclared.
4. Ansible owns a class only where `cisco.aci` (3.0.0) or `aci_rest` covers it.
5. One owner for life: Day-0 and Day-2 alike.

**How Ansible runs.** Every run applies the **full declared set** of its classes for one customer.
Each `cisco.aci` task reads the object and writes only when it differs, so an unchanged object
costs a read. There is no delta and no "last deployed" file. Deletions are a separate step, the
**prune**: an object of a prunable class, inside the customer's scope, labelled
`orchestrator:ansible`, that the YAML no longer declares, is deleted. The label is the memory.
The prune never touches an unlabelled object, never leaves the scope, and refuses an empty input.

**Hand-made objects** (no label) are reported as *foreign* and never deleted. A GUI change is never
copied into Nautobot silently; a person may approve it and enter it through the MCP tools
(ADR-001's "reported, never silently imported").

**Pipeline order:** generate → split by owner → Terraform plan and Ansible dry run with prune plan
→ one approval → prune → Terraform apply → Ansible apply → fault check.

## Approved adoption of a hand-made change (built 2026-11-12)

Intent still flows one way. A change made in the APIC GUI is undone by the next approved run unless
a person decides to keep it; this is that decision, made through the platform instead of by
retyping the change in Nautobot.

1. **Detect.** The read-only `ansible_owner_plan` job writes `gui-changes.json` and
   `gui-changes.txt` ([`drift.py`](../../platform/ansible/aci/executor/drift.py)): objects **added**
   on the APIC (the prune plan's foreign list), settings **changed** (the dry run returns the
   object as it is and what it would send), objects **deleted** (declared, not on the APIC).
2. **Decide which side changed.** A difference alone cannot say. The APIC audit log (`aaaModLR`)
   does: a changed setting is hand-made only when its newest audit record changed it **away from
   Nautobot's value**; a missing object only when its newest record is a deletion. Otherwise it is
   intent the run has not applied yet, or unknown, and is listed but never offered.
3. **Propose.** For the classes an MCP tool covers, the report names the tool call that would keep
   the change. Today:

   | Hand-made change | Adopted with |
   |---|---|
   | BD subnet added / deleted | `add_bridge_domain_subnet` / `remove_bridge_domain_subnet` |
   | EPG contract binding added / deleted | `bind_epg_contract` / `unbind_epg_contract` |
   | EPG domain binding added / deleted | `bind_epg_domain` / `unbind_epg_domain` |
   | EPG static path on one port added / deleted | `create_static_path_binding` / `unbind_epg_static_path` |
   | EPG description or preferred-group membership changed | `update_epg` |
   | EPG added | `create_epg`; **the approver supplies the VLAN ID** (Nautobot stores an EPG as a VLAN record, the APIC's EPG has no VLAN ID) |
   | EPG deleted | `delete_tenant_object` |
   | Filter added, with its entries, in one call | `create_filter` |
   | Entry added to an existing filter | `create_filter_entry` |
   | Subject added to an existing contract | `create_contract_subject` |
   | Filter or contract deleted | `delete_tenant_object` |
   | **Whole contract added** (two-way subjects, filters already in Nautobot) | several ordered steps under one approval: `create_contract`, then `create_contract_subject` for every subject the APIC holds, then `delete_contract_subject` for the `<name>-subj` subject `create_contract` always makes (unless the APIC has a subject of that name) |
   | External-EPG subnet added / scope changed / deleted | `add_external_epg_subnet` / `set_external_epg_subnet_scope` / `remove_external_epg_subnet` |
   | **Whole L3Out added** (BGP, OSPF or no protocol; single-port interfaces; see [the scope](../architecture/ACI-L3Out-Adoption-Scope.md)) | one `create_whole_l3out` call: one Nautobot write, one pipeline. The approver may name each BGP peer's password reference (`bgp_password_refs`); the APIC never shows a password |
   | One filter entry deleted | `delete_filter_entry` (not the filter's last entry) |
   | One filter entry edited | `create_filter_entry` with the entry as the APIC holds it (replaces in place) |
   | One subject deleted | `delete_contract_subject` (not the contract's last subject) |
   | One subject edited (two-way) | `create_contract_subject` with the subject as the APIC holds it (replaces in place), its service graph stated explicitly -- `''` when the APIC has none -- since 2026-12-08 |

   Reported with the reason, not offered: anything the Ansible executor could not then run
   (port-channel, vPC and FEX static paths; entries with several TCP flags or DSCP; a subject with a
   target DSCP), because adopting it would stop every later pipeline. A hand-made L3Out is
   adopted whole or not at all, like a contract: any object, setting (other than its APIC default)
   or reference Nautobot cannot hold, or anything the executor would refuse, refuses all of it
   with the first reason. A hand-made contract is adopted whole or not at
   all: one subject that cannot be adopted (one-way, service graph, target DSCP, a filter that is
   not in Nautobot, a subject the report does not list as hand-made) refuses the whole contract and
   says why; its subjects are never offered one by one. A hand-made object inside a hand-made EPG
   names the adoption that must come first.
4. **Approve and write.** `list_gui_changes` shows the report; `adopt_gui_change` takes one
   difference id, the pipeline it came from and **the approver's name**, and calls exactly the
   proposed tool. It refuses a report-only difference, a newer pipeline, an already applied
   pipeline, a tool outside its fixed list of twenty-one, a VLAN ID where none is needed (or none
   where one is), and arguments that do not pass that tool's schema:
   the report is a pipeline artifact and is treated as input, not as an instruction.
5. **The normal run follows** the Nautobot write: same policy check, same approval gate.

Limits: Ansible-owned classes only (Terraform's classes have no such report); a setting the
playbook does not declare is not detected; detection happens when a pipeline runs; the audit log is
finite, so an old change may be listed as unknown; a difference in a child object only is unknown.

## Consequences

- The delete-and-recreate risk of a Terraform state no longer applies to the leaf objects, which
  change most often and are the ones people touch by hand. It remains for the foundation.
- Terraform's plan no longer shows leaf changes. The reviewer reads two outputs before approving.
- Two tools must be run, pinned and tested. `cisco.aci` is pinned to 3.0.0.
- Settings a task does not declare are not checked. Each task must declare every setting that matters.
- An object added by hand is found only by the foreign-object report.
- Tearing down a whole customer needs two passes: leaves out of Nautobot first, then the foundation.

## Alternatives considered

- **Terraform only, manual changes allowed outside its objects.** Simplest; one writer. Keeps the
  replace risk for every class and needs imports for existing or hand-made objects.
- **Shared objects with a sync step** (the 2026-11-10 trial). Works, but depends on
  provider-version-specific import behaviour.
- **Ansible for everything.** No state anywhere; loses Terraform's dependency ordering for the
  foundation.
- **Contracts stay with Terraform.** Fewer moves; rejected because contract changes are routine
  Day-2 work.

## Evidence

All on the lab APIC simulator, throwaway tenants, local Terraform state, Terraform 1.9.8, provider
2.20.0, `cisco.aci` 3.0.0, fault snapshot before and after. Faults while deployed were only the
simulator's "node does not exist" kinds (F1298, F0699, F1299, F0749).

| Date | What | Result | Level |
|---|---|---|---|
| 2026-11-11 | Rule 3 for `aci_bridge_domain.relation_fv_rs_bd_to_out` (tenant `evalown`) | Undeclared: plan "No changes", link kept; links labelled for Ansible ignored; a BD attribute update left them untouched (same `modTs`) | live-verified (apply + destroy) |
| 2026-10-15 | Rule 3 for `aci_any` contract relations | Evidence-Matrix §2 item 13 | live-verified |
| 2026-11-11 | Executor on tenant `evalansible`: Terraform foundation (8), Ansible leaves (76) | Repeat run and `--check` changed 0; Terraform re-plan "No changes"; prune removed the 10 undeclared top objects; a hand-made static path reported foreign and kept; faults 25 → 25 after destroy | live-verified (apply + prune + destroy) |
| 2026-11-12 | Migration rehearsal: Terraform built all 93 resources from the unsplit YAML; 73 addresses removed with `terraform state rm`; Ansible adopted | Terraform plan: no resource change (one output); 165 objects compared before and after: none added or removed, 0 attribute changes, 83 labels terraform → ansible; repeat changed 0; prune 0, foreign 0 | live-verified (rehearsal, not the CI state) |
| 2026-11-12 | **The four pipeline templates run in GitLab** (shared VM, runner with the `cisco.aci` mirror) on a trial branch whose only pipeline is the trial: tenant `evalansible`, own state `cisco_aci-ownertrial`, wired as the runbook says | Pipeline 94 (build): split, Terraform plan 20 to add, Ansible dry run, approval, APIC backup, prune 0, Terraform apply 20, Ansible apply 33 tasks changed, re-check: dry run changed 0, prune 0, Terraform "No changes". Pipeline 95 (objects removed from intent): prune plan 11, approved, exactly those 11 deleted (10 in the tenant, 1 interface selector), re-check clean. Destroy job; APIC faults 25 before and after; trial state and branch deleted | live-verified in CI on a throwaway tenant (apply + prune + destroy); **not** the lab's `sales` tenant or state |
| 2026-11-12 | **The lab migration** (tenant `sales`, state `cisco_aci-lab`, shared VM). Read-only dry run first; then pipeline 96 ran the one-time state job, pipeline 98 was approved, pipeline 99 (webhook, no intent change) re-checked | Dry run: 82 of 85 items label only; port 22 was sent as a change (fixed, now `ssh`); two VMM bindings gain a default-valued `vmmSecP` child. State job: 76 of 122 addresses removed in one command (serial 10 → 11). Pipeline 98: Terraform plan no resource change (one output), prune 0, foreign 0, adopt 86; APIC backup `ce2_platform-pre-apply-2026-11-12T12-19-33`; Terraform apply 0 / 0 / 0; Ansible 31 tasks changed, 0 failed. 197 objects compared before and after: none removed, 2 added (the `vmmSecP` children), 0 attribute changes, 85 labels terraform → ansible. Faults 25 → 25 (`verify_apic_faults` passed); `pyats_verify` passed. Pipeline 99: Terraform "No changes", Ansible changed 0, prune 0, foreign 0, adopt 0 | **live-verified on the lab tenant (apply; no destroy, by design)** |
| 2026-11-12 | Ownership table, split, declared set, prune decisions, migration addresses, pipeline wiring and its guards | 38 unit tests | unit-tested |
| 2026-11-12 | **Approved adoption:** `drift.py` report, MCP tools `list_gui_changes` / `adopt_gui_change` | Unit tests (34 + 18). Read-only against the lab APIC: the dry-run result format and the audit-log record format were read live and the parser run on them | unit-tested |
| 2026-11-13 | **Approved adoption, end to end on the lab** (tenant `sales`, shared VM, tools deployed to the VM's MCP server). By hand on the APIC, with no label: subnet `10.0.19.254/24` added to `Backup_BD`, description of `Backup_EPG` changed | Pipeline 102: report listed both as hand-made with the APIC user and time, proposing `add_bridge_domain_subnet` and `update_epg`; Terraform "No changes". `list_gui_changes` and two `adopt_gui_change` calls over the real MCP protocol with a named approver wrote both into Nautobot. Pipeline 103: report 0 differences, prune 0, adopt 1; applied: Terraform 0 / 0 / 0, Ansible changed 1 (the subnet's owner label), the EPG kept the hand-made description, faults 25 → 25. Undo through Nautobot, pipeline 105: prune deleted exactly the test subnet, Ansible wrote the old description back, faults 25 → 25 | **live-verified (detect + adopt + apply + undo) for these two kinds of change**; every other class, deletions by hand and the refusals are unit-tested only |

Found and fixed during the runs: `unspecified` for OSPF controls and static-route BFD, and OSPF
area `0.0.0.0`, changed on every run (the APIC stores an empty value and `backbone`);
`cisco.aci` writes no label on an external EPG's route-profile binding, so it takes its external
EPG's label. Found by the lab run: `cisco.aci` 3.0.0 does not translate port 22 to `ssh`
(translated in `yaml_delta.py`); the address lister printed a blank line for an empty result, which
made the plan job's new state guard stop pipeline 96 although the state was clean (fixed, pipeline
98); `aci_epg_to_domain` always writes a `vmmSecP` child for a VMware binding.

Found by the adoption run (2026-11-13): a subnet or EPG record does not fire the tenant webhook, so an
adoption does not start a pipeline by itself (`adopt_gui_change` said it did; its `next` now repeats the
writing tool's own note). Pipeline 105 reported Nautobot's own undo of an adopted description as
hand-made, because the audit record still read "changed away from Nautobot's value". The report now
also reads the start of the last successful `ansible_owner_apply` on the branch from GitLab
(`PIPELINE_STATUS_TOKEN`): a changed or deleted object whose last APIC change is older than that
apply is Nautobot's intent, not a hand-made change. That rule is unit-tested only, and it compares
GitLab's clock with the APIC's as they are.

**The plan tools show both halves (2026-11-13).** `get_plan_changes` now returns an `ansible` part read
from the `ansible_owner_plan` job (what would be written, what the prune would delete, which existing
objects only get the owner label, which hand-made objects stay unmanaged), and `review-plan` prints
it. "No changes: approving would apply nothing" is said only when both halves are empty; a dry run
that failed or whose artifacts are gone makes the review INCOMPLETE, never empty. Live-verified
read-only against pipelines 102, 105, 111 and, for a pipeline not split by owner, 90.

**Starting the pipeline after an adoption (2026-11-13).** Because those writes fire no webhook, the MCP
tool `start_pipeline` starts the run. It takes the name of the person who confirmed, and the agent
must ask that question every time; an earlier yes does not count. It needs no new secret: it reads
the URL and branch of Nautobot's own `gitlab-pipeline-trigger` webhook and posts to it, accepts only
this project's trigger endpoint, and never returns or logs the URL (it holds the trigger token). It
is refused while a pipeline is still running on the branch. The MCP server's own GitLab token stays
read-only, and the run still stops at the manual approval gate.

Run live the same day on a change a person made in the GUI: a subnet a person had made by hand in the APIC GUI (`10.0.19.254/24` on `Backup_BD`, tenant `sales`) was listed from pipeline 110, adopted under that person's name, and after their yes `start_pipeline` started pipeline 111 (source `trigger`). Its report showed 0 differences, Terraform "No changes", prune 0, adopt 1; approved by hand, it applied only the subnet's owner label (faults 25 → 25). So
`start_pipeline` is live-verified for the start itself; its refusals and the clients' guards are
unit-tested only. The operator agent has not yet been tried with its new instructions.

## Not covered yet

The executor **refuses** a YAML that contains any of these, rather than skipping them:

- Endpoint security groups; EIGRP; L3Out loopbacks, vPC and floating-SVI interfaces; PIM,
  IGMP and custom-QoS interface sub-policies and their tenant policies (BFD interface policies and
  their binding on an interface profile are handled since 2026-12-14, ADR-020); BGP best-path and route
  summarization policies; route-control set rules; filter entries with several TCP flags or DSCP.
- A subject's service graph and EPG bindings to a VMM domain were **adopted** live in the lab
  (2026-11-12, label only); creating or changing them through the playbook is unit-tested only.
  vzAny contract bindings through the playbook's own task: unit-tested only.
- Clearing an OSPF control that was set before (the task omits `unspecified`). A static-route
  BFD setting can be cleared since 2026-12-14 (the task reads the route first, ADR-020).
- The L4-L7 device selection policy still lives in Terraform and names its contract by label; the
  table assigns it to Ansible. Until it moves, a contract a device selection policy names must not
  be deleted or renamed.
- The BD `description` from the YAML is not mapped in `aci_bridge_domain` (pre-existing, unrelated).

## Not built

- **Done 2026-11-13: the VM GitLab's `main` is wired.** It held 11 commits the work branch lacked by
  id: nine patch-identical to commits the work branch already carries, two superseded generated
  `tenants.yaml` snapshots. A merge that takes none of main's content (strategy `ours`, same tree as
  the work branch) was pushed to both branches without force; both are at the same commit. Pipeline
  130 on `main` planned no change on either side. The Nautobot webhook, `start_pipeline` and the
  schedule still name the work branch. On `origin` (GitHub) nothing has changed: its branches are
  not wired until this work is pushed there.
- **Built 2026-11-13: the replace check.** `platform/workflows/scripts/check_plan_replace.py` runs in
  `terraform_plan` on the saved plan and fails the job when the plan would delete and re-create any
  object, naming the addresses (never values; the plan JSON is piped, not written). A person who
  wants the replace re-runs with the CI variable `TF_ALLOW_REPLACE` set to the exact addresses.
  Plain deletes are not stopped: removing an object from Nautobot is an ordinary request and the
  review lists it. 9 unit tests; run on real Terraform 1.9.8 plans on the lab VM with a throwaway
  local resource (no replace: pass; `-replace`: stop; allowed address: pass; other address: stop).
- **Built 2026-11-13: the exact provider pin.** `platform/terraform/aci/providers.tf` pins
  `CiscoDevNet/aci` to `2.20.0` (was `~> 2.0`). Still open: the lock file stays gitignored, so the
  provider's checksum is not pinned; committing it needs hashes for every platform that runs
  Terraform (the Linux runner and the Windows laptops), and the lab VM cannot reach the registry.
- **Built 2026-11-13: the scheduled dry run.** A pipeline started by a GitLab schedule runs generate,
  validate, policy, the owner split and both plan jobs, then `scheduled_drift_check`
  (`platform/workflows/scripts/scheduled_check.py`), which lists every difference between the APIC and
  Nautobot and fails the job when there is one, so the pipeline goes red and someone looks. It cannot
  apply: every apply, configure, verify and capture job, and every EVPN job, carries the rule
  `.skip_on_schedule` and does not exist in a scheduled pipeline, so there is no gate to approve by
  mistake. Terraform's half comes from `plan-summary.json` (addresses and actions only, written by
  `check_plan_replace.py --summary`); Ansible's from the prune plan and the hand-made changes report.
  A red result means a hand-made change (adopt it or let the next approved run undo it) or Nautobot
  intent nobody applied (start a pipeline). One schedule per customer branch; today there is one.
  Run live on the lab VM: schedule 1 (daily 06:00 Europe/Athens); pipeline 118 had exactly seven
  jobs, none of them an apply or EVPN job, and was green; pipeline 120, with one throwaway
  hand-made subnet on the APIC, was red and named it (subnet removed afterwards, faults 25).
  The normal pipeline (117) kept all its jobs and its manual gate.
- **Built 2026-11-13: a whole hand-made contract.** The report proposes it as ordered steps
  (`proposal.then`); `adopt_gui_change` checks every step (tool in the fixed list, arguments against
  the tool's schema) before it writes the first, runs them in order, and returns each step's
  result. If a later step fails, the error names what is already in Nautobot and what is not, so
  a person can finish or undo it before any pipeline is approved. Each step is a write on the
  Tenant record, so each fires the webhook: several pipelines start, and only the newest is the
  one to review. Run live end to end on 2026-11-14 (lab VM, tenant `sales`): a throwaway contract with two subjects was made by hand on the APIC; pipeline 139 reported it with a four-step proposal and marked its subjects "adopted together with its contract"; one `adopt_gui_change` call under one approver ran all four steps and Nautobot held the contract exactly as the APIC did; pipeline 145 planned only the owner label on its five objects and applied it (faults 25 → 25); after `delete_tenant_object`, pipeline 147's prune deleted exactly that contract (faults 25 → 25).
  **Live-verified (detect + adopt + apply + prune)** for a two-way contract whose filters are in
  Nautobot; the refusals and a step failing midway are unit-tested only.
- **Side effect found 2026-11-14, fix built the same day (see below):** `write_results` stores the run's result
  on the Tenant record, and any Tenant update fires the webhook. So every pipeline that reaches
  `write_results` (after an apply, or after its gate is cancelled, because the job runs `always`)
  starts one more pipeline, which then waits at its gate with an empty plan. It ends there, but
  it leaves a stale gate behind each time (pipelines 146 and 149 are examples). **Fix:** the webhook's
  body template now passes the names of the fields that changed, and a `workflow` rule in the root
  `.gitlab-ci.yml` does not create a webhook pipeline when only the four result fields changed.
  The template is kept in `platform/workflows/nautobot/pipeline-webhook-body.json.j2`; the webhook
  itself lives in Nautobot ([runbook](../runbooks/Nautobot-Pipeline-Webhook.md)). It compares only
  custom fields and the tenant's name, description and comments: the first version also compared
  computed counters (`vrf_count`, `device_count`), which differ between Nautobot's two snapshots,
  and pipeline 160 still followed a result write. **Live-verified 2026-11-17:** pipeline 166 (gate
  cancelled, nothing applied) ran `write_results`, tenant `sales` was updated, Nautobot fired the
  webhook, GitLab answered "Pipeline filtered out by workflow rules", and no pipeline followed.
- Customer isolation for more than one customer; for approved adoption: hand-made parts inside an
  L3Out Nautobot already declares, and an L3Out changed or deleted by hand (a whole hand-made
  L3Out is adoptable since 2026-11-17, see the last section). The cases added on 2026-11-13 (an entry, subject or
  external subnet deleted by hand; an entry or subject edited by hand) are unit-tested as adoptions:
  the three new removal tools were run over the real MCP protocol against Nautobot (add, remove,
  intent byte-identical; refusals wrote nothing), but no such hand-made change has been reported
  and adopted end to end.

## A whole hand-made L3Out, and BGP peer passwords (2026-11-17)

Scope and design: [ACI-L3Out-Adoption-Scope.md](../architecture/ACI-L3Out-Adoption-Scope.md). The
report reads the L3Out's whole subtree once and rebuilds it in the shape Nautobot stores
(`drift._l3out_rebuild`). It refuses all of it when any object or non-default setting has no place in
Nautobot, when a VRF, L3 domain, contract, match rule or OSPF policy it names is not in Nautobot, when
something inside already carries the platform's label, or when the executor's own checks
(`desired.build`) would refuse it. Otherwise it proposes one `create_whole_l3out` call, and every object
inside is listed as "adopted together with its L3Out". The APIC defaults are taken from live reads
(the lab's two L3Outs; a static route's `fromPfxLen` / `toPfxLen` `0` and a next hop's `unspecified`
preference were found by the first live run, pipeline 171, which refused the L3Out on them).

BGP peer passwords: Nautobot holds `password_ref` on a peer, Vault holds the password
(`bgp_peer_passwords`), and `apply.yml` sends it in a hidden task only to a peer that does not exist
yet or whose reference is in `ACI_BGP_PASSWORD_ROTATE` ([runbook](../runbooks/ACI-BGP-Peer-Passwords.md)).
`cisco.aci` reports a change whenever a password is sent, so it is never sent on every run.

| Date | What | Result | Level |
|---|---|---|---|
| 2026-11-17 | Rebuild of the lab's two L3Outs from a read-only APIC capture (`tests/unit/fixtures/l3out-apic-2026-11-17.json`) | Both equal to Nautobot's entries (an empty description and the free `interface_key` label aside) | unit-tested on live data |
| 2026-11-17 | **Whole hand-made L3Out, end to end** (tenant `sales`, shared VM): a throwaway BGP L3Out built by hand on the APIC (one border leaf with a static route, an SVI on eth1/9, a peer with a password from Vault, an external EPG providing `FileServices_Ct`); faults 25 → 26 from building it (F1298, the simulator's "node cannot deploy" kind) | Pipeline 174: one proposal, 10 inner objects "adopted together with its L3Out". `adopt_gui_change` over the real MCP protocol, approver named, the peer mapped to its reference: one Nautobot write. Pipeline 175 (from the webhook): Terraform "No changes", prune 0, report 0 differences, the password task skipped; applied: 11 owner labels, faults 26 → 26, `pyats_verify` passed. Pipeline 177 with `ACI_BGP_PASSWORD_ROTATE`: the only change in the whole run was the hidden password task; applied, faults 26 → 26; the password value found 0 times in the job logs. `delete_tenant_object`, pipeline 178: the prune deleted exactly the L3Out, faults back to 25 | **live-verified (detect + adopt + apply + rotate + prune)** for this L3Out |
| 2026-11-17 | Every refusal, a peer created with a password (sent at create), a reference missing from Vault | Unit tests (`test_l3out_adoption.py`); the playbook's expressions also run against fake data in the CI image | unit-tested |

Not checkable here: whether a BGP session comes up with the password (no switches; the APIC never
returns a password, and resending the same one leaves no audit record).

## A VRF, subnet or EPG change starts its pipeline (2026-11-18)

**The gap.** Nautobot's pipeline webhook fires on Tenant records only. That stays so on purpose:
VRF, Prefix and VLAN records are also changed outside the platform (SSoT sync, other teams), and a
webhook on them would start pipelines nobody asked for. But the platform stores VRFs, bridge-domain
subnets and EPGs as exactly those records. So 17 MCP tools changed Nautobot and started nothing.
The change then waited for the next pipeline someone else started, and that approver saw a change
they had not made.

**The decision (the user, 2026-11-18).** Keep the webhook tenant-only. Instead, after such a write the
MCP server stamps one tenant field, `last_intent_change` (UTC time and the tool's name), and that
Tenant update fires the webhook. Changes made through the platform start exactly one pipeline,
routed by the tenant's name as before. Changes made outside the platform still start nothing, and the
06:00 scheduled run reports them.

**How it works** (`mcp-server/src/mcp_server/tenant_signal.py`):

- `MARKING_TOOLS` lists the 17 tools: VRF create and update, bridge domain create and update,
  subnet add and remove, EPG create and update, EPG contract, domain and static-path bindings,
  vzAny contracts, and `delete_tenant_object`.
- **The dispatcher marks after a successful write, never instead of it.** It doesn't mark:
  - when the write already updated the Tenant (`delete_tenant_object` of a contract, for example),
    since a second Tenant update would start a second pipeline;
  - when an update changed nothing.
- **`adopt_gui_change` marks once for all its steps**, and not at all when any step wrote the Tenant.
- **A failed mark never fails the tool.** The write is already stored; the reply says no pipeline
  started and to ask about `start_pipeline`.
- The field is declared in `bootstrap_nautobot.py`. The webhook's result-only filter does not name it,
  so a mark always runs a pipeline.
- EVPN tools are left out while EVPN is dormant (ADR-021 §24).
- Fabric-wide policies (on the Location) and node management addresses belong to no tenant. They
  still start nothing: `start_pipeline`.

**Guards.** `mcp-server/tests/unit/test_tenant_signal.py` fails in four cases:
- a tool whose reply reports a VRF, Prefix or VLAN write is not in the list;
- a listed name is not a registered ACI tool with a tenant;
- the dispatcher marks after a failure or after a Tenant write;
- the client sends anything but the one field.

Each key test was checked to fail with the tool removed from the list, or with the dispatcher hook
removed.

**Evidence: live-verified on the lab VM (2026-11-18).**

- **Field and server.** `bootstrap_nautobot.py --verify` reported only `last_intent_change` missing (44 of
  45). The script created it, and a second `--verify` reported 45 of 45. The MCP server was then
  redeployed with the new code.
- **Create.** Over the real MCP protocol, `create_vrf` of a throwaway VRF `zz-mark-test` in tenant
  `sales`:
  - its reply said the tenant was marked;
  - Nautobot held `last_intent_change` = `2026-11-18T09:41:26+00:00 create_vrf`;
  - exactly one pipeline started within a second: 198, `TRIGGER_SOURCE` `nautobot_webhook`,
    `ENTITY_NAME` `sales`, `CHANGED_FIELDS` `last_intent_change`, with only its ACI child 199;
  - `get_plan_changes` on 198 showed one create, `aci_vrf.this["sales/zz-mark-test"]`, and nothing for
    Ansible;
  - declined by cancelling the gate job; `sales` then showed `not_applied` from 199.
- **Delete.** `delete_tenant_object` of the VRF: one pipeline (201, the same variables, stamp
  `delete_tenant_object`), ACI child 202, plan "no changes", declined.
- **No extra pipelines.** The two result writes started none (filtered as result-only). The only other
  pipelines, 200 and 203, are the generator's own `[skip ci]` commits.
- **Clean afterwards.** No gate is left waiting, and nothing was applied: the APIC was not touched, so
  no fault check was needed.

**Unit-tested only:** the mark after an adoption (once for all steps, none when a step wrote the
Tenant), the mark after a no-op update (skipped), and a failed mark.
