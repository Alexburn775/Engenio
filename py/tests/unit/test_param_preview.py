"""Размеры модели. Предпросмотр не затрагивает сохранённую сборку."""
import asyncio
import shutil
from pathlib import Path

import pytest

from engenio.doc.params import ParamError, ParamRegistry
from engenio.tools.ops_param import param_apply, param_preview, param_set, params_list
from engenio.tools.registry import OPS


@pytest.fixture
def project(tmp_path):
    source = Path(__file__).resolve().parents[3] / "examples" / "latch"
    return shutil.copytree(source, tmp_path / "Размер", ignore=shutil.ignore_patterns(".engenio", "output"))


def run(op):
    return asyncio.run(op)


def args(project, value=70.5):
    params = run(params_list(str(project)))
    return dict(project=str(project), name="CASE_W", value=value, revision=params["edit_revision"])


@pytest.mark.parametrize("bounds", [[3], [3, 3], [5, 1], [1, 2], [False, 7], [1, float("inf")]])
def test_invalid_limits(bounds):
    with pytest.raises(ParamError):
        ParamRegistry.from_dict({"W": dict(provenance="chosen", unit="mm", value=3, edit_range=bounds)})


def test_no_slider_for_uncertainty_or_material():
    for prov, unit in [("assumed", "mm"), ("measured", "mm"), ("chosen", "MPa")]:
        with pytest.raises(ParamError, match="edit_range"):
            ParamRegistry.from_dict({"W": dict(provenance=prov, unit=unit, value=3,
                                               range=[2, 4], edit_range=[1, 5])})


def test_preview_builds_all_parts_without_changing_original(project):
    path = project / "params/base.yaml"
    original = path.read_bytes()
    kw = args(project)
    draft = run(param_preview(**kw))
    assert draft["draft"] and "preview_id" not in draft and "events" not in draft
    assert "error" in run(param_apply(**kw, preview_id=""))
    exact = run(param_preview(**kw, draft=False))
    views = {v["name"]: v for v in exact["views"]}
    assert views["корпус"]["bbox"][3] == 70.5
    lid = views["крышка"]["bbox"]
    assert lid[3] - lid[0] == pytest.approx(65.9)
    assert "error" in run(param_apply(**dict(kw, value=68.), preview_id=exact["preview_id"]))
    assert path.read_bytes() == original
    assert "events" not in exact and not exact["draft"]
    assert not (project / "output").exists()
    assert run(param_apply(**kw, preview_id=exact["preview_id"]))["after"] == 70.5
    assert path.read_bytes() == original.replace(b"value: 60.0", b"value: 70.5", 1)
    assert "error" in run(param_apply(**kw, preview_id=exact["preview_id"]))


def test_units_and_derived_values(project):
    path = project / "params/base.yaml"
    path.write_text(path.read_text().replace("60.0, unit: mm", "6.0, unit: cm")
                    .replace("[45, 90]", "[4.5, 9]")
                    .replace('value: 3.0, unit: mm, provenance: chosen, reason: "толщина крышки"',
                             'expr: "CASE_W / 20", unit: mm, provenance: derived'))
    kw = args(project, 7.)
    assert run(params_list(str(project)))["params"]["CASE_W"]["edit_range"] == [4.5, 9.]
    result = run(param_preview(**kw, draft=False))
    assert next(v["bbox"][3] for v in result["views"] if v["name"] == "корпус") == 70.
    lid = next(v["bbox"] for v in result["views"] if v["name"] == "крышка")
    assert lid[5] - lid[2] == pytest.approx(3.5)
    assert run(param_apply(**kw, preview_id=result["preview_id"]))["after"] == 7.


def test_stale_preview_and_out_of_range(project):
    path = project / "params/base.yaml"
    kw = args(project)
    for name, value in [("CASE_W", 95.), ("CASE_W", 0.), ("LIP_D", .75), ("WALL", 2.)]:
        assert "error" in run(param_preview(**dict(kw, name=name, value=value)))
    assert "error" in run(param_set(str(project), "CASE_W", 95.))
    preview = run(param_preview(**kw, draft=False))
    original = path.read_bytes() + b"\n# external edit\n"
    path.write_bytes(original)
    assert "error" in run(param_apply(**kw, preview_id=preview["preview_id"]))
    assert path.read_bytes() == original


def test_draft_success_does_not_hide_exact_failure(project):
    path = project / "params/base.yaml"
    original = path.read_bytes()
    part = project / "parts/case.py"
    part.write_text(part.read_text().replace("from engenio.build import P, part",
                                             "from engenio.build import P, part, draft")
                    .replace("    lip_z =", "    if not draft() and P.CASE_W > 65:\n"
                             "        raise ValueError('exact failed')\n    lip_z ="))
    kw = args(project)
    assert run(param_preview(**kw))["draft"]
    assert "error" in run(param_preview(**kw, draft=False))
    assert "error" in run(param_apply(**kw, preview_id="wrong"))
    assert path.read_bytes() == original
    for name in ("param_preview", "param_apply"):
        assert OPS[name].isolate and not OPS[name].mcp and not OPS[name].cli


def test_measurement_removes_edit_limits(project):
    reply = run(param_set(str(project), "CASE_W", 60.5, source="штангенциркуль"))
    assert reply["provenance"] == "measured"
    assert ParamRegistry.load(project / "params/base.yaml")["CASE_W"].edit_range is None


def test_changed_part_invalidates_preview(project):
    path = project / "params/base.yaml"
    original = path.read_bytes()
    kw = args(project)
    preview = run(param_preview(**kw, draft=False))
    with (project / "parts/lid.py").open("a") as part:
        part.write("\n# external edit\n")
    assert "error" in run(param_apply(**kw, preview_id=preview["preview_id"]))
    assert path.read_bytes() == original
