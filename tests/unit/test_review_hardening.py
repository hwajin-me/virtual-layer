"""Regressions for the TV, tracker, light, alarm and AI-service review fixes."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from homeassistant.components.light import ColorMode
from homeassistant.util import dt as dt_util

from custom_components.virtual_layer import device_tracker as tracker_module
from custom_components.virtual_layer.generic import (
    VirtualMediaPlayer,
    _template_string_list,
)
from custom_components.virtual_layer.light import (
    _preferred_color_mode,
    _transition_seconds,
)
from test_device_tracker_location_helper import _helper_tracker

pytestmark = pytest.mark.unit


def test_template_list_deduplicates_and_bounds_hostile_lists():
    assert _template_string_list(["HDMI", " HDMI ", "TV", ""], "source_list") == [
        "HDMI", "TV",
    ]
    huge = _template_string_list([f"in{i}" for i in range(10_000)], "source_list")
    assert len(huge) == 512
    assert len(_template_string_list(["x" * 5000], "source_list")[0]) == 255
    with pytest.raises(TypeError):
        _template_string_list("HDMI", "source_list")


@pytest.mark.parametrize(
    ("value", "values", "allowed"),
    [
        ("HDMI 1", [], True),  # TV off: empty list must not block select_source
        ("", [], False),
        (None, [], False),
        ("HDMI 1", ["HDMI 1"], True),
        ("Netflix", ["HDMI 1"], False),
    ],
)
def test_media_choice_allowed_while_list_is_empty(value, values, allowed):
    assert VirtualMediaPlayer._choice_allowed(value, values) is allowed


def _media_with_source(hass, attributes, *, image_hash=None):
    media = VirtualMediaPlayer.__new__(VirtualMediaPlayer)
    media.hass = hass
    media._attr_media_image_url = None
    media._attr_media_image_hash = None
    media.entity_id = "media_player.virtual_tv"
    media._source_entities = ["media_player.real_tv"]
    hass.states.async_set("media_player.real_tv", "playing", attributes)
    source = Mock(spec=VirtualMediaPlayer)
    source.media_image_hash = image_hash
    media._media_image_sources = lambda: [
        ("media_player.real_tv", source, hass.states.get("media_player.real_tv"))
    ]
    return media


def test_media_image_hash_ignores_unrelated_source_updates(hass):
    media = _media_with_source(hass, {"media_content_id": "song-1", "volume_level": 0.2})
    first = media.media_image_hash
    hass.states.async_set(
        "media_player.real_tv", "playing", {"media_content_id": "song-1", "volume_level": 0.3}
    )
    assert media.media_image_hash == first
    hass.states.async_set("media_player.real_tv", "playing", {"media_content_id": "song-2"})
    assert media.media_image_hash != first


def test_media_image_hash_has_no_identity_without_media(hass):
    assert _media_with_source(hass, {"volume_level": 0.2}).media_image_hash is None


async def test_media_artwork_skips_failing_source():
    media = VirtualMediaPlayer.__new__(VirtualMediaPlayer)
    media._attr_media_image_url = None
    broken = SimpleNamespace(async_get_media_image=Mock(side_effect=OSError("offline")))

    async def image():
        return b"jpeg", "image/jpeg"

    working = SimpleNamespace(async_get_media_image=image)
    media._media_image_sources = lambda: [("a", broken, None), ("b", working, None)]
    assert await media.async_get_media_image() == (b"jpeg", "image/jpeg")


def test_light_fallback_color_mode_is_deterministic():
    modes = {ColorMode.RGB, ColorMode.COLOR_TEMP, ColorMode.HS}
    assert _preferred_color_mode(modes) == ColorMode.COLOR_TEMP
    assert _preferred_color_mode({ColorMode.RGBW, ColorMode.XY}) == ColorMode.XY
    assert _preferred_color_mode(set()) == ColorMode.ONOFF


@pytest.mark.parametrize(
    ("data", "seconds"),
    [
        ({"transition": 40}, 40.0),
        ({"transition": "2.5"}, 2.5),
        ({"transition": float("nan")}, 0.0),
        ({"transition": -1}, 0.0),
        ({"transition": True}, 0.0),
        ({"transition": 10**9}, 3600.0),
        ({}, 0.0),
        (None, 0.0),
    ],
)
def test_light_transition_extends_command_deadline_safely(data, seconds):
    assert _transition_seconds(data) == seconds


@pytest.mark.parametrize(
    ("value", "expected"),
    [(5, 5.0), (1e308, 100_000.0), (float("nan"), None), (-1, None), (True, None)],
)
def test_tracker_gps_accuracy_is_bounded(value, expected):
    assert tracker_module._safe_gps_accuracy(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [("abc", None), (None, None), (True, None), ("60", 60.0), (float("inf"), None)],
)
def test_tracker_legacy_rule_bounds_never_raise(value, expected):
    assert tracker_module._optional_rule_float(value) == expected


@pytest.mark.parametrize("rendered", ["{{ 'maybe' }}", "{{ none }}", "{{ '' }}"])
def test_polygon_condition_rendering_non_boolean_is_ignored(hass, rendered):
    tracker = _helper_tracker(hass)
    tracker._polygon_config = {}
    hass.states.async_set("device_tracker.first_phone", "home", {"gps_accuracy": 5})
    state = hass.states.get("device_tracker.first_phone")
    rule = {"condition_template": rendered, "max_age_seconds": "abc"}
    # cv.boolean raises vol.Invalid here; it must not escape the update path.
    assert tracker._polygon_rule_matches("device_tracker.first_phone", state, rule) is False


def test_stale_resting_phones_keep_home_instead_of_not_home(hass):
    tracker = _helper_tracker(hass)
    old = dt_util.utcnow() - timedelta(hours=2)
    for source in tracker._source_entities:
        hass.states.async_set(
            source, "home",
            {"latitude": 37.5, "longitude": 127.0, "gps_accuracy": 5, "last_seen": old},
        )
    tracker._update_location_from_sources()
    assert set(tracker.extra_state_attributes["location_rejected_sources"].values()) == {"stale"}
    assert tracker.state == "home"


@pytest.mark.parametrize(
    ("name", "reported", "requested", "close"),
    [
        ("xy_color", (0.70, 0.29), (0.71, 0.29), True),  # gamut-clamped red
        ("hs_color", (0.0, 97.0), (0.0, 100.0), True),  # quantized saturation
        ("rgb_color", (255, 0, 0), (0, 0, 255), False),
        ("xy_color", (0.15, 0.06), (0.70, 0.29), False),
    ],
)
def test_light_feedback_accepts_perceptually_equal_colors(name, reported, requested, close):
    import math

    from custom_components.virtual_layer.light import _FEEDBACK_XY_TOLERANCE, _color_to_xy

    distance = math.dist(_color_to_xy(name, reported), _color_to_xy(name, requested))
    assert (distance <= _FEEDBACK_XY_TOLERANCE) is close


def test_light_color_projection_rejects_hostile_values():
    from custom_components.virtual_layer.light import _color_to_xy

    assert _color_to_xy("rgb_color", (0, 0, 0)) is None
    assert _color_to_xy("xy_color", ("nan", 0.3)) is None
    assert _color_to_xy("rgbww_color", (1, 2, 3, 4, 5)) is None


def _alarm(hass, **options):
    from custom_components.virtual_layer.alarm_control_panel import (
        ENTITY_SCHEMA,
        VirtualAlarmControlPanel,
    )

    entity = VirtualAlarmControlPanel(ENTITY_SCHEMA({
        "name": "House", "entity_id": "alarm_control_panel.house",
        "unique_id": "house", "device_id": "house",
        "initial_value": "armed_away", "initial_availability": True,
        "persistent": False, **options,
    }), False)
    entity.hass = hass
    entity._create_state(entity._config)
    entity.async_write_ha_state = Mock()
    return entity


async def test_alarm_local_code_is_checked_and_never_published(hass):
    from homeassistant.components.alarm_control_panel import CodeFormat
    from homeassistant.exceptions import ServiceValidationError

    entity = _alarm(hass, alarm_code="1234", code_arm_required=False)
    assert entity.code_format == CodeFormat.NUMBER
    assert "1234" not in repr(entity.extra_state_attributes)
    assert "alarm_code" not in (entity.extra_state_attributes or {})
    for wrong in (None, "", "0000", True, 1235):
        entity._code_failures = 0
        with pytest.raises(ServiceValidationError):
            await entity.async_alarm_disarm(wrong)
    assert entity._attr_state == "armed_away"
    await entity.async_alarm_disarm("1234")
    assert entity._attr_state == "disarmed"
    await entity.async_alarm_arm_home()  # arming needs no code here
    assert entity._attr_state == "armed_home"
    await entity.async_alarm_trigger()  # panic path never needs a code
    assert entity._attr_state == "triggered"


async def test_alarm_code_required_to_arm_and_lockout(hass):
    from homeassistant.exceptions import ServiceValidationError

    entity = _alarm(hass, alarm_code="open sesame", code_arm_required=True)
    with pytest.raises(ServiceValidationError):
        await entity.async_alarm_arm_away("nope")
    for _ in range(4):
        with pytest.raises(ServiceValidationError):
            await entity.async_alarm_disarm("nope")
    # Five failures lock the panel even for the correct code.
    with pytest.raises(ServiceValidationError) as err:
        await entity.async_alarm_disarm("open sesame")
    assert err.value.translation_key == "alarm_code_locked"
    entity._code_locked_until = 0
    await entity.async_alarm_disarm("open sesame")
    assert entity._attr_state == "disarmed"


async def test_alarm_without_local_code_keeps_source_side_checking(hass):
    entity = _alarm(hass)
    assert entity.code_format is None
    await entity.async_alarm_disarm("anything")
    assert entity._attr_state == "disarmed"


async def test_alarm_wrong_code_never_reaches_configured_action(hass):
    from homeassistant.exceptions import ServiceValidationError

    calls = []

    async def capture(call):
        calls.append(call)

    hass.services.async_register("test", "disarm_real_panel", capture)
    entity = _alarm(
        hass, alarm_code="1234",
        command_actions={"alarm_disarm": {"action": "test.disarm_real_panel"}},
    )
    entity.entity_id = "alarm_control_panel.house"
    with pytest.raises(ServiceValidationError):
        await entity.async_alarm_disarm("0000")
    await hass.async_block_till_done()
    assert calls == []
    await entity.async_alarm_disarm("1234")
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert entity._attr_state == "disarmed"
