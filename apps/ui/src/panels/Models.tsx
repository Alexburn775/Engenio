/**
 * Чужие модели: на стол одним шагом, и что с ними сделали.
 *
 * Выбрали файл — и каждый его объект уже стоит на столе деталью
 * (`import_to_bed`): у 3MF это объекты стола слайсера, части одного объекта
 * вместе. Прежде было три шага (диагноз, импорт, «В деталь»), а из 3MF
 * приходила одна деталь из многих. Диагноз и ремонт никуда не делись — они
 * идут внутри и показываются здесь же, после: что пришло, что починено, где
 * встало.
 *
 * Исходник при импорте сохраняется нетронутым: ремонт — это решение, а не
 * факт, и через месяц надо уметь сравнить с оригиналом.
 */
import { FileInput, PackageOpen, Ruler } from "lucide-react";
import { StepProposal } from "./StepResize";
import { StepHistory } from "./StepHistory";
import { StepReview } from "./StepReview";
import { StepInspector } from "./StepInspector";
import { useEffect, useState } from "react";

import { importModel } from "../chrome/commands";
import { useDoc } from "../store/doc";
import { moved, useUi } from "../store/ui";
import { viewport } from "../viewport/control";
import { GhostActions } from "./Ghosts";

const LEVELS: { key: string; label: string; hint: string }[] = [
  { key: "auto", label: "Автоматический ремонт", hint: "чистка, дыры, а при больших дырах — перестройка" },
  { key: "light", label: "Ремонт: только лёгкий", hint: "чистка и заделка дыр, без перестройки" },
  { key: "remesh", label: "Ремонт: перестроить", hint: "сразу по вокселям: замкнутость ценой точности" },
  { key: "none", label: "Без ремонта", hint: "взять как есть" },
];

export function Models() {
  const [inspect, setInspect] = useState<{ model: string; peer?: string }>();
  const project = useDoc((s) => s.project);
  const models = useDoc((s) => s.models);
  const assemblies = new Map<string, typeof models>();
  for (const model of models) {
    if (!model.assembly_id || !model.step) continue;
    if (!assemblies.has(model.assembly_id)) assemblies.set(model.assembly_id, []);
    assemblies.get(model.assembly_id)!.push(model);
  }
  const parts = useDoc((s) => s.parts);
  const ghosts = useDoc((s) => s.ghosts);
  const last = useDoc((s) => s.lastImport);
  const busy = useDoc((s) => s.working);
  const problem = useDoc((s) => s.problems.models);
  const displaced = useUi(moved);
  const level = useUi((s) => s.importRepair);
  const { loadModels, select } = useDoc.getState();
  const { setImportRepair } = useUi.getState();

  useEffect(() => {
    void loadModels();
  }, [loadModels]);

  return (
    <>
      {inspect && <StepInspector key={project + "/" + inspect.model} model={inspect.model} initialPeer={inspect.peer} project={project}
        close={() => setInspect(undefined)} />}
      <div className="panel-head">
        <h2>
          Модели <span className="count">{models.length}</span>
        </h2>
      </div>
      <div className="scroll pad">
        <button className="drop-target" onClick={() => void importModel()} disabled={busy}>
          <FileInput size={22} strokeWidth={1.6} />
          <span className="drop-title">{busy ? "Ставлю на стол…" : "Открыть файл…"}</span>
          <span className="sub">STEP / STP · детали и сборки</span>
          <span className="sub">STL · 3MF · OBJ · PLY</span>
        </button>
        <div className="row" style={{ marginTop: 8 }}>
          <select
            className="field"
            value={level}
            onChange={(e) => setImportRepair(e.target.value)}
            title={LEVELS.find((l) => l.key === level)?.hint}
            aria-label="Ремонт при импорте"
          >
            {LEVELS.map((item) => (
              <option key={item.key} value={item.key} title={item.hint}>
                {item.label}
              </option>
            ))}
          </select>
        </div>

        {assemblies.size > 0 && <StepProposal key={project} project={project} busy={busy} />}
        <StepHistory key={project} project={project} busy={busy} />
        {Array.from(assemblies, ([id, group]) => (
          <StepReview key={JSON.stringify([project, id, group.map(m => m.name)])}
            project={project} model={group[0]} count={group.length} busy={busy} open={setInspect} />
        ))}
        {problem && <div className="alert">{problem}</div>}

        {last && (
          <>
            <div className={`verdict compact ${last.fits ? "good" : "warn"}`}>
              <div>
                <div className="verdict-title">{last.file}</div>
                <div className="verdict-sub">
                  на столе деталей: {last.parts.length}
                  {last.note ? ` · ${last.note}` : ""}
                </div>
              </div>
            </div>
            {last.file_notes.map((n) => (
              <div key={n} className="sub warn">— {n}</div>
            ))}
            {last.parts.map((p) => (
              <button key={p.part} className="model-line" onClick={() => select(p.part)}
                      title="Выделить деталь">
                <span className="param-name">{p.part}</span>
                <span className="sub">
                  {[
                    p.steps.length ? `ремонт: ${p.steps.join(" + ")}` : "без ремонта",
                    p.bodies > 1 ? `тел ${p.bodies}` : "",
                    p.sealed_voids ? `запаянных полостей ${p.sealed_voids}` : "",
                    p.healthy ? "" : "с замечаниями",
                  ].filter(Boolean).join(" · ")}
                </span>
                {p.notes.map((n) => (
                  <span key={n} className={`sub ${/НЕ |ВНИМАНИЕ/.test(n) ? "bad" : "dim"}`}>{n}</span>
                ))}
              </button>
            ))}
          </>
        )}

        <h2 className="section-title">В проекте</h2>
        {models.length === 0 && (
          <div className="empty">
            Чужих моделей пока нет. Импортированная живёт в imported/&lt;имя&gt;/ вместе
            с нетронутым исходником и журналом ремонта, а в скрипте детали берётся
            одной строкой: <code>imported("имя")</code>.
          </div>
        )}
        {models.map((model) => {
          const cad = model.step;
          const view = ghosts.find((g) => g.name === model.name);
          return (
            <div key={model.name} className="model">
              <div className="param-head">
                <PackageOpen size={15} className="dim" />
                <span className="param-name">{model.name}</span>
                <span className="param-value">
                  {model.triangles.toLocaleString("ru-RU")} гр.
                </span>
                {view && <GhostActions view={view} />}
              </div>
              {view && view.used_by.length > 0 && (
                <div className="sub good">деталь: {view.used_by.join(", ")}</div>
              )}
              <div className="sub">
                <span className={model.healthy ? "good" : "warn"}>
                  {model.healthy ? "цел" : "с замечаниями"}
                </span>
                {model.steps.length > 0 && <span> · ремонт: {model.steps.join(" + ")}</span>}
              </div>
              <div className="sub dim">{model.source}</div>
              {cad && Array.isArray(cad.size_mm) && cad.size_mm.length === 3 &&
                [...cad.size_mm, cad.volume_mm3, cad.faces, cad.deflection_mm].every(Number.isFinite) && (
                <section className="step-card" aria-label="Исходная геометрия STEP">
                  <div className="step-heading"><strong>STEP</strong> Габариты исходника, мм</div>
                  <dl className="step-axes">
                    {cad.size_mm.map((size, i) => (
                      <div key={i}>
                        <dt>{"XYZ"[i]}</dt>
                        <dd title={String(size)}>{size.toLocaleString("ru-RU", { maximumFractionDigits: 3 })}</dd>
                      </div>
                    ))}
                  </dl>
                  <div className="step-stat">Объём, мм³ <strong>{cad.volume_mm3.toLocaleString("ru-RU", { maximumFractionDigits: 3 })}</strong></div>
                  <div className="step-stat">Грани B-Rep <strong>{cad.faces}</strong></div>
                  <div className="sub">Штангенциркуль в сцене работает по сетке. Параметр отклонения при построении — {cad.deflection_mm.toLocaleString("ru-RU")} мм.</div>
                  <button disabled={busy} onClick={() => setInspect({ model: model.name })}>
                    <Ruler size={15} /> Измерить грани STEP
                  </button>
                  {model.part_names?.map((part) => (
                    <button key={part} disabled={busy || displaced || !parts[part]}
                      title={displaced ? "Верните детали в положение сборки" : "Штангенциркуль по сетке"}
                      onClick={() => {
                        select(part);
                        const ui = useUi.getState();
                        if (ui.hidden.includes(part)) ui.toggleHidden(part);
                        ui.setTool("distance");
                        viewport.fit(part);
                      }}>
                      <Ruler size={15} /> По сетке · {part}
                    </button>
                  ))}
                </section>
              )}
            </div>
          );
        })}
      </div>
    </>
  );
}
