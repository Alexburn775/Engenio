"""Распознавание отверстий и границы достоверности после обмена STEP."""
import asyncio
import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from engenio.io.step import inspect_body
from engenio.io.step_holes import find_holes
from engenio.io.step_review import cache_session, review_bodies


@unittest.skipUnless(importlib.util.find_spec("OCP"), "Нужен OpenCASCADE")
class StepHolesTests(unittest.TestCase):
    def setUp(self):
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox

        self.box = BRepPrimAPI_MakeBox(30, 30, 10).Shape()

    @staticmethod
    def pin(x=10, y=10, z=-1, height=12, radius=2, direction=(0, 0, 1)):
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
        from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

        return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, y, z), gp_Dir(*direction)),
                                      radius, height).Shape()

    @staticmethod
    def cut(body, tool):
        from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut

        return BRepAlgoAPI_Cut(body, tool).Shape()

    def test_through_blind_and_external(self):
        through = self.cut(self.box, self.pin())
        body = self.cut(through, self.pin(x=20, z=4, height=7, radius=3))
        result = find_holes(body)
        self.assertEqual(result["inner_cylinder_faces"], 2)
        by_kind = {item["kind"]: item for item in result["items"]}
        self.assertAlmostEqual(by_kind["through"]["diameter_mm"], 4)
        self.assertAlmostEqual(by_kind["through"]["depth_mm"], 10)
        self.assertAlmostEqual(by_kind["blind"]["diameter_mm"], 6)
        self.assertAlmostEqual(by_kind["blind"]["depth_mm"], 6)
        faces = inspect_body(body)["faces"]
        for item in result["items"]:
            self.assertEqual(faces[item["face_index"]]["kind"], "Внутренний цилиндр")
        pin = find_holes(self.pin())
        self.assertEqual(pin["items"], [])
        self.assertEqual(pin["outer_cylinder_faces"], 1)

    def test_pipe_and_intersecting_bores(self):
        pipe = self.cut(self.pin(z=0, height=10, radius=5), self.pin())
        rows = find_holes(pipe)["items"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "through")
        body = self.cut(self.cut(self.box, self.pin()), self.pin(x=-1, y=10, z=5,
                          height=32, direction=(1, 0, 0)))
        crossed = find_holes(body)["items"]
        self.assertTrue(crossed)
        self.assertTrue(all(row["kind"] == "candidate" for row in crossed))

    def test_rotated_and_reverse_axis(self):
        body = self.cut(self.box, self.pin(x=-1, y=15, z=5, height=32, direction=(1, 0, 0)))
        self.assertEqual(find_holes(body)["items"][0]["kind"], "through")
        body = self.cut(self.box, self.pin(z=11, height=5, direction=(0, 0, -1)))
        row = find_holes(body)["items"][0]
        self.assertEqual(row["kind"], "blind")
        self.assertAlmostEqual(row["depth_mm"], 4)

    def test_uncertain_geometry(self):
        cavity = self.cut(self.box, self.pin(z=3, height=4))
        notch = self.cut(self.box, self.pin(x=0))
        stepped = self.cut(self.cut(self.box, self.pin()), self.pin(z=7, height=4, radius=4))
        for body in (cavity, notch, stepped):
            with self.subTest(body=body):
                rows = find_holes(body)["items"]
                self.assertTrue(rows)
                self.assertTrue(all(row["kind"] == "candidate" and "depth_mm" not in row
                                    for row in rows))

    def test_pagination(self):
        body = self.cut(self.cut(self.box, self.pin()), self.pin(x=20))
        page = find_holes(body, limit=1)
        self.assertEqual(page["next_offset"], 1)
        other = find_holes(body, offset=1, limit=1)
        self.assertIsNone(other["next_offset"])
        self.assertNotEqual(page["items"][0]["face_index"], other["items"][0]["face_index"])
        self.assertRaises(ValueError, find_holes, body, -1)
        self.assertRaises(ValueError, find_holes, body, 0, 101)

    def test_step_roundtrip_revision_and_registry(self):
        from OCP.IFSelect import IFSelect_RetDone
        from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
        from engenio.tools.ops_models import step_holes
        from engenio.tools.registry import OPS, validate_args

        with tempfile.TemporaryDirectory() as folder, cache_session():
            root = Path(folder)
            (root / "engenio.toml").touch()
            imported = root / "imported" / "part"
            imported.mkdir(parents=True)
            source = imported / "source.step"
            writer = STEPControl_Writer()
            writer.Transfer(self.cut(self.box, self.pin()), STEPControl_AsIs)
            self.assertEqual(writer.Write(str(source)), IFSelect_RetDone)
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            (imported / "meta.json").write_text(json.dumps(dict(digest=digest, step={"faces": 7})))
            spec = OPS["step_holes"]
            self.assertTrue(spec.isolate and spec.mcp and spec.cli and spec.danger == "safe")
            args = validate_args(spec, dict(project=folder, model="part"))
            data = asyncio.run(step_holes(**args))
            self.assertEqual(data["revision"], digest + ":0")
            self.assertEqual(data["items"][0]["kind"], "through")
            cached = review_bodies(source, digest)[0]
            self.assertEqual(find_holes(cached)["items"], data["items"])
            self.assertEqual(inspect_body(cached)["faces"][data["items"][0]["face_index"]]["kind"],
                             "Внутренний цилиндр")
            self.assertIn("error", asyncio.run(step_holes(**{**args, "revision": "old"})))
            source.write_bytes(b"changed")
            self.assertIn("error", asyncio.run(step_holes(**args)))

    def test_resize_both_directions_and_limits(self):
        from engenio.io.step_resize import resize_hole

        part = self.cut(self.cut(self.box, self.pin()), self.pin(x=17))
        row = min(find_holes(part)["items"], key=lambda h: h["axis_start_mm"][0])
        face = row["face_index"]
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "copy.step"
            for diameter in (6., 3.):
                edited, stats = resize_hole(part, face, diameter, out)
                self.assertEqual(stats["new_mm"], diameter)
                rows = find_holes(edited)["items"]
                self.assertEqual(sorted(round(v["diameter_mm"], 6) for v in rows),
                                 sorted([4., diameter]))
                self.assertEqual(stats["volume_change_mm3"] < 0, diameter > 4)
            for diameter in (0., -1., 4., float("nan"), float("inf"), 12., 24.):
                with self.assertRaises(ValueError):
                    resize_hole(part, face, diameter, out)
            blind = self.cut(self.box, self.pin(z=4, height=7))
            with self.assertRaises(ValueError):
                resize_hole(blind, find_holes(blind)["items"][0]["face_index"], 5., out)
            with self.assertRaises(ValueError):
                resize_hole(part, -1, 5., out)

    def test_resize_copy_preview_and_undo(self):
        from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
        from engenio.tools.ops_models import step_holes, step_resize_hole, step_resize_undo

        with tempfile.TemporaryDirectory() as folder, cache_session():
            root = Path(folder)
            (root / "engenio.toml").touch()
            imported = root / "imported" / "part"
            imported.mkdir(parents=True)
            source = imported / "source.step"
            writer = STEPControl_Writer()
            writer.Transfer(self.cut(self.box, self.pin()), STEPControl_AsIs)
            writer.Write(str(source))
            original = source.read_bytes()
            digest = hashlib.sha256(original).hexdigest()
            (imported / "meta.json").write_text(json.dumps(dict(digest=digest, step={"faces": 7})))
            row = asyncio.run(step_holes(folder, "part"))["items"][0]
            args = [folder, "part", digest + ":0", row["face_index"]]
            preview = asyncio.run(step_resize_hole(*args, 6.))
            token = preview["preview_id"]
            self.assertIn("error", asyncio.run(step_resize_hole(*args, 5., token)))
            self.assertIn("error", asyncio.run(step_resize_hole(folder, "part", "old", 6, 6.)))
            self.assertEqual(list(imported.parent.iterdir()), [imported])
            saved = asyncio.run(step_resize_hole(*args, 6., token))
            copy = saved["copy"]
            self.assertAlmostEqual(asyncio.run(step_holes(folder, copy))["items"][0]["diameter_mm"], 6.)
            self.assertEqual(source.read_bytes(), original)
            undo = (folder, copy, saved["undo_id"])
            self.assertIn("error", asyncio.run(step_resize_undo(folder, copy, "wrong")))
            extra = imported.parent / copy / "extra"
            extra.touch()
            self.assertIn("error", asyncio.run(step_resize_undo(*undo)))
            extra.unlink()
            result = asyncio.run(step_resize_undo(*undo))
            self.assertTrue((root / result["path"] / "source.step").exists())
            self.assertFalse((root / saved["path"]).exists())
            self.assertEqual(source.read_bytes(), original)
            from engenio.tools.ops_models import step_resize_history, step_resize_redo
            self.assertTrue(asyncio.run(step_resize_history(folder))["items"][0]["undone"])
            dest = imported.parent / copy
            dest.mkdir()
            self.assertIn("error", asyncio.run(step_resize_redo(*undo)))
            dest.rmdir()
            self.assertEqual(asyncio.run(step_resize_redo(*undo))["copy"], copy)
            self.assertFalse(asyncio.run(step_resize_history(folder))["items"][0]["undone"])
            (dest / "result.stl").write_bytes(b"modified")
            self.assertEqual(asyncio.run(step_resize_history(folder))["unavailable"], [copy])
            self.assertIn("error", asyncio.run(step_resize_undo(*undo)))

    def test_split_cylinder_step_roundtrip(self):
        import math
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
        from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
        from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
        from engenio.io.step import _components
        from engenio.io.step_resize import resize_hole

        part = self.box
        for sign in (-1, 1):
            axis = gp_Ax2(gp_Pnt(10, 10, -1), gp_Dir(0, 0, 1), gp_Dir(sign, 0, 0))
            part = self.cut(part, BRepPrimAPI_MakeCylinder(axis, 2., 12., math.pi).Shape())
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "split.step"
            writer = STEPControl_Writer()
            writer.Transfer(part, STEPControl_AsIs)
            writer.Write(str(source))
            body = _components(source)[0][0]
            row, = find_holes(body)["items"]
            self.assertEqual(row["kind"], "through")
            self.assertEqual(len(row["face_indices"]), 2)
            for i, d in zip(row["face_indices"], (3., 6.)):
                _, stats = resize_hole(body, i, d, Path(folder) / "copy.step")
                self.assertAlmostEqual(stats["wall_mm"], 10 - d / 2)

    def test_two_walls(self):
        from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
        from OCP.gp import gp_Pnt
        from engenio.io.step_resize import resize_hole

        def block(z, width, height):
            return BRepPrimAPI_MakeBox(gp_Pnt(0, 0, z), width, 30, height).Shape()

        body = BRepAlgoAPI_Fuse(block(0, 30, 4), block(4, 3, 12)).Shape()
        body = BRepAlgoAPI_Fuse(body, block(16, 30, 4)).Shape()
        for z, count in ((15, 1), (-1, 2)):
            part = self.cut(body, self.pin(z=z, height=22-z))
            rows = find_holes(part)["items"]
            self.assertEqual(len(rows), count)
            for row in rows:
                self.assertEqual(row["kind"], "through")
                self.assertAlmostEqual(row["depth_mm"], 4)
            with tempfile.TemporaryDirectory() as folder:
                edited, _ = resize_hole(part, rows[0]["face_index"], 6., Path(folder) / "part.step")
                diameters = sorted(round(r["diameter_mm"], 6) for r in find_holes(edited)["items"])
                self.assertEqual(diameters, [4., 6.] if count == 2 else [6.])

    def test_wall_limit(self):
        from engenio.io.step_resize import resize_hole

        part = self.cut(self.box, self.pin(x=3.05))
        idx = find_holes(part)["items"][0]["face_index"]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "copy.step"
            with self.assertRaisesRegex(ValueError, "0.05"):
                resize_hole(part, idx, 6., path)
            _, stats = resize_hole(part, idx, 6., path, 0.04)
            self.assertAlmostEqual(stats["wall_mm"], 0.05)
            for limit in (-1., float("nan"), float("inf")):
                self.assertRaises(ValueError, resize_hole, part, idx, 6., path, limit)
