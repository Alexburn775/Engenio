"""Чужие модели и шрифты: диагностика, импорт, ремонт.

Часть операций Engenio (`tools/ops.py` — их общий вход: оттуда строятся
MCP-инструменты и команды CLI). Соглашение то же: операция возвращает
словарь, `report` — текст для человека, об ошибке — ключ `error`.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Any, Literal

from engenio.tools.ops_base import (
    Project,
    _err,
    _guard,
    clear_project_cache,
    open_project,
    project_root_only,
)
from engenio.tools.registry import Arg, op


# ------------------------------------------------------------------ чужие меши
#: Запас памяти операций над чужим мешем, сверх того, что занял родитель.
#: Умолчанию воркера (1 ГБ) хватает скрипту детали, но не файлу: замерено, что
#: чтение, сборка сетки и диагноз модели в 1.48 млн треугольников занимают около
#: 1.6 ГБ адресного пространства — примерно 1.1 КБ на треугольник. 4 ГБ — это
#: около 3.5 млн: с запасом больше самой тяжёлой модели корпуса (1.27 млн), и
#: всё ещё предел, а не вся память машины.
FOREIGN_MESH_HEADROOM_MB = 4096


@op("mesh_diagnose", cli_name="diagnose", group="меши",
    isolate=True, memory_headroom_mb=FOREIGN_MESH_HEADROOM_MB,
    title="Диагностика меша",
    summary=("Померить файл меша: габариты, объём, замкнутость, тела, запаянные "
             "полости, дыры и неманифольдные рёбра. Делать это до любой работы "
             "с чужой моделью."))
async def mesh_diagnose(
    path: Annotated[str, Arg(help="файл STEP/STP/STL/3MF/OBJ/PLY", metavar="ФАЙЛ")],
) -> dict[str, Any]:
    from engenio.geom.repair import diagnose, load_mesh

    def run():
        d = diagnose(load_mesh(path))
        probs = d.problems()
        return {**d.as_dict(),
                "report": "\n".join([f"{Path(path).name}: {d.triangles:,} граней"]
                                    + [f"  — {p}" for p in probs or ["всё в порядке"]])}

    return _guard(run)


def _model_name(text: str) -> str:
    """Имя модели из имени файла или объекта: пробелы и точки — в дефис.

    Пробелы и точки в имени каталога — источник беды на ровном месте.
    """
    return re.sub(r"[^A-Za-zА-Яа-яЁё0-9_-]+", "-", text.strip()).strip("-")[:64]


def _store_model(root: Path, chosen: str, *, source: Path | None, mesh, meta_extra: dict,
                 repair_level: str, keep_largest: bool = True, verify_step=None) -> dict:
    """Положить модель в `imported/<chosen>/` ТРАНЗАКЦИЕЙ: исходник, результат
    ремонта и журнал собираются рядом и подменяют прежнее, только когда готово
    целиком.

    Раньше прежние source.* и result.* удалялись ДО загрузки нового файла:
    битый повторный импорт оставлял каталог с meta.json от прежней модели и без
    результата, и опись показывала «цела» то, чего уже не было.

    source — файл, который кладётся как есть (`source.<ext>`); None — исходником
    служит `mesh` как прочитан, до ремонта (объект из файла многих объектов).
    """
    import json
    import shutil
    import tempfile
    from datetime import datetime, timezone

    from engenio.build.imported import imported_dir
    from engenio.geom.repair import diagnose, load_mesh, repair

    folder = imported_dir(root) / chosen
    folder.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{chosen}.", dir=folder.parent))
    try:
        if source is not None:
            kept = staging / f"source{source.suffix.lower()}"
            shutil.copy2(source, kept)
            if mesh is None:
                mesh = load_mesh(kept)
            else:
                import hashlib
                if hashlib.sha256(kept.read_bytes()).hexdigest() != meta_extra["digest"]:
                    raise ValueError("Исходник изменился при импорте. Откройте его заново.")
        else:
            mesh.export(staging / "source.stl")
        step = mesh.metadata.get("engenio_step") if "assembly_id" in meta_extra or (source and source.suffix.lower() in (".step", ".stp")) else None
        before = diagnose(mesh)

        steps: list[dict] = []
        if repair_level == "none":
            result_mesh, after = mesh, before
        else:
            outcome = repair(mesh, level=repair_level, keep_largest=keep_largest)
            result_mesh, after = outcome.mesh, outcome.after
            steps = [{"op": st.op, "note": st.note, "params": st.params,
                      "ms": round(st.ms, 1)} for st in outcome.steps]

        # Результат — всегда STL: он читается всем и не несёт лишнего.
        result_mesh.export(staging / "result.stl")
        meta = {
            "name": chosen,
            **meta_extra,
            **({"step": step} if step else {}),
            "imported": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "repair_level": repair_level,
            "steps": steps,
            "before": before.as_dict(),
            "after": after.as_dict(),
        }
        if verify_step is not None:
            meta.update(verify_step(staging / "source.step"))
        (staging / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

        if "step_resize" in meta_extra:
            (staging / ".resize-stamp").write_text(_copy_stamp(staging), encoding="ascii")
            if folder.exists() or folder.is_symlink():
                raise ValueError("Имя копии занято.")
        retired = None
        if "step_resize" not in meta_extra and folder.exists():
            retired = folder.with_name(f".{chosen}.прежний")
            shutil.rmtree(retired, ignore_errors=True)
            folder.rename(retired)
        staging.rename(folder)
        if retired is not None:
            shutil.rmtree(retired, ignore_errors=True)
    except BaseException:
        if "step_resize" in meta_extra and not staging.is_symlink() and staging.is_dir():
            # В изолированном процессе rmtree с dir_fd передаёт защите записи
            # относительные имена. Удаляем по полному пути только файлы копии.
            for filename in ("source.step", "result.stl", "meta.json", ".resize-stamp"):
                (staging / filename).unlink(missing_ok=True)
            staging.rmdir()
        else:
            shutil.rmtree(staging, ignore_errors=True)
        raise
    return {"folder": folder, "steps": steps, "before": before, "after": after,
            "mesh": result_mesh, "step": step}


@op("import_model", cli_name="import", group="чужие модели",
    isolate=True, danger="mutates", memory_headroom_mb=FOREIGN_MESH_HEADROOM_MB,
    title="Импортировать чужую модель в проект",
    summary=("Положить чужой меш в проект ОБРАЗЦОМ: исходник сохраняется нетронутым, "
             "рядом ложится журнал ремонта и готовый к работе результат. Деталью он не "
             "становится — так берут скан или покупную вещь под ложемент. Модель на "
             "стол деталями одним шагом — import_to_bed."))
async def import_model(
    project: Project,
    path: Annotated[str, Arg(help="файл STEP/STP/STL/3MF/OBJ/PLY")],
    name: Annotated[str | None, Arg(help="имя в проекте; пусто — по имени файла")] = None,
    repair_level: Annotated[Literal["auto", "light", "remesh", "none"],
                            Arg(help="ремонт: auto, light, remesh или none")] = "auto",
) -> dict[str, Any]:
    """Исходник хранится отдельно и НЕ ТРОГАЕТСЯ.

    Ремонт — это решение, а не факт. Через месяц надо уметь ответить, что
    именно сделали с чужой моделью, и сравнить с оригиналом; а журнал в
    `meta.json` позволяет переиграть ремонт с нуля.
    """
    import hashlib

    from engenio.build.imported import NAME_RE

    def run():
        source = Path(path).expanduser()
        if not source.is_file():
            return _err(f"нет такого файла: {source}")

        chosen = _model_name(name or source.stem)
        if not NAME_RE.match(chosen):
            return _err(f"из {source.name!r} не выходит годного имени; задайте --name")

        if repair_level not in ("auto", "light", "remesh", "none"):
            return _err(f"repair_level {repair_level!r}: допустимо auto, light, remesh "
                        f"или none")

        pr = open_project(project)
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        stored = _store_model(pr.root, chosen, source=source, mesh=None,
                              meta_extra={"source": source.name, "digest": digest},
                              repair_level=repair_level)
        steps, before, after = stored["steps"], stored["before"], stored["after"]

        lines = [f"{chosen}: {source.name} → imported/{chosen}/"]
        for st in steps:
            lines.append(f"  {st['op']:16} {st['note']}")
        lines.append(f"  в скрипте детали: imported({chosen!r})")
        return {"name": chosen, "folder": str(stored["folder"]), "digest": digest,
                "steps": steps, "before": before.as_dict(), "after": after.as_dict(),
                "healthy": bool(after.healthy),
                **({"step": stored["step"]} if stored["step"] else {}),
                "report": "\n".join(lines)}

    return _guard(run)


@op("import_to_bed", cli_name="import-bed", group="чужие модели",
    isolate=True, danger="mutates", memory_headroom_mb=FOREIGN_MESH_HEADROOM_MB,
    title="Импортировать модель на стол деталями",
    summary=("Одним шагом: чужой файл → детали на столе. Каждый объект файла (у 3MF — "
             "объект стола слайсера; части одного объекта — вместе) становится своей "
             "деталью: модель в imported/, скрипт в parts/, место на столе — как в "
             "файле или рядами, мимо уже стоящих деталей. Ремонт — как у import_model, "
             "но тела объекта не отбрасываются."))
async def import_to_bed(
    project: Project,
    path: Annotated[str, Arg(help="файл STEP/STP/STL/3MF/OBJ/PLY", metavar="ФАЙЛ")],
    name: Annotated[str | None, Arg(help="имя модели; пусто — по имени файла (у "
                                         "объектов 3MF — по их именам)")] = None,
    repair_level: Annotated[Literal["auto", "light", "remesh", "none"],
                            Arg(help="ремонт: auto, light, remesh или none")] = "auto",
) -> dict[str, Any]:
    """Прежде модель на стол шла тремя шагами (диагноз, импорт, «В деталь»), а
    из 3MF приходила ОДНА деталь: чтение склеивало объекты в одну сетку, а
    ремонт оставлял крупнейшее тело. Здесь объекты читаются порознь
    (`load_objects`), тела не отбрасываются, и каждый объект встаёт на стол
    своей деталью (`doc/bedlayout.py`).

    Исходник: файл с одним объектом кладётся как есть; у файла многих объектов
    исходник каждой модели — её объект КАК ПРОЧИТАН, до ремонта (`source.stl`),
    а отпечаток всего файла и номер объекта — в meta.json. Целый файл в каждой
    модели повторял бы его столько раз, сколько в нём объектов.

    Всё или ничего: отказ посередине убирает уже созданные модели и детали.
    """
    import hashlib
    import shutil

    from engenio.build.imported import NAME_RE, imported_dir, imported_names, part_file_stem, part_source
    from engenio.doc.bedlayout import arrange, arrange_assembly
    from uuid import uuid4
    from engenio.geom.measure import bbox
    from engenio.geom.repair import load_objects

    def run():
        source = Path(path).expanduser()
        if not source.is_file():
            return _err(f"нет такого файла: {source}")
        if repair_level not in ("auto", "light", "remesh", "none"):
            return _err(f"repair_level {repair_level!r}: допустимо auto, light, remesh "
                        f"или none")
        base = _model_name(name or source.stem)
        if not NAME_RE.match(base):
            return _err(f"из {source.name!r} не выходит годного имени; задайте name")

        # Проект — заново, не из кеша процесса: куда ставить, зависит от того,
        # что стоит на столе СЕЙЧАС, а прошлый импорт в этом же процессе
        # (CLI --in-process, тесты) кеш не обновил бы.
        clear_project_cache()
        pr = open_project(project)
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        objects, file_notes = load_objects(source)
        single = len(objects) == 1
        assembly_id = uuid4().hex if not single and source.suffix.lower() in (".step", ".stp") else None
        stems = set()

        # Имена: у одного объекта — по файлу; у многих — по именам объектов
        # (расширение, которое слайсер оставляет от файла, — долой), безымянный —
        # «файл-номер». Занятое (модель, деталь, файл детали) — с хвостом «-2».
        taken = set(imported_names(pr.root)) | set(pr.parts)
        names: list[str] = []
        for i, loaded in enumerate(objects):
            # Слайсер оставляет в имени объекта расширение файла, а копии метит
            # хвостом: «perie mare fusion.stl_2» → «perie mare fusion_2».
            label = re.sub(r"\.(stl|obj|3mf|ply|step|stp)(?=_\d+$|$)", "", loaded.name.strip(),
                           flags=re.I)
            wanted = base if single or name else _model_name(label)
            if not single and (name or not NAME_RE.match(wanted or "")):
                wanted = f"{base[:55]}-{i + 1}"
            chosen, k = wanted, 2
            while (chosen in taken or part_file_stem(chosen) in stems
                   or (pr.root / "parts" / f"{part_file_stem(chosen)}.py").exists()
                   or (imported_dir(pr.root) / chosen).exists()):
                chosen, k = f"{wanted[:63-len(str(k))]}-{k}", k + 1
            stems.add(part_file_stem(chosen))
            taken.add(chosen)
            names.append(chosen)

        # Где уже стоят детали — их габариты в плане (из кеша сборки). Не
        # собралась деталь — её места не знаем, и это пишется в отчёт.
        occupied, unknown = [], []
        if pr.parts:
            try:
                built = pr.build()
            except Exception as e:                 # проект не собирается целиком
                built, unknown = {}, [f"сборка: {e}"]
            for part_name, res in built.items():
                if res.ok:
                    (x0, y0, _), (x1, y1, _) = bbox(res.solid)
                    occupied.append((x0, y0, x1, y1))
                else:
                    unknown.append(part_name)

        saved_source = None
        made_models: list[Path] = []
        made_parts: list[Path] = []
        try:
            if assembly_id:
                folder = imported_dir(pr.root) / "step.sources"
                folder.mkdir(parents=True, exist_ok=True)
                target_source = folder / f"{digest}.step"
                if not target_source.exists():
                    with target_source.open("xb") as dest:
                        saved_source = target_source
                        with source.open("rb") as src:
                            shutil.copyfileobj(src, dest)
                if hashlib.sha256(target_source.read_bytes()).hexdigest() != digest:
                    raise ValueError("Исходный STEP изменился. Повторите импорт.")
            stored = []
            for i, (loaded, chosen) in enumerate(zip(objects, names)):
                extra = {"source": source.name, "digest": digest}
                if not single:
                    # Отпечаток модели — свой у каждого объекта: по нему кеш и
                    # окно отличают модели друг от друга.
                    extra = {"source": source.name,
                             "digest": hashlib.sha256(f"{digest}#{i}".encode()).hexdigest(),
                             "file_digest": digest,
                             "object": {"index": i, "name": loaded.name, "of": len(objects)}}
                if assembly_id:
                    extra["assembly_id"] = assembly_id
                    extra["source_path"] = target_source.relative_to(pr.root).as_posix()
                if loaded.notes:
                    extra["read"] = list(loaded.notes)
                # Одиночный объект: исходник — файл как есть, а сетку из него
                # `_store_model` читает той же слайсерской дорогой (`load_mesh`).
                result = _store_model(pr.root, chosen, source=source if single else None,
                                      mesh=loaded.mesh if not single or source.suffix.lower() in (".step", ".stp") else None,
                                      meta_extra=extra,
                                      repair_level=repair_level, keep_largest=False)
                made_models.append(result["folder"])
                stored.append(result)

            footprints = []
            for result in stored:
                lo, hi = result["mesh"].bounds
                footprints.append((float(lo[0]), float(lo[1]), float(hi[0]), float(hi[1])))
            shift = None
            if assembly_id:
                plan, shift = arrange_assembly([r["mesh"].bounds for r in stored], pr.bed, occupied)
            else:
                plan = arrange(footprints, (pr.bed[0], pr.bed[1]), occupied)

            parts_dir = pr.root / "parts"
            parts_dir.mkdir(parents=True, exist_ok=True)
            placed = []
            for chosen, loaded, result, (cx, cy) in zip(names, objects, stored, plan.centres):
                after = result["after"]
                offset = (cx - pr.bed[0] / 2, cy - pr.bed[1] / 2)
                target = parts_dir / f"{part_file_stem(chosen)}.py"
                # Текст — ДО создания файла: иначе отказ на нём оставил бы пустой
                # файл детали, о котором откат не знает.
                text = part_source(chosen, chosen, at=offset, bodies=int(after.bodies),
                                   voids=int(after.sealed_voids) > 0, assembly_shift=shift)
                # Эксклюзивное создание: между проверкой и записью файл мог появиться.
                with open(target, "x", encoding="utf-8") as f:
                    made_parts.append(target)
                    f.write(text)
                notes = list(loaded.notes)
                # Перестройка по вокселям меняет форму — об этом громко, а не
                # одним словом в списке шагов: человек сравнивает с оригиналом.
                if any(st["op"] == "перестройка" for st in result["steps"]):
                    notes.append("ВНИМАНИЕ: ФОРМА УПРОЩЕНА перестройкой по вокселям — "
                                 "сетка из файла не замыкалась; мелкие детали могли "
                                 "пропасть, сверьте с оригиналом")
                placed.append({"part": chosen, "model": chosen,
                               "notes": notes,
                               **({"step": result["step"]} if result["step"] else {}),
                               "file": target.relative_to(pr.root).as_posix(),
                               "centre": [round(cx, 2), round(cy, 2)],
                               "bodies": int(after.bodies),
                               "sealed_voids": int(after.sealed_voids),
                               "healthy": bool(after.healthy),
                               "steps": [st["op"] for st in result["steps"]]})
        except Exception:
            if saved_source:
                saved_source.unlink(missing_ok=True)
            for f in made_parts:
                f.unlink(missing_ok=True)
            for folder in made_models:
                shutil.rmtree(folder, ignore_errors=True)
            raise
        finally:
            clear_project_cache()            # в проекте новые детали

        lines = [f"{source.name}: объектов {len(objects)} → деталей {len(placed)} на столе"
                 + (f" ({plan.note})" if plan.note else "")]
        for item in placed:
            notes = []
            if item["steps"]:
                notes.append("ремонт: " + "+".join(item["steps"]))
            if item["bodies"] > 1:
                notes.append(f"тел {item['bodies']}")
            if item["sealed_voids"]:
                notes.append(f"ЗАПАЯННЫХ ПОЛОСТЕЙ {item['sealed_voids']}")
            if not item["healthy"]:
                notes.append("с замечаниями")
            notes += item["notes"]
            lines.append(f"  {item['part']:24} {item['file']:32} центр "
                         f"{item['centre'][0]:.0f}, {item['centre'][1]:.0f}"
                         + (f"  · {', '.join(notes)}" if notes else ""))
        if unknown:
            lines.append("  место не сверено с несобранными: " + ", ".join(unknown))
        lines += [f"  {n}" for n in file_notes]
        if not plan.fits:
            lines.insert(0, "ВНИМАНИЕ: " + plan.note)
        return {"parts": placed, "fits": plan.fits, "file_notes": file_notes,
                "kept_file_layout": plan.kept_file_layout, "note": plan.note,
                "report": "\n".join(lines)}

    return _guard(run)


@op("imported_list", cli_name="imports", group="чужие модели",
    isolate=True,
    title="Что импортировано в проект",
    summary="Список чужих моделей проекта: откуда взяты, что с ними сделали и целы ли.")
async def imported_list(project: Project) -> dict[str, Any]:
    import json

    from engenio.build.imported import imported_dir, imported_names

    def run():
        pr = open_project(project)
        # Один проход по скриптам на всю сборку. Имена деталей могут
        # отличаться от имён файлов и от названий исходных моделей.
        part_names = {}
        by_file = {}
        for name, path in pr.part_files.items():
            by_file.setdefault(path, []).append(name)
        for path, names in by_file.items():
            try:
                script = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            for model in set(re.findall(r"""imported\(\s*["']([^"']+)["']""", script)):
                part_names.setdefault(model, []).extend(names)
        out = []
        for model in imported_names(pr.root):
            meta_path = imported_dir(pr.root) / model / "meta.json"
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):           # pragma: no cover
                continue
            after = meta.get("after", {})
            out.append({
                "name": model,
                "source": meta.get("source", ""),
                **({"assembly_id": meta["assembly_id"]} if "assembly_id" in meta else {}),
                **({"step": meta["step"], "part_names": part_names.get(model, [])} if "step" in meta else {}),
                "imported": meta.get("imported", ""),
                "steps": [st["op"] for st in meta.get("steps", [])],
                "triangles": after.get("triangles", 0),
                "watertight": after.get("watertight", False),
                "healthy": after.get("healthy", False),
            })
        lines = [f"  {m['name']:20} {m['source'][:28]:30} {m['triangles']:>8} гр. "
                 + ("цел" if m["healthy"] else "с замечаниями")
                 + (f"  ремонт: {'+'.join(m['steps'])}" if m["steps"] else "")
                 for m in out]
        return {"models": out,
                "report": "\n".join(lines) or "  в проекте нет импортированных моделей"}

    return _guard(run)


@op("imported_views", cli_name="import-views", group="чужие модели",
    isolate=True, memory_headroom_mb=FOREIGN_MESH_HEADROOM_MB,
    title="Импортированные модели как образцы на столе",
    summary=("Вид каждой импортированной модели для окна — адрес GLB по отпечатку, "
             "габарит — и какие файлы проекта её уже берут (imported(\"имя\")). "
             "Образец — только вид: в проверках и выгрузке он не участвует."))
async def imported_views(project: Project) -> dict[str, Any]:
    import json

    from engenio.build.imported import imported_dir, imported_names, result_path, used_by
    from engenio.geom.repair import load_mesh
    from engenio.io.glb import mesh_to_glb

    def run():
        pr = open_project(project)
        # Памятка «отпечаток модели → опубликованный вид»: модель в полтора
        # миллиона треугольников перегонять в GLB на каждое обновление окна
        # незачем, а отпечаток из meta.json меняется с каждым импортом.
        memo_path = pr.root / ".engenio" / "imported-views.json"
        try:
            memo = json.loads(memo_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            memo = {}
        out, fresh = [], {}
        for model in imported_names(pr.root):
            meta = json.loads((imported_dir(pr.root) / model / "meta.json")
                              .read_text(encoding="utf-8"))
            key = meta.get("digest", "")
            seen = memo.get(model)
            if seen and seen.get("key") == key and pr.cache.blob_path(seen["digest"], "glb"):
                view = {k: v for k, v in seen.items() if k != "key"}
            else:
                path = result_path(pr.root, model)
                if path is None:
                    continue
                mesh = load_mesh(path)
                blob = mesh_to_glb(mesh.vertices, mesh.faces, name=model)
                digest = pr.cache.put_blob(blob, "glb", kind="imported",
                                           meta={"imported": model})
                lo, hi = mesh.bounds
                view = {"digest": digest, "url": f"/obj/{digest}.glb", "bytes": len(blob),
                        "tris": int(len(mesh.faces)),
                        "bbox": [round(float(v), 4) for v in (*lo, *hi)]}
            fresh[model] = {**view, "key": key}
            out.append({"name": model, **view, "used_by": used_by(pr.root, model)})
        if fresh != memo:
            memo_path.parent.mkdir(parents=True, exist_ok=True)
            from engenio.doc.params_edit import write_atomically

            write_atomically(memo_path, json.dumps(fresh, ensure_ascii=False))
        lines = [f"  {m['name']:24} {m['tris']:>9,} гр."
                 + (f"  берут: {', '.join(m['used_by'])}" if m["used_by"] else "  не используется")
                 for m in out]
        return {"models": out,
                "report": "\n".join(lines) or "  в проекте нет импортированных моделей"}

    return _guard(run)


@op("imported_to_part", cli_name="import-part", group="чужие модели",
    isolate=True, danger="mutates",
    title="Сделать деталь из импортированной модели",
    summary=("Создать parts/<имя>.py, который берёт модель imported(\"имя\") и ставит её "
             "в центр стола. Дальше это обычная деталь: замер, срез, проверки, выгрузка, "
             "а скрипт можно дописывать. Существующее не перезаписывается."))
async def import_to_part(
    project: Project,
    name: Annotated[str, Arg(help="имя импортированной модели", metavar="МОДЕЛЬ")],
    part: Annotated[str | None, Arg(help="имя детали; пусто — как у модели")] = None,
) -> dict[str, Any]:
    from engenio.build.imported import imported_names, part_file_stem, part_source

    def run():
        pr = open_project(project)
        if name not in imported_names(pr.root):
            have = imported_names(pr.root)
            return _err(f"модель {name!r} не импортирована"
                        + (f"; есть: {', '.join(have)}" if have else ""))
        title = (part or name).strip()
        if not title:
            return _err("пустое имя детали")
        if title in pr.parts:
            return _err(f"деталь {title!r} уже есть в проекте — задайте другое имя (part)")
        stem = part_file_stem(title)
        target = pr.root / "parts" / f"{stem}.py"
        if target.exists():
            return _err(f"{target.relative_to(pr.root)} уже есть — чужое не перезаписывается; "
                        f"задайте другое имя (part)")
        target.parent.mkdir(parents=True, exist_ok=True)
        # Эксклюзивное создание: между проверкой и записью файл мог появиться.
        with open(target, "x", encoding="utf-8") as f:
            f.write(part_source(name, title))
        rel = target.relative_to(pr.root).as_posix()
        return {"part": title, "file": rel,
                "report": f"деталь {title!r}: {rel} — модель {name!r} в центре стола"}

    return _guard(run)


#: Замыкание дыр при перестройке — не больше стольких вокселей. Каждый шаг
#: расширения скругляет углы на воксель; при 20 это уже не ремонт, а другая
#: форма. Умолчание — 2.
REPAIR_CLOSE_MAX = 20


@op("mesh_repair", cli_name="repair", group="меши",
    isolate=True, memory_headroom_mb=FOREIGN_MESH_HEADROOM_MB,
    title="Починить меш", danger="mutates",
    summary=("Починить чужой меш лестницей: чистка, ориентация, заделка дыр, "
             "отбрасывание мусора, при нужде воксельная перестройка. Ведёт журнал "
             "сделанного. Без out ничего не записывает — только отчёт."),
    exit_code=lambda r: 1 if (r.get("error") or not r.get("ok", False)) else 0)
async def mesh_repair(
    path: Annotated[str, Arg(help="файл STEP/STP/STL/3MF/OBJ/PLY", metavar="ФАЙЛ")],
    out: Annotated[str, Arg(help="куда записать результат")] = "",
    level: Annotated[Literal["auto", "light", "remesh"], Arg(help="auto, light или remesh")] = "auto",
    pitch: Annotated[float, Arg(help="размер вокселя при перестройке, мм; 0 — авто")] = 0.0,
    close: Annotated[int, Arg(help="замыкание дыр, вокселей")] = 2,
) -> dict[str, Any]:
    from engenio.geom.repair import load_mesh, repair

    if level not in ("auto", "light", "remesh"):
        return _err(f"level должен быть auto, light или remesh, получено {level!r}")
    if pitch < 0:
        return _err(f"pitch {pitch:g} мм — шаг вокселя не бывает отрицательным; "
                    f"0 — подобрать самому")
    if not 0 <= close <= REPAIR_CLOSE_MAX:
        return _err(f"close {close} — замыкание дыр берётся от 0 до {REPAIR_CLOSE_MAX} "
                    f"вокселей: шире дыру так не закрыть, а форма оплывёт")

    def run():
        res = repair(load_mesh(path), level=level,
                     pitch=pitch or None, close_k=close)
        if out:
            res.mesh.export(out)
        d = res.as_dict()
        d["report"] = res.report() + (f"\n\nзаписано: {out}" if out else "")
        if out:
            d["written"] = out
        return d

    return _guard(run)


# ------------------------------------------------------------------ шрифты
@op("fonts_list", cli_name="fonts", group="проект",
    title="Шрифты для надписей",
    summary=("Какими шрифтами можно делать надписи на деталях (text_poly, text_z): "
             "шрифты проекта (fonts/), встроенные и системные. Системный шрифт "
             "становится доступен скрипту детали после font_add."))
async def fonts_list(
    project: Project,
    query: Annotated[str, Arg(help="часть имени для поиска среди системных; пусто — все")] = "",
) -> dict[str, Any]:
    from engenio.geom.text import font_names, system_fonts

    def run():
        root = project_root_only(project)
        own = font_names(root)
        wanted = query.strip().lower()
        system = [n for n in system_fonts() if wanted in n.lower()]
        lines = [f"Проект (fonts/): {', '.join(own.get('проект', [])) or '—'}",
                 f"Встроенные: {', '.join(own.get('встроенные', []))}",
                 f"Системные{f' по «{query}»' if wanted else ''} ({len(system)}): "
                 + (", ".join(system[:80]) + (" …" if len(system) > 80 else "") if system else "—"),
                 "Системный — в проект: font_add(name=…), затем text_z(…, font=имя)."]
        return {"project_fonts": own.get("проект", []), "bundled": own.get("встроенные", []),
                "system": system, "report": "\n".join(lines)}

    return _guard(run)


@op("font_add", cli_name="font-add", group="проект", danger="mutates",
    title="Добавить шрифт в проект",
    summary=("Скопировать системный шрифт в fonts/ проекта, чтобы надписи деталей могли "
             "его брать. Проект остаётся самодостаточным: архив .engenio несёт шрифт с "
             "собой, сборка у другого человека та же. Существующее не перезаписывается."))
async def font_add(
    project: Project,
    name: Annotated[str, Arg(help="имя шрифта, как его показывает fonts_list", metavar="ШРИФТ")],
) -> dict[str, Any]:
    import difflib
    import shutil

    from engenio.geom.text import font_names, font_title, system_fonts

    def run():
        root = project_root_only(project)
        if name.strip().lower() in {n.lower() for n in font_names(root).get("проект", [])}:
            return {"font": name, "report": f"шрифт {name!r} уже в проекте"}
        fonts = system_fonts()
        by_lower = {k.lower(): (k, v) for k, v in fonts.items()}
        hit = by_lower.get(name.strip().lower())
        if hit is None:
            close = difflib.get_close_matches(name, list(fonts), n=5, cutoff=0.4)
            return _err(f"системного шрифта {name!r} нет"
                        + (f"; похожие: {', '.join(close)}" if close else
                           " — список: fonts_list"))
        title, path = hit
        folder = root / "fonts"
        folder.mkdir(exist_ok=True)
        target = folder / path.name
        if target.exists():
            if target.read_bytes() == path.read_bytes():
                return {"font": font_title(target), "report": f"шрифт {title!r} уже в проекте"}
            return _err(f"{target.relative_to(root)} уже есть и это другой файл — "
                        f"чужое не перезаписывается")
        shutil.copy2(path, target)
        used = font_title(target)
        return {"font": used, "file": target.relative_to(root).as_posix(),
                "report": (f"шрифт {used!r} → {target.relative_to(root).as_posix()}; "
                           f"в скрипте детали: text_z(…, font={used!r})")}

    return _guard(run)


def _step_source(project, model):
    import hashlib
    import json
    from engenio.build.imported import NAME_RE, imported_dir

    root = project_root_only(project)
    if not NAME_RE.fullmatch(model):
        raise ValueError("Недопустимое имя модели.")
    base = imported_dir(root)
    folder = base / model
    meta_path = (folder / "meta.json").resolve()
    if not meta_path.is_relative_to(root):
        raise ValueError("Описание модели вне проекта.")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if not meta.get("step"):
        raise ValueError("Выберите модель STEP.")
    digest = meta.get("file_digest", meta["digest"])
    if not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("Повреждено описание STEP.")
    if "file_digest" in meta:
        source = base / "step.sources" / f"{digest}.step"
        index = meta["object"]["index"]
    else:
        source = folder / "source.step"
        if not source.is_file():
            source = folder / "source.stp"
        index = 0
    source = source.resolve()
    if not source.is_relative_to(root) or hashlib.sha256(source.read_bytes()).hexdigest() != digest:
        raise ValueError("Исходник STEP изменён. Повторите импорт.")
    return root, base, meta, source, digest, index


def _assembly_names(root, base, meta, digest):
    import json
    from engenio.build.imported import NAME_RE, imported_names

    assembly = meta.get("assembly_id")
    if not assembly or "file_digest" not in meta:
        raise ValueError("Выберите сборку STEP.")
    names = {}
    for name in imported_names(root):
        path = (base / name / "meta.json").resolve()
        if not path.is_relative_to(root) or not NAME_RE.fullmatch(name):
            continue
        try:
            sibling = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # Отсутствие нужного индекса обнаружит check_assembly.
            continue
        if not isinstance(sibling, dict) or sibling.get("assembly_id") != assembly:
            continue
        index = sibling["object"]["index"]
        if (sibling.get("file_digest") != digest or type(index) is not int
                or index in names or not sibling.get("step")):
            raise ValueError("Несогласованные данные сборки. Повторите импорт STEP.")
        names[index] = name
    return assembly, names


@op("step_assembly_check", cli_name="step-assembly-check", group="чужие модели",
    isolate=True, memory_headroom_mb=FOREIGN_MESH_HEADROOM_MB,
    title="Проверить сборку STEP",
    summary="Проверка исходной STEP-сборки до правок сцены. Для продолжения передайте report_id, "
            "те же пороги и offset=next_offset. Ошибки пар означают неполную проверку. "
            "Для отдельной пары без порога используйте step_measure_pair.")
async def step_assembly_check(
    project: Project,
    model: Annotated[str, Arg(help="компонент сборки STEP")],
    clearance: Annotated[float, Arg(help="максимальный зазор, мм")] = 0.0,
    tolerance_mm3: Annotated[float, Arg(help="допуск объёма пересечения пары, мм³")] = 0.0,
    report_id: Annotated[str, Arg(help="отчёт первой страницы, действует до 24 ч")] = "",
    offset: Annotated[int, Arg(help="смещение от начала списка по фильтру")] = 0,
    limit: Annotated[int, Arg(help="строк на странице, 1–100")] = 25,
    kind: Annotated[Literal["all", "overlap", "contact", "gap", "within", "error"],
                    Arg(help="категория пар")] = "all",
) -> dict[str, Any]:
    from engenio.io.step_report import assembly_page

    def run():
        root, base, meta, source, digest, _ = _step_source(project, model)
        assembly, names = _assembly_names(root, base, meta, digest)
        return assembly_page(root, source, digest, assembly, names, clearance, tolerance_mm3,
                             report_id, offset, limit, kind)

    return _guard(run)


@op("step_holes", cli_name="step-holes", group="чужие модели",
    isolate=True, memory_headroom_mb=FOREIGN_MESH_HEADROOM_MB,
    title="Распознать отверстия STEP",
    summary="Геометрия простых сквозных и глухих отверстий исходного STEP, "
            "а также неоднозначные внутренние цилиндры. Размеры в мм, "
            "face_indices содержит индексы исходных граней с нуля, назначение не определяется. Результат постраничный.")
async def step_holes(
    project: Project,
    model: Annotated[str, Arg(help="имя импортированной модели STEP")],
    offset: Annotated[int, Arg(help="пропустить столько групп цилиндрических граней")] = 0,
    limit: Annotated[int, Arg(help="максимум групп в ответе, от 1 до 100")] = 50,
    revision: Annotated[str, Arg(help="версия тела из предыдущего ответа при продолжении анализа")] = "",
) -> dict[str, Any]:
    from engenio.io.step_holes import find_holes
    from engenio.io.step_review import review_bodies

    def run():
        _, _, _, source, digest, index = _step_source(project, model)
        version = f"{digest}:{index}"
        if revision and revision != version:
            raise ValueError("Модель изменилась. Начните анализ заново.")
        bodies = review_bodies(source, digest)
        if type(index) is not int or not 0 <= index < len(bodies):
            raise ValueError("Компонент не найден в STEP.")
        result = find_holes(bodies[index], offset, limit)
        found = sum(row["kind"] != "candidate" for row in result["items"])
        candidates = len(result["items"]) - found
        return dict(result, model=model, revision=version, scope="original_step_body",
                    report=(f"{model}: простых отверстий на странице {found}, "
                            f"неоднозначных цилиндров {candidates}. "
                            f"Всего внутренних цилиндрических граней {result['inner_cylinder_faces']}. "
                            "Анализ исходной геометрии, не полный перечень отверстий."))

    return _guard(run)


def _inspection(project, model, peer, revision, require_revision=False):
    import json
    from engenio.build.imported import NAME_RE
    from engenio.io.step_review import review_bodies

    root, base, meta, source, digest, index = _step_source(project, model)
    version = f"{digest}:{index}"
    other = None
    if peer:
        if not NAME_RE.fullmatch(peer):
            raise ValueError("Недопустимое имя второй модели.")
        path = (base / peer / "meta.json").resolve()
        if not path.is_relative_to(root):
            raise ValueError("Описание модели вне проекта.")
        sibling = json.loads(path.read_text(encoding="utf-8"))
        if (not meta.get("assembly_id") or meta["assembly_id"] != sibling.get("assembly_id")
                or sibling.get("file_digest") != digest):
            raise ValueError("Выберите вторую деталь из той же сборки STEP.")
        other = sibling["object"]["index"]
        if not isinstance(other, int) or other == index:
            raise ValueError("Нужны два разных компонента.")
        version += f":{other}"
    if (require_revision or revision) and revision != version:
        raise ValueError("Модель изменилась. Откройте измерения заново.")
    bodies = review_bodies(source, digest)
    if not 0 <= index < len(bodies):
        raise ValueError("Компонент не найден в STEP.")
    if other is not None and not 0 <= other < len(bodies):
        raise ValueError("Второй компонент не найден в STEP.")
    return root, version, bodies[index], bodies[other] if other is not None else None


@op("step_face_summary", cli_name="step-face-summary", group="чужие модели",
    isolate=True, memory_headroom_mb=FOREIGN_MESH_HEADROOM_MB,
    title="Грани исходного STEP",
    summary="Грани без сетки. Для двух тел передайте peer. Индексы с нуля общие для этой "
            "упорядоченной пары. Передайте те же model, peer и revision в step_measure_pair. "
            "Внутренний цилиндр не доказывает отверстие, используйте step_holes.")
async def step_face_summary(
    project: Project,
    model: Annotated[str, Arg(help="имя импортированной модели STEP")],
    peer: Annotated[str, Arg(help="второй компонент исходной сборки")] = "",
    revision: Annotated[str, Arg(help="revision первой страницы")] = "",
    offset: Annotated[int, Arg(help="индекс первой грани")] = 0,
    limit: Annotated[int, Arg(help="число граней, 1–50")] = 20,
) -> dict[str, Any]:
    from engenio.io.step import face_page

    def run():
        if offset < 0 or not 1 <= limit <= 50:
            raise ValueError("Укажите offset от нуля и limit от 1 до 50.")
        _, version, body, other = _inspection(project, model, peer, revision, offset != 0)
        page = face_page(body, other, offset, limit)
        return dict(page, model=model, peer=peer, revision=version, scope="step_source_positions",
                    report=f"Граней {page['face_count']}. Индексы с нуля. Длины в мм, площади в мм². "
                           "Для параметров граней используйте --json.")

    return _guard(run)


@op("step_measure_pair", cli_name="step-measure-pair", group="чужие модели",
    isolate=True, memory_headroom_mb=FOREIGN_MESH_HEADROOM_MB,
    title="Измерить пару тел или граней STEP",
    summary="Без индексов измеряет два тела исходной STEP-сборки без порога поиска. "
            "Для двух граней передайте first, second и revision из step_face_summary "
            "с тем же порядком тел. Расстояние между гранями не определяет пересечение тел.")
async def step_measure_pair(
    project: Project,
    model: Annotated[str, Arg(help="имя импортированной модели STEP")],
    peer: Annotated[str, Arg(help="второй компонент исходной сборки")] = "",
    first: Annotated[int, Arg(help="индекс первой грани")] = -1,
    second: Annotated[int, Arg(help="индекс второй грани")] = -1,
    revision: Annotated[str, Arg(help="обязательно для измерения граней")] = "",
) -> dict[str, Any]:
    from engenio.io.step import _body_relation, inspect_body

    def run():
        faces = first != -1 or second != -1
        _, version, body, other = _inspection(project, model, peer, revision, faces)
        info = dict(model=model, peer=peer, revision=version, scope="step_source_positions")
        if faces:
            data = inspect_body(body, first, second, other)
            return dict(info, first=first, second=second, measurement=data,
                        units=dict(distance="мм", points="мм", axis_offset="мм", angle="°"),
                        report=f"Расстояние между гранями {data['distance']:.9g} мм. Подробности в --json.")
        if other is None:
            raise ValueError("Для сравнения тел передайте peer. Для граней нужны два индекса и revision.")
        relation = _body_relation(body, other)
        label, unit = {"overlap": ("Пересечение", "мм³"), "gap": ("Зазор", "мм"),
                       "contact": ("Касание", "мм")}[relation["kind"]]
        return dict(info, relation=dict(relation, unit=unit), points_unit="мм",
                    report=f"{label} {relation['value']:.9g} {unit} в исходном STEP.")

    return _guard(run)


@op("step_inspect", cli=False, mcp=False, group="чужие модели",
    isolate=True, memory_headroom_mb=FOREIGN_MESH_HEADROOM_MB,
    title="Измерить грани STEP",
    summary="Грани исходного тела STEP или минимальное расстояние между двумя гранями.")
async def step_inspect(
    project: Project,
    model: Annotated[str, Arg(help="имя импортированной модели")],
    first: Annotated[int, Arg(help="индекс первой грани")] = -1,
    second: Annotated[int, Arg(help="индекс второй грани")] = -1,
    revision: Annotated[str, Arg(help="версия тела при выборе граней")] = "",
    peer: Annotated[str, Arg(help="вторая деталь той же сборки STEP")] = "",
) -> dict[str, Any]:
    import json
    from engenio.build.cache import BuildCache
    from engenio.io.step import inspect_body

    def run():
        preview = first == second == -1
        root, version, body, other = _inspection(project, model, peer, revision, not preview)
        data = inspect_body(body, first, second, other)
        if not preview:
            return data
        with BuildCache(root / ".engenio" / "cache") as cache:
            blob = cache.put_blob(json.dumps(data, allow_nan=False, separators=(",", ":")).encode(),
                                  "json", kind="step-inspect")
        return {"revision": version, "url": f"/obj/{blob}.json"}

    return _guard(run)


def _copy_stamp(folder):
    import hashlib

    names = {"source.step", "meta.json", "result.stl"}
    if {p.name for p in folder.iterdir()} - {".resize-stamp"} != names:
        raise ValueError("Состав копии изменился.")
    stamp = hashlib.sha256()
    for name in sorted(names):
        path = folder / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("Файлы копии изменились.")
        stamp.update(hashlib.sha256(path.read_bytes()).digest())
    receipt = folder / ".resize-stamp"
    if receipt.is_symlink() or (receipt.exists() and receipt.read_text(encoding="ascii") != stamp.hexdigest()):
        raise ValueError("Копия изменилась после сохранения.")
    return stamp.hexdigest()


@op("step_resize_hole", cli_name="step-resize-hole", group="чужие модели",
    danger="mutates", isolate=True, memory_headroom_mb=FOREIGN_MESH_HEADROOM_MB,
    title="Изменить диаметр сквозного отверстия",
    summary="Сначала получите предпросмотр без preview_id. Для сборки передайте candidate_id в "
            "step_compare_candidate. Сохранение сборочной детали доступно в окне. Для одиночной модели "
            "после подтверждения повторите с preview_id.")
async def step_resize_hole(
    project: Project,
    model: Annotated[str, Arg(help="имя импортированной модели STEP")],
    revision: Annotated[str, Arg(help="revision из step_holes для отдельного тела")],
    face_index: Annotated[int, Arg(help="индекс сквозного отверстия из step_holes с нуля")],
    diameter_mm: Annotated[float, Arg(help="новый диаметр, мм")],
    preview_id: Annotated[str, Arg(help="для сохранения после подтверждения")] = "",
    min_wall_mm: Annotated[float, Arg(help="минимум до несмежных поверхностей, мм")] = 0.5,
) -> dict[str, Any]:
    return _edit_hole(project, model, revision, face_index, diameter_mm, preview_id, min_wall_mm)


@op("step_resize_holes", cli_name="step-resize-holes", group="чужие модели",
    danger="mutates", isolate=True, memory_headroom_mb=FOREIGN_MESH_HEADROOM_MB,
    title="Изменить диаметр группы сквозных отверстий",
    summary="Сначала получите предпросмотр без preview_id. Для сборки передайте candidate_id в "
            "step_compare_candidate. Сохранение сборочной детали доступно в окне. Для одиночной модели "
            "после подтверждения повторите с preview_id.")
async def step_resize_holes(
    project: Project,
    model: Annotated[str, Arg(help="имя импортированной модели STEP")],
    revision: Annotated[str, Arg(help="revision из step_holes для отдельного тела")],
    face_indices: Annotated[list[int], Arg(help="по одному face_index из step_holes для 2–100 сквозных отверстий")],
    diameter_mm: Annotated[float, Arg(help="новый диаметр, мм")],
    preview_id: Annotated[str, Arg(help="для сохранения после подтверждения")] = "",
    min_wall_mm: Annotated[float, Arg(help="минимум до несмежных поверхностей, мм")] = 0.5,
) -> dict[str, Any]:
    return _edit_hole(project, model, revision, face_indices, diameter_mm, preview_id, min_wall_mm, "batch")


@op("step_move_holes", cli_name="step-move-holes", group="чужие модели",
    danger="mutates", isolate=True, memory_headroom_mb=FOREIGN_MESH_HEADROOM_MB,
    title="Переместить сквозные отверстия",
    summary="Общее смещение XYZ в системе STEP поперёк оси каждого отверстия. Сначала получите предпросмотр без preview_id. Для сборки передайте candidate_id в "
            "step_compare_candidate. Сохранение сборочной детали доступно в окне. Для одиночной модели "
            "после подтверждения повторите с preview_id.")
async def step_move_holes(
    project: Project,
    model: Annotated[str, Arg(help="имя импортированной модели STEP")],
    revision: Annotated[str, Arg(help="revision из step_holes для отдельного тела")],
    face_indices: Annotated[list[int], Arg(help="по одному face_index из step_holes для 1–100 сквозных отверстий")],
    dx_mm: Annotated[float, Arg(help="смещение по X, мм")],
    dy_mm: Annotated[float, Arg(help="смещение по Y, мм")],
    dz_mm: Annotated[float, Arg(help="смещение по Z, мм")],
    preview_id: Annotated[str, Arg(help="для сохранения после подтверждения")] = "",
    min_wall_mm: Annotated[float, Arg(help="минимум до несмежных поверхностей, мм")] = 0.5,
) -> dict[str, Any]:
    return _edit_hole(project, model, revision, face_indices, 0., preview_id, min_wall_mm,
                      "move", point=[float(dx_mm), float(dy_mm), float(dz_mm)])


@op("step_drill_faces", cli_name="step-drill-faces", group="чужие модели",
    isolate=True, memory_headroom_mb=FOREIGN_MESH_HEADROOM_MB,
    title="Плоские грани STEP",
    summary="Грани для сверления. Координаты в системе STEP, мм. Центр площади может лежать вне грани.")
async def step_drill_faces(
    project: Project,
    model: Annotated[str, Arg(help="имя импортированной модели STEP")],
    offset: Annotated[int, Arg(help="первый индекс грани")] = 0,
    limit: Annotated[int, Arg(help="число плоских граней от 1 до 100")] = 50,
) -> dict[str, Any]:
    from engenio.io.step_resize import drill_faces
    from engenio.io.step_review import review_bodies

    def run():
        _, _, _, source, digest, index = _step_source(project, model)
        bodies = review_bodies(source, digest)
        if type(index) is not int or not 0 <= index < len(bodies):
            raise ValueError("Компонент не найден.")
        page = drill_faces(bodies[index], offset, limit)
        return dict(page, model=model, revision=f"{digest}:{index}",
                    report=f"Плоских граней на странице — {len(page['items'])}.")

    return _guard(run)


@op("step_add_hole", cli_name="step-add-hole", group="чужие модели",
    danger="mutates", isolate=True, memory_headroom_mb=FOREIGN_MESH_HEADROOM_MB,
    title="Добавить отверстие STEP",
    summary="По нормали внутрь первой стенки. Для сборки сравните candidate_id и сохраните через окно. "
            "Для одиночной модели повторите с preview_id после подтверждения.")
async def step_add_hole(
    project: Project,
    model: Annotated[str, Arg(help="имя импортированной модели STEP")],
    revision: Annotated[str, Arg(help="revision из step_drill_faces")],
    face_index: Annotated[int, Arg(help="индекс плоской грани с нуля")],
    diameter_mm: Annotated[float, Arg(help="диаметр в мм")],
    x_mm: Annotated[float, Arg(help="X центра на грани в координатах STEP")],
    y_mm: Annotated[float, Arg(help="Y центра на грани в координатах STEP")],
    z_mm: Annotated[float, Arg(help="Z центра на грани в координатах STEP")],
    depth_mm: Annotated[float, Arg(help="0 — насквозь в первой стенке, больше 0 — глухое с плоским дном")] = 0.,
    min_wall_mm: Annotated[float, Arg(help="минимум до несмежных поверхностей, мм")] = 0.5,
    preview_id: Annotated[str, Arg(help="идентификатор подтверждённого предпросмотра")] = "",
) -> dict[str, Any]:
    return _edit_hole(project, model, revision, face_index, diameter_mm, preview_id, min_wall_mm,
                      "add", [float(x_mm), float(y_mm), float(z_mm)], float(depth_mm))


@op("step_remove_hole", cli_name="step-remove-hole", group="чужие модели",
    danger="mutates", isolate=True, memory_headroom_mb=FOREIGN_MESH_HEADROOM_MB,
    title="Убрать отверстие STEP",
    summary="Заполнить простое сквозное или глухое отверстие. Для сборки сравните candidate_id и сохраните через окно. "
            "Для одиночной модели повторите с preview_id после подтверждения.")
async def step_remove_hole(
    project: Project,
    model: Annotated[str, Arg(help="имя импортированной модели STEP")],
    revision: Annotated[str, Arg(help="revision из step_holes")],
    face_index: Annotated[int, Arg(help="индекс цилиндрической грани из step_holes")],
    preview_id: Annotated[str, Arg(help="идентификатор подтверждённого предпросмотра")] = "",
) -> dict[str, Any]:
    return _edit_hole(project, model, revision, face_index, 0., preview_id, 0., "remove")


@op("step_compare_candidate", cli_name="step-compare-candidate", group="чужие модели",
    isolate=True, memory_headroom_mb=FOREIGN_MESH_HEADROOM_MB,
    title="Сравнить вариант STEP в сборке",
    summary="Только расчёт. Возьмите candidate_id из предпросмотра отверстий. Измеряет выбранную "
            "пару и все пары изменяемого экземпляра в исходных положениях STEP. Пределы в мм "
            "относятся к выбранной паре. Для следующих страниц передавайте comparison_id и "
            "offset=next_offset с теми же условиями. Оценка не означает согласие на запись.")
async def step_compare_candidate(
    project: Project,
    model: Annotated[str, Arg(help="изменяемый компонент")],
    peer: Annotated[str, Arg(help="целевая деталь этой сборки")],
    candidate_id: Annotated[str, Arg(help="идентификатор варианта из предпросмотра")],
    min_clearance_mm: Annotated[float | None, Arg(help="требуемый минимальный зазор, мм")] = None,
    max_axis_offset_mm: Annotated[float | None, Arg(help="максимальное смещение осей, мм")] = None,
    comparison_id: Annotated[str, Arg(help="отчёт для продолжения")] = "",
    offset: Annotated[int, Arg(help="пропустить соседей")] = 0,
    limit: Annotated[int, Arg(help="соседей на странице, 1–50")] = 20,
) -> dict[str, Any]:
    from engenio.build.cache import BuildCache
    from engenio.io.step_candidate import compare_page

    def run():
        root, base, meta, source, digest, index = _step_source(project, model)
        assembly, names = _assembly_names(root, base, meta, digest)
        with BuildCache(root / ".engenio" / "cache") as cache:
            return compare_page(cache, root, assembly, names, source, digest, index, model, peer,
                                candidate_id, min_clearance_mm, max_axis_offset_mm, comparison_id, offset, limit)

    return _guard(run)


@op("step_open_comparison", cli=False, mcp=False, title="Показать вариант STEP по коду сравнения",
    summary="По коду сравнения открыть проверенный предпросмотр без записи модели.",
    isolate=True, memory_headroom_mb=FOREIGN_MESH_HEADROOM_MB)
async def step_open_comparison(project: Project, comparison_id: str) -> dict[str, Any]:
    from engenio.build.cache import BuildCache
    from engenio.io.step_candidate import open_review, reviewed
    from engenio.io.step_report import _read

    def run():
        root = project_root_only(project)
        with BuildCache(root / ".engenio" / "cache") as cache:
            item = _read(cache, comparison_id)
            if not isinstance(item, dict) or item.get("schema") != "comparison-2":
                raise ValueError("Нужен код сравнения. Повторите проверку варианта.")
            model = item["summary"]["model"]
            _, base, meta, source, digest, index = _step_source(project, model)
            assembly, names = _assembly_names(root, base, meta, digest)
            manifest, result = reviewed(cache, root, assembly, names, digest, index, model, comparison_id)
            return open_review(cache, source, digest, index, manifest, result, comparison_id)

    return _guard(run)


@op("step_confirm_candidate", cli=False, mcp=False, title="Подтвердить и сохранить вариант STEP",
    summary="После подтверждения в окне повторно проверить STEP и записать отдельную копию с отчётом.",
    danger="mutates", isolate=True, memory_headroom_mb=FOREIGN_MESH_HEADROOM_MB)
async def step_confirm_candidate(
    project: Project, model: str, peer: str, candidate_id: str, comparison_id: str,
    confirmed: bool, min_clearance_mm: float | None = None, max_axis_offset_mm: float | None = None,
) -> dict[str, Any]:
    import hashlib
    import tempfile

    from engenio.build.cache import BuildCache
    from engenio.io.step_candidate import build_variant, reviewed, verify_saved
    from engenio.io.step_review import review_bodies

    def run():
        if confirmed is not True:
            raise ValueError("Подтвердите сохранение в окне.")
        root, base, meta, source, digest, index = _step_source(project, model)
        if base.is_symlink():
            raise ValueError("Недопустимый каталог моделей.")
        assembly, names = _assembly_names(root, base, meta, digest)
        with BuildCache(root / ".engenio" / "cache") as cache:
            manifest, result = reviewed(cache, root, assembly, names, digest, index, model, comparison_id)
            if result["identity"] != [candidate_id, peer, min_clearance_mm, max_axis_offset_mm]:
                raise ValueError("Вариант, пара или требования изменились. Повторите сравнение.")
            summary = result["summary"]
            if not summary["can_confirm"]:
                raise ValueError("Проверка не позволяет сохранить вариант. Изучите отчёт.")
            # Повторный клик или доставка того же ответа не создают новую копию.
            name = model[:44] + "_edit_" + comparison_id[:12]
            archived = base / (".undo-" + name)
            if (base / name).exists() or archived.exists() or archived.is_symlink():
                raise ValueError("Этот вариант уже сохранялся. Проверьте историю правок.")
            bodies = review_bodies(source, digest)
            params = manifest["params"]
            with tempfile.NamedTemporaryFile(suffix=".step", delete=False) as temp:
                output = Path(temp.name)
            try:
                _, stats, _, token = build_variant(bodies[index], params, output)
                if token != manifest["token"]:
                    raise ValueError("Вариант изменился. Повторите предпросмотр.")
                face = params[3][0] if isinstance(params[3], list) else params[3]
                copy_digest = hashlib.sha256(output.read_bytes()).hexdigest()
                edit = dict(original=model, revision=params[2], face_index=face, **stats)

                def verify(path):
                    rows = verify_saved(cache, path, bodies, index, names, manifest, result, stats)
                    _, current_base, current, _, current_digest, current_index = _step_source(project, model)
                    if (current_digest != digest or current_index != index or current_base.is_symlink()
                            or _assembly_names(root, current_base, current, digest) != (assembly, names)
                            or hashlib.sha256(path.read_bytes()).hexdigest() != copy_digest):
                        raise ValueError("Сборка или копия изменилась во время проверки.")
                    reviewed(cache, root, assembly, names, digest, index, model, comparison_id)
                    receipt = dict(summary, comparison_id=comparison_id, preview_id=token,
                                   saved=True, can_confirm=False, copy_digest=copy_digest,
                                   instance_index=index, confirmed_in_window=True)
                    return dict(step_comparison=receipt, step_neighbors=rows)

                stored = _store_model(root, name, source=output, mesh=None, repair_level="none",
                                      meta_extra=dict(source=name + ".step", digest=copy_digest, step_resize=edit),
                                      verify_step=verify)
                return dict(copy=name, undo_id=_copy_stamp(stored["folder"]), saved=True,
                            comparison_id=comparison_id, path=f"imported/{name}/source.step",
                            report=f"Вариант повторно проверен. Копия {name} и отчёт сохранены.")
            finally:
                output.unlink(missing_ok=True)

    return _guard(run)


def _edit_hole(project, model, revision, face_index, diameter_mm, preview_id, min_wall_mm,
               action="resize", point=None, depth_mm=0.):
    import hashlib
    import tempfile
    from uuid import uuid4

    from engenio.build.cache import BuildCache
    from engenio.io.step_candidate import build_variant, remember
    from engenio.io.step_review import review_bodies

    def run():
        root, base, meta, source, digest, index = _step_source(project, model)
        if preview_id and meta.get("assembly_id"):
            raise ValueError("Для сборки сравните вариант и подтвердите сохранение в окне Engenio.")
        if revision != f"{digest}:{index}" or base.is_symlink():
            raise ValueError("Источник изменился. Повторите анализ.")
        bodies = review_bodies(source, digest)
        if type(index) is not int or not 0 <= index < len(bodies):
            raise ValueError("Компонент не найден.")
        with tempfile.NamedTemporaryFile(suffix=".step", delete=False) as temp:
            output = Path(temp.name)
        try:
            params = [action, model, revision, face_index, float(diameter_mm), float(min_wall_mm), point, depth_mm]
            _, stats, data, token = build_variant(bodies[index], params, output)
            if not preview_id:
                extra = {}
                with BuildCache(root / ".engenio" / "cache") as cache:
                    blob = cache.put_blob(data, "json", kind="step-inspect")
                    if meta.get("assembly_id"):
                        assembly, names = _assembly_names(root, base, meta, digest)
                        if len(bodies) > 1 and set(names) == set(range(len(bodies))):
                            extra["candidate_id"] = remember(cache, root, assembly, names, params, token)
                        else:
                            extra["comparison_error"] = "Неполная сборка. Сравнение недоступно."
                if action == "move":
                    label = (f"Отверстий — {stats['count']}. Смещение XYZ {point} мм. "
                             f"Минимальная стенка {stats['wall_mm']:g} мм.")
                elif action == "batch":
                    label = f"Отверстий — {stats['count']}, новый Ø{diameter_mm:g} мм. Минимальная стенка {stats['wall_mm']:g} мм."
                else:
                    label = {"add": f"Новое отверстие Ø{diameter_mm:g} мм",
                             "remove": f"Заполнение отверстия Ø{stats['old_mm']:g} мм",
                             "resize": f"Ø{stats['old_mm']:g} → Ø{diameter_mm:g} мм"}[action]
                    label += f". Глубина {stats['depth_mm']:g} мм."
                return dict(stats, **extra, preview_id=token, url=f"/obj/{blob}.json",
                            report=f"Предпросмотр. {label} " + (
                                "Сравните вариант и подтвердите запись в окне." if meta.get("assembly_id")
                                else "Для сохранения копии требуется подтверждение."))
            if token != preview_id:
                raise ValueError("Предпросмотр не совпадает. Повторите проверку.")
            name = model[:44] + "_edit_" + uuid4().hex[:12]
            if (base / name).exists() or (base / name).is_symlink():
                raise ValueError("Имя копии занято.")
            meta = dict(source=name + ".step", digest=hashlib.sha256(output.read_bytes()).hexdigest(),
                        step_resize=dict(original=model, revision=revision, face_index=face_index[0] if action in ("batch", "move") else face_index, **stats))
            stored = _store_model(root, name, source=output, mesh=None, meta_extra=meta,
                                  repair_level="none")
            return dict(stats, copy=name, undo_id=_copy_stamp(stored["folder"]),
                        path=f"imported/{name}/source.step", report=f"Сохранена STEP-копия {name}.")

        finally:
            output.unlink(missing_ok=True)

    return _guard(run)


@op("step_resize_undo", cli_name="step-resize-undo", group="чужие модели",
    danger="mutates", isolate=True, memory_headroom_mb=FOREIGN_MESH_HEADROOM_MB,
    title="Отменить сохранение STEP-копии",
    summary="Убрать неизменённую копию из списка моделей и сохранить её в скрытом каталоге проекта.")
async def step_resize_undo(
    project: Project,
    model: Annotated[str, Arg(help="имя копии из поля copy")],
    undo_id: Annotated[str, Arg(help="undo_id операции сохранения")],
) -> dict[str, Any]:
    from engenio.build.imported import used_by

    def run():
        root, base, meta, _, _, _ = _step_source(project, model)
        folder = base / model
        if (base.is_symlink() or folder.is_symlink() or not meta.get("step_resize")
                or not re.fullmatch(r".+_edit_[0-9a-f]{12}", model)
                or _copy_stamp(folder) != undo_id or used_by(root, model)):
            raise ValueError("Копия изменена или используется в проекте. Отмена невозможна.")
        target = base / (".undo-" + model)
        if target.exists() or target.is_symlink():
            raise ValueError("Архив копии уже существует.")
        receipt = folder / ".resize-stamp"
        if not receipt.exists():
            receipt.write_text(undo_id, encoding="ascii")
        folder.rename(target)
        return dict(path=str(target.relative_to(root)), report="Копия убрана из списка моделей.")

    return _guard(run)


def _resize_record(folder, model):
    import json
    from engenio.build.imported import NAME_RE

    if (not NAME_RE.fullmatch(model) or not re.fullmatch(r".+_edit_[0-9a-f]{12}", model)
            or folder.is_symlink() or not (folder / ".resize-stamp").is_file()):
        raise ValueError("Неизвестная операция STEP.")
    stamp = _copy_stamp(folder)
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    edit = meta["step_resize"]
    if meta["name"] != model:
        raise ValueError("Имя копии изменилось.")
    comparison = meta.get("step_comparison")
    if edit.get("action") == "move":
        return dict(model=model, undo_id=stamp, original=edit["original"], time=meta["imported"], comparison=comparison,
                    action="move", members=edit["members"], offset_mm=edit["offset_mm"])
    if edit.get("action") == "batch":
        return dict(model=model, undo_id=stamp, original=edit["original"], time=meta["imported"], comparison=comparison,
                    action="batch", members=edit["members"], new_mm=edit["new_mm"])
    return dict(model=model, undo_id=stamp, original=edit["original"], time=meta["imported"], comparison=comparison,
                action=edit.get("action", "resize"), depth_mm=edit["depth_mm"],
                old_mm=edit["old_mm"], new_mm=edit["new_mm"], face_index=edit["face_index"])


@op("step_resize_history", cli_name="step-resize-history", group="чужие модели",
    isolate=True, title="История правок STEP",
    summary="Сохранённые и отменённые правки отверстий в проекте.")
async def step_resize_history(project: Project) -> dict[str, Any]:
    from engenio.build.imported import imported_dir

    def run():
        base = imported_dir(project_root_only(project))
        if base.is_symlink():
            raise ValueError("Недопустимый каталог моделей.")
        items = []
        unavailable = []
        for folder in base.glob("*_edit_*"):
            model = folder.name.removeprefix(".undo-")
            if folder.is_symlink() or not (folder / ".resize-stamp").is_file():
                continue
            try:
                items.append(dict(_resize_record(folder, model), undone=folder.name != model))
            except (ValueError, KeyError, TypeError, OSError):
                unavailable.append(model)
        items.sort(key=lambda row: row["time"], reverse=True)
        return dict(items=items, unavailable=unavailable, report=f"Правок STEP в истории — {len(items)}.")

    return _guard(run)


@op("step_resize_redo", cli_name="step-resize-redo", group="чужие модели",
    danger="mutates", isolate=True, title="Вернуть STEP-копию",
    summary="Восстановить сохранённую версию STEP без перезаписи других моделей.")
async def step_resize_redo(
    project: Project,
    model: Annotated[str, Arg(help="имя отменённой копии")],
    undo_id: Annotated[str, Arg(help="идентификатор из step_resize_history")],
) -> dict[str, Any]:
    from engenio.build.imported import imported_dir

    def run():
        base = imported_dir(project_root_only(project))
        folder = base / (".undo-" + model)
        target = base / model
        if base.is_symlink() or _resize_record(folder, model)["undo_id"] != undo_id:
            raise ValueError("Архив копии изменён.")
        if target.exists() or target.is_symlink():
            raise ValueError("Имя копии уже занято.")
        folder.rename(target)
        return dict(copy=model, undo_id=undo_id, report=f"Копия {model} восстановлена.")

    return _guard(run)
