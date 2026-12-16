"""Text the APIC accepts in a description (`descr`), checked when a tool is called.

The APIC validates a description only when the object is applied. Before this check, text
it refuses was stored in Nautobot without complaint and the apply stopped half way: P1's
pipeline 532 (2026-12-12) and P3's pipeline 751 (2026-12-16), both on an apostrophe.

Measured on the lab APIC 6.2(1g) on 2026-12-16, one POST per character on a throwaway
tenant: refused are " ' < = > [ ] ^ ` and tab; every other printable ASCII character is
accepted, and so are non-ASCII letters and punctuation (é, —, ’ were tried). 128
characters are accepted, 129 refused. Control characters other than tab were not tried;
they are refused here as a precaution.

Applies to ACI tools only: an EVPN description goes to NX-OS, which has its own rules.
"""
from __future__ import annotations

from typing import Annotated

from pydantic import AfterValidator

APIC_DESCRIPTION_MAX = 128
APIC_DESCRIPTION_REFUSED = "\"'<=>[]^`"
# Shown to the agent in the tool's input schema, so it can write valid text first time.
APIC_DESCRIPTION_PATTERN = r"^[^\"'<=>\[\]^`\x00-\x1f\x7f]*$"

_NAMES = {"'": "apostrophe", '"': "double quote", "`": "backtick", "\t": "tab"}


def check_apic_description(value: str | None) -> str | None:
    if not value:
        return value
    bad = sorted({c for c in value if c in APIC_DESCRIPTION_REFUSED or ord(c) < 0x20 or ord(c) == 0x7F})
    if bad:
        named = ", ".join(f"{c!r} ({_NAMES[c]})" if c in _NAMES else repr(c) for c in bad)
        raise ValueError(
            f"the APIC refuses {named} in a description (it accepts the object only to fail at "
            f"apply time). Reword it, e.g. 'in the pod of the server' for an apostrophe, "
            f"'--' or a comma for brackets."
        )
    if len(value) > APIC_DESCRIPTION_MAX:
        raise ValueError(
            f"the APIC takes at most {APIC_DESCRIPTION_MAX} characters in a description; this one has {len(value)}."
        )
    return value


class _AdvertiseApicDescription:
    """Puts the rule in the JSON schema the agent reads. A metadata object rather than
    Field(json_schema_extra=...), because main.py builds each tool's signature from the
    field's annotation and metadata, where a merged Field's extras would be lost."""

    def __get_pydantic_json_schema__(self, core_schema, handler):  # noqa: ANN001, ANN204
        schema = handler(core_schema)
        schema.update(pattern=APIC_DESCRIPTION_PATTERN, maxLength=APIC_DESCRIPTION_MAX)
        return schema


ApicDescription = Annotated[str, AfterValidator(check_apic_description), _AdvertiseApicDescription()]
"""A `description` that reaches the APIC. Use it for every ACI request model's description."""
