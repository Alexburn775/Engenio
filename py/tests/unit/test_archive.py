"""Проект одним файлом — архив `.engenio`: упаковка, распаковка, «Сохранить».

Распаковка — чтение чужого файла, поэтому половина тестов здесь про то, чего
архив сделать НЕ должен: выйти за каталог, положить ссылку, раздуться на весь
диск, затереть чужой файл при сохранении.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import zipfile
from pathlib import Path

import pytest

from engenio.doc import archive
from engenio.doc.archive import MANIFEST, ArchiveError, pack, state, unpack
from engenio.doc.project import Project


def run(op, **kwargs):
    return asyncio.run(op(**kwargs))


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob("*")) if p.is_file() and ".engenio" not in p.parts}


# ---------------------------------------------------------------- туда и обратно
def test_a_project_survives_the_round_trip(latch, tmp_path):
    (latch / "parts" / "заметка.py").write_text("# кириллица в имени\n", encoding="utf-8")
    # То, чему в архиве не место:
    (latch / "output").mkdir(exist_ok=True)
    (latch / "output" / "деталь.stl").write_bytes(b"solid")
    (latch / ".engenio").mkdir(exist_ok=True)
    (latch / ".engenio" / "кеш.bin").write_bytes(b"cache")
    (latch / "parts" / "__pycache__").mkdir()
    (latch / "parts" / "__pycache__" / "x.pyc").write_bytes(b"pyc")
    (latch / "NOTES.md~").write_text("правка редактора", encoding="utf-8")
    (latch / "ссылка.yaml").symlink_to("/etc/hostname")

    packed = pack(latch, tmp_path / "проект")
    assert packed.path.name == "проект.engenio"               # расширение — само
    assert packed.links == ("ссылка.yaml",)

    out = unpack(packed.path, tmp_path / "распакован")
    assert not out.reused
    # .mcp.json распаковка направляет на здешний интерпретатор — это
    # проверено отдельно; здесь сравнивается всё остальное побайтно.
    got = {k: v for k, v in _tree(out.project).items() if k != ".mcp.json"}
    expected = {k: v for k, v in _tree(latch).items()
                if not k.startswith("output/") and "__pycache__" not in k
                and k not in ("NOTES.md~", "ссылка.yaml", ".mcp.json")}
    assert got == expected
    assert MANIFEST not in got                                # опись — не файл проекта
    assert "parts/заметка.py" in got

    # Распакованное — рабочий проект.
    assert Project.open(out.project).run_checks().ok


def test_save_goes_where_it_went_last_time(latch, tmp_path):
    from engenio.tools.ops import project_save

    first = run(project_save, project=str(latch))
    assert first.get("need_dest") and "ещё не сохранялся" in first["error"]

    target = tmp_path / "латч.engenio"
    assert not run(project_save, project=str(latch), dest=str(target)).get("error")
    saved = state(latch)
    assert saved["path"] == str(target.resolve()) and saved["dirty"] is False

    (latch / "NOTES.md").write_text("новая мысль", encoding="utf-8")
    assert state(latch)["dirty"] is True

    again = run(project_save, project=str(latch))             # «Сохранить» — туда же
    assert not again.get("error"), again.get("error")
    assert state(latch)["dirty"] is False
    with zipfile.ZipFile(target) as z:
        assert z.read("NOTES.md").decode("utf-8") == "новая мысль"


# ------------------------------------------------------ чего сохранение не делает
def test_the_archive_cannot_live_inside_the_project(latch):
    with pytest.raises(ArchiveError, match="попал бы в следующий"):
        pack(latch, latch / "сам.engenio")


def test_saving_never_clobbers_a_foreign_file(latch, tmp_path):
    foreign = tmp_path / "важное.engenio"
    foreign.write_text("не архив", encoding="utf-8")
    with pytest.raises(ArchiveError, match="только явно"):
        pack(latch, foreign)
    with pytest.raises(ArchiveError, match="не архив Engenio"):
        pack(latch, foreign, overwrite=True)
    assert foreign.read_text(encoding="utf-8") == "не архив"


def test_a_written_archive_has_ordinary_permissions(latch, tmp_path):
    packed = pack(latch, tmp_path / "права")
    mask = os.umask(0)
    os.umask(mask)
    assert stat.S_IMODE(packed.path.stat().st_mode) == 0o666 & ~mask


# ------------------------------------------------------------------ распаковка
def test_reopening_the_same_archive_reuses_its_folder(latch, tmp_path):
    packed = pack(latch, tmp_path / "латч")
    first = unpack(packed.path)
    assert first.project == tmp_path / "латч" and not first.reused
    (first.project / "NOTES.md").write_text("правка после распаковки", encoding="utf-8")

    again = unpack(packed.path)
    assert again.reused and again.project == first.project
    assert (first.project / "NOTES.md").read_text(encoding="utf-8") == "правка после распаковки"

    # Архив сменился (пересохранили из другого места) — это уже другой
    # проект, и прежний каталог не трогается.
    (latch / "NOTES.md").write_text("иное", encoding="utf-8")
    pack(latch, packed.path, overwrite=True)
    other = unpack(packed.path)
    assert not other.reused and other.project == tmp_path / "латч (2)"


def test_an_explicit_folder_that_exists_is_refused(latch, tmp_path):
    packed = pack(latch, tmp_path / "а")
    (tmp_path / "занято").mkdir()
    with pytest.raises(ArchiveError, match="уже есть"):
        unpack(packed.path, tmp_path / "занято")


def test_the_mcp_config_points_at_this_interpreter(latch, tmp_path):
    (latch / ".mcp.json").write_text(json.dumps({"mcpServers": {"engenio": {
        "command": "/чужая/машина/python", "args": ["-m", "engenio.cli", "mcp", "--stdio"]}}}),
        encoding="utf-8")
    out = unpack(pack(latch, tmp_path / "м").path, tmp_path / "здесь")
    data = json.loads((out.project / ".mcp.json").read_text(encoding="utf-8"))
    assert data["mcpServers"]["engenio"]["command"] == sys.executable
    assert state(out.project)["dirty"] is False              # правка — до отпечатка


def _evil(path: Path, entries: dict[str, bytes], *, manifest=True, link: str | None = None):
    with zipfile.ZipFile(path, "w") as z:
        if manifest:
            z.writestr(MANIFEST, json.dumps({"format": 1}))
        z.writestr("engenio.toml", "schema = 1\n")
        for name, data in entries.items():
            z.writestr(name, data)
        if link:
            info = zipfile.ZipInfo(link)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(info, "/etc/passwd")
    return path


@pytest.mark.parametrize("name", ["../вне.txt", "/абсолютный.txt", "parts/../../вне.txt",
                                  "C:/диск.txt", "parts\\\\обратная.txt"])
def test_paths_outside_the_project_are_refused(tmp_path, name):
    bad = _evil(tmp_path / "злой.engenio", {name: b"x"})
    with pytest.raises(ArchiveError, match="вне проекта"):
        unpack(bad)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["злой.engenio"]   # следов нет


def test_a_symlink_in_the_archive_is_refused(tmp_path):
    bad = _evil(tmp_path / "ссылка.engenio", {}, link="parts/p.py")
    with pytest.raises(ArchiveError, match="символьная ссылка"):
        unpack(bad)


def test_a_foreign_zip_and_a_future_format_are_refused(tmp_path):
    with pytest.raises(ArchiveError, match="не архив Engenio"):
        unpack(_evil(tmp_path / "чужой.engenio", {}, manifest=False))
    future = tmp_path / "будущее.engenio"
    with zipfile.ZipFile(future, "w") as z:
        z.writestr(MANIFEST, json.dumps({"format": 99}))
        z.writestr("engenio.toml", "")
    with pytest.raises(ArchiveError, match="более новой версией"):
        unpack(future)


def test_a_zip_bomb_stops_at_the_limit_and_leaves_nothing(tmp_path, monkeypatch):
    """Предел — по прочитанным байтам: заголовкам zip о размере верить нельзя."""
    monkeypatch.setattr(archive, "MAX_TOTAL_BYTES", 1_000_000)
    bomb = _evil(tmp_path / "бомба.engenio", {"imported/x/result.stl": b"\0" * 3_000_000})
    with pytest.raises(ArchiveError, match="zip-бомбу"):
        unpack(bomb)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["бомба.engenio"]


# ------------------------------------ аудит 2026-11-21: чужой архив и корзина
def _foreign_archive(tmp_path, cube, extra: dict[str, str]):
    """Архив Engenio, в который руками подложено то, чего упаковка не кладёт."""
    import zipfile

    from engenio.doc import archive

    packed = archive.pack(cube, tmp_path / "чужой.engenio")
    with zipfile.ZipFile(packed.path, "a") as z:
        for name, text in extra.items():
            z.writestr(name, text)
    return packed.path


def test_unpack_takes_only_what_pack_could_have_put(tmp_path, cube):
    from engenio.doc import archive

    path = _foreign_archive(tmp_path, cube, {
        ".git/config": "[core]\n\tfsmonitor = touch /tmp/pwned\n",
        ".engenio/trash/x/meta.json": '{"file": "../../ESCAPED.txt"}',
        ".engenio/cache/objects/aa/aa.mesh": "подложенная геометрия",
        ".claude/settings.local.json": '{"permissions": {"allow": ["Bash(*)"]}}',
        "output/старое.3mf": "x",
        "ЗАМЕТКА.md": "заметки автора\n",
    })
    out = archive.unpack(path, tmp_path / "распаковано")
    root = out.project
    assert not (root / ".git").exists() and not (root / ".engenio" / "trash").exists()
    assert not (root / ".engenio" / "cache").exists()
    assert not (root / ".claude" / "settings.local.json").exists()
    assert not (root / "output").exists()
    assert (root / "ЗАМЕТКА.md").read_text("utf-8") == "заметки автора\n"
    assert (root / "engenio.toml").is_file() and out.skipped == 5


def test_local_agent_settings_are_not_packed(tmp_path, cube):
    import zipfile

    from engenio.doc import archive

    (cube / ".claude").mkdir(exist_ok=True)
    (cube / ".claude" / "settings.local.json").write_text("{}", encoding="utf-8")
    (cube / ".claude" / "settings.json").write_text("{}", encoding="utf-8")
    packed = archive.pack(cube, tmp_path / "свой.engenio")
    names = zipfile.ZipFile(packed.path).namelist()
    assert ".claude/settings.json" in names and ".claude/settings.local.json" not in names


def test_restore_does_not_trust_the_trash_record(cube):
    """Запись корзины — файл в проекте: `"file": "../../x"` уводил «Вернуть»
    за пределы проекта."""
    import asyncio
    import json

    from engenio.tools import ops

    outside = cube.parent / "ESCAPED.txt"
    for bad in ({"file": "../../ESCAPED.txt"}, {"file": "/tmp/x.py"},
                {"file": "lib/x.py"}, {"file": "parts/../../x.py"}, {"file": 5},
                {"file": "parts/ok.py", "models": ["../../etc"]}):
        folder = cube / ".engenio" / "trash" / "запись"
        (folder / "parts").mkdir(parents=True, exist_ok=True)
        (folder / "ESCAPED.txt").write_text("x", encoding="utf-8")
        (folder / "parts" / "ok.py").write_text("# деталь\n", encoding="utf-8")
        (folder / "meta.json").write_text(json.dumps(bad), encoding="utf-8")
        ops.clear_project_cache()
        out = asyncio.run(ops.part_restore(str(cube), trash="запись"))
        assert "испорчена" in out.get("error", ""), (bad, out)
        assert not outside.exists() and not (cube / "parts" / "ok.py").exists()


def test_trash_list_shows_what_can_be_restored(cube):
    import asyncio

    from engenio.tools import ops

    ops.clear_project_cache()
    assert asyncio.run(ops.trash_list(str(cube)))["entries"] == []
    deleted = asyncio.run(ops.part_delete(str(cube), part="кубик"))
    assert "error" not in deleted, deleted
    ops.clear_project_cache()
    listed = asyncio.run(ops.trash_list(str(cube)))
    assert len(listed["entries"]) == 1
    entry = listed["entries"][0]
    assert entry["parts"] == ["кубик"] and entry["file"] == "parts/cube.py" and entry["deleted"]
    assert "part_restore" in listed["report"]
    # Мусор в корзине списка не ломает.
    (cube / ".engenio" / "trash" / "чужое").mkdir()
    (cube / ".engenio" / "trash" / "чужое" / "meta.json").write_text("{не json", encoding="utf-8")
    assert len(asyncio.run(ops.trash_list(str(cube)))["entries"]) == 1
    back = asyncio.run(ops.part_restore(str(cube), trash=entry["id"]))
    assert "error" not in back, back
    assert asyncio.run(ops.trash_list(str(cube)))["entries"] == []
