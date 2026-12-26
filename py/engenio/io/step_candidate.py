"""Сравнение одного экземпляра исходной STEP-сборки с проверенным вариантом."""
import hashlib
import json
import math
import time
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np

from engenio.io.step import _body_relation, face_page, inspect_body
from engenio.io.step_report import _put, _read, _TTL
from engenio.io.step_review import review_bodies


def build_variant(body, params, output):
    """Единственный путь построения для просмотра, сравнения и записи."""
    from engenio.io.step_resize import move_holes, resize_hole, resize_holes

    action, _, _, face, diameter, wall, point, depth = params
    if action == "move":
        saved, stats = move_holes(body, face, point, output, wall)
    elif action == "batch":
        saved, stats = resize_holes(body, face, diameter, output, wall)
    else:
        saved, stats = resize_hole(body, face, diameter, output, wall,
                                   action=action, point=point, depth_mm=depth)
    data = json.dumps(inspect_body(saved), allow_nan=False, separators=(",", ":")).encode()
    token = _fingerprint(params, data)
    return saved, stats, data, token


def _fingerprint(params, data):
    return hashlib.sha256(json.dumps(params).encode() + data).hexdigest()


def _identity(root, assembly, names):
    return hashlib.sha256(json.dumps([str(root), assembly, sorted(names.items())]).encode()).hexdigest()


def remember(cache, root, assembly, names, params, token):
    # Запоминаем только параметры и отпечаток. Не сохраняем редактируемое тело.
    return _put(cache, dict(schema="variant-1", created=time.time(), params=params, token=token,
                            identity=_identity(root, assembly, names)))


def _cached(cache, key, schema, identity):
    item = _read(cache, key)
    if (not isinstance(item, dict) or item.get("schema") != schema
            or item.get("identity") != identity or time.time() - item["created"] > _TTL):
        raise ValueError("Состав сборки или условия изменились. Повторите предпросмотр.")
    return item


def _measure(body, other):
    try:
        relation = _body_relation(body, other)
        kind, value = relation["kind"], relation["value"]
        if not math.isfinite(value) or value < 0:
            raise ValueError
        return dict(kind=kind, value=value, unit="мм³" if kind == "overlap" else "мм")
    except Exception:
        return dict(kind="error", value=None, unit=None)


def _change(before, after):
    a, b = before["kind"], after["kind"]
    if "error" in (a, b):
        return "error"
    if a == "overlap":
        return "remaining" if b == "overlap" else "resolved"
    if b == "overlap":
        return "new"
    if a == "gap" and b == "contact":
        return "new_contact"
    return "other"


def _offset(body, face, peer):
    """Только однозначная пара цилиндрических поверхностей с параллельными осями."""
    if face is None:
        return None
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Cylinder
    from OCP.Precision import Precision
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopoDS import TopoDS
    from engenio.io.step_holes import _faces, inner_cylinder

    hole = face_page(body, None, face, 1)["items"][0]
    if hole["kind"] != "Внутренний цилиндр":
        return None
    outer = None
    for other in _faces(peer, TopAbs_FACE, TopoDS.Face_s):
        surface = BRepAdaptor_Surface(other)
        if surface.GetType() != GeomAbs_Cylinder:
            continue
        cylinder = surface.Cylinder()
        if inner_cylinder(other, cylinder):
            continue
        if outer is None:
            outer = cylinder
            continue
        # STEP может делить одну поверхность вала на несколько граней.
        # У ступенчатого вала или разных осей выбор сопряжения неоднозначен.
        tol = Precision.Confusion_s()
        reference, current = outer.Axis(), cylinder.Axis()
        if reference.Direction().Dot(current.Direction()) < 0:
            current.Reverse()
        if (abs(outer.Radius() - cylinder.Radius()) > tol
                or not reference.IsCoaxial(current, Precision.Angular_s(), tol)):
            return None
    axis = hole["axis"]
    if outer is None or np.linalg.norm(np.cross(axis, outer.Axis().Direction().Coord())) > 1e-10:
        return None
    delta = np.subtract(hole["axis_point"], outer.Location().Coord())
    return float(np.linalg.norm(np.cross(delta, axis)))


def _axes(before, after, peer, params, stats):
    action, _, _, face, *_ = params
    if isinstance(face, list):
        if len(face) != 1:
            return None, None
        face = face[0]
    old = None if action == "add" else face
    new = None if action == "remove" else (stats.get("result_faces") or [stats["result_face"]])[0]
    try:
        return _offset(before, old, peer), _offset(after, new, peer)
    except Exception:
        return None, None


def _assessment(after, counts, minimum, maximum, offset, eps):
    if counts["error"]:
        return "incomplete"
    if counts["new"] or counts["remaining"]:
        return "conflict"
    margins = []
    if minimum is not None:
        margins.append(after["value"] - minimum)
    if maximum is not None and offset is not None:
        margins.append(maximum - offset)
    if any(v < -eps for v in margins):
        return "outside"
    if maximum is not None and offset is None:
        return "axis_unknown"
    if any(abs(v) <= eps for v in margins):
        return "boundary"
    if minimum is None or counts["new_contact"]:
        return "review"
    return "within_limits"


def _compare(bodies, index, changed, names, target, params, stats, minimum, maximum):
    from OCP.Precision import Precision

    before_axis, after_axis = _axes(bodies[index], changed, bodies[target], params, stats)
    kinds = ("error", "new", "remaining", "new_contact", "resolved", "other")
    counts = dict.fromkeys(kinds, 0)
    rows = []
    for i, body in enumerate(bodies):
        if i == index:
            continue
        before = _measure(bodies[index], body)
        after = _measure(changed, body)
        change = _change(before, after)
        counts[change] += 1
        row = dict(peer=names[i], before=before, after=after, change=change)
        if i == target:
            pair = row
        else:
            rows.append(row)
    rows.sort(key=lambda r: kinds.index(r["change"]))
    eps = Precision.Confusion_s()
    assessment = _assessment(pair["after"], counts, minimum, maximum, after_axis, eps)
    return dict(model=names[index], target=pair, counts=counts, total=len(bodies) - 1,
                scope="step_source_positions", complete=not counts["error"],
                before_axis_offset_mm=before_axis, axis_offset_mm=after_axis,
                min_clearance_mm=minimum, max_axis_offset_mm=maximum, boundary_band_mm=eps,
                assessment=assessment, saved=False,
                can_confirm=assessment in ("within_limits", "boundary", "review")), rows


def compare_page(cache, root, assembly, names, source, digest, index, model, peer,
                 candidate_id, minimum, maximum, comparison_id, offset, limit):
    for value in (minimum, maximum):
        if value is not None and (not math.isfinite(value) or value < 0):
            raise ValueError("Пределы должны быть конечными и неотрицательными.")
    if not 1 <= limit <= 50 or offset < 0 or (offset and not comparison_id):
        raise ValueError("Нужны limit от 1 до 50 и comparison_id для продолжения.")
    if peer == model or peer not in names.values() or names.get(index) != model:
        raise ValueError("Выберите другую деталь из той же STEP-сборки.")
    identity = _identity(root, assembly, names)
    manifest = _cached(cache, candidate_id, "variant-1", identity)
    params = manifest["params"]
    if params[1:3] != [model, f"{digest}:{index}"]:
        raise ValueError("Другая версия или экземпляр детали. Повторите предпросмотр.")
    key = [candidate_id, peer, minimum, maximum]
    if comparison_id:
        result = _cached(cache, comparison_id, "comparison-2", key)
    else:
        bodies = review_bodies(source, digest)
        if set(names) != set(range(len(bodies))):
            raise ValueError("Состав сборки неполный. Повторите импорт.")
        with NamedTemporaryFile(suffix=".step", delete=False) as temp:
            path = Path(temp.name)
        try:
            changed, stats, _, token = build_variant(bodies[index], params, path)
        finally:
            path.unlink(missing_ok=True)
        if token != manifest["token"]:
            raise ValueError("Геометрия не совпала. Повторите предпросмотр.")
        target = next(i for i, name in names.items() if name == peer)
        summary, rows = _compare(bodies, index, changed, names, target, params, stats, minimum, maximum)
        summary.update(revision=params[2], candidate_id=candidate_id, assembly_id=assembly)
        chunks = [_put(cache, rows[i:i+100]) for i in range(0, len(rows), 100)]
        result = dict(schema="comparison-2", identity=key, created=time.time(), summary=summary, chunks=chunks)
        comparison_id = _put(cache, result)

    return _page(cache, result, comparison_id, offset, limit)


def _page(cache, result, comparison_id, offset, limit):
    summary = result["summary"]
    total = summary["total"] - 1
    if offset and offset >= total:
        raise ValueError("Страница за пределами сравнения.")
    end = min(offset + limit, total)
    rows = []
    for i in range(offset // 100, (end + 99) // 100):
        block = _read(cache, result["chunks"][i])
        rows.extend(block[max(0, offset - i*100):end - i*100])
    target, counts = summary["target"], summary["counts"]
    model, peer = summary["model"], target["peer"]

    def describe(data):
        if data["kind"] == "error":
            return "не измерено"
        label = {"gap": "зазор", "contact": "касание", "overlap": "пересечение"}[data["kind"]]
        return f"{label} {data['value']:.9g} {data['unit']}"

    verdict = dict(incomplete="Расчёт неполный", conflict="Есть пересечения", outside="Предел нарушен",
                   axis_unknown="Оси не определены", boundary="На границе", review="Нужна оценка конструктора",
                   within_limits="Заданные пределы соблюдены")[summary["assessment"]]
    return dict(summary, comparison_id=comparison_id, neighbors=rows, offset=offset,
                next_offset=end if end < total else None,
                report=f"{model} ↔ {peer}. {describe(target['before'])} → {describe(target['after'])}. "
                       f"{verdict}. Новых пересечений {counts['new']}, осталось {counts['remaining']}, "
                       f"устранено {counts['resolved']}, ошибок {counts['error']}. Копия не создана. "
                       f"Код сравнения для окна Engenio — {comparison_id}")


def reviewed(cache, root, assembly, names, digest, index, model, comparison_id):
    """Связать отчёт с актуальным проектом, экземпляром и параметрами предпросмотра."""
    item = _read(cache, comparison_id)
    if not isinstance(item, dict) or item.get("schema") != "comparison-2":
        raise ValueError("Нужен новый отчёт сравнения.")
    summary = item["summary"]
    key = [summary["candidate_id"], summary["target"]["peer"], summary["min_clearance_mm"],
           summary["max_axis_offset_mm"]]
    result = _cached(cache, comparison_id, "comparison-2", key)
    manifest = _cached(cache, key[0], "variant-1", _identity(root, assembly, names))
    if (manifest["params"][1:3] != [model, f"{digest}:{index}"]
            or summary["model"] != model or summary["assembly_id"] != assembly
            or summary["revision"] != manifest["params"][2] or names.get(index) != model
            or key[1] == model or key[1] not in names.values()):
        raise ValueError("Другая версия или экземпляр детали. Повторите сравнение.")
    return manifest, result


def open_review(cache, source, digest, index, manifest, result, comparison_id):
    bodies = review_bodies(source, digest)
    params = manifest["params"]
    with NamedTemporaryFile(suffix=".step", delete=False) as temp:
        path = Path(temp.name)
    try:
        _, stats, data, token = build_variant(bodies[index], params, path)
    finally:
        path.unlink(missing_ok=True)
    if token != manifest["token"]:
        raise ValueError("Вариант изменился. Повторите предпросмотр.")
    page = _page(cache, result, comparison_id, 0, 10)
    blob = cache.put_blob(data, "json", kind="step-inspect")
    return dict(stats, model=params[1], revision=params[2], faces=params[3], point=params[6],
                candidate_id=page["candidate_id"], comparison=page, url=f"/obj/{blob}.json")


def verify_saved(cache, path, bodies, index, names, manifest, result, stats):
    """Проверить заново именно тот файл, который попадёт в каталог копии."""
    from engenio.io.step import _components

    parts = _components(path)
    if len(parts) != 1:
        raise ValueError("Копия должна содержать одно тело.")
    changed = parts[0][0]
    params = manifest["params"]
    data = json.dumps(inspect_body(changed), allow_nan=False, separators=(",", ":")).encode()
    if _fingerprint(params, data) != manifest["token"]:
        raise ValueError("Копия отличается от предпросмотра.")
    old = result["summary"]
    target = next(i for i, name in names.items() if name == old["target"]["peer"])
    summary, rows = _compare(bodies, index, changed, names, target, params, stats,
                             old["min_clearance_mm"], old["max_axis_offset_mm"])
    summary.update(revision=params[2], candidate_id=old["candidate_id"], assembly_id=old["assembly_id"])
    if (not summary["can_confirm"] or summary != old
            or len(result["chunks"]) != (len(rows) + 99) // 100
            or any(_read(cache, key) != rows[i*100:i*100+100] for i, key in enumerate(result["chunks"]))):
        raise ValueError("Результат проверки изменился. Повторите сравнение.")
    return rows
