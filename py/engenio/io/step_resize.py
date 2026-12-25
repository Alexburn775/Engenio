"""Изменение одного простого сквозного отверстия на копии тела STEP."""
import math

import numpy as np

from engenio.io.step import _components
from engenio.io.step_holes import find_holes


def _through(body):
    offset = 0
    while offset is not None:
        page = find_holes(body, offset, 100)
        yield from (row for row in page["items"] if row["kind"] == "through")
        offset = page["next_offset"]


def _volume(shape):
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props, True)
    return props.Mass()


def resize_hole(body, face_index, diameter, output):
    """Записать STEP и проверить именно повторно прочитанное тело."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer

    hole = next((h for h in _through(body) if h["face_index"] == face_index), None)
    if hole is None:
        raise ValueError("Выберите простое сквозное отверстие без фасок и ступеней.")
    old = hole["diameter_mm"]
    if not math.isfinite(diameter) or diameter <= 0 or abs(diameter - old) < 1e-6:
        raise ValueError("Укажите другой положительный диаметр в мм.")
    start, end = hole["axis_start_mm"], hole["axis_end_mm"]
    axis = gp_Ax2(gp_Pnt(*start), gp_Dir(*hole["axis"]))
    depth = hole["depth_mm"]

    def cylinder(d):
        return BRepPrimAPI_MakeCylinder(axis, d / 2, depth).Shape()

    def boolean(operation, a, b):
        result = operation(a, b)
        if not result.IsDone():
            raise ValueError("Не удалось изменить тело.")
        result.SimplifyResult()
        shape = result.Shape()
        if shape.IsNull() or not BRepCheck_Analyzer(shape).IsValid():
            raise ValueError("После изменения получена некорректная геометрия.")
        return shape

    if diameter < old:
        sleeve = boolean(BRepAlgoAPI_Cut, cylinder(old), cylinder(diameter))
        changed = boolean(BRepAlgoAPI_Fuse, body, sleeve)
    else:
        changed = boolean(BRepAlgoAPI_Cut, body, cylinder(diameter))

    def count(shape, kind):
        it = TopExp_Explorer(shape, kind)
        n = 0
        while it.More():
            n += 1
            it.Next()
        return n

    if count(changed, TopAbs_SOLID) != 1:
        raise ValueError("Изменение разделяет деталь.")
    writer = STEPControl_Writer()
    if (writer.Transfer(changed, STEPControl_AsIs) != IFSelect_RetDone
            or writer.Write(str(output)) != IFSelect_RetDone):
        raise ValueError("Не удалось записать STEP.")
    parts = _components(output)
    if len(parts) != 1:
        raise ValueError("Ожидалось одно тело STEP.")
    saved = parts[0][0]
    delta = math.pi * (old ** 2 - diameter ** 2) * depth / 4
    actual = _volume(saved) - _volume(body)
    if (not math.isclose(actual, delta, rel_tol=1e-6, abs_tol=min(1e-7, abs(delta) * 1e-4))
            or count(body, TopAbs_FACE) != count(saved, TopAbs_FACE)):
        raise ValueError("Изменение затрагивает край детали или соседние элементы.")

    def near(a, b):
        return np.linalg.norm(np.subtract(a, b)) <= 1e-6

    for row in _through(saved):
        x, y = row["axis_start_mm"], row["axis_end_mm"]
        if (abs(row["diameter_mm"] - diameter) < 1e-6 and
                ((near(x, start) and near(y, end)) or (near(x, end) and near(y, start)))):
            return saved, dict(old_mm=old, new_mm=diameter, depth_mm=depth,
                               volume_change_mm3=actual, result_face=row["face_index"])
    raise ValueError("Не удалось подтвердить диаметр, ось и глубину после записи STEP.")
