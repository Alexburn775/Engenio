"""Создание, изменение и удаление отверстий на копии тела STEP."""
import math

import numpy as np

from engenio.io.step import _components
from engenio.io.step_holes import find_holes


def _holes(body):
    offset = 0
    while offset is not None:
        page = find_holes(body, offset, 100)
        yield from (row for row in page["items"] if row["kind"] in ("through", "blind"))
        offset = page["next_offset"]


def _volume(shape):
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props, True)
    return props.Mass()


def _wall_distance(body, row, floor=None):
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
    if floor is not None:
        walls.append(floor)
    distances = []
    for wall in walls:
        dist = BRepExtrema_DistShapeShape(wall, others)
        if not dist.IsDone() or not dist.NbSolution() or not math.isfinite(dist.Value()):
            raise ValueError("Не удалось проверить расстояние до соседних поверхностей.")
        distances.append(dist.Value())
    return min(distances)


def _planes(body):
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane
    from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
    from OCP.TopoDS import TopoDS
    from engenio.io.step_holes import _faces

    for i, face in enumerate(_faces(body, TopAbs_FACE, TopoDS.Face_s)):
        surface = BRepAdaptor_Surface(face)
        if surface.GetType() == GeomAbs_Plane:
            plane = surface.Plane()
            normal = np.array(plane.Axis().Direction().Coord())
            if (face.Orientation() == TopAbs_REVERSED) == plane.Position().Direct():
                normal *= -1
            yield i, face, plane, normal


def drill_faces(body, offset, limit):
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.TopAbs import TopAbs_IN

    if offset < 0 or not 1 <= limit <= 100:
        raise ValueError("Укажите offset от 0 и limit от 1 до 100.")
    rows = []
    for i, face, _, normal in _planes(body):
        if i < offset:
            continue
        if len(rows) == limit:
            return dict(items=rows, next_offset=i)
        props = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, props)
        center = props.CentreOfMass()
        rows.append(dict(face_index=i, outward=normal.tolist(), centroid_mm=center.Coord(),
                         area_mm2=props.Mass(), centroid_inside=(
                             BRepClass_FaceClassifier(face, center, 1e-7).State() == TopAbs_IN)))
    return dict(items=rows, next_offset=None)


def _entry(body, index, point, requested):
    """Первая стенка по внутренней нормали. Не продлеваем рез через полость."""
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
    from OCP.TopAbs import TopAbs_IN
    from OCP.gp import gp_Dir, gp_Lin, gp_Pnt

    if not all(math.isfinite(x) for x in (*point, requested)) or requested < 0:
        raise ValueError("Проверьте координаты и глубину.")
    item = next((p for p in _planes(body) if p[0] == index), None)
    if item is None:
        raise ValueError("Выберите плоскую грань.")
    _, face, plane, normal = item
    pos = np.array(point, dtype=float)
    shift = np.dot(pos - plane.Location().Coord(), normal)
    if abs(shift) > 1e-4:
        raise ValueError("Центр должен лежать на выбранной плоскости.")
    pos -= shift * normal
    center = gp_Pnt(*pos)
    if BRepClass_FaceClassifier(face, center, 1e-7).State() != TopAbs_IN:
        raise ValueError("Центр должен находиться внутри выбранной грани.")
    ray = IntCurvesFace_ShapeIntersector()
    ray.Load(body, 1e-7)
    ray.Perform(gp_Lin(center, gp_Dir(*(-normal))), -1e-6, 1e100)
    if not ray.IsDone():
        raise ValueError("Не удалось определить толщину стенки.")
    hits = sorted(ray.WParameter(i) for i in range(1, ray.NbPnt() + 1))
    if len(hits) < 2 or abs(hits[0]) > 1e-7 or hits[1] <= 1e-6:
        raise ValueError("Неоднозначная граница первой стенки.")
    if requested and requested >= hits[1] - 1e-6:
        raise ValueError("Глубина глухого отверстия должна быть меньше толщины первой стенки.")
    return pos.tolist(), (-normal).tolist(), requested or hits[1]


def _cap(body, point):
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.TopAbs import TopAbs_IN
    from OCP.gp import gp_Pnt

    p = gp_Pnt(*point)
    for i, face, plane, _ in _planes(body):
        if plane.Distance(p) < 1e-6 and BRepClass_FaceClassifier(face, p, 1e-7).State() == TopAbs_IN:
            return i, face
    return None


def resize_hole(body, face_index, diameter, output, min_wall_mm=0.5, *,
                action="resize", point=None, depth_mm=0.0):
    """Записать STEP и проверить именно повторно прочитанное тело."""
    if not math.isfinite(min_wall_mm) or min_wall_mm < 0:
        raise ValueError("Минимальная стенка должна быть неотрицательной.")
    if action not in ("add", "remove", "resize"):
        raise ValueError("Неизвестная операция.")
    if action != "remove" and (not math.isfinite(diameter) or diameter <= 1e-6):
        raise ValueError("Укажите положительный диаметр в мм.")
    if action == "add":
        start, direction, depth = _entry(body, face_index, point, depth_mm)
        end = (np.array(start) + np.array(direction) * depth).tolist()
        old = 0.
        kind = "blind" if depth_mm else "through"
    else:
        hole = next((h for h in _holes(body) if face_index in h["face_indices"]), None)
        if hole is None or (action == "resize" and hole["kind"] != "through"):
            raise ValueError("Для этой операции нужно подтверждённое простое отверстие.")
        kind = hole["kind"]
        old = hole["diameter_mm"]
        if action == "remove":
            diameter = 0.
        elif abs(diameter - old) < 1e-6:
            raise ValueError("Укажите другой диаметр.")
        start, end = hole["axis_start_mm"], hole["axis_end_mm"]
        direction, depth = hole["axis"], hole["depth_mm"]
    delta = math.pi * (old ** 2 - diameter ** 2) * depth / 4
    difference = {"add": 1, "remove": -1, "resize": 0}[action] * (2 if kind == "blind" else 1)
    changed = _change(body, start, direction, depth, old, diameter)
    saved, actual = _export(body, changed, output, delta, difference)

    def near(a, b):
        return np.linalg.norm(np.subtract(a, b)) <= 1e-6

    info = dict(action=action, kind=kind, old_mm=old, new_mm=diameter, depth_mm=depth,
                volume_change_mm3=actual, start_mm=start, end_mm=end)
    if action == "remove":
        caps = [c[0] for p in (start, end) if (c := _cap(saved, p)) is not None]
        if len(caps) != (2 if kind == "through" else 1):
            raise ValueError("Не удалось подтвердить восстановление поверхности.")
        return saved, dict(info, result_face=caps[0])

    for row in _holes(saved):
        if row["kind"] != kind:
            continue
        x, y = row["axis_start_mm"], row["axis_end_mm"]
        if (abs(row["diameter_mm"] - diameter) < 1e-6 and
                ((near(x, start) and near(y, end)) or (near(x, end) and near(y, start)))):
            cap = _cap(saved, end) if kind == "blind" else None
            if kind == "blind" and cap is None:
                raise ValueError("Дно отверстия не подтверждено.")
            wall = _wall_distance(saved, row, cap[1] if cap else None)
            if wall + 1e-7 < min_wall_mm:
                raise ValueError(f"До соседней поверхности {wall:.6g} мм, минимум {min_wall_mm:g} мм.")
            return saved, dict(info, wall_mm=wall, min_wall_mm=min_wall_mm, result_face=row["face_index"])
    raise ValueError("Не удалось подтвердить диаметр, ось и глубину после записи STEP.")


def _change(body, start, direction, depth, old, diameter):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    axis = gp_Ax2(gp_Pnt(*start), gp_Dir(*direction))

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

    if diameter == 0:
        changed = boolean(BRepAlgoAPI_Fuse, body, cylinder(old))
    elif diameter < old:
        sleeve = boolean(BRepAlgoAPI_Cut, cylinder(old), cylinder(diameter))
        changed = boolean(BRepAlgoAPI_Fuse, body, sleeve)
    else:
        changed = boolean(BRepAlgoAPI_Cut, body, cylinder(diameter))

    return changed


def _export(body, changed, output, delta, difference, *, abs_tol=None):
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer

    def count(shape, kind):
        it = TopExp_Explorer(shape, kind)
        n = 0
        while it.More():
            n += 1
            it.Next()
        return n

    if count(changed, TopAbs_SOLID) != 1:
        raise ValueError("Изменение разделяет деталь.")
    # Служебная статистика STEPControl в stdout нарушает JSON CLI и протокол MCP.
    from OCP.Message import Message, Message_Gravity, Message_PrinterOStream

    levels = [(printer, printer.GetTraceLevel()) for printer in Message.DefaultMessenger_s().Printers()
              if isinstance(printer, Message_PrinterOStream)
              and printer.GetTraceLevel() in (Message_Gravity.Message_Trace, Message_Gravity.Message_Info)]
    try:
        for printer, _ in levels:
            printer.SetTraceLevel(Message_Gravity.Message_Warning)
        writer = STEPControl_Writer()
        if (writer.Transfer(changed, STEPControl_AsIs) != IFSelect_RetDone
                or writer.Write(str(output)) != IFSelect_RetDone):
            raise ValueError("Не удалось записать STEP.")
    finally:
        for printer, level in levels:
            printer.SetTraceLevel(level)
    parts = _components(output)
    if len(parts) != 1:
        raise ValueError("Ожидалось одно тело STEP.")
    saved = parts[0][0]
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

    if abs_tol is None:
        abs_tol = min(1e-7, abs(delta) * 1e-4)
    if (not math.isclose(actual, delta, rel_tol=1e-6, abs_tol=abs_tol)
            or surface_count(body) + difference != surface_count(saved)):
        raise ValueError("Изменение затрагивает край детали или соседние элементы.")

    return saved, actual


def _selection(body, face_indices, min_wall_mm, minimum, diameter=None):
    if (not isinstance(face_indices, list) or not minimum <= len(face_indices) <= 100
            or any(type(i) is not int or i < 0 for i in face_indices)):
        raise ValueError(f"Выберите от {minimum} до 100 сквозных отверстий.")
    if diameter is not None and (not math.isfinite(diameter) or diameter <= 1e-6):
        raise ValueError("Укажите положительный диаметр в мм.")
    if not math.isfinite(min_wall_mm) or min_wall_mm < 0:
        raise ValueError("Минимальная стенка должна быть неотрицательной.")

    by_face = {i: row for row in _holes(body) for i in row["face_indices"]}
    chosen = {}
    seen = set()
    for i in face_indices:
        row = by_face.get(i)
        if not row or row["kind"] != "through":
            raise ValueError(f"Грань №{i+1} не относится к простому сквозному отверстию.")
        if row["face_index"] in seen:
            raise ValueError(f"Грань №{i+1} повторяет уже выбранное отверстие.")
        if diameter is not None and abs(row["diameter_mm"] - diameter) < 1e-6:
            raise ValueError(f"Грань №{i+1} уже имеет заданный диаметр.")
        seen.add(row["face_index"])
        chosen[i] = row

    return chosen


def _verify_holes(saved, chosen, min_wall_mm, *, diameter=None, offset=0):
    candidates = [r for r in _holes(saved) if r["kind"] == "through"]
    members, faces = [], []
    for i, row in chosen.items():
        target = row["diameter_mm"] if diameter is None else diameter
        ends = np.array([row["axis_start_mm"], row["axis_end_mm"]]) + offset
        matches = []
        for candidate in candidates:
            if abs(candidate["diameter_mm"] - target) >= 1e-6:
                continue
            points = np.array([candidate["axis_start_mm"], candidate["axis_end_mm"]])
            if any(np.linalg.norm(ends - pair, axis=1).max() <= 1e-6 for pair in (points, points[::-1])):
                matches.append(candidate)
        if len(matches) != 1 or matches[0]["face_index"] in faces:
            raise ValueError(f"Грань №{i+1}. Не удалось подтвердить диаметр, ось и глубину.")
        match = matches[0]
        wall = _wall_distance(saved, match)
        if wall + 1e-7 < min_wall_mm:
            raise ValueError(f"Грань №{i+1}. До соседней поверхности {wall:.6g} мм, минимум {min_wall_mm:g} мм.")
        faces.extend(match["face_indices"])
        members.append(dict(face_index=i, old_mm=row["diameter_mm"], depth_mm=row["depth_mm"],
                            result_face=match["face_index"], wall_mm=wall))
    return members, faces


def resize_holes(body, face_indices, diameter, output, min_wall_mm=0.5):
    """Индексы относятся к исходному телу. После записи сверяем оси по их концам."""
    chosen = _selection(body, face_indices, min_wall_mm, 2, diameter)
    # Сначала сузить большие отверстия, чтобы освободить материал для расширения соседних.
    changed = body
    deltas = []
    for i, row in sorted(chosen.items(), key=lambda pair: -pair[1]["diameter_mm"]):
        old, depth = row["diameter_mm"], row["depth_mm"]
        delta = math.pi * (old ** 2 - diameter ** 2) * depth / 4
        try:
            result = _change(changed, row["axis_start_mm"], row["axis"], depth, old, diameter)
            if not math.isclose(_volume(result) - _volume(changed), delta, rel_tol=1e-6,
                                abs_tol=min(1e-7, abs(delta) * 1e-4)):
                raise ValueError("Изменение затрагивает край или соседние элементы.")
        except ValueError as exc:
            raise ValueError(f"Грань №{i+1}. {exc}") from exc
        changed = result
        deltas.append(delta)

    saved, actual = _export(body, changed, output, math.fsum(deltas), 0, abs_tol=1e-7)
    members, faces = _verify_holes(saved, chosen, min_wall_mm, diameter=diameter)
    return saved, dict(action="batch", kind="through", count=len(members), members=members,
                       new_mm=diameter, result_faces=faces, min_wall_mm=min_wall_mm,
                       wall_mm=min(m["wall_mm"] for m in members), volume_change_mm3=actual)


def move_holes(body, face_indices, offset, output, min_wall_mm=0.5):
    """Перенести сквозные отверстия на один вектор в координатах STEP."""
    shift = np.asarray(offset, dtype=float)
    if shift.shape != (3,) or not np.isfinite(shift).all() or math.hypot(*shift) <= 1e-6:
        raise ValueError("Укажите ненулевое конечное смещение по X, Y, Z.")
    chosen = _selection(body, face_indices, min_wall_mm, 1)
    for i, row in chosen.items():
        if abs(np.dot(shift, row["axis"])) > 1e-7:
            raise ValueError(f"Грань №{i+1}. Смещение должно быть перпендикулярно оси отверстия.")

    # Новая позиция может перекрывать прежнюю позицию любого участника группы.
    # До сверления восстанавливаем материал во всех исходных отверстиях.
    changed = body
    for filling in (True, False):
        for i, row in chosen.items():
            start = row["axis_start_mm"]
            diameter, depth = row["diameter_mm"], row["depth_mm"]
            expected = math.pi * diameter ** 2 * depth / 4
            if not filling:
                start = (np.array(start) + shift).tolist()
                end = (np.array(row["axis_end_mm"]) + shift).tolist()
                if _cap(changed, start) is None or _cap(changed, end) is None:
                    raise ValueError(f"Грань №{i+1}. В новой позиции не подтверждены обе поверхности.")
                expected = -expected
            try:
                result = _change(changed, start, row["axis"], depth,
                                 diameter if filling else 0., 0. if filling else diameter)
                if not math.isclose(_volume(result) - _volume(changed), expected,
                                    rel_tol=1e-6, abs_tol=min(1e-7, abs(expected) * 1e-4)):
                    raise ValueError("Перемещение затрагивает край или соседние элементы.")
            except ValueError as exc:
                raise ValueError(f"Грань №{i+1}. {exc}") from exc
            changed = result

    saved, actual = _export(body, changed, output, 0., 0, abs_tol=1e-7)
    members, faces = _verify_holes(saved, chosen, min_wall_mm, offset=shift)
    return saved, dict(action="move", kind="through", count=len(members), members=members,
                       offset_mm=shift.tolist(), result_faces=faces, min_wall_mm=min_wall_mm,
                       wall_mm=min(m["wall_mm"] for m in members), volume_change_mm3=actual)
