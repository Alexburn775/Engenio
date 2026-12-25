"""Проверка чтения STEP без запуска окна."""
import importlib.util
import tempfile
import unittest
from pathlib import Path

import numpy as np

from engenio.io.step import read_step


@unittest.skipUnless(importlib.util.find_spec("OCP"), "Нужен OpenCASCADE")
class StepTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "деталь.STP"

    def write(self, *bodies):
        from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
        from OCP.IFSelect import IFSelect_RetDone

        writer = STEPControl_Writer()
        for body in bodies:
            self.assertEqual(writer.Transfer(body, STEPControl_AsIs), IFSelect_RetDone)
        self.assertEqual(writer.Write(str(self.path)), IFSelect_RetDone)

    def test_box(self):
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
        from OCP.gp import gp_Pnt

        self.write(BRepPrimAPI_MakeBox(gp_Pnt(-8, 7, 3), 10., 20., 30.).Shape())
        vertices, faces, info = read_step(self.path)
        np.testing.assert_allclose(info["size_mm"], [10, 20, 30])
        np.testing.assert_allclose(vertices.min(axis=0), [-8, 7, 3])
        self.assertAlmostEqual(info["volume_mm3"], 6000)
        self.assertEqual(info["faces"], 6)
        a, b, c = vertices[faces].transpose(1, 0, 2)
        self.assertAlmostEqual(np.sum(a * np.cross(b, c)) / 6, 6000)

    def test_cylinder(self):
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder

        self.write(BRepPrimAPI_MakeCylinder(5., 20.).Shape())
        _, _, info = read_step(self.path)
        self.assertAlmostEqual(info["volume_mm3"], np.pi * 500, places=5)

    def test_multiple_solids(self):
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox

        self.write(*(BRepPrimAPI_MakeBox(i, i, i).Shape() for i in (5., 8.)))
        with self.assertRaisesRegex(ValueError, "одним телом"):
            read_step(self.path)

    def test_component_layout(self):
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
        from OCP.gp import gp_Pnt
        from engenio.io.step import read_components
        from engenio.doc.bedlayout import arrange_assembly

        self.write(*(BRepPrimAPI_MakeBox(gp_Pnt(-8, 7, z), 10., 20., 3.).Shape()
                     for z in (4., 14.)))
        bodies = read_components(self.path)
        self.assertEqual(len(bodies), 2)
        bounds = [(v.min(axis=0), v.max(axis=0)) for v, _, _ in bodies]
        plan, shift = arrange_assembly(bounds, (100, 100, 20), [])
        self.assertTrue(plan.fits and plan.kept_file_layout)
        np.testing.assert_allclose(plan.centres, [[50, 50], [50, 50]])
        np.testing.assert_allclose(sorted(lo[2] + shift[2] for lo, _ in bounds), [0, 10])
        self.assertFalse(arrange_assembly(bounds, (100, 100, 12), [])[0].fits)

    def test_source_faces(self):
        from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
        from engenio.io.step import _components, inspect_body

        outer = BRepPrimAPI_MakeCylinder(12., 6.).Shape()
        hole = BRepPrimAPI_MakeCylinder(4.25, 6.).Shape()
        self.write(BRepAlgoAPI_Cut(outer, hole).Shape())
        body = _components(self.path)[0][0]
        preview = inspect_body(body)
        faces = preview["faces"]
        self.assertEqual(faces[-1]["end"] * 3, len(preview["indices"]))
        a, b = [i for i, f in enumerate(faces) if "axis" in f]
        self.assertEqual(sorted(faces[i]["radius"] for i in [a, b]), [4.25, 12.])
        self.assertAlmostEqual(inspect_body(body, a, b)["distance"], 7.75)
        self.assertAlmostEqual(inspect_body(body, a, b)["angle"], 0.)
        with self.assertRaises(ValueError):
            inspect_body(body, a, a)

    def test_assembly_pair(self):
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
        from OCP.gp import gp_Ax2, gp_Pnt, gp_Dir
        from engenio.io.step import inspect_body

        def pin(x, z):
            axis = gp_Ax2(gp_Pnt(x, 0, z), gp_Dir(0, 0, 1))
            return BRepPrimAPI_MakeCylinder(axis, 2., 5.).Shape()

        a, b = pin(0, 0), pin(0.25, 6)
        preview = inspect_body(a, peer=b)
        self.assertEqual(preview["relation"]["kind"], "gap")
        self.assertAlmostEqual(preview["relation"]["value"], 1.)
        self.assertEqual(preview["faces"][-1]["end"] * 3, len(preview["indices"]))
        i, j = [n for n, f in enumerate(preview["faces"]) if "axis" in f]
        self.assertAlmostEqual(inspect_body(a, i, j, b)["axis_offset"], 0.25)
        self.assertEqual(inspect_body(a, peer=pin(0, 5))["relation"]["kind"], "contact")
        overlap = inspect_body(a, peer=pin(0, 4))["relation"]
        self.assertEqual(overlap["kind"], "overlap")
        self.assertAlmostEqual(overlap["value"], 4 * np.pi)

    def test_repeated_step_instances(self):
        from unittest.mock import patch
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
        from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec
        from OCP.IFSelect import IFSelect_RetDone
        from OCP.STEPCAFControl import STEPCAFControl_Writer
        from OCP.TCollection import TCollection_ExtendedString
        from OCP.TDocStd import TDocStd_Document
        from OCP.TopLoc import TopLoc_Location
        from OCP.XCAFDoc import XCAFDoc_DocumentTool
        from engenio.io import step

        doc = TDocStd_Document(TCollection_ExtendedString("MDTV-XCAF"))
        tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
        root = tool.NewShape()
        pin = tool.AddShape(BRepPrimAPI_MakeBox(2., 3., 5.).Shape(), False)
        for i in range(3):
            loc = gp_Trsf()
            loc.SetRotation(gp_Ax1(gp_Pnt(), gp_Dir(0, 0, 1)), i * np.pi / 4)
            loc.SetTranslationPart(gp_Vec(i * 10., 3., -2.))
            tool.AddComponent(root, pin, TopLoc_Location(loc))
        tool.UpdateAssemblies()
        writer = STEPCAFControl_Writer()
        self.assertTrue(writer.Transfer(doc))
        self.assertEqual(writer.Write(str(self.path)), IFSelect_RetDone)

        with patch.object(step, "_body_data", wraps=step._body_data) as build:
            data = step.read_components(self.path)
            self.assertEqual(build.call_count, 1)
        self.assertEqual(len(data), 3)
        reference = step._components(self.path)
        for (v, t, info), (body, groups, label) in zip(data, reference, strict=True):
            rv, rt, props = step._body_data(body)
            np.testing.assert_allclose(v, rv, rtol=0, atol=1e-10)
            np.testing.assert_array_equal(t, rt)
            np.testing.assert_allclose(info["size_mm"], props["size_mm"], atol=1e-10)
            self.assertAlmostEqual(info["volume_mm3"], props["volume_mm3"])
            self.assertEqual((info["groups"], info["label"]), (groups, label))
        self.assertFalse(np.shares_memory(data[0][0], data[1][0]))
        self.assertFalse(np.shares_memory(data[0][1], data[1][1]))
        self.assertIsNot(data[0][2], data[1][2])

    def test_distinct_bodies_and_cache_lifetime(self):
        from unittest.mock import patch
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
        from engenio.io import step

        a, b = [BRepPrimAPI_MakeBox(2., 3., 5.).Shape() for _ in range(2)]
        bodies = [(a, [], "A"), (b, [], "B"), (a, [], "C")]
        with patch.object(step, "_components", return_value=bodies), \
                patch.object(step, "_body_data", wraps=step._body_data) as build:
            for _ in range(2):
                meshes = step.component_meshes(self.path)
                self.assertEqual([m.metadata["engenio_step"]["label"] for m in meshes],
                                 ["A", "B", "C"])
                meshes[0].apply_translation([10., 0., 0.])
                np.testing.assert_allclose(meshes[2].bounds[0], [0., 0., 0.])
            self.assertEqual(build.call_count, 4)

    def test_invalid_file(self):
        self.path.write_text("invalid")
        with self.assertRaises(ValueError):
            read_step(self.path)


if __name__ == "__main__":
    unittest.main()
