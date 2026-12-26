import { useState } from "react";
import { useDoc } from "../store/doc";
import { runOp } from "../transport/client";

const verdict = {
  incomplete: "Расчёт неполный", conflict: "Есть пересечения", outside: "Предел нарушен",
  axis_unknown: "Нельзя проверить смещение осей", boundary: "На границе заданного предела",
  review: "Нужна оценка конструктора", within_limits: "Заданные пределы соблюдены",
};
const label = { gap: "Зазор", overlap: "Пересечение", contact: "Касание", error: "Нет результата" };
const change = {
  error: "Не проверено", new: "Новое пересечение", remaining: "Пересечение осталось",
  resolved: "Пересечение устранено", new_contact: "Новое касание", other: "",
};
interface Measurement { kind: keyof typeof label; value: number | null; unit: string | null }
interface Pair { peer: string; before: Measurement; after: Measurement; change: keyof typeof change }
export interface ComparisonSummary {
  min_clearance_mm: number | null;
  max_axis_offset_mm: number | null;
  boundary_band_mm: number;
  candidate_id: string;
  can_confirm: boolean;
  target: Pair;
  assessment: keyof typeof verdict;
  counts: Record<keyof typeof change, number>;
  total: number;
  before_axis_offset_mm: number | null;
  axis_offset_mm: number | null;
  comparison_id: string;
}
export interface Result extends ComparisonSummary {
  neighbors: Pair[];
  next_offset: number | null;
  offset: number;
  error?: string;
}

const fmt = new Intl.NumberFormat("ru-RU", { maximumSignificantDigits: 8 });
function measure(m: Measurement) {
  return m.value == null ? label.error : [label[m.kind], fmt.format(m.value), m.unit].join(" ");
}
function axis(v: number | null) {
  return v == null ? "не определено" : fmt.format(v) + " мм";
}
const read = (s: string) => Number(s.trim().replace(",", "."));
const valid = (s: string) => !s.trim() || (/^\d+(?:[.,]\d+)?(?:e[+-]?\d+)?$/i.test(s.trim()) && Number.isFinite(read(s)));
const limit = 10;

export interface Saved { copy: string; path: string; undo_id: string }

const reason = {
  incomplete: "Хотя бы одну пару не удалось измерить. Повторите проверку.",
  conflict: "После правки тела занимают общий объём. Изучите пересечения и измените вариант.",
  outside: "Как минимум один из заданных пределов нарушен. Проверьте геометрию и условия сопряжения.",
  axis_unknown: "Нет однозначной пары параллельных цилиндров. Подтвердить требование к осям нельзя.",
  boundary: "Измерение попало в численную полосу около предела. Запас не подтверждён.",
  review: "Не задан минимальный зазор или появилось новое касание. Проверьте назначение соединения.",
  within_limits: "Заданные пределы соблюдены. Это не проверка прочности или технологии изготовления.",
};

export function StepAssessment({ result }: { result: ComparisonSummary }) {
  return <>
      <strong className={result.assessment === "within_limits" ? "good" : "warn"}>{verdict[result.assessment]}</strong>
      <span>Было · {measure(result.target.before)}</span>
      <span>Стало · {measure(result.target.after)}</span>
      <span>Смещение осей · {axis(result.before_axis_offset_mm)} → {axis(result.axis_offset_mm)}</span>
      <span>Всего пар {result.total} · Ошибок {result.counts.error}</span>
      <span>Пересечения · новых {result.counts.new}, осталось {result.counts.remaining}, устранено {result.counts.resolved}</span>
      <span>Новые касания · {result.counts.new_contact}</span>
    <details>
      <summary>Объяснить результат</summary>
      <p>{reason[result.assessment]}</p>
      <p>Пара с деталью {result.target.peer}. Минимальный зазор · {axis(result.min_clearance_mm)}.
        Максимальное смещение осей · {axis(result.max_axis_offset_mm)}.</p>
      {result.assessment === "boundary" && <p>Численная полоса ±{result.boundary_band_mm} мм.
        Производственный допуск задаётся отдельно.</p>}
      <p>Объём пересечения измеряется в мм³. Касание означает нулевой зазор.
        Изменение диаметра само по себе не исправляет смещение осей.</p>
    </details>
  </>;
}

export function StepCompare({ project, model, candidate, busy, setBusy, initial, onSaved }: {
  project: string; model: string; candidate: string;
  busy: boolean; setBusy: (running: boolean) => void;
  initial?: Result; onSaved: (saved: Saved) => void;
}) {
  const models = useDoc(s => s.models);
  const assembly = models.find(m => m.name === model)?.assembly_id;
  const peers = models.filter(m => assembly && m.assembly_id === assembly && m.name !== model);
  const [peer, choose] = useState(initial?.target.peer ?? (peers.length === 1 ? peers[0].name : ""));
  const [min, setMin] = useState(String(initial?.min_clearance_mm ?? ""));
  const [max, setMax] = useState(String(initial?.max_axis_offset_mm ?? ""));
  const [result, setResult] = useState<Result | undefined>(initial);
  const [error, setError] = useState("");
  const [accepted, setAccepted] = useState("");
  const peerAvailable = peers.some(p => p.name === peer);
  function reset() { setError(""); setResult(undefined); setAccepted(""); }

  async function save() {
    if (busy || !peerAvailable || !result?.can_confirm || result.comparison_id !== accepted) return;
    setBusy(true);
    setError("");
    setAccepted("");
    try {
      const { result: saved } = await runOp<Saved & { error?: string }>("step_confirm_candidate", {
        project, model, peer, candidate_id: candidate, comparison_id: result.comparison_id,
        min_clearance_mm: result.min_clearance_mm, max_axis_offset_mm: result.max_axis_offset_mm,
        confirmed: true,
      });
      if (saved.error) throw new Error(saved.error);
      onSaved(saved);
      await useDoc.getState().loadModels();
    } catch (e) {
      setError(String(e));
      setResult(undefined);
    } finally { setBusy(false); }
  }

  async function compare(offset?: number) {
    setBusy(true);
    setError("");
    setAccepted("");
    if (offset == null) setResult(undefined);
    try {
      const { result: page } = await runOp<Result>("step_compare_candidate", {
        project, model, peer, candidate_id: candidate, limit,
        ...(min.trim() && { min_clearance_mm: read(min) }),
        ...(max.trim() && { max_axis_offset_mm: read(max) }),
        ...(offset != null && { comparison_id: result?.comparison_id, offset }),
      });
      if (page.error) throw new Error(page.error);
      setResult(page);
    } catch (e) {
      setResult(undefined);
      setError(String(e));
    } finally { setBusy(false); }
  }

  return <section className="cad-face" style={{ overflowWrap: "anywhere", gridTemplateColumns: "minmax(0, 1fr)" }}>
    <strong>Вариант в сборке STEP</strong>
    <p>Проверяются все пары с этой деталью в исходных положениях STEP.</p>
    <label>Целевая деталь
      <select className="field" style={{ width: "100%" }} value={peer} disabled={busy}
        onChange={e => { choose(e.target.value); reset(); }}>
        <option value="">Выберите деталь</option>
        {peers.map(m => <option value={m.name} key={m.name}>{m.name}</option>)}
      </select>
    </label>
    <label>Мин. зазор пары, мм
      <input className="field" style={{ width: "100%" }} inputMode="decimal" placeholder="Не задан"
        value={min} disabled={busy} aria-invalid={!valid(min)} onChange={e => { setMin(e.target.value); reset(); }} />
    </label>
    <label>Макс. смещение осей, мм
      <input className="field" style={{ width: "100%" }} inputMode="decimal" placeholder="Не задано"
        value={max} disabled={busy} aria-invalid={!valid(max)} onChange={e => { setMax(e.target.value); reset(); }} />
    </label>
    {(!valid(min) || !valid(max)) && <span role="alert">Укажите число от нуля или оставьте поле пустым.</span>}
    <button disabled={busy || !peerAvailable || !valid(min) || !valid(max)}
      onClick={() => void compare()}>Сравнить в сборке</button>
    {error && <div role="alert" className="alert">{error}</div>}
    {result && <>
      <StepAssessment result={result} />
      {result.neighbors.length > 0 && <strong>Остальные детали</strong>}
      {result.neighbors.map(row => <div key={row.peer}>
        <strong>{row.peer}</strong> · {change[row.change]}
        <div>{measure(row.before)} → {measure(row.after)}</div>
      </div>)}
      {(result.offset > 0 || result.next_offset != null) && <div className="row">
        <button disabled={busy || result.offset === 0} onClick={() => void compare(result.offset - limit)}>Назад</button>
        <button disabled={busy || result.next_offset == null} onClick={() => void compare(result.next_offset!)}>Далее</button>
      </div>}
      {result.can_confirm && peerAvailable ? <>
        <label><input type="checkbox" disabled={busy} checked={accepted === result.comparison_id}
          onChange={event => setAccepted(event.target.checked ? result.comparison_id : "")} />
          Проверил результат для {model} ↔ {peer}. Подтверждаю сохранение этой копии с отчётом.
        </label>
        <button disabled={busy || accepted !== result.comparison_id} onClick={() => void save()}>
          Сохранить копию STEP
        </button>
      </> : <p>Сохранение недоступно. Проверьте причины выше и повторите сравнение.</p>}
    </>}
  </section>;
}
