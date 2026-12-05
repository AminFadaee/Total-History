import json
import pathlib
import re
import sqlite3
import tempfile
import zipfile

import genanki
import pytest

from total_history.deck import (CIVILIZATION_TEMPLATES, CONFLICT_TEMPLATES, FIGURE_TEMPLATES, LINKS, capital_asked,
                                civilization_guid, conflict_asked, conflict_guid, figure_guid, figure_tier, known_for, named_after,
                                roles_text, sides_asked, turning_points, years_note, sides_text, study_order, told_apart, years_asked, years_text,
                                makers_text, work_maker, work_tier, work_years_asked, work_years_text)

DECK = pathlib.Path(__file__).resolve().parents[1] / "build" / "total_history.apkg"
MEDIA_REFERENCE = re.compile(r'src="([^"]+)"')
FIELD_SEPARATOR = "\x1f"


def civilization(name: str, start: int, tier: str = "Core") -> dict:
    return {"id": name, "name": name, "period": {"start": {"earliest": start}}, "map_year": start, "tier": tier}


def figure(name: str, born: int, civilizations: list[str], role: str = "King", contribution: str = "", legacy: str = "",
           vital_level: int | None = 4, languages: int = 60) -> dict:
    return {"id": name, "name": name, "lifetime": [born, born + 60], "civilizations": civilizations, "role": role,
            "contribution": contribution, "legacy": legacy, "vital_level": vital_level, "languages": languages}


@pytest.mark.parametrize("name, capital", [("Republic of Genoa", "Genoa"), ("Caliphate of Córdoba", "Córdoba"),
                                           ("Mexico", "Mexico City"), ("Sparta", "Sparta")])
def test_a_capital_in_the_civilizations_name_gives_it_away(name, capital):
    assert named_after(name, capital)


@pytest.mark.parametrize("name, capital", [("Parthian Empire", "Ctesiphon"), ("Babylonia", "Babylon"),
                                           ("East Franks", "Frankfurt")])
def test_a_capital_that_only_resembles_the_name_is_still_asked(name, capital):
    assert not named_after(name, capital)


def test_a_capital_card_is_made_unless_every_capital_gives_itself_away():
    def asked(name: str, *capitals: str) -> bool:
        return capital_asked({"name": name, "capitals": [{"name": capital} for capital in capitals]})
    assert asked("Delhi Sultanate", "Lahore", "Delhi", "Agra")
    assert not asked("Republic of Genoa", "Genoa")
    assert not asked("Brythons")


def test_known_for_is_left_out_when_the_legacy_line_repeats_it():
    line = "The founder of the first empire of the steppe and its lawgiver."
    assert known_for(figure("A", 1, [], contribution=line, legacy=line)) == ""
    assert known_for(figure("A", 1, [], contribution=line, legacy="He built the great canal.")) == line


def test_the_reverse_card_needs_more_than_a_role_and_words_no_one_shares():
    alone = figure("Ousas", 300, [], role="King of Aksum")
    twins = [figure(name, 300, [], role="King of Aksum", contribution="He minted coins.") for name in ("Ebana", "Nezool")]
    told = figure("Ezana", 320, [], role="King of Aksum", contribution="The first king of Aksum to embrace Christianity.")
    assert told_apart([alone, *twins, told]) == {"Ezana"}


def test_new_cards_follow_each_civilization_with_its_people():
    rome, han = civilization("Rome", -27), civilization("Han", -202)
    people = [figure("Trajan", 53, ["Rome"]), figure("Augustus", -63, ["Elsewhere", "Rome"]), figure("Wu", -156, ["Han"]),
              figure("Stranger", -100, ["Elsewhere"])]
    order = study_order([rome, han], people)
    assert sorted(order, key=order.get) == ["Han", "Wu", "Stranger", "Rome", "Augustus", "Trajan"]


def test_new_cards_come_a_tier_at_a_time():
    rome, han = civilization("Rome", -27, "Essential"), civilization("Han", -202)
    people = [figure("Augustus", -63, ["Rome"], languages=200), figure("Trajan", 53, ["Rome"]),
              figure("Wu", -156, ["Han"], languages=150), figure("Nerva", 30, ["Rome"], vital_level=5, languages=200)]
    order = study_order([rome, han], people)
    assert sorted(order, key=order.get) == ["Wu", "Rome", "Augustus", "Han", "Trajan", "Nerva"]
    assert order["Trajan"] > order["Han"] and order["Nerva"] == len(order)


@pytest.mark.parametrize("vital_level, languages, tier", [(4, 150, "Essential"), (4, 149, "Core"), (5, 250, "Extended"),
                                                           (None, 115, "Extended")])
def test_a_figures_tier_follows_the_vital_articles_and_its_languages(vital_level, languages, tier):
    assert figure_tier(figure("A", 1, [], vital_level=vital_level, languages=languages)) == tier


@pytest.mark.parametrize("template", CIVILIZATION_TEMPLATES + FIGURE_TEMPLATES + CONFLICT_TEMPLATES,
                         ids=lambda template: template.name)
def test_no_question_shows_the_links(template):
    assert "links" not in template.front and LINKS not in template.back


@pytest.fixture(scope="module")
def package() -> dict:
    if not DECK.exists():
        pytest.skip("build the deck first")
    with zipfile.ZipFile(DECK) as archive, tempfile.TemporaryDirectory() as folder:
        archive.extract("collection.anki2", folder)
        media = set(json.loads(archive.read("media")).values())
        with sqlite3.connect(pathlib.Path(folder) / "collection.anki2") as collection:
            models = json.loads(collection.execute("SELECT models FROM col").fetchone()[0])
            notes = collection.execute("SELECT id, guid, mid, flds FROM notes").fetchall()
            cards = collection.execute("SELECT nid, ord, due FROM cards").fetchall()
    return {"media": media, "models": models, "notes": notes, "cards": cards}


def test_the_deck_holds_every_civilization_figure_conflict_and_work_once(package, civilizations, figures, conflicts, works):
    guids = [guid for _, guid, _, _ in package["notes"]]
    asked = [document for document in conflicts.values() if conflict_asked(document)]
    assert len(guids) == len(set(guids)) == len(civilizations) + len(figures) + len(asked) + len(works)


def test_every_picture_on_a_card_is_in_the_package(package):
    used = {name for *_, fields in package["notes"] for name in MEDIA_REFERENCE.findall(fields)}
    assert used <= package["media"]


def test_every_answer_ends_with_its_links_and_no_question_has_them(package):
    for model in package["models"].values():
        for template in model["tmpls"]:
            assert LINKS in template["afmt"] and LINKS not in template["qfmt"], template["name"]


def test_every_note_has_its_own_place_among_the_new_cards(package):
    places = {note: due for note, _, due in package["cards"]}
    assert all(places[note] == due for note, _, due in package["cards"])
    assert sorted(places.values()) == list(range(1, len(package["notes"]) + 1))


def test_no_card_asks_for_a_legacy_line(package):
    names = {template["name"] for model in package["models"].values() for template in model["tmpls"]}
    assert not {name for name in names if "Legacy" in name}


def test_a_civilization_never_shares_a_note_with_a_country_deck():
    assert civilization_guid("Q414") != genanki.guid_for("Q414")


def test_figures_keep_their_notes():
    assert figure_guid("Q517") == genanki.guid_for("Q517")


def test_a_conflict_never_shares_a_note_with_a_civilization():
    assert conflict_guid("Q8418") not in (civilization_guid("Q8418"), figure_guid("Q8418"))


def conflict(title: str, years: tuple, sides: list[list[str]], roles: dict, vital_level: int | None = None,
             infobox_years: tuple | None = None) -> dict:
    box = infobox_years or years
    confirmed = years[0] is not None and abs(years[0] - box[0]) <= 1 and abs(years[1] - box[1]) <= 1
    return {"id": title, "title": title, "years": list(years), "vital_level": vital_level,
            "infobox_years": list(box), "years_confirmed": confirmed,
            "sides": [{"combatants": names, "civilizations": []} for names in sides],
            "roles": {role: [{"name": name} for name in names] for role, names in roles.items()}}


def test_who_fought_names_both_sides_and_is_asked_only_of_a_clean_infobox():
    carrhae = conflict("Battle of Carrhae", (-53, -53), [["Roman Republic"], ["Parthian Empire"]], {"central": ["Parthian Empire"]})
    lepanto = conflict("Battle of Lepanto", (1571, 1571), [["Spanish Empire", "Republic of Venice", "Papal States"],
                                                          ["Ottoman Empire"]], {"second": ["Ottoman Empire"]})
    assert sides_text(carrhae) == "Roman Republic against Parthian Empire"
    assert sides_text(lepanto) == "Spanish Empire, Republic of Venice and Papal States against Ottoman Empire"
    assert sides_asked(carrhae) and sides_asked(lepanto)
    crowded = conflict("Crowded", (1, 2), [["A", "B", "C", "D", "E"], ["F"]], {"central": ["F"]})
    three = conflict("Three", (1, 2), [["A"], ["B"], ["C"]], {"central": ["A"]})
    world = conflict("World War II", (1939, 1945), [["Allies"], ["Axis"]], {"big": ["Nazi Germany"]})
    assert not any(sides_asked(document) for document in (crowded, three, world))


def test_only_big_wars_and_the_better_known_conflicts_ask_when():
    assert years_text(conflict("Punic Wars", (-264, -146), [], {})) == "264–146 BC"
    assert years_text(conflict("Battle of Carrhae", (-53, -53), [], {})) == "53 BC"
    assert years_asked(conflict("Punic Wars", (-264, -146), [], {"central": ["Carthage"]}, vital_level=4))
    assert years_asked(conflict("World War I", (1914, 1918), [], {"big": ["German Empire"]}))
    assert not years_asked(conflict("Battle of Carrhae", (-53, -53), [], {"central": ["Parthian Empire"]}, vital_level=5))


def test_the_back_says_what_the_conflict_was_to_each_civilization():
    aztecs = conflict("Spanish conquest of the Aztec Empire", (1519, 1521), [], {
        "ending": ["Aztec Triple Alliance"], "central": ["Crown of Castile"]})
    assert roles_text(aztecs) == "Ended Aztec Triple Alliance · Defining conflict of Crown of Castile"


def test_conflicts_follow_their_civilization_and_its_people():
    rome, han = civilization("Rome", -27), civilization("Han", -202)
    people = [figure("Trajan", 53, ["Rome"])]
    wars = [conflict("Dacian Wars", (101, 106), [], {"central": ["Rome"]}), conflict("Elsewhere", (-300, -290), [], {})]
    order = study_order([rome, han], people, wars)
    assert sorted(order, key=order.get) == ["Han", "Rome", "Trajan", "Dacian Wars", "Elsewhere"]


def test_rise_and_fall_name_the_conflict_with_its_years():
    texas = conflict("Texas Revolution", (1835, 1836), [], {"founding": ["Republic of Texas"]})
    texas["roles"]["founding"][0]["id"] = "Q170588"
    aztecs = conflict("Spanish conquest of the Aztec Empire", (1519, 1521), [], {"ending": ["Aztec Triple Alliance"]})
    aztecs["roles"]["ending"][0]["id"] = "Q12542"
    assert turning_points([texas, aztecs]) == {"Q170588": {"Rise": "Texas Revolution (1835–1836)"},
                                              "Q12542": {"Fall": "Spanish conquest of the Aztec Empire (1519–1521)"}}


def test_new_card_types_come_after_the_old_ones_so_reviews_keep_their_cards():
    names = [template.name for template in CIVILIZATION_TEMPLATES]
    assert names[-2:] == ["Rise", "Fall"] and names.index("Where") == len(names) - 3


def test_when_is_asked_only_when_the_sources_agree_and_the_back_says_when_they_do_not():
    wars = conflict("American Indian Wars", (1609, 1924), [], {"big": ["United States of America"]}, infobox_years=(1609, 1890))
    assert not years_asked(wars)
    assert years_note(wars) == "Sources differ: 1609–1924 (Wikidata) · 1609–1890 (Wikipedia)"
    punic = conflict("Punic Wars", (-264, -146), [], {"central": ["Carthage"]}, vital_level=4, infobox_years=(-264, -146))
    assert years_asked(punic) and years_note(punic) == ""


def work_document(years=(1631, 1653), claims=(("Mughal Empire", "made by", 1),), makers=None, infobox_makers=None):
    return {"id": "Q1", "name": "Taj Mahal", "years": list(years), "image": "", "picture": "",
            "makers": makers or {}, "infobox_makers": infobox_makers or {},
            "claims": [{"id": f"Q{n}", "name": name, "claim": claim, "rank": rank, "nested": False, "evidence": []}
                       for n, (name, claim, rank) in enumerate(claims)]}


@pytest.mark.parametrize("years, text", [
    ((1631, 1653), "1631–1653"),
    ((-447, -432), "447–432 BC"),
    ((-600, -501), "6th century BC"),   # Persepolis, dated only to the century
    ((1661, None), "1661"),
    ((None, None), ""),
])
def test_work_years_text(years, text):
    assert work_years_text(work_document(years)) == text


def test_a_work_whose_builders_are_centuries_apart_is_not_asked_its_date():
    wall = work_document((-709, None), (("Qin dynasty", "made by", 1), ("Ming Dynasty", "made by", 1)))
    assert not work_years_asked(wall, {"Qin dynasty": -221, "Ming Dynasty": 1368})
    assert work_years_asked(work_document(), {"Mughal Empire": 1526})
    assert not work_years_asked(work_document((None, None)), {"Mughal Empire": 1526})


def test_the_maker_card_asks_only_for_a_figure_of_the_deck():
    versailles = work_document(makers={"architect": [{"id": "Q310530", "name": "Louis Le Vau"}],
                                       "commissioned by": [{"id": "Q7742", "name": "Louis XIV of France"}]})
    assert work_maker(versailles, {"Q7742"}) == ("Commissioned by", "Louis XIV of France")
    assert work_maker(versailles, set()) == ("", "")
    assert makers_text(versailles) == "Architect: Louis Le Vau · Commissioned by: Louis XIV of France"


def test_a_work_takes_the_highest_tier_of_the_civilizations_that_picked_it():
    supper = work_document(claims=(("Duchy of Milan", "made in the realm", None), ("Republic of Florence", "made by", 1)))
    assert work_tier(supper, {"Duchy of Milan": "Extended", "Republic of Florence": "Core"}) == "Core"


def test_maps_and_photos_open_in_the_zoom_view():
    from total_history.deck import ZOOM_CSS, ZOOM_SCRIPT
    assert '".map img, .photo img"' in ZOOM_SCRIPT
    assert ".map img, .photo img { cursor: zoom-in; }" in ZOOM_CSS
