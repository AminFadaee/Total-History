"""The pure rules that date, judge and pick great works, on the cases that once went wrong."""
import mwparserfromhell as mw
import pytest

from total_history.sources.wikidata import Entity
from total_history.works import Civilization, Claim, Figures, Work, WorkCollector, text_years


def year_claim(year: int, precision: int = 9) -> dict:
    sign = "-" if year < 0 else "+"
    return {"rank": "normal", "mainsnak": {"datavalue": {"value": {"time": f"{sign}{abs(year):04d}-00-00T00:00:00Z",
                                                                   "precision": precision}}}}


def item_claim(qid: str) -> dict:
    return {"rank": "normal", "mainsnak": {"datavalue": {"value": {"id": qid}}}}


def work(qid="Q1", kinds=("building",), editions=20, inception=None, box="", parts=(), holders=(), vital=None) -> Work:
    claims = {}
    if inception is not None:
        claims["P571"] = [year_claim(*inception) if isinstance(inception, tuple) else year_claim(inception)]
    if parts:
        claims["P527"] = [item_claim(part) for part in parts]
    if holders:
        claims["P361"] = [item_claim(holder) for holder in holders]
    entity = Entity({"id": qid, "labels": {}, "sitelinks": {"enwiki": {"title": qid}}, "claims": claims})
    infobox = {name: mw.parse(value) for name, value in (field.split("=", 1) for field in box.split("|") if field)}
    found = Work(qid, entity, set(kinds), editions, infobox, set(), {}, {}, None, vital, False, False)
    found.begun, found.done, found.date_source, found.shown_dates = WorkCollector._dating(found)
    return found


def civilization(start, end, tier="Core", start_circa=False, end_circa=False) -> Civilization:
    return Civilization("Q9", "Test", tier, "Test", "Test", start, end, start_circa, end_circa, [], [], {"Q9"})


@pytest.mark.parametrize("text, years", [
    ("6th century BC", (-600, -501)),            # Persepolis
    ("c. 539–538 BC", (-539, -538)),             # the Cyrus Cylinder
    ("7500–5700 BC", (-7500, -5700)),             # Çatalhöyük
    ("5th–4th century BC", (-500, -301)),
    ("3rd millennium BC", (-3000, -2001)),
    ("1632–1653", (1632, 1653)),                 # the Taj Mahal
    ("End of the 12th century CE", (1101, 1200)),  # the Bayon
    ("unknown", None),
])
def test_text_years(text, years):
    assert text_years(text) == years


def test_sources_more_than_fifty_years_apart_leave_the_date_empty():
    cylinder = work(kinds=("artifact",), inception=539, box="created=c. 539 BC")  # Wikidata's year lost its BC
    assert (cylinder.begun, cylinder.date_source) == (None, "disputed")


def test_a_completion_date_alone_dates_the_work():
    assert work(box="completed=1186").begun == 1186  # Ta Prohm


def test_a_building_span_counts_as_its_construction():
    taj = work(box="built=1632–1653")
    assert (taj.begun, taj.done) == (1632, 1653)


@pytest.mark.parametrize("period, circa, begun, timing", [
    ((900, 1470), True, 850, "during"),        # Chan Chan, c. 850, and Chimor from c. 900
    ((900, 1470), False, 850, "began before"),
    ((1815, 1830), False, 1831, "after"),
    ((1299, None), False, 1609, "during"),     # a period with no end
])
def test_timing(period, circa, begun, timing):
    built = work(inception=begun)
    assert WorkCollector._timing(built, civilization(*period, start_circa=circa)) == timing


def test_a_maker_counts_only_when_alive_while_the_work_was_made():
    figures = Figures([{"id": "Q5879", "civilizations": ["Test"], "lifetime": [1749, 1832]}], [civilization(1000, 1806)])
    assert figures.home("Q5879", 1560, None) is None  # Goethe and Humayun's tomb
    assert figures.home("Q5879", 1790, None) == "Q9"


def claims(*works: Work, tier="Core") -> list[Claim]:
    owner = civilization(-1000, 2000, tier)
    return [Claim(owner, built, ["wikidata:culture"], [], [], "kept: maker") for built in works]


def test_a_site_gives_way_to_its_more_famous_part():
    acropolis = work("Q10", ("archaeological site",), 93, parts=("Q11",))
    parthenon = work("Q11", ("religious building",), 135)
    assert [built.id for built in WorkCollector._pick(claims(acropolis, parthenon))] == ["Q11"]


def test_a_lesser_part_gives_way_to_its_site():
    persepolis = work("Q20", ("archaeological site",), 94)
    tachara = work("Q21", ("palace",), 16, holders=("Q20",))
    assert [built.id for built in WorkCollector._pick(claims(persepolis, tachara))] == ["Q20"]


def test_picks_follow_the_tier_quota_and_the_floor():
    works = [work(f"Q{30 + n}", editions=editions) for n, editions in enumerate((50, 40, 30, 20, 10))]
    assert [built.editions for built in WorkCollector._pick(claims(*works))] == [50, 40, 30]
    assert [built.editions for built in WorkCollector._pick(claims(*works, tier="Essential"))] == [50, 40, 30, 20]


def test_a_civilization_keeps_its_top_work_below_the_floor():
    assert [built.editions for built in WorkCollector._pick(claims(work(editions=4), work("Q2", editions=6)))] == [6]


def test_a_capital_site_is_picked_only_when_nothing_else_is_kept():
    koumbi = work("Q40", ("archaeological site",), 23)
    mosque = work("Q41", ("religious building",), 9)
    owner = civilization(500, 1300)
    capital = Claim(owner, koumbi, [], ["place:capital Koumbi Saleh"], [], "kept: capital")
    other = Claim(owner, mosque, [], ["place:within borders in 900"], [], "kept: place and date")
    assert [built.id for built in WorkCollector._pick([capital])] == ["Q40"]
    assert [built.id for built in WorkCollector._pick([capital, other])] == ["Q41"]


def test_a_wide_infobox_range_gives_way_to_wikidatas_precise_date():
    aqsa = work(inception=705, box="built=7th–8th century")
    assert aqsa.begun == 705


def test_an_important_capital_site_ranks_with_the_other_works():
    hattusa = work("Q42", ("archaeological site",), 69, vital=4)
    temple = work("Q43", ("religious building",), 30)
    owner = civilization(-1650, -1180)
    capital = Claim(owner, hattusa, [], ["place:capital Hattusa"], [], "kept: capital")
    other = Claim(owner, temple, [], ["place:within borders in -1300"], [], "kept: place and date")
    assert [built.id for built in WorkCollector._pick([capital, other])] == ["Q42", "Q43"]


def test_a_work_override_cites_and_quotes_or_gives_its_reason(tmp_path):
    from total_history.work_overrides import load_work_overrides
    path = tmp_path / "work_overrides.toml"
    path.write_text('[[work]]\nwork = "Qutb Minar"\nwork_id = "Q1"\ncivilization = "Test"\ncivilization_id = "Q9"\n'
                    'action = "set"\nclaim = "made by"\n')
    with pytest.raises(ValueError, match="cites"):
        load_work_overrides(path)
    path.write_text('[[work]]\nwork = "Qutb Minar"\nwork_id = "Q1"\ncivilization = "Test"\ncivilization_id = "Q9"\n'
                    'action = "remove"\n')
    with pytest.raises(ValueError, match="reason"):
        load_work_overrides(path)


def override(action: str, claim: str = "made by"):
    import datetime
    from total_history.work_overrides import WorkOverride
    return WorkOverride(work="Work", work_id="Q1", civilization="Test", civilization_id="Q9", action=action, claim=claim,
                        source="https://en.wikipedia.org/wiki/Work", quote="A quote.",
                        retrieved=datetime.date(2026, 11, 28), note="Not this civilization's.")


def test_overrides_set_and_remove_claims_and_fail_when_stale():
    owner, built = civilization(1000, 1300), work()
    claims = {"Q9": []}
    WorkCollector._override(claims, {"Q1": built}, {"Q9": owner}, [override("set")])
    assert [(claim.kind, claim.overridden) for claim in claims["Q9"]] == [("made by", True)]
    with pytest.raises(ValueError, match="no longer change"):
        WorkCollector._override(claims, {"Q1": built}, {"Q9": owner}, [override("set")])
    WorkCollector._override(claims, {"Q1": built}, {"Q9": owner}, [override("remove")])
    assert not claims["Q9"][0].kept


def test_a_picture_override_replaces_or_drops_the_picture_and_fails_when_stale(tmp_path):
    from total_history.work_overrides import WorkOverride, load_work_overrides
    path = tmp_path / "work_overrides.toml"
    path.write_text('[[work]]\nwork = "Adulis"\nwork_id = "Q1"\naction = "picture"\nimage = ""\n')
    with pytest.raises(ValueError, match="reason"):
        load_work_overrides(path)
    built = work()
    built.entity.data["claims"]["P18"] = [{"rank": "normal", "mainsnak": {"datavalue": {"value": "Map.png"}}}]
    drop = WorkOverride(work="Adulis", work_id="Q1", action="picture", image="", note="A trade map, not the site.")
    assert WorkCollector._pictures({"Q1": built}, [drop]) == {"Q1": ""}
    with pytest.raises(ValueError, match="no longer change"):
        WorkCollector._pictures({"Q1": built}, [WorkOverride(work="Adulis", work_id="Q1", action="picture",
                                                             image="Map.png", note="Same picture.")])


def test_an_unasked_override_keeps_the_picture_off_the_front(tmp_path):
    from total_history.work_overrides import load_work_overrides
    path = tmp_path / "work_overrides.toml"
    path.write_text('[[work]]\nwork = "Nimrud"\nwork_id = "Q1"\naction = "unasked"\n')
    with pytest.raises(ValueError, match="reason"):
        load_work_overrides(path)
    path.write_text('[[work]]\nwork = "Nimrud"\nwork_id = "Q1"\naction = "unasked"\nnote = "A ruin."\n')
    assert load_work_overrides(path)[0].action == "unasked"
