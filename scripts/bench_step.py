"""Замер импорта STEP на Linux. Запуск из корня: PYTHONPATH=py python scripts/bench_step.py"""
import argparse
import gc
import json
import statistics
import math
from pathlib import Path
import resource
import subprocess
import sys
import tempfile
import time


def write_assembly(path, count):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPCAFControl import STEPCAFControl_Writer
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDocStd import TDocStd_Document
    from OCP.TopLoc import TopLoc_Location
    from OCP.XCAFDoc import XCAFDoc_DocumentTool

    doc = TDocStd_Document(TCollection_ExtendedString("MDTV-XCAF"))
    tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    root = tool.NewShape()
    pin = tool.AddShape(BRepPrimAPI_MakeCylinder(2., 12.).Shape(), False)
    for i in range(count):
        pos = gp_Trsf()
        pos.SetRotation(gp_Ax1(gp_Pnt(), gp_Dir(1, 0, 0)), (i % 4) * math.pi / 2)
        pos.SetTranslationPart(gp_Vec(20 * (i % 32), 20 * (i // 32), 0))
        tool.AddComponent(root, pin, TopLoc_Location(pos))
    tool.UpdateAssemblies()
    writer = STEPCAFControl_Writer()
    if not writer.Transfer(doc) or writer.Write(str(path)) != IFSelect_RetDone:
        raise RuntimeError("Не удалось записать сборку STEP.")


def measure(path, repeat):
    import trimesh  # noqa: F401 — загрузку библиотек не включаем в замер
    from engenio.io import step
    from OCP import STEPCAFControl  # noqa: F401

    timings = []
    for i in range(repeat):
        gc.collect()
        start = time.perf_counter()
        meshes = step.component_meshes(path)
        timings.append(round(time.perf_counter() - start, 4))
        if i + 1 < repeat:
            del meshes
    elapsed = statistics.median(timings)
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    # Размер несжатых бинарных STL до ремонта, без записи на диск.
    size = sum(84 + 50 * len(m.faces) for m in meshes)
    print(json.dumps(dict(count=len(meshes), median_seconds=elapsed, runs=timings,
                          peak_mib=round(peak, 1), step_bytes=path.stat().st_size,
                          stl_bytes=size)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", type=Path)
    parser.add_argument("--counts", type=int, nargs="+", default=[100, 1000])
    parser.add_argument("--repeat", type=int, default=3)
    args = parser.parse_args()
    if args.repeat < 1 or min(args.counts) < 1:
        parser.error("Нужны положительные количества деталей и повторов.")
    if args.file:
        measure(args.file, args.repeat)
    else:
        with tempfile.TemporaryDirectory() as folder:
            for n in args.counts:
                filename = Path(folder) / f"pins-{n}.step"
                write_assembly(filename, n)
                subprocess.run([sys.executable, __file__, "--file", str(filename),
                                "--repeat", str(args.repeat)], check=True)
