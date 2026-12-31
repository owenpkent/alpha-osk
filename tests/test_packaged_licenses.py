"""The licence, notices and privacy policy must travel with the binaries.

An automatic update shows no licence page, and the Linux packages have none
at all, so the bundled copies are the only ones a user receives.
"""

from __future__ import annotations

import ast
import importlib.util
import pathlib
import sys
from pathlib import Path

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
FILES = ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md", "docs/PRIVACY.md")


def _load(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _build_module(platform: str):
    return _load(f"_alpha_osk_licenses_{platform}", ROOT / "build" / platform / "build.py")


def _spec_datas(platform: str) -> set[tuple[Path, str]]:
    """The first Analysis() datas list of a spec, without running PyInstaller."""
    spec_path = ROOT / "build" / platform / "alpha-osk.spec"
    for node in ast.walk(ast.parse(spec_path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "Analysis":
            datas = next(k.value for k in node.keywords if k.arg == "datas")
            code = compile(ast.Expression(datas), str(spec_path), "eval")
            names = {"str": str, "PROJECT_ROOT": ROOT, "SPEC_DIR": spec_path.parent}
            entries = eval(code, names)
            if entries:
                return {(Path(source), dest) for source, dest in entries}
    raise AssertionError(f"no Analysis datas in {spec_path}")


@pytest.mark.parametrize("platform", ["windows", "linux", "macos"])
def test_every_spec_bundles_the_licence_files(platform):
    datas = _spec_datas(platform)
    for name in FILES:
        assert (ROOT / name).is_file()
        assert (ROOT / name, "licenses") in datas


@pytest.mark.parametrize("platform", ["windows", "linux"])
def test_the_build_fails_when_any_one_file_is_missing(platform, tmp_path):
    build = _build_module(platform)
    assert set(build.LICENSE_FILES) == {Path(name).name for name in FILES}
    folder = tmp_path / "_internal" / "licenses"
    folder.mkdir(parents=True)
    for name in build.LICENSE_FILES:
        (folder / name).write_text("x", encoding="utf-8")
    assert build.verify_license_files(tmp_path)
    for name in build.LICENSE_FILES:
        (folder / name).unlink()
        assert not build.verify_license_files(tmp_path)
        (folder / name).write_text("x", encoding="utf-8")


class TestTheWindowsBuildChecksTheLicencePage:
    def test_a_missing_or_stale_rtf_fails(self, tmp_path):
        build = _build_module("windows")
        generator = _load("_alpha_osk_gen_rtf", ROOT / "scripts" / "gen_license_rtf.py")
        generator.ROOT = tmp_path
        generator.RTF = tmp_path / "LICENSE.rtf"
        assert not build.verify_license_page(generator)
        generator.RTF.write_text("stale", encoding="ascii")
        assert not build.verify_license_page(generator)
        current = generator.render(generator.LICENSE.read_text(encoding="ascii"))
        generator.RTF.write_text(current, encoding="ascii", newline="\n")
        assert build.verify_license_page(generator)

    def test_the_build_stops_before_pyinstaller(self, monkeypatch):
        build = _build_module("windows")
        monkeypatch.setattr(sys, "argv", ["build.py", "--no-sign"])
        monkeypatch.setattr(build, "check_python", lambda: True)
        monkeypatch.setattr(build, "check_pyinstaller", lambda: True)
        monkeypatch.setattr(build, "check_nsis", lambda: "makensis")
        monkeypatch.setattr(build, "verify_license_page", lambda: False)
        monkeypatch.setattr(build, "build_pyinstaller", lambda: pytest.fail("built anyway"))
        assert build.main() == 1
