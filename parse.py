"""Parse an Arma 3 mission.sqm and return every playable unit's inventory.

Units are found by walking the mission's entity tree recursively, so playable
units are picked up no matter how deeply they are nested in Eden layers.
"""

import json
import math
import os
import re
import sys
from collections.abc import Iterator
from typing import Any

import armaclass

import rap

CARGO_NAMES = ("MagazineCargo", "ItemCargo", "WeaponCargo")
CONTAINERS = ("uniform", "vest", "backpack")
WEAPONS = ("primaryWeapon", "secondaryWeapon", "handgun")
WEAPON_ATTACHMENTS = ("flashlight", "muzzle", "optics", "underBarrel")
MUZZLE_MAGS = ("primaryMuzzleMag", "secondaryMuzzleMag")
PROGRAMMER_REQUIRED_RADIOS = ["TFAR_anprc154", "TFAR_pnr1000a", "TFAR_rf7800str"]
RADIO_PROGRAMMER = "TFAR_microdagr"
NONE = "None"
# When a class name isn't in data_unorganized.json, show the class name
# instead of "None" so missing entries are easy to spot and add.
SHOW_CLASSNAME_FOR_UNKNOWN = True

# AET loadout handler "<setting>ForEveryone" prefixes for each inventory slot.
AET_PREFIX = "AET_loadout_handler_SET_"
FOR_EVERYONE = {
    "map": "mapsForEveryone",
    "compass": "compassesForEveryone",
    "watch": "handWatchesForEveryone",
    "radio": "radiosForEveryone",
    "binocular": "binocularsForEveryone",
    "gps": "GPSsForEveryone",
}

if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
    data_file = os.path.join(sys._MEIPASS, "data_unorganized.json")  # type: ignore
else:
    data_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data_unorganized.json")

with open(data_file, encoding="utf-8") as file:
    item_data: dict[str, str] = json.load(file)


# --------------------------------------------------------------------------
# Mission tree traversal
# --------------------------------------------------------------------------


def iter_objects(
    entities: dict, group: dict | None = None
) -> Iterator[tuple[dict, dict | None]]:
    """Yield every Object in an Entities class with the group it belongs to.

    Layers can contain layers to any depth, and groups contain units, so this
    recurses into any child that has its own Entities class, in file order.
    """
    for entity in entities.values():
        if not isinstance(entity, dict):
            continue  # "items=N;" counters and other plain values
        data_type = entity.get("dataType")
        if data_type == "Object":
            yield entity, group
        children = entity.get("Entities")
        if isinstance(children, dict):
            yield from iter_objects(children, entity if data_type == "Group" else group)


def is_playable(obj: dict) -> bool:
    attributes = obj.get("Attributes", {})
    return bool(attributes.get("isPlayable", 0) or attributes.get("isPlayer", 0))


# --------------------------------------------------------------------------
# Equipment file (CBA settings) parsing
# --------------------------------------------------------------------------


class _SqfReader:
    """Tiny reader for the SQF literals used in CBA settings files."""

    _number = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
    _identifier = re.compile(r"[A-Za-z_]\w*")

    def __init__(self, text: str):
        self.text = text
        self.pos = 0

    def at_end(self) -> bool:
        self.skip_space()
        return self.pos >= len(self.text)

    def skip_space(self) -> None:
        text = self.text
        while self.pos < len(text):
            if text[self.pos].isspace():
                self.pos += 1
            elif text.startswith("//", self.pos):
                end = text.find("\n", self.pos)
                self.pos = len(text) if end == -1 else end + 1
            elif text.startswith("/*", self.pos):
                end = text.find("*/", self.pos + 2)
                self.pos = len(text) if end == -1 else end + 2
            else:
                break

    def peek(self) -> str:
        self.skip_space()
        return self.text[self.pos] if self.pos < len(self.text) else ""

    def identifier(self) -> str | None:
        self.skip_space()
        match = self._identifier.match(self.text, self.pos)
        if match is None:
            return None
        self.pos = match.end()
        return match.group()

    def value(self) -> Any:
        char = self.peek()
        if char in ('"', "'"):
            return self.string(char)
        if char == "[":
            return self.array()
        match = self._number.match(self.text, self.pos)
        if match:
            self.pos = match.end()
            number = match.group()
            return float(number) if any(c in number for c in ".eE") else int(number)
        word = self.identifier()
        if word is not None and word.lower() in ("true", "false"):
            return word.lower() == "true"
        raise ValueError(f"Unsupported SQF value at offset {self.pos}")

    def string(self, quote: str) -> str:
        # SQF escapes a quote inside a string by doubling it ("" or '').
        self.pos += 1
        parts = []
        while True:
            end = self.text.find(quote, self.pos)
            if end == -1:
                raise ValueError("Unterminated string")
            parts.append(self.text[self.pos : end])
            self.pos = end + 1
            if self.text.startswith(quote, self.pos):
                parts.append(quote)
                self.pos += 1
            else:
                return "".join(parts)

    def array(self) -> list:
        self.pos += 1
        items: list = []
        if self.peek() == "]":
            self.pos += 1
            return items
        while True:
            items.append(self.value())
            char = self.peek()
            self.pos += 1
            if char == "]":
                return items
            if char != ",":
                raise ValueError(f"Expected ',' or ']' at offset {self.pos - 1}")

    def skip_statement(self) -> None:
        """Skip past the next ';' that isn't inside a string or brackets."""
        depth = 0
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if char in ('"', "'"):
                try:
                    self.string(char)
                except ValueError:
                    self.pos = len(self.text)
            elif self.text.startswith(("//", "/*"), self.pos):
                self.skip_space()
            else:
                self.pos += 1
                if char in "{[(":
                    depth += 1
                elif char in "}])":
                    depth = max(depth - 1, 0)
                elif char == ";" and depth == 0:
                    return


def _unwrap_array_string(value: Any) -> Any:
    """CBA stores array settings as strings, e.g. "[[""item"",2]]"."""
    if isinstance(value, str) and value.strip().startswith("["):
        reader = _SqfReader(value)
        try:
            parsed = reader.value()
            if reader.at_end():
                return parsed
        except ValueError:
            pass
    return value


def parse_settings(code: str) -> dict[str, Any]:
    """Parse `[force [force]] name = value;` statements from a CBA settings file.

    Lines with or without the `force` prefix are read. Values that aren't
    plain literals are kept as their raw text.
    """
    settings: dict[str, Any] = {}
    reader = _SqfReader(code)
    while not reader.at_end():
        start = reader.pos
        name = reader.identifier()
        while name == "force":
            name = reader.identifier()
        if name is None or reader.peek() != "=":
            reader.pos = start
            reader.skip_statement()
            continue
        reader.pos += 1
        value_start = reader.pos
        try:
            value = _unwrap_array_string(reader.value())
            if reader.peek() not in (";", ""):
                raise ValueError("Trailing tokens after value")
            reader.pos += 1
        except ValueError:
            reader.pos = value_start
            reader.skip_statement()
            value = reader.text[value_start : reader.pos].rstrip(";").strip()
        settings[name] = value
    return settings


def load_settings(equipment_path: str | None) -> dict[str, Any]:
    if not equipment_path or not os.path.isfile(equipment_path):
        return {}
    with open(equipment_path, encoding="utf_8_sig", errors="replace") as file:
        return parse_settings(file.read())


def for_everyone(settings: dict[str, Any], slot: str) -> str:
    """The class name the AET loadout handler gives everyone for a slot."""
    setting = AET_PREFIX + FOR_EVERYONE[slot]
    if settings.get(setting + "_enabled") is True:
        return str(settings.get(setting + "_className") or NONE)
    return NONE


def needs_programmer(settings: dict[str, Any], radio: str) -> bool:
    """Whether the AET loadout handler adds a radio programmer for this radio."""
    if settings.get(AET_PREFIX + "radioProgrammersIfNeeded_enabled") is False:
        return False
    radios = settings.get(AET_PREFIX + "radiosInNeedOfProgrammer")
    if not isinstance(radios, list):
        radios = PROGRAMMER_REQUIRED_RADIOS
    return radio in radios


# --------------------------------------------------------------------------
# TFAR frequencies
# --------------------------------------------------------------------------

# Channel count and frequency range per radio type, as TFAR's 3DEN
# attributes pass them to TFAR_fnc_parseFrequenciesInput.
TFAR_RADIOS = {"sr": (8, 30, 512), "lr": (9, 30, 87)}
TFAR_SIDES = {"west": "west", "east": "east"}  # everything else -> independent


def parse_frequencies(value: Any, kind: str) -> list[str]:
    """Mirror TFAR_fnc_parseFrequenciesInput: keep in-range numbers, round to 0.1.

    Channels that aren't listed are filled with random frequencies by TFAR,
    so only the listed ones are returned.
    """
    channels, low, high = TFAR_RADIOS[kind]
    if isinstance(value, (int, float)):
        values: list = [value]
    elif isinstance(value, list):
        values = value
    elif isinstance(value, str):
        values = value.replace(" ", "").strip("[]").split(",")
    else:
        return []
    frequencies = []
    for item in values:
        try:
            number = float(str(item).strip("\"'"))
        except ValueError:
            continue
        if low <= number <= high:
            # TFAR rounds half up and drops ".0" (QTFAR_ROUND_FREQUENCYP).
            tenths = math.floor(number * 10 + 0.5)
            frequencies.append(str(tenths // 10) if tenths % 10 == 0 else f"{tenths / 10:.1f}")
    return frequencies[:channels]


def _tfar_attribute(entity: dict | None, kind: str) -> Any:
    """Value of an entity's TFAR_freq_sr / TFAR_freq_lr Eden attribute."""
    if not isinstance(entity, dict):
        return None
    attributes = entity.get("CustomAttributes", {})
    if not isinstance(attributes, dict):
        return None
    for attribute in attributes.values():
        if isinstance(attribute, dict) and attribute.get("property") == f"TFAR_freq_{kind}":
            value = attribute.get("Value", {}).get("data", {}).get("value")
            return None if value in ("", []) else value
    return None


def uses_tfar(unit: dict, group: dict | None, settings: dict[str, Any], radio: str) -> bool:
    return (
        radio.startswith("TFAR_")
        or any(key.startswith("TFAR_") for key in settings)
        or any(_tfar_attribute(e, k) is not None for e in (unit, group) for k in TFAR_RADIOS)
    )


def tfar_frequencies(unit: dict, group: dict | None, settings: dict[str, Any]) -> dict:
    """The SR/LR frequencies TFAR gives a unit at mission start.

    Same order as TFAR_fnc_getDefaultRadioSettings: the unit's own attribute,
    then its group's, then the side default if "Same frequencies for side" is
    on; otherwise TFAR picks random frequencies.
    """
    side = TFAR_SIDES.get(str(unit.get("side", "")).lower(), "independent")
    result = {}
    for kind in TFAR_RADIOS:
        frequencies: list[str] = []
        value = _tfar_attribute(unit, kind)
        if value is None:
            value = _tfar_attribute(group, kind)
        if value is not None:
            frequencies = parse_frequencies(value, kind)
        elif settings.get(f"TFAR_Same{kind.upper()}FrequenciesForSide") is True:
            frequencies = parse_frequencies(
                settings.get(f"TFAR_setting_defaultFrequencies_{kind}_{side}", ""), kind
            )
        result[kind] = [
            {"channel": index, "frequency": frequency}
            for index, frequency in enumerate(frequencies, start=1)
        ]
    return result


def extra_container_items(settings: dict[str, Any], container: str) -> list[dict]:
    """Items the AET loadout handler adds to a uniform/vest/backpack."""
    entries = settings.get(f"{AET_PREFIX}{container}Inventory", [])
    items = []
    if not isinstance(entries, list):
        return items
    for entry in entries:
        if not isinstance(entry, list) or len(entry) < 2:
            continue
        try:
            count = int(float(entry[1]))
        except (TypeError, ValueError):
            continue
        if count > 0:
            items.append({**named(str(entry[0])), "count": count})
    return items


# --------------------------------------------------------------------------
# Inventory formatting
# --------------------------------------------------------------------------


def display_name(class_name: str | None) -> str | None:
    if class_name is None or class_name == NONE:
        return None
    name = item_data.get(class_name)
    if name is None and SHOW_CLASSNAME_FOR_UNKNOWN:
        return class_name
    return name


def named(class_name: str | None) -> dict:
    class_name = class_name or NONE
    return {"name": class_name, "displayName": display_name(class_name)}


def parse_magazine(magazine: dict) -> dict:
    return {
        **named(magazine.get("name")),
        "ammoLeft": magazine.get("ammoLeft", magazine.get("count")),
    }


def parse_weapon(weapon: dict | None) -> dict:
    """Weapon with display names for its magazines and attachments."""
    if not isinstance(weapon, dict) or not weapon.get("name"):
        return named(NONE)
    result = dict(weapon)
    result.update(named(weapon.get("name")))
    if isinstance(weapon.get("firemode"), str):
        # "arifle_MX_F:Single" -> "Single"; keep values without a muzzle prefix.
        result["firemode"] = weapon["firemode"].rpartition(":")[2]
    for key in MUZZLE_MAGS:
        if isinstance(weapon.get(key), dict):
            result[key] = parse_magazine(weapon[key])
    for key in WEAPON_ATTACHMENTS:
        if isinstance(weapon.get(key), str):
            result[key] = named(weapon[key])
    return result


def _sort_key(item: dict) -> str:
    return str(item.get("displayName") or item.get("name") or "").casefold()


def _merge_stacks(items: list[dict]) -> list[dict]:
    """Merge plain item stacks with the same class name (2x + 3x -> 5x)."""
    merged: list[dict] = []
    stacks: dict[tuple, dict] = {}
    for item in items:
        if any(key in item for key in MUZZLE_MAGS + WEAPON_ATTACHMENTS):
            merged.append(item)  # weapons with mags/attachments stay separate
            continue
        key = (item.get("name"), item.get("ammoLeft"))
        if key in stacks:
            stacks[key]["count"] = (stacks[key].get("count") or 0) + (item.get("count") or 0)
        else:
            stacks[key] = item
            merged.append(item)
    return merged


def parse_container(container: dict | None, extra_items: list[dict]) -> dict:
    """Uniform, vest or backpack with its sorted cargo."""
    container = container if isinstance(container, dict) else {}
    items = []
    for cargo_name in CARGO_NAMES:
        cargo = container.get(cargo_name)
        if not isinstance(cargo, dict):
            continue
        for entry in cargo.values():
            if not isinstance(entry, dict):
                continue
            if cargo_name == "WeaponCargo":
                item = parse_weapon(entry)
            else:
                item = named(entry.get("name"))
                if cargo_name == "MagazineCargo" and "ammoLeft" in entry:
                    item["ammoLeft"] = entry["ammoLeft"]
            if entry.get("count") is not None:
                item["count"] = entry["count"]
            items.append(item)
    items = _merge_stacks(items + extra_items)
    items.sort(key=_sort_key)
    return {**named(container.get("typeName")), "items": items}


def parse_unit(unit: dict, group: dict | None, settings: dict[str, Any]) -> dict:
    """Format one playable unit's loadout in the shape the template expects."""
    attributes = unit.get("Attributes", {})
    inventory = attributes.get("Inventory", {})
    if not isinstance(inventory, dict):
        inventory = {}

    def slot(name: str) -> str:
        value = inventory.get(name)
        if isinstance(value, str) and value:
            return value
        return for_everyone(settings, name) if name in FOR_EVERYONE else NONE

    radio = slot("radio")
    # Radios that need a programmer get the TFAR MicroDAGR in the watch slot.
    watch = RADIO_PROGRAMMER if needs_programmer(settings, radio) else slot("watch")
    binocular = inventory.get("binocular")
    binocular_name = (
        binocular.get("name") if isinstance(binocular, dict) else None
    ) or for_everyone(settings, "binocular")

    unit_type = unit.get("type")
    description = attributes.get("description") or display_name(unit_type) or "Unknown unit"

    # Key order is the display order on the result page.
    loadout = {
        "primaryWeapon": parse_weapon(inventory.get("primaryWeapon")),
        "secondaryWeapon": parse_weapon(inventory.get("secondaryWeapon")),
        "handgun": parse_weapon(inventory.get("handgun")),
        **{
            container: parse_container(
                inventory.get(container), extra_container_items(settings, container)
            )
            for container in CONTAINERS
        },
        "map": named(slot("map")),
        "compass": named(slot("compass")),
        "watch": named(watch),
        "goggles": named(slot("goggles")),
        "radio": named(radio),
        "headgear": named(slot("headgear")),
        "binocular": named(binocular_name),
        "gps": named(slot("gps")),
        "hmd": named(slot("hmd")),
        "description": description,
    }
    if uses_tfar(unit, group, settings, radio):
        frequencies = tfar_frequencies(unit, group, settings)
        # Insert right after the radio so the card shows them together.
        keys = list(loadout)
        index = keys.index("radio") + 1
        loadout = dict(
            [(k, loadout[k]) for k in keys[:index]]
            + [("frequencies", frequencies)]
            + [(k, loadout[k]) for k in keys[index:]]
        )
    return loadout


def load_mission(sqm_path: str) -> dict:
    """Read a mission.sqm, binarized or not."""
    with open(sqm_path, "rb") as file:
        raw = file.read()
    if rap.is_rapified(raw):
        return rap.derapify(raw)
    return armaclass.parse(raw.decode("utf_8_sig", errors="replace"))


def parse_mission(sqm_path: str, equipment_path: str | None = None):
    """Return [mission name, list of playable unit inventories]."""
    sqm_data = load_mission(sqm_path)
    settings = load_settings(equipment_path)
    mission_name = str(sqm_data.get("sourceName", "")).replace("_", " ")
    entities = sqm_data.get("Mission", {}).get("Entities", {})
    player_inventories = [
        parse_unit(obj, group, settings)
        for obj, group in iter_objects(entities)
        if is_playable(obj)
    ]
    return [mission_name, player_inventories]
