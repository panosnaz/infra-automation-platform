---
type: runbook
domain: aci
status: executed-2026-11-12
last_updated: 2026-11-12
---

# Move the ACI leaf classes from Terraform to Ansible (one-time migration)

**Status: executed in the lab on 2026-11-12** (tenant `sales`, state `cisco_aci-lab`; pipelines 96,
98 and 99; evidence in [ADR-023](../adr/ADR-023-Config-Ownership-Per-ACI-Class.md)). Kept as the
procedure for another customer's state. Do not start without the approvals in step 0.

What the lab run did differently from the text below, and why:

- **Dry run first.** Before any change, `prune.py plan` and `ansible-playbook apply.yml --check
  -e aci_output_level=debug` were run read-only against the tenant, and each item's `sent` payload
  was checked for anything besides the label. It found two things the rehearsal had not. Do this.
- **The prune line and a state guard are now in the shared templates** (`.terraform_apply`,
  `.terraform_plan`), so step 1 needs only the job wiring in the domain file. The guard stops the
  plan when the state still holds an Ansible-owned address.
- **The state job removed all addresses in one command** (`xargs ... terraform state rm`), so the
  state changes once or not at all, and `terraform_plan` and `ansible_owner_plan` listed it in
  `needs:` so they could not run before it.
- **A waiting job that GitLab refuses to cancel (403) can stay:** Terraform refuses its saved plan
  because the state serial has moved on.

## What this does

Today Terraform writes every ACI object. After this runbook, Terraform writes the foundation and
Ansible writes the leaf classes listed in
[`ownership.py`](../../platform/ansible/aci/executor/ownership.py). Nothing on the APIC changes
except the owner label (`annotation`) of the moved objects: `orchestrator:terraform` becomes
`orchestrator:ansible`.

It has two parts that must land together:

1. **Wiring**: the pipeline splits the generated YAML by owner; Terraform plans only its part;
   Ansible plans, prunes and applies its part.
2. **State migration**: the moved objects are taken out of the Terraform state `cisco_aci-lab`
   without deleting them. If the wiring lands without this, Terraform's next plan would
   **destroy** every leaf object, because its part of the YAML no longer declares them.

## 0. Before you start

- [ ] ADR-023 accepted by the team, and this run approved by the platform owner.
- [ ] Everyone who uses the shared GitLab and APIC knows the time window.
- [ ] **No pipeline is waiting at the approval gate.** A saved plan from before the migration must
      never be applied afterwards. Cancel waiting pipelines (on 2026-11-12: #87, #88, #89, #92, #93).
- [x] The runner can install `ansible-core` and `cisco.aci` 3.0.0. Checked 2026-11-12 on the
      shared VM: PyPI is reachable; Galaxy is not, but the runner mounts the mirror
      `/opt/ansible-collections` (cisco.aci 3.0.0, checksum equal to the Galaxy release) and the
      templates' install line then reports "Nothing to do" (pipelines 94 and 95). On another
      runner without that mirror the install line needs Galaxy.
- [ ] The current YAML is fully covered by the playbook. Run locally, read-only:
      `python platform/ansible/aci/executor/desired.py platform/netascode/aci/tenants.yaml /tmp/d.yaml /tmp/t.yaml`
      Exit 0 is required. Exit 3 lists content the playbook has no task for: stop.
- [ ] A fresh APIC configuration backup exists (`apic_backup.py --create`); rollback of the APIC
      itself is [ACI-Restore-From-Pre-Apply-Backup.md](ACI-Restore-From-Pre-Apply-Backup.md).

Known content the playbook refuses today (see ADR-023 "Not covered yet"): endpoint security
groups, EIGRP, floating SVIs and vPC L3Out interfaces, L3Out loopbacks, BFD / PIM / IGMP / QoS
interface sub-policies, route summarization on external subnets, filter entries with several TCP
flags or DSCP, route-control set rules. If Nautobot holds any of these, build the task first.

## 1. Wiring (one commit; changes `WIRED = True` in `tests/unit/test_owner_split_pipeline.py`)

In `pipelines/aci.gitlab-ci.yml`:

```yaml
owner_split:
  extends: ".owner_split"
  needs: ["policy_check", "generate_nac"]
  variables: { <<: *aci_job_vars }

terraform_plan:
  extends: ".terraform_plan"
  needs: ["policy_check", "generate_nac", "owner_split"]   # owner_split supplies terraform-part.yaml
  variables:
    <<: *aci_job_vars
    TF_VAR_netascode_yaml_file: "${CI_PROJECT_DIR}/terraform-part.yaml"

ansible_owner_plan:
  extends: ".ansible_owner_plan"
  needs: ["owner_split"]
  variables: { <<: *aci_job_vars }

terraform_apply:
  needs: ["terraform_plan", "generate_nac", "owner_split", "ansible_owner_plan"]
  # variables as today, plus TF_VAR_netascode_yaml_file as in terraform_plan

ansible_owner_apply:
  extends: ".ansible_owner_apply"
  needs: ["terraform_apply", "owner_split"]
  variables: { <<: *aci_job_vars }
```

In `.terraform_apply` (`pipelines/includes/common.gitlab-ci.yml`), between the APIC backup and
`cd "${TERRAFORM_DIR}"`:

```yaml
    - pip install --quiet --no-cache-dir PyYAML
    - !reference [.ansible_owner_prune, script]
```

`verify_apic_faults`, `pyats_verify`, `write_results` and `knowledge_capture` must additionally
need `ansible_owner_apply`, so they judge the fabric after both tools ran. They keep reading the
**whole** `NETASCODE_YAML`; only Terraform reads `terraform-part.yaml`.

The approval gate stays where it is: `terraform_apply` is the single manual job. The reviewer
reads three things before approving: the Terraform plan, `ansible-check.txt`, and
`ansible-prune-plan.txt` (what will be deleted, what is foreign).

## 2. State migration (one-time manual job, same commit, removed afterwards)

GitLab keeps every version of the state, so the previous version can be restored (step 5).
Note the current serial first: *Operate > Terraform states > cisco_aci-lab*.

```yaml
migrate_owner_state:
  stage: plan
  image: "python:3.12-slim"
  when: manual
  resource_group: "terraform-${POLICY_DOMAIN}-${CI_ENVIRONMENT_NAME}"
  variables: { <<: *aci_job_vars }
  before_script: !reference [.terraform_plan, before_script]
  script:
    - cd "${TERRAFORM_DIR}"
    - !reference [.terraform_state, script]
    - terraform init -input=false
    - terraform state list > /tmp/state.txt
    - python3 "${CI_PROJECT_DIR}/platform/ansible/aci/executor/ownership.py" < /tmp/state.txt > /tmp/move.txt
    - echo "state $(wc -l < /tmp/state.txt) addresses; leaving the state $(wc -l < /tmp/move.txt)"
    - while IFS= read -r a; do terraform state rm -lock-timeout=60s "$a" >/dev/null; done < /tmp/move.txt
    - terraform state list | wc -l
```

`terraform state rm` only forgets: it sends nothing to the APIC. Address lists contain no secrets;
never print or publish the state itself.

Run order in the first pipeline after the commit: `generate_nac` → … → `owner_split` →
**`migrate_owner_state` (manual, once)** → `terraform_plan` and `ansible_owner_plan`. If
`terraform_plan` already ran before the migration, discard that pipeline and start a new one.

## 3. What the first plan must show (stop if it does not)

| Artifact | Must show | Rehearsal 2026-11-12 |
|---|---|---|
| Terraform plan | **No resource to add, change or destroy.** Changes to outputs only (`subnet_ids` and similar lose the moved objects) | 0 resources; one output |
| `ansible-prune-plan.txt` | `PRUNE: 0`. `ADOPT:` every moved object. `FOREIGN:` only objects someone made by hand; review each | prune 0, foreign 0, adopt 84 |
| `ansible-check.txt` | Tasks report `changed` (the stamp); `failed=0` | 33 changed, 0 failed |

A Terraform plan that wants to destroy anything means the migration job did not run or missed
addresses: do not approve. A non-zero `PRUNE` on the first run means objects carry Ansible's stamp
that Nautobot does not declare: investigate, do not approve.

## 4. Approve, then verify

After `terraform_apply` (prune, then Terraform) and `ansible_owner_apply`:

- [ ] `ansible-apply.txt`: `failed=0`.
- [ ] `verify_apic_faults`: no new faults (on this simulator F1298 / F0699 / F1299 / F0749 are the
      known "node does not exist" faults; compare with the snapshot, do not wave through new codes).
- [ ] Start one more pipeline with no Nautobot change: Terraform "No changes", Ansible
      `changed=0`, prune 0, adopt 0 (the external EPG route-profile binding is judged by its
      external EPG's stamp and never shows as adopt).
- [ ] Remove the `migrate_owner_state` job in a follow-up commit.
- [ ] Update `Platform-Status-and-Pending-Items.md`, `Evidence-Matrix.md` and ADR-023 with the
      pipeline numbers.

## 5. Rollback

Before approval (nothing applied): revert the wiring commit and restore the previous state
version (*Operate > Terraform states > cisco_aci-lab > version before the migration*, or the
state API). The APIC was not touched.

After approval: the APIC objects are unchanged except their label. Revert the wiring commit and
restore the previous state version; Terraform's next plan then shows an in-place update of the
`annotation` on the moved objects (it re-labels them) and nothing else. If the plan shows more
than that, stop and restore the APIC from the pre-apply backup.

## Notes from the rehearsal

- Terraform's destroy of a domain is refused while an Ansible EPG still binds it. In a normal run
  the prune goes first, so this cannot happen; it matters only when tearing a whole customer down
  (remove the tenant's objects from Nautobot first, run, then remove the foundation).
- Helper children Terraform created inside the moved objects (for example `ospfExtP`, relation
  objects) keep the label `orchestrator:terraform`. Neither tool reads those labels; the prune
  judges only the classes listed in `prune.py`.
