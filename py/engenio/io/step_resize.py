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


def _wall_distance(body, row):
    """Кратчайшее расстояние от стенки отверстия до несмежных граней."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.TopAbs import TopAbs_FACE, TopAbs_EDGE
    from OCP.TopoDS import TopoDS, TopoDS_Compound
    from engenio.io.step_holes import _faces

    faces = list(_faces(body, TopAbs_FACE, TopoDS.Face_s))
    walls = [faces[i] for i in row["face_indices"]]
    edges = [e for wall in walls for e in _faces(wall, TopAbs_EDGE, TopoDS.Edge_s)]
    builder = BRep_Builder()
    others = TopoDS_Compound()
    builder.MakeCompound(others)
    for i, f in enumerate(faces):
        if i in row["face_indices"]:
            continue
        if any(e.IsSame(rim) for e in _faces(f, TopAbs_EDGE, TopoDS.Edge_s) for rim in edges):
            continue
        builder.Add(others, f)
    distances = []
    for wall in walls:
        dist = BRepExtrema_DistShapeShape(wall, others)
        if not dist.IsDone() or not dist.NbSolution() or not math.isfinite(dist.Value()):
            raise ValueError("Не удалось проверить расстояние до соседних поверхностей.")
        distances.append(dist.Value())
    return min(distances)


def resize_hole(body, face_index, diameter, output, min_wall_mm=0.5):
    """Записать STEP и проверить именно повторно прочитанное тело."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer

    if not math.isfinite(min_wall_mm) or min_wall_mm < 0:
        raise ValueError("Минимальная стенка должна быть неотрицательной.")
    hole = next((h for h in _through(body) if face_index in h["face_indices"]), None)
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
    def surface_count(shape):
        # SimplifyResult может склеить соседние плоские грани П-профиля
        # и половины цилиндра. Сравниваем оба тела после одинаковой обработки.
        from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain

        merge = ShapeUpgrade_UnifySameDomain(shape, True, True, False)
        merge.SetSafeInputMode(True)
        merge.Build()
        unified = merge.Shape()
        if unified.IsNull() or not BRepCheck_Analyzer(unified).IsValid():
            raise ValueError("Невозможно сопоставить грани после изменения.")
        return count(unified, TopAbs_FACE)

    if (not math.isclose(actual, delta, rel_tol=1e-6, abs_tol=min(1e-7, abs(delta) * 1e-4))
            or surface_count(body) != surface_count(saved)):
        raise ValueError("Изменение затрагивает край детали или соседние элементы.")

    def near(a, b):
        return np.linalg.norm(np.subtract(a, b)) <= 1e-6

    for row in _through(saved):
        x, y = row["axis_start_mm"], row["axis_end_mm"]
        if (abs(row["diameter_mm"] - diameter) < 1e-6 and
                ((near(x, start) and near(y, end)) or (near(x, end) and near(y, start)))):
            wall = _wall_distance(saved, row)
            if wall + 1e-7 < min_wall_mm:
                raise ValueError(f"До соседней поверхности {wall:.6g} мм, минимум {min_wall_mm:g} мм.")
            return saved, dict(wall_mm=wall, min_wall_mm=min_wall_mm, old_mm=old, new_mm=diameter, depth_mm=depth,
                               volume_change_mm3=actual, result_face=row["face_index"])
    raise ValueError("Не удалось подтвердить диаметр, ось и глубину после записи STEP.")
