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
    assert [i["description"] for i in inventories] == [
        "Squad Leader@Alpha",  # group at the top level
        "Rifleman (layer 1)",
        "Medic (layer 2)",
        "AT (layer 3)",
    ]
    assert all("layer" not in i for i in inventories)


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
    assert len(found) == 1 and found[0][1] is None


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


def freqs(inventory, kind):
    return [c["frequency"] for c in inventory["frequencies"][kind]]


def test_tfar_frequencies(result):
    leader, rifleman, medic, _ = result[1]
    assert list(leader).index("frequencies") == list(leader).index("radio") + 1
    # Unit attribute wins.
    assert freqs(leader, "sr") == ["70"] and freqs(leader, "lr") == ["77", "76"]
    assert leader["frequencies"]["lr"][1] == {"channel": 2, "frequency": "76"}
    # Group attribute; 999 is out of the SR range and dropped like TFAR does.
    assert freqs(rifleman, "sr") == ["45.3", "46"]  # rounds half up like TFAR
    # Side default when "same SR frequencies for side" is on; LR is random.
    assert freqs(medic, "sr") == ["123"] and freqs(medic, "lr") == []


def test_no_frequencies_field_without_tfar():
    _, inventories = parse.parse_mission(MISSION, None)
    medic = by_description(inventories, "Medic (layer 2)")
    assert "frequencies" not in medic  # no TFAR radio, settings or attributes
    leader = by_description(inventories, "Squad Leader@Alpha")
    assert freqs(leader, "sr") == ["70"]


def test_programmer_settings():
    assert parse.needs_programmer({}, "TFAR_rf7800str")
    settings = {"AET_loadout_handler_SET_radiosInNeedOfProgrammer": ["TFAR_anprc152"]}
    assert parse.needs_programmer(settings, "TFAR_anprc152")
    assert not parse.needs_programmer(settings, "TFAR_rf7800str")
    settings["AET_loadout_handler_SET_radioProgrammersIfNeeded_enabled"] = False
    assert not parse.needs_programmer(settings, "TFAR_anprc152")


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


def test_binarized_mission_matches_text_mission():
    # nested_layers_binarized.sqm is nested_layers.sqm binarized by HEMTT.
    binarized = os.path.join(FIXTURES, "nested_layers_binarized.sqm")
    assert open(binarized, "rb").read(4) == b"\0raP"
    assert parse.load_mission(binarized) == parse.load_mission(MISSION)
    assert parse.parse_mission(binarized, EQUIPMENT) == parse.parse_mission(MISSION, EQUIPMENT)
