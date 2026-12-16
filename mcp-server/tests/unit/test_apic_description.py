"""Every ACI tool refuses a description the APIC would refuse, before anything is stored.

The APIC checks a description only when it is applied, so text it refuses was stored in
Nautobot without complaint and failed mid-apply: P1's pipeline 532 (2026-12-12) and P3's
pipeline 751 (2026-12-16), both on an apostrophe ("server's pod"). The character set and
the 128 limit were measured on the lab APIC 6.2(1g) on 2026-12-16 (one throwaway tenant,
one POST per character).
"""
from __future__ import annotations

import inspect

import pytest
from pydantic import BaseModel, ValidationError

from mcp_server.schemas import (
    aci,
    aci_access,
    aci_l3out_depth,
    aci_l3out_whole,
    aci_lifecycle,
    aci_security,
)
from mcp_server.schemas.apic_text import (
    APIC_DESCRIPTION_MAX,
    APIC_DESCRIPTION_PATTERN,
    check_apic_description,
)
from mcp_server.schemas.aci import CreateTenantRequest, UpdatePbrPolicyRequest

ACI_SCHEMA_MODULES = (aci, aci_access, aci_l3out_depth, aci_l3out_whole, aci_lifecycle, aci_security)

REFUSED = ['"', "'", "<", "=", ">", "[", "]", "^", "`", "\t"]  # measured
ACCEPTED = " !#$%&()*+,-./:;?@\\_{|}~é—’"  # measured


@pytest.mark.parametrize("char", REFUSED)
def test_a_character_the_apic_refuses_is_refused_and_named(char):
    with pytest.raises(ValidationError) as e:
        CreateTenantRequest(name="t1", description=f"a{char}b")
    assert repr(char) in str(e.value)


def test_the_p3_description_that_failed_pipeline_751_is_refused():
    with pytest.raises(ValidationError, match="apostrophe|'"):
        UpdatePbrPolicyRequest(
            tenant="sales",
            name="MP_PERIM_PBR",
            description="Redirect the multi-pod server traffic to the Internet through the "
            "perimeter pair of the server's pod",
        )


def test_the_corrected_description_is_accepted():
    r = UpdatePbrPolicyRequest(
        tenant="sales",
        name="MP_PERIM_PBR",
        description="Redirect the multi-pod server traffic to the Internet through the "
        "perimeter pair in the pod of the server",
    )
    assert r.description.endswith("of the server")


def test_every_character_the_apic_accepts_is_accepted():
    assert CreateTenantRequest(name="t1", description=f"a{ACCEPTED}b").description == f"a{ACCEPTED}b"


def test_128_characters_is_the_limit():
    assert len(CreateTenantRequest(name="t1", description="x" * 128).description) == 128
    with pytest.raises(ValidationError, match="128"):
        CreateTenantRequest(name="t1", description="x" * 129)


def test_empty_and_unset_stay_allowed():
    assert CreateTenantRequest(name="t1").description == ""
    assert check_apic_description(None) is None
    assert check_apic_description("") == ""


def test_the_pattern_shown_to_the_agent_matches_the_check():
    import re

    p = re.compile(APIC_DESCRIPTION_PATTERN)
    for c in REFUSED:
        assert not p.fullmatch(f"a{c}b")
    assert p.fullmatch(f"a{ACCEPTED}b")
    assert APIC_DESCRIPTION_MAX == 128


def _models_with_a_description():
    for module in ACI_SCHEMA_MODULES:
        for name, obj in inspect.getmembers(module, inspect.isclass):
            if issubclass(obj, BaseModel) and obj.__module__ == module.__name__ and "description" in obj.model_fields:
                yield pytest.param(obj, id=f"{module.__name__.rsplit('.', 1)[-1]}.{name}")


def _description_schemas(model: type[BaseModel]) -> list[dict]:
    prop = model.model_json_schema()["properties"]["description"]
    return [s for s in prop.get("anyOf", [prop]) if s.get("type") == "string"]


@pytest.mark.parametrize("model", list(_models_with_a_description()))
def test_every_aci_description_field_carries_the_check(model):
    """A new ACI request model with a plain `description: str` fails here."""
    strings = _description_schemas(model)
    assert strings, f"{model.__name__}.description is not a string field"
    for s in strings:
        assert s.get("pattern") == APIC_DESCRIPTION_PATTERN, f"{model.__name__}.description has no APIC check"
        assert s.get("maxLength") == APIC_DESCRIPTION_MAX


def test_the_field_keeps_its_own_help_text():
    prop = CreateTenantRequest.model_json_schema()["properties"]["description"]
    assert "description" in prop.get("description", "").lower()
