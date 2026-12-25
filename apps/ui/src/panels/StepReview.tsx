import { useState } from "react";
import type { ImportedModel } from "../store/doc";
import { runOp } from "../transport/client";

type Kind = "within" | "overlap" | "gap" | "contact" | "error";
type Selection = { model: string; peer: string };
interface Report {
  counts: Record<Kind, number>;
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

  async function check() {
    setRunning(true);
    setError("");
    setReport(undefined);
    try {
      const { result } = await runOp<Report>("step_assembly_check", { project, model: model.name, clearance, tolerance_mm3 });
      if (result.error) throw new Error(result.error);
      setReport(result);
    } catch (e) {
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
    <button disabled={busy || running || !valid || !validTolerance} onClick={check}>
      {running ? "Проверяю…" : "Проверить сборку"}
    </button>
    {error && <div className="alert">{error}</div>}
    {report && <div aria-live="polite">
      <p>Всего пар {report.total} · Точный расчёт для {report.exact}</p>
      <p>Пересечения {report.counts.overlap} · Касания {report.counts.contact} · Зазоры {report.counts.gap}</p>
      {report.tolerance_mm3 > 0 && <p>В пределах допуска · {report.counts.within}</p>}
      {report.counts.error > 0 && <div className="alert">Не удалось проверить пар — {report.counts.error}</div>}
      {Object.values(report.counts).reduce((a, b) => a + b, 0) > report.pairs.length &&
        <p>Показаны первые {report.pairs.length} пар. Итоги учитывают все пары.</p>}
      <div style={{ display: "grid", gap: 4, maxHeight: 260, overflowY: "auto" }}>
        {report.pairs.map(({ model, peer, kind, value }) =>
          <button key={JSON.stringify([model, peer])} disabled={busy} onClick={() => open({ model, peer })}
            style={{ whiteSpace: "normal", overflowWrap: "anywhere", height: "auto" }}>
            {model} ↔ {peer} · {labels[kind]}
            {value != null && kind !== "contact" && " " + number.format(value) + (kind === "gap" ? " мм" : " мм³")}
          </button>)}
      </div>
    </div>}
  </details>;
}
