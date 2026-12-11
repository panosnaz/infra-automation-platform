"""Thin pynautobot wrapper -- the only place tools touch the Nautobot SDK
directly, so client construction/error-mapping stays in one place.
"""
from __future__ import annotations

import copy
import json
import re
from datetime import datetime, timezone

import pynautobot

from mcp_server import intent_refs
from mcp_server.clients.nautobot_access import AccessMixin
from mcp_server.clients.nautobot_fabric import FabricPolicyMixin
from mcp_server.clients.nautobot_l3out_depth import L3OutDepthMixin
from mcp_server.clients.nautobot_lifecycle import LifecycleMixin
from mcp_server.clients.nautobot_security import SecurityGroupMixin
from mcp_server.errors import NautobotError

# Stamped on a Tenant after the platform writes that tenant's VRF, Prefix or VLAN records
# (mcp_server/tenant_signal.py). Declared in platform/workflows/scripts/bootstrap_nautobot.py.
INTENT_CHANGE_FIELD = "last_intent_change"


def _bd_custom_fields(gateway_ip: str | None, l3outs: list[str] | None) -> dict:
    """Custom fields for a Bridge Domain's backing Prefix.

    Only emits keys that were actually asked for -- writing an explicit null
    would reach the generator as a set value.
    """
    fields: dict = {}
    if gateway_ip:
        fields["aci_gateway_ip"] = gateway_ip
    if l3outs:
        fields["aci_bd_l3outs"] = list(l3outs)
    return fields


class NautobotClient(LifecycleMixin, AccessMixin, FabricPolicyMixin, SecurityGroupMixin, L3OutDepthMixin):
    """create_* methods live here; read/update/delete in LifecycleMixin
    (clients/nautobot_lifecycle.py); port-channel/vPC and node management in
    AccessMixin (clients/nautobot_access.py); NTP/DNS/SNMP/COOP/ISIS/fault/
    syslog in FabricPolicyMixin (clients/nautobot_fabric.py)."""

    def __init__(self, url: str, token: str) -> None:
        self._url = url
        self._token = token
        self._api: pynautobot.api | None = None

    @property
    def api(self) -> pynautobot.api:
        if self._api is None:
            self._api = pynautobot.api(self._url, token=self._token)
        return self._api

    def pipeline_trigger(self, name: str = "gitlab-pipeline-trigger") -> dict:
        """{"url", "ref"} of the webhook Nautobot itself uses to start the GitLab pipeline.

        The URL holds the pipeline trigger token: it is for GitLabClient.trigger_pipeline only and
        must never be returned to a caller, logged or put in an error.
        """
        try:
            hooks = list(self.api.extras.webhooks.filter(name=name))
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        if not hooks:
            raise NautobotError(f"Nautobot has no webhook named '{name}', so there is nothing to start a pipeline with")
        if len(hooks) > 1:
            raise NautobotError(f"Nautobot has more than one webhook named '{name}'")
        hook = hooks[0]
        if not hook.enabled:
            raise NautobotError(f"Nautobot's webhook '{name}' is disabled")
        body = hook.body_template or ""
        try:
            ref = json.loads(body).get("ref")
        except (ValueError, AttributeError):
            found = re.search(r'"ref"\s*:\s*"([^"{}]+)"', body)
            ref = found.group(1) if found else None
        if not ref:
            raise NautobotError(f"Nautobot's webhook '{name}' names no branch (\"ref\") in its body template")
        return {"url": hook.payload_url, "ref": ref}

    def create_tenant(self, name: str, description: str = "") -> dict:
        """Create a Tenant object -- the same shape a human editing the
        Nautobot UI would produce (ADR-018: no intermediate intent schema).
        """
        try:
            tenant = self.api.tenancy.tenants.create(
                name=name,
                description=description,
            )
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected tenant '{name}': {exc}") from exc
        except Exception as exc:  # noqa: BLE001 - network/auth failures, mapped uniformly
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return dict(tenant)

    def _get_tenant_or_raise(self, name: str):
        tenant = self.api.tenancy.tenants.get(name=name)
        if tenant is None:
            raise NautobotError(f"Tenant '{name}' not found in Nautobot")
        return tenant

    def mark_tenant_changed(self, tenant: str, tool: str) -> str:
        """Stamp the Tenant so that Nautobot's tenant webhook starts a pipeline.

        Only this one field is sent: Nautobot merges a PATCH's custom fields (write_results.py
        relies on the same), so no other field is rewritten, and the webhook reports exactly
        `last_intent_change` as changed. The time makes every stamp differ from the last.
        """
        stamp = f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} {tool}"
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            tenant_obj.update({"custom_fields": {INTENT_CHANGE_FIELD: stamp}})
        except NautobotError:
            raise
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected the change mark on tenant '{tenant}': {exc}") from exc
        except Exception as exc:  # noqa: BLE001 - network/auth failures, mapped uniformly
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return stamp

    def _get_status(self, content_type: str):
        """Look up the 'Active' Status object for a given content type --
        every object-creation tool below needs one and Nautobot has no
        universal default."""
        status = self.api.extras.statuses.get(name="Active", content_types=content_type)
        if status is None:
            raise NautobotError(f"No 'Active' Status found for content type '{content_type}'")
        return status

    def _get_or_create_device_role(self, name: str):
        roles = self.api.extras.roles.filter(name=name)
        role = next(iter(roles), None)
        if role is None:
            role = self.api.extras.roles.create(name=name, color="0047ab", content_types=["dcim.device"])
        return role

    def _get_or_create_device_type(self, model: str):
        manufacturer = self.api.dcim.manufacturers.get(name="Cisco")
        if manufacturer is None:
            manufacturer = self.api.dcim.manufacturers.create(name="Cisco")
        device_type = self.api.dcim.device_types.get(model=model)
        if device_type is None:
            device_type = self.api.dcim.device_types.create(
                manufacturer=manufacturer.id,
                model=model,
                slug=model.lower().replace(" ", "-")[:50],
                u_height=1,
                is_full_depth=False,
            )
        return device_type

    def create_fabric_device(
        self, name: str, node_id: int, serial: str = "", role: str = "leaf",
        pod_id: int = 1, location: str = "Isolated Lab Site",
        model: str = "Nexus 9000v", description: str = ""
    ) -> dict:
        """Create or update a leaf/spine switch in Nautobot DCIM.

        Writes BOTH `aci_node_id` and `aci_pod_id`. The pod field existed in
        Nautobot's schema from the start but was never written here, so
        every device carried a node ID with no pod and the generator had to
        assume pod 1 -- see the fabric-inventory note in ADR-020.
        """
        try:
            device = self.api.dcim.devices.get(name=name)
            status = self._get_status("dcim.device")
            device_role = self._get_or_create_device_role(role)
            device_type = self._get_or_create_device_type(model)
            location_obj = self.api.dcim.locations.get(name=location)
            if location_obj is None:
                raise NautobotError(f"Location '{location}' not found")
            fields = {"aci_node_id": node_id, "aci_pod_id": pod_id}
            payload = {
                "name": name, "device_type": device_type.id, "status": status.id,
                "role": device_role.id, "location": location_obj.id,
                "serial": serial, "comments": description, "custom_fields": fields,
            }
            if device is None:
                device = self.api.dcim.devices.create(**payload)
            else:
                device.update(payload)
            return dict(device)
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected device '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc

    def create_fabric_interface(self, device: str, name: str, description: str = "", enabled: bool = True) -> dict:
        try:
            device_obj = self.api.dcim.devices.get(name=device)
            if device_obj is None:
                raise NautobotError(f"Device '{device}' not found")
            interface = self.api.dcim.interfaces.get(name=name, device_id=device_obj.id)
            status = self._get_status("dcim.interface")
            payload = {"device": device_obj.id, "name": name, "type": "1000base-t", "status": status.id, "description": description, "enabled": enabled}
            if interface is None:
                interface = self.api.dcim.interfaces.create(**payload)
            else:
                interface.update(payload)
            return dict(interface)
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected interface '{device}:{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc

    def _get_or_create_namespace(self, tenant_name: str):
        """Namespace-per-tenant convention already established by
        nautobot_ssot's ACI adapter (`load_vrfs()`: VRF namespace = the
        owning Tenant's own name, except `inb`/`oob` which use `Global`) --
        reuse the exact same convention here so VRFs/Prefixes created via
        MCP tools land in the same namespace nautobot_ssot itself would use.
        """
        namespace = self.api.ipam.namespaces.get(name=tenant_name)
        if namespace is None:
            namespace = self.api.ipam.namespaces.create(name=tenant_name)
        return namespace

    def create_vrf(self, tenant: str, name: str, description: str = "") -> dict:
        """Create a VRF (ADR-020 Phase A item 1 coverage) -- a first-class
        Nautobot ipam.vrf object, tenant-scoped. Namespace defaults to
        Nautobot's own "Global" if left unset, but the ACI SSoT convention
        (and this tool, to stay consistent) uses a per-tenant namespace --
        see `_get_or_create_namespace()`."""
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            namespace_obj = self._get_or_create_namespace(tenant_obj.name)
            vrf = self.api.ipam.vrfs.create(
                name=name,
                tenant=tenant_obj.id,
                namespace=namespace_obj.id,
                description=description,
            )
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected VRF '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return dict(vrf)

    def create_bridge_domain(
        self, tenant: str, vrf: str, name: str, gateway_ip: str | None = None, subnet_scope: str = "private", description: str = "", l3outs: list[str] | None = None
    ) -> dict:
        """Create a Bridge Domain (ADR-020 Phase A item 1 coverage). BD
        identity is derived from a Prefix's description
        (`"ACI Bridge Domain: <bd>:<tenant>"`, see transformer.py's module
        docstring) -- Nautobot has no separate first-class BD object, so
        this creates that Prefix plus its VRF assignment
        (ipam.vrfprefixassignment, a separate M2M model -- Prefix's own API
        has no direct `vrfs` write field).
        """
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            vrf_obj = self.api.ipam.vrfs.get(name=vrf, tenant_id=tenant_obj.id)
            if vrf_obj is None:
                raise NautobotError(f"VRF '{vrf}' not found in tenant '{tenant}'")
            # Must match the VRF's own namespace (Nautobot rejects a Prefix
            # whose namespace differs from its assigned VRF's namespace) --
            # reuse the same per-tenant convention create_vrf() uses.
            namespace_obj = self._get_or_create_namespace(tenant_obj.name)
            status_obj = self._get_status("ipam.prefix")
            # transformer.py's _BD_DESCRIPTION_RE expects the tenant name
            # WITHOUT the "ACI:" namespace prefix nautobot-ssot adds to the
            # Tenant object's own .name (matches every BD nautobot-ssot
            # itself has ever written, e.g. "...:new-app-bd:new-app-tenant").
            bare_tenant_name = tenant_obj.name[4:] if tenant_obj.name.startswith("ACI:") else tenant_obj.name
            no_subnet = gateway_ip is None
            bd_description = f"ACI Bridge Domain: {name}:{bare_tenant_name}"
            if no_subnet:
                bd_description += " -- no-subnet"
            elif subnet_scope != "private":
                bd_description += f" -- subnet-scope:{subnet_scope}"
            if description:
                bd_description = f"{bd_description} -- {description}"
            if no_subnet:
                prefix, placeholder = self._no_subnet_placeholder(tenant_obj, name)
            else:
                prefix, placeholder = self.api.ipam.prefixes.get(prefix=gateway_ip, tenant_id=tenant_obj.id), gateway_ip
            if prefix is None:
                prefix = self.api.ipam.prefixes.create(
                    prefix=placeholder,
                    tenant=tenant_obj.id,
                    namespace=namespace_obj.id,
                    status=status_obj.id,
                    description=bd_description,
                    custom_fields=_bd_custom_fields(gateway_ip, l3outs),
                )
                self.api.ipam.vrf_prefix_assignments.create(vrf=vrf_obj.id, prefix=prefix.id)
            else:
                prefix.update({"description": bd_description, "custom_fields": _bd_custom_fields(gateway_ip, l3outs)})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected bridge domain '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return dict(prefix)

    def _no_subnet_placeholder(self, tenant_obj, name: str):
        """(this BD's own placeholder Prefix or None, the placeholder to use).

        A BD without a subnet is a /32 from 192.0.2.0/24 (TEST-NET-1) whose
        description says `-- no-subnet`. Until 2026-12-11 it was always
        192.0.2.0/32, so a second one in the same tenant found the first one's
        Prefix and rewrote it: the first BD was renamed and the new one kept the
        old BD's VRF. Each BD now gets the first free /32, and finds its own by name.
        """
        used = set()
        for p in self.api.ipam.prefixes.filter(tenant_id=tenant_obj.id):
            used.add(str(p.prefix))
            if intent_refs.bd_name_for_prefix(str(p.prefix), p.description) == name:
                if intent_refs.parse_bd_description(p.description or "")[0]:
                    return p, str(p.prefix)
        for host in range(256):
            candidate = f"192.0.2.{host}/32"
            if candidate not in used:
                return None, candidate
        raise NautobotError("No free placeholder left in 192.0.2.0/24 for a bridge domain without a subnet")

    # ------------------------------------------------------------------
    # VXLAN EVPN (ADR-021) -- separate methods, not a shared code path with
    # the ACI methods above, since the underlying Nautobot object shapes
    # differ: EVPN's Bridge Domain IS a VLAN directly (not a Prefix-
    # description encoding), and VNIs are plain-integer Custom Fields set
    # at creation time, not derived after the fact.
    # ------------------------------------------------------------------

    def create_evpn_vrf(self, tenant: str, name: str, l3_vni: int, description: str = "") -> dict:
        """Create a VRF for the EVPN domain, with its L3 VNI set directly
        via the `evpn_l3_vni` Custom Field (ADR-021 §2)."""
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            namespace_obj = self._get_or_create_namespace(tenant_obj.name)
            vrf = self.api.ipam.vrfs.create(
                name=name,
                tenant=tenant_obj.id,
                namespace=namespace_obj.id,
                description=description,
                custom_fields={"evpn_l3_vni": l3_vni},
            )
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected VRF '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return dict(vrf)

    def create_evpn_bridge_domain(
        self, tenant: str, vrf: str, name: str, vlan_id: int, l2_vni: int, description: str = ""
    ) -> dict:
        """Create a Bridge Domain for the EVPN domain -- a Nautobot VLAN
        object directly (ADR-021 §2), with its L2 VNI and VRF association
        set via Custom Fields (`evpn_l2_vni`, `evpn_vrf`)."""
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            vrf_obj = self.api.ipam.vrfs.get(name=vrf, tenant_id=tenant_obj.id)
            if vrf_obj is None:
                raise NautobotError(f"VRF '{vrf}' not found in tenant '{tenant}'")
            status_obj = self._get_status("ipam.vlan")
            vlan = self.api.ipam.vlans.create(
                name=name,
                vid=vlan_id,
                tenant=tenant_obj.id,
                status=status_obj.id,
                description=description,
                custom_fields={"evpn_l2_vni": l2_vni, "evpn_vrf": vrf},
            )
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected bridge domain '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return dict(vlan)

    def create_epg(
        self,
        tenant: str,
        application_profile: str,
        bridge_domain: str,
        name: str,
        vid: int,
        subnet: str | None = None,
        subnet_scope: str = "private",
        provided_contracts: list[str] | None = None,
        consumed_contracts: list[str] | None = None,
        description: str = "",
    ) -> dict:
        """Create an EPG (ADR-020 Phase A item 2 coverage) -- modeled as a
        Nautobot VLAN with `aci_application_profile`/`aci_epg_bridge_domain`
        Custom Fields set (the opt-in pattern `_build_application_profiles()`
        reads)."""
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            # The generator does not check this either: an EPG naming a BD that
            # does not exist was only caught at terraform plan, as an invalid
            # index into aci_bridge_domain.this.
            known = sorted({bd["name"] for bd in self._tenant_bridge_domains(tenant_obj)})
            if bridge_domain not in known:
                raise NautobotError(
                    f"Bridge domain '{bridge_domain}' does not exist in tenant '{tenant}' "
                    f"(known: {', '.join(known) or 'none'}). Nothing was written."
                )
            status_obj = self._get_status("ipam.vlan")
            fields = {
                "aci_application_profile": application_profile,
                "aci_epg_bridge_domain": bridge_domain,
            }
            if subnet:
                fields["aci_epg_subnets"] = {"subnets": [{"ip": subnet, "scope": [subnet_scope]}]}
            if provided_contracts or consumed_contracts:
                fields["aci_epg_contracts"] = {
                    "provided": list(provided_contracts or []),
                    "consumed": list(consumed_contracts or []),
                }
            vlan = self.api.ipam.vlans.get(name=name, tenant_id=tenant_obj.id)
            if vlan is None:
                vlan = self.api.ipam.vlans.create(
                    name=name,
                    vid=vid,
                    tenant=tenant_obj.id,
                    status=status_obj.id,
                    description=description,
                    custom_fields=fields,
                )
            else:
                vlan.update({"vid": vid, "description": description, "custom_fields": fields})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected EPG '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return dict(vlan)

    def bind_epg_domain(
        self,
        tenant: str,
        application_profile: str,
        epg: str,
        domain: str,
        domain_type: str,
        resolution_immediacy: str | None = None,
        deployment_immediacy: str | None = None,
    ) -> dict:
        """Bind an existing EPG to a Physical or VMM Domain (ADR-020 Phase D
        follow-on coverage) -- appends/replaces one entry in the `domains`
        list of the EPG's own `aci_epg_domains` Custom Field (the EPG is
        modeled as a Nautobot VLAN, same as `create_epg`). Merge-not-replace,
        same convention as `create_aep`'s domains list: re-binding the same
        (domain, domain_type) pair updates immediacy settings in place
        instead of appending a duplicate."""
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            vlan = self.api.ipam.vlans.get(
                name=epg, tenant_id=tenant_obj.id, cf_aci_application_profile=application_profile
            )
            if vlan is None:
                raise NautobotError(f"EPG '{epg}' not found in tenant '{tenant}' / application profile '{application_profile}'")

            existing = dict(vlan.custom_fields or {}).get("aci_epg_domains") or {}
            domains = list(existing.get("domains") or [])

            entry = {"name": domain, "domain_type": domain_type}
            if resolution_immediacy:
                entry["resolution_immediacy"] = resolution_immediacy
            if deployment_immediacy:
                entry["deployment_immediacy"] = deployment_immediacy

            domains = [d for d in domains if not (d.get("name") == domain and d.get("domain_type") == domain_type)]
            domains.append(entry)

            vlan.update({"custom_fields": {"aci_epg_domains": {**existing, "domains": domains}}})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected domain binding for EPG '{epg}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"tenant": tenant, "application_profile": application_profile, "epg": epg, "domains": domains}

    def create_contract(
        self,
        tenant: str,
        name: str,
        filter_name: str,
        scope: str = "context",
        ether_type: str = "ip",
        ip_protocol: str = "unspecified",
        description: str = "",
        subject_name: str | None = None,
    ) -> dict:
        """Create a Contract (ADR-020 Phase A item 3 coverage) -- appends
        one Contract (with a single Subject binding `filter_name`) into the
        Tenant's `aci_contracts` JSON Custom Field. Creating the same Filter
        name twice is a no-op (reused, not duplicated); creating the same
        Contract name twice appends a second entry -- callers should check
        `get_tenant_status` first if idempotency across repeated calls
        matters.
        """
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            existing = dict(tenant_obj.custom_fields or {}).get("aci_contracts") or {}
            filters = list(existing.get("filters") or [])
            contracts = list(existing.get("contracts") or [])

            if not any(f.get("name") == filter_name for f in filters):
                filters.append(
                    {
                        "name": filter_name,
                        "entries": [{"name": "default", "ether_type": ether_type, "ip_protocol": ip_protocol}],
                    }
                )

            contract_entry: dict = {
                "name": name,
                "scope": scope,
                "subjects": [{"name": subject_name or f"{name}-subj", "filters": [filter_name]}],
            }
            if description:
                contract_entry["description"] = description
            # Replace rather than append. Appending a second entry with the
            # same name makes Terraform fail outright with "Duplicate object
            # key" in local.contracts -- measured 2026-09-16 when
            # FileServices_Ct was created twice.
            for i, c in enumerate(contracts):
                if c.get("name") == name:
                    contracts[i] = contract_entry
                    break
            else:
                contracts.append(contract_entry)

            tenant_obj.update({"custom_fields": {"aci_contracts": {"filters": filters, "contracts": contracts}}})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected contract '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"tenant": tenant, "contract": name, "filter": filter_name, "filters": filters, "contracts": contracts}

    def create_filter(self, tenant: str, name: str, entries: list[dict], description: str = "") -> dict:
        """Append a Filter with full vzEntry attribute depth into the
        Tenant's `aci_contracts` Custom Field. Re-creating an existing
        Filter name replaces its entry list rather than duplicating it."""
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            existing = dict(tenant_obj.custom_fields or {}).get("aci_contracts") or {}
            filters = list(existing.get("filters") or [])
            contracts = list(existing.get("contracts") or [])

            entry: dict = {"name": name, "entries": entries}
            if description:
                entry["description"] = description

            filters = [f for f in filters if f.get("name") != name]
            filters.append(entry)

            tenant_obj.update({"custom_fields": {"aci_contracts": {"filters": filters, "contracts": contracts}}})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected filter '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"tenant": tenant, "filter": name, "entries": entries}

    def create_filter_entry(self, tenant: str, filter_name: str, entry: dict) -> dict:
        """Append one vzEntry to an existing Filter. Re-adding the same entry
        name replaces it in place."""
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            existing = dict(tenant_obj.custom_fields or {}).get("aci_contracts") or {}
            filters = list(existing.get("filters") or [])
            contracts = list(existing.get("contracts") or [])

            target = next((f for f in filters if f.get("name") == filter_name), None)
            if target is None:
                raise NautobotError(
                    f"Filter '{filter_name}' not found in tenant '{tenant}'. Create it first with create_filter."
                )

            entries = [e for e in list(target.get("entries") or []) if e.get("name") != entry["name"]]
            entries.append(entry)
            target["entries"] = entries

            tenant_obj.update({"custom_fields": {"aci_contracts": {"filters": filters, "contracts": contracts}}})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected filter entry '{entry.get('name')}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"tenant": tenant, "filter": filter_name, "entries": target["entries"]}

    def create_contract_subject(self, tenant: str, contract: str, subject: dict,
                                service_graph: str | None = None) -> dict:
        """Append a Subject to an existing Contract. Re-adding the same
        subject name replaces it in place.

        service_graph (2026-12-08): None keeps the graph of the subject being
        replaced (a new subject gets none), a name attaches that graph, ''
        removes it. Before this, re-sending a redirect subject to change its
        filters dropped the graph without a word, and traffic that was meant
        to go through the firewall was permitted directly instead.
        """
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            custom_fields = copy.deepcopy(dict(tenant_obj.custom_fields or {}))
            existing = custom_fields.get("aci_contracts") or {}
            subject = dict(subject)
            filters = list(existing.get("filters") or [])
            contracts = list(existing.get("contracts") or [])

            target = next((c for c in contracts if c.get("name") == contract), None)
            if target is None:
                raise NautobotError(
                    f"Contract '{contract}' not found in tenant '{tenant}'. Create it first with create_contract."
                )

            known = {f.get("name") for f in filters}
            missing = [f for f in subject["filters"] if f not in known]
            if missing:
                raise NautobotError(
                    f"Filter(s) {missing} not found in tenant '{tenant}'. Create them first with create_filter."
                )

            old = next((s for s in target.get("subjects") or [] if s.get("name") == subject["name"]), None)
            if service_graph is None:
                if old and old.get("service_graph"):
                    subject["service_graph"] = old["service_graph"]
            elif service_graph:
                graphs = (custom_fields.get("aci_l4l7_services") or {}).get("service_graphs") or []
                graph = next((g for g in graphs if g.get("name") == service_graph), None)
                if graph is None:
                    raise NautobotError(
                        f"Service graph '{service_graph}' not found in tenant '{tenant}'. "
                        "Create it first with create_service_graph."
                    )
                if graph.get("contract") and graph["contract"] != contract:
                    raise NautobotError(
                        f"Service graph '{service_graph}' is deployed for contract '{graph['contract']}' "
                        f"(its device selection policy names that contract), not '{contract}'. "
                        f"Add the subject to '{graph['contract']}', or build a graph for '{contract}'."
                    )
                subject["service_graph"] = service_graph

            subjects = [s for s in list(target.get("subjects") or []) if s.get("name") != subject["name"]]
            subjects.append(subject)
            target["subjects"] = subjects

            tenant_obj.update({"custom_fields": {"aci_contracts": {"filters": filters, "contracts": contracts}}})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected contract subject '{subject.get('name')}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"tenant": tenant, "contract": contract, "subjects": target["subjects"],
                "service_graph": subject.get("service_graph")}

    def bind_epg_contract(
        self, tenant: str, application_profile: str, epg: str, contract: str, relation: str
    ) -> dict:
        """Bind a Contract to an EPG as provider or consumer -- appends to the
        EPG's own `aci_epg_contracts` Custom Field (the EPG is modeled as a
        Nautobot VLAN, same as `create_epg`/`bind_epg_domain`)."""
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            vlan = self.api.ipam.vlans.get(
                name=epg, tenant_id=tenant_obj.id, cf_aci_application_profile=application_profile
            )
            if vlan is None:
                raise NautobotError(
                    f"EPG '{epg}' not found in tenant '{tenant}' / application profile '{application_profile}'"
                )

            existing = dict(vlan.custom_fields or {}).get("aci_epg_contracts") or {}
            provided = list(existing.get("provided") or [])
            consumed = list(existing.get("consumed") or [])

            bucket = provided if relation == "provided" else consumed
            if contract not in bucket:
                bucket.append(contract)

            vlan.update({"custom_fields": {"aci_epg_contracts": {"provided": provided, "consumed": consumed}}})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected contract binding for EPG '{epg}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"tenant": tenant, "epg": epg, "provided": provided, "consumed": consumed}

    def create_l3out(
        self,
        tenant: str,
        vrf: str,
        name: str,
        external_epg_name: str,
        subnet: str = "0.0.0.0/0",
        description: str = "",
    ) -> dict:
        """Create an L3Out (ADR-020 Phase A item 4 coverage, logical-only
        scope) -- appends one L3Out (with one External EPG + subnet) into
        the Tenant's `aci_l3outs` JSON Custom Field. Deliberately no
        physical interface/OSPF/BGP attachment -- see ADR-020's Phase A
        item 4 writeup for why (this simulator has zero real leaf/spine
        interface data available, confirmed via direct APIC API query)."""
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            existing = dict(tenant_obj.custom_fields or {}).get("aci_l3outs") or {}
            l3outs = list(existing.get("l3outs") or [])

            l3out_entry: dict = {
                "name": name,
                "vrf": vrf,
                "external_epgs": [
                    {"name": external_epg_name, "subnets": [{"ip": subnet, "scope": ["import-security"]}]}
                ],
            }
            if description:
                l3out_entry["description"] = description
            l3outs.append(l3out_entry)

            tenant_obj.update({"custom_fields": {"aci_l3outs": {"l3outs": l3outs}}})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected L3Out '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"tenant": tenant, "l3out": name, "external_epg": external_epg_name, "l3outs": l3outs}

    # Ported from copilot/aci-platform-comparison (2026-09-08) -- physical/
    # protocol L3Out (node/interface profiles, BGP/OSPF peers) and VRF
    # route-leak intent. See Platform-Status-and-Pending-Items.md: the
    # L3Out/BGP/OSPF portion is plan-validated only on this simulator (no
    # real `pathep-[...]` interface data).
    def _update_l3out_entry(self, tenant: str, l3out: str, update: dict) -> dict:
        tenant_obj = self._get_tenant_or_raise(tenant)
        fields = dict(tenant_obj.custom_fields or {})
        data = dict(fields.get("aci_l3outs") or {})
        entries = list(data.get("l3outs") or [])
        target = next((item for item in entries if item.get("name") == l3out), None)
        if target is None:
            raise NautobotError(f"L3Out '{l3out}' not found in tenant '{tenant}'")
        target.update(update)
        fields["aci_l3outs"] = {"l3outs": entries}
        tenant_obj.update({"custom_fields": fields})
        return {"tenant": tenant, "l3out": l3out, **update}

    def create_protocol_l3out(self, tenant: str, name: str, vrf: str, domain: str, protocol: str, description: str = "", external_epgs: list[dict] | None = None) -> dict:
        tenant_obj = self._get_tenant_or_raise(tenant)
        fields = dict(tenant_obj.custom_fields or {})
        data = dict(fields.get("aci_l3outs") or {})
        entries = list(data.get("l3outs") or [])
        if any(item.get("name") == name for item in entries):
            raise NautobotError(f"L3Out '{name}' already exists in tenant '{tenant}'")
        entry = {"name": name, "vrf": vrf, "domain": domain, "protocol": protocol, "external_epgs": list(external_epgs or [])}
        if description: entry["description"] = description
        entries.append(entry)
        fields["aci_l3outs"] = {"l3outs": entries}
        tenant_obj.update({"custom_fields": fields})
        return {"tenant": tenant, "l3out": name, "protocol": protocol}

    def create_whole_l3out(self, tenant: str, l3out: dict) -> dict:
        """One whole L3Out in one write (one webhook, one pipeline). Refuses a name already there."""
        tenant_obj = self._get_tenant_or_raise(tenant)
        fields = dict(tenant_obj.custom_fields or {})
        entries = copy.deepcopy(list((fields.get("aci_l3outs") or {}).get("l3outs") or []))  # deepcopy: see create_l3out_node_profile
        if any(item.get("name") == l3out["name"] for item in entries):
            raise NautobotError(f"L3Out '{l3out['name']}' already exists in tenant '{tenant}'")
        entries.append(copy.deepcopy(l3out))
        fields["aci_l3outs"] = {"l3outs": entries}
        tenant_obj.update({"custom_fields": fields})
        return {"tenant": tenant, "l3out": l3out["name"]}

    def create_l3out_node_profile(self, tenant: str, l3out: str, name: str, nodes: list[dict]) -> dict:
        tenant_obj = self._get_tenant_or_raise(tenant)
        fields = dict(tenant_obj.custom_fields or {})
        # deepcopy, NOT list(): pynautobot diffs the record against its own
        # cached state to decide what to PATCH. list() is a SHALLOW copy, so
        # mutating an l3out dict inside it mutates the record's cached copy
        # too -- the diff then sees no change and silently sends nothing,
        # while the tool still reports success. Measured 2026-09-16: a
        # create_l3out_node_profile call over the real MCP protocol returned
        # OK and wrote no node_profiles key at all.
        entries = copy.deepcopy(list((fields.get("aci_l3outs") or {}).get("l3outs") or []))
        target = next(item for item in entries if item.get("name") == l3out)
        profiles = list(target.get("node_profiles") or [])
        profile = next((item for item in profiles if item.get("name") == name), None)
        if profile is None:
            profiles.append({"name": name, "nodes": nodes})
        else:
            profile["nodes"] = nodes
        target["node_profiles"] = profiles
        fields["aci_l3outs"] = {"l3outs": entries}
        tenant_obj.update({"custom_fields": fields})
        return {"tenant": tenant, "l3out": l3out, "node_profile": name}

    def create_l3out_interface_profile(self, tenant: str, l3out: str, node_profile: str, name: str, interfaces: list[dict]) -> dict:
        tenant_obj = self._get_tenant_or_raise(tenant)
        fields = dict(tenant_obj.custom_fields or {})
        # deepcopy, NOT list(): pynautobot diffs the record against its own
        # cached state to decide what to PATCH. list() is a SHALLOW copy, so
        # mutating an l3out dict inside it mutates the record's cached copy
        # too -- the diff then sees no change and silently sends nothing,
        # while the tool still reports success. Measured 2026-09-16: a
        # create_l3out_node_profile call over the real MCP protocol returned
        # OK and wrote no node_profiles key at all.
        entries = copy.deepcopy(list((fields.get("aci_l3outs") or {}).get("l3outs") or []))
        target = next(item for item in entries if item.get("name") == l3out)
        profile = next(item for item in target.get("node_profiles", []) if item.get("name") == node_profile)
        interface_profiles = list(profile.get("interface_profiles") or [])
        existing = next((item for item in interface_profiles if item.get("name") == name), None)
        if existing is None:
            interface_profiles.append({"name": name, "interfaces": interfaces})
        else:
            existing["interfaces"] = interfaces
        profile["interface_profiles"] = interface_profiles
        fields["aci_l3outs"] = {"l3outs": entries}
        tenant_obj.update({"custom_fields": fields})
        return {"tenant": tenant, "l3out": l3out, "interface_profile": name}

    def create_l3out_interface(self, tenant: str, l3out: str, node_profile: str, interface_profile: str, **interface) -> dict:
        tenant_obj = self._get_tenant_or_raise(tenant)
        fields = dict(tenant_obj.custom_fields or {})
        # deepcopy, NOT list(): pynautobot diffs the record against its own
        # cached state to decide what to PATCH. list() is a SHALLOW copy, so
        # mutating an l3out dict inside it mutates the record's cached copy
        # too -- the diff then sees no change and silently sends nothing,
        # while the tool still reports success. Measured 2026-09-16: a
        # create_l3out_node_profile call over the real MCP protocol returned
        # OK and wrote no node_profiles key at all.
        entries = copy.deepcopy(list((fields.get("aci_l3outs") or {}).get("l3outs") or []))
        target = next(item for item in entries if item.get("name") == l3out)
        profile = next(item for item in target.get("node_profiles", []) if item.get("name") == node_profile)
        interface_profile_obj = next(item for item in profile.get("interface_profiles", []) if item.get("name") == interface_profile)
        interfaces = list(interface_profile_obj.get("interfaces") or [])
        identity = (interface.get("node_id"), interface.get("module"), interface.get("port"))
        interfaces = [item for item in interfaces if (item.get("node_id"), item.get("module"), item.get("port")) != identity]
        interfaces.append(interface)
        interface_profile_obj["interfaces"] = interfaces
        fields["aci_l3outs"] = {"l3outs": entries}
        tenant_obj.update({"custom_fields": fields})
        return {"tenant": tenant, "l3out": l3out, "interface": interface}

    def create_bgp_peer(self, tenant: str, l3out: str, node_profile: str, interface_profile: str, interface_key: str, **peer) -> dict:
        peer["interface_key"] = interface_key
        tenant_obj = self._get_tenant_or_raise(tenant)
        fields = dict(tenant_obj.custom_fields or {})
        # deepcopy, NOT list(): pynautobot diffs the record against its own
        # cached state to decide what to PATCH. list() is a SHALLOW copy, so
        # mutating an l3out dict inside it mutates the record's cached copy
        # too -- the diff then sees no change and silently sends nothing,
        # while the tool still reports success. Measured 2026-09-16: a
        # create_l3out_node_profile call over the real MCP protocol returned
        # OK and wrote no node_profiles key at all.
        entries = copy.deepcopy(list((fields.get("aci_l3outs") or {}).get("l3outs") or []))
        target = next(item for item in entries if item.get("name") == l3out)
        profile = next(item for item in target.get("node_profiles", []) if item.get("name") == node_profile)
        interface_profile_obj = next(item for item in profile.get("interface_profiles", []) if item.get("name") == interface_profile)
        interface_obj = next(item for item in interface_profile_obj.get("interfaces", []) if item.get("interface_key") == interface_key)
        if peer.get("password_ref") is None:
            peer.pop("password_ref", None)
        # A peer is its address on this interface: the same address again replaces it in place
        # (it used to be appended, leaving two peers with one address).
        peers = [p for p in interface_obj.get("bgp_peers") or [] if p.get("ip") != peer.get("ip")]
        peers.append(peer)
        interface_obj["bgp_peers"] = peers
        fields["aci_l3outs"] = {"l3outs": entries}
        tenant_obj.update({"custom_fields": fields})
        return {"tenant": tenant, "l3out": l3out, "bgp_peer": peer}

    def create_ospf_interface(self, tenant: str, l3out: str, interface_key: str, **ospf) -> dict:
        ospf["interface_key"] = interface_key
        return self._update_l3out_entry(tenant, l3out, {"ospf_interfaces": [ospf]})

    def create_ospf_interface_policy(self, tenant: str, name: str, network_type: str = "broadcast", hello_interval: int = 10, dead_interval: int = 40, passive: bool = False, authentication_type: str | None = None, authentication_secret_ref: str | None = None, authentication_key_id: int | None = None, cost: int | None = None, priority: int | None = None, description: str = "") -> dict:
        tenant_obj = self._get_tenant_or_raise(tenant)
        fields = dict(tenant_obj.custom_fields or {})
        data = dict(fields.get("aci_ospf_interface_policies") or {})
        policies = list(data.get("policies") or [])
        if any(p.get("name") == name for p in policies):
            raise NautobotError(f"OSPF interface policy '{name}' already exists in tenant '{tenant}'")
        entry = {"name": name, "network_type": network_type, "hello_interval": hello_interval, "dead_interval": dead_interval, "passive": passive}
        if authentication_type: entry["authentication_type"] = authentication_type
        if authentication_secret_ref: entry["authentication_secret_ref"] = authentication_secret_ref
        if authentication_key_id is not None: entry["authentication_key_id"] = authentication_key_id
        if cost is not None: entry["cost"] = cost
        if priority is not None: entry["priority"] = priority
        if description: entry["description"] = description
        policies.append(entry)
        fields["aci_ospf_interface_policies"] = {"policies": policies}
        tenant_obj.update({"custom_fields": fields})
        return {"tenant": tenant, "ospf_interface_policy": entry}

    def create_vrf_route_leak(
        self,
        tenant: str,
        name: str,
        source_vrf: str,
        destination_vrf: str,
        subnet: str,
        allow_l3out_advertisement: bool = False,
        description: str = "",
    ) -> dict:
        """Create a shared-services/L3Out route-leak intent entry on the
        Tenant's aci_vrf_route_leaks JSON Custom Field."""
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            source_obj = self.api.ipam.vrfs.get(name=source_vrf, tenant_id=tenant_obj.id)
            destination_obj = self.api.ipam.vrfs.get(name=destination_vrf, tenant_id=tenant_obj.id)
            if source_obj is None:
                raise NautobotError(f"Source VRF '{source_vrf}' not found in tenant '{tenant}'")
            if destination_obj is None:
                raise NautobotError(f"Destination VRF '{destination_vrf}' not found in tenant '{tenant}'")

            custom_fields = copy.deepcopy(dict(tenant_obj.custom_fields or {}))  # never edit the record's own data (2026-11-27)
            existing = dict(custom_fields.get("aci_vrf_route_leaks") or {})
            route_leaks = list(existing.get("route_leaks") or [])
            if any(item.get("name") == name for item in route_leaks):
                raise NautobotError(f"VRF route leak '{name}' already exists in tenant '{tenant}'")

            entry: dict = {
                "name": name,
                "source_vrf": source_vrf,
                "destination_vrf": destination_vrf,
                "subnet": subnet,
                "allow_l3out_advertisement": allow_l3out_advertisement,
            }
            if description:
                entry["description"] = description
            route_leaks.append(entry)
            custom_fields["aci_vrf_route_leaks"] = {"route_leaks": route_leaks}
            tenant_obj.update({"custom_fields": custom_fields})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected VRF route leak '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"tenant": tenant, "route_leak": name, "route_leaks": route_leaks}

    # ------------------------------------------------------------------
    # ACI Access/Fabric Policies (ADR-020 Phase B) -- fabric-wide, not
    # Tenant-scoped, so all four live in one JSON Custom Field
    # (`aci_fabric_policies`) on the Location representing the ACI
    # fabric/site, per transformer.py's `_build_fabric_and_access_
    # policies()`. Same read-merge-write pattern as create_contract/
    # create_l3out above, just keyed by Location instead of Tenant.
    # ------------------------------------------------------------------

    # The Custom Field every ACI fabric-wide policy lives in. Used to pick the
    # right Location when several exist.
    _ACI_FABRIC_FIELD = "aci_fabric_policies"

    def _get_location_or_raise(self, name: str | None = None):
        """Resolve the Nautobot Location holding this fabric's intent.

        `name` given: behaves exactly as before, so any explicit caller is
        unaffected.

        `name` omitted: resolved at call time rather than from a hardcoded
        default. A Location name is a fact about the environment, not about
        the code -- this lab's is 'Isolated Lab Site' and the upstream lab's
        is 'ACI-Lab', so a literal default was always wrong for one of the
        two, and eight tools were unusable here as a result (2026-09-17).

        Resolution prefers a Location that already carries ACI intent, so
        adding a Location for an unrelated project (a Catalyst Center site,
        say) does not make ACI tools ambiguous. Genuine ambiguity is an
        error naming the candidates, never a guess.
        """
        if name is not None:
            location = self.api.dcim.locations.get(name=name)
            if location is None:
                raise NautobotError(f"Location '{name}' not found in Nautobot")
            return location

        try:
            locations = list(self.api.dcim.locations.all())
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc

        if not locations:
            raise NautobotError(
                "No Nautobot Location exists. Create one to hold the fabric's "
                "ACI intent, or pass location= explicitly."
            )

        with_aci = [
            loc for loc in locations
            if (dict(loc.custom_fields or {}).get(self._ACI_FABRIC_FIELD) or {})
        ]
        candidates = with_aci or locations

        if len(candidates) == 1:
            return candidates[0]

        names = ", ".join(sorted(str(loc.name) for loc in candidates))
        qualifier = "carry ACI fabric policies" if with_aci else "exist"
        raise NautobotError(
            f"{len(candidates)} Locations {qualifier} ({names}) -- pass location= "
            "to say which one this belongs to. Refusing to guess, because "
            "writing fabric intent to the wrong site is silent and hard to spot."
        )

    def create_vlan_pool(
        self,
        location: str | None,
        name: str,
        alloc_mode: str,
        range_from: int,
        range_to: int,
        range_alloc_mode: str | None = None,
        role: str = "external",
        description: str = "",
    ) -> dict:
        """Create/extend a VLAN Pool (ADR-020 Phase B coverage). Appends one
        encap range into the named pool; creates the pool first if it
        doesn't already exist for this Location."""
        try:
            location_obj = self._get_location_or_raise(location)
            existing = dict(location_obj.custom_fields or {}).get("aci_fabric_policies") or {}
            vlan_pools = list(existing.get("vlan_pools") or [])

            pool = next((p for p in vlan_pools if p.get("name") == name), None)
            new_range: dict = {"from": range_from, "to": range_to}
            if range_alloc_mode:
                new_range["alloc_mode"] = range_alloc_mode
            if role:
                new_range["role"] = role

            if pool is None:
                pool = {"name": name, "alloc_mode": alloc_mode, "ranges": [new_range]}
                if description:
                    pool["description"] = description
                vlan_pools.append(pool)
            else:
                # Same range twice is a no-op in APIC but a "Duplicate object
                # key" in local.vlan_pool_ranges, which is keyed by
                # pool/from -- measured 2026-09-16 (ExtL3_Pool 51-60 three
                # times across three calls).
                ranges = pool.setdefault("ranges", [])
                if not any(r.get("from") == range_from and r.get("to") == range_to for r in ranges):
                    ranges.append(new_range)

            location_obj.update({"custom_fields": {"aci_fabric_policies": {**existing, "vlan_pools": vlan_pools}}})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected VLAN Pool '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"location": location_obj.name, "vlan_pool": name, "vlan_pools": vlan_pools}

    def create_physical_domain(self, location: str | None, name: str, vlan_pool: str | None = None) -> dict:
        """Create a Physical Domain (ADR-020 Phase B coverage), optionally
        bound to an existing VLAN Pool. Creating the same name twice
        appends a second entry -- callers should check the existing
        `aci_fabric_policies` Custom Field first if idempotency matters."""
        try:
            location_obj = self._get_location_or_raise(location)
            existing = dict(location_obj.custom_fields or {}).get("aci_fabric_policies") or {}
            physical_domains = list(existing.get("physical_domains") or [])

            entry: dict = {"name": name}
            if vlan_pool:
                entry["vlan_pool"] = vlan_pool
            physical_domains.append(entry)

            location_obj.update(
                {"custom_fields": {"aci_fabric_policies": {**existing, "physical_domains": physical_domains}}}
            )
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected Physical Domain '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"location": location_obj.name, "physical_domain": name, "physical_domains": physical_domains}

    def create_aep(self, location: str | None, name: str, domains: list[str] | None = None) -> dict:
        """Create/extend an Attachable Access Entity Profile (ADR-020 Phase
        B coverage). Domains are merged (not replaced) if the AEP already
        exists for this Location."""
        try:
            location_obj = self._get_location_or_raise(location)
            existing = dict(location_obj.custom_fields or {}).get("aci_fabric_policies") or {}
            # Deep copy: the AEP dicts below are edited, and editing the record's own Custom
            # Field data before update() is the pynautobot shallow-copy failure (2026-09-16) --
            # the change to an EXISTING AEP was never sent (found 2026-11-26, PBR NIP D6).
            aeps = copy.deepcopy(list(existing.get("aeps") or []))
            domains = domains or []

            aep = next((a for a in aeps if a.get("name") == name), None)
            if aep is None:
                aeps.append({"name": name, "domains": list(domains)})
            else:
                # dict.fromkeys dedupes, but a domain may now be a dict
                # ({name, type}) which is unhashable. Key on the rendered
                # identity instead so a physical and an L3 domain sharing a
                # name stay distinct.
                def _key(d):
                    return (d["name"], d.get("type", "physical")) if isinstance(d, dict) else (d, "physical")

                seen: dict = {}
                for d in [*aep.get("domains", []), *domains]:
                    seen.setdefault(_key(d), d)
                merged = list(seen.values())
                aep["domains"] = merged

            location_obj.update({"custom_fields": {"aci_fabric_policies": {**existing, "aeps": aeps}}})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected AEP '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"location": location_obj.name, "aep": name, "aeps": aeps}

    def create_pod_policy_group(
        self, location: str | None, name: str, bgp_route_reflector_policy: str | None = None
    ) -> dict:
        """Create/update a Pod Policy Group (ADR-020 Phase E coverage) in the
        Location's `aci_fabric_policies` Custom Field. Re-creating the same
        name updates it in place rather than appending a duplicate."""
        try:
            location_obj = self._get_location_or_raise(location)
            existing = dict(location_obj.custom_fields or {}).get("aci_fabric_policies") or {}
            groups = list(existing.get("pod_policy_groups") or [])

            entry: dict = {"name": name}
            if bgp_route_reflector_policy:
                entry["bgp_route_reflector_policy"] = bgp_route_reflector_policy

            groups = [g for g in groups if g.get("name") != name]
            groups.append(entry)

            location_obj.update(
                {"custom_fields": {"aci_fabric_policies": {**existing, "pod_policy_groups": groups}}}
            )
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected Pod Policy Group '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"location": location_obj.name, "pod_policy_group": name, "pod_policy_groups": groups}

    def create_leaf_interface_policy_group(self, location: str | None, name: str, aep: str | None = None) -> dict:
        """Create a Leaf Interface Policy Group (ADR-020 Phase B coverage),
        optionally bound to an existing AEP."""
        try:
            location_obj = self._get_location_or_raise(location)
            existing = dict(location_obj.custom_fields or {}).get("aci_fabric_policies") or {}
            groups = list(existing.get("leaf_interface_policy_groups") or [])

            entry: dict = {"name": name}
            if aep:
                entry["aep"] = aep
            # Refuse a duplicate rather than appending one. Appending produced
            # three ExtL3_IPG entries across three calls (2026-09-16), and a
            # duplicate name makes Terraform fail outright with "Duplicate
            # object key" in local.leaf_interface_policy_groups -- the same
            # failure the ACI:Sales DB_BD debris caused in Phase D.
            if any(g.get("name") == name for g in groups):
                raise NautobotError(
                    f"Leaf Interface Policy Group '{name}' already exists on "
                    f"Location '{location}'"
                )
            # Selectors name their policy group, and main.tf resolves the name
            # against both access-port and PC/vPC groups -- so the two may not
            # share a name.
            if any(g.get("name") == name for g in existing.get("pc_vpc_policy_groups") or []):
                raise NautobotError(
                    f"'{name}' is already a PC/vPC policy group on Location '{location_obj.name}'"
                )
            groups.append(entry)

            location_obj.update(
                {"custom_fields": {"aci_fabric_policies": {**existing, "leaf_interface_policy_groups": groups}}}
            )
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected Leaf Interface Policy Group '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"location": location_obj.name, "leaf_interface_policy_group": name, "leaf_interface_policy_groups": groups}

    # Ported from copilot/aci-platform-comparison (2026-09-08). Not ported:
    # create_aaep (superseded by create_aep above), bind_epg_to_physical_
    # domain/bind_epg_to_vmm_domain (superseded by bind_epg_domain below).
    def _append_location_fabric_policy(self, location: str | None, key: str, entry: dict) -> dict:
        location_obj = self._get_location_or_raise(location)
        custom_fields = dict(location_obj.custom_fields or {})
        policies = copy.deepcopy(dict(custom_fields.get("aci_fabric_policies") or {}))
        values = list(policies.get(key) or [])
        if any(item.get("name") == entry.get("name") for item in values):
            raise NautobotError(f"{key} object '{entry.get('name')}' already exists on Location '{location}'")
        values.append(entry)
        policies[key] = values
        custom_fields["aci_fabric_policies"] = policies
        location_obj.update({"custom_fields": custom_fields})
        return {"location": location_obj.name, key: entry}

    def create_leaf_interface_profile(self, location: str | None, name: str, node_id: int, pod_id: int = 1, description: str = "") -> dict:
        entry = {"name": name, "node_id": node_id, "pod_id": pod_id}
        if description: entry["description"] = description
        return self._append_location_fabric_policy(location, "leaf_interface_profiles", entry)

    def create_interface_selector(self, location: str | None, name: str, leaf_interface_profile: str, policy_group: str, module: int, port: int) -> dict:
        entry = {"name": name, "leaf_interface_profile": leaf_interface_profile, "policy_group": policy_group, "module": module, "port": port}
        return self._append_location_fabric_policy(location, "interface_selectors", entry)

    def _merge_location_named_entry(self, location: str | None, key: str, name: str, update: dict) -> dict:
        location_obj = self._get_location_or_raise(location)
        custom_fields = dict(location_obj.custom_fields or {})
        policies = copy.deepcopy(dict(custom_fields.get("aci_fabric_policies") or {}))
        values = list(policies.get(key) or [])
        target = next((item for item in values if item.get("name") == name), None)
        if target is None:
            target = {"name": name}
            values.append(target)
        target.update(update)
        policies[key] = values
        custom_fields["aci_fabric_policies"] = policies
        location_obj.update({"custom_fields": custom_fields})
        return {"location": location_obj.name, key: target}

    def create_access_port_profile(self, location: str | None, name: str, description: str = "") -> dict:
        update = {"description": description} if description else {}
        return self._merge_location_named_entry(location, "access_port_profiles", name, update)

    def create_access_port_selector(self, location: str | None, access_port_profile: str, name: str, policy_group: str, selector_type: str = "range") -> dict:
        location_obj = self._get_location_or_raise(location)
        fields = dict(location_obj.custom_fields or {})
        # deepcopy for the same reason as create_l3out_node_profile: pynautobot
        # diffs the record against its own cached state, and a shallow copy
        # means editing a nested profile/selector edits that cache too, so the
        # diff sees nothing and the write silently does nothing while the tool
        # reports success. Measured 2026-09-16: create_access_port_selector
        # returned OK and no Ext_Nexus selector appeared.
        policies = copy.deepcopy(dict(fields.get("aci_fabric_policies") or {}))
        profiles = list(policies.get("access_port_profiles") or [])
        profile = next((p for p in profiles if p.get("name") == access_port_profile), None)
        if profile is None:
            raise NautobotError(f"Access Port Profile '{access_port_profile}' not found on Location '{location}'")
        selectors = list(profile.get("selectors") or [])
        selector = next((s for s in selectors if s.get("name") == name), None)
        if selector is None:
            selectors.append({"name": name, "policy_group": policy_group, "selector_type": selector_type})
        else:
            selector.update({"policy_group": policy_group, "selector_type": selector_type})
        profile["selectors"] = selectors
        policies["access_port_profiles"] = profiles
        fields["aci_fabric_policies"] = policies
        location_obj.update({"custom_fields": fields})
        return {"location": location_obj.name, "access_port_profile": access_port_profile, "selector": name}

    def create_access_port_block(self, location: str | None, access_port_profile: str, selector: str, name: str, from_card: int, from_port: int, to_card: int | None = None, to_port: int | None = None) -> dict:
        location_obj = self._get_location_or_raise(location)
        fields = dict(location_obj.custom_fields or {})
        # deepcopy for the same reason as create_l3out_node_profile: pynautobot
        # diffs the record against its own cached state, and a shallow copy
        # means editing a nested profile/selector edits that cache too, so the
        # diff sees nothing and the write silently does nothing while the tool
        # reports success. Measured 2026-09-16: create_access_port_selector
        # returned OK and no Ext_Nexus selector appeared.
        policies = copy.deepcopy(dict(fields.get("aci_fabric_policies") or {}))
        profiles = list(policies.get("access_port_profiles") or [])
        profile = next((p for p in profiles if p.get("name") == access_port_profile), None)
        if profile is None: raise NautobotError(f"Access Port Profile '{access_port_profile}' not found on Location '{location}'")
        selector_obj = next((s for s in profile.get("selectors", []) if s.get("name") == selector), None)
        if selector_obj is None: raise NautobotError(f"Access Port Selector '{selector}' not found in profile '{access_port_profile}'")
        block = {"name": name, "from_card": from_card, "from_port": from_port, "to_card": to_card or from_card, "to_port": to_port or from_port}
        blocks = list(selector_obj.get("blocks") or [])
        blocks = [b for b in blocks if b.get("name") != name] + [block]
        selector_obj["blocks"] = blocks
        policies["access_port_profiles"] = profiles
        fields["aci_fabric_policies"] = policies
        location_obj.update({"custom_fields": fields})
        return {"location": location_obj.name, "access_port_profile": access_port_profile, "selector": selector, "block": block}

    def create_leaf_profile(self, location: str | None, name: str, access_port_profiles: list[str], description: str = "") -> dict:
        update = {"access_port_profiles": list(access_port_profiles)}
        if description: update["description"] = description
        return self._merge_location_named_entry(location, "leaf_profiles", name, update)

    def create_leaf_selector(self, location: str | None, leaf_profile: str, name: str, selector_type: str = "range") -> dict:
        location_obj = self._get_location_or_raise(location)
        fields = dict(location_obj.custom_fields or {})
        # deepcopy for the same reason as create_l3out_node_profile: pynautobot
        # diffs the record against its own cached state, and a shallow copy
        # means editing a nested profile/selector edits that cache too, so the
        # diff sees nothing and the write silently does nothing while the tool
        # reports success. Measured 2026-09-16: create_access_port_selector
        # returned OK and no Ext_Nexus selector appeared.
        policies = copy.deepcopy(dict(fields.get("aci_fabric_policies") or {}))
        profiles = list(policies.get("leaf_profiles") or [])
        profile = next((p for p in profiles if p.get("name") == leaf_profile), None)
        if profile is None: raise NautobotError(f"Leaf Profile '{leaf_profile}' not found on Location '{location}'")
        selectors = list(profile.get("selectors") or [])
        selector = next((s for s in selectors if s.get("name") == name), None)
        if selector is None: selectors.append({"name": name, "selector_type": selector_type})
        else: selector["selector_type"] = selector_type
        profile["selectors"] = selectors
        policies["leaf_profiles"] = profiles
        fields["aci_fabric_policies"] = policies
        location_obj.update({"custom_fields": fields})
        return {"location": location_obj.name, "leaf_profile": leaf_profile, "selector": name}

    def create_leaf_node_block(self, location: str | None, leaf_profile: str, selector: str, name: str, from_node: int, to_node: int | None = None) -> dict:
        location_obj = self._get_location_or_raise(location)
        fields = dict(location_obj.custom_fields or {})
        # deepcopy for the same reason as create_l3out_node_profile: pynautobot
        # diffs the record against its own cached state, and a shallow copy
        # means editing a nested profile/selector edits that cache too, so the
        # diff sees nothing and the write silently does nothing while the tool
        # reports success. Measured 2026-09-16: create_access_port_selector
        # returned OK and no Ext_Nexus selector appeared.
        policies = copy.deepcopy(dict(fields.get("aci_fabric_policies") or {}))
        profiles = list(policies.get("leaf_profiles") or [])
        profile = next((p for p in profiles if p.get("name") == leaf_profile), None)
        if profile is None: raise NautobotError(f"Leaf Profile '{leaf_profile}' not found on Location '{location}'")
        selector_obj = next((s for s in profile.get("selectors", []) if s.get("name") == selector), None)
        if selector_obj is None: raise NautobotError(f"Leaf Selector '{selector}' not found in profile '{leaf_profile}'")
        block = {"name": name, "from_node": from_node, "to_node": to_node or from_node}
        blocks = [b for b in selector_obj.get("node_blocks", []) if b.get("name") != name] + [block]
        selector_obj["node_blocks"] = blocks
        policies["leaf_profiles"] = profiles
        fields["aci_fabric_policies"] = policies
        location_obj.update({"custom_fields": fields})
        return {"location": location_obj.name, "leaf_profile": leaf_profile, "selector": selector, "block": block}

    def _update_epg_custom_fields(self, tenant: str, application_profile: str, epg: str, update: dict) -> dict:
        tenant_obj = self._get_tenant_or_raise(tenant)
        epg_obj = self.api.ipam.vlans.get(name=epg, tenant_id=tenant_obj.id)
        if epg_obj is None:
            raise NautobotError(f"EPG '{epg}' not found in tenant '{tenant}'")
        fields = dict(epg_obj.custom_fields or {})
        if fields.get("aci_application_profile") != application_profile:
            raise NautobotError(f"EPG '{epg}' is not associated with Application Profile '{application_profile}'")
        fields.update(update)
        epg_obj.update({"custom_fields": fields})
        return {"tenant": tenant, "application_profile": application_profile, "epg": epg, **update}

    def create_static_path_binding(
        self, tenant: str, application_profile: str, epg: str, pod_id: int, node_id: int,
        encap: str, mode: str = "regular", module: int | None = None, port: int | None = None,
        path_type: str = "port", node_id2: int | None = None, policy_group: str | None = None,
        location: str | None = None,
    ) -> dict:
        """Add one static path to an EPG -- a port, a port-channel or a vPC.

        Appends. The same path bound again replaces only itself (a new encap,
        say). Until 2026-10-12 this method wrote a one-element list, so every
        call silently unbound every earlier path of the EPG.
        """
        path: dict = {"pod_id": pod_id, "node_id": node_id, "encap": encap, "mode": mode}
        if path_type == "port":
            path.update({"module": module, "port": port})
        else:
            path.update({"path_type": path_type, "policy_group": policy_group})
            if path_type == "vpc":
                path["node_id2"] = node_id2
            self._check_bundle_path(location, path)

        tenant_obj = self._get_tenant_or_raise(tenant)
        epg_obj = self.api.ipam.vlans.get(name=epg, tenant_id=tenant_obj.id)
        if epg_obj is None:
            raise NautobotError(f"EPG '{epg}' not found in tenant '{tenant}'")
        fields = copy.deepcopy(dict(epg_obj.custom_fields or {}))
        if fields.get("aci_application_profile") != application_profile:
            raise NautobotError(f"EPG '{epg}' is not associated with Application Profile '{application_profile}'")
        identity = intent_refs.static_path_identity(path)
        paths = [p for p in fields.get("aci_static_paths") or [] if intent_refs.static_path_identity(p) != identity]
        paths.append(path)
        fields["aci_static_paths"] = paths
        epg_obj.update({"custom_fields": fields})
        return {"tenant": tenant, "application_profile": application_profile, "epg": epg,
                "static_path": path, "aci_static_paths": paths}

    def _check_bundle_path(self, location: str | None, path: dict) -> None:
        """A PC/vPC binding names a policy group and (for vPC) a leaf pair.
        Both must already be declared, and match -- otherwise APIC stores a
        path that never resolves and raises no error at apply time."""
        location_obj = self._get_location_or_raise(location)
        fabric = dict(location_obj.custom_fields or {}).get("aci_fabric_policies") or {}
        groups = {g.get("name"): g for g in fabric.get("pc_vpc_policy_groups") or []}
        group = groups.get(path["policy_group"])
        if group is None:
            raise NautobotError(
                f"PC/vPC policy group '{path['policy_group']}' does not exist on Location '{location_obj.name}' "
                f"(known: {', '.join(sorted(groups)) or 'none'}) -- create it with create_pc_vpc_policy_group"
            )
        if group.get("bundle_type") != path["path_type"]:
            raise NautobotError(
                f"Policy group '{path['policy_group']}' is a {group.get('bundle_type')} group, "
                f"but this is a {path['path_type']} binding"
            )
        if path["path_type"] == "vpc":
            pair = {int(path["node_id"]), int(path["node_id2"])}
            domains = fabric.get("vpc_domains") or []
            if not any({int(d.get("node1", -1)), int(d.get("node2", -1))} == pair for d in domains):
                have = ", ".join(f"{d.get('name')} ({d.get('node1')}-{d.get('node2')})" for d in domains) or "none"
                raise NautobotError(
                    f"No vPC domain pairs nodes {sorted(pair)} (vPC domains: {have}) -- create it with create_vpc_domain"
                )

    def create_vmm_domain(
        self,
        location: str | None,
        name: str,
        controller_name: str | None = None,
        host_or_ip: str | None = None,
        root_cont_name: str | None = None,
        vendor: str = "VMware",
        vlan_pool: str | None = None,
        credential_name: str | None = None,
        dvs_version: str = "unmanaged",
    ) -> dict:
        """Create a VMM Domain with its Controller (ADR-020 Phase D
        coverage), optionally bound to an existing VLAN Pool. The
        Controller's actual vCenter username/password are deliberately NOT
        accepted here -- they are supplied at `terraform apply` time via
        sensitive Terraform variables (`vmm_vcenter_username`/
        `vmm_vcenter_password`), never persisted in this Custom Field,
        matching the APIC's own `aci_username`/`aci_password` handling.
        `credential_name` only reserves the ACI Credential object's own
        name (e.g. for GUI display); it is not a secret."""
        try:
            location_obj = self._get_location_or_raise(location)
            existing = dict(location_obj.custom_fields or {}).get("aci_fabric_policies") or {}
            vmm_domains = list(existing.get("vmm_domains") or [])

            entry: dict = {"name": name, "vendor": vendor}
            # Only emit a controller when one was asked for. main.tf builds
            # aci_vmm_controller solely for domains carrying this key, so a
            # domain without it never reaches toward vCenter.
            if controller_name:
                entry["controller"] = {
                    "name": controller_name,
                    "host_or_ip": host_or_ip,
                    "root_cont_name": root_cont_name,
                    "dvs_version": dvs_version,
                }
            if vlan_pool:
                entry["vlan_pool"] = vlan_pool
            if credential_name:
                entry["credential"] = {"name": credential_name}
            vmm_domains.append(entry)

            location_obj.update({"custom_fields": {"aci_fabric_policies": {**existing, "vmm_domains": vmm_domains}}})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected VMM Domain '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"location": location_obj.name, "vmm_domain": name, "vmm_domains": vmm_domains}

    def create_security_domain(self, location: str | None, name: str, description: str = "") -> dict:
        """Create a Security Domain (ADR-020 Phase F coverage) -- a purely
        additive, fabric-wide named object in the aci_aaa_policies Custom
        Field on Location, same pattern as create_physical_domain."""
        try:
            location_obj = self._get_location_or_raise(location)
            existing = dict(location_obj.custom_fields or {}).get("aci_aaa_policies") or {}
            domains = list(existing.get("security_domains") or [])

            entry: dict = {"name": name}
            if description:
                entry["description"] = description
            domains.append(entry)

            location_obj.update({"custom_fields": {"aci_aaa_policies": {**existing, "security_domains": domains}}})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected Security Domain '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"location": location_obj.name, "security_domain": name, "security_domains": domains}

    def create_local_user(
        self,
        location: str | None,
        name: str,
        email: str = "",
        first_name: str = "",
        last_name: str = "",
        phone: str = "",
        account_status: str = "active",
        security_domain: str | None = None,
        role: str | None = None,
        priv_type: str | None = None,
    ) -> dict:
        """Create a Local User (ADR-020 Phase F coverage), optionally bound
        to one Security Domain + Role. The password is deliberately NOT
        accepted here -- it is supplied at `terraform apply` time via the
        sensitive `local_user_passwords` Terraform variable, keyed by this
        user's name, matching create_vmm_domain's credential handling."""
        try:
            location_obj = self._get_location_or_raise(location)
            existing = dict(location_obj.custom_fields or {}).get("aci_aaa_policies") or {}
            local_users = list(existing.get("local_users") or [])

            entry: dict = {"name": name, "account_status": account_status}
            if email:
                entry["email"] = email
            if first_name:
                entry["first_name"] = first_name
            if last_name:
                entry["last_name"] = last_name
            if phone:
                entry["phone"] = phone
            if security_domain:
                domain_entry: dict = {"name": security_domain}
                if role:
                    role_entry: dict = {"name": role}
                    if priv_type:
                        role_entry["priv_type"] = priv_type
                    domain_entry["roles"] = [role_entry]
                entry["security_domains"] = [domain_entry]
            local_users.append(entry)

            location_obj.update({"custom_fields": {"aci_aaa_policies": {**existing, "local_users": local_users}}})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected Local User '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"location": location_obj.name, "local_user": name, "local_users": local_users}

    # Ported from copilot/aci-platform-comparison (2026-09-08) -- L4-L7/
    # PBR/Service Graph client methods, genuinely new and non-overlapping.
    def _get_epg_or_raise(self, tenant_obj, name: str):
        epg = self.api.ipam.vlans.get(name=name, tenant_id=tenant_obj.id)
        if epg is None:
            raise NautobotError(f"EPG '{name}' not found in tenant '{tenant_obj.name}'")
        custom_fields = dict(epg.custom_fields or {})
        if not custom_fields.get("aci_application_profile") or not custom_fields.get("aci_epg_bridge_domain"):
            raise NautobotError(f"VLAN '{name}' in tenant '{tenant_obj.name}' is not an ACI EPG")
        return epg

    def _update_l4l7_services(self, tenant_obj, entry_type: str, entry: dict) -> list[dict]:
        custom_fields = copy.deepcopy(dict(tenant_obj.custom_fields or {}))  # never edit the record's own data (2026-11-27)
        services = dict(custom_fields.get("aci_l4l7_services") or {})
        entries = list(services.get(entry_type) or [])
        if any(item.get("name") == entry["name"] for item in entries):
            raise NautobotError(f"{entry_type[:-1].replace('_', ' ').title()} '{entry['name']}' already exists in tenant '{tenant_obj.name}'")
        entries.append(entry)
        services[entry_type] = entries
        custom_fields["aci_l4l7_services"] = services
        tenant_obj.update({"custom_fields": custom_fields})
        return entries

    def update_l4l7_device(self, tenant: str, name: str, device_type: str | None = None,
                           physical_domain: str | None = None, vmm_domain: str | None = None,
                           description: str | None = None) -> dict:
        """Change a logical L4-L7 device's type with its domain, and/or its description, in place.
        Refused (nothing written) for an unknown device, values already set, or a type change while
        concrete devices exist: they identify their ports the other type's way (vNIC or leaf port)."""
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            custom_fields = copy.deepcopy(dict(tenant_obj.custom_fields or {}))
            services = dict(custom_fields.get("aci_l4l7_services") or {})
            devices = list(services.get("devices") or [])
            dev = next((d for d in devices if d.get("name") == name), None)
            if dev is None:
                known = ", ".join(d.get("name", "") for d in devices) or "none"
                raise NautobotError(f"L4-L7 device '{name}' not found in tenant '{tenant}' (known: {known})")
            changed = {}
            before_type = str(dev.get("device_type") or "VIRTUAL").upper()
            if device_type is not None:
                domain_key, domain = (("physical_domain", physical_domain) if device_type == "PHYSICAL"
                                      else ("vmm_domain", vmm_domain))
                if before_type != device_type or dev.get(domain_key) != domain:
                    if before_type != device_type and dev.get("concrete_devices"):
                        names = ", ".join(c.get("name", "") for c in dev["concrete_devices"])
                        raise NautobotError(
                            f"L4-L7 device '{name}' has concrete device(s) {names}: they identify ports the "
                            f"{before_type.lower()} way. Remove them before changing the type.")
                    changed["device_type"] = {"before": before_type, "after": device_type}
                    changed[domain_key] = {"before": dev.get(domain_key), "after": domain}
                    dev["device_type"] = device_type
                    dev[domain_key] = domain
                    dev.pop("vmm_domain" if device_type == "PHYSICAL" else "physical_domain", None)
                    if device_type == "PHYSICAL":
                        dev["trunking"] = False   # a VMM port-group option, invalid on a physical device
            if description is not None and (dev.get("description") or "") != description:
                changed["description"] = {"before": dev.get("description") or "", "after": description}
                dev["description"] = description
            if not changed:
                raise NautobotError(f"L4-L7 device '{name}' already has the values given: nothing to change")
            services["devices"] = devices
            custom_fields["aci_l4l7_services"] = services
            tenant_obj.update({"custom_fields": custom_fields})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected changing L4-L7 device '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"tenant": tenant, "l4l7_device": name, "changed": changed,
                "deploy": "Stored on the Tenant: the tenant webhook starts a pipeline. A type change may make "
                          "Terraform REPLACE the device; the plan job then stops until TF_ALLOW_REPLACE names it."}

    def create_l4l7_device(
        self,
        tenant: str,
        name: str,
        consumer_interface: str,
        provider_interface: str | None = None,
        service_type: str = "FW",
        device_type: str = "Virtual",
        function_type: str = "GoTo",
        managed: bool = False,
        context_aware: str = "single-Context",
        vmm_domain: str | None = None,
        physical_domain: str | None = None,
        trunking: bool = False,
        promiscuous_mode: bool = False,
        description: str = "",
    ) -> dict:
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            entry = {
                "name": name,
                "service_type": service_type,
                "device_type": device_type,
                "function_type": function_type,
                "managed": managed,
                "context_aware": context_aware,
                "trunking": trunking,
                "promiscuous_mode": promiscuous_mode,
                "logical_interfaces": [{"name": consumer_interface}],
            }
            if provider_interface:
                entry["logical_interfaces"].append({"name": provider_interface})
            if vmm_domain:
                entry["vmm_domain"] = vmm_domain
            if physical_domain:
                entry["physical_domain"] = physical_domain
            if description:
                entry["description"] = description
            devices = self._update_l4l7_services(tenant_obj, "devices", entry)
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected L4-L7 device '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"tenant": tenant, "device": name, "devices": devices}

    # ---------------------------------------------------------------
    # L3Out Logical Interface Profile sub-policies (2026-09-16).
    #
    # All five kinds share one JSON Custom Field, aci_interface_policies,
    # keyed by kind. One field rather than five: they are configured
    # together, and every extra Custom Field is another declaration that can
    # be forgotten -- which silently discards the write (finding F-01).
    # ---------------------------------------------------------------

    def _add_interface_policy(self, tenant: str, kind: str, entry: dict) -> list[dict]:
        """Append one policy to a tenant's aci_interface_policies[kind]."""
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            custom_fields = copy.deepcopy(dict(tenant_obj.custom_fields or {}))  # never edit the record's own data (2026-11-27)
            policies = dict(custom_fields.get("aci_interface_policies") or {})
            entries = list(policies.get(kind) or [])
            if any(e.get("name") == entry["name"] for e in entries):
                raise NautobotError(
                    f"{kind[:-1].replace('_', ' ')} '{entry['name']}' already exists "
                    f"in tenant '{tenant}'"
                )
            entries.append(entry)
            policies[kind] = entries
            custom_fields["aci_interface_policies"] = policies
            tenant_obj.update({"custom_fields": custom_fields})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected {kind} entry '{entry['name']}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return entries

    @staticmethod
    def _compact(fields: dict) -> dict:
        """Drop unset optional attributes so an omitted field means 'leave it
        to APIC' rather than writing an explicit null the generator would
        then pass to Terraform."""
        return {k: v for k, v in fields.items() if v is not None and v != ""}

    def create_nd_interface_policy(self, tenant: str, name: str, **attrs) -> dict:
        entry = self._compact({"name": name, **attrs})
        entries = self._add_interface_policy(tenant, "nd_interface_policies", entry)
        return {"tenant": tenant, "policy": name, "nd_interface_policies": entries}

    def create_dpp_policy(self, tenant: str, name: str, **attrs) -> dict:
        entry = self._compact({"name": name, **attrs})
        entries = self._add_interface_policy(tenant, "dpp_policies", entry)
        return {"tenant": tenant, "policy": name, "dpp_policies": entries}

    def create_pim_interface_policy(self, tenant: str, name: str, **attrs) -> dict:
        entry = self._compact({"name": name, **attrs})
        entries = self._add_interface_policy(tenant, "pim_interface_policies", entry)
        return {"tenant": tenant, "policy": name, "pim_interface_policies": entries}

    def create_igmp_interface_policy(self, tenant: str, name: str, **attrs) -> dict:
        entry = self._compact({"name": name, **attrs})
        entries = self._add_interface_policy(tenant, "igmp_interface_policies", entry)
        return {"tenant": tenant, "policy": name, "igmp_interface_policies": entries}

    def create_custom_qos_policy(self, tenant: str, name: str, **attrs) -> dict:
        # The two map lists are meaningful even when empty-ish, so they are
        # kept as given rather than run through _compact.
        entry: dict = {"name": name}
        for key in ("dscp_to_priority_maps", "dot1p_classifiers"):
            if attrs.get(key):
                entry[key] = attrs[key]
        if attrs.get("description"):
            entry["description"] = attrs["description"]
        entries = self._add_interface_policy(tenant, "custom_qos_policies", entry)
        return {"tenant": tenant, "policy": name, "custom_qos_policies": entries}

    def bind_l3out_interface_profile_policies(
        self,
        tenant: str,
        l3out: str,
        node_profile: str,
        interface_profile: str,
        **bindings,
    ) -> dict:
        """Set policy references and/or QoS priority on an existing Logical
        Interface Profile inside the tenant's aci_l3outs Custom Field.

        Edits in place rather than appending, like create_concrete_device, so
        it must refuse a profile that does not exist -- writing anyway would
        leave intent nothing reads.
        """
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            custom_fields = copy.deepcopy(dict(tenant_obj.custom_fields or {}))  # never edit the record's own data (2026-11-27)
            l3out_cf = dict(custom_fields.get("aci_l3outs") or {})
            # deepcopy for the same reason as create_l3out_node_profile above:
            # a shallow copy leaves pynautobot unable to see the change.
            l3outs = copy.deepcopy(list(l3out_cf.get("l3outs") or []))

            out = next((o for o in l3outs if o.get("name") == l3out), None)
            if out is None:
                known = ", ".join(sorted(o.get("name", "") for o in l3outs)) or "none"
                raise NautobotError(
                    f"L3Out '{l3out}' does not exist in tenant '{tenant}' (known: {known})"
                )

            node_profiles = list(out.get("node_profiles") or [])
            np = next((n for n in node_profiles if n.get("name") == node_profile), None)
            if np is None:
                known = ", ".join(sorted(n.get("name", "") for n in node_profiles)) or "none"
                raise NautobotError(
                    f"Node profile '{node_profile}' does not exist in L3Out '{l3out}' "
                    f"(known: {known})"
                )

            interface_profiles = list(np.get("interface_profiles") or [])
            ip = next((i for i in interface_profiles if i.get("name") == interface_profile), None)
            if ip is None:
                known = ", ".join(sorted(i.get("name", "") for i in interface_profiles)) or "none"
                raise NautobotError(
                    f"Interface profile '{interface_profile}' does not exist in node "
                    f"profile '{node_profile}' (known: {known})"
                )

            applied = {k: v for k, v in bindings.items() if v}
            ip.update(applied)
            if bindings.get("bfd_interface_policy") == "":
                ip.pop("bfd_interface_policy", None)
                applied["bfd_interface_policy"] = ""

            np["interface_profiles"] = interface_profiles
            out["node_profiles"] = node_profiles
            l3out_cf["l3outs"] = l3outs
            custom_fields["aci_l3outs"] = l3out_cf
            tenant_obj.update({"custom_fields": custom_fields})
        except pynautobot.RequestError as exc:
            raise NautobotError(
                f"Nautobot rejected policy binding on '{interface_profile}': {exc}"
            ) from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {
            "tenant": tenant,
            "l3out": l3out,
            "node_profile": node_profile,
            "interface_profile": interface_profile,
            "bound": applied,
            "profile": ip,
        }

    # ---------------------------------------------------------------
    # Route control (2026-09-16). Match rules live in their own Custom
    # Field because they are tenant-scoped; route maps hang off an L3Out
    # and are therefore written into aci_l3outs alongside it.
    # ---------------------------------------------------------------

    def create_match_rule(self, tenant: str, name: str, prefixes: list[dict], description: str = "") -> dict:
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            custom_fields = copy.deepcopy(dict(tenant_obj.custom_fields or {}))  # never edit the record's own data (2026-11-27)
            data = dict(custom_fields.get("aci_route_control") or {})
            rules = list(data.get("match_rules") or [])
            if any(r.get("name") == name for r in rules):
                raise NautobotError(f"Match rule '{name}' already exists in tenant '{tenant}'")
            entry: dict = {"name": name, "prefixes": prefixes}
            if description:
                entry["description"] = description
            rules.append(entry)
            data["match_rules"] = rules
            custom_fields["aci_route_control"] = data
            tenant_obj.update({"custom_fields": custom_fields})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected match rule '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"tenant": tenant, "match_rule": name, "match_rules": rules}

    def _get_l3out_or_raise(self, tenant_obj, custom_fields: dict, l3out: str):
        """Return (l3outs list, the named l3out dict) from a DEEPCOPIED
        aci_l3outs, so pynautobot can see the change (see
        create_l3out_node_profile's note)."""
        l3out_cf = dict(custom_fields.get("aci_l3outs") or {})
        l3outs = copy.deepcopy(list(l3out_cf.get("l3outs") or []))
        target = next((o for o in l3outs if o.get("name") == l3out), None)
        if target is None:
            known = ", ".join(sorted(o.get("name", "") for o in l3outs)) or "none"
            raise NautobotError(
                f"L3Out '{l3out}' does not exist in tenant '{tenant_obj.name}' (known: {known})"
            )
        return l3out_cf, l3outs, target

    def create_route_control_profile(
        self, tenant: str, l3out: str, name: str, contexts: list[dict],
        type: str = "global", description: str = "",
    ) -> dict:
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            custom_fields = copy.deepcopy(dict(tenant_obj.custom_fields or {}))  # never edit the record's own data (2026-11-27)
            l3out_cf, l3outs, target = self._get_l3out_or_raise(tenant_obj, custom_fields, l3out)

            profiles = list(target.get("route_control_profiles") or [])
            if any(pr.get("name") == name for pr in profiles):
                raise NautobotError(
                    f"Route map '{name}' already exists in L3Out '{l3out}' of tenant '{tenant}'"
                )
            entry: dict = {"name": name, "type": type, "contexts": contexts}
            if description:
                entry["description"] = description
            profiles.append(entry)
            target["route_control_profiles"] = profiles

            l3out_cf["l3outs"] = l3outs
            custom_fields["aci_l3outs"] = l3out_cf
            tenant_obj.update({"custom_fields": custom_fields})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected route map '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"tenant": tenant, "l3out": l3out, "route_control_profile": name, "route_control_profiles": profiles}

    def bind_external_epg_route_control_profile(
        self, tenant: str, l3out: str, external_epg: str,
        route_control_profile: str, direction: str = "export",
    ) -> dict:
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            custom_fields = copy.deepcopy(dict(tenant_obj.custom_fields or {}))  # never edit the record's own data (2026-11-27)
            l3out_cf, l3outs, target = self._get_l3out_or_raise(tenant_obj, custom_fields, l3out)

            epgs = list(target.get("external_epgs") or [])
            epg = next((e for e in epgs if e.get("name") == external_epg), None)
            if epg is None:
                known = ", ".join(sorted(e.get("name", "") for e in epgs)) or "none"
                raise NautobotError(
                    f"External EPG '{external_epg}' does not exist in L3Out '{l3out}' (known: {known})"
                )

            bindings = list(epg.get("route_control_profiles") or [])
            if any(bn.get("name") == route_control_profile and bn.get("direction") == direction
                   for bn in bindings):
                raise NautobotError(
                    f"Route map '{route_control_profile}' is already bound to external EPG "
                    f"'{external_epg}' for direction '{direction}'"
                )
            bindings.append({"name": route_control_profile, "direction": direction})
            epg["route_control_profiles"] = bindings
            target["external_epgs"] = epgs

            l3out_cf["l3outs"] = l3outs
            custom_fields["aci_l3outs"] = l3out_cf
            tenant_obj.update({"custom_fields": custom_fields})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected route map binding: {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {
            "tenant": tenant, "l3out": l3out, "external_epg": external_epg,
            "route_control_profile": route_control_profile, "direction": direction,
            "bindings": bindings,
        }

    def set_external_epg_subnet_scope(
        self, tenant: str, l3out: str, external_epg: str, ip: str, scope: list[str]
    ) -> dict:
        """Replace an existing external EPG subnet's scope flags in place."""
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            custom_fields = copy.deepcopy(dict(tenant_obj.custom_fields or {}))  # never edit the record's own data (2026-11-27)
            l3out_cf, l3outs, target = self._get_l3out_or_raise(tenant_obj, custom_fields, l3out)

            epgs = list(target.get("external_epgs") or [])
            epg = next((e for e in epgs if e.get("name") == external_epg), None)
            if epg is None:
                known = ", ".join(sorted(e.get("name", "") for e in epgs)) or "none"
                raise NautobotError(
                    f"External EPG '{external_epg}' does not exist in L3Out '{l3out}' (known: {known})"
                )

            subnets = list(epg.get("subnets") or [])
            subnet = next((sn for sn in subnets if sn.get("ip") == ip), None)
            if subnet is None:
                known = ", ".join(sorted(sn.get("ip", "") for sn in subnets)) or "none"
                raise NautobotError(
                    f"Subnet '{ip}' does not exist on external EPG '{external_epg}' (known: {known})"
                )

            previous = list(subnet.get("scope") or [])
            subnet["scope"] = list(scope)
            epg["subnets"] = subnets
            target["external_epgs"] = epgs

            l3out_cf["l3outs"] = l3outs
            custom_fields["aci_l3outs"] = l3out_cf
            tenant_obj.update({"custom_fields": custom_fields})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected scope change on '{ip}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"tenant": tenant, "l3out": l3out, "external_epg": external_epg,
                "ip": ip, "previous_scope": previous, "scope": list(scope)}

    def _get_external_epg_or_raise(self, tenant_obj, custom_fields, l3out, external_epg):
        l3out_cf, l3outs, target = self._get_l3out_or_raise(tenant_obj, custom_fields, l3out)
        epgs = list(target.get("external_epgs") or [])
        epg = next((e for e in epgs if e.get("name") == external_epg), None)
        if epg is None:
            known = ", ".join(sorted(e.get("name", "") for e in epgs)) or "none"
            raise NautobotError(
                f"External EPG '{external_epg}' does not exist in L3Out '{l3out}' (known: {known})"
            )
        return l3out_cf, l3outs, target, epgs, epg

    def bind_external_epg_contract(
        self, tenant: str, l3out: str, external_epg: str,
        provided_contracts: list[str] | None = None,
        consumed_contracts: list[str] | None = None,
    ) -> dict:
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            custom_fields = copy.deepcopy(dict(tenant_obj.custom_fields or {}))  # never edit the record's own data (2026-11-27)
            l3out_cf, l3outs, target, epgs, epg = self._get_external_epg_or_raise(
                tenant_obj, custom_fields, l3out, external_epg)

            for key, incoming in (("provided_contracts", provided_contracts or []),
                                  ("consumed_contracts", consumed_contracts or [])):
                current = list(epg.get(key) or [])
                current.extend(c for c in incoming if c not in current)
                if current:
                    epg[key] = current

            target["external_epgs"] = epgs
            l3out_cf["l3outs"] = l3outs
            custom_fields["aci_l3outs"] = l3out_cf
            tenant_obj.update({"custom_fields": custom_fields})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected contract binding: {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"tenant": tenant, "l3out": l3out, "external_epg": external_epg,
                "provided_contracts": epg.get("provided_contracts", []),
                "consumed_contracts": epg.get("consumed_contracts", [])}

    def add_external_epg_subnet(
        self, tenant: str, l3out: str, external_epg: str, ip: str,
        scope: list[str] | None = None, aggregate: list[str] | None = None,
    ) -> dict:
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            custom_fields = copy.deepcopy(dict(tenant_obj.custom_fields or {}))  # never edit the record's own data (2026-11-27)
            l3out_cf, l3outs, target, epgs, epg = self._get_external_epg_or_raise(
                tenant_obj, custom_fields, l3out, external_epg)

            subnets = list(epg.get("subnets") or [])
            if any(sn.get("ip") == ip for sn in subnets):
                raise NautobotError(
                    f"Subnet '{ip}' already exists on external EPG '{external_epg}' -- "
                    "use set_external_epg_subnet_scope to change its scope"
                )
            entry: dict = {"ip": ip, "scope": list(scope or ["import-security"])}
            if aggregate:
                entry["aggregate"] = list(aggregate)
            subnets.append(entry)
            epg["subnets"] = subnets

            target["external_epgs"] = epgs
            l3out_cf["l3outs"] = l3outs
            custom_fields["aci_l3outs"] = l3out_cf
            tenant_obj.update({"custom_fields": custom_fields})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected subnet '{ip}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"tenant": tenant, "l3out": l3out, "external_epg": external_epg,
                "ip": ip, "subnets": subnets}

    def add_match_rule_prefix(self, tenant: str, match_rule: str, **prefix) -> dict:
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            custom_fields = copy.deepcopy(dict(tenant_obj.custom_fields or {}))  # never edit the record's own data (2026-11-27)
            data = copy.deepcopy(dict(custom_fields.get("aci_route_control") or {}))
            rules = list(data.get("match_rules") or [])
            rule = next((r for r in rules if r.get("name") == match_rule), None)
            if rule is None:
                known = ", ".join(sorted(r.get("name", "") for r in rules)) or "none"
                raise NautobotError(
                    f"Match rule '{match_rule}' does not exist in tenant '{tenant}' (known: {known})"
                )
            prefixes = list(rule.get("prefixes") or [])
            ip = prefix["ip"]
            if any(p.get("ip") == ip for p in prefixes):
                raise NautobotError(f"Prefix '{ip}' is already in match rule '{match_rule}'")
            prefixes.append({k: v for k, v in prefix.items() if v not in (None, "")})
            rule["prefixes"] = prefixes
            data["match_rules"] = rules
            custom_fields["aci_route_control"] = data
            tenant_obj.update({"custom_fields": custom_fields})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected prefix on '{match_rule}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"tenant": tenant, "match_rule": match_rule, "prefixes": prefixes}

    def create_l3_domain(self, location: str | None, name: str, vlan_pool: str | None = None) -> dict:
        try:
            location_obj = self._get_location_or_raise(location)
            existing = dict(location_obj.custom_fields or {}).get("aci_fabric_policies") or {}
            access = dict(existing)
            domains = list(access.get("l3_domains") or [])
            if any(d.get("name") == name for d in domains):
                raise NautobotError(f"L3 domain '{name}' already exists at location '{location}'")
            entry: dict = {"name": name}
            if vlan_pool:
                entry["vlan_pool"] = vlan_pool
            domains.append(entry)
            location_obj.update({"custom_fields": {"aci_fabric_policies": {**access, "l3_domains": domains}}})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected L3 domain '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"location": location_obj.name, "l3_domain": name, "l3_domains": domains}

    def create_concrete_device(
        self,
        tenant: str,
        device: str,
        name: str,
        interfaces: list[dict],
        device_type: str = "VIRTUAL",
        vm_name: str | None = None,
        vmm_domain: str | None = None,
        vmm_controller: str | None = None,
        vendor: str = "VMware",
        description: str = "",
    ) -> dict:
        """Attach a concrete device (``vnsCDev``) to an existing logical L4-L7
        device and bind its interfaces to that device's logical interfaces.

        Unlike every other ``create_*`` here, this does not append a new
        top-level entry -- it edits an existing device entry in place, because
        a concrete device has no meaning apart from its parent. That means two
        things this method has to get right: the parent device must already
        exist (otherwise the write would silently create orphaned intent no
        generator reads), and each interface's ``logical_interface`` must name
        a real logical interface on that device (otherwise the LIf-to-CIf
        binding never happens and the device stays invalid for exactly the
        reason the concrete device was added to fix).
        """
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            custom_fields = copy.deepcopy(dict(tenant_obj.custom_fields or {}))  # never edit the record's own data (2026-11-27)
            services = dict(custom_fields.get("aci_l4l7_services") or {})
            devices = list(services.get("devices") or [])

            parent = next((d for d in devices if d.get("name") == device), None)
            if parent is None:
                known = ", ".join(sorted(d.get("name", "") for d in devices)) or "none"
                raise NautobotError(
                    f"L4-L7 device '{device}' does not exist in tenant '{tenant}' "
                    f"(known devices: {known}) -- create it with create_l4l7_device first"
                )

            concrete_devices = list(parent.get("concrete_devices") or [])
            if any(c.get("name") == name for c in concrete_devices):
                raise NautobotError(
                    f"Concrete device '{name}' already exists on L4-L7 device '{device}' "
                    f"in tenant '{tenant}'"
                )

            logical_interfaces = list(parent.get("logical_interfaces") or [])
            known_lifs = {li.get("name") for li in logical_interfaces}
            unknown = sorted({i["logical_interface"] for i in interfaces} - known_lifs)
            if unknown:
                raise NautobotError(
                    f"L4-L7 device '{device}' has no logical interface(s) "
                    f"{', '.join(unknown)} (it has: {', '.join(sorted(known_lifs)) or 'none'}). "
                    "The concrete interface must bind to one that exists, or APIC "
                    "leaves the device invalid with 'LIf has no relation to CIf'."
                )

            entry: dict = {"name": name}
            if description:
                entry["description"] = description
            if device_type.upper() == "VIRTUAL":
                entry["vm_name"] = vm_name
                # vnsRsCIfAttN resolves the VM's vNICs through this controller.
                # Built as a literal DN because the controller is an APIC object
                # this module does not own -- same convention main.tf already
                # uses for the physical domain relation.
                entry["vmm_controller_dn"] = f"uni/vmmp-{vendor}/dom-{vmm_domain}/ctrlr-{vmm_controller}"

            cifs: list[dict] = []
            for iface in interfaces:
                cif: dict = {"name": iface["name"]}
                if iface.get("vnic_name"):
                    cif["vnic_name"] = iface["vnic_name"]
                elif iface.get("path_type", "port") != "port":
                    # A PC / vPC: its policy group on one leaf or a pair (2026-11-27).
                    cif["path_type"] = iface["path_type"]
                    cif["node_id"] = iface["node_id"]
                    if iface.get("node_id2") is not None:
                        cif["node_id2"] = iface["node_id2"]
                    cif["pod_id"] = iface.get("pod_id", 1)
                    cif["policy_group"] = iface["policy_group"]
                else:
                    cif["node_id"] = iface["node_id"]
                    cif["pod_id"] = iface.get("pod_id", 1)
                    cif["module"] = iface.get("module", 1)
                    cif["port"] = iface["port"]
                if iface.get("encap"):
                    cif["encap"] = iface["encap"]
                cifs.append(cif)
            entry["interfaces"] = cifs

            # Wire each logical interface to the concrete interfaces backing it.
            # Referenced as "<concrete_device>/<interface>", the form main.tf's
            # relation_vns_rs_c_if_att_n lookup expects.
            for iface in interfaces:
                target = next(li for li in logical_interfaces if li["name"] == iface["logical_interface"])
                refs = list(target.get("concrete_interfaces") or [])
                ref = f"{name}/{iface['name']}"
                if ref not in refs:
                    refs.append(ref)
                target["concrete_interfaces"] = refs

            concrete_devices.append(entry)
            parent["concrete_devices"] = concrete_devices
            parent["logical_interfaces"] = logical_interfaces
            services["devices"] = devices
            custom_fields["aci_l4l7_services"] = services
            tenant_obj.update({"custom_fields": custom_fields})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected concrete device '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {
            "tenant": tenant,
            "device": device,
            "concrete_device": name,
            "concrete_devices": concrete_devices,
            "logical_interfaces": logical_interfaces,
        }

    def create_service_graph(
        self,
        tenant: str,
        name: str,
        contract: str,
        device: str,
        consumer_logical_interface: str,
        consumer_redirect_policy: str,
        provider_logical_interface: str,
        provider_redirect_policy: str,
        consumer_bridge_domain: str | None = None,
        provider_bridge_domain: str | None = None,
        node_name: str = "node-1",
        template_type: str = "FW_ROUTED",
        description: str = "",
    ) -> dict:
        """A connector's bridge domain is stored only when named (2026-12-11); unset, the generator
        derives it from the EPGs that consume / provide the contract. A named one must exist in the
        tenant, or the apply would fail on an undeclared BD -- refused before anything is written."""
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            named = [bd for bd in (consumer_bridge_domain, provider_bridge_domain) if bd]
            if named:
                known = {bd["name"] for bd in self._tenant_bridge_domains(tenant_obj)}
                for bd in named:
                    if bd not in known:
                        raise NautobotError(
                            f"Bridge domain '{bd}' for service graph '{name}' not found in tenant '{tenant}' "
                            f"(known: {', '.join(sorted(known)) or 'none'}). Nothing was written."
                        )
            entry = {
                "name": name,
                "contract": contract,
                "device": device,
                "consumer": {
                    "logical_interface": consumer_logical_interface,
                    "redirect_policy": consumer_redirect_policy,
                    "l3_destination": False,
                },
                "provider": {
                    "logical_interface": provider_logical_interface,
                    "redirect_policy": provider_redirect_policy,
                    "l3_destination": False,
                },
                "node_name": node_name,
                "template_type": template_type,
            }
            if consumer_bridge_domain:
                entry["consumer"]["bridge_domain"] = consumer_bridge_domain
            if provider_bridge_domain:
                entry["provider"]["bridge_domain"] = provider_bridge_domain
            if description:
                entry["description"] = description
            graphs = self._update_l4l7_services(tenant_obj, "service_graphs", entry)
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected service graph '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"tenant": tenant, "service_graph": name, "service_graphs": graphs}

    def create_pbr_health_group(self, tenant: str, name: str, description: str = "") -> dict:
        """Create a redirect health group. Destinations bound to one are
        tracked; unbound destinations keep receiving redirected traffic
        after they die."""
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            entry = {"name": name}
            if description:
                entry["description"] = description
            groups = self._update_l4l7_services(tenant_obj, "health_groups", entry)
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected health group '{name}': {exc}") from exc
        return {"tenant": tenant, "health_group": name, "health_groups": groups}

    def create_ip_sla_policy(
        self,
        tenant: str,
        name: str,
        sla_type: str = "icmp",
        frequency: int | None = None,
        port: int | None = None,
        detect_multiplier: int | None = None,
        timeout: int | None = None,
        threshold: int | None = None,
        description: str = "",
    ) -> dict:
        """Create an IP SLA monitoring policy -- the probe behind PBR health
        tracking."""
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            entry: dict = {"name": name, "sla_type": sla_type}
            for key, value in (
                ("frequency", frequency),
                ("port", port),
                ("detect_multiplier", detect_multiplier),
                ("timeout", timeout),
                ("threshold", threshold),
            ):
                if value is not None:
                    entry[key] = value
            if description:
                entry["description"] = description
            policies = self._update_l4l7_services(tenant_obj, "ip_sla_policies", entry)
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected IP SLA policy '{name}': {exc}") from exc
        return {"tenant": tenant, "ip_sla_policy": name, "ip_sla_policies": policies}

    def create_pbr_policy(
        self,
        tenant: str,
        name: str,
        destinations: list[dict],
        destination_type: str = "L3",
        anycast: bool = False,
        pod_aware: bool = False,
        resilient_hashing: bool = False,
        hashing_algorithm: str | None = None,
        ip_sla_policy: str | None = None,
        threshold_enable: bool = False,
        min_threshold_percent: int | None = None,
        max_threshold_percent: int | None = None,
        threshold_down_action: str | None = None,
        description: str = "",
    ) -> dict:
        """Create a PBR redirect policy.

        `destinations` is always a list -- the tool layer normalises the
        single-destination shorthand into one before calling this, so there
        is exactly one shape to reason about here.
        """
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            entry: dict = {
                "name": name,
                "destination_type": destination_type,
                "anycast": anycast,
                "pod_aware": pod_aware,
                "resilient_hashing": resilient_hashing,
                "threshold_enable": threshold_enable,
                "destinations": [
                    {k: v for k, v in dest.items() if v not in (None, "")}
                    for dest in destinations
                ],
            }
            for key, value in (
                ("hashing_algorithm", hashing_algorithm),
                ("ip_sla_policy", ip_sla_policy),
                ("min_threshold_percent", min_threshold_percent),
                ("max_threshold_percent", max_threshold_percent),
                ("threshold_down_action", threshold_down_action),
            ):
                if value is not None:
                    entry[key] = value
            if description:
                entry["description"] = description
            policies = self._update_l4l7_services(tenant_obj, "redirect_policies", entry)
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected PBR policy '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"tenant": tenant, "pbr_policy": name, "redirect_policies": policies}

    def update_vlan_pool(self, location: str | None, name: str, alloc_mode: str) -> dict:
        """Change a VLAN pool's allocation mode; every range then inherits it. Refused, writing nothing,
        for an unknown pool or the mode it already has."""
        try:
            location_obj = self._get_location_or_raise(location)
            fields = copy.deepcopy(dict(location_obj.custom_fields or {}))
            fabric = fields.get("aci_fabric_policies") or {}
            pool = next((p for p in fabric.get("vlan_pools") or [] if p.get("name") == name), None)
            if pool is None:
                known = ", ".join(p.get("name", "") for p in fabric.get("vlan_pools") or []) or "none"
                raise NautobotError(f"VLAN pool '{name}' not found on Location '{location_obj.name}' (known: {known})")
            before = pool.get("alloc_mode") or "dynamic"
            if before == alloc_mode:
                raise NautobotError(f"VLAN pool '{name}' is already {alloc_mode}: nothing to change")
            ranges_changed = []
            for r in pool.get("ranges") or []:
                if (r.get("alloc_mode") or "inherit") != "inherit":
                    ranges_changed.append(f"{r.get('from')}-{r.get('to')}: {r['alloc_mode']} -> inherit")
                    r["alloc_mode"] = "inherit"
            pool["alloc_mode"] = alloc_mode
            location_obj.update({"custom_fields": {"aci_fabric_policies": fabric}})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected changing VLAN pool '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        users = [d.get("name") for kind in ("physical_domains", "l3_domains", "vmm_domains")
                 for d in fabric.get(kind) or [] if d.get("vlan_pool") == name]
        return {"location": location_obj.name, "vlan_pool": name,
                "changed": {"alloc_mode": {"before": before, "after": alloc_mode}, "ranges": ranges_changed},
                "warning": (f"On the APIC the allocation mode is part of the pool's name: Terraform will replace "
                            f"the pool and its ranges and re-point {', '.join(users) or 'no domain'}. Traffic on "
                            f"those domains' VLANs can drop briefly during that apply."),
                "deploy": "Stored on the Location (fabric-wide): no pipeline starts by itself."}

    def update_l4l7_logical_interface(self, tenant: str, device: str, name: str, encap: str) -> dict:
        """Set (or, with "", clear) the VLAN of an L4-L7 device's cluster interface."""
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            custom_fields = copy.deepcopy(dict(tenant_obj.custom_fields or {}))
            devices = (custom_fields.get("aci_l4l7_services") or {}).get("devices") or []
            dev = next((d for d in devices if d.get("name") == device), None)
            if dev is None:
                known = ", ".join(d.get("name", "") for d in devices) or "none"
                raise NautobotError(f"L4-L7 device '{device}' not found in tenant '{tenant}' (known: {known})")
            lif = next((li for li in dev.get("logical_interfaces") or [] if li.get("name") == name), None)
            if lif is None:
                known = ", ".join(li.get("name", "") for li in dev.get("logical_interfaces") or []) or "none"
                raise NautobotError(f"L4-L7 device '{device}' has no cluster interface '{name}' (it has: {known})")
            before = lif.get("encap") or ""
            if before == encap:
                raise NautobotError(f"Cluster interface '{name}' already has the VLAN given: nothing to change")
            if encap:
                lif["encap"] = encap
            else:
                lif.pop("encap", None)
            tenant_obj.update({"custom_fields": custom_fields})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected changing cluster interface '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"tenant": tenant, "l4l7_device": device, "cluster_interface": name,
                "changed": {"encap": {"before": before, "after": encap}},
                "deploy": "Stored on the Tenant: the tenant webhook starts a pipeline. The generator refuses a VLAN "
                          "that is not in a static range of the device's domain pool."}

    def update_pbr_policy(self, tenant: str, name: str, description: str | None = None,
                          destinations: list[dict] | None = None) -> dict:
        """Change a redirect policy's description and/or existing destinations' description and MAC.
        Refused (nothing written) for an unknown policy or destination, or values already set."""
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            custom_fields = copy.deepcopy(dict(tenant_obj.custom_fields or {}))
            policies = (custom_fields.get("aci_l4l7_services") or {}).get("redirect_policies") or []
            policy = next((p for p in policies if p.get("name") == name), None)
            if policy is None:
                known = ", ".join(p.get("name", "") for p in policies) or "none"
                raise NautobotError(f"PBR policy '{name}' not found in tenant '{tenant}' (known: {known})")
            changed: dict = {}
            if description is not None and (policy.get("description") or "") != description:
                changed["description"] = {"before": policy.get("description") or "", "after": description}
                policy["description"] = description
            for change in destinations or []:
                ip = change["ip"]
                dest = next((d for d in policy.get("destinations") or [] if d.get("ip") == ip), None)
                if dest is None:
                    known = ", ".join(d.get("ip", "") for d in policy.get("destinations") or []) or "none"
                    raise NautobotError(f"PBR policy '{name}' has no destination {ip} (it has: {known})")
                for key in ("description", "mac"):
                    if change.get(key) is not None and (dest.get(key) or "") != change[key]:
                        changed.setdefault(ip, {})[key] = {"before": dest.get(key) or "", "after": change[key]}
                        dest[key] = change[key]
            if not changed:
                raise NautobotError(f"PBR policy '{name}' already has the values given: nothing to change")
            tenant_obj.update({"custom_fields": custom_fields})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected changing PBR policy '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"tenant": tenant, "pbr_policy": name, "changed": changed,
                "deploy": "Stored on the Tenant: the tenant webhook starts a pipeline."}

    def create_one_arm_service_graph(
        self,
        tenant: str,
        name: str,
        contract: str,
        device: str,
        logical_interface: str,
        redirect_policy: str,
        node_name: str = "node-1",
        template_type: str = "ONE_NODE_ADC_ONE_ARM",
        description: str = "",
    ) -> dict:
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            entry = {
                "name": name,
                "contract": contract,
                "device": device,
                "consumer": {
                    "logical_interface": logical_interface,
                    "redirect_policy": redirect_policy,
                    "l3_destination": False,
                },
                "node_name": node_name,
                "template_type": template_type,
            }
            if description:
                entry["description"] = description
            graphs = self._update_l4l7_services(tenant_obj, "service_graphs", entry)
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected one-arm service graph '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"tenant": tenant, "service_graph": name, "service_graphs": graphs}

    def create_pbr_contract(
        self,
        tenant: str,
        name: str,
        filter_name: str,
        service_graph: str,
        consumer_epg: str,
        provider_epg: str,
        ether_type: str = "ip",
        ip_protocol: str = "unspecified",
        description: str = "",
    ) -> dict:
        try:
            tenant_obj = self._get_tenant_or_raise(tenant)
            consumer = self._get_epg_or_raise(tenant_obj, consumer_epg)
            provider = self._get_epg_or_raise(tenant_obj, provider_epg)
            custom_fields = copy.deepcopy(dict(tenant_obj.custom_fields or {}))  # never edit the record's own data (2026-11-27)
            contracts_data = dict(custom_fields.get("aci_contracts") or {})
            filters = list(contracts_data.get("filters") or [])
            contracts = list(contracts_data.get("contracts") or [])
            if any(contract.get("name") == name for contract in contracts):
                raise NautobotError(f"Contract '{name}' already exists in tenant '{tenant}'")
            if not any(filter_item.get("name") == filter_name for filter_item in filters):
                filters.append({"name": filter_name, "entries": [{"name": "default", "ether_type": ether_type, "ip_protocol": ip_protocol}]})
            subject = {"name": f"{name}-subj", "filters": [filter_name], "service_graph": service_graph}
            contract = {"name": name, "scope": "context", "subjects": [subject]}
            if description:
                contract["description"] = description
            contracts.append(contract)
            custom_fields["aci_contracts"] = {"filters": filters, "contracts": contracts}
            tenant_obj.update({"custom_fields": custom_fields})

            for epg, direction in ((consumer, "consumed"), (provider, "provided")):
                epg_custom_fields = dict(epg.custom_fields or {})
                epg_contracts = dict(epg_custom_fields.get("aci_epg_contracts") or {})
                contract_names = list(epg_contracts.get(direction) or [])
                if name not in contract_names:
                    contract_names.append(name)
                epg_contracts[direction] = contract_names
                epg_custom_fields["aci_epg_contracts"] = epg_contracts
                epg.update({"custom_fields": epg_custom_fields})
        except pynautobot.RequestError as exc:
            raise NautobotError(f"Nautobot rejected PBR contract '{name}': {exc}") from exc
        except NautobotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        return {"tenant": tenant, "contract": name, "consumer_epg": consumer_epg, "provider_epg": provider_epg}

    def get_tenant_status(self, name: str) -> dict | None:
        """Read back the custom_fields write_results.py (Milestone 4) writes
        after a pipeline run -- validation_status/last_pipeline_id/etc.
        """
        try:
            tenant = self.api.tenancy.tenants.get(name=name)
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
        if tenant is None:
            return None
        return dict(tenant)

    def ping(self) -> None:
        """Cheap reachability check for the /health endpoint (Ref-Arch §7.6)
        -- raises NautobotError on failure, returns None on success."""
        try:
            self.api.status()
        except Exception as exc:  # noqa: BLE001
            raise NautobotError(f"Nautobot unreachable or auth failed: {exc}") from exc
