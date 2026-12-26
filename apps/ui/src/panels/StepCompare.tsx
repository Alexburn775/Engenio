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
interface Result {
  target: Pair;
  neighbors: Pair[];
  assessment: keyof typeof verdict;
  counts: Record<keyof typeof change, number>;
  total: number;
  before_axis_offset_mm: number | null;
  axis_offset_mm: number | null;
  comparison_id: string;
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
const valid = (s: string) => !s.trim() || (/^\d+(?:[.,]\d+)?$/.test(s.trim()) && Number.isFinite(read(s)));
const limit = 10;

export function StepCompare({ project, model, candidate, busy, setBusy }: {
  project: string; model: string; candidate: string;
  busy: boolean; setBusy: (running: boolean) => void;
}) {
  const models = useDoc(s => s.models);
  const assembly = models.find(m => m.name === model)?.assembly_id;
  const peers = models.filter(m => assembly && m.assembly_id === assembly && m.name !== model);
  const [peer, choose] = useState(peers.length === 1 ? peers[0].name : "");
  const [min, setMin] = useState("");
  const [max, setMax] = useState("");
  const [result, setResult] = useState<Result>();
  const [error, setError] = useState("");
  function reset() { setError(""); setResult(undefined); }

  async function compare(offset?: number) {
    setBusy(true);
    setError("");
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
    <button disabled={busy || !peers.some(p => p.name === peer) || !valid(min) || !valid(max)}
      onClick={() => void compare()}>Сравнить в сборке</button>
    {error && <div role="alert" className="alert">{error}</div>}
    {result && <>
      <strong className={result.assessment === "within_limits" ? "good" : "warn"}>{verdict[result.assessment]}</strong>
      <span>Было · {measure(result.target.before)}</span>
      <span>Стало · {measure(result.target.after)}</span>
      <span>Смещение осей · {axis(result.before_axis_offset_mm)} → {axis(result.axis_offset_mm)}</span>
      <span>Всего пар {result.total} · Ошибок {result.counts.error}</span>
      <span>Пересечения · новых {result.counts.new}, осталось {result.counts.remaining}, устранено {result.counts.resolved}</span>
      <span>Новые касания · {result.counts.new_contact}</span>
      {result.neighbors.length > 0 && <strong>Остальные детали</strong>}
      {result.neighbors.map(row => <div key={row.peer}>
        <strong>{row.peer}</strong> · {change[row.change]}
        <div>{measure(row.before)} → {measure(row.after)}</div>
      </div>)}
      {(result.offset > 0 || result.next_offset != null) && <div className="row">
        <button disabled={busy || result.offset === 0} onClick={() => void compare(result.offset - limit)}>Назад</button>
        <button disabled={busy || result.next_offset == null} onClick={() => void compare(result.next_offset!)}>Далее</button>
      </div>}
    </>}
  </section>;
}
