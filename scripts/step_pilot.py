"""Создать отдельный проект для проверки STEP. Никогда не подтверждает правки."""
import argparse
import asyncio
import hashlib
import math
from pathlib import Path

from engenio.doc.scaffold import init_project
from engenio.tools import ops_models as ops

AS1 = "1bb1a0e55dc4a0169e329529eb520596690f8745077c1bdd2f9fa41fa5a2aa95"


def make_demo(path):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    def shaft(x):
        axis = gp_Ax2(gp_Pnt(x, 10, -1), gp_Dir(0, 0, 1))
        return BRepPrimAPI_MakeCylinder(axis, 3., 12.).Shape()

    plate = BRepAlgoAPI_Cut(BRepPrimAPI_MakeBox(30, 30, 10).Shape(), shaft(10)).Shape()
    writer = STEPControl_Writer()
    for body in (plate, shaft(10.25)):
        if writer.Transfer(body, STEPControl_AsIs) != IFSelect_RetDone:
            raise RuntimeError("Не удалось подготовить тело STEP.")
    if writer.Write(str(path)) != IFSelect_RetDone:
        raise RuntimeError("Не удалось записать исходную сборку.")


def call(operation):
    result = asyncio.run(operation)
    if "error" in result:
        raise RuntimeError(result["error"])
    return result


def near(value, expected):
    return value is not None and math.isclose(value, expected, abs_tol=1e-6, rel_tol=0.)


def check(project, model, peer, as1):
    holes = call(ops.step_holes(project, model))
    # В AS1 выбираем поперечное отверстие, не полагаясь на нумерацию граней.
    index = 0 if as1 else 2
    matches = [h for h in holes["items"] if h["kind"] == "through"
               and near(abs(h["axis"][index]), 1) and near(h["diameter_mm"], 10 if as1 else 6)]
    if len(matches) != 1:
        raise RuntimeError("Не удалось однозначно определить контрольное отверстие.")
    edit = project, model, holes["revision"], matches[0]["face_index"]
    cases = [(10.4, .2, 0., "within_limits")] if as1 else [
        (None, 0., 0., "outside"), (6.7, .1, .25, "boundary"), (8., .75, .25, "within_limits")]
    for diameter, gap, axis, verdict in cases:
        if diameter is None:
            preview = call(ops.step_move_holes(*edit[:3], [edit[3]], .25, 0., 0.))
            label = "Сдвиг +0,25 мм по X"
        else:
            preview = call(ops.step_resize_hole(*edit, diameter))
            label = f"Ø{diameter:g} мм"
        report = call(ops.step_compare_candidate(
            project, model, peer, preview["candidate_id"], min_clearance_mm=.1,
            max_axis_offset_mm=.1 if as1 else .3))
        before, after = report["target"]["before"], report["target"]["after"]
        if not (report["complete"] and report["total"] == (17 if as1 else 1)
                and report["assessment"] == verdict and not report["saved"]
                and report["can_confirm"] == (verdict != "outside")
                and before["kind"] == ("contact" if as1 else "overlap")
                and near(before["value"], 0. if as1 else 14.99565859124)
                and near(report["before_axis_offset_mm"], 0. if as1 else .25)
                and after["kind"] == ("gap" if gap else "contact")
                and near(after["value"], gap) and near(report["axis_offset_mm"], axis)):
            raise RuntimeError(f"{label}. Результат отличается от эталона. {report}")
        print(f"{label} · {verdict} · {report['report']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path, help="новый каталог проекта")
    parser.add_argument("--as1", type=Path, help="локальный файл as1-ac-214.stp из отчёта 10.5")
    parser.add_argument("--prepare-only", action="store_true", help="только импорт для испытания с ИИ")
    args = parser.parse_args()
    root = args.project.expanduser().absolute()
    if args.as1:
        data = args.as1.expanduser().read_bytes()
        if hashlib.sha256(data).hexdigest() != AS1:
            parser.error("Нужна точная версия AS1 из отчёта 10.5.")
    try:
        root.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        parser.error("Каталог уже существует. Выберите другое имя.")
    init_project(root)
    source = root / ("as1.step" if args.as1 else "pilot.step")
    if args.as1:
        source.write_bytes(data)
    else:
        make_demo(source)
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    result = call(ops.import_to_bed(str(root), str(source), name=None if args.as1 else "pilot",
                                    repair_level="none"))
    names = [part["model"] for part in result["parts"]]
    if len(names) != (18 if args.as1 else 2):
        raise RuntimeError(f"Изменился состав сборки. Получены {names}")
    model, peer = ("L-BRACKET_1", "ROD_1") if args.as1 else ("pilot-1", "pilot-2")
    print(f"Проект {root} · Тел в сборке — {len(names)} · {model} ↔ {peer}")
    base = root / "imported"
    original = base / "step.sources" / f"{digest}.step"
    if not args.prepare_only:
        check(str(root), model, peer, bool(args.as1))
    if (hashlib.sha256(original.read_bytes()).hexdigest() != digest
            or set(p.name for p in base.iterdir()) != {"step.sources", *names}):
        raise RuntimeError("Содержимое каталога импортированных моделей не совпало с исходным.")


if __name__ == "__main__":
    main()
