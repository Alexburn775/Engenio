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
