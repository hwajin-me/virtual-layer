"""Temperature members must work on Core versions with and without native names."""

from custom_components.virtual_layer.temperature_compat import native_temperature_mixin


class OldCore:
    current_temperature = None


class NewCore:
    _attr_native_current_temperature = None
    _attr_native_target_temperature = None
    native_current_temperature = None
    native_target_temperature = None
    native_target_temperature_high = None
    native_target_temperature_low = None
    native_temperature_unit = None


def test_old_core_serves_public_names_from_native_attributes():
    class Device(native_temperature_mixin(OldCore), OldCore):
        _attr_native_current_temperature = 21

        @property
        def native_target_temperature(self):
            return 26

    assert Device().current_temperature == 21
    assert Device().target_temperature == 26
    assert Device().target_temperature_high is None


def test_new_core_keeps_its_own_members():
    mixin = native_temperature_mixin(NewCore)
    assert not [name for name in vars(mixin) if "temperature" in name]
