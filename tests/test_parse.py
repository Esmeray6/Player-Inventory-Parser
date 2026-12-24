import os

import pytest

import parse

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")
MISSION = os.path.join(FIXTURES, "nested_layers.sqm")
EQUIPMENT = os.path.join(FIXTURES, "AET_equipment.sqf")


@pytest.fixture(scope="module")
def result():
    return parse.parse_mission(MISSION, EQUIPMENT)


def by_description(inventories, description):
    return next(i for i in inventories if i["description"] == description)


def test_finds_playable_units_in_every_layer_depth(result):
    name, inventories = result
    assert name == "Nested Layers Test"
    assert [(i["description"], i["layer"]) for i in inventories] == [
        ("Squad Leader@Alpha", ""),
        ("Rifleman (layer 1)", "Platoon"),
        ("Medic (layer 2)", "Platoon / Alpha"),
        ("AT (layer 3)", "Platoon / Alpha / Deep"),
    ]


def test_iter_objects_visits_non_playable_objects_too():
    entities = parse.load_mission(MISSION)["Mission"]["Entities"]
    types = [obj["type"] for obj, _ in parse.iter_objects(entities)]
    assert "B_MRAP_01_F" in types  # vehicle directly inside a layer
    assert types.count("B_Soldier_F") == 3  # 2 AI + 1 playable rifleman


def test_deeply_nested_layers():
    entities = {"items": 1}
    node = entities
    for depth in range(50):
        node["Item0"] = {"dataType": "Layer", "name": f"L{depth}", "Entities": {"items": 1}}
        node = node["Item0"]["Entities"]
    node["Item0"] = {"dataType": "Object", "type": "x", "Attributes": {"isPlayable": 1}}
    found = list(parse.iter_objects(entities))
    assert len(found) == 1 and len(found[0][1]) == 50


def test_watch_gets_programmer_for_programmer_radios(result):
    leader = by_description(result[1], "Squad Leader@Alpha")
    assert leader["radio"]["name"] == "TFAR_anprc152"  # from the sqm
    assert leader["watch"]["name"] == "ItemWatch"  # from the equipment file
    rifleman = by_description(result[1], "Rifleman (layer 1)")
    assert rifleman["radio"]["name"] == "TFAR_rf7800str"  # needs a programmer
    assert rifleman["watch"]["name"] == "TFAR_microdagr"


def test_container_items(result):
    leader = by_description(result[1], "Squad Leader@Alpha")
    uniform = {i["name"]: i for i in leader["uniform"]["items"]}
    assert uniform["FirstAidKit"]["count"] == 3  # 1 in sqm + 2 from settings, merged
    assert uniform["ACE_EarPlugs"]["count"] == 1
    assert "ACE_Flashlight_XL50" not in uniform  # count 0 is skipped
    assert uniform["30Rnd_65x39_caseless_mag"]["ammoLeft"] == 30
    assert leader["vest"]["items"][0]["count"] == 2  # empty "[]" setting is fine
    rifle = next(i for i in leader["backpack"]["items"] if i["name"] == "arifle_MX_F")
    assert rifle["primaryMuzzleMag"]["ammoLeft"] == 30
    assert rifle["optics"]["name"] == "optic_Aco"
    assert any(i["name"] == "ToolKit" for i in leader["backpack"]["items"])


def test_weapons(result):
    leader = by_description(result[1], "Squad Leader@Alpha")
    assert leader["primaryWeapon"]["displayName"] == "MX"
    assert leader["primaryWeapon"]["firemode"] == "Single"
    assert leader["primaryWeapon"]["optics"]["displayName"] == "C-More Railway (Red)"
    at = by_description(result[1], "AT (layer 3)")
    assert at["secondaryWeapon"]["firemode"] == "launch_NLAW_F"  # no ":" in firemode
    assert at["handgun"] == {"name": "None", "displayName": None}


def test_no_equipment_file():
    _, inventories = parse.parse_mission(MISSION, None)
    assert len(inventories) == 4
    assert by_description(inventories, "Medic (layer 2)")["map"]["name"] == "None"


def test_settings_parser():
    settings = parse.parse_settings(open(EQUIPMENT, encoding="utf-8").read())
    assert settings["AET_loadout_handler_SET_mapsForEveryone_enabled"] is True
    assert settings["AET_loadout_handler_SET_radiosForEveryone_enabled"] is True
    assert settings["AET_loadout_handler_SET_GPSsForEveryone_enabled"] is False
    assert settings["AET_loadout_handler_SET_vestInventory"] == []
    assert settings["AET_loadout_handler_SET_backpackInventory"] == [["ToolKit", 1]]
    assert settings["ace_medical_spontaneousWakeUpChance"] == 0.05
    assert settings["ace_common_checkPBOsWhitelist"] == ["ace_a;b"]
    assert parse.parse_settings('x = {code; more}; y = 2;') == {"x": "{code; more}", "y": 2}


def test_binarized_mission_is_rejected(tmp_path):
    path = tmp_path / "mission.sqm"
    path.write_bytes(b"\0raP\x00\x00")
    with pytest.raises(ValueError):
        parse.parse_mission(str(path))
