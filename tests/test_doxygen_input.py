import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import module_site


def site_fixture():
    first = SimpleNamespace(key="index", title="Application overview", url="index.html", sections=[], children=[])
    second = SimpleNamespace(key="module", title="Module details", url="module.html", sections=[], children=[])
    return SimpleNamespace(build=lambda: {"index": first, "module": second}, module_diagrams={},
                           application_name="Example application")


def test_prepare_only_writes_one_consolidated_dox_and_skips_doxygen(monkeypatch):
    tmp_path = Path(__file__).parent / ".dox-test-work"
    shutil.rmtree(tmp_path, ignore_errors=True)
    tmp_path.mkdir()
    monkeypatch.setattr(module_site, "run_renderer", lambda *args: pytest.fail("Doxygen must wait for approval"))
    assets = {}

    try:
        result = module_site.render_doxygen(site_fixture(), tmp_path, "doxygen", None, assets, prepare_only=True)

        dox_files = list((tmp_path / "doxygen-input").glob("*.dox"))
        assert [path.name for path in dox_files] == ["documentation.dox"]
        assert result["dox_bytes"] == dox_files[0].read_bytes()
        page_map = json.loads(assets["doxygen-page-map.json"])
        assert {row["dox"] for row in page_map["pages"]} == {"doxygen-input/documentation.dox"}
        assert "@mainpage" in dox_files[0].read_text(encoding="utf-8")
    finally:
        shutil.rmtree(tmp_path, ignore_errors=True)


def test_approved_dox_bytes_are_the_single_input_given_to_doxygen(monkeypatch):
    tmp_path = Path(__file__).parent / ".dox-test-work"
    shutil.rmtree(tmp_path, ignore_errors=True)
    tmp_path.mkdir()
    approved = b"/**\n@mainpage Reviewed application\n*/\n"

    class DoxygenReached(Exception):
        pass

    def stop_at_renderer(command, root):
        assert command == ["doxygen", "Doxyfile"]
        assert (root / "doxygen-input" / "documentation.dox").read_bytes() == approved
        assert len(list((root / "doxygen-input").glob("*.dox"))) == 1
        raise DoxygenReached

    monkeypatch.setattr(module_site, "run_renderer", stop_at_renderer)
    try:
        with pytest.raises(DoxygenReached):
            module_site.render_doxygen(site_fixture(), tmp_path, "doxygen", None, {}, approved_dox=approved)
    finally:
        shutil.rmtree(tmp_path, ignore_errors=True)
