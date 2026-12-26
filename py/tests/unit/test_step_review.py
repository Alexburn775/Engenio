"""Проверка сборок на точных телах STEP."""
import asyncio
import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from engenio.io import step_review as review
from engenio.io.step import inspect_body


@unittest.skipUnless(importlib.util.find_spec("OCP"), "Нужен OpenCASCADE")
class StepReviewTests(unittest.TestCase):
    def setUp(self):
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
        from OCP.gp import gp_Pnt

        self.bodies = [BRepPrimAPI_MakeBox(gp_Pnt(x, 0, 0), 10., 10., 10.).Shape()
                       for x in (0, 9, 19, 29.25, 100)]
        self.names = dict(enumerate("ABCDE"))

    def test_sweep_and_boundary(self):
        result = review.check_assembly(self.bodies, self.names, 0.25)
        self.assertEqual((result["total"], result["exact"]), (10, 3))
        self.assertEqual(result["counts"], dict(gap=1, overlap=1, contact=1, error=0))
        overlap, gap, contact = result["pairs"]
        self.assertAlmostEqual(overlap["value"], 100)
        self.assertAlmostEqual(gap["value"], 0.25)
        self.assertEqual((contact["model"], contact["peer"]), ("B", "C"))
        self.assertEqual(review.check_assembly(self.bodies, self.names, 0.24)["counts"]["gap"], 0)

    def test_incomplete_or_invalid(self):
        for limit in (-1, float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                review.check_assembly(self.bodies, self.names, limit)
        with self.assertRaises(ValueError):
            review.check_assembly(self.bodies, {0: "A"}, 0)

    def test_failed_pairs_count_even_when_truncated(self):
        with patch.object(review, "_body_relation", side_effect=ValueError), patch.object(review, "_LIMIT", 1):
            result = review.check_assembly(self.bodies, self.names, 0)
        self.assertEqual(result["counts"]["error"], 2)
        self.assertEqual(len(result["pairs"]), 1)

    def project(self, root):
        from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

        (root / "engenio.toml").touch()
        base = root / "imported"
        folder = base / "step.sources"
        folder.mkdir(parents=True)
        writer = STEPControl_Writer()
        for body in self.bodies:
            writer.Transfer(body, STEPControl_AsIs)
        path = folder / "test.step"
        writer.Write(str(path))
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        source = path.rename(folder / (digest + ".step"))
        for index, name in self.names.items():
            (base / name).mkdir()
            meta = dict(step={"faces": 6}, file_digest=digest, assembly_id="test", digest=digest,
                        object=dict(index=index, of=len(self.bodies)))
            (base / name / "meta.json").write_text(json.dumps(meta))
        return source, digest

    def test_cache_preserves_faces_and_recovers(self):
        with tempfile.TemporaryDirectory() as folder, review.cache_session():
            source, digest = self.project(Path(folder))
            first = review.review_bodies(source, digest)
            with patch.object(review, "_components", side_effect=AssertionError):
                second = review.review_bodies(source, digest)
            self.assertEqual(len(first), len(second))
            for a, b in zip(first, second, strict=True):
                self.assertEqual(inspect_body(a)["faces"], inspect_body(b)["faces"])
                self.assertEqual(inspect_body(a, 0, 1), inspect_body(b, 0, 1))
            path = review._directory / (digest + ".brep")
            path.write_bytes(path.read_bytes()[:-10])
            self.assertEqual(len(review.review_bodies(source, digest)), 5)
        self.assertFalse(path.exists())

    def test_report_to_inspection_and_changed_source(self):
        from engenio.tools.ops_models import step_assembly_check, step_inspect

        with tempfile.TemporaryDirectory() as folder, review.cache_session():
            source, _ = self.project(Path(folder))
            result = asyncio.run(step_assembly_check(folder, "A", 0.25))
            self.assertNotIn("error", result)
            pair = result["pairs"][1]
            with patch.object(review, "_components", side_effect=AssertionError):
                preview = asyncio.run(step_inspect(folder, pair["model"], peer=pair["peer"]))
                self.assertIn("revision", preview)
                measured = asyncio.run(step_inspect(folder, "C", 1, 6, preview["revision"], "D"))
                self.assertAlmostEqual(measured["distance"], 0.25)
            sibling = Path(folder) / "imported" / "E" / "meta.json"
            meta = json.loads(sibling.read_text())
            meta["assembly_id"] = "other"
            sibling.write_text(json.dumps(meta))
            self.assertIn("неполный", asyncio.run(step_assembly_check(folder, "A"))["error"])
            source.write_bytes(b"changed")
            self.assertIn("изменён", asyncio.run(step_assembly_check(folder, "A"))["error"])

    def test_volume_tolerance(self):
        for limit in (-1., float("inf"), float("nan")):
            self.assertRaises(ValueError, review.check_assembly, self.bodies, self.names, 0, limit)
        with patch.object(review, "_body_relation", return_value=dict(kind="overlap", value=0.00005)):
            report = review.check_assembly(self.bodies, self.names, 0, 0.00005)
            self.assertEqual(report["counts"]["within"], 2)
            self.assertEqual(report["counts"]["overlap"], 0)
            self.assertEqual(report["pairs"][0]["value"], 0.00005)
            self.assertEqual(review.check_assembly(self.bodies, self.names, 0)["counts"]["overlap"], 2)

    def test_cache_alternation_and_eviction(self):
        with tempfile.TemporaryDirectory() as folder, review.cache_session():
            sources = []
            for n in range(3):
                root = Path(folder) / str(n)
                root.mkdir()
                self.bodies = self.bodies[1:]
                sources.append(self.project(root))
            with patch.object(review, "_MAX_FILES", 2), patch.object(
                    review, "_components", wraps=review._components) as parse:
                for i in [0, 1, 0, 1]:
                    review.review_bodies(*sources[i])
                self.assertEqual(parse.call_count, 2)
                review.review_bodies(*sources[2])
                self.assertEqual(len(list(review._directory.glob("*.brep"))), 2)
                self.assertFalse((review._directory / (sources[0][1] + ".brep")).exists())

    def test_report_pages_filters_expiry_and_stale_sources(self):
        from engenio.tools.ops_models import step_assembly_check
        from engenio.io import step_report

        with tempfile.TemporaryDirectory() as folder, review.cache_session():
            source, _ = self.project(Path(folder))

            def call(**kwargs):
                return asyncio.run(step_assembly_check(folder, "A", **{"clearance": .25, "limit": 1, **kwargs}))

            initial = call()
            token = initial["report_id"]
            self.assertEqual((initial["matched"], initial["next_offset"]), (3, 1))
            self.assertTrue(initial["complete"])
            self.assertEqual(initial["pairs"][0]["unit"], "мм³")
            with patch.object(step_report, "review_bodies", side_effect=AssertionError):
                second = call(report_id=token, offset=1)
                self.assertEqual(second["pairs"][0]["kind"], "gap")
                self.assertEqual(second["pairs"][0]["unit"], "мм")
                self.assertIsNone(call(report_id=token, offset=2)["next_offset"])
                self.assertEqual(call(report_id=token, kind="gap")["pairs"], second["pairs"])
                self.assertEqual(call(report_id=token, kind="error")["matched"], 0)
            for args in (dict(offset=1), dict(limit=101), dict(report_id=token, clearance=.26),
                         dict(report_id=token, tolerance_mm3=1.), dict(report_id=token, offset=3),
                         dict(report_id="../bad")):
                self.assertIn("error", call(**args))
            with patch.object(step_report, "_TTL", -1):
                self.assertIn("error", call(report_id=token))
            (source.parent.parent / "E").rename(source.parent.parent / "changed")
            self.assertIn("error", call(report_id=token))
            source.write_bytes(b"changed")
            self.assertIn("error", call(report_id=token))

    def test_report_over_500_without_repeating_calculations(self):
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
        from OCP.gp import gp_Pnt
        from engenio.io import step_report

        bodies = [BRepPrimAPI_MakeBox(gp_Pnt(11*x, 11*y, 0), 10, 10, 10).Shape()
                  for x in range(17) for y in range(17)]
        names = {i: str(i) for i in range(len(bodies))}
        with tempfile.TemporaryDirectory() as folder, patch.object(
                step_report, "review_bodies", return_value=bodies) as read:
            seen = set()
            token, offset = "", 0
            while offset is not None:
                page = step_report.assembly_page(Path(folder), None, "test", "grid", names,
                                                 1., 0., token, offset, 50, "all")
                self.assertEqual(page["matched"], 544)
                for pair in page["pairs"]:
                    key = frozenset([pair["model"], pair["peer"]])
                    self.assertNotIn(key, seen)
                    seen.add(key)
                    self.assertAlmostEqual(pair["value"], 1.)
                token, offset = page["report_id"], page["next_offset"]
            self.assertEqual(len(seen), 544)
            read.assert_called_once()

    def test_report_counts_errors_as_incomplete(self):
        from engenio.tools.ops_models import step_assembly_check

        with tempfile.TemporaryDirectory() as folder, review.cache_session():
            self.project(Path(folder))
            with patch.object(review, "_body_relation", side_effect=ValueError):
                report = asyncio.run(step_assembly_check(folder, "A", kind="error"))
            self.assertFalse(report["complete"])
            self.assertEqual(report["matched"], 2)
            self.assertIsNone(report["pairs"][0]["value"])

    def test_agent_measurements_match_inspector_without_mesh(self):
        from engenio.tools.ops_models import step_face_summary, step_measure_pair, step_inspect
        from engenio.tools.registry import OPS

        for name in ("step_assembly_check", "step_face_summary", "step_measure_pair"):
            self.assertTrue(OPS[name].mcp and OPS[name].cli and OPS[name].isolate)
        with tempfile.TemporaryDirectory() as folder, review.cache_session():
            self.project(Path(folder))
            args = dict(project=folder, model="C", peer="D")
            with patch("engenio.io.step._body_data", side_effect=AssertionError):
                faces = asyncio.run(step_face_summary(**args, limit=6))
                self.assertEqual(faces["next_offset"], 6)
                self.assertNotIn("vertices", faces)
                rev = faces["revision"]
                rest = asyncio.run(step_face_summary(**args, offset=6, revision=rev))
                self.assertEqual(rest["items"][0]["owner"], "peer")
                self.assertEqual(rest["items"][0]["face_index"], 6)
                self.assertIn("error", asyncio.run(step_face_summary(**args, offset=6)))
                self.assertIn("error", asyncio.run(step_measure_pair(**args, first=1, second=6)))
                self.assertIn("error", asyncio.run(step_measure_pair(folder, "D", "C", 1, 6, rev)))
                direct = asyncio.run(step_measure_pair(**args))
                self.assertAlmostEqual(direct["relation"]["value"], .25)
                args.update(first=1, second=6, revision=rev)
                measured = asyncio.run(step_measure_pair(**args))
                self.assertEqual(measured["measurement"], asyncio.run(step_inspect(**args)))

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "Нужен клиент MCP")
    def test_step_over_stdio(self):
        """Клиент читает вторую страницу и сверяет зазор тел и граней через MCP."""
        import os
        import sys
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        async def run(folder):
            env = {k: os.environ[k] for k in ("TMPDIR", "PYTHONPATH") if k in os.environ}
            params = StdioServerParameters(command=sys.executable,
                                           args=["-m", "engenio.mcp.server"], env=env)
            async with stdio_client(params) as (reader, writer):
                async with ClientSession(reader, writer) as session:
                    await session.initialize()

                    async def call(name, **args):
                        response = await session.call_tool(name, dict(project=folder, model="C", **args))
                        data = json.loads(response.content[0].text)
                        self.assertNotIn("error", data)
                        return data

                    start = await call("step_assembly_check", clearance=.25, limit=1)
                    page = await call("step_assembly_check", clearance=.25, limit=1,
                                      report_id=start["report_id"], offset=start["next_offset"])
                    self.assertEqual(page["pairs"][0]["kind"], "gap")
                    faces = await call("step_face_summary", peer="D")
                    direct = await call("step_measure_pair", peer="D")
                    measured = await call("step_measure_pair", peer="D", first=1, second=6,
                                          revision=faces["revision"])
                    self.assertAlmostEqual(direct["relation"]["value"], .25)
                    self.assertAlmostEqual(measured["measurement"]["distance"], .25)

        with tempfile.TemporaryDirectory() as folder:
            self.project(Path(folder))
            asyncio.run(run(folder))


@unittest.skipUnless(importlib.util.find_spec("OCP"), "Нужен OpenCASCADE")
class StepCandidateTests(unittest.TestCase):
    project = StepReviewTests.project

    def setUp(self):
        from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
        from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

        def pin(x, r=3.):
            axis = gp_Ax2(gp_Pnt(x, 10, -1), gp_Dir(0, 0, 1))
            return BRepPrimAPI_MakeCylinder(axis, r, 12).Shape()

        self.pin = pin
        self.plate = BRepAlgoAPI_Cut(BRepPrimAPI_MakeBox(30, 30, 10).Shape(), pin(10)).Shape()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = str(self.root)

    def prepare(self, *others):
        from engenio.tools.ops_models import step_holes
        self.bodies = [self.plate, *others]
        self.names = dict(enumerate(("plate", "shaft", "neighbor", "other")[:len(self.bodies)]))
        self.source, self.digest = self.project(self.root)
        result = asyncio.run(step_holes(self.folder, "plate"))
        self.edit = (self.folder, "plate", result["revision"], result["items"][0]["face_index"])

    def variant(self, diameter=6.7, shift=None):
        from engenio.tools.ops_models import step_resize_hole, step_move_holes
        if shift is None:
            result = asyncio.run(step_resize_hole(*self.edit, diameter))
        else:
            result = asyncio.run(step_move_holes(*self.edit[:3], [self.edit[3]], shift, 0., 0.))
        self.assertIn("candidate_id", result)
        self.candidate = result["candidate_id"]

    def compare(self, **kw):
        from engenio.tools.ops_models import step_compare_candidate
        args = dict(project=self.folder, model="plate", peer="shaft", candidate_id=self.candidate,
                    min_clearance_mm=.1)
        return asyncio.run(step_compare_candidate(**{**args, **kw}))

    def test_control_plate_shaft_and_unfiltered_gap(self):
        self.prepare(self.pin(10.25))
        self.variant(shift=.25)
        moved = self.compare()
        self.assertEqual(moved["assessment"], "outside", moved)
        self.assertAlmostEqual(moved["target"]["before"]["value"], 14.99565859124, places=5)
        self.assertEqual(moved["target"]["after"]["kind"], "contact")
        self.assertAlmostEqual(moved["axis_offset_mm"], 0.)
        self.variant()
        edge = self.compare()
        self.assertEqual(edge["assessment"], "boundary")
        self.assertAlmostEqual(edge["axis_offset_mm"], .25)
        self.assertAlmostEqual(edge["target"]["after"]["value"], .1)
        self.assertEqual(self.compare(min_clearance_mm=.2)["assessment"], "outside")
        self.variant(8.)
        wide = self.compare()
        self.assertEqual(wide["assessment"], "within_limits")
        self.assertAlmostEqual(wide["target"]["after"]["value"], .75)
        self.assertEqual(self.compare(max_axis_offset_mm=.1)["assessment"], "outside")
        self.assertEqual(self.compare(min_clearance_mm=None)["assessment"], "review")
        self.assertFalse(wide["saved"])
        self.assertTrue(wide["can_confirm"])
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(), self.digest)
        self.assertEqual({p.name for p in (self.root / "imported").iterdir()},
                         {"step.sources", "plate", "shaft"})

    def test_split_shaft_after_step_roundtrip(self):
        import math
        from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
        from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
        from engenio.io.step import _components, face_page

        halves = []
        for sign in (-1, 1):
            # Одна ось задана с двух противоположных концов вала.
            axis = gp_Ax2(gp_Pnt(10.25, 10, 5 - 6 * sign), gp_Dir(0, 0, sign), gp_Dir(1, 0, 0))
            halves.append(BRepPrimAPI_MakeCylinder(axis, 3., 12., math.pi).Shape())
        self.prepare(BRepAlgoAPI_Fuse(*halves).Shape())
        shaft = _components(self.source)[1][0]
        rows = face_page(shaft, None, 0, 20)["items"]
        self.assertEqual(sum("axis" in row for row in rows), 2)
        self.variant(8.)
        result = self.compare(max_axis_offset_mm=.3)
        self.assertAlmostEqual(result["before_axis_offset_mm"], .25)
        self.assertAlmostEqual(result["axis_offset_mm"], .25)
        self.assertEqual(result["assessment"], "within_limits")
        self.assertEqual(self.compare(max_axis_offset_mm=.2)["assessment"], "outside")

    def test_stepped_shaft_still_needs_review(self):
        from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
        from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

        axis = gp_Ax2(gp_Pnt(10.25, 10, 10.5), gp_Dir(0, 0, 1))
        head = BRepPrimAPI_MakeCylinder(axis, 5., 1.).Shape()
        self.prepare(BRepAlgoAPI_Fuse(self.pin(10.25), head).Shape())
        self.variant(8.)
        result = self.compare(max_axis_offset_mm=.3)
        self.assertEqual(result["assessment"], "axis_unknown")
        self.assertFalse(result["can_confirm"])

    def test_separate_parallel_shaft_axes_still_need_review(self):
        from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
        from OCP.gp import gp_Pnt

        bridge = BRepPrimAPI_MakeBox(gp_Pnt(9, 9, 10.5), 28, 2, 1).Shape()
        pair = BRepAlgoAPI_Fuse(bridge, self.pin(10.25)).Shape()
        self.prepare(BRepAlgoAPI_Fuse(pair, self.pin(35.)).Shape())
        self.variant(8.)
        result = self.compare(max_axis_offset_mm=.3)
        self.assertIsNone(result["axis_offset_mm"])
        self.assertEqual(result["assessment"], "axis_unknown")
        self.assertFalse(result["can_confirm"])

    def test_new_conflict_and_rotated_instance_match_full_scan(self):
        from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec
        from OCP.TopLoc import TopLoc_Location
        from engenio.io.step_resize import move_holes

        transform = gp_Trsf()
        transform.SetRotation(gp_Ax1(gp_Pnt(), gp_Dir(0, 0, 1)), 1.57079632679)
        transform.SetTranslationPart(gp_Vec(80, 0, 0))
        other = self.plate.Moved(TopLoc_Location(transform))
        self.prepare(self.pin(11.5, 2.6), self.pin(7.6, .35), other)
        self.variant(shift=1.5)
        result = self.compare(limit=1)
        self.assertEqual(result["target"]["change"], "resolved")
        self.assertAlmostEqual(result["target"]["after"]["value"], .4)
        self.assertEqual(result["neighbors"][0]["peer"], "neighbor")
        self.assertEqual(result["neighbors"][0]["change"], "new")
        self.assertEqual(result["assessment"], "conflict")
        self.assertEqual(result["counts"]["new"], 1)
        self.assertTrue(result["complete"])
        args = dict(comparison_id=result["comparison_id"], offset=result["next_offset"])
        with patch("engenio.io.step_candidate.build_variant", side_effect=AssertionError):
            last = self.compare(**args)
            self.assertIsNone(last["next_offset"])
            self.assertEqual(last["neighbors"][0]["peer"], "other")
            self.assertIn("error", self.compare(**args, min_clearance_mm=.2))
        bodies = review.review_bodies(self.source, self.digest)
        changed, _ = move_holes(bodies[0], [self.edit[3]], [1.5, 0., 0.], self.root / "ref.step")
        for stage, plate in (("before", bodies[0]), ("after", changed)):
            full = review.check_assembly([plate, *bodies[1:]], self.names, 200.)
            for row in [result["target"], *result["neighbors"], *last["neighbors"]]:
                ref = next(p for p in full["pairs"] if {p["model"], p["peer"]} == {"plate", row["peer"]})
                self.assertEqual(row[stage]["kind"], ref["kind"])
                self.assertAlmostEqual(row[stage]["value"], ref["value"], places=5)
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(), self.digest)

    def test_bad_pair_stale_version_and_error(self):
        self.prepare(self.pin(10.25), self.pin(55.))
        self.variant()
        for args in (dict(peer="plate"), dict(peer="unknown"), dict(model="neighbor"),
                     dict(candidate_id="bad"), dict(offset=1), dict(min_clearance_mm=-1.)):
            self.assertIn("error", self.compare(**args))
        with patch("engenio.io.step_candidate._body_relation", side_effect=ValueError):
            failed = self.compare()
            self.assertEqual(failed["assessment"], "incomplete")
            self.assertFalse(failed["complete"])
            self.assertEqual(failed["counts"]["error"], 2)
        (self.root / "imported/neighbor").rename(self.root / "imported/other")
        self.assertIn("error", self.compare())
        self.source.write_bytes(b"changed")
        self.assertIn("error", self.compare())

    def test_fill_drill_and_batch_with_ambiguous_axes(self):
        from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
        from engenio.tools.ops_models import (
            step_add_hole, step_drill_faces, step_holes, step_remove_hole, step_resize_holes,
        )
        self.plate = BRepAlgoAPI_Cut(self.plate, self.pin(21.)).Shape()
        self.prepare(self.pin(10.25))
        args = self.edit[:3]
        holes = asyncio.run(step_holes(self.folder, "plate"))["items"]
        faces = [row["face_index"] for row in holes]
        batch = asyncio.run(step_resize_holes(*args, faces, 8.))
        self.candidate = batch["candidate_id"]
        result = self.compare(max_axis_offset_mm=.3)
        self.assertEqual(result["assessment"], "axis_unknown")
        self.assertIsNone(result["axis_offset_mm"])
        self.assertAlmostEqual(result["target"]["after"]["value"], .75)
        hole = next(row for row in holes if abs(row["axis_start_mm"][0] - 10.) < .01)
        filled = asyncio.run(step_remove_hole(*args, hole["face_index"]))
        self.candidate = filled["candidate_id"]
        self.assertEqual(self.compare()["counts"]["remaining"], 1)
        planes = asyncio.run(step_drill_faces(self.folder, "plate"))["items"]
        top = next(f["face_index"] for f in planes if f["outward"][2] > .99)
        added = asyncio.run(step_add_hole(*args, top, 2., 15., 22., 10.))
        self.candidate = added["candidate_id"]
        self.assertEqual(self.compare()["assessment"], "conflict")

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "Нужен клиент MCP")
    def test_candidate_stdio_and_cli_json(self):
        import os
        import subprocess
        import sys
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        self.prepare(self.pin(10.25))

        async def run():
            env = {k: os.environ[k] for k in ("TMPDIR", "PYTHONPATH") if k in os.environ}
            params = StdioServerParameters(command=sys.executable,
                                           args=["-m", "engenio.mcp.server"], env=env)
            async with stdio_client(params) as (reader, writer):
                async with ClientSession(reader, writer) as session:
                    await session.initialize()
                    args = dict(project=self.folder, model="plate")
                    preview = await session.call_tool("step_resize_hole", dict(
                        args, revision=self.edit[2], face_index=self.edit[3], diameter_mm=6.7))
                    candidate = json.loads(preview.content[0].text)["candidate_id"]
                    response = await session.call_tool("step_compare_candidate", dict(
                        args, peer="shaft", candidate_id=candidate, min_clearance_mm=.1))
                    data = json.loads(response.content[0].text)
                    self.assertEqual(data["assessment"], "boundary", data)
                    return candidate, data["target"]

        candidate, target = asyncio.run(run())
        output = subprocess.check_output([sys.executable, "-m", "engenio.cli", "step-compare-candidate",
                                         self.folder, "plate", "shaft", candidate,
                                         "--min-clearance-mm", "0.1", "--json"])
        self.assertEqual(json.loads(output)["target"], target)

    def confirm(self, result, **overrides):
        from engenio.tools.ops_models import step_confirm_candidate

        args = dict(project=self.folder, model="plate", peer="shaft", confirmed=True,
                    candidate_id=result["candidate_id"], comparison_id=result["comparison_id"],
                    min_clearance_mm=result["min_clearance_mm"], max_axis_offset_mm=result["max_axis_offset_mm"])
        return asyncio.run(step_confirm_candidate(**{**args, **overrides}))

    def test_confirm_copy_receipt_undo_redo_after_cache_loss(self):
        import shutil
        from engenio.io.step import _body_relation, _components
        from engenio.tools.ops_models import (step_open_comparison, step_resize_history,
                                             step_resize_redo, step_resize_undo)

        self.prepare(self.pin(10.25), self.pin(60))
        self.variant(8.)
        result = self.compare(max_axis_offset_mm=.3)
        shown = asyncio.run(step_open_comparison(self.folder, result["comparison_id"]))
        self.assertEqual(shown["comparison"]["target"], result["target"])
        self.assertEqual(shown["new_mm"], 8.)
        self.assertFalse(list((self.root / "imported").glob("*_edit_*")))
        saved = self.confirm(result)
        self.assertTrue(saved.get("saved"), saved)
        self.assertIn("error", self.confirm(result))
        path = self.root / saved["path"]
        content = path.read_bytes()
        meta = json.loads((path.parent / "meta.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["step_neighbors"], result["neighbors"])
        self.assertEqual(meta["step_comparison"]["copy_digest"], hashlib.sha256(content).hexdigest())
        pair = _body_relation(_components(path)[0][0], _components(self.source)[1][0])
        self.assertAlmostEqual(pair["value"], .75)
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(), self.digest)
        self.assertEqual(len(list((self.root / "imported").glob("*_edit_*"))), 1)
        undo = self.folder, saved["copy"], saved["undo_id"]
        self.assertNotIn("error", asyncio.run(step_resize_undo(*undo)))
        self.assertFalse(path.exists())
        self.assertIn("error", self.confirm(result))
        shutil.rmtree(self.root / ".engenio" / "cache")
        record = asyncio.run(step_resize_history(self.folder))["items"][0]
        self.assertTrue(record["undone"])
        self.assertEqual(record["comparison"]["comparison_id"], result["comparison_id"])
        self.assertEqual(record["comparison"]["target"], result["target"])
        self.assertEqual(record["comparison"]["instance_index"], 0)
        self.assertEqual(record["comparison"]["max_axis_offset_mm"], .3)
        self.assertNotIn("error", asyncio.run(step_resize_redo(*undo)))
        self.assertEqual(path.read_bytes(), content)

    def test_confirmation_is_bound_to_review_and_not_preview(self):
        from engenio.tools.ops_models import step_resize_hole
        from engenio.tools.registry import OPS

        self.prepare(self.pin(10.25), self.pin(60))
        preview = asyncio.run(step_resize_hole(*self.edit, 8.))
        self.candidate = preview["candidate_id"]
        self.assertIn("error", asyncio.run(step_resize_hole(*self.edit, 8., preview["preview_id"])))
        self.assertFalse(OPS["step_confirm_candidate"].mcp or OPS["step_confirm_candidate"].cli)
        result = self.compare()
        for change in (dict(confirmed=False), dict(candidate_id="wrong"), dict(model="neighbor"),
                       dict(peer="neighbor"), dict(min_clearance_mm=.01), dict(max_axis_offset_mm=.5),
                       dict(comparison_id=self.candidate)):
            with self.subTest(change=change):
                self.assertIn("error", self.confirm(result, **change))
        with patch("engenio.io.step_candidate._TTL", -1):
            self.assertIn("error", self.confirm(result))
        outside = self.compare(max_axis_offset_mm=.15)
        self.assertFalse(outside["can_confirm"])
        self.assertIn("error", self.confirm(outside))
        with patch("engenio.io.step_candidate._body_relation", side_effect=ValueError):
            failed = self.compare()
            self.assertFalse(failed["can_confirm"])
            self.assertIn("error", self.confirm(result))
        self.assertIn("error", self.confirm(failed))
        self.source.write_bytes(b"changed")
        self.assertIn("error", self.confirm(result))
        self.assertFalse(list((self.root / "imported").glob("*_edit_*")))

    def test_failed_verification_cleans_staging_in_worker(self):
        from engenio.tools.isolate import run_isolated
        from engenio.tools.ops_models import FOREIGN_MESH_HEADROOM_MB, step_confirm_candidate

        self.prepare(self.pin(10.25))
        self.variant(8.)
        result = self.compare()
        args = dict(project=self.folder, model="plate", peer="shaft", confirmed=True,
                    candidate_id=self.candidate, comparison_id=result["comparison_id"], min_clearance_mm=.1)
        with patch("engenio.io.step_candidate.verify_saved", side_effect=ValueError("test-stop")):
            failed = run_isolated(step_confirm_candidate, args, headroom_mb=FOREIGN_MESH_HEADROOM_MB)
        self.assertIn("test-stop", failed["error"])
        self.assertEqual(list((self.root / "imported").glob("*_edit_*")), [])
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(), self.digest)

    def test_reject_changed_instances_during_confirmation(self):
        from engenio.io import step_candidate

        self.prepare(self.pin(10.25), self.pin(60))
        self.variant(8.)
        result = self.compare()
        verify = step_candidate.verify_saved

        def replace_neighbor(*args):
            rows = verify(*args)
            base = self.root / "imported"
            (base / "neighbor").rename(base / "changed")
            return rows

        with patch.object(step_candidate, "verify_saved", side_effect=replace_neighbor):
            self.assertIn("error", self.confirm(result))
        self.assertIn("error", self.confirm(result))
        self.assertFalse(list((self.root / "imported").glob("*_edit_*")))

    def test_conflict_blocks_confirmation(self):
        self.prepare(self.pin(11.5, 2.6), self.pin(7.6, .35))
        self.variant(shift=1.5)
        conflict = self.compare()
        self.assertFalse(conflict["can_confirm"])
        self.assertIn("error", self.confirm(conflict))
        self.assertFalse(list((self.root / "imported").glob("*_edit_*")))

    @unittest.skipUnless(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"),
                         "Нужны зависимости локального сервера")
    def test_window_operation_is_not_offered_to_agent_or_external(self):
        from fastapi.testclient import TestClient
        from engenio.server.app import create_app

        self.prepare(self.pin(10.25))
        self.variant(8.)
        result = self.compare()
        app = create_app(self.folder)
        args = dict(model="plate", peer="shaft", candidate_id=self.candidate,
                    comparison_id=result["comparison_id"], confirmed=True, min_clearance_mm=.1)
        headers = {"X-Engenio-Client": "1", "X-Engenio-Token": app.state.engenio.security.token}
        with TestClient(app, base_url="http://127.0.0.1", headers=headers) as client:
            for actor in ("agent", "external"):
                h = {"X-Engenio-Actor": actor}
                direct = client.post("/api/ops/step_confirm_candidate", json=args, headers=h)
                job = client.post("/api/jobs", json={"op": "step_confirm_candidate", "args": args}, headers=h)
                self.assertEqual((direct.status_code, job.status_code), (403, 403))
            self.assertFalse(list((self.root / "imported").glob("*_edit_*")))
            answer = client.post("/api/ops/step_confirm_candidate", json=args, headers={"X-Engenio-Actor": "user"})
            self.assertTrue(answer.json()["result"]["saved"], answer.text)

    def test_explicit_review_for_contact_and_boundary(self):
        self.prepare(self.pin(10.25))
        self.variant(shift=.25)
        contact = self.compare(min_clearance_mm=None)
        self.assertEqual(contact["assessment"], "review")
        self.assertIn("error", self.confirm(contact, confirmed=False))
        self.assertFalse(list((self.root / "imported").glob("*_edit_*")))
        self.variant()
        edge = self.compare()
        self.assertEqual(edge["assessment"], "boundary")
        self.assertIn("error", self.confirm(edge, candidate_id=contact["candidate_id"]))
        saved = self.confirm(edge)
        self.assertTrue(saved.get("saved"), saved)
        receipt = self.root / saved["path"]
        report = json.loads((receipt.parent / "meta.json").read_text(encoding="utf-8"))["step_comparison"]
        self.assertEqual(report["assessment"], "boundary")
        self.assertTrue(report["confirmed_in_window"])
