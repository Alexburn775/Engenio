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
