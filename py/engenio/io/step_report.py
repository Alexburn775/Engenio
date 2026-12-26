"""Постраничный отчёт STEP. Кэшируем индексы пар, без тел и сеток."""
import hashlib
import json
import re
import time

from engenio.build.cache import BuildCache
from engenio.io.step_review import check_assembly, review_bodies

_CHUNK = 256
_MAX_ROWS = 1_000_000
_TTL = 24 * 3600
_KINDS = ("overlap", "error", "gap", "contact", "within")
_UNITS = {"overlap": "мм³", "within": "мм³", "gap": "мм", "contact": "мм", "error": None}


def _put(cache, obj):
    data = json.dumps(obj, separators=(",", ":"), allow_nan=False).encode()
    return cache.put_blob(data, "stepreport", kind="step-report")


def _read(cache, key):
    if not re.fullmatch("[0-9a-f]{64}", key):
        raise ValueError("Неверный идентификатор отчёта STEP.")
    data = cache.get_blob(key, "stepreport")
    if not data or hashlib.sha256(data).hexdigest() != key:
        raise ValueError("Отчёт недоступен. Повторите проверку сборки.")
    return json.loads(data)


def _calculate(cache, source, digest, names, clearance, tolerance, version):
    blocks = {k: [] for k in _KINDS}
    pending = {k: [] for k in _KINDS}
    stored = 0

    def flush(kind):
        if pending[kind]:
            blocks[kind].append(_put(cache, pending[kind]))
            pending[kind].clear()

    def emit(kind, first, second, value):
        nonlocal stored
        if stored >= _MAX_ROWS:
            raise ValueError(f"Более {_MAX_ROWS} строк. Уменьшите порог зазора или разделите сборку.")
        pending[kind].append([first, second, value])
        stored += 1
        if len(pending[kind]) == _CHUNK:
            flush(kind)

    stats = check_assembly(review_bodies(source, digest), names, clearance, tolerance, emit=emit)
    for kind in pending:
        flush(kind)
    stats.pop("pairs")
    return dict(version=version, created=time.time(), stats=stats, blocks=blocks)


def _page(cache, result, names, kinds, offset, limit):
    rows = []
    for kind in kinds:
        count = result["stats"]["counts"].get(kind, 0)
        if offset >= count:
            offset -= count
            continue
        while offset < count:
            block, pos = divmod(offset, _CHUNK)
            data = _read(cache, result["blocks"][kind][block])
            for i, j, value in data[pos:]:
                rows.append(dict(model=names[i], peer=names[j], kind=kind, value=value,
                                 unit=_UNITS[kind]))
                if len(rows) == limit:
                    return rows
            offset = (block + 1) * _CHUNK
        offset = 0
    return rows


def assembly_page(root, source, digest, assembly, names, clearance, tolerance,
                  report_id, offset, limit, kind):
    if offset < 0 or not 1 <= limit <= 100 or kind not in ("all", *_KINDS):
        raise ValueError("Проверьте фильтр, offset и размер страницы (1–100).")
    if offset and not report_id:
        raise ValueError("Для продолжения передайте report_id первой страницы.")
    # Повторный импорт, переименование, другой проект или пороги меняют привязку.
    identity = ["step-review-v1", str(root), digest, assembly, sorted(names.items()),
                float(clearance), float(tolerance)]
    version = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    with BuildCache(root / ".engenio" / "cache") as cache:
        if report_id:
            result = _read(cache, report_id)
            if (not isinstance(result, dict) or result.get("version") != version
                    or time.time() - result["created"] > _TTL):
                raise ValueError("Отчёт устарел или условия изменились. Повторите проверку.")
        else:
            result = _calculate(cache, source, digest, names, clearance, tolerance, version)
            report_id = _put(cache, result)
        stats = result["stats"]
        counts = stats["counts"]
        kinds = _KINDS if kind == "all" else (kind,)
        matched = sum(counts.get(k, 0) for k in kinds)
        if offset and offset >= matched:
            raise ValueError("Страница за пределами отчёта.")
        rows = _page(cache, result, names, kinds, offset, limit)
    end = offset + len(rows)
    return dict(stats, scope="step_source_positions", clearance_mm=clearance, report_id=report_id,
                complete=counts["error"] == 0, matched=matched, kind=kind, offset=offset,
                next_offset=end if end < matched else None, pairs=rows,
                report=f"Исходный STEP. Пересечений {counts['overlap']}, касаний {counts['contact']}, "
                       f"зазоров до {clearance:g} мм включительно {counts['gap']}, "
                       f"в допуске {counts.get('within', 0)}, ошибок {counts['error']}. "
                       f"По фильтру {matched}, на странице {len(rows)}. Для подробностей используйте --json.")
