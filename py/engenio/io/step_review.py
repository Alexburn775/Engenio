"""Проверка исходной сборки и кэш нескольких STEP для дочерних процессов."""
import hashlib
import io
import math
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

from engenio.io.step import _body_relation, _components

_directory = None
_MAX_BYTES = 64 * 1024 * 1024
_MAX_FILES = 8
_MAX_TOTAL = 128 * 1024 * 1024
_LIMIT = 500


@contextmanager
def cache_session():
    # fork наследует путь. Не читаем бинарную геометрию из каталога проекта.
    global _directory
    try:
        folder = tempfile.TemporaryDirectory(prefix="engenio-step-", ignore_cleanup_errors=True)
    except OSError:
        yield
        return
    previous = _directory
    with folder:
        _directory = Path(folder.name)
        try:
            yield
        finally:
            _directory = previous


def _restore(path, key):
    from OCP.BinTools import BinTools
    from OCP.TopoDS import TopoDS_Iterator, TopoDS_Shape

    with path.open("rb") as stream:
        if stream.read(32) != key:
            return None
        checksum = stream.read(32)
        size = os.fstat(stream.fileno()).st_size - 64
        if not 0 < size <= _MAX_BYTES:
            return None
        data = stream.read(size)
    if len(data) > _MAX_BYTES or hashlib.sha256(data).digest() != checksum:
        return None
    shape = TopoDS_Shape()
    BinTools.Read_s(shape, io.BytesIO(data))
    items = TopoDS_Iterator(shape)
    bodies = []
    while items.More():
        bodies.append(items.Value())
        items.Next()
    return bodies


def _save(path, key, bodies):
    from OCP.BinTools import BinTools
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    builder = BRep_Builder()
    shape = TopoDS_Compound()
    builder.MakeCompound(shape)
    for body in bodies:
        builder.Add(shape, body)
    buf = io.BytesIO()
    BinTools.Write_s(shape, buf)
    data = buf.getbuffer()
    if len(data) > _MAX_BYTES:
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(key + hashlib.sha256(data).digest())
            stream.write(data)
            stream.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def _evict(directory):
    """Частный каталог сессии. Параллельное вытеснение допустимо."""
    entries = []
    for path in directory.glob("*.brep"):
        try:
            st = path.stat()
        except FileNotFoundError:
            continue
        entries.append((st.st_mtime_ns, path, st.st_size))
    total = 0
    for i, (_, path, size) in enumerate(sorted(entries, reverse=True)):
        if i >= _MAX_FILES or total + size > _MAX_TOTAL:
            path.unlink(missing_ok=True)
        else:
            total += size


def review_bodies(source, digest):
    """Вызывается после проверки SHA-256 исходника, до триангуляции."""
    if _directory is None:
        return [item[0] for item in _components(source)]
    key = bytes.fromhex(digest)
    path = _directory / (key.hex() + ".brep")
    try:
        cached = _restore(path, key)
        if cached:
            os.utime(path, None)
            return cached
    except Exception:
        pass  # Повреждение кэша или несовместимый BinTools не мешают чтению STEP.
    bodies = [item[0] for item in _components(source)]
    if hashlib.sha256(source.read_bytes()).digest() != key:
        raise ValueError("Исходник STEP изменён во время чтения.")
    try:
        _save(path, key, bodies)
        _evict(_directory)
    except Exception:
        pass
    return bodies


def _candidates(bodies, margin):
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    boxes = []
    for i, body in enumerate(bodies):
        box = Bnd_Box()
        BRepBndLib.Add_s(body, box, False)
        if box.IsVoid() or box.IsOpen():
            raise ValueError("Не удалось определить границы компонента STEP.")
        boxes.append((*box.Get(), i))
    boxes.sort()
    for pos, (x, y, z, xx, yy, zz, i) in enumerate(boxes):
        for k in range(pos + 1, len(boxes)):
            a, b, c, _, e, f, j = boxes[k]
            if a > xx + margin:
                break
            if b <= yy + margin and y <= e + margin and c <= zz + margin and z <= f + margin:
                yield i, j


def check_assembly(bodies, names, clearance, tolerance_mm3=0.0, *, emit=None):
    from OCP.Precision import Precision

    if not math.isfinite(tolerance_mm3) or tolerance_mm3 < 0:
        raise ValueError("Допуск объёма должен быть конечным и неотрицательным.")
    if not math.isfinite(clearance) or clearance < 0:
        raise ValueError("Укажите конечный неотрицательный зазор в мм.")
    if len(bodies) < 2 or set(names) != set(range(len(bodies))):
        raise ValueError("Состав сборки неполный. Повторите импорт STEP.")
    counts = dict(overlap=0, error=0, gap=0, contact=0)
    if tolerance_mm3:
        counts["within"] = 0
    rows = {kind: [] for kind in counts}
    exact = 0
    for i, j in _candidates(bodies, clearance + Precision.Confusion_s()):
        exact += 1
        try:
            relation = _body_relation(bodies[i], bodies[j])
            kind, value = relation["kind"], relation["value"]
            if not math.isfinite(value):
                raise ValueError
        except Exception:
            kind, value = "error", None
        if kind == "gap" and value > clearance:
            continue
        if kind == "overlap" and value <= tolerance_mm3:
            kind = "within"
        counts[kind] += 1
        if emit is not None:
            emit(kind, i, j, value)
        elif len(rows[kind]) < _LIMIT:
            rows[kind].append(dict(model=names[i], peer=names[j], kind=kind, value=value))
    n = len(bodies)
    return dict(total=n * (n - 1) // 2, exact=exact, tolerance_mm3=tolerance_mm3, counts=counts,
                pairs=[row for group in rows.values() for row in group][:_LIMIT])
