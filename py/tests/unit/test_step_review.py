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
