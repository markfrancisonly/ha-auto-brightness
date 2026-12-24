"""The options form, and what a change does to a running controller."""

import json
from pathlib import Path

import pytest

from homeassistant.data_entry_flow import FlowResultType

from custom_components import auto_brightness
from custom_components.auto_brightness.helpers import (
    interpolate_target,
    parse_map_string,
)

from .conftest import GRACE, LUX, MOTION, STATUS


async def submit(hass, entry, drop=(), **changes):
    """Send the form as the frontend does: the pre-filled values, with changed
    fields changed and cleared fields left out."""
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    values = {}
    for key in flow["data_schema"].schema:
        if (key.description or {}).get("suggested_value") is not None:
            values[key.schema] = key.description["suggested_value"]
        elif callable(key.default):
            values[key.schema] = key.default()
    values = {k: v for k, v in (values | changes).items() if k not in drop}
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"], values
    )
    await hass.async_block_till_done()
    return result


async def test_forms_name_the_url_placeholder(hass, screen, setup):
    entry = await setup()
    forms = {
        "config": await hass.config_entries.flow.async_init(
            "auto_brightness", context={"source": "user"}
        ),
        "options": await hass.config_entries.options.async_init(entry.entry_id),
    }
    path = Path(auto_brightness.__file__).parent / "translations" / "en.json"
    texts = json.loads(path.read_text(encoding="utf-8"))
    for kind, form in forms.items():
        step = texts[kind]["step"][form["step_id"]]
        for text in (
            texts[kind]["error"]["invalid_url_template"],
            step["description"],
            step["data"]["url_template"],
        ):
            shown = text.format(**form["description_placeholders"])
            assert "must include {brightness}" in shown


async def test_saving_unchanged_keeps_everything(hass, screen, setup):
    entry = await setup(url_template="http://kiosk.test/{brightness}")
    before = dict(entry.data)
    result = await submit(hass, entry)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert {k: entry.options[k] for k in before} == before


async def test_optional_fields_can_be_cleared(hass, screen, setup, aioclient_mock):
    aioclient_mock.get("http://kiosk.test/0")
    entry = await setup(url_template="http://kiosk.test/{brightness}")
    result = await submit(
        hass,
        entry,
        drop=("light_entity_id", "screen_wake_sensor_entity_id"),
        target_type="rest",
        screen_off_at_zero=False,
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["light_entity_id"] == ""
    assert entry.options["screen_wake_sensor_entity_id"] == ""


async def test_cleared_url_stays_cleared(hass, screen, setup):
    entry = await setup(url_template="http://kiosk.test/{brightness}")
    await submit(hass, entry, drop=("url_template",))
    await submit(hass, entry)
    assert entry.options["url_template"] == ""


async def test_required_field_of_the_method_cannot_be_cleared(hass, screen, setup):
    entry = await setup(url_template="http://kiosk.test/{brightness}")
    result = await submit(hass, entry, drop=("light_entity_id",))
    assert result["errors"] == {"light_entity_id": "light_entity_required"}
    result = await submit(
        hass, entry, drop=("url_template",), target_type="rest", screen_off_at_zero=False
    )
    assert result["errors"] == {"url_template": "invalid_url_template"}


async def test_rename_reaches_the_entry_and_its_entities(hass, screen, setup):
    entry = await setup()
    await submit(hass, entry, name="Study")
    assert entry.title == "Study"
    assert hass.states.get(STATUS).name == "Study Auto Brightness"


async def test_turning_the_hold_off_ends_a_running_one(
    hass, screen, setup, report
):
    entry = await setup()
    await report(MOTION, "on")
    await submit(hass, entry, screen_on_grace_seconds=0)
    await report(MOTION, "off")
    assert screen.take()[-1] == ("off", None)


async def test_other_changes_keep_a_running_hold(hass, screen, setup, report, wait):
    entry = await setup()
    await report(MOTION, "on")
    await submit(hass, entry, min_change_percent=10)
    screen.take()
    await report(MOTION, "off")
    assert ("off", None) not in screen.take()
    await wait(GRACE + 1)
    assert screen.take()[-1] == ("off", None)


async def test_quick_successive_changes_end_on_the_last(
    hass, screen, setup, report
):
    entry = await setup(lux="100")
    screen.take()
    for level in (110, 120, 130):
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, "map_string": f"0:0, 100:{level}"}
        )
    await hass.async_block_till_done()
    assert screen.take()[-1] == ("on", 130)
    assert hass.states.get(STATUS).state == "active  100 → 130"
    await report(LUX, "50")
    assert screen.take() == [("on", 65)]


@pytest.mark.parametrize("bad", ["", "on:off", "0:", "nan:5", "0:nan", "0:0, 100:inf"])
def test_bad_maps_are_refused(bad):
    with pytest.raises(ValueError):
        parse_map_string(bad)


def test_interpolation():
    pairs = parse_map_string("100:50, 0:0, 100:80, 200:180")
    assert [interpolate_target(x, pairs) for x in (-5, 50, 100, 150, 900)] == [
        0, 25, 50, 130, 180,
    ]
