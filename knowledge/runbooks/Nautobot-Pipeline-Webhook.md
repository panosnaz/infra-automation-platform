# Nautobot's pipeline webhook

Nautobot starts the GitLab pipeline through one webhook, `gitlab-pipeline-trigger`. It lives in
Nautobot's database, not in this repository, so this page is its record.

## What it is

| Setting | Value |
|---|---|
| Name | `gitlab-pipeline-trigger` |
| Object type | `tenancy | tenant` |
| Events | create, update (not delete) |
| Method, content type | `POST`, `application/json` |
| Payload URL | `<GitLab>/api/v4/projects/<id>/trigger/pipeline?token=<pipeline trigger token>` |
| Body template | [`platform/workflows/nautobot/pipeline-webhook-body.json.j2`](../../platform/workflows/nautobot/pipeline-webhook-body.json.j2) |

The payload URL holds the pipeline trigger token. Never paste it into a ticket, a chat or a log.

Only a change stored **on the Tenant record** fires it (contracts, filters, L3Outs and the other
tenant custom fields). A subnet (Prefix), an EPG (VLAN) or a VRF does not: after such a change someone
starts the pipeline, for example with the MCP tool `start_pipeline`.

The MCP tool `start_pipeline` reads this webhook's URL and the `ref` in its body template and posts to
it. Keep the template valid JSON before rendering (no double quotes inside the Jinja tags), or that
tool falls back to a pattern match for `ref`.

## Why the body lists the changed fields

`write_results.py` stores each run's result on the Tenant record (`last_pipeline_id`,
`last_pipeline_url`, `last_validated_at`, `validation_status`). That is a Tenant update, so it fired
this webhook: every finished pipeline started one more, which waited at its approval gate with an empty
plan. Found live on 2026-11-14 (pipelines 146 and 149).

The body template now passes `CHANGED_FIELDS`: the names of the fields whose value differs between the
record before and after the change, separated by spaces. Only custom fields and the tenant's `name`,
`description` and `comments` are compared. Nautobot builds the two snapshots on different paths, so
computed counters such as `vrf_count` and `device_count` can differ although nobody changed anything;
the first version of the template compared them, and a pure result write still started pipeline 160. The root `.gitlab-ci.yml` has a `workflow` rule
that does not create a webhook pipeline when **only** those four result fields changed.

- Any other field in the list: the pipeline runs.
- An empty list, or `unknown` (a create has no "before"): the pipeline runs. It never skips on a guess.
- A skipped run answers the webhook with HTTP 400 ("pipeline will not run"). Nautobot logs that webhook
  delivery as failed. That is expected for result writes.
- `tests/unit/test_results_webhook_loop.py` fails if `write_results.py` writes a field the rule does not
  name, or the other way round.

## Installing or changing the template

1. Read the current template and keep a copy (Nautobot UI: Extensibility > Webhooks, or
   `GET /api/extras/webhooks/?name=gitlab-pipeline-trigger`).
2. Set `ref` in the file's first line to the branch this environment's pipelines run on.
3. Paste the file's content into the webhook's **Body template** (one line, as it is).
4. Check both directions:
   - change a result field only (for example `PATCH` the tenant's `last_validated_at`): **no** new
     pipeline appears;
   - make a real tenant change (for example add and remove a throwaway filter entry): a pipeline
     appears for each, and its variables show `CHANGED_FIELDS` with the field name.

If the template does not render, Nautobot sends nothing and **no** tenant change starts a pipeline. Put
the saved copy back first, then look for the error in the Nautobot worker's log.

## Evidence

Installed in the lab VM's Nautobot on 2026-11-14 (the previous template is kept on the VM as
`~/webhook-body-template.before-2026-11-14.txt`). Checked live the same day:

- Two result-only updates of tenant `sales` (`last_pipeline_id` and `validation_status` changed, then
  restored): GitLab answered "Pipeline filtered out by workflow rules" and no pipeline was created.
- A real change (a throwaway external subnet added, then removed): a pipeline was created for each,
  with `CHANGED_FIELDS` = `aci_l3outs`.
- A push pipeline and the API-started ones were created as before.
- A tenant save that changes no field value sends an empty list, and the pipeline runs (seen twice:
  a `PATCH` of an undeclared field, and Nautobot adding a new custom field to the tenant).

The narrowed template (custom fields and plain fields only) was installed the same day, after pipeline
160 showed the counter noise. A full run was checked on 2026-11-17: pipeline 166 was started through the
trigger, its `terraform_apply` gate was cancelled (nothing applied), `write_results` updated tenant
`sales` at 09:05:14 UTC, the Nautobot worker logged the webhook's answer "Pipeline filtered out by
workflow rules", and no pipeline was created after 166.
