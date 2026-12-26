import { useEffect, useRef, useState } from "react";
import { StepCompare, type Result, type Saved } from "./StepCompare";
import { useDoc } from "../store/doc";
import { endpoint } from "../transport/endpoint";
import { runOp } from "../transport/client";
import { mountStep, type StepData } from "../viewport/stepView";

interface Preview {
  url: string;
  preview_id?: string;
  candidate_id?: string;
  comparison_error?: string;
  new_mm: number;
  depth_mm?: number;
  result_faces?: number[];
  members?: { face_index: number; old_mm: number; depth_mm: number; wall_mm: number }[];
  wall_mm?: number;
  result_face: number;
  volume_change_mm3: number;
  data: StepData;
}
interface Proposal extends Preview {
  model: string;
  revision: string;
  faces: number | number[];
  action: "batch" | "resize" | "move" | "add" | "remove";
  comparison: Result;
  old_mm?: number;
  offset_mm?: number[];
  point?: number[];
  min_wall_mm?: number;
}

async function operation<T>(name: string, args: Record<string, unknown>) {
  const { result } = await runOp<T & { error?: string }>(name, args);
  if (result.error) throw new Error(result.error);
  return result;
}

async function loadMesh(result: { url: string }): Promise<StepData> {
  if (!/^\/obj\/[a-f0-9]{64}\.json$/.test(result.url)) throw new Error("Нет данных STEP.");
  const { token } = await endpoint();
  const response = await fetch(result.url, { headers: { "X-Engenio-Token": token } });
  if (!response.ok) throw new Error("Не удалось открыть предпросмотр.");
  return response.json();
}

export function StepProposal({ project, busy }: { project: string; busy: boolean }) {
  const [code, setCode] = useState("");
  const [proposal, setProposal] = useState<Proposal>();
  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");
  async function show() {
    setRunning(true);
    setError("");
    try {
      const reply = await operation<Omit<Proposal, "data">>("step_open_comparison", {
        project, comparison_id: code.trim(),
      });
      setProposal({ ...reply, data: await loadMesh(reply) });
    } catch (e) { setError(String(e)); }
    finally { setRunning(false); }
  }
  return <details className="cad-face">
    <summary>Вариант STEP от ИИ</summary>
    <label>Код сравнения
      <input className="field" style={{ width: "100%" }} placeholder="comparison_id"
        disabled={running} value={code} onChange={e => { setCode(e.target.value); setError(""); }} />
    </label>
    <button disabled={busy || running || !/^[0-9a-f]{64}$/.test(code.trim())} onClick={() => void show()}>
      {running ? "Открываю…" : "Показать вариант"}
    </button>
    {error && <div role="alert" className="alert">{error}</div>}
    {proposal && <StepResize project={project} model={proposal.model} revision={proposal.revision}
      action={proposal.action === "batch" ? "resize" : proposal.action}
      face={Array.isArray(proposal.faces) ? proposal.faces[0] : proposal.faces}
      diameter={proposal.old_mm ?? 0} initial={proposal} point={proposal.point}
      batch={proposal.members?.map(m => ({ face_index: m.face_index, diameter_mm: m.old_mm }))}
      close={() => setProposal(undefined)} />}
  </details>;
}

export function StepResize({ project, model, revision, face, diameter, batch, point, initial, action = "resize", close }: {
  initial?: Proposal;
  batch?: { face_index: number; diameter_mm: number }[];
  point?: number[]; action?: "add" | "resize" | "remove" | "move";
  project: string; model: string; revision: string; face: number; diameter: number; close: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const adding = action === "add", removing = action === "remove";
  const moving = action === "move";
  const title = moving ? "Переместить отверстия" : batch ? "Изменить диаметр группы" : adding ? "Добавить отверстие" : removing ? "Убрать отверстие" : "Изменить диаметр";
  const [coords, setCoords] = useState(() => (moving ? initial?.offset_mm ?? [0, 0, 0] : point ?? []).map(n => String(Number(n.toFixed(7)))));
  const [blind, setBlind] = useState(false);
  const [depth, setDepth] = useState("");
  const [input, setInput] = useState(initial?.new_mm?.toString() ?? "");
  const [minimum, setMinimum] = useState("0,5");
  const [preview, setPreview] = useState<Preview | undefined>(initial);
  const [saved, setSaved] = useState<Saved>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const target = Number(input.trim().replace(",", "."));
  const min_wall_mm = Number(minimum.trim().replace(",", "."));
  const wallValid = /^\d+(?:[.,]\d+)?$/.test(minimum.trim()) && Number.isFinite(min_wall_mm);
  const parse = (s: string) => Number(s.trim().replace(",", "."));
  const validCenter = coords.length === 3 && coords.every(s =>
    /^[+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+)(?:e[+-]?\d+)?$/i.test(s.trim()) && Number.isFinite(parse(s)));
  const validDepth = !blind || (/^\d+(?:[.,]\d+)?$/.test(depth.trim()) &&
    Number.isFinite(parse(depth)) && parse(depth) > 0);
  const valid = moving ? validCenter && Math.hypot(...coords.map(parse)) > 1e-6 : removing || /^\d+(?:[.,]\d+)?$/.test(input.trim()) && Number.isFinite(target)
    && target > 0 && (batch ? batch.every(h => Math.abs(target - h.diameter_mm) >= 1e-6)
      : Math.abs(target - diameter) >= 1e-6);

  useEffect(() => {
    const modal = dialog.current!;
    modal.showModal();
    return () => modal.close();
  }, []);
  useEffect(() => {
    if (!preview) return;
    try {
      const view = mountStep(canvas.current!, preview.data, () => {});
      if (preview.result_faces) view.update([], undefined, preview.result_faces);
      else view.update([preview.result_face]);
      return () => view.dispose();
    } catch (e) {
      setError(String(e));
      setPreview(undefined);
    }
  }, [preview, initial]);

  async function act() {
    setBusy(true);
    setError("");
    try {
      const name = moving ? "step_move_holes" : batch ? "step_resize_holes" : "step_" + action + "_hole";
      const [x_mm, y_mm, z_mm] = coords.map(parse);
      const args = { project, model, revision,
        ...(batch || moving ? { face_indices: batch?.map(h => h.face_index) ?? [face] } : { face_index: face }),
        ...(moving ? { dx_mm: x_mm, dy_mm: y_mm, dz_mm: z_mm, min_wall_mm }
          : !removing ? { diameter_mm: target, min_wall_mm } : {}),
        ...(adding ? { x_mm, y_mm, z_mm, depth_mm: blind ? parse(depth) : 0 } : {}) };
      if (saved) {
        await operation("step_resize_undo", { project, model: saved.copy, undo_id: saved.undo_id });
        setSaved(undefined);
        setPreview(undefined);
        setInput("");
        await useDoc.getState().loadModels();
        close();
      } else if (preview && !preview.candidate_id && !preview.comparison_error) {
        const copy = await operation<Saved>(name, { ...args, preview_id: preview.preview_id });
        setSaved(copy);
        await useDoc.getState().loadModels();
      } else {
        const result = await operation<Omit<Preview, "data">>(name, args);
        setPreview({ ...result, data: await loadMesh(result) });
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  return <dialog ref={dialog} className="cad-dialog" aria-label={title}
    onCancel={(event) => { event.preventDefault(); if (!busy) close(); }}>
    <header>
      <strong>{model} · {batch ? `отверстий — ${batch.length}` : `грань №${face + 1}`}</strong>
      <button disabled={busy} onClick={close}>{saved ? "Готово" : "Отменить"}</button>
    </header>
    <div className="cad-work">
      {preview ? <canvas ref={canvas} aria-label="Предпросмотр изменённой детали" /> :
        <div style={{ display: "grid", placeItems: "center", padding: 20 }}>
          {busy ? "Проверяю геометрию…" : moving ? "Задайте смещение для предпросмотра" : removing ? "Откройте предпросмотр заполненной детали" : "Задайте диаметр для предпросмотра"}
        </div>}
      <aside aria-live="polite">
        <strong>{title}</strong>
        {initial && <>
          {adding && <span>Центр XYZ ({initial.point?.join(" / ")}) мм</span>}
          {!!initial.old_mm && <span>Исходный Ø {initial.old_mm} мм</span>}
          {initial.min_wall_mm != null && <span>Минимальная стенка {initial.min_wall_mm} мм</span>}
        </>}
        {!initial && (moving || adding) && <>
          <p>{moving ? "Смещение по осям STEP, мм. Вектор должен быть перпендикулярен оси каждого отверстия."
            : "Центр на выбранной грани в координатах STEP, мм"}</p>
          {coords.map((value, i) => <label key={i}>{"XYZ"[i]}
            <input className="field" style={{ width: "100%" }} inputMode="text" value={value}
              disabled={busy || !!saved} onChange={(e) => {
                setCoords(coords.map((n, j) => i === j ? e.target.value : n));
                setPreview(undefined); setError("");
              }} />
          </label>)}
          {moving && !valid && <span>Введите ненулевое смещение.</span>}
        </>}
        {!initial && adding && <>
          <label>Тип отверстия
            <select className="field" style={{ width: "100%" }} value={blind ? "blind" : "through"}
              disabled={busy || !!saved} onChange={(e) => {
                setBlind(e.target.value === "blind"); setPreview(undefined); setError("");
              }}>
              <option value="through">Через первую стенку</option>
              <option value="blind">Глухое с плоским дном</option>
            </select>
          </label>
          {blind && <label>Глубина, мм
            <input className="field" style={{ width: "100%" }} value={depth} inputMode="decimal"
              disabled={busy || !!saved} onChange={(e) => {
                setDepth(e.target.value); setPreview(undefined); setError("");
              }} />
          </label>}
          {!validCenter && <span>Проверьте координаты центра.</span>}
          {!validDepth && <span>Введите положительную глубину.</span>}
        </>}
        {removing && <p>Полость будет заполнена материалом. Проверьте восстановленную поверхность перед сохранением.</p>}
        {batch && <details>
          <summary>Выбранные отверстия · {batch.length}</summary>
          {batch.map((h, i) => <div key={h.face_index}>
            №{h.face_index + 1} · Ø{h.diameter_mm.toLocaleString("ru-RU")} мм
            {preview?.members && <> · глубина {preview.members[i].depth_mm.toLocaleString("ru-RU")} мм
              · стенка {preview.members[i].wall_mm.toLocaleString("ru-RU")} мм</>}
          </div>)}
        </details>}
        {!initial && !batch && !adding &&
        <span>Исходный Ø {diameter.toLocaleString("ru-RU", { maximumSignificantDigits: 8 })} мм</span>}
        {!initial && !removing && !moving && <>
        <label>Новый диаметр, мм
          <input className="field" style={{ width: "100%" }} inputMode="decimal" value={input}
            disabled={busy || !!saved} onChange={(e) => {
              setInput(e.target.value); setPreview(undefined); setError("");
            }} />
        </label>
        {input && !valid && <span>Введите другой положительный диаметр.</span>}
        </>}
        {!initial && !removing && <>
        <label>Минимальная стенка, мм
          <input className="field" style={{ width: "100%" }} inputMode="decimal" value={minimum}
            disabled={busy || !!saved} aria-invalid={!wallValid} onChange={(e) => {
              setMinimum(e.target.value); setPreview(undefined); setError("");
            }} />
        </label>
        {!wallValid && <span>Введите число от 0.</span>}
        <p>Проверяется расстояние до несмежных поверхностей. Подберите порог под технологию изготовления.</p>
        </>}
        {preview && <section className="cad-result">
          {moving ? <b>Смещение XYZ ({coords.join(" / ")}) мм</b> : removing ? <b>Отверстие заполнено</b> : <b>Ø {preview.new_mm.toLocaleString("ru-RU", { maximumSignificantDigits: 8 })} мм</b>}
          {preview.depth_mm != null && <span>Глубина {preview.depth_mm.toLocaleString("ru-RU")} мм</span>}
          {preview.wall_mm != null && <span>До ближайшей несмежной грани {preview.wall_mm.toLocaleString("ru-RU", { maximumSignificantDigits: 6 })} мм</span>}
          Изменение объёма {preview.volume_change_mm3.toLocaleString("ru-RU")} мм³
        </section>}
        {preview?.comparison_error && <div role="alert">{preview.comparison_error}</div>}
        {preview?.candidate_id && !saved && <StepCompare key={preview.candidate_id}
          project={project} model={model} candidate={preview.candidate_id} busy={busy} setBusy={setBusy}
          initial={initial?.comparison} onSaved={setSaved} />}
        <p>Сохраняется отдельная деталь в «Моделях». Исходная сборка и объекты на столе останутся без изменений.</p>
        {saved && <div style={{ overflowWrap: "anywhere" }}>Копия сохранена в {saved.path}</div>}
        {error && <div role="alert" className="alert">{error}</div>}
        {(saved || (!initial && !preview?.candidate_id && !preview?.comparison_error)) &&
        <button disabled={busy || (!saved && (!valid || !wallValid || (adding && (!validCenter || !validDepth))))}
          onClick={() => void act()}>
          {busy ? "Выполняю…" : saved ? "Отменить сохранение" : preview ? "Сохранить копию STEP" : "Предпросмотр"}
        </button>}
      </aside>
    </div>
  </dialog>;
}
