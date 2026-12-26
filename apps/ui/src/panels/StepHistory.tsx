import { useState } from "react";
import { StepAssessment, type ComparisonSummary } from "./StepCompare";
import { useDoc } from "../store/doc";
import { runOp } from "../transport/client";

type Member = { face_index: number; old_mm: number };
type Edit = {
  comparison?: ComparisonSummary & { instance_index: number; revision: string; assembly_id: string };
  model: string; original: string; time: string;
  undo_id: string; undone: boolean;
} & ({ action: "batch"; members: Member[]; new_mm: number }
  | { action: "move"; members: Member[]; offset_mm: number[] }
  | { action: "add" | "remove" | "resize"; face_index: number; old_mm: number; new_mm: number });
interface History { items: Edit[]; unavailable: string[]; error?: string }

export function StepHistory({ project, busy }: { project: string; busy: boolean }) {
  const [history, setHistory] = useState<History>();
  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");
  async function refresh(edit?: Edit) {
    if (running) return;
    setRunning(true);
    setError("");
    try {
      if (edit) {
        const { result } = await runOp<{ error?: string }>(
          edit.undone ? "step_resize_redo" : "step_resize_undo",
          { project, model: edit.model, undo_id: edit.undo_id });
        if (result.error) throw new Error(result.error);
        setHistory(undefined);
        await useDoc.getState().loadModels();
      }
      const { result } = await runOp<History>("step_resize_history", { project });
      if (result.error) throw new Error(result.error);
      setHistory(result);
    } catch (e) {
      setError(String(e));
    } finally {
      setRunning(false);
    }
  }

  return <details className="cad-face" onToggle={(e) => { if (e.currentTarget.open) void refresh(); }}>
    <summary style={{ cursor: "pointer" }}>История правок отверстий STEP</summary>
    <button disabled={busy || running} onClick={() => void refresh()}>
      {running ? "Обновляю…" : "Обновить историю"}
    </button>
    {error && <div className="alert">{error}</div>}
    {history && <>
      {!history.items.length && <span>Нет доступных правок</span>}
      {history.unavailable.length > 0 && <span>Копий с изменёнными файлами · {history.unavailable.length}</span>}
      <div style={{ maxHeight: 300, overflow: "auto" }}>
        {history.items.map(edit => <section key={edit.model + edit.undo_id + edit.undone}
          className="cad-result" style={{ overflowWrap: "anywhere", marginTop: 6 }}>
          {edit.action === "batch" || edit.action === "move" ? <details>
            <summary>{edit.original} · отверстий — {edit.members.length} · {edit.action === "move"
              ? `Смещение XYZ (${edit.offset_mm.join(" / ")})` : `→ Ø${edit.new_mm}`} мм</summary>
            {edit.members.map(m => <div key={m.face_index}>Грань №{m.face_index + 1} · Ø{m.old_mm} мм</div>)}
          </details> : <>
          <strong>{edit.original} · грань №{edit.face_index + 1}</strong>
          <span>{edit.action === "add" ? `Добавление Ø${edit.new_mm}` :
            edit.action === "remove" ? `Удаление Ø${edit.old_mm}` : `Ø ${edit.old_mm} → ${edit.new_mm}`} мм</span>
          </>}
          <span>{edit.model} · {edit.undone ? "отменено" : "сохранено"}</span>
          {edit.comparison && <details>
            <summary>Отчёт при сохранении · {edit.comparison.target.peer}</summary>
            <div className="cad-face">
              <span>Экземпляр №{edit.comparison.instance_index + 1} · сборка {edit.comparison.assembly_id}</span>
              <span>Версия {edit.comparison.revision}</span>
              <StepAssessment result={edit.comparison} />
            </div>
          </details>}
          <span className="sub">{new Date(edit.time).toLocaleString("ru-RU")}</span>
          <button disabled={busy || running} onClick={() => void refresh(edit)}>
            {edit.undone ? "Вернуть копию" : "Отменить сохранение"}
          </button>
        </section>)}
      </div>
    </>}
  </details>;
}
