import { useState } from "react";
import { StepResize } from "./StepResize";
import { runOp } from "../transport/client";

interface Hole {
  face_index: number;
  face_indices: number[];
  kind: "through" | "blind" | "candidate";
  diameter_mm: number;
  axial_span_mm: number;
  depth_mm?: number;
  reason?: string;
}
interface HolePage {
  revision: string;
  face_count: number;
  inner_cylinder_faces: number;
  outer_cylinder_faces: number;
  offset: number;
  next_offset: number | null;
  items: Hole[];
  error?: string;
}
const fmt = new Intl.NumberFormat("ru-RU", { maximumSignificantDigits: 6 });
const kinds = { through: "Сквозное отверстие", blind: "Глухое отверстие", candidate: "Внутренний цилиндр — уточнить" };
const reasons: Record<string, string> = {
  partial_cylinder: "Неполная цилиндрическая поверхность",
  complex_boundary: "Сложные границы или соседние поверхности",
  ambiguous_end: "Не подтверждены выходы или дно",
  axis_check_failed: "Не удалось проверить ось",
  check_failed: "Ошибка геометрической проверки",
  large_tolerance: "Недостаточная точность геометрии",
};

export function StepHoles({ project, model, revision, faceCount, selected, pick }: {
  project: string; model: string; revision: string; faceCount: number;
  selected: number[]; pick: (id: number | null, group: number[]) => void;
}) {
  const [edit, setEdit] = useState<{ hole: Hole; batch?: Hole[]; action: "resize" | "remove" | "move" }>();
  const [batch, setBatch] = useState<Hole[]>();
  function choose(rows?: Hole[]) {
    setBatch(rows);
    pick(null, rows?.flatMap(row => row.face_indices) ?? []);
  }
  const inBatch = (row: Hole) => batch?.some(h => h.face_index === row.face_index);
  const active = (row: Hole) => batch ? !!inBatch(row) : row.face_indices.some(i => selected.includes(i));
  function select(row: Hole) {
    if (!batch) return pick(row.face_index, row.face_indices);
    choose(inBatch(row) ? batch.filter(h => h.face_index !== row.face_index) : [...batch, row]);
  }
  const [page, setPage] = useState<HolePage>();
  const hole = selected.length === 1 ? page?.items.find(
    item => item.face_indices.includes(selected[0]) && item.kind !== "candidate") : undefined;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function load(offset = 0) {
    setBusy(true);
    setError("");
    try {
      const { result } = await runOp<HolePage>("step_holes", { project, model, offset, revision });
      if (result.error) throw new Error(result.error);
      if (result.revision !== revision || result.face_count !== faceCount ||
        result.items.some(item => !Number.isInteger(item.face_index) ||
          item.face_index < 0 || item.face_index >= faceCount || !item.face_indices.includes(item.face_index) ||
          item.face_indices.some(i => !Number.isInteger(i) || i < 0 || i >= faceCount))) {
        throw new Error("Геометрия изменилась. Откройте измерения заново.");
      }
      setPage(result);
    } catch (e) {
      setError(String(e));
      setPage(undefined);
    } finally {
      setBusy(false);
    }
  }

  return <section className="cad-face" aria-label="Распознавание отверстий">
    {!page && <button disabled={busy} onClick={() => void load()}>
      {busy ? "Анализирую…" : "Распознать отверстия"}
    </button>}
    {error && <div className="alert" role="alert">{error}</div>}
    {page && <>
      <strong>Отверстия STEP</strong>
      <span>Внутренних цилиндрических граней · {page.inner_cylinder_faces}</span>
      <span className="sub">Сложные отверстия могут быть пропущены. Назначение элемента неизвестно.</span>
      {batch ? <>
        <strong>Выбрано отверстий · {batch.length} из 100</strong>
        <span>Отметьте сквозные отверстия в списке. Выбор сохраняется между страницами.</span>
        <button disabled={busy || batch.length >= 100} onClick={() => choose([...batch,
          ...page.items.filter(row => row.kind === "through" && !inBatch(row))].slice(0, 100))}>
          Выбрать сквозные на странице (до 100)
        </button>
        <button disabled={busy || batch.length < 2}
          onClick={() => setEdit({ hole: batch[0], batch, action: "resize" })}>Изменить диаметр группы</button>
        <button disabled={busy || !batch.length}
          onClick={() => setEdit({ hole: batch[0], batch, action: "move" })}>Переместить выбранные</button>
        <button onClick={() => choose()}>Выйти из группового выбора</button>
      </> : !!page.items.length && <button onClick={() => choose([])}>Выбрать несколько отверстий</button>}
      {!page.items.length && <span>Внутренние цилиндры не найдены.</span>}
      <div style={{ display: "grid", gap: 4, maxHeight: 240, overflowY: "auto" }}>
        {page.items.map(item => <button key={item.face_index} disabled={busy || !!batch &&
          (item.kind !== "through" || batch.length >= 100 && !inBatch(item))}
          aria-pressed={active(item)} onClick={() => select(item)}
          style={{ whiteSpace: "normal", height: "auto", textAlign: "left", overflowWrap: "anywhere",
            borderColor: active(item) ? "var(--accent)" : undefined }}>
          {batch && active(item) && "✓ "}{kinds[item.kind]} Ø{fmt.format(item.diameter_mm)} мм · {item.face_indices.length > 1 ? "грани" : "грань"} №{item.face_indices.map(i => i + 1).join(", ")}
          {item.depth_mm != null && <> · глубина {fmt.format(item.depth_mm)} мм</>}
          {item.depth_mm == null && <> · осевой размер {fmt.format(item.axial_span_mm)} мм</>}
          {item.reason && <span className="sub" style={{ display: "block" }}>{reasons[item.reason] ?? "Требуется проверка"}</span>}
        </button>)}
      </div>
      {(page.offset > 0 || page.next_offset != null) && <div className="row">
        <button disabled={busy || page.offset === 0} onClick={() => void load(Math.max(0, page.offset - 50))}>
          Назад
        </button>
        <span>{page.offset + 1}–{page.offset + page.items.length}</span>
        <button disabled={busy || page.next_offset == null} onClick={() => void load(page.next_offset!)}>
          Далее
        </button>
      </div>}
      {!batch && hole?.kind === "through" && <button disabled={busy}
        onClick={() => setEdit({ hole, action: "resize" })}>Изменить диаметр</button>}
      {!batch && hole?.kind === "through" && <button disabled={busy}
        onClick={() => setEdit({ hole, action: "move" })}>Переместить отверстие</button>}
      {!batch && hole && <button disabled={busy}
        onClick={() => setEdit({ hole, action: "remove" })}>Убрать отверстие</button>}
      {edit && <StepResize project={project} model={model} revision={revision}
        batch={edit.batch} face={edit.hole.face_index} diameter={edit.hole.diameter_mm} action={edit.action} close={() => setEdit(undefined)} />}
      {busy && <span>Анализирую…</span>}
    </>}
  </section>;
}
