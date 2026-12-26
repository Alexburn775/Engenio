import { useEffect, useRef, useState } from "react";
import { useDoc, type Param } from "../store/doc";
import { runOp } from "../transport/client";
import { endpoint } from "../transport/endpoint";
import { amount, unit } from "../units";
import { Viewport, type PartGeometry } from "../viewport/scene";
import { latestPreview, parseNumber, sliderValue } from "./dimension";

interface Input { value: number; draft: boolean }
interface Preview extends Input {
  revision: string;
  name: string;
  views: PartGeometry[];
  preview_id?: string;
  error?: string;
}

export function DimensionEditor({ project, name, revision, param, close }: {
  project: string; name: string; revision: string; param: Param; close: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const scene = useRef<Viewport | null>(null);
  const original = param.value!;
  const [lo, hi] = param.edit_range!;
  const [text, setText] = useState(String(original));
  const [drag, setDrag] = useState(false);
  const [saving, setSaving] = useState(false);
  const [shown, setShown] = useState<Preview>();
  const [error, setError] = useState("");
  const [ready, setReady] = useState(false);
  const [loadingMesh, setLoadingMesh] = useState(false);
  const stale = useDoc(s => s.params?.edit_revision !== revision || s.project !== project);
  const value = parseNumber(text);
  const valid = value !== null && value >= lo && value <= hi;
  const exact = valid && !drag && !loadingMesh && !stale && !error &&
    shown?.value === value && !shown.draft && shown.preview_id;
  const canSave = !!exact && value !== original && !saving;
  const [queue] = useState(() => latestPreview(
    async (input: Input) => {
      const { result } = await runOp<Preview>("param_preview", { project, name, revision, ...input });
      if (result.error) throw new Error(result.error);
      if (result.revision !== revision || result.name !== name || result.value !== input.value ||
          result.draft !== input.draft || (!input.draft && !result.preview_id) || !result.views.length ||
          result.views.some(v => !/^[a-f0-9]{64}$/.test(v.digest) || v.url !== `/obj/${v.digest}.glb`)) {
        throw new Error("Не удалось подтвердить версию модели.");
      }
      return result;
    },
    async (result, current) => {
      const view = scene.current;
      if (!view) return;
      setLoadingMesh(true);
      await view.sync(result.views);
      if (!current()) return;
      if (!view.matches(result.views)) throw new Error("Не все детали загрузились.");
      setShown(result);
      setLoadingMesh(false);
    },
    e => setError(e instanceof Error ? e.message : String(e)),
  ));

  useEffect(() => {
    const modal = dialog.current!;
    const element = canvas.current!;
    modal.showModal();
    let alive = true;
    const resize = new ResizeObserver(() => scene.current?.resize(element.clientWidth, element.clientHeight));
    void endpoint().then(({ token }) => {
      if (!alive) return;
      const view = new Viewport(element, token, useDoc.getState().bed);
      scene.current = view;
      view.resize(element.clientWidth, element.clientHeight);
      resize.observe(element);
      setReady(true);
    }).catch(e => { if (alive) setError(e instanceof Error ? e.message : String(e)); });
    return () => {
      alive = false;
      queue.cancel();
      resize.disconnect();
      scene.current?.dispose();
      scene.current = null;
      modal.close();
    };
  }, [queue]);

  useEffect(() => {
    if (!ready || !valid || stale) return;
    setError("");
    const start = () => queue.push({ value, draft: drag });
    // Во время перетаскивания не ждём остановки. Цифры с клавиатуры собираем вместе.
    const timer = drag ? undefined : window.setTimeout(start, 180);
    if (drag) start();
    return () => {
      window.clearTimeout(timer);
      queue.cancel();
    };
  }, [queue, ready, valid, value, drag, stale]);

  async function save() {
    if (!canSave || !shown?.preview_id) return;
    setSaving(true);
    try {
      const { result } = await runOp<{ error?: string }>("param_apply", {
        project, name, revision, value, preview_id: shown.preview_id,
      });
      if (result.error) throw new Error(result.error);
      useDoc.setState({ exported: null, checks: null });
      close();
      void useDoc.getState().refreshAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setSaving(false);
      void useDoc.getState().loadParams();
    }
  }

  return <dialog ref={dialog} className="cad-dialog" aria-label="Изменить размер"
    onCancel={e => { e.preventDefault(); if (!saving) close(); }}>
    <header>
      <strong>{name} · {param.reason || "Размер модели"}</strong>
      <button disabled={saving} onClick={close}>Отмена</button>
    </header>
    <div className="cad-work">
      <div className="dimension-view">
        <canvas ref={canvas} aria-label="Предпросмотр размера"
          style={{ visibility: !shown || loadingMesh ? "hidden" : "visible" }} />
        <span>{shown && !loadingMesh
          ? `${shown.draft ? "Черновик" : "Точная сборка"} · ${amount(shown.value, param.unit, 8)}`
          : error ? "Нет предпросмотра" : "Загрузка модели…"}</span>
      </div>
      <aside>
        <div className="cad-face">
          <label htmlFor="dimension-value">Размер, {unit(param.unit)}</label>
          <input id="dimension-value" className="field" inputMode="decimal" value={text}
            disabled={saving || stale} aria-invalid={!valid} onChange={e => setText(e.target.value)} />
          <input type="range" min={lo} max={hi} step="any" aria-label={`Изменить ${name} ползунком`}
            disabled={saving || stale} value={valid ? value : original}
            onPointerDown={e => { e.currentTarget.setPointerCapture(e.pointerId); setDrag(true); }}
            onLostPointerCapture={() => setDrag(false)} onBlur={() => setDrag(false)}
            onChange={e => setText(String(sliderValue(e.target.valueAsNumber, lo, hi)))} />
          <div className="dimension-ticks"><span>{lo}</span><span>{hi}</span></div>
          {valid && value !== original && <span>
            Изменение · {value > original ? "+" : ""}{amount(value - original, param.unit, 8)}
          </span>}
          <button disabled={saving || stale || value === original}
            onClick={() => setText(String(original))}>Вернуть {amount(original, param.unit, 8)}</button>
        </div>
        <div className="cad-result" role="status">
          {saving ? "Повторная сборка и запись…" : stale ? "Проект изменился. Откройте размер заново."
            : !valid ? `Введите число от ${lo} до ${hi}.` : error ? "Запись недоступна"
            : exact ? "Точный пересчёт завершён" : drag ? "Черновой просмотр" : "Пересчитываю модель…"}
          {exact && shown && <span>Деталей в сборке — {shown.views.length}</span>}
        </div>
        {error && <div role="alert" className="alert">{error}</div>}
        <button disabled={!canSave} onClick={() => void save()}>Применить размер</button>
        <button disabled={!shown || loadingMesh} onClick={() => scene.current?.fit()}>Вписать модель</button>
        <p>Пока вы выбираете размер, проект не меняется. После применения Engenio обновит модель и запустит проверки.</p>
      </aside>
    </div>
  </dialog>;
}
