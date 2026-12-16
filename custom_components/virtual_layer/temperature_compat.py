"""Bridge Home Assistant's native temperature members across Core versions.

Newer Core versions split climate and water-heater temperatures into native
members (``_attr_native_target_temperature``) and converted public ones, and
deprecate providing the old names. Older versions only know the old names.
Platforms always store the native attributes; this mixin serves the old public
properties only where the Core base class does not know the native ones.
"""

NATIVE_TEMPERATURE_MEMBERS = frozenset({
    "current_temperature",
    "target_temperature",
    "target_temperature_high",
    "target_temperature_low",
    "temperature_unit",
})


def temperature_attribute(name: str) -> str:
    """Return the backing attribute for one public temperature member."""
    return f"_attr_native_{name}" if name in NATIVE_TEMPERATURE_MEMBERS else f"_attr_{name}"


def _forward(attribute: str) -> property:
    return property(lambda self: getattr(self, attribute))


def native_temperature_mixin(core_entity: type) -> type:
    """Return a mixin adapted to the members ``core_entity`` supports."""
    members = {}
    for name in NATIVE_TEMPERATURE_MEMBERS:
        if hasattr(core_entity, f"native_{name}"):
            continue
        attribute = temperature_attribute(name)
        members[attribute] = None
        members[f"native_{name}"] = _forward(attribute)
        # Read through the native property so platform overrides apply.
        members[name] = _forward(f"native_{name}")
    return type("NativeTemperatureMixin", (), members)
