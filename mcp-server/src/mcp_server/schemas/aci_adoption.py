"""Request schemas for approved adoption of hand-made APIC changes (ADR-023)."""
from __future__ import annotations

from pydantic import BaseModel, Field, field_validator


class ListGuiChangesRequest(BaseModel):
    pipeline_id: int | None = Field(
        default=None, ge=1,
        description="Pipeline whose report to read. Omit for the newest pipeline that ran.",
    )


class AdoptGuiChangeRequest(BaseModel):
    """One approved difference. Every field is required on purpose: the pipeline and the id pin
    exactly what the person saw in list_gui_changes, and approved_by records who decided."""

    pipeline_id: int = Field(ge=1, description="The pipeline_id that list_gui_changes returned.")
    change_id: str = Field(
        pattern=r"^[0-9a-f]{10}$",
        description="The id of ONE difference from list_gui_changes. It changes when the APIC value changes.",
    )
    approved_by: str = Field(
        description="Name of the person who approved keeping this change. Ask them; never fill it in yourself.",
    )

    vlan_id: int | None = Field(
        default=None, ge=1, le=4094,
        description="Only for adopting an EPG that was created by hand: the VLAN ID for its record in Nautobot "
                    "(the APIC's EPG has none). list_gui_changes says when it is needed. Ask the approver for it.",
    )
    bgp_password_refs: dict[str, str] | None = Field(
        default=None,
        description="Only for adopting a whole hand-made L3Out with BGP peers, and optional: peer address -> the "
                    "Vault REFERENCE name of that peer's password (never the password). The APIC never returns a "
                    "peer's password, so the platform cannot see whether a peer has one: ask the approver. The "
                    "password itself must be in Vault (secret/lab/platform, key bgp_peer_passwords) under that "
                    "reference before the pipeline runs, and must be the one the APIC already holds; it is sent "
                    "only when the reference is listed for rotation.",
    )

    @field_validator("approved_by")
    @classmethod
    def _someone(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("approved_by is empty: a person must approve each adoption")
        return v


class StartPipelineRequest(BaseModel):
    """A person said yes to starting a pipeline, just now. The name is required on purpose."""

    confirmed_by: str = Field(
        description="Name of the person who just answered yes to 'shall I start the pipeline now?'. Ask them "
                    "every time, right before this call; never fill it in yourself and never reuse an earlier yes.",
    )

    @field_validator("confirmed_by")
    @classmethod
    def _someone(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("confirmed_by is empty: a person must confirm each pipeline start")
        return v
