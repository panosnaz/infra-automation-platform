# Writing a NIP from a lab guide or design

How a Network Implementation Plan (NIP) and its change set are written, so that any author —
an engineer, Claude Code, or a future authoring agent — produces the same result from the same
input. The method lives here, not in an agent: a new agent or model reads this file, and is
trusted to author only after it passes the test at the end.

Written 2026-11-26 while authoring the third NIP (Configure-PBR-NIP, from the PBR lab guide),
following the two earlier ones (transit routing, VRF route leaking).

## What a NIP is

Two files written together, at the same version:

| File | For | Rule |
|---|---|---|
| `docs/<name>-NIP.md` (+ Word and PDF copies, gitignored) | people: the change owner, the change board | the fixed form below |
| `docs/<name>-NIP.changeset.yaml` | the platform: the agent implements this, never the prose | format 1, its header explains it |

Optionally `docs/<name>-NIP.demo-reset.yaml`, to return the source of truth to a demo's starting point.

**Variants.** When the change owner wants two designs of one change, each is its own NIP with a suffix: `docs/<name>-NIP-<Variant>.md` with its change set, its own figures folder and a Variant row in the header naming the other. The tooling finds `*-NIP*.changeset.yaml`; the agent asks which variant when the user's words match more than one.

## Sources, and which one wins

1. **The guide's screenshots** decide a setting's value. The text often says "use defaults" and
   the screenshot shows what the defaults were (the PBR guide's Step 17 showed On Demand /
   Pre-provision where the stored intent said Immediate / Immediate).
2. **The guide's text** decides the objects, names and order.
3. **The guide's described results** decide what it does not show (Basic_Fltr's entries came from
   Step 61: SSH and ping work, Telnet and FTP fail).
4. **A third-party source-of-truth file** (e.g. a spreadsheet) is a cross-check only, never the
   answer: the PBR one predated the factory reset and marked its own values "confirm".
5. **The live source of truth**, read with the read-only MCP tools (`get_fabric_intent`,
   `get_tenant_intent`), says what exists. The author never writes to it.

## The procedure

1. **Extract the guide by step.** Text and every image, each image named after its step
   (`s17_14.png`), so a setting is always traced to a step.
2. **Read every step and every screenshot.** List each object and each setting. Mark which
   settings are defaults: they are not written (rule R6). Flag anything odd (a deletion, a value
   that contradicts another step, an option that looks wrong for the design).
3. **Read the source of truth** for every object the guide names. Never write.
4. **Compare**, object by object: Present / Missing / Different. Every Different is a question,
   never a silent choice.
5. **Check every value against the platform's tools**, by validating the planned calls against
   the real tool schemas (the change-set unit test does this). A value the platform cannot set
   is either a capability change (Definition of Done in CLAUDE.md) or a decision that names its
   NS-xx gap. The PBR NIP found one of each: a VMM domain could not be attached to an AAEP
   (capability added), and CDP / LLDP on a vPC policy group (NS-02, decision D4).
6. **Clash check.** `nip_demo.py check` reports subnets the NIP writes that overlap another
   object's subnet in the tenant (the guide's 10.0.4.254/24 would have collided with the VRF
   NIP's shared-services subnet). Check by hand what it does not cover yet: ports per leaf,
   VLANs per pool, names, vPC IDs (Section 4.3 of the NIP).
7. **Bring the change owner the decisions**, each as a question with the options, the facts, and
   a recommendation. Never decide one yourself. Each answer becomes a **D** item (with the date)
   or, when it changes an existing object, a **C** item.
8. **Write the NIP in the fixed form** and the change set beside it:
   - every Section 6 step has a change-set step with the same number, and the reverse;
   - every C item of Section 4.4 is a `change_existing` entry with a plain yes/no question;
   - a **removal** is a C item with `removes: true`, its own question, and a check that the
     object is gone afterwards; it is the only removal a NIP may make;
   - Section 8.1 becomes `verify_on_apic` rows (`contains` = text of the object's DN). Where the row
     states a value, add `expect` (object, APIC attribute values): an object can exist, without
     faults, with the wrong value (the PBR graph node's template type, 2026-12-03). A service graph
     row must have one. Check with `nip_demo.py verify` after the apply;
   - figures in draw.io (the existing NIPs' style), exported with `--border 10 --scale 1.6`.
9. **Validate:** the unit tests (schemas, the never-deletes rule, step coverage, version, the
   fixed form) and `nip_demo.py check` against the live source of truth. The check's report is
   what the agent will report: read it as the change owner would.
10. **Word and PDF:** `md2docx.py`, then update the table of contents in Word before exporting
    the PDF.

## The fixed form

`## 1 Introduction` (1.1 Purpose, 1.2 Scope, 1.3 Starting point) · `## 2 Design overview` ·
`## 3 Addressing, naming and parameters` · `## 4 Design decisions` (4.1 Deviations from the
reference lab guide — the D table; 4.2 Design rules; 4.3 Coexistence with the other labs, with the
clash check; 4.4 Changes to existing objects — the C table; 4.5 Revision history) ·
`## 5 Implementation rules` (R1–R8 as in the existing NIPs, plus the NIP's own) ·
`## 6 Implementation procedure` (`#### Step n — …` with a settings table each) ·
`## 7 Deployment (engineer)` · `## 8 Verification` (8.1 Configuration on the APIC, 8.2 Platform
checks with the expected fault families, 8.3 Functional tests, 8.4 Limits of the lab) ·
`## 9 Rollback` · Appendix A (object checklist) · Appendix B (the plain prompts).

`mcp-server/tests/unit/test_nip_changesets.py` fails when a section is missing, a decision is
cited but not defined, or Sections 4.4 and `change_existing` disagree. The transit NIP predates
the form and is exempt by name until its next version; a new NIP is never exempt.

## BFD: what the platform can set (14 December 2026)

A design that asks for BFD is checked against this table before it becomes a decision. Only the first
two rows can be implemented today; for anything else the NIP says so and the change owner chooses an
alternative or to wait. It is never written as if the platform will apply it.

| BFD on | Settable | How, and how far proven |
|---|---|---|
| An L3Out static route | Yes | `create_l3out_static_route` / `update_l3out_static_route` with `bfd`. Live: P1 C5, pipeline 561 |
| BFD timers, admin state and echo, as a BFD interface policy bound on an L3Out interface profile | Yes, since 2026-12-14 | `create_bfd_interface_policy`, `bind_l3out_interface_profile_policies(bfd_interface_policy=...)`. Live: pipelines 571 / 574 / 578 (throwaway). Multiplier 50 and 999 ms intervals are refused (cisco.aci 3.0.0). A hand-made echo change is restored but not reported |
| A BGP peer | **No** (NS-29) | The session falls back to the BGP hold timer (default 180 s) |
| OSPF on an interface (the OSPF interface policy's BFD control) | **No** (no NS id yet) | `create_ospf_interface_policy` has no BFD control; OSPF falls back to its dead interval |
| BFD authentication, multihop BFD | **No** (NS-27) | Single-hop, unauthenticated |
| IP SLA tracking of a static route | **No** (NS-28) | The route stays up whatever its next hop's reachability, BFD aside |

The lab's simulator forms no BFD session: configuration is verifiable there, failover times are not.
A NIP that relies on BFD states its timers and lists the peer devices' matching BFD configuration as a
precondition (see P1, Section 3.1).

## Rules the change owner has given

- Check the guide's screenshots for every setting; never assume from the text.
- Never set a protocol default explicitly. A policy group's CDP, LLDP and port-channel policy are set only when the NIP states one; unstated, they stay unset and the APIC GUI shows an empty field (2026-11-30). The one exception is a vPC domain's policy, which is always set, `default` unless another is named.
- **Enable_CDP and Enable_LLDP are the fabric's standard CDP and LLDP policies** (CDP enabled; LLDP receive and transmit enabled), shared by every lab, project and NIP, current and future (2026-11-30). A NIP that needs CDP or LLDP on a policy group selects these (or an APIC built-in such as `default`); it never creates a policy of its own under another name or with other settings. Each NIP that uses one has a **shared** step for it (create only if missing, never modify), and no demo reset deletes either. `mcp-server/tests/unit/test_nip_changesets.py` enforces it.
- Flag odd settings instead of copying them.
- Never hide a deletion: removals are C items with their own question.
- State the reason for every deviation, and date the change owner's decisions.
- The NIP describes the change, not the history of the lab (no "on date X the source of truth held").

## Trusting a new author

A different agent or model will reason differently. It is trusted to author only when, given a
guide and the change owner's decisions for one of the existing NIPs, its change set matches the
approved one **at the data level**: the same steps, calls, arguments and C items. Wording may
differ; the data may not. Answer keys: `Enable-Transit-Routing-NIP.changeset.yaml` (transit lab
guide), `Configure-VRF-Route-Leaking-NIP.changeset.yaml` (VRF lab guide, Scenario 1),
`Configure-PBR-NIP-FW_Virtual.changeset.yaml` and `Configure-PBR-NIP-FW_Physical.changeset.yaml` (PBR lab guide, two design variants). A difference is either a bug in the author or
an ambiguity in this method: fix this file, not the answer key.

The author never writes to Nautobot and never implements: authoring produces files for a person to
approve; the Network Platform Operator agent implements the change set afterwards.
