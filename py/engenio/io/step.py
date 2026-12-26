"""Импорт деталей и сборок STEP. Размеры берём до триангуляции."""
from pathlib import Path
import math

import numpy as np


def read_step(path: str | Path):
    """Вернуть вершины в мм, треугольники и паспорт исходного тела."""
    try:
        from OCP.IFSelect import IFSelect_RetDone
        from OCP.STEPControl import STEPControl_Reader
        from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
        from OCP.TopExp import TopExp_Explorer
    except ImportError as exc:
        raise ValueError("Для STEP установите OpenCASCADE из корня Engenio: "
                         ".venv/bin/python -m pip install 'cadquery-ocp-novtk>=7.9,<8'") from exc

    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone:
        raise ValueError("Не удалось прочитать STEP. Проверьте формат файла.")
    reader.SetSystemLengthUnit(1.0)
    roots = reader.NbRootsForTransfer()
    if not roots or reader.TransferRoots() != roots:
        raise ValueError("Не удалось перенести все корневые объекты STEP.")
    shape = reader.OneShape()
    if shape.IsNull():
        raise ValueError("STEP не содержит геометрии.")
    solids = TopExp_Explorer(shape, TopAbs_SOLID)
    if not solids.More():
        raise ValueError("Нужно замкнутое тело STEP. Проверьте поверхности в исходной САПР.")
    body = solids.Current()
    solids.Next()
    if solids.More() or TopExp_Explorer(shape, TopAbs_FACE, TopAbs_SOLID).More():
        raise ValueError("Выберите отдельную деталь STEP с одним телом без дополнительных поверхностей.")
    return _body_data(body)


def _body_sizes(body):
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    bounds = Bnd_Box()
    BRepBndLib.AddOptimal_s(body, bounds, False, False)
    box = bounds.Get()
    sizes = [box[i + 3] - box[i] for i in range(3)]
    if not all(math.isfinite(x) and x > 0 for x in sizes):
        raise ValueError("Неверные габариты тела STEP.")
    return sizes


def _body_data(body, regions=None):
    from OCP.BRep import BRep_Tool
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepGProp import BRepGProp
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.GProp import GProp_GProps
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS
    from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
    from OCP.TopExp import TopExp_Explorer

    if not BRepCheck_Analyzer(body).IsValid():
        raise ValueError("Некорректное тело STEP. Исправьте его в исходной САПР.")

    sizes = _body_sizes(body)
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(body, props, True)
    volume = props.Mass()
    if not math.isfinite(volume) or volume <= 0:
        raise ValueError("Неверные габариты или объём тела STEP.")

    chord = 0.05
    mesher = BRepMesh_IncrementalMesh(body, chord, False, 0.25, False)
    if not mesher.IsDone():
        raise ValueError("Не удалось построить сетку STEP.")
    vertices, triangles = [], []
    faces = TopExp_Explorer(body, TopAbs_FACE)
    count = 0
    while faces.More():
        face = TopoDS.Face_s(faces.Current())
        location = TopLoc_Location()
        mesh = BRep_Tool.Triangulation_s(face, location)
        if mesh is None or not mesh.NbTriangles():
            raise ValueError("Одна из граней STEP не имеет сетки.")
        transform = location.Transformation()
        offset = len(vertices) - 1
        for i in range(1, mesh.NbNodes() + 1):
            vertices.append(mesh.Node(i).Transformed(transform).Coord())
        reverse = face.Orientation() == TopAbs_REVERSED
        for i in range(1, mesh.NbTriangles() + 1):
            a, b, c = mesh.Triangle(i).Get()
            if reverse:
                b, c = c, b
            triangles.append((offset + a, offset + b, offset + c))
        if regions is not None:
            regions.append(len(triangles))
        count += 1
        faces.Next()
    if not triangles:
        raise ValueError("В STEP нет граней для отображения.")
    return np.asarray(vertices), np.asarray(triangles), {
        "size_mm": sizes, "volume_mm3": volume, "faces": count, "deflection_mm": chord,
    }


def step_mesh(path):
    return _mesh(read_step(path))


def _mesh(data):
    import trimesh

    vertices, triangles, info = data
    mesh = trimesh.Trimesh(vertices=vertices, faces=triangles, process=True)
    mesh.metadata["engenio_step"] = info
    return mesh


def _components(path):
    """Имена и пути XCAF, тела в единой системе координат файла, мм."""
    try:
        from OCP.STEPCAFControl import STEPCAFControl_Reader
        from OCP.IFSelect import IFSelect_RetDone
        from OCP.TCollection import TCollection_ExtendedString
        from OCP.TDataStd import TDataStd_Name
        from OCP.TDF import TDF_Label, TDF_LabelSequence
        from OCP.TDocStd import TDocStd_Document
        from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
        from OCP.TopExp import TopExp_Explorer
        from OCP.TopLoc import TopLoc_Location
        from OCP.XCAFDoc import XCAFDoc_DocumentTool, XCAFDoc_ShapeTool as Tool
    except ImportError as exc:
        raise ValueError("Для STEP установите .venv/bin/python -m pip install "
                         "'cadquery-ocp-novtk>=7.9,<8'") from exc

    doc = TDocStd_Document(TCollection_ExtendedString("MDTV-XCAF"))
    reader = STEPCAFControl_Reader()
    reader.SetNameMode(True)
    if reader.ReadFile(str(path)) != IFSelect_RetDone:
        raise ValueError("Не удалось прочитать STEP.")
    reader.ChangeReader().SetSystemLengthUnit(1.0)
    if not reader.Transfer(doc):
        raise ValueError("Не удалось перенести геометрию STEP.")
    roots = TDF_LabelSequence()
    XCAFDoc_DocumentTool.ShapeTool_s(doc.Main()).GetFreeShapes(roots)
    result = []

    def name(label):
        attr = TDataStd_Name()
        if label.FindAttribute(TDataStd_Name.GetID_s(), attr):
            text = attr.Get().ToExtString().strip()
            if not text.isdecimal() and not text.startswith("Open CASCADE STEP translator"):
                return text[:128]
        return ""

    def walk(label, parent, groups, index):
        if len(groups) > 48:
            raise ValueError("Слишком глубокая вложенность STEP.")
        title = name(label)
        if Tool.IsReference_s(label):
            parent = parent.Multiplied(Tool.GetLocation_s(label))
            target = TDF_Label()
            if not Tool.GetReferredShape_s(label, target):
                raise ValueError("Не удалось разрешить ссылку STEP.")
            label = target
            title = title or name(label)
        if Tool.IsAssembly_s(label):
            children = TDF_LabelSequence()
            Tool.GetComponents_s(label, children)
            if not children.Length():
                raise ValueError("Пустой узел сборки STEP.")
            group = {"index": index, "name": title or f"Узел {index}"}
            for i in range(1, children.Length() + 1):
                walk(children.Value(i), parent, groups + [group], i)
            return
        shape = Tool.GetShape_s(label)
        if shape.IsNull() or TopExp_Explorer(shape, TopAbs_FACE, TopAbs_SOLID).More():
            raise ValueError("В сборке есть пустой компонент или незамкнутые поверхности.")
        solids = TopExp_Explorer(shape, TopAbs_SOLID)
        if not solids.More():
            raise ValueError("Компонент STEP не содержит твёрдых тел.")
        while solids.More():
            result.append((solids.Current().Moved(parent), groups, title or f"Тело {len(result) + 1}"))
            solids.Next()

    for i in range(1, roots.Length() + 1):
        walk(roots.Value(i), TopLoc_Location(), [], i)
    if not result:
        raise ValueError("В STEP нет тел.")
    return result


def _component_data(path):
    """Одна локальная сетка на повторяющееся тело в пределах одного импорта."""
    components = _components(path)
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopTools import TopTools_IndexedMapOfShape

    shapes = TopTools_IndexedMapOfShape()
    keys = []
    remaining = {}
    for body, _, _ in components:
        tr = body.Location().Transformation()
        # Для отражений и масштабирования сохраняем исходный путь OCCT.
        if tr.IsNegative() or tr.ScaleFactor() != 1.0:
            keys.append(None)
            continue
        # Карта OCCT различает тела по общей топологии, но игнорирует ориентацию.
        local = body.Located(TopLoc_Location())
        key = (shapes.Add(local), body.Orientation())
        keys.append(key)
        remaining[key] = remaining.get(key, 0) + 1

    cache = {}
    for (body, groups, title), key in zip(components, keys, strict=True):
        if key is None or (remaining[key] == 1 and key not in cache):
            vertices, triangles, info = _body_data(body)
        else:
            if key not in cache:
                cache[key] = _body_data(body.Located(TopLoc_Location()))
            points, indices, props = cache[key]
            tr = body.Location().Transformation()
            matrix = np.array([[tr.Value(i, j) for j in range(1, 5)] for i in range(1, 4)])
            vertices = points @ matrix[:, :3].T + matrix[:, 3]
            # Ремонт одной детали не должен затрагивать соседние экземпляры.
            triangles = indices.copy()
            # Точные габариты после поворота считаем по телу, а не по сетке.
            info = dict(props, size_mm=_body_sizes(body))
            remaining[key] -= 1
            if not remaining[key]:
                del cache[key]
        info.update(groups=groups, label=title)
        yield vertices, triangles, info


def read_components(path):
    return list(_component_data(path))


def component_meshes(path):
    return [_mesh(data) for data in _component_data(path)]


def _surface(face):
    """Параметры аналитической поверхности в координатах STEP."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepGProp import BRepGProp
    from OCP.GeomAbs import (GeomAbs_Plane, GeomAbs_Cylinder, GeomAbs_Cone,
                             GeomAbs_Sphere, GeomAbs_Torus)
    from OCP.GProp import GProp_GProps
    from engenio.io.step_holes import inner_cylinder

    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props)
    surface = BRepAdaptor_Surface(face)
    kind = surface.GetType()
    info = {"area": props.Mass(), "kind": "Поверхность"}
    if kind == GeomAbs_Plane:
        info.update(kind="Плоскость", normal=surface.Plane().Axis().Direction().Coord())
    elif kind == GeomAbs_Cylinder:
        cylinder = surface.Cylinder()
        inside = inner_cylinder(face, cylinder)
        info.update(kind="Внутренний цилиндр" if inside else "Наружный цилиндр",
                    radius=cylinder.Radius(), axis=cylinder.Axis().Direction().Coord(),
                    axis_point=cylinder.Location().Coord())
    elif kind == GeomAbs_Sphere:
        info.update(kind="Сфера", radius=surface.Sphere().Radius())
    elif kind == GeomAbs_Torus:
        torus = surface.Torus()
        info.update(kind="Тор", radius=torus.MinorRadius(), major=torus.MajorRadius())
    elif kind == GeomAbs_Cone:
        info.update(kind="Конус", cone=math.degrees(abs(surface.Cone().SemiAngle())) * 2)
    return info


def _body_relation(a, b):
    """Минимальный зазор, контакт в пределах точности OCCT или общий объём."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.Precision import Precision

    d = BRepExtrema_DistShapeShape(a, b)
    if not d.IsDone() or not d.NbSolution():
        raise ValueError("Не удалось определить зазор между телами.")
    if not d.InnerSolution() and d.Value() > Precision.Confusion_s():
        return {"kind": "gap", "value": d.Value(),
                "points": [d.PointOnShape1(1).Coord(), d.PointOnShape2(1).Coord()]}
    common = BRepAlgoAPI_Common(a, b)
    if not common.IsDone() or common.Shape().IsNull() or not BRepCheck_Analyzer(common.Shape()).IsValid():
        raise ValueError("Не удалось проверить общий объём тел.")
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(common.Shape(), props, True)
    volume = props.Mass()
    if not math.isfinite(volume) or volume < 0:
        raise ValueError("Некорректный объём пересечения.")
    if volume > 0:
        return {"kind": "overlap", "value": volume}
    if d.InnerSolution():
        raise ValueError("Не удалось подтвердить вложение тел.")
    return {"kind": "contact", "value": 0}


def face_page(body, peer, offset, limit):
    """Тот же порядок, что у inspect_body. Триангуляция не требуется."""
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    rows = []
    count = 0
    for owner, solid in enumerate([body] if peer is None else [body, peer]):
        it = TopExp_Explorer(solid, TopAbs_FACE)
        while it.More():
            if offset <= count < offset + limit:
                info = _surface(TopoDS.Face_s(it.Current()))
                rows.append(dict(info, face_index=count, owner="peer" if owner else "model"))
            count += 1
            it.Next()
    if offset and offset >= count:
        raise ValueError("Нет такой страницы граней.")
    end = offset + len(rows)
    return dict(items=rows, face_count=count, offset=offset, next_offset=end if end < count else None,
                units=dict(area="мм²", radius="мм", major="мм", axis_point="мм", cone="°"))


def inspect_body(body, first=-1, second=-1, peer=None):
    """Порядок граней в сетке и при повторном выборе совпадает для обоих тел."""
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    faces = []
    preview = first == second == -1
    data = {"vertices": [], "indices": [], "faces": []}
    for owner, solid in enumerate([body] if peer is None else [body, peer]):
        start = len(faces)
        it = TopExp_Explorer(solid, TopAbs_FACE)
        while it.More():
            faces.append(TopoDS.Face_s(it.Current()))
            it.Next()
        if preview:
            ends = []
            vertices, triangles, _ = _body_data(solid, ends)
            offset = len(data["indices"]) // 3
            data["indices"].extend((triangles + len(data["vertices"]) // 3).ravel().tolist())
            data["vertices"].extend(vertices.ravel().tolist())
            data["faces"].extend(dict(_surface(f), end=offset + end, owner=owner)
                                 for f, end in zip(faces[start:], ends, strict=True))
    if preview:
        if peer is not None:
            data["relation"] = _body_relation(body, peer)
        return data
    if not (0 <= first < len(faces) and 0 <= second < len(faces) and first != second):
        raise ValueError("Выберите две разные грани.")
    a, b = faces[first], faces[second]
    dist = BRepExtrema_DistShapeShape(a, b)
    if not dist.IsDone() or not dist.NbSolution():
        raise ValueError("Не удалось вычислить расстояние между гранями.")
    result = {"distance": dist.Value(), "points": [dist.PointOnShape1(1).Coord(),
                                                   dist.PointOnShape2(1).Coord()]}
    fa, fb = _surface(a), _surface(b)
    for key in ("normal", "axis"):
        if key in fa and key in fb:
            u, v = fa[key], fb[key]
            result["angle"] = math.degrees(math.atan2(float(np.linalg.norm(np.cross(u, v))),
                                                       abs(float(np.dot(u, v)))))
            if key == "axis" and result["angle"] <= 1e-8:
                delta = np.subtract(fa["axis_point"], fb["axis_point"])
                result["axis_offset"] = float(np.linalg.norm(np.cross(delta, u)))
            result["angle_kind"] = "плоскостями" if key == "normal" else "осями"
    return result
