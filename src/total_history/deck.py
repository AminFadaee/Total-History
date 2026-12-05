import hashlib
import html
import logging
import pathlib
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import date
from urllib.parse import quote, urlparse

import genanki

from total_history.dates import Span, centuries, period_label
from total_history.legacy import repeats
from total_history.photos import PictureKind
from total_history.tone import enhanced

DECK_NAME = "Total History"
CIVILIZATION_MODEL_ID = 1_812_604_221
FIGURE_MODEL_ID = 1_812_604_222
CONFLICT_MODEL_ID = 1_812_604_223
WORK_MODEL_ID = 1_812_604_224
MAKER_ROLES = {"commissioned by": "Commissioned by", "architect": "Architect", "creator": "Made by",
               "designed by": "Designed by", "main building contractor": "Built by"}
CLAIM_PHRASES = {"made by": "Made by {}", "made in the realm": "Made in the realm of {}", "weak": "Linked to {}"}
COMMONS_PAGE = "https://commons.wikimedia.org/wiki/File:{}"
WHEN_SPREAD_YEARS = 300
MAKERS_SHOWN = 3
MAX_SIDE_NAMES = 4
WHEN_VITAL_LEVEL = 4
ROLE_PHRASES = {"founding": "Brought about {}", "ending": "Ended {}", "central": "Defining conflict of {}",
                "second": "A major war of {}", "big": "Fought by {}"}
TAG_PREFIX = "TH"
MEDIA_PREFIX = "pih"
TAG_UNSAFE = re.compile(r"[^\w-]+")
MAX_MODERN_COUNTRIES = 10
MAX_COUNTRY_TAGS = 3
ASKED_KINDS = (PictureKind.PHOTOGRAPH, PictureKind.FROM_LIFE)
NAME_WORD = re.compile(r"[^\W\d_]+")
SETTLEMENT_WORDS = {"city"}
TIERS = ("Essential", "Core", "Extended")
CORE_VITAL_LEVEL = 4
ESSENTIAL_LANGUAGES = 150
SOURCE_NAMES = {"wikipedia.org": "Wikipedia", "wikidata.org": "Wikidata",
                "worldhistory.org": "World History Encyclopedia", "britannica.com": "Britannica",
                "iranicaonline.org": "Encyclopaedia Iranica", "treccani.it": "Treccani", "larousse.fr": "Larousse",
                "encyclopediaofukraine.com": "Encyclopedia of Ukraine"}

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Template:
    name: str
    requires: tuple[str, ...]
    front: str
    back: str

    def as_genanki(self, script: str = "") -> dict:
        return {"name": self.name, "qfmt": self.front + script, "afmt": self.back + script}


class AskedNote(genanki.Note):
    """A note with only the cards whose fields it has, rather than the ones genanki would infer."""
    def __init__(self, asked: list[genanki.Card], **kwargs):
        super().__init__(**kwargs)
        self.asked = asked

    @property
    def cards(self) -> list[genanki.Card]:
        return self.asked


def civilization_guid(qid: str) -> str:
    return genanki.guid_for("civilization", qid)


def figure_guid(qid: str) -> str:
    return genanki.guid_for(qid)


def conflict_guid(qid: str) -> str:
    return genanki.guid_for("conflict", qid)


def work_guid(qid: str) -> str:
    return genanki.guid_for("work", qid)


def stable_id(name: str) -> int:
    return int(hashlib.sha256(name.encode()).hexdigest()[:12], 16) % (1 << 40) + (1 << 30)


UNKNOWN_ENTITY = '<div class="entity unknown">?</div>'
UNKNOWN_VALUE = '<div class="value unknown">?</div>'


def asked_picture(document: dict) -> tuple[str, str] | None:
    """The picture the Portrait card asks about and its credit: the person's photograph, or else their Who card picture
    when it is a photograph or a portrait made in their lifetime. Later depictions are never asked."""
    if document["photo"]:
        return document["photo"], document["photo_credit"]
    if document["image"] and document.get("image_kind") in ASKED_KINDS:
        credit = document["image_credit"] if document["image_kind"] == PictureKind.PHOTOGRAPH \
            else f'{document["image_kind"]} · {document["image_credit"]}'
        return document["image"], credit
    return None


def period_text(period: dict) -> str:
    """The confirmed period, the approximate years Wikidata gives, marked as such, or the start of a state that
    still exists ("since 1867")."""
    if period["confirmed"]:
        return period_label(Span(**period["start"]), Span(**period["end"]))
    if period.get("core"):
        first, last = period["core"]
        return period_label(Span(first, first, True), Span(last, last, True))
    if period.get("since"):
        return f"since {Span(**period['since']).label()}"
    return ""


def source_name(url: str) -> str:
    if not url.startswith("https://"):
        return url.split(",")[0]
    host = urlparse(url).hostname or ""
    return next((name for domain, name in SOURCE_NAMES.items() if host == domain or host.endswith(f".{domain}")),
                host.removeprefix("www."))


def dispute_text(document: dict, disputed: str) -> str:
    """'Sources differ on the end: AD 550 (Wikipedia) · AD 600 (World History Encyclopedia)', or for a side the
    civilizations each source names."""
    dispute = next((item for item in document.get("disputes", []) if item["field"] == disputed), None)
    if dispute is None:
        return ""
    values = [Span(item["value"], item["value"], item["circa"]).label() if disputed in ("start", "end")
              else item["value"] for item in dispute["values"]]
    cited = [f"{value} ({source_name(item['source'])})" if item["source"] else value
             for value, item in zip(values, dispute["values"])]
    subject = f" on the {disputed}" if disputed in ("start", "end") else ""
    return f"Sources differ{subject}: {' · '.join(cited)}"


def disputed_names(document: dict, side: str) -> list[str]:
    dispute = next((item for item in document.get("disputes", []) if item["field"] == side), None)
    return [item["value"] for item in dispute["values"]] if dispute else []


def conditional(field: str, content: str) -> str:
    return f"{{{{#{field}}}}}{content}{{{{/{field}}}}}"


def inverted(field: str, content: str) -> str:
    return f"{{{{^{field}}}}}{content}{{{{/{field}}}}}"


def guarded(fields: tuple[str, ...], content: str) -> str:
    for field in reversed(fields):
        content = conditional(field, content)
    return content


def entity(content: str, answered: bool = False) -> str:
    return f'<div class="entity answer">{content}</div>' if answered else f'<div class="entity">{content}</div>'


def value(content: str, answered: bool = False) -> str:
    return f'<div class="value answer">{content}</div>' if answered else f'<div class="value">{content}</div>'


def face(entity_html: str, label: str, value_html: str) -> str:
    return f'{entity_html}<hr class="divider"><div class="label">{label}</div>{value_html}'


def info(*lines: tuple[str, str]) -> str:
    rows = "".join(conditional(field, f'<div class="line"><span class="key">{key}</span> {{{{{field}}}}}</div>')
                   for key, field in lines)
    return f'<div class="info">{rows}</div>'


CIVILIZATION_TITLE = '{{Name}}<div class="subtitle">{{Period}}</div>'
CIVILIZATION_INFO = info(("What", "Summary"), ("Legacy", "Legacy"), ("Capital", "Capital"), ("Key figures", "Rulers"),
                         ("Before", "BeforeList"), ("After", "AfterList"), ("Today", "ModernCountries"))
CIVILIZATION_LEGACY = info(("Legacy", "Legacy"))
SUCCESSION_SLOTS = 3
MAP_IMAGE = '<div class="image map">{{Map}}</div>'
MAP_THUMBNAIL = '<div class="thumbnail map">{{Map}}</div>'
NOTE = '<div class="note">{{{{{}}}}}</div>'
LINKS = '<div class="links" data-qid="{{Id}}" data-query="{{Name}}"></div>'


def slot(side: str, number: int) -> str:
    """The field for a side's numbered succession card: Before, Before2, Before3."""
    return side if number == 1 else f"{side}{number}"


def neighbour_template(side: str, number: int = 1) -> Template:
    """Who ruled a region right before or after the civilization, e.g. 'Before it in Iraq'. The first card is its
    home region's; the others are other regions it took over or handed on."""
    field = slot(side, number)
    label = f"{side} it in {{{{{field}Region}}}}"
    note = conditional(f"{field}Note", NOTE.format(f"{field}Note")) if number == 1 else ""
    return Template(field, (field,),
                    face(entity(CIVILIZATION_TITLE), label, UNKNOWN_VALUE),
                    face(entity(CIVILIZATION_TITLE), label, value(f"{{{{{field}}}}}", answered=True)) + note
                    + CIVILIZATION_LEGACY + MAP_THUMBNAIL)


CIVILIZATION_TEMPLATES = (
    Template("Map", ("AskMap",),
             face(UNKNOWN_ENTITY, "Map", MAP_IMAGE),
             face(entity(CIVILIZATION_TITLE, answered=True), "Map", MAP_IMAGE) + CIVILIZATION_INFO),
    neighbour_template("Before"),
    neighbour_template("After"),
    Template("Period", ("AskPeriod",),
             face(entity("{{Name}}"), "When", UNKNOWN_VALUE),
             face(entity("{{Name}}"), "When", value("{{Period}}", answered=True))
             + conditional("PeriodNote", NOTE.format("PeriodNote")) + CIVILIZATION_INFO + MAP_THUMBNAIL),
    *(neighbour_template(side, number) for side in ("Before", "After") for number in range(2, SUCCESSION_SLOTS + 1)),
    Template("Capital", ("AskCapital",),
             face(entity(CIVILIZATION_TITLE), "Capital", UNKNOWN_VALUE)
             + conditional("CapitalMap", '<div class="image map">{{CapitalMap}}</div>'),
             face(entity(CIVILIZATION_TITLE), "Capital", value("{{Capital}}", answered=True))
             + conditional("CapitalMapAnswer", '<div class="image map">{{CapitalMapAnswer}}</div>')
             + CIVILIZATION_LEGACY + inverted("CapitalMapAnswer", MAP_THUMBNAIL)),
    Template("Where", ("AskMap",),
             face(entity(CIVILIZATION_TITLE), "Where", UNKNOWN_VALUE),
             face(entity(CIVILIZATION_TITLE), "Where", MAP_IMAGE) + CIVILIZATION_INFO),
    Template("Rise", ("Rise",),
             face(entity(CIVILIZATION_TITLE), "How it began", UNKNOWN_VALUE),
             face(entity(CIVILIZATION_TITLE), "How it began", value("{{Rise}}", answered=True))
             + CIVILIZATION_INFO + MAP_THUMBNAIL),
    Template("Fall", ("Fall",),
             face(entity(CIVILIZATION_TITLE), "How it ended", UNKNOWN_VALUE),
             face(entity(CIVILIZATION_TITLE), "How it ended", value("{{Fall}}", answered=True))
             + CIVILIZATION_INFO + MAP_THUMBNAIL),
)

CIVILIZATION_FIELDS = ("Id", "Name", "Map", "AskMap", "Period", "AskPeriod", "Capital", "Before", "BeforeRegion",
                       "After", "AfterRegion", "Rulers", "ModernCountries", "Summary", "BeforeList", "AfterList",
                       *(f"{slot(side, number)}{part}" for side in ("Before", "After")
                         for number in range(2, SUCCESSION_SLOTS + 1) for part in ("", "Region")),
                       "PeriodNote", "BeforeNote", "AfterNote", "AskCapital", "CapitalMap", "CapitalMapAnswer", "Legacy",
                       "Rise", "Fall")

FIGURE_TITLE = '{{Name}}<div class="subtitle">{{Life}}</div>'
PORTRAIT = conditional("Image", '<div class="portrait">{{Image}}<div class="credit">{{ImageKind}} · {{ImageCredit}}</div></div>')
PHOTO = '<div class="value image photo">{{Photo}}</div>'
PHOTO_CREDITED = '<div class="value image photo">{{Photo}}<div class="credit">{{PhotoCredit}}</div></div>'
FIGURE_ABOUT = conditional("KnownFor", '<div class="about">{{KnownFor}}</div>') \
               + conditional("Legacy", '<div class="about">{{Legacy}}</div>')
FIGURE_INFO = FIGURE_ABOUT + info(("Civilization", "Civilization"), ("Setting", "Setting"), ("Related", "Related"))
CIVILIZATION_MAP = conditional("CivilizationMap", '<div class="thumbnail map">{{CivilizationMap}}</div>')

FIGURE_TEMPLATES = (
    Template("Who", ("Role",),
             face(entity("{{Name}}"), "Who", UNKNOWN_VALUE),
             face(entity(FIGURE_TITLE), "Who", value("{{Role}}", answered=True)) + FIGURE_INFO + PORTRAIT + CIVILIZATION_MAP),
    Template("Photo", ("Photo",),
             face(UNKNOWN_ENTITY, "Portrait", PHOTO),
             face(entity(FIGURE_TITLE, answered=True), "Portrait", PHOTO_CREDITED) + FIGURE_INFO),
    Template("Who reverse", ("AskReverse",),
             face(UNKNOWN_ENTITY, "Who", value("{{Role}}")) + FIGURE_ABOUT,
             face(entity(FIGURE_TITLE, answered=True), "Who", value("{{Role}}")) + FIGURE_INFO + PORTRAIT + CIVILIZATION_MAP),
)

FIGURE_FIELDS = ("Id", "Name", "Role", "Life", "Civilization", "CivilizationMap", "KnownFor", "Legacy", "AskReverse", "Image",
                 "ImageCredit", "ImageKind", "Photo", "PhotoCredit", "Related", "Setting")

CONFLICT_TITLE = '{{Name}}<div class="subtitle">{{Years}}</div>'
CONFLICT_INFO = info(("What", "Summary"), ("Result", "Result"), ("Fought", "Sides"), ("For the deck", "Roles"),
                     ("Dates", "YearsNote"))
CONFLICT_MAP = conditional("Map", MAP_IMAGE)

CONFLICT_TEMPLATES = (
    Template("Who fought", ("AskSides",),
             face(entity("{{Name}}"), "Who fought", UNKNOWN_VALUE),
             face(entity(CONFLICT_TITLE), "Who fought", value("{{Sides}}", answered=True)) + CONFLICT_INFO + CONFLICT_MAP),
    Template("Which conflict", ("AskMap",),
             face(UNKNOWN_ENTITY, "Which conflict", MAP_IMAGE),
             face(entity(CONFLICT_TITLE, answered=True), "Which conflict", MAP_IMAGE) + CONFLICT_INFO),
    Template("When", ("AskYears",),
             face(entity("{{Name}}"), "When", UNKNOWN_VALUE),
             face(entity("{{Name}}"), "When", value("{{Years}}", answered=True)) + CONFLICT_INFO + CONFLICT_MAP),
)

CONFLICT_FIELDS = ("Id", "Name", "Years", "AskYears", "Sides", "AskSides", "Map", "AskMap", "Summary", "Result", "Roles",
                   "YearsNote")

WORK_KIND = conditional("Kind", '<div class="subtitle">{{Kind}}</div>')
WORK_NAMED = "{{Name}}" + WORK_KIND
WORK_TITLE = WORK_NAMED + conditional("Years", '<div class="subtitle">{{Years}}</div>')
WORK_PICTURE = '<div class="value image photo">{{Picture}}</div>'
WORK_PICTURE_LINKED = '<div class="value image photo">{{Picture}}' + conditional(
    "PictureLink", '<div class="credit"><a href="{{PictureLink}}">Wikimedia Commons</a></div>') + '</div>'
WORK_INFO = info(("How", "How"), ("Makers", "Makers"))
WORK_THUMBNAIL = conditional("Picture", WORK_PICTURE_LINKED)

WORK_TEMPLATES = (
    Template("Picture", ("Picture", "AskPicture"),
             face(UNKNOWN_ENTITY, "What is this", WORK_PICTURE),
             face(entity(WORK_TITLE, answered=True), "What is this", WORK_PICTURE_LINKED)
             + info(("Civilization", "Civilization"), ("How", "How"), ("Makers", "Makers"))),
    Template("Which civilization", ("Civilization",),
             face(entity(WORK_NAMED), "Which civilization", UNKNOWN_VALUE),
             face(entity(WORK_TITLE), "Which civilization", value("{{Civilization}}", answered=True)) + WORK_INFO
             + WORK_THUMBNAIL),
    Template("When", ("AskYears",),
             face(entity(WORK_NAMED), "When", UNKNOWN_VALUE) + '<div class="about">{{Civilization}}</div>',
             face(entity(WORK_NAMED), "When", value("{{Years}}", answered=True)) + WORK_INFO + WORK_THUMBNAIL),
    Template("Maker", ("Maker",),
             face(entity(WORK_NAMED), "{{MakerRole}}", UNKNOWN_VALUE),
             face(entity(WORK_TITLE), "{{MakerRole}}", value("{{Maker}}", answered=True)) + WORK_INFO + WORK_THUMBNAIL),
)

WORK_FIELDS = ("Id", "Name", "Years", "AskYears", "Civilization", "How", "Makers", "Picture", "PictureLink", "MakerRole",
               "Maker", "AskPicture", "Kind")

CSS = """
.card {
  --text: #1d1d1f; --muted: #8a8a8e; --faint: #c2c2c8; --accent: #0a66c2;
  --line: #d8d8dd; --info: #505055; --background: #fdfdfd;
  font-family: -apple-system, "Segoe UI", Roboto, sans-serif; text-align: center;
  color: var(--text); background: var(--background); padding: 12px 8px;
}
.nightMode.card, .night_mode .card, .card.night_mode {
  --text: #e8e8ea; --muted: #9a9aa0; --faint: #5c5c62; --accent: #6cb2ff;
  --line: #3a3a3f; --info: #bdbdc2; --background: #1e1e20;
}
.entity { font-size: 30px; font-weight: 600; }
.subtitle { font-size: 18px; font-weight: 400; color: var(--muted); margin-top: 2px; }
.divider { border: none; border-top: 1px solid var(--line); width: min(60%, 360px); margin: 14px auto; }
.label { font-size: 14px; letter-spacing: 0.08em; text-transform: uppercase; color: var(--muted); margin-bottom: 6px; }
.value { font-size: 24px; line-height: 1.35; max-width: 32em; margin: 0 auto; }
.about { font-size: 18px; line-height: 1.4; max-width: 32em; margin: 10px auto 0; }
.unknown { color: var(--faint); font-weight: 600; }
.answer { color: var(--accent); font-weight: 700; }
.image img { width: 100%; max-width: 900px; height: auto; max-height: 60vh; object-fit: contain; }
.thumbnail { margin-top: 14px; }
.thumbnail img { width: 100%; max-width: 360px; height: auto; }
.info { font-size: 16px; line-height: 1.5; color: var(--info); margin: 14px auto 0; max-width: 40em; text-align: left; }
.info .line { margin-top: 4px; }
.info .key { color: var(--muted); font-size: 13px; letter-spacing: 0.06em; text-transform: uppercase; margin-right: 0.4em; }
.portrait { margin-top: 18px; }
.portrait img { max-height: 260px; max-width: 100%; border-radius: 6px; }
.photo img { max-height: 55vh; max-width: 100%; border-radius: 6px; }
.credit { font-size: 12px; color: var(--muted); margin-top: 4px; }
.credit a { color: inherit; text-decoration: none; }
.note { font-size: 14px; color: var(--muted); margin: 8px auto 0; max-width: 32em; }
.links { display: flex; justify-content: center; gap: 20px; margin-top: 22px; }
.links a { color: var(--muted); line-height: 0; opacity: .8; }
.links a:hover { color: var(--accent); opacity: 1; }
.links svg { width: 22px; height: 22px; }
"""


ZOOM_CSS = """
.map img, .photo img { cursor: zoom-in; }
.zoom-overlay { position: fixed; inset: 0; z-index: 1000; overflow: auto; background: rgba(0, 0, 0, .88); cursor: grab;
  -webkit-overflow-scrolling: touch; }
.zoom-overlay.dragging { cursor: grabbing; }
.zoom-stage { display: flex; min-width: 100%; min-height: 100%; width: max-content; height: max-content; }
.zoom-stage img { margin: auto; max-width: none; max-height: none; }
"""

ZOOM_SCRIPT = """
<script>
(function () {
  var ZOOM = 1.25;
  var root = document.getElementById("qa") || document.body;

  function open(image, event) {
    var bounds = image.getBoundingClientRect();
    var focusX = (event.clientX - bounds.left) / bounds.width;
    var focusY = (event.clientY - bounds.top) / bounds.height;
    var fit = Math.min(window.innerWidth / image.naturalWidth, window.innerHeight / image.naturalHeight);
    var overlay = document.createElement("div");
    var stage = document.createElement("div");
    var large = document.createElement("img");
    overlay.className = "zoom-overlay";
    stage.className = "zoom-stage";
    large.src = image.src;
    large.style.width = image.naturalWidth * fit * ZOOM + "px";
    large.style.height = image.naturalHeight * fit * ZOOM + "px";
    stage.appendChild(large);
    overlay.appendChild(stage);
    root.appendChild(overlay);
    overlay.scrollLeft = large.offsetLeft + focusX * large.offsetWidth - overlay.clientWidth / 2;
    overlay.scrollTop = large.offsetTop + focusY * large.offsetHeight - overlay.clientHeight / 2;
    pannable(overlay);
  }

  function pannable(overlay) {
    var drag = null;
    overlay.addEventListener("pointerdown", function (event) {
      if (event.pointerType !== "mouse") return;
      drag = { x: event.clientX, y: event.clientY, left: overlay.scrollLeft, top: overlay.scrollTop, moved: false };
      overlay.classList.add("dragging");
    });
    overlay.addEventListener("pointermove", function (event) {
      if (!drag) return;
      var dx = event.clientX - drag.x;
      var dy = event.clientY - drag.y;
      drag.moved = drag.moved || Math.abs(dx) + Math.abs(dy) > 4;
      overlay.scrollLeft = drag.left - dx;
      overlay.scrollTop = drag.top - dy;
    });
    overlay.addEventListener("pointerup", function () {
      overlay.classList.remove("dragging");
      setTimeout(function () { drag = null; }, 0);
    });
    overlay.addEventListener("click", function (event) {
      event.stopPropagation();
      if (!(drag && drag.moved)) overlay.remove();
    });
  }

  root.querySelectorAll(".map img, .photo img").forEach(function (image) {
    image.addEventListener("click", function (event) {
      event.stopPropagation();
      open(image, event);
    });
  });
})();
</script>
"""


LINKS_SCRIPT = """
<script>
(function () {
  var STROKE = 'fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"';
  var ICONS = {
    wikipedia: '<text x="12" y="18" text-anchor="middle" font-family="Georgia, Times New Roman, serif" font-size="19" font-weight="700" fill="currentColor">W</text>',
    images: '<rect x="3" y="5" width="18" height="14" rx="2" ' + STROKE + '/><circle cx="9" cy="10" r="1.7" fill="currentColor"/><path d="M4 18l5-5 3 3 3-4 5 6" ' + STROKE + '/>',
    youtube: '<rect x="2.5" y="5.5" width="19" height="13" rx="4" ' + STROKE + '/><path d="M10 9.2v5.6l5-2.8z" fill="currentColor"/>'
  };
  var root = document.getElementById("qa") || document.body;

  function link(title, url, icon) {
    return '<a href="' + url + '" title="' + title + '" aria-label="' + title + '"><svg viewBox="0 0 24 24">' + icon + '</svg></a>';
  }

  root.querySelectorAll(".links").forEach(function (box) {
    var query = encodeURIComponent(box.dataset.query);
    box.innerHTML = link("Wikipedia", "https://www.wikidata.org/wiki/Special:GoToLinkedPage/enwiki/" + box.dataset.qid, ICONS.wikipedia)
      + link("Google Images", "https://www.google.com/search?tbm=isch&q=" + query, ICONS.images)
      + link("YouTube", "https://www.youtube.com/results?search_query=" + query, ICONS.youtube);
  });
})();
</script>
"""


def description() -> str:
    return f"""
<p><b>{DECK_NAME}</b>: civilizations on the map, the people who shaped them and the wars they fought.</p>
<p>Everything is in one deck. To study one kind of question, make a filtered deck from a search such as
<code>card:Capital</code>, <code>tag:TH::Category::Figures</code> or <code>tag:TH::Tier::Essential</code>. To skip
a kind, search for it in the browser and <b>suspend</b> the cards rather than deleting them, because deleted cards
come back when you import an update.</p>
<p>Tap a map or a photo to zoom in on that spot; drag to look around and tap again to close.</p>
<p>Borders come from Cliopatria (Seshat Global History Databank, CC BY 4.0); facts from Wikidata (CC0) and Wikipedia
(CC BY-SA), a few legacy lines from the 1911 Encyclopaedia Britannica (public domain); people lists from Wikipedia's
Vital Articles and Pantheon (CC BY); modern borders from Natural Earth (public domain); portraits from Wikimedia Commons under the licence credited on each card. Built {date.today().isoformat()}.</p>
"""


def century_tag(number: int) -> str:
    """'TH::Century::BC::06th', 'TH::Century::AD::03rd': padded so the tag browser sorts them in order."""
    suffix = "th" if 10 <= abs(number) % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(abs(number) % 10, "th")
    return tag("Century", "BC" if number < 0 else "AD", f"{abs(number):02d}{suffix}")


def tier_tags(tier: str) -> list[str]:
    """The tier's tag; an Essential note is Core too."""
    return [tag("Tier", name) for name in dict.fromkeys((tier, "Core") if tier == "Essential" else (tier,))]


def civilization_tags(document: dict) -> list[str]:
    tags = [tag("Category", "Civilizations"), tag("Civilization", document["name"])] + tier_tags(document["tier"])
    period = document["period"]
    if period["confirmed"]:
        tags += [century_tag(number) for number in centuries(period["start"]["earliest"], period["end"]["latest"])]
    countries = document["modern_countries"][:MAX_COUNTRY_TAGS]
    countries += [edge.get("region", "") for side in ("before", "after") for edge in document[side]]
    return tags + [tag("Country", country) for country in countries if country]


def succession_fields(document: dict) -> dict[str, str]:
    """A card per region before and after, the first for its home region, and the back's list of them: 'Abbasid
    Caliphate (Iraq) · Kara-Khitans (Kyrgyzstan)'."""
    fields = {}
    for side in ("Before", "After"):
        names = disputed_names(document, side.lower())
        edges = [{**edge, "name": " or ".join(names)} if edge.get("home") and names else edge
                 for edge in document[side.lower()]]
        home = [edge for edge in edges if edge.get("home")][:1]
        slots = (home or [{}]) + [edge for edge in edges if not edge.get("home")]
        for number in range(1, SUCCESSION_SLOTS + 1):
            edge = slots[number - 1] if number <= len(slots) else {}
            fields[slot(side, number)] = escaped(edge.get("name"))
            fields[f"{slot(side, number)}Region"] = escaped(edge.get("region"))
        fields[f"{side}List"] = joined([f"{edge['name']} ({edge['region']})" if edge.get("region") else edge["name"]
                                        for edge in edges], " · ")
        same = "The same state under another name." if any(edge.get("home") and edge.get("same_state") for edge in edges) else ""
        fields[f"{side}Note"] = "<br>".join(escaped(text) for text in (same, dispute_text(document, side.lower())) if text)
    return fields


def figure_tags(document: dict, civilizations: list[str]) -> list[str]:
    tags = [tag("Category", "Figures")] + [tag("Civilization", name) for name in civilizations]
    tags += tier_tags(figure_tier(document))
    tags += [century_tag(number) for number in centuries(*document["lifetime"])]
    tags += [tag("Country", document["modern_country"])] if document.get("modern_country") else []
    tags += [tag("Occupation", document["occupation"])] if document["occupation"] else []
    return tags


def tag(*parts: str) -> str:
    return "::".join([TAG_PREFIX, *(TAG_UNSAFE.sub("_", part).strip("_") for part in parts)])


def escaped(text: str | None) -> str:
    return html.escape(text or "")


def joined(items: list[str], separator: str = ", ") -> str:
    return separator.join(escaped(item) for item in items)


def with_modern_country(names: list[str], document: dict) -> list[str]:
    """The figure's state followed by today's country at their birthplace: 'Ottoman Empire (modern-day Israel)', but
    not 'Kingdom of Romania (modern-day Romania)'."""
    country = document.get("modern_country", "")
    if not names or not names[0] or not country or country in names[0]:
        return names
    return [f"{names[0]} (modern-day {country})"] + names[1:]


def countries(names: list[str]) -> str:
    shown = joined(names[:MAX_MODERN_COUNTRIES])
    hidden = len(names) - MAX_MODERN_COUNTRIES
    return f"{shown} and {hidden} more" if hidden > 0 else shown


def name_words(text: str) -> list[str]:
    plain = "".join(letter for letter in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(letter))
    return NAME_WORD.findall(plain)


def named_after(civilization: str, capital: str) -> bool:
    """Whether the civilization's name holds the capital's, so that asking for it would give it away: Genoa for the
    Republic of Genoa, Córdoba for the Caliphate of Córdoba, Mexico City for Mexico."""
    words = [word for word in name_words(capital) if word not in SETTLEMENT_WORDS]
    return bool(words) and set(words) <= set(name_words(civilization))


def capital_asked(document: dict) -> bool:
    """Whether the Capital card is made: not for a civilization named after every capital it has, most often its only
    one."""
    names = [capital["name"] for capital in document["capitals"]]
    return bool(names) and not all(named_after(document["name"], name) for name in names)


def known_for(document: dict) -> str:
    """What the person is known for, left out when their legacy line says the same."""
    return "" if repeats(document.get("legacy", ""), document["contribution"]) else document["contribution"]


def described(document: dict) -> tuple[str, str, str]:
    """What the Who reverse card shows of a person: their role, what they are known for and their legacy line."""
    return document["role"], known_for(document), document.get("legacy", "")


def told_apart(figures: list[dict]) -> set[str]:
    """The people the Who reverse card can ask for: those described by more than their role, in words no one else in
    the deck shares."""
    shared = Counter(described(document) for document in figures)
    return {document["id"] for document in figures if any(described(document)[1:]) and shared[described(document)] == 1}


def figure_tier(document: dict) -> str:
    """Core for a person on Wikipedia's 10,000 vital articles (Vital Articles level 4), Essential for those of them
    with an article in at least 150 languages (Aristotle, Napoleon, Marie Curie), Extended for everyone else."""
    if document.get("vital_level") is None or document["vital_level"] > CORE_VITAL_LEVEL:
        return "Extended"
    return "Essential" if document.get("languages", 0) >= ESSENTIAL_LANGUAGES else "Core"


def years_text(document: dict) -> str:
    """'53 BC', '1519–1521', '30 BC – AD 14'."""
    start, end = document["years"]
    if start is None:
        return ""
    first, last = Span(start, start), Span(end, end)
    return first.label() if first == last else period_label(first, last)


def side_names(side: dict) -> str:
    names = side["combatants"]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def sides_text(document: dict) -> str:
    """'Roman Republic against Parthian Empire', or for a conflict of more sides each one on its own."""
    sides = [side for side in document["sides"] if side["combatants"]]
    return " against ".join(escaped(side_names(side)) for side in sides) if len(sides) == 2 \
        else " · ".join(escaped(side_names(side)) for side in sides)


def sides_asked(document: dict) -> bool:
    """Whether the Who fought card is made: not for a big war, and only for an infobox of two sides, each naming one to
    four combatants."""
    sides = document["sides"]
    return "big" not in document["roles"] and len(sides) == 2 \
        and all(1 <= len(side["combatants"]) <= MAX_SIDE_NAMES for side in sides)


def years_asked(document: dict) -> bool:
    """Whether the When card is made: for a big war, or a conflict on Vital Articles level 3 or 4, not for a battle,
    when Wikidata's years and the infobox's agree."""
    level = document.get("vital_level")
    return bool(document.get("years_confirmed")) \
        and ("big" in document["roles"] or level is not None and level <= WHEN_VITAL_LEVEL)


def years_note(document: dict) -> str:
    """'Sources differ: 1609–1924 (Wikidata) · 1609–1890 (Wikipedia)', when both give years and they do not agree."""
    box = document.get("infobox_years")
    if document.get("years_confirmed") or not box or document["years"][0] is None:
        return ""
    theirs = years_text({"years": box})
    return f"Sources differ: {years_text(document)} (Wikidata) · {theirs} (Wikipedia)"


def turning_points(conflicts: list[dict]) -> dict[str, dict[str, str]]:
    """For each civilization, the conflict that brought it about and the one that ended it, with their years:
    {"Q2429253": {"Rise": "Texas Revolution (1835–1836)"}}."""
    found: dict[str, dict[str, str]] = {}
    for document in conflicts:
        years = years_text(document)
        named = f"{document['title']} ({years})" if years else document["title"]
        for role, field in (("founding", "Rise"), ("ending", "Fall")):
            for member in document["roles"].get(role, []):
                found.setdefault(member["id"], {})[field] = named
    return found


def conflict_asked(document: dict) -> bool:
    """Whether the conflict gets a note: when one of its cards is made."""
    return sides_asked(document) or years_asked(document) or bool(document.get("map_asked"))


def roles_text(document: dict) -> str:
    """What the conflict is to the deck's civilizations: 'Ended Aztec Triple Alliance · Defining conflict of Crown of
    Castile'."""
    return " · ".join(ROLE_PHRASES[role].format(countries([member["name"] for member in document["roles"][role]]))
                      for role in ROLE_PHRASES if role in document["roles"])


def role_civilizations(document: dict) -> list[str]:
    return list(dict.fromkeys(member["name"] for role in ROLE_PHRASES for member in document["roles"].get(role, [])))


def conflict_tier(document: dict, tiers: dict[str, str]) -> str:
    """The highest tier of the civilizations it matters to."""
    return min((tiers[name] for name in role_civilizations(document) if name in tiers), key=TIERS.index, default="Extended")


def conflict_tags(document: dict, tier: str) -> list[str]:
    tags = [tag("Category", "Conflicts")] + [tag("Civilization", name) for name in role_civilizations(document)]
    tags += tier_tags(tier)
    start, end = document["years"]
    if start is not None:
        tags += [century_tag(number) for number in centuries(start, end)]
    return tags


def work_claims(document: dict) -> list[dict]:
    """The claims a card names: a state nested in another claimant gives way to the more specific one."""
    return [claim for claim in document["claims"] if not claim["nested"]] or document["claims"]


def work_years_text(document: dict) -> str:
    """'1631–1653', '447–432 BC', '6th century BC' for a date the sources give only to the century."""
    start, end = document["years"]
    if start is None:
        return ""
    if end is not None and (end - start + 1) in (100, 1000) and Span(start, end).label() != Span(start, start).label():
        return Span(start, end).label()
    return Span(start, start).label() if end is None or end == start else period_label(Span(start, start), Span(end, end))


def work_years_asked(document: dict, starts: dict[str, int]) -> bool:
    """A work is asked for its date when it has one and its claimants are not centuries apart, as the Great Wall's
    Qin and Ming builders are."""
    claimed = [starts[claim["name"]] for claim in work_claims(document) if claim["name"] in starts]
    return document["years"][0] is not None and (not claimed or max(claimed) - min(claimed) <= WHEN_SPREAD_YEARS)


def work_maker(document: dict, figures: set[str]) -> tuple[str, str]:
    """The role and name of the work's first maker who is one of the deck's figures: Louis XIV for Versailles."""
    return next(((MAKER_ROLES[role], person["name"]) for role, people in document["makers"].items() if role in MAKER_ROLES
                 for person in people if person["id"] in figures), ("", ""))


def makers_text(document: dict) -> str:
    """'Architect: Ahmad Lahori · Commissioned by: Louis XIV of France', or the infobox's makers when Wikidata has none."""
    named = {role: [person["name"] for person in people] for role, people in document["makers"].items()} \
        or {name.replace("_", " "): [text] for name, text in document["infobox_makers"].items()}
    return " · ".join(f"{escaped(role.capitalize())}: {joined(names[:MAKERS_SHOWN])}"
                      + (f" +{len(names) - MAKERS_SHOWN} more" if len(names) > MAKERS_SHOWN else "")
                      for role, names in named.items())


def work_tier(document: dict, tiers: dict[str, str]) -> str:
    """The highest tier of the civilizations that picked it."""
    pickers = [claim["name"] for claim in document["claims"] if claim["rank"]] or [claim["name"] for claim in work_claims(document)]
    return min((tiers[name] for name in pickers if name in tiers), key=TIERS.index, default="Extended")


def work_tags(document: dict, tier: str, civilizations: dict[str, dict]) -> list[str]:
    """Tagged with its claimants; its centuries from its own date, or the first claimant's period when it is undated,
    and the first claimant's modern countries."""
    names = [claim["name"] for claim in work_claims(document)]
    tags = [tag("Category", "Works")] + [tag("Civilization", name) for name in names] + tier_tags(tier)
    start, end = document["years"]
    first = civilizations.get(names[0]) if names else None
    if start is not None:
        tags += [century_tag(number) for number in centuries(start, end if end is not None else start)]
    elif first and first["period"]["confirmed"]:
        tags += [century_tag(number) for number in centuries(first["period"]["start"]["earliest"],
                                                             first["period"]["end"]["latest"])]
    return tags + [tag("Country", country) for country in (first["modern_countries"][:MAX_COUNTRY_TAGS] if first else [])]


def study_order(civilizations: list[dict], figures: list[dict], conflicts: list[dict] = (),
                works: list[dict] = ()) -> dict[str, int]:
    """The position of each note among the new cards: the Essential tier first, then Core, then Extended, and within
    a tier civilizations by when they began, each followed by the tier's people filed first under it, by birth, then
    the tier's conflicts it is first named in, by date, then the tier's works it picked; someone or something whose civilization is in another tier, or
    not in the deck, comes where its own years begin."""
    starts = {document["name"]: start_year(document) for document in civilizations}
    tiers = {document["name"]: TIERS.index(document["tier"]) for document in civilizations}
    places = {document["id"]: (tiers[document["name"]], starts[document["name"]], document["name"], 0, 0, "")
              for document in civilizations}
    for document in figures:
        tier, born = TIERS.index(figure_tier(document)), document["lifetime"][0]
        home = next((name for name in document["civilizations"] if name in starts), None)
        home = home if home and tiers[home] == tier else None
        places[document["id"]] = (tier, starts[home], home, 1, born, document["name"]) if home \
            else (tier, born, document["name"], 1, born, "")
    named_tiers = {document["name"]: document["tier"] for document in civilizations}
    for document in conflicts:
        tier, began = TIERS.index(conflict_tier(document, named_tiers)), document["years"][0] or 0
        home = next((name for name in role_civilizations(document) if name in starts and tiers[name] == tier), None)
        places[document["id"]] = (tier, starts[home], home, 2, began, document["title"]) if home \
            else (tier, began, document["title"], 2, began, "")
    for document in works:
        tier, began = TIERS.index(work_tier(document, named_tiers)), document["years"][0] or 0
        home = next((claim["name"] for claim in document["claims"] if claim["rank"] and claim["name"] in starts
                     and tiers[claim["name"]] == tier), None)
        places[document["id"]] = (tier, starts[home], home, 3, began, document["name"]) if home \
            else (tier, began, document["name"], 3, began, "")
    return {identity: position for position, identity in enumerate(sorted(places, key=places.get), start=1)}


class MediaLibrary:
    def __init__(self, data_dir: pathlib.Path, build_dir: pathlib.Path, plain: bool = False):
        self.data_dir = data_dir
        self.plain = plain
        self.build_dir = build_dir
        self.files: set[str] = set()
        self.missing: list[pathlib.Path] = []

    def image(self, relative: str, enhance: bool = False) -> str:
        """The image as an Anki media file; a photo meant for study is enhanced unless the deck is built plain."""
        if not relative:
            return ""
        source = self.data_dir / relative
        if not source.exists():
            self.missing.append(source)
            return ""
        target = self.build_dir / f"{MEDIA_PREFIX}-{source.parent.name}-{source.name}"
        if not target.exists() or target.stat().st_mtime < source.stat().st_mtime:
            target.parent.mkdir(parents=True, exist_ok=True)
            data = source.read_bytes()
            target.write_bytes(enhanced(data) if enhance and not self.plain else data)
        self.files.add(str(target))
        return f'<img src="{target.name}">'


class DeckBuilder:
    def __init__(self, data_dir: pathlib.Path, build_dir: pathlib.Path, plain_images: bool = False):
        self.media = MediaLibrary(data_dir, build_dir / "media", plain_images)
        self.civilization_model = self._model(CIVILIZATION_MODEL_ID, f"{DECK_NAME} civilization",
                                              CIVILIZATION_FIELDS, CIVILIZATION_TEMPLATES)
        self.figure_model = self._model(FIGURE_MODEL_ID, f"{DECK_NAME} figure", FIGURE_FIELDS, FIGURE_TEMPLATES)
        self.conflict_model = self._model(CONFLICT_MODEL_ID, f"{DECK_NAME} conflict", CONFLICT_FIELDS, CONFLICT_TEMPLATES)
        self.work_model = self._model(WORK_MODEL_ID, f"{DECK_NAME} work", WORK_FIELDS, WORK_TEMPLATES)
        self.root = genanki.Deck(stable_id(DECK_NAME), DECK_NAME, description())
        self.notes = 0

    def add_civilization(self, document: dict, position: int, turns: dict[str, str] | None = None) -> None:
        period = document["period"]
        values = {
            "Id": document["id"],
            "Name": escaped(document["name"]),
            "Map": self.media.image(document["map"]),
            "AskMap": "yes" if document["map"] and document.get("map_asked", True) else "",
            "Period": escaped(period_text(period)),
            "AskPeriod": "yes" if period_text(period) else "",
            "PeriodNote": "<br>".join(escaped(text) for end in ("start", "end") if (text := dispute_text(document, end))),
            "Capital": joined([capital["name"] for capital in document["capitals"]]),
            "AskCapital": "yes" if capital_asked(document) else "",
            "CapitalMap": self.media.image(document.get("capital_map", "")),
            "CapitalMapAnswer": self.media.image(document.get("capital_map_answer", "")),
            **succession_fields(document),
            "Rulers": joined([figure["name"] for figure in document["key_figures"]], " · "),
            "Summary": escaped(document.get("summary", "")),
            "Legacy": escaped(document.get("legacy", "")),
            "ModernCountries": countries(document["modern_countries"])
                               + (f" · overseas: {countries(document['overseas_countries'])}" if document.get("overseas_countries") else ""),
            "Rise": escaped((turns or {}).get("Rise")),
            "Fall": escaped((turns or {}).get("Fall")),
        }
        self._add(self.civilization_model, CIVILIZATION_FIELDS, CIVILIZATION_TEMPLATES, values,
                  civilization_tags(document), civilization_guid(document["id"]), position)

    def add_figure(self, document: dict, maps: dict[str, str], position: int, reversible: bool) -> None:
        """Only civilizations in the deck are shown, so each one named has its own map and cards."""
        civilizations = [name for name in document["civilizations"] if name in maps]
        asked = asked_picture(document)
        values = {
            "Id": document["id"],
            "Name": escaped(document["name"]),
            "Role": escaped(document["role"]),
            "Life": escaped(document["life"]),
            "Civilization": joined(with_modern_country(civilizations, document)),
            "Setting": "" if civilizations else joined(with_modern_country([document.get("setting", "")], document)),
            "CivilizationMap": self.media.image(maps[civilizations[0]]) if civilizations else "",
            "KnownFor": escaped(known_for(document)),
            "Legacy": escaped(document.get("legacy", "")),
            "AskReverse": "yes" if reversible else "",
            "Image": self.media.image(document["image"]),
            "ImageCredit": escaped(document["image_credit"]),
            "ImageKind": document.get("image_kind") or "Depiction",
            "Photo": self.media.image(asked[0]) if asked else "",
            "PhotoCredit": escaped(asked[1]) if asked else "",
            "Related": joined([name for name in document["related"] if name in maps]),
        }
        tags = figure_tags(document, civilizations)
        self._add(self.figure_model, FIGURE_FIELDS, FIGURE_TEMPLATES, values, tags, figure_guid(document["id"]), position)

    def add_conflict(self, document: dict, tier: str, position: int) -> None:
        values = {
            "Id": document["id"],
            "Name": escaped(document["title"]),
            "Years": escaped(years_text(document)),
            "AskYears": "yes" if years_asked(document) else "",
            "Sides": sides_text(document),
            "AskSides": "yes" if sides_asked(document) else "",
            "Map": self.media.image(document.get("map", "")),
            "AskMap": "yes" if document.get("map_asked") else "",
            "Summary": escaped(document["summary"]),
            "Result": escaped(document["result"]),
            "Roles": roles_text(document),
            "YearsNote": escaped(years_note(document)),
        }
        self._add(self.conflict_model, CONFLICT_FIELDS, CONFLICT_TEMPLATES, values, conflict_tags(document, tier),
                  conflict_guid(document["id"]), position)

    def add_work(self, document: dict, tier: str, position: int, civilizations: dict[str, dict], figures: set[str],
                 starts: dict[str, int]) -> None:
        claims = work_claims(document)
        role, maker = work_maker(document, figures)
        values = {
            "Id": document["id"],
            "Name": escaped(document["name"]),
            "Years": escaped(work_years_text(document)),
            "AskYears": "yes" if work_years_asked(document, starts) else "",
            "Civilization": escaped(" or ".join(claim["name"] for claim in claims)),
            "How": "<br>".join(escaped(CLAIM_PHRASES[claim["claim"]].format(claim["name"])) for claim in claims),
            "Makers": makers_text(document),
            "Picture": self.media.image(document.get("picture", ""), enhance=True),
            "PictureLink": html.escape(COMMONS_PAGE.format(quote(document["image"].replace(" ", "_"))))
                           if document["image"] else "",
            "MakerRole": escaped(role),
            "Maker": escaped(maker),
            "AskPicture": "yes" if document.get("picture_asked", True) else "",
            "Kind": escaped(document.get("kind", "")),
        }
        self._add(self.work_model, WORK_FIELDS, WORK_TEMPLATES, values, work_tags(document, tier, civilizations),
                  work_guid(document["id"]), position)

    def write(self, output: pathlib.Path) -> None:
        if self.media.missing:
            raise FileNotFoundError(f"{len(self.media.missing)} media files are missing, e.g. {self.media.missing[0]}")
        output.parent.mkdir(parents=True, exist_ok=True)
        package = genanki.Package(self.root, media_files=sorted(self.media.files))
        package.write_to_file(str(output))
        logger.info("Wrote %d notes and %d media files to %s", self.notes, len(self.media.files), output)

    def _add(self, model, fields, templates, values, tags, guid: str, position: int) -> None:
        cards = [genanki.Card(ord) for ord, template in enumerate(templates)
                 if all(values[field] for field in template.requires)]
        if not cards:
            return
        note = AskedNote(cards, model=model, fields=[values[name] for name in fields], tags=sorted(set(tags)),
                          guid=guid, due=position)
        self.root.add_note(note)
        self.notes += 1

    @staticmethod
    def _model(model_id: int, name: str, fields: tuple[str, ...], templates: tuple[Template, ...]) -> genanki.Model:
        return genanki.Model(
            model_id,
            name,
            fields=[{"name": field} for field in fields],
            templates=[Template(t.name, t.requires, guarded(t.requires, t.front), t.back + LINKS)
                       .as_genanki(ZOOM_SCRIPT + LINKS_SCRIPT) for t in templates],
            css=CSS + ZOOM_CSS,
            sort_field_index=1,
        )


def start_year(document: dict) -> int:
    start = document["period"]["start"]
    return start["earliest"] if start else document["map_year"]


def build_deck(civilizations: list[dict], figures: list[dict], conflicts: list[dict], works: list[dict],
               data_dir: pathlib.Path, build_dir: pathlib.Path, output: pathlib.Path, plain_images: bool = False) -> None:
    builder = DeckBuilder(data_dir, build_dir, plain_images)
    turns = turning_points(conflicts)
    conflicts = [document for document in conflicts if conflict_asked(document)]
    maps = {document["name"]: document["map"] for document in civilizations}
    tiers = {document["name"]: document["tier"] for document in civilizations}
    reversible, positions = told_apart(figures), study_order(civilizations, figures, conflicts, works)
    for document in civilizations:
        builder.add_civilization(document, positions[document["id"]], turns.get(document["id"]))
    for document in figures:
        builder.add_figure(document, maps, positions[document["id"]], document["id"] in reversible)
    for document in conflicts:
        builder.add_conflict(document, conflict_tier(document, tiers), positions[document["id"]])
    by_name, people = {document["name"]: document for document in civilizations}, {document["id"] for document in figures}
    starts = {document["name"]: start_year(document) for document in civilizations}
    for document in works:
        builder.add_work(document, work_tier(document, tiers), positions[document["id"]], by_name, people, starts)
    builder.write(output)
