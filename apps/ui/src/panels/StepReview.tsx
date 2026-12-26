import { useState } from "react";
import type { ImportedModel } from "../store/doc";
import { runOp } from "../transport/client";

type Kind = "within" | "overlap" | "gap" | "contact" | "error";
type Selection = { model: string; peer: string };
interface Report {
  counts: Record<Kind, number>;
  report_id: string;
  kind: Kind | "all";
  offset: number;
  matched: number;
  next_offset: number | null;
  total: number;
  tolerance_mm3: number;
  exact: number;
  pairs: (Selection & { kind: Kind; value: number | null })[];
  error?: string;
}
const labels = { within: "В пределах допуска", overlap: "Пересечение", gap: "Зазор", contact: "Касание", error: "Нет результата" };
const number = new Intl.NumberFormat("ru-RU", { maximumSignificantDigits: 6 });

export function StepReview({ project, model, count, busy, open }: {
  project: string; model: ImportedModel; count: number; busy: boolean;
  open: (pair: Selection) => void;
}) {
  const [input, setInput] = useState("0");
  const [tolerance, setTolerance] = useState("0");
  const [running, setRunning] = useState(false);
  const [report, setReport] = useState<Report>();
  const [error, setError] = useState("");
  const clearance = Number(input.trim().replace(",", "."));
  const tolerance_mm3 = Number(tolerance.trim().replace(",", "."));
  const validTolerance = /^\d+(?:[.,]\d+)?$/.test(tolerance.trim()) && Number.isFinite(tolerance_mm3);
  const valid = /^\d+(?:[.,]\d+)?$/.test(input.trim()) && Number.isFinite(clearance);

  const pageSize = 25;
  async function check(page?: { id: string; kind: Report["kind"]; offset: number }) {
    setRunning(true);
    setError("");
    if (!page) setReport(undefined);
    try {
      const { result } = await runOp<Report>("step_assembly_check", {
        project, model: model.name, clearance, tolerance_mm3, limit: pageSize,
        ...(page && { report_id: page.id, kind: page.kind, offset: page.offset }),
      });
      if (result.error) throw new Error(result.error);
      setReport(result);
    } catch (e) {
      setReport(undefined);
      setError(String(e));
    } finally {
      setRunning(false);
    }
  }

  return <details className="cad-face">
    <summary style={{ cursor: "pointer", overflowWrap: "anywhere" }}>
      Проверка STEP · {model.source} ({count})
    </summary>
    <p>Исходные положения деталей в STEP. Касания могут быть предусмотрены конструкцией.</p>
    <label>Показать зазоры до, мм
      <input className="field" style={{ width: "100%" }} inputMode="decimal" value={input}
        disabled={running} aria-invalid={!valid} onChange={(e) => {
          setInput(e.target.value);
          setReport(undefined);
          setError("");
        }} />
    </label>
    <label>Допуск пересечения пары, мм³
      <input className="field" style={{ width: "100%" }} inputMode="decimal" value={tolerance}
        disabled={running} aria-invalid={!validTolerance} onChange={(e) => {
          setTolerance(e.target.value); setReport(undefined); setError("");
        }} />
    </label>
    {(!valid || !validTolerance) && <div role="alert">Введите число от 0, например 0,25.</div>}
    <button disabled={busy || running || !valid || !validTolerance} onClick={() => void check()}>
      {running ? "Проверяю…" : "Проверить сборку"}
    </button>
    {error && <div className="alert">{error}</div>}
    {report && <div aria-live="polite">
      <p>Всего пар {report.total} · Точный расчёт для {report.exact}</p>
      <p>Пересечения {report.counts.overlap} · Касания {report.counts.contact} · Зазоры {report.counts.gap}</p>
      {report.tolerance_mm3 > 0 && <p>В пределах допуска · {report.counts.within}</p>}
      {report.counts.error > 0 && <div className="alert">Не удалось проверить пар — {report.counts.error}</div>}
      <label>Категория пар
        <select className="field" disabled={busy || running} value={report.kind}
          onChange={event => void check({ id: report.report_id, kind: event.target.value as Report["kind"], offset: 0 })}>
          <option value="all">Все результаты</option>
          {(Object.keys(labels) as Kind[]).filter(k => report.counts[k] > 0).map(k =>
            <option key={k} value={k}>{labels[k]} · {report.counts[k]}</option>)}
        </select>
      </label>
      {report.matched === 0 && <p>Нет пар по заданным условиям.</p>}
      {report.matched > pageSize && <div className="row">
        <button disabled={busy || running || report.offset === 0}
          onClick={() => void check({ id: report.report_id, kind: report.kind, offset: report.offset - pageSize })}>
          Назад
        </button>
        <span>{report.offset + 1}–{report.offset + report.pairs.length} из {report.matched}</span>
        <button disabled={busy || running || report.next_offset == null}
          onClick={() => void check({ id: report.report_id, kind: report.kind, offset: report.next_offset! })}>
          Далее
        </button>
      </div>}
      <div key={report.kind + report.offset} style={{ display: "grid", gap: 4, maxHeight: 260, overflowY: "auto" }}>
        {report.pairs.map(({ model, peer, kind, value }) =>
          <button key={JSON.stringify([model, peer])} disabled={busy || running} onClick={() => open({ model, peer })}
            style={{ whiteSpace: "normal", overflowWrap: "anywhere", height: "auto" }}>
            {model} ↔ {peer} · {labels[kind]}
            {value != null && kind !== "contact" && " " + number.format(value) + (kind === "gap" ? " мм" : " мм³")}
          </button>)}
      </div>
    </div>}
  </details>;
}
