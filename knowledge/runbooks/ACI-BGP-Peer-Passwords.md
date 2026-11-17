# BGP peer passwords on ACI L3Outs

A BGP peer's password is a credential. Nautobot and Git hold only a **reference** to it (a name such
as `isp-a-bgp`). The password itself is in Vault. The Ansible executor, which owns BGP peers
([ADR-023](../adr/ADR-023-Config-Ownership-Per-ACI-Class.md)), reads it at run time.

## Where things are

| What | Where |
|---|---|
| The reference | the peer's `password_ref` in the tenant's `aci_l3outs` (Nautobot), and so in the generated YAML |
| The password | Vault `secret/lab/platform`, key `bgp_peer_passwords`, a JSON object `{"<reference>": "<password>"}` |
| Loaded by | `platform/terraform/aci/scripts/load-vault-creds.sh`, as `ACI_BGP_PEER_PASSWORDS` (both Ansible jobs source it) |
| Sent by | `platform/ansible/aci/executor/apply.yml`, task "BGP peer passwords ...", with `no_log: true` |

## When the password is sent to the APIC

The APIC never returns a peer's password, so `cisco.aci` reports a change every time one is sent.
Sending it on every run would make every dry run show every peer as changed, and every apply would
rewrite every password. So the executor sends a password only:

- to a peer that **does not exist yet** on the APIC (it reads each peer with a reference first), or
- when its reference is listed in the pipeline variable **`ACI_BGP_PASSWORD_ROTATE`**
  (comma-separated references).

Otherwise the peer's password on the APIC is left as it is.

## Give a peer a password

1. Put the password in Vault under a new reference. Add the key to `bgp_peer_passwords` in
   `secret/lab/platform` and keep the other keys: a KV v2 write replaces the whole secret, so read
   it, add the key, and write it back with check-and-set. Never paste the password into a ticket,
   a chat or Nautobot.
2. Set the reference on the peer: `create_bgp_peer(..., password_ref="isp-a-bgp")`, or a BGP peer's
   `password_ref` in `create_whole_l3out`. The same peer address on the same interface is replaced
   in place.
3. A new peer gets the password on the next approved apply. For an **existing** peer, start the
   pipeline with `ACI_BGP_PASSWORD_ROTATE=isp-a-bgp` (GitLab: Build > Pipelines > Run pipeline, on
   the platform's branch, with that variable). Its dry run shows one hidden change per peer; approve it.

If a peer names a reference that is not in Vault, the dry run fails with the reference's name (never
a value), and nothing is applied.

## Rotate a password

Change the value in Vault under the same reference, then run the pipeline with
`ACI_BGP_PASSWORD_ROTATE=<reference>` and approve it. Every peer that uses that reference gets the
new password. Change the far end at the same time: a BGP session with a password mismatch goes down.

## Adopting a hand-made peer

The APIC never shows the password, so an adoption report cannot see whether a peer has one. When a
whole hand-made L3Out is adopted, the approver may name each peer's reference
(`adopt_gui_change(..., bgp_password_refs={"<peer address>": "<reference>"})`). The password in Vault
must be the one the APIC already holds, and the platform cannot check that. To make Vault's value
the one in force, rotate the reference after adopting.

## What the logs show

The password task's result is hidden (`no_log`). The job log shows `changed: [localhost] => (item=None)`
for each peer it sent a password to, and `skipping` when it sent none. The APIC's audit log
(`aaaModLR`) records no change when the same password is sent again.

## Evidence

Live-verified 2026-11-17 on the lab VM, tenant `sales`, throwaway L3Out `ByHand_L3Out` with a
throwaway reference `lab-test-bgp` (both removed afterwards):

- A peer made by hand with a password, adopted with that reference: pipeline 175 sent no password
  (task skipped, the peer existed) and applied only the owner labels.
- Pipeline 177 with `ACI_BGP_PASSWORD_ROTATE=lab-test-bgp`: the dry run's only change in the whole run
  was the hidden password task; applied, faults 26 → 26.
- The password value was searched for in the plan and apply job logs of pipelines 175 and 177 and
  found zero times.

Unit-tested only: a peer **created** by the platform with a reference (the password sent at create,
also checked with the playbook's expressions against fake data in the CI image), and the run failing
on a reference missing from Vault. Not checkable on this lab: whether a BGP session comes up with the
password. The simulator has no switches and the APIC never returns a password.
