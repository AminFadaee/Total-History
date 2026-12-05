import logging
import re
from collections import defaultdict
from dataclasses import dataclass, field

import geopandas as gpd
import mwparserfromhell as mw
from shapely.geometry import Point

from total_history.births import distance_km
from total_history.http import Http
from total_history.naming import slugify
from total_history.sources import vital
from total_history.sources.cliopatria import Cliopatria
from total_history.sources.wikidata import Entity, Wikidata, entity_id
from total_history.sources.wikipedia import Wikipedia, lead_links, link_targets, plain_text, without_notes
from total_history.work_overrides import WorkOverride

WORK_ROOTS = {"Q811979": "structure", "Q839954": "archaeological site", "Q838948": "work of art", "Q1640824": "inscription",
              "Q87167": "manuscript", "Q4989906": "monument", "Q220659": "artifact", "Q3305213": "painting",
              "Q860861": "sculpture", "Q219423": "mural", "Q133067": "mosaic", "Q178743": "stele", "Q245117": "relief",
              "Q41176": "building", "Q24398318": "religious building", "Q16560": "palace", "Q381885": "tomb",
              "Q57821": "fortification", "Q12518": "tower", "Q12280": "bridge", "Q125191": "photograph",
              "Q486972": "settlement", "Q515": "city", "Q24336466": "fictional", "Q14897293": "fictional",
              "Q184296": "tapestry", "Q4006": "map"}
UTILITY_ROOTS = ["Q548662", "Q55488", "Q1248784", "Q62447", "Q245016", "Q1076486", "Q27686", "Q11303", "Q18142",
                 "Q1021645", "Q41253", "Q1144661", "Q16917", "Q11315", "Q131569", "Q852190", "Q44782", "Q23442"]
SETTLEMENT_KINDS = {"settlement", "city"}
PLACE_KINDS = {"structure", "archaeological site", "building", "religious building", "palace", "tomb", "fortification",
               "tower", "bridge", "monument"}
OBJECT_KINDS = {"work of art", "inscription", "manuscript", "artifact", "painting", "sculpture", "mural", "mosaic",
                "stele", "relief", "photograph", "tapestry", "map"}
WORK_KINDS = PLACE_KINDS | OBJECT_KINDS
PHYSICAL_KINDS = WORK_KINDS - {"work of art"}
CLAIM_PROPS = {"P2596": "culture", "P495": "country of origin", "P17": "country", "P88": "commissioned by",
               "P170": "creator", "P84": "architect", "P127": "owned by", "P361": "part of", "P1071": "made in"}
STRONG_CLAIMS = {"culture", "country of origin", "commissioned by", "creator", "architect", "made in"}
REVERSE_PROPS = [prop for prop in CLAIM_PROPS if prop != "P17"]
MAKER_PROPS = {"P170": "creator", "P84": "architect", "P88": "commissioned by", "P193": "main building contractor",
               "P287": "designed by"}
START_PROPS = ["P571", "P580", "P585"]
COMPLETION_PROPS = ["P1619"]
PLACE_PROPS = ["P189", "P1071"]
CULTURE, STYLE, PART_OF, HAS_PART, POPULATION, IMAGE, COORDINATES = "P2596", "P149", "P361", "P527", "P1082", "P18", "P625"
SUBCLASS, INSTANCE = "P279", "P31"
KEPT_PROPS = [*CLAIM_PROPS, *MAKER_PROPS, *START_PROPS, *COMPLETION_PROPS, *PLACE_PROPS, STYLE, HAS_PART, POPULATION,
              IMAGE, COORDINATES, SUBCLASS, INSTANCE]
WORLD_HERITAGE = "Q9259"
WORK_INFOBOXES = ["Infobox ancient site", "Infobox artwork", "Infobox religious building", "Infobox building",
                  "Infobox historic site", "Infobox artifact", "Infobox monument", "Infobox military installation",
                  "Infobox bridge", "Infobox manuscript", "Infobox palace", "Infobox mosque", "Infobox church",
                  "Infobox Hindu temple", "Infobox Buddhist temple", "Infobox castle"]
MAKER_FIELDS = re.compile(r"^(artist|architects?|builders?|built_by|designers?|creators?|sculptors?|commissioned(_by)?|"
                          r"client|founders?|founded_by|patron|scribe|engineer|architect\d|built_for)$")
START_FIELDS = re.compile(r"^(built|date|dates|begin|start_date|established|founded|date_built|construction_start_date|"
                          r"created)$")
OBJECT_START_FIELDS = re.compile(r"^(years?|period)$")
COMPLETION_FIELDS = re.compile(r"^(completion_date|completed|completion|opened)$")
CULTURE_FIELDS = ("culture", "cultures")
CENTURY = re.compile(r"(\d{1,2})(?:st|nd|rd|th)[\s-]+(?:century|c\.)\s*(BCE|BC)?", re.IGNORECASE)
CENTURY_RANGE = re.compile(r"(\d{1,2})(?:st|nd|rd|th)?\s*[–-]\s*(\d{1,2})(?:st|nd|rd|th)[\s-]+centur(?:y|ies)\s*(BCE|BC)?",
                           re.IGNORECASE)
MILLENNIUM = re.compile(r"(\d{1,2})(?:st|nd|rd|th)[\s-]+millennium\s*(BCE|BC)?", re.IGNORECASE)
YEAR_RANGE = re.compile(r"(\d{1,5})\s*[–-]\s*(\d{1,5})\s*(BCE|BC|AD|CE)\b")
ERA_YEAR = re.compile(r"(\d{1,4})\s*(BCE|BC|AD|CE)\b|\b(AD|CE)\s*(\d{1,4})\b")
BARE_YEAR = re.compile(r"(?<![\d/])(\d{3,4})(?!\d)")
BC = re.compile(r"\bBCE?\b")
CIRCA = re.compile(r"\b(c|ca)\.|\bcirca\b", re.IGNORECASE)
OBJECTS_ARTICLE = "A History of the World in 100 Objects"
WORKS_VITAL_PREFIXES = ("Vital articles/Level 3", "Vital articles/Level 4/Arts", "Vital articles/Level 5/Arts",
                        "Vital articles/Level 5/History", "Vital articles/Level 5/Geography/Physical",
                        "Vital articles/Level 4/Technology", "Vital articles/Level 5/Technology")
BUILDING_RANGE_YEARS = 150
DATES_AGREE_YEARS = 50
CIRCA_SLACK_YEARS = 50
READ_SLACK_YEARS = 200
SHOWN_DATE_CHARS = 40
OPEN_END = 2026
UNBOUNDED_START = -10**5
CAPITAL_RADIUS_KM = 25
NEARBY_EDITIONS = 8
BORDER_BUFFER_KM = 5
FIGURE_OUTSIDE_KM = 25
NESTED_SHARE = 0.9
EQUAL_AREA = "EPSG:6933"
QUERY_BATCH = 200
ENTITY_BATCH = 5000
QUOTAS = {"Essential": 8, "Core": 3, "Extended": 1}
FLOOR_EDITIONS = 15
NATURAL_ROOTS = ["Q8502", "Q8072", "Q23397", "Q131681", "Q3024240"]
MADE_BY, MADE_IN_REALM, WEAK = "made by", "made in the realm", "weak"
OVERRIDDEN = "kept: override"
CAPITAL_PROP, ORIGIN = "P36", "P495"
GENERIC_WORDS = {"kingdom", "empire", "republic", "sultanate", "khanate", "dynasty", "caliphate", "principality", "duchy",
                 "grand", "holy", "united", "state", "states", "federation", "confederation", "emirate", "the", "first",
                 "second", "third", "great", "old", "new", "county", "margraviate", "union", "commonwealth", "imperial",
                 "people's", "socialist", "democratic", "federal", "federated", "free", "kingdoms", "realm", "land"}
TITLE_QUALIFIER = re.compile(r"\s*\(.*\)$")

logger = logging.getLogger(__name__)


def text_years(text: str) -> tuple[int, int] | None:
    """The first and last year a date text gives, reading centuries, years marked BC or AD, and bare years."""
    def century(number: int, bc: bool) -> list[int]:
        return [-number * 100, -(number - 1) * 100 - 1] if bc else [(number - 1) * 100 + 1, number * 100]

    years = []
    for match in CENTURY.finditer(text):
        years += century(int(match.group(1)), bool(match.group(2)))
    for match in CENTURY_RANGE.finditer(text):
        years += century(int(match.group(1)), bool(match.group(3))) + century(int(match.group(2)), bool(match.group(3)))
    for match in MILLENNIUM.finditer(text):
        number = int(match.group(1))
        years += [-number * 1000, -(number - 1) * 1000 - 1] if match.group(2) else [(number - 1) * 1000 + 1, number * 1000]
    for match in YEAR_RANGE.finditer(text):
        sign = -1 if match.group(3).upper().startswith("B") else 1
        years += [sign * int(match.group(1)), sign * int(match.group(2))]
    for match in ERA_YEAR.finditer(text):
        if match.group(1):
            year = int(match.group(1))
            years.append(-year if match.group(2).upper().startswith("B") else year)
        else:
            years.append(int(match.group(4)))
    if not years:
        bc = bool(BC.search(text))
        years = [-int(y) if bc else int(y) for y in BARE_YEAR.findall(text)]
    return (min(years), max(years)) if years else None


def infobox(wikitext: str) -> dict[str, mw.wikicode.Wikicode]:
    for template in mw.parse(wikitext).filter_templates(recursive=False):
        if str(template.name).strip().lower().startswith("infobox"):
            return {str(p.name).strip().lower(): without_notes(p.value) for p in template.params}
    return {}


def nearby_queries(lon: float, lat: float) -> list[str]:
    """Items with eight or more language editions within 25 km of a point, standing there or made or found there."""
    around = (f'SERVICE wikibase:around {{{{ ?{{}} wdt:P625 ?loc . bd:serviceParam wikibase:center '
              f'"Point({lon} {lat})"^^geo:wktLiteral ; wikibase:radius "{CAPITAL_RADIUS_KM}" . }}}}')
    linked = f"?w wikibase:sitelinks ?links . FILTER(?links >= {NEARBY_EDITIONS})"
    return [f"SELECT DISTINCT ?w WHERE {{ {around.format('w')} {linked} }}",
            f"SELECT DISTINCT ?w WHERE {{ {around.format('place')} ?w wdt:P189|wdt:P1071 ?place . {linked} }}"]


def portable(kinds: set[str]) -> bool:
    """An object, which may have been moved since it was made, rather than a place."""
    return bool(kinds & OBJECT_KINDS) and not kinds & PLACE_KINDS


def main_image(entity: Entity) -> str:
    return next((claim["mainsnak"]["datavalue"]["value"] for claim in entity.statements(IMAGE)), "")


def override_pictures(current: dict[str, str], overrides: list[WorkOverride]) -> dict[str, str]:
    """The pictures the reviewed overrides replace, or drop when they give none; one that no longer changes anything
    fails."""
    if stale := [override.who for override in overrides if current.get(override.work_id) == override.image]:
        raise ValueError(f"Picture overrides that no longer change anything: {'; '.join(stale)}")
    return {override.work_id: override.image for override in overrides}


def compact(entity: Entity) -> Entity:
    """The item with only the statements the works read, since tens of thousands of whole items do not fit in memory."""
    claims = entity.data.get("claims", {})
    return Entity({"id": entity.id,
                   "labels": {k: v for k, v in entity.data.get("labels", {}).items() if k in ("en", "mul")},
                   "sitelinks": entity.data.get("sitelinks", {}),
                   "claims": {prop: claims[prop] for prop in KEPT_PROPS if prop in claims}})


@dataclass
class Civilization:
    id: str
    name: str
    tier: str
    wikipedia: str
    article: str
    start: int | None
    end: int | None
    start_circa: bool
    end_circa: bool
    capitals: list[tuple[str, tuple[float, float] | None]]
    parts: list[str]
    identities: set[str]
    linked: set[str] = field(default_factory=set)
    searched: set[str] = field(default_factory=set)
    reverse: set[str] = field(default_factory=set)
    nearby: set[str] = field(default_factory=set)
    made_by_figures: set[str] = field(default_factory=set)
    inside: set[str] = field(default_factory=set)

    @property
    def found(self) -> set[str]:
        return self.linked | self.searched | self.reverse | self.nearby | self.made_by_figures | self.inside

    def clamp(self, year: int) -> int:
        year = max(year, self.start) if self.start is not None else year
        return min(year, self.end) if self.end is not None else year

    def existed(self, begun: int | None, done: int | None) -> bool:
        finish = done if done is not None else begun
        return begun is None or ((self.start is None or self.start <= finish) and (self.end is None or begun <= self.end))

    def contains(self, other: "Civilization") -> bool:
        first = self.start if self.start is not None else UNBOUNDED_START
        other_first = other.start if other.start is not None else UNBOUNDED_START
        return (first <= other_first and (other.end or OPEN_END) <= (self.end or OPEN_END)
                and (self.start, self.end) != (other.start, other.end))


@dataclass
class Work:
    id: str
    entity: Entity
    kinds: set[str]
    editions: int
    box: dict[str, mw.wikicode.Wikicode]
    lead: set[str]
    makers: dict[str, list[str]]
    box_makers: dict[str, list[str]]
    location: tuple[float, float] | None
    vital_level: int | None
    unesco: bool
    hundred_objects: bool
    begun: int | None = None
    done: int | None = None
    date_source: str = ""
    shown_dates: str = ""
    kind: str = ""
    origins: list[tuple[str, tuple[float, float]]] = field(default_factory=list)

    @property
    def title(self) -> str | None:
        return self.entity.enwiki

    @property
    def famous(self) -> bool:
        return self.vital_level is not None or self.unesco or self.hundred_objects

    @property
    def place(self) -> bool:
        kinds = self.kinds & WORK_KINDS
        return bool(kinds & PLACE_KINDS) and not (kinds & OBJECT_KINDS and not kinds & PLACE_KINDS - {"monument", "structure"})

    @property
    def notable(self) -> bool:
        return self.editions >= FLOOR_EDITIONS or self.famous

    @property
    def image(self) -> str:
        return main_image(self.entity)

    @property
    def settlement(self) -> bool:
        return bool(self.kinds & SETTLEMENT_KINDS)

    @property
    def circa(self) -> bool:
        return bool(CIRCA.search(self.shown_dates)) or any(year.approximate for prop in START_PROPS
                                                          for year in self.entity.years(prop))


@dataclass
class Claim:
    civilization: Civilization
    work: Work
    strong: list[str]
    place: list[str]
    weak: list[str]
    verdict: str

    @property
    def kept(self) -> bool:
        return self.verdict.startswith("kept")

    @property
    def overridden(self) -> bool:
        return self.verdict == OVERRIDDEN

    @property
    def kind(self) -> str:
        return MADE_BY if self.strong else MADE_IN_REALM if self.place else WEAK

    @property
    def within_borders(self) -> bool:
        return any(evidence.startswith("place:within borders") for evidence in self.place)


class Borders:
    """Each civilization's Cliopatria shapes, its own and its parts', in an equal-area projection."""

    def __init__(self, cliopatria: Cliopatria, civilizations: list[Civilization]):
        self.cliopatria = cliopatria
        self.by_id = {civilization.id: civilization for civilization in civilizations}
        self._frames: dict[str, tuple] = {}
        self._points: dict[tuple[float, float], Point] = {}
        self._unions: dict[tuple[str, int], object] = {}

    def _frame(self, civilization_id: str) -> tuple:
        if civilization_id not in self._frames:
            civilization = self.by_id[civilization_id]
            rows = self.cliopatria.frame[self.cliopatria.frame.Name.isin([civilization.name, *civilization.parts])]
            self._frames[civilization_id] = (rows, rows.geometry.to_crs(EQUAL_AREA))
        return self._frames[civilization_id]

    def _drawn(self, civilization_id: str, year: int):
        rows, projected = self._frame(civilization_id)
        return projected[((rows.FromYear <= year) & (rows.ToYear >= year)).to_numpy()]

    def outside_km(self, civilization: Civilization, spot: tuple[float, float], year: int) -> float | None:
        """How far the spot lies outside the civilization's borders in the year, clamped to its period; None when
        no borders are drawn then."""
        drawn = self._drawn(civilization.id, civilization.clamp(year))
        if not len(drawn):
            return None
        if spot not in self._points:
            self._points[spot] = gpd.GeoSeries([Point(spot)], crs=4326).to_crs(EQUAL_AREA)[0]
        return drawn.distance(self._points[spot]).min() / 1000

    def ever_near(self, civilization: Civilization, spot: tuple[float, float]) -> bool:
        """Whether the civilization's borders, in any year they are drawn, come within 25 km of the spot; an overseas
        empire's home capital lies outside them."""
        rows, projected = self._frame(civilization.id)
        if not len(rows):
            return True
        if spot not in self._points:
            self._points[spot] = gpd.GeoSeries([Point(spot)], crs=4326).to_crs(EQUAL_AREA)[0]
        return projected.distance(self._points[spot]).min() / 1000 <= CAPITAL_RADIUS_KM

    def drawn_elsewhere(self, civilization: Civilization, spot: tuple[float, float], year: int) -> bool:
        """Whether Cliopatria draws the spot inside a polity in the year that is not the civilization or one of its
        parts: Britain in 1961 for the British Empire, which has no borders of its own then."""
        frame = self.cliopatria.frame
        point = Point(spot)
        rows = frame.iloc[frame.sindex.query(point, predicate="intersects")]
        rows = rows[(rows.FromYear <= year) & (rows.ToYear >= year)]
        return bool(len(rows) and not rows.Name.isin([civilization.name, *civilization.parts]).all())

    def shape(self, civilization: Civilization, year: int):
        if (civilization.id, year) not in self._unions:
            drawn = self._drawn(civilization.id, year)
            self._unions[civilization.id, year] = drawn.union_all() if len(drawn) else None
        return self._unions[civilization.id, year]


class Figures:
    """The deck's figures by Wikidata item: each one's home civilization, the first of theirs in the deck, and lifetime."""

    def __init__(self, documents: list[dict], civilizations: list[Civilization]):
        by_name = {civilization.name: civilization.id for civilization in civilizations}
        self.homes: dict[str, str] = {}
        self.lifetimes: dict[str, tuple[int, int]] = {}
        for document in documents:
            if home := next((by_name[name] for name in document["civilizations"] if name in by_name), None):
                self.homes[document["id"]] = home
            if document.get("lifetime"):
                self.lifetimes[document["id"]] = tuple(document["lifetime"])

    def home(self, person: str, begun: int | None, done: int | None) -> str | None:
        """The person's home civilization, when they were alive at some time while the work was made."""
        if person in self.lifetimes and begun is not None:
            born, died = self.lifetimes[person]
            if not (born <= (done if done is not None else begun) and begun <= died):
                return None
        return self.homes.get(person)


class WorkCollector:
    """The great works of the deck's civilizations: buildings, sites, monuments, sculpture, painting, inscriptions and
    other made objects, each assigned to the civilizations that made it or under which it was made.

    A civilization's candidates are the works its English Wikipedia article links to, the articles with a work's
    infobox that link to it, the items Wikidata names it the culture, country of origin, commissioner, creator,
    architect, owner, whole or place of making of, the items with eight or more language editions within 25 km of its
    capitals, and the works its own figures made; the works on Vital Articles, the UNESCO World Heritage List and A
    History of the World in 100 Objects are candidates of every civilization. Wikidata must class each as a physical
    work: not a city still lived in, not fictional, and not a station, airport, base, sports venue, hotel, tower block,
    office, cinema, ride, hospital, shopping centre, treaty, wreck, port or island unless it is on one of those lists.

    A work is dated from Wikidata's inception and the infobox's dates, an infobox range wider than 150 years giving way
    to Wikidata's most precise date; a start the two give more than 50 years apart is disputed and left empty, a
    completion date alone dates a work that has no start, and a site with no date of its own takes those of two or more
    parts made within 150 years of each other. A civilization keeps a work
    begun in its period, or 50 years either side when either date is approximate, or completed in it:
    - made by it, when Wikidata or the infobox names the civilization or one of its own figures as the maker, the
      figure alive while it was made, or Wikidata's culture or its whole; a figure counts only when the work lies within
      25 km of the civilization's borders, and a culture alone needs a date or a second source when the work is undated;
    - made in its realm, when the work lies within 5 km of its drawn borders that year or within 25 km of a capital
      while no borders are drawn and Cliopatria draws no other polity there, a capital its borders ever reach,
      unless another deck civilization that existed then made it; a portable work is placed
      where it was made or found, and one with no place by the capital of the country Wikidata gives as its origin;
    - or on two kinds of weaker evidence, or the two articles linking each other.

    When two civilizations keep a work, one whose claim rests on a capital alone gives way to one whose drawn borders
    hold it, and a claim made in the realm of a state whose borders hold 90% of a smaller claimant's gives way to that
    state. The rest stay as disputes of all their claimants. Reviewed overrides then set or remove a civilization's
    claim, each set one citing and quoting its source, replace or drop a picture that does not show the work, or keep a
    picture that is hard to place, a ruin, off the front of a card.

    Each civilization's kept works are ranked by language editions, a part and the site holding it counting once, as
    the more famous of the two. It picks up to 8 for Essential, 3 for Core and 1 for Extended, each with 15 language
    editions or on one of the lists, and otherwise its top work. A city is picked only when its picture is asked: a city
    is a place works stand in, so its monuments and objects are searched too (the Mask of Warka in Uruk); a city that was
    one of the civilization's capitals is kept for it even when it is older or undated (Nineveh, Petra). Mountains,
    volcanoes, lakes, reservoirs, former countries and Wikidata classes are not works."""

    def __init__(self, http: Http):
        self.http = http
        self.wikipedia = Wikipedia(http)
        self.wikidata = Wikidata(http)
        self.naming: dict[str, str] = {}
        self.box_items: dict[str, str] = {}
        self.box_people: dict[str, str] = {}
        self.people: dict[str, str] = {}
        self.styles: dict[str, str | None] = {}
        self.culture_parents: dict[str, set[str]] = defaultdict(set)
        self.work_classes: set[str] = set()

    def collect(self, documents: list[dict], figure_documents: list[dict],
                overrides: list[WorkOverride] = ()) -> list[dict]:
        civilizations = self._civilizations(documents)
        by_id = {civilization.id: civilization for civilization in civilizations}
        if unknown := [override.who for override in overrides if override.civilization_id and override.civilization_id not in by_id]:
            raise ValueError(f"Work overrides name civilizations not in the deck: {'; '.join(unknown)}")
        figures = Figures(figure_documents, civilizations)
        self._search(civilizations, figures)
        levels, hundred, unesco = self._famous()
        famous = {page.qid for page in self.wikipedia.resolve(sorted(levels)).values() if page.qid} | hundred | unesco
        forced = {override.work_id for override in overrides}
        works = self._works(civilizations, famous, levels, hundred, unesco, forced)
        if missing := [override.who for override in overrides if override.work_id not in works]:
            raise ValueError(f"Work overrides name items Wikidata does not have: {'; '.join(missing)}")
        borders = Borders(Cliopatria.load(self.http), civilizations)
        claims = self._judge(civilizations, works, famous, figures, borders)
        self._resolve(claims, borders)
        self._override(claims, works, by_id, [override for override in overrides if override.civilization_id])
        pictures = override_pictures({qid: work.image for qid, work in works.items()},
                                     [override for override in overrides if override.action == "picture"])
        unasked = {override.work_id for override in overrides if override.action == "unasked"}
        images = {qid: pictures[qid] if qid in pictures else work.image for qid, work in works.items()}
        shown = {qid for qid, image in images.items() if image and qid not in unasked}
        picks = {civilization.id: self._pick([claim for claim in claims[civilization.id] if claim.kept], shown)
                 for civilization in civilizations}
        chosen = sorted({work.id for ranked in picks.values() for work in ranked})
        logger.info("Picked %d works for %d civilizations", len(chosen), sum(bool(ranked) for ranked in picks.values()))
        ancestors = self.wikidata.ancestors([civilization.id for civilization in civilizations])
        kept = defaultdict(list)
        for civilization in civilizations:
            for claim in claims[civilization.id]:
                if claim.kept:
                    kept[claim.work.id].append(claim)
        if stale := [override.who for override in overrides if override.action == "unasked" and not images[override.work_id]]:
            raise ValueError(f"Unasked overrides for works with no picture: {'; '.join(stale)}")
        return [{**self._document(works[qid], kept[qid], picks, ancestors, images), "picture_asked": qid not in unasked}
                for qid in chosen]

    def _civilizations(self, documents: list[dict]) -> list[Civilization]:
        pages = self.wikipedia.resolve([document["wikipedia"] for document in documents])
        same = self.wikidata.same_as([document["id"] for document in documents])
        civilizations = []
        for document in documents:
            page = pages.get(document["wikipedia"])
            start, end = document["period"].get("start") or {}, document["period"].get("end") or {}
            civilizations.append(Civilization(
                document["id"], document["name"], document["tier"], document["wikipedia"],
                page.title if page else document["wikipedia"], start.get("earliest"), end.get("latest"),
                bool(start.get("circa")), bool(end.get("circa")),
                [(capital["name"], tuple(capital["location"]) if capital.get("location") else None)
                 for capital in document["capitals"]],
                document.get("parts", []),
                {document["id"]} | ({page.qid} if page and page.qid else set()) | same[document["id"]]))
        self.naming = {civilization.id: civilization.id for civilization in civilizations}
        self.naming |= {pages[d["wikipedia"]].qid: d["id"] for d in documents
                        if d["wikipedia"] in pages and pages[d["wikipedia"]].qid}
        return civilizations

    def _search(self, civilizations: list[Civilization], figures: Figures) -> None:
        """Each civilization's candidate works by article links, infobox search, Wikidata, its capitals and figures."""
        articles = self.wikipedia.wikitext([civilization.wikipedia for civilization in civilizations], follow=True)
        linked = {civilization.id: list(dict.fromkeys(lead_links(articles.get(civilization.wikipedia, "")) + link_targets(
            mw.parse(articles.get(civilization.wikipedia, ""))))) for civilization in civilizations}
        searched = {civilization.id: sorted({title for template in WORK_INFOBOXES
                                             for title in self.wikipedia.linking_articles(civilization.article, template)})
                    for civilization in civilizations}
        titles = set().union(*linked.values(), *searched.values())
        items = {title: page.qid for title, page in self.wikipedia.resolve(sorted(titles)).items() if page.qid}
        props = " ".join(f"wdt:{prop}" for prop in REVERSE_PROPS)
        for civilization in civilizations:
            civilization.linked = {items[title] for title in linked[civilization.id] if title in items}
            civilization.searched = {items[title] for title in searched[civilization.id] if title in items}
            values = " ".join(f"wd:{qid}" for qid in sorted(civilization.identities))
            civilization.reverse = {entity_id(row["w"]) for row in self.wikidata.query(
                f"SELECT DISTINCT ?w ?p WHERE {{ VALUES ?civ {{ {values} }} VALUES ?p {{ {props} }} "
                "?w ?p ?civ . ?article schema:about ?w ; schema:isPartOf <https://en.wikipedia.org/> }")}
            civilization.nearby = {entity_id(row["w"]) for _, location in civilization.capitals if location
                                   for query in nearby_queries(*location) for row in self.wikidata.query(query)}
        by_id = {civilization.id: civilization for civilization in civilizations}
        people = sorted(person for person, home in figures.homes.items() if home in by_id)
        roles = " ".join(f"wdt:{prop}" for prop in MAKER_PROPS)
        for start in range(0, len(people), QUERY_BATCH):
            values = " ".join(f"wd:{person}" for person in people[start:start + QUERY_BATCH])
            for row in self.wikidata.query(
                    f"SELECT DISTINCT ?w ?person WHERE {{ VALUES ?person {{ {values} }} VALUES ?p {{ {roles} }} "
                    "?w ?p ?person . ?article schema:about ?w ; schema:isPartOf <https://en.wikipedia.org/> }"):
                by_id[figures.homes[entity_id(row["person"])]].made_by_figures.add(entity_id(row["w"]))

    def _famous(self) -> tuple[dict[str, int], set[str], set[str]]:
        """The Vital Articles level of each listed article, and the items of A History of the World in 100 Objects
        and the UNESCO World Heritage List."""
        levels: dict[str, int] = {}
        for prefix in WORKS_VITAL_PREFIXES:
            level = int(prefix.split("Level ")[1][0])
            for title in vital.page_titles(self.http, prefix):
                for entry in vital.entries(self.wikipedia.page_wikitext(title), level, title.split("/", 2)[-1]):
                    levels[entry.title] = min(level, levels.get(entry.title, level))
        hundred = {page.qid for page in self.wikipedia.resolve(sorted(set(link_targets(mw.parse(
            self.wikipedia.page_wikitext(OBJECTS_ARTICLE)))))).values() if page.qid}
        unesco = {entity_id(row["w"]) for row in self.wikidata.query(
            f"SELECT DISTINCT ?w WHERE {{ ?w wdt:P1435 wd:{WORLD_HERITAGE} . "
            "?article schema:about ?w ; schema:isPartOf <https://en.wikipedia.org/> }")}
        return levels, hundred, unesco

    def _works(self, civilizations: list[Civilization], famous: set[str], levels: dict[str, int], hundred: set[str],
               unesco: set[str], forced: set[str] = frozenset()) -> dict[str, Work]:
        """The candidates Wikidata classes as physical works, and those the overrides name, with what the rules read
        of each."""
        pool = famous | forced | set().union(*(civilization.found for civilization in civilizations))
        logger.info("Classifying %d candidate items", len(pool))
        class_kinds = defaultdict(set)
        for root, name in WORK_ROOTS.items():
            for cls in self.wikidata.subclasses([root]):
                class_kinds[cls].add(name)
        self.work_classes = {cls for cls, found in class_kinds.items() if found - {"fictional"}}
        utility = self.wikidata.subclasses(UTILITY_ROOTS)
        natural = self.wikidata.subclasses(NATURAL_ROOTS)
        direct = self.wikidata.instance_classes(sorted(pool))
        kinds = {qid: set().union(*(class_kinds.get(cls, set()) for cls in classes)) for qid, classes in direct.items()}
        candidates = sorted(qid for qid, found in kinds.items() if qid in forced or (
            found & PHYSICAL_KINDS and "fictional" not in found
            and (not direct[qid] & utility or qid in famous) and not direct[qid] & natural))
        logger.info("Fetching %d candidate works", len(candidates))
        entities: dict[str, Entity] = {}
        for start in range(0, len(candidates), ENTITY_BATCH):
            entities |= {qid: compact(entity) for qid, entity in
                         self.wikidata.entities(candidates[start:start + ENTITY_BATCH]).items()}
        works = {qid for qid, entity in entities.items() if qid in forced or not entity.statements(SUBCLASS)
                 and not (kinds[qid] & SETTLEMENT_KINDS and (entity.statements(POPULATION)
                                                            or "archaeological site" not in kinds[qid]))}
        sites = {qid for qid in works if kinds[qid] & SETTLEMENT_KINDS}
        inside = self._inside(sorted(sites))
        extra = sorted(set().union(*inside.values()) - set(entities))
        extra_classes = self.wikidata.instance_classes(extra)
        for qid, classes in extra_classes.items():
            kinds[qid] = set().union(*(class_kinds.get(cls, set()) for cls in classes))
            direct[qid] = classes
        admitted = [qid for qid in extra if kinds[qid] & PHYSICAL_KINDS and "fictional" not in kinds[qid]
                    and not direct[qid] & utility and not direct[qid] & natural and not kinds[qid] & SETTLEMENT_KINDS]
        entities |= {qid: compact(entity) for qid, entity in self.wikidata.entities(admitted).items()
                     if not entity.statements(SUBCLASS)}
        works |= set(admitted) & set(entities)
        for civilization in civilizations:
            civilization.inside = set().union(*(inside.get(site, set()) for site in civilization.found & sites)) & works
        editions = self.wikidata.language_editions(sorted(works))
        periods = defaultdict(list)
        for civilization in civilizations:
            for qid in civilization.found & works:
                periods[qid].append((civilization.start, civilization.end))

        def worth_reading(qid: str) -> bool:
            years = [year.earliest for prop in START_PROPS + COMPLETION_PROPS for year in entities[qid].years(prop)]
            return qid in famous or not years or any(
                (first is None or first - READ_SLACK_YEARS <= year) and (last is None or year <= last + READ_SLACK_YEARS)
                for first, last in periods[qid] for year in years)

        reading = [qid for qid in works if entities[qid].enwiki and worth_reading(qid)]
        logger.info("Reading the articles of %d of %d works", len(reading), len(works))
        texts = self.wikipedia.wikitext([entities[qid].enwiki for qid in reading], follow=True)
        boxes = {qid: infobox(texts.get(entities[qid].enwiki or "", "")) for qid in works}
        leads = {qid: set(lead_links(texts.get(entities[qid].enwiki or "", ""))) for qid in works}
        titles = {title for box in boxes.values() for value in box.values() for title in link_targets(value)}
        self.box_items = {title: page.qid for title, page in
                          self.wikipedia.resolve(sorted(titles | set().union(*leads.values()))).items() if page.qid}
        places = self.wikidata.entities(sorted({place for qid in works for prop in PLACE_PROPS
                                                for place in entities[qid].ids(prop, preferred_only=False)}))
        result = {}
        for qid in sorted(works):
            entity = entities[qid]
            origin = next((places[place].coordinates() for prop in PLACE_PROPS
                           for place in entity.ids(prop, preferred_only=False)
                           if place in places and places[place].coordinates()), None)
            work = Work(qid, entity, kinds[qid], editions.get(qid, 0), boxes[qid],
                        {self.box_items[title] for title in leads[qid] if title in self.box_items},
                        {MAKER_PROPS[prop]: entity.ids(prop, preferred_only=False) for prop in MAKER_PROPS
                         if entity.ids(prop, preferred_only=False)},
                        {name: [self.box_items[title] for title in link_targets(value) if title in self.box_items]
                         for name, value in boxes[qid].items() if MAKER_FIELDS.match(name)},
                        (origin or entity.coordinates()) if portable(kinds[qid]) else (entity.coordinates() or origin),
                        levels.get(entity.enwiki or ""), qid in unesco, qid in hundred)
            work.begun, work.done, work.date_source, work.shown_dates = self._dating(work)
            result[qid] = work
        self._date_by_parts([work for work in result.values() if work.begun is None and work.date_source != "disputed"])
        self._origins([work for work in result.values() if work.location is None])
        self._labels(result)
        return result

    def _inside(self, sites: list[str]) -> dict[str, set[str]]:
        """The items Wikidata makes part of, or locates in, each city site: the Ziggurat of Ur in Ur."""
        found = defaultdict(set)
        for start in range(0, len(sites), QUERY_BATCH):
            values = " ".join(f"wd:{qid}" for qid in sites[start:start + QUERY_BATCH])
            for row in self.wikidata.query(
                    f"SELECT DISTINCT ?w ?c WHERE {{ VALUES ?c {{ {values} }} ?w wdt:P361|wdt:P276|wdt:P131|wdt:P189 ?c . "
                    "?article schema:about ?w ; schema:isPartOf <https://en.wikipedia.org/> }"):
                found[entity_id(row["c"])].add(entity_id(row["w"]))
        return found

    def _date_by_parts(self, undated: list[Work]) -> None:
        """Dates a site that has no date of its own by two or more parts made within 150 years of each other,
        the Giza pyramid complex by its pyramids; one whose parts span centuries, as Delphi's do, stays undated."""
        parts = self.wikidata.entities(sorted({part for work in undated
                                               for part in work.entity.ids(HAS_PART, preferred_only=False)}))
        for work in undated:
            starts = [year.earliest for part in work.entity.ids(HAS_PART, preferred_only=False) if part in parts
                      for prop in START_PROPS for year in parts[part].years(prop)]
            if len(starts) > 1 and max(starts) - min(starts) <= BUILDING_RANGE_YEARS:
                work.begun, work.date_source = min(starts), "parts"
                work.done = max(starts) if max(starts) != min(starts) else None

    def _origins(self, placeless: list[Work]) -> None:
        """The capitals of the countries Wikidata gives as the origin of a work that has no place of its own, a
        painting known only as French."""
        countries = self.wikidata.entities(sorted({value for work in placeless
                                                   for value in work.entity.ids(ORIGIN, preferred_only=False)
                                                   if value not in self.naming}))
        capitals = self.wikidata.entities(sorted({capital for country in countries.values()
                                                  for capital in country.ids(CAPITAL_PROP)}))
        for work in placeless:
            for value in work.entity.ids(ORIGIN, preferred_only=False):
                if value in countries:
                    work.origins += [(countries[value].label or value, capitals[capital].coordinates())
                                     for capital in countries[value].ids(CAPITAL_PROP)
                                     if capital in capitals and capitals[capital].coordinates()][:1]

    def _labels(self, works: dict[str, Work]) -> None:
        """The names of makers, the parents through part of and subclass of of each culture and style, and what each
        work is by its first Wikidata class ("ancient city", "mosque", "painting")."""
        people = self.wikidata.entities(sorted({person for work in works.values() for ids in work.makers.values()
                                                for person in ids}))
        self.people = {qid: entity.label or qid for qid, entity in people.items()}
        self.box_people = {qid: title for title, qid in self.box_items.items()}
        cultures = sorted({value for work in works.values() for value in work.entity.ids(CULTURE, preferred_only=False)})
        for start in range(0, len(cultures), QUERY_BATCH):
            values = " ".join(f"wd:{value}" for value in cultures[start:start + QUERY_BATCH])
            for row in self.wikidata.query(f"SELECT ?a ?b WHERE {{ VALUES ?a {{ {values} }} ?a (wdt:P361|wdt:P279)+ ?b }}"):
                self.culture_parents[entity_id(row["a"])].add(entity_id(row["b"]))
        styles = self.wikidata.entities(sorted({value for work in works.values()
                                                for value in work.entity.ids(STYLE, CULTURE, preferred_only=False)}))
        self.styles = {qid: entity.label for qid, entity in styles.items()}
        named = {work.id: next((cls for cls in work.entity.ids(INSTANCE, preferred_only=False) if cls in self.work_classes),
                               None) for work in works.values()}
        classes = self.wikidata.entities(sorted({cls for cls in named.values() if cls}))
        for work in works.values():
            work.kind = (classes[named[work.id]].label or "") if named[work.id] in classes else ""

    @staticmethod
    def _dating(work: Work) -> tuple[int | None, int | None, str, str]:
        """When the work was begun and completed, which source dated it, and the infobox's date fields; a span of 150
        years or less of a building's dates counts as its construction, and a wider one ("7th–8th century") gives way to
        Wikidata's most precise date."""
        entity, box = work.entity, work.box
        dated = [year for prop in START_PROPS for year in entity.years(prop)]
        starts = [year.earliest for year in dated]
        completions = [year.latest for prop in COMPLETION_PROPS for year in entity.years(prop)]
        texts = [(name, plain_text(value).strip()) for name, value in box.items() if plain_text(value).strip()]

        def dating_field(name: str) -> bool:
            return bool(START_FIELDS.match(name) or (portable(work.kinds) and OBJECT_START_FIELDS.match(name)))

        box_starts, box_completions = [], []
        for name, text in texts:
            if not (years := text_years(text)):
                continue
            if dating_field(name):
                box_starts.append(years)
                if years[1] - years[0] <= BUILDING_RANGE_YEARS and years[1] != years[0]:
                    box_completions.append(years[1])
            elif COMPLETION_FIELDS.match(name):
                box_completions.append(years[1])
        shown = " · ".join(f"{name}: {text[:SHOWN_DATE_CHARS]}" for name, text in texts
                           if dating_field(name) or COMPLETION_FIELDS.match(name))
        if dated and box_starts and not any(year.earliest - DATES_AGREE_YEARS <= last and first <= year.latest + DATES_AGREE_YEARS
                                            for year in dated for first, last in box_starts):
            return None, None, "disputed", shown
        precise_box = [(first, last) for first, last in box_starts if last - first <= BUILDING_RANGE_YEARS]
        narrowest = min((year.latest - year.earliest for year in dated), default=None)
        precise = [year.earliest for year in dated if year.latest - year.earliest == narrowest]
        start = (min(first for first, _ in precise_box) if precise_box else min(precise) if precise
                 else min(first for first, _ in box_starts) if box_starts else None)
        if start is None and (completions or box_completions):
            start = min(completions + box_completions)
        done = [year for year in completions + box_completions
                if start is not None and start <= year <= start + BUILDING_RANGE_YEARS]
        source = "both" if starts and box_starts else "wikidata" if starts else "infobox" if box_starts else ""
        return start, max(done) if done else None, source, shown

    @staticmethod
    def _timing(work: Work, civilization: Civilization) -> str:
        if work.begun is None or civilization.start is None:
            return "undated"
        start = civilization.start - (CIRCA_SLACK_YEARS if work.circa or civilization.start_circa else 0)
        stop = (civilization.end if civilization.end is not None else OPEN_END) + (
            CIRCA_SLACK_YEARS if work.circa or civilization.end_circa else 0)
        if start <= work.begun <= stop:
            return "during"
        if work.begun > stop:
            return "after"
        return "completed during" if work.done is not None and start <= work.done <= stop else "began before"

    def _placed(self, civilization: Civilization, work: Work, borders: Borders) -> tuple[list[str], float | None]:
        """Evidence that the work stands where the civilization was when it was begun, or how far outside its borders."""
        if work.begun is None:
            return [], None
        year = civilization.clamp(work.begun)
        if not work.location:
            return [f"place:origin {name}, its capital within borders in {year}" for name, capital in work.origins
                    if (away := borders.outside_km(civilization, capital, year)) is not None
                    and away <= BORDER_BUFFER_KM][:1], None
        found = []
        away = borders.outside_km(civilization, work.location, year)
        if away is not None:
            if away > BORDER_BUFFER_KM:
                return [], away
            found.append(f"place:within borders in {year}")
        near = [name for name, location in civilization.capitals
                if location and distance_km(work.location, location) <= CAPITAL_RADIUS_KM
                and borders.ever_near(civilization, location)]
        if near and away is None and borders.drawn_elsewhere(civilization, work.location, year):
            near = []
        if near:
            found.append(f"place:near capital {near[0]}")
        return found, None

    def _makers(self, work: Work, figures: Figures, borders: Borders) -> set[str]:
        """The deck civilizations Wikidata names as the work's maker, or whose figures made it, that existed while it
        was made and hold it then."""
        named = {self.naming[value] for prop, name in CLAIM_PROPS.items() if name in STRONG_CLAIMS
                 for value in work.entity.ids(prop, preferred_only=False) if value in self.naming}
        named |= {home for ids in [*work.makers.values(), *work.box_makers.values()] for person in ids
                  if (home := figures.home(person, work.begun, work.done))}

        def holds(civilization: Civilization) -> bool:
            if not work.location or work.begun is None:
                return True
            away = borders.outside_km(civilization, work.location, work.begun)
            return away is None or away <= BORDER_BUFFER_KM

        return {qid for qid in named if borders.by_id[qid].existed(work.begun, work.done) and holds(borders.by_id[qid])}

    def _judge(self, civilizations: list[Civilization], works: dict[str, Work], famous: set[str], figures: Figures,
               borders: Borders) -> dict[str, list[Claim]]:
        claims = {}
        for number, civilization in enumerate(civilizations, 1):
            if number % 25 == 0:
                logger.info("Judged %d of %d civilizations", number, len(civilizations))
            found = civilization.found
            claims[civilization.id] = [claim for qid in sorted((found | famous) & set(works) - civilization.identities)
                                       if (claim := self._claim(civilization, works[qid], qid in found, figures, borders))]
        return claims

    def _claim(self, civilization: Civilization, work: Work, found: bool, figures: Figures,
               borders: Borders) -> Claim | None:
        own, entity = civilization.identities, work.entity
        when = self._timing(work, civilization)
        names = {TITLE_QUALIFIER.sub("", work.title or "").casefold(), (work.title or "").split(",")[0].casefold(),
                 (entity.label or "").casefold()}
        capital = work.settlement and when in ("undated", "began before") and next(
            (name for name, location in civilization.capitals if name.casefold() in names
             and (not location or not work.location or distance_km(work.location, location) <= CAPITAL_RADIUS_KM)), None)
        if not found and when in ("after", "began before") and not capital:
            return None
        strong, weak = [], []
        for prop, name in CLAIM_PROPS.items():
            if own & set(entity.ids(prop, preferred_only=False)):
                (strong if name in STRONG_CLAIMS else weak).append(f"wikidata:{name}")
        listed = {person for ids in work.makers.values() for person in ids}
        for role, ids in work.makers.items():
            strong += [f"figure:{role}:{self.people.get(person, person)}" for person in ids
                       if figures.home(person, work.begun, work.done) == civilization.id]
        for name, ids in work.box_makers.items():
            strong += [f"figure:infobox {name}:{self.box_people.get(person, person)}" for person in ids
                       if figures.home(person, work.begun, work.done) == civilization.id and person not in listed]
        for name, value in work.box.items():
            if own & {self.box_items[title] for title in link_targets(value) if title in self.box_items}:
                if MAKER_FIELDS.match(name) or (name in CULTURE_FIELDS and portable(work.kinds)):
                    strong.append(f"infobox:{name}")
                else:
                    weak.append(f"infobox:{name}")
        if work.id in civilization.linked and own & work.lead:
            weak.append("mutual")
        for value in entity.ids(CULTURE, preferred_only=False):
            if own & self.culture_parents.get(value, set()):
                strong.append(f"wikidata:culture part of {self.styles.get(value) or value}")
        styles = [self.styles[value] for value in entity.ids(STYLE, preferred_only=False) + entity.ids(CULTURE, preferred_only=False)
                  if self.styles.get(value)]
        word = next((word.casefold().rstrip("s") for word in civilization.name.split()
                     if word.casefold() not in GENERIC_WORDS and word.casefold() != "of"), None)
        if word and any(word in style.casefold() for style in styles):
            weak.append("style-name:" + "; ".join(styles))
        placed, outside = self._placed(civilization, work, borders)
        if outside is not None and outside > FIGURE_OUTSIDE_KM and strong:
            weak += [f"demoted({evidence})" for evidence in strong if evidence.startswith("figure:")]
            strong = [evidence for evidence in strong if not evidence.startswith("figure:")]
        during = when in ("during", "completed during")
        if capital:
            placed = [*placed, f"place:capital {capital}"]
        if not found and not (strong or weak or placed):
            return None
        rivals = set() if strong else self._makers(work, figures, borders) - {civilization.id}
        if when == "after":
            verdict = "dropped: made after"
        elif capital:
            verdict = "kept: capital"
        elif when == "began before":
            verdict = "dropped: began before" + (" (later maker)" if strong else " (placed)" if placed else "")
        elif rivals and (placed or weak) and during:
            verdict = "dropped: made by " + ", ".join(sorted(borders.by_id[qid].name for qid in rivals))
        elif strong and not during and all(evidence.startswith("wikidata:culture") for evidence in strong) and not any(
                evidence.startswith(("infobox:", "mutual")) for evidence in weak):
            verdict = f"dropped: culture only ({when})"
        elif strong:
            verdict = "kept: maker" if during else f"kept: maker ({when})"
        elif placed and during:
            verdict = "kept: place and date"
        elif weak and during and (len({evidence.split(":")[0] for evidence in weak}) >= 2 or "mutual" in weak):
            verdict = "kept: weak and date"
        elif not (strong or weak or placed):
            verdict = "dropped: no evidence"
        else:
            verdict = "dropped: weak only"
        return Claim(civilization, work, strong, placed, weak, verdict)

    @staticmethod
    def _override(claims: dict[str, list[Claim]], works: dict[str, Work], civilizations: dict[str, Civilization],
                  overrides: list[WorkOverride]) -> None:
        """Sets or removes the claims the reviewed overrides correct; one that no longer changes anything fails."""
        stale = []
        for override in overrides:
            own = claims[override.civilization_id]
            current = next((claim for claim in own if claim.work.id == override.work_id), None)
            if override.action == "remove":
                if not current or not current.kept:
                    stale.append(override.who)
                    continue
                current.verdict = "dropped: override"
                continue
            if current and current.kept and current.kind == override.claim:
                stale.append(override.who)
                continue
            evidence = [f"override:{override.source}"]
            claim = Claim(civilizations[override.civilization_id], works[override.work_id],
                          evidence if override.claim == MADE_BY else [], evidence if override.claim != MADE_BY else [],
                          [], OVERRIDDEN)
            own[:] = sorted([c for c in own if c is not current] + [claim], key=lambda c: c.work.id)
        if stale:
            raise ValueError(f"Work overrides that no longer change anything: {'; '.join(stale)}")

    @staticmethod
    def _resolve(claims: dict[str, list[Claim]], borders: Borders) -> None:
        """Drops the claims of a work that give way to another civilization's: one resting on a capital alone to one
        whose drawn borders hold it, and one made in the realm of a state that holds most of a smaller claimant."""
        by_work = defaultdict(list)
        for civilization_claims in claims.values():
            for claim in civilization_claims:
                if claim.kept:
                    by_work[claim.work.id].append(claim)
        for owners in by_work.values():
            year = next((claim.work.begun for claim in owners if claim.work.begun is not None), None)
            if len(owners) < 2 or year is None:
                continue
            shapes = {claim.civilization.id: borders.shape(claim.civilization, year) for claim in owners}
            bordered = [claim for claim in owners if claim.within_borders]
            losers = set()
            for claim in owners:
                if claim.kind != MADE_BY and bordered and not claim.within_borders:
                    claim.verdict = f"dropped: capital only, within {bordered[0].civilization.name}"
                    losers.add(claim.civilization.id)
            for wide in owners:
                outer = shapes[wide.civilization.id]
                if wide.civilization.id in losers or wide.kind == MADE_BY or outer is None:
                    continue
                for narrow in owners:
                    inner = shapes[narrow.civilization.id]
                    if narrow is wide or narrow.civilization.id in losers or inner is None:
                        continue
                    if inner.area < outer.area and inner.intersection(outer).area >= NESTED_SHARE * inner.area:
                        wide.verdict = f"dropped: within {narrow.civilization.name}"
                        losers.add(wide.civilization.id)
                        break

    @staticmethod
    def _pick(kept: list[Claim], shown: set[str] = frozenset()) -> list[Work]:
        """The civilization's picks from its kept works, ranked by language editions after folding each place into its
        site or the site into its most famous part; a city only when its picture is asked, since a city is a place
        works stand in rather than a work, and only a recognisable one earns a card."""
        works = {claim.work.id: claim.work for claim in kept if not claim.work.settlement or claim.work.id in shown}
        places = {qid for qid, work in works.items() if work.place and work.notable}
        parents = {qid: set(works[qid].entity.ids(PART_OF, preferred_only=False)) & places for qid in places}
        for qid in places:
            for part in set(works[qid].entity.ids(HAS_PART, preferred_only=False)) & places:
                parents.setdefault(part, set()).add(qid)

        def ancestors(qid: str) -> set[str]:
            found, frontier = set(), set(parents.get(qid, ()))
            while frontier:
                parent = frontier.pop()
                if parent not in found and parent != qid:
                    found.add(parent)
                    frontier |= parents.get(parent, set())
            return found

        pairs = [(part, site) for part in sorted(places) for site in sorted(ancestors(part))]
        gone = set()
        for part, site in sorted(pairs, key=lambda pair: -max(works[pair[0]].editions, works[pair[1]].editions)):
            if part not in gone and site not in gone:
                gone.add(site if works[part].editions > works[site].editions else part)
        ranked = sorted((work for qid, work in works.items() if qid not in gone), key=lambda work: -work.editions)
        quota = QUOTAS[kept[0].civilization.tier] if kept else 0
        return [work for work in ranked if work.notable][:quota] or ranked[:1]

    def _document(self, work: Work, kept: list[Claim], picks: dict[str, list[Work]], ancestors: dict[str, set[str]],
                  pictures: dict[str, str]) -> dict:
        def nested(claim: Claim) -> bool:
            civilization = claim.civilization
            return any(other.civilization.id in {a for i in civilization.identities for a in ancestors.get(i, set())}
                       or other.civilization.contains(civilization) for other in kept if other is not claim)

        return {"id": work.id, "slug": slugify(work.title or work.id), "name": TITLE_QUALIFIER.sub("", work.title) if work.title else work.entity.label,
                "wikipedia": work.title, "kinds": sorted(work.kinds & WORK_KINDS), "years": [work.begun, work.done],
                "date_source": work.date_source, "editions": work.editions, "vital_level": work.vital_level,
                "unesco": work.unesco, "hundred_objects": work.hundred_objects, "notable": work.notable,
                "kind": work.kind, "image": pictures[work.id] or None,
                "makers": {role: [{"id": person, "name": self.people.get(person, person)} for person in ids]
                           for role, ids in work.makers.items()},
                "infobox_makers": {name: plain_text(value).strip() for name, value in work.box.items()
                                   if MAKER_FIELDS.match(name) and plain_text(value).strip()},
                "disputed": sum(not nested(claim) for claim in kept) > 1,
                "claims": [{"id": claim.civilization.id, "name": claim.civilization.name, "claim": claim.kind,
                            "evidence": claim.strong + claim.place + claim.weak, "nested": nested(claim),
                            "rank": next((number for number, picked in enumerate(picks[claim.civilization.id], 1)
                                          if picked.id == work.id), None)} for claim in kept]}
