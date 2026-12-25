import { useEffect, useRef, useState } from "react";
import { useDoc } from "../store/doc";
import { endpoint } from "../transport/endpoint";
import { runOp } from "../transport/client";
import { mountStep, type StepData } from "../viewport/stepView";

interface Preview {
  url: string;
  preview_id: string;
  new_mm: number;
  wall_mm: number;
  result_face: number;
  volume_change_mm3: number;
  data: StepData;
}
interface Saved { copy: string; path: string; undo_id: string }

async function operation<T>(name: string, args: Record<string, unknown>) {
  const { result } = await runOp<T & { error?: string }>(name, args);
  if (result.error) throw new Error(result.error);
  return result;
}

export function StepResize({ project, model, revision, face, diameter, close }: {
  project: string; model: string; revision: string; face: number; diameter: number; close: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const [input, setInput] = useState("");
  const [minimum, setMinimum] = useState("0,5");
  const [preview, setPreview] = useState<Preview>();
  const [saved, setSaved] = useState<Saved>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const target = Number(input.trim().replace(",", "."));
  const min_wall_mm = Number(minimum.trim().replace(",", "."));
  const wallValid = /^\d+(?:[.,]\d+)?$/.test(minimum.trim()) && Number.isFinite(min_wall_mm);
  const valid = /^\d+(?:[.,]\d+)?$/.test(input.trim()) && Number.isFinite(target)
    && target > 0 && Math.abs(target - diameter) >= 1e-6;

  useEffect(() => {
    const modal = dialog.current!;
    modal.showModal();
    return () => modal.close();
  }, []);
  useEffect(() => {
    if (!preview) return;
    try {
      const view = mountStep(canvas.current!, preview.data, () => {});
      view.update([preview.result_face]);
      return () => view.dispose();
    } catch (e) {
      setError(String(e));
      setPreview(undefined);
    }
  }, [preview]);

  async function act() {
    setBusy(true);
    setError("");
    try {
      const args = { project, model, revision, face_index: face, diameter_mm: target, min_wall_mm };
      if (saved) {
        await operation("step_resize_undo", { project, model: saved.copy, undo_id: saved.undo_id });
        setSaved(undefined);
        setPreview(undefined);
        setInput("");
        await useDoc.getState().loadModels();
        close();
      } else if (preview) {
        const copy = await operation<Saved>("step_resize_hole", { ...args, preview_id: preview.preview_id });
        setSaved(copy);
        await useDoc.getState().loadModels();
      } else {
        const result = await operation<Omit<Preview, "data">>("step_resize_hole", args);
        if (!/^\/obj\/[a-f0-9]{64}\.json$/.test(result.url)) throw new Error("Нет данных STEP.");
        const { token } = await endpoint();
        const response = await fetch(result.url, { headers: { "X-Engenio-Token": token } });
        if (!response.ok) throw new Error("Не удалось открыть предпросмотр.");
        setPreview({ ...result, data: await response.json() });
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  return <dialog ref={dialog} className="cad-dialog" aria-label="Изменить диаметр"
    onCancel={(event) => { event.preventDefault(); if (!busy) close(); }}>
    <header>
      <strong>{model} · грань №{face + 1}</strong>
      <button disabled={busy} onClick={close}>{saved ? "Готово" : "Отменить"}</button>
    </header>
    <div className="cad-work">
      {preview ? <canvas ref={canvas} aria-label="Предпросмотр изменённой детали" /> :
        <div style={{ display: "grid", placeItems: "center", padding: 20 }}>
          {busy ? "Проверяю геометрию…" : "Задайте новый диаметр для предпросмотра"}
        </div>}
      <aside aria-live="polite">
        <strong>Сквозное отверстие</strong>
        <span>Исходный Ø {diameter.toLocaleString("ru-RU", { maximumSignificantDigits: 8 })} мм</span>
        <label>Новый диаметр, мм
          <input className="field" style={{ width: "100%" }} inputMode="decimal" value={input}
            disabled={busy || !!saved} onChange={(e) => {
              setInput(e.target.value); setPreview(undefined); setError("");
            }} />
        </label>
        {input && !valid && <span>Введите другой положительный диаметр.</span>}
        <label>Минимальная стенка, мм
          <input className="field" style={{ width: "100%" }} inputMode="decimal" value={minimum}
            disabled={busy || !!saved} aria-invalid={!wallValid} onChange={(e) => {
              setMinimum(e.target.value); setPreview(undefined); setError("");
            }} />
        </label>
        {!wallValid && <span>Введите число от 0.</span>}
        <p>Проверяется расстояние до несмежных поверхностей. Подберите порог под технологию изготовления.</p>
        {preview && <section className="cad-result">
          <b>Ø {preview.new_mm.toLocaleString("ru-RU", { maximumSignificantDigits: 8 })} мм</b>
          <span>До ближайшей несмежной грани {preview.wall_mm.toLocaleString("ru-RU", { maximumSignificantDigits: 6 })} мм</span>
          Изменение объёма {preview.volume_change_mm3.toLocaleString("ru-RU")} мм³
        </section>}
        <p>Сохраняется отдельная деталь в «Моделях». Исходная сборка и объекты на столе останутся без изменений.</p>
        {saved && <div style={{ overflowWrap: "anywhere" }}>Копия сохранена в {saved.path}</div>}
        {error && <div role="alert" className="alert">{error}</div>}
        <button disabled={!valid || !wallValid || busy} onClick={() => void act()}>
          {busy ? "Выполняю…" : saved ? "Отменить сохранение" : preview ? "Сохранить копию STEP" : "Предпросмотр"}
        </button>
      </aside>
    </div>
  </dialog>;
}
