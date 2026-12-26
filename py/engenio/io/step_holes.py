"""Консервативное распознавание простых цилиндрических отверстий STEP.

Индексы граней совпадают с inspect_body. Типы описывают только геометрию,
без предположений о резьбе, назначении или технологии производства.
"""
import math

import numpy as np


def inner_cylinder(face, cylinder):
    """Нормаль цилиндрической грани ориентирована к её оси."""
    from OCP.TopAbs import TopAbs_REVERSED

    return (face.Orientation() == TopAbs_REVERSED) == cylinder.Position().Direct()


def _faces(shape, kind, cast):
    from OCP.TopExp import TopExp_Explorer

    explorer = TopExp_Explorer(shape, kind)
    while explorer.More():
        yield cast(explorer.Current())
        explorer.Next()


def _classify(face, surface, cylinder, neighbors, intersector, tol):
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.BRepTools import BRepTools
    from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Cylinder, GeomAbs_Plane
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_IN, TopAbs_OUT
    from OCP.TopoDS import TopoDS
    from OCP.gp import gp_Lin, gp_Pnt

    lo, hi = surface.FirstVParameter(), surface.LastVParameter()
    radius = cylinder.Radius()
    origin = np.array(cylinder.Location().Coord())
    axis = np.array(cylinder.Axis().Direction().Coord())
    if tol * 100 >= min(radius, hi - lo):
        return "candidate", "large_tolerance"
    if abs(surface.LastUParameter() - surface.FirstUParameter() - math.tau) > 1e-7:
        return "candidate", "partial_cylinder"

    # Только два полных круглых края и шов. Пересечения, фаски, ступени,
    # составные цилиндры и другие сложные границы требуют отдельного анализа.
    ends = {}
    for edge in _faces(face, TopAbs_EDGE, TopoDS.Edge_s):
        if BRep_Tool.IsClosed_s(edge, face):
            continue
        curve = BRepAdaptor_Curve(edge)
        if (curve.GetType() != GeomAbs_Circle or
                abs(curve.LastParameter() - curve.FirstParameter() - math.tau) > 1e-7):
            return "candidate", "complex_boundary"
        circle = curve.Circle()
        center = np.array(circle.Location().Coord())
        pos = float(np.dot(center - origin, axis))
        end = min((lo, hi), key=lambda v: abs(pos - v))
        if (end in ends or abs(pos - end) > tol or abs(circle.Radius() - radius) > tol
                or np.linalg.norm(center - origin - end * axis) > tol
                or abs(abs(np.dot(circle.Axis().Direction().Coord(), axis)) - 1) > 1e-7):
            return "candidate", "complex_boundary"
        adjacent = [TopoDS.Face_s(f) for f in neighbors.FindFromKey(edge)
                    if not f.IsSame(face)]
        if len(adjacent) != 1:
            return "candidate", "complex_boundary"
        rim = adjacent[0]
        plane = BRepAdaptor_Surface(rim)
        if (plane.GetType() != GeomAbs_Plane or
                abs(abs(np.dot(plane.Plane().Axis().Direction().Coord(), axis)) - 1) > 1e-7):
            return "candidate", "complex_boundary"
        state = BRepClass_FaceClassifier(rim, gp_Pnt(*center), tol).State()
        if state not in (TopAbs_IN, TopAbs_OUT):
            return "candidate", "ambiguous_end"
        if state == TopAbs_OUT:
            # Стенка расточки может кончаться на кольцевой ступени. Её
            # внешний край не является выходом отверстия. У внутреннего
            # края ступени проверяем соседнюю соосную границу кольца.
            outer_wire = BRepTools.OuterWire_s(rim)
            if any(e.IsSame(edge) for e in _faces(outer_wire, TopAbs_EDGE, TopoDS.Edge_s)):
                return "candidate", "complex_boundary"
            for ring_edge in _faces(outer_wire, TopAbs_EDGE, TopoDS.Edge_s):
                ring = BRepAdaptor_Curve(ring_edge)
                if ring.GetType() != GeomAbs_Circle:
                    continue
                circle2 = ring.Circle()
                if (circle2.Radius() <= radius + tol or
                        circle2.Location().Distance(gp_Pnt(*center)) > tol or
                        abs(abs(np.dot(circle2.Axis().Direction().Coord(), axis)) - 1) > 1e-7):
                    continue
                side = [TopoDS.Face_s(f) for f in neighbors.FindFromKey(ring_edge)
                        if not f.IsSame(rim)]
                if len(side) != 1:
                    return "candidate", "complex_boundary"
                side_surface = BRepAdaptor_Surface(side[0])
                if (side_surface.GetType() != GeomAbs_Cylinder or
                        inner_cylinder(side[0], side_surface.Cylinder())):
                    return "candidate", "complex_boundary"
        ends[end] = state
    if set(ends) != {lo, hi}:
        return "candidate", "complex_boundary"

    # Проверяем только толщину этой стенки. За открытым торцом
    # через воздушный промежуток может находиться другая стенка.
    intersector.Perform(gp_Lin(cylinder.Axis()), lo - tol, hi + tol)
    if not intersector.IsDone():
        return "candidate", "axis_check_failed"
    hits = [intersector.WParameter(i) for i in range(1, intersector.NbPnt() + 1)]
    if not hits and ends[lo] == ends[hi] == TopAbs_OUT:
        return "through", None
    if ends[lo] == TopAbs_IN and ends[hi] == TopAbs_OUT:
        if any(abs(v - lo) <= tol for v in hits) and all(v <= lo + tol for v in hits):
            return "blind", None
    if ends[hi] == TopAbs_IN and ends[lo] == TopAbs_OUT:
        if any(abs(v - hi) <= tol for v in hits) and all(v >= hi - tol for v in hits):
            return "blind", None
    return "candidate", "ambiguous_end"


def _joined_body(body, faces, cylinders):
    """Объединяем только смежные грани на одной поверхности, сохраняя исходные ID."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.GeomAbs import GeomAbs_Cylinder
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopoDS import TopoDS

    original = [(f, [i]) for i, f in enumerate(faces)]
    if len(cylinders) < 2:
        return body, original
    # Для обычного массива независимых отверстий объединять нечего.
    from OCP.TopAbs import TopAbs_EDGE
    owners = {}
    if not any(owners.setdefault(hash(edge), i) != i for i in cylinders
               for edge in _faces(faces[i], TopAbs_EDGE, TopoDS.Edge_s)):
        return body, original
    try:
        merge = ShapeUpgrade_UnifySameDomain(body, True, True, False)
        merge.SetSafeInputMode(True)
        merge.Build()
        joined = merge.Shape()
        history = merge.History()
        if joined.IsNull() or not BRepCheck_Analyzer(joined).IsValid():
            return body, original
        mapped = {}
        for i in cylinders:
            targets = list(history.Modified(faces[i])) or [faces[i]]
            if len(targets) != 1:
                return body, original
            mapped.setdefault(hash(targets[0]), []).append((targets[0], i))
        if len(mapped) == len(cylinders):
            return body, original
        result = []
        for face in _faces(joined, TopAbs_FACE, TopoDS.Face_s):
            ids = [i for target, i in mapped.get(hash(face), []) if target.IsSame(face)]
            if ids:
                surf = BRepAdaptor_Surface(face)
                if surf.GetType() != GeomAbs_Cylinder or not inner_cylinder(face, surf.Cylinder()):
                    return body, original
                result.append((face, ids))
        if sorted(i for _, ids in result for i in ids) == cylinders:
            return joined, sorted(result, key=lambda pair: pair[1][0])
    except Exception:
        pass  # Без однозначной карты сохраняем исходные грани для ручного выбора.
    return body, original


def find_holes(body, offset=0, limit=50):
    """Страница внутренних цилиндров с подтверждёнными простыми отверстиями."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.Bnd import Bnd_Box
    from OCP.GeomAbs import GeomAbs_Cylinder
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.TopAbs import TopAbs_OUT
    from OCP.gp import gp_Pnt
    from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
    from OCP.Precision import Precision
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
    from OCP.TopoDS import TopoDS

    if offset < 0 or not 1 <= limit <= 100:
        raise ValueError("Нужны offset >= 0 и limit от 1 до 100.")
    if not BRepCheck_Analyzer(body).IsValid():
        raise ValueError("Исходное тело STEP некорректно. Распознавание невозможно.")
    box = Bnd_Box()
    BRepBndLib.Add_s(body, box, False)
    if box.IsVoid() or box.IsOpen():
        raise ValueError("Не удалось определить границы тела.")

    faces = list(_faces(body, TopAbs_FACE, TopoDS.Face_s))
    cylinders = []
    outer = 0
    for i, face in enumerate(faces):
        surf = BRepAdaptor_Surface(face)
        if surf.GetType() == GeomAbs_Cylinder:
            if inner_cylinder(face, surf.Cylinder()):
                cylinders.append(i)
            else:
                outer += 1
    body, groups = _joined_body(body, faces, cylinders)
    neighbors = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(body, TopAbs_EDGE, TopAbs_FACE, neighbors)
    intersector = IntCurvesFace_ShapeIntersector()
    intersector.Load(body, Precision.Confusion_s())
    classifier = BRepClass3d_SolidClassifier(body)

    items = []
    total = 0
    for face, ids in groups:
        index = ids[0]
        surface = BRepAdaptor_Surface(face)
        if surface.GetType() != GeomAbs_Cylinder:
            continue
        cylinder = surface.Cylinder()
        if not inner_cylinder(face, cylinder):
            continue
        total += 1
        if not offset < total <= offset + limit:
            continue
        origin = np.array(cylinder.Location().Coord())
        axis = np.array(cylinder.Axis().Direction().Coord())
        lo, hi = surface.FirstVParameter(), surface.LastVParameter()
        tol = max(Precision.Confusion_s(), BRep_Tool.Tolerance_s(face)) * 2
        try:
            kind, reason = _classify(face, surface, cylinder, neighbors, intersector, tol)
            if kind != "candidate":
                classifier.Perform(gp_Pnt(*(origin + (lo + hi) / 2 * axis)), tol)
                if classifier.State() != TopAbs_OUT:
                    kind, reason = "candidate", "ambiguous_end"
        except Exception:
            # Геометрия известна, но проверка не дала достаточных оснований
            # считать её отверстием. Не выдаём предположение за результат.
            kind, reason = "candidate", "check_failed"
        item = dict(face_index=index, face_indices=ids, kind=kind, diameter_mm=2 * cylinder.Radius(),
                    axis=axis.tolist(), axis_start_mm=(origin + lo * axis).tolist(),
                    axis_end_mm=(origin + hi * axis).tolist(), axial_span_mm=hi - lo)
        if kind != "candidate":
            item["depth_mm"] = hi - lo
        else:
            item["reason"] = reason
        items.append(item)
    return dict(face_count=len(faces), cylinder_groups=total, inner_cylinder_faces=len(cylinders), outer_cylinder_faces=outer,
                offset=offset, next_offset=offset + len(items) if offset + len(items) < total else None,
                items=items)
