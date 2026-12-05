"""A collect replaces the data's output only when it finishes."""
import pytest

from total_history.collect import OUTPUT_DIRS, OUTPUT_FILES, Collector, DataPaths, Slice


def fill(root, text):
    for directory in OUTPUT_DIRS:
        (root / directory).mkdir(parents=True, exist_ok=True)
        (root / directory / "item.json").write_text(text)
    for name in OUTPUT_FILES:
        (root / name).write_text(text)


@pytest.fixture
def collector(tmp_path):
    paths = DataPaths(tmp_path / "data")
    fill(paths.root, "old")
    (paths.root / "overrides.toml").write_text("kept")
    return Collector(paths, tmp_path / "cache")


def test_a_failed_collect_leaves_the_data_as_it_was(collector, monkeypatch):
    def fail(scope):
        fill(collector.output.root, "half")
        raise RuntimeError("an override names a civilization that is not in the deck")

    monkeypatch.setattr(collector, "_collect", fail)
    with pytest.raises(RuntimeError):
        collector.run(Slice(None, -3400, 2024))
    root = collector.paths.root
    assert all((root / directory / "item.json").read_text() == "old" for directory in OUTPUT_DIRS)
    assert all((root / name).read_text() == "old" for name in OUTPUT_FILES)


def test_a_finished_collect_replaces_the_output_and_keeps_the_inputs(collector, monkeypatch):
    monkeypatch.setattr(collector, "_collect", lambda scope: fill(collector.output.root, "new"))
    collector.run(Slice(None, -3400, 2024))
    root = collector.paths.root
    assert all((root / directory / "item.json").read_text() == "new" for directory in OUTPUT_DIRS)
    assert all((root / name).read_text() == "new" for name in OUTPUT_FILES)
    assert (root / "overrides.toml").read_text() == "kept"
    assert not collector.paths.staging.root.exists()


def picture_entity(qid, image):
    from total_history.sources.wikidata import Entity
    return Entity({"id": qid, "claims": {"P18": [{"rank": "normal", "mainsnak": {"datavalue": {"value": image}}}]}})


@pytest.fixture
def collected_works(tmp_path, monkeypatch):
    import json
    from PIL import Image
    from total_history import collect
    paths = DataPaths(tmp_path / "data")
    (paths.works / "images").mkdir(parents=True)
    works = {"Q1": ("Adulis", "Map.png", True), "Q2": ("Nimrud", "Ruin.jpg", False), "Q3": ("Petra", "Treasury.jpg", True)}
    for qid, (name, image, asked) in works.items():
        document = {"id": qid, "slug": name.lower(), "name": name, "image": image, "picture_asked": asked,
                    "picture": f"works/images/{name.lower()}.jpg"}
        (paths.works / f"{name.lower()}.json").write_text(json.dumps(document))
    monkeypatch.setattr(collect.Wikidata, "entities",
                        lambda self, ids: {qid: picture_entity(qid, image) for qid, (_, image, _) in works.items()})
    downloaded = []

    def download(self, url, name):
        downloaded.append(url)
        path = tmp_path / name
        Image.new("RGB", (4, 4)).save(path, "JPEG")
        return path

    monkeypatch.setattr(collect.Http, "download", download)
    return paths, downloaded


def overrides(paths, *entries):
    paths.work_overrides.write_text("".join(f'[[work]]\nwork = "{work}"\nwork_id = "{qid}"\naction = "{action}"\n'
                                            f'{f"image = {image!r}\n" if image is not None else ""}note = "Reviewed."\n\n'
                                            for work, qid, action, image in entries))


def test_refreshing_the_pictures_fetches_and_rewrites_only_the_changed_works(collected_works, tmp_path):
    import json
    from total_history.collect import refresh_work_pictures
    paths, downloaded = collected_works
    overrides(paths, ("Adulis", "Q1", "picture", "Basilica.jpg"), ("Nimrud", "Q2", "unasked", None))
    untouched = (paths.works / "petra.json").read_text()
    refresh_work_pictures(paths, tmp_path / "cache")
    adulis = json.loads((paths.works / "adulis.json").read_text())
    assert adulis["image"] == "Basilica.jpg" and adulis["picture"] == "works/images/adulis.jpg"
    assert (paths.works / "images" / "adulis.jpg").exists()
    assert len(downloaded) == 1 and "Basilica.jpg" in downloaded[0]
    assert (paths.works / "petra.json").read_text() == untouched


def test_refreshing_the_pictures_refuses_a_change_that_can_change_the_picks(collected_works, tmp_path):
    from total_history.collect import refresh_work_pictures
    paths, downloaded = collected_works
    overrides(paths, ("Adulis", "Q1", "picture", ""), ("Nimrud", "Q2", "unasked", None))
    with pytest.raises(ValueError, match="Adulis"):
        refresh_work_pictures(paths, tmp_path / "cache")
    overrides(paths)
    with pytest.raises(ValueError, match="Nimrud"):
        refresh_work_pictures(paths, tmp_path / "cache")
    assert not downloaded
