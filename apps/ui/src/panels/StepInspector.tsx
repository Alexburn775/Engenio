import { useEffect, useRef, useState } from "react";
import { StepResize } from "./StepResize";
import { StepHoles } from "./StepHoles";
import { useDoc } from "../store/doc";
import { runOp } from "../transport/client";
import { endpoint } from "../transport/endpoint";
import { mountStep, type StepData, type Point3, type Surface } from "../viewport/stepView";

interface Preview { url: string; revision: string; error?: string }
interface Pair {
  distance: number;
  angle?: number;
  axis_offset?: number;
  angle_kind?: string;
  points: Point3[];
  error?: string;
}

const fmt = (v: number) => v > 0 && v < 0.00005 ? v.toExponential(3).replace(".", ",")
  : v.toLocaleString("ru-RU", { maximumFractionDigits: 4 });

function FaceCard({ face, id, label }: { face: Surface; id: number; label?: string }) {
  return <section className="cad-face">
    {label && <span>{label}</span>}
    <strong>№ {id + 1} · {face.kind}</strong>
    {face.radius != null && face.major == null &&
      <b>Ø {fmt(face.radius * 2)} мм</b>}
    {face.radius != null && <span>R {fmt(face.radius)} мм</span>}
    {face.major != null && <span>Большой радиус {fmt(face.major)} мм</span>}
    {face.cone != null && <span>Угол при вершине {fmt(face.cone)}°</span>}
    <span>Площадь {fmt(face.area)} мм²</span>
  </section>;
}

export function StepInspector({ project, model, initialPeer = "", close }: {
  project: string; model: string; initialPeer?: string; close: () => void;
}) {
  const models = useDoc((s) => s.models);
  const assembly = models.find((m) => m.name === model)?.assembly_id;
  const peers = assembly ? models.filter((m) => m.assembly_id === assembly && m.name !== model) : [];
  const [peer, choose] = useState(initialPeer);
  const dialog = useRef<HTMLDialogElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const view = useRef<ReturnType<typeof mountStep> | null>(null);
  const [data, setData] = useState<StepData & { revision: string }>();
  const [group, setGroup] = useState<number[]>([]);
  const [entry, setEntry] = useState<{ face: number; point: Point3 }>();
  const [drill, setDrill] = useState(false);
  const [ids, setIds] = useState<number[]>([]);
  const [pair, setPair] = useState<Pair>();
  const [problem, setProblem] = useState("");
  const [failure, setFailure] = useState("");
  const revision = data?.revision;

  useEffect(() => {
    const modal = dialog.current!;
    modal.showModal();
    return () => modal.close();
  }, []);

  useEffect(() => {
    let live = true;
    async function load() {
      const { result } = await runOp<Preview>("step_inspect", { project, model, peer });
      if (!live) return;
      if (result.error) throw new Error(result.error);
      if (!/^\/obj\/[a-f0-9]{64}\.json$/.test(result.url)) throw new Error("Нет данных STEP.");
      const { token } = await endpoint();
      const response = await fetch(result.url, { headers: { "X-Engenio-Token": token } });
      if (!response.ok) throw new Error("Не удалось загрузить грани STEP.");
      const geometry: StepData = await response.json();
      if (!live) return;
      view.current = mountStep(canvas.current!, geometry, (id, point) => {
        setEntry(geometry.faces[id].kind === "Плоскость" ? { face: id, point } : undefined);
        setPair(undefined);
        setFailure("");
        setGroup([]);
        setIds((old) => old.includes(id) ? old.filter((n) => n !== id) : old.length === 2 ? [id] : [...old, id]);
      });
      setData({ ...geometry, revision: result.revision });
    }
    void load().catch((e) => { if (live) setProblem(String(e)); });
    return () => {
      live = false;
      view.current?.dispose();
      view.current = null;
    };
  }, [project, model, peer]);

  useEffect(() => {
    view.current?.update(ids, ids.length ? pair?.points : data?.relation?.points, group);
  }, [ids, pair, data, group]);

  useEffect(() => {
    if (ids.length !== 2 || !revision) return;
    let live = true;
    void runOp<Pair>("step_inspect", { project, model, peer, first: ids[0], second: ids[1], revision })
      .then(({ result }) => {
        if (!live) return;
        if (result.error) setFailure(result.error);
        else setPair(result);
      }).catch((e) => { if (live) setFailure(String(e)); });
    return () => { live = false; };
  }, [ids, revision, project, model, peer]);

  return <dialog ref={dialog} className="cad-dialog" aria-label="Измерения STEP"
    onKeyDown={(e) => e.stopPropagation()} onCancel={close}>
    <header>
      <strong>STEP · {model}</strong>
      <button onClick={() => view.current?.reset()} disabled={!data}>Вписать</button>
      <button onClick={close}>Закрыть</button>
    </header>
    <div className="cad-work">
      <canvas style={{ visibility: data ? "visible" : "hidden" }} ref={canvas} aria-label="Выбор граней исходной детали" />
      <aside aria-live="polite">
        <strong>Исходная геометрия STEP</strong>
        {(peers.length > 0 || peer) && <label>Сравнить с деталью
          <select className="field" style={{ width: "100%" }} value={peer} onChange={(e) => {
            setGroup([]); setIds([]); setPair(undefined); setData(undefined); setProblem(""); setFailure("");
            choose(e.target.value);
          }}>
            <option value="">Только {model}</option>
            {peers.map((m) => <option key={m.name} value={m.name}>{m.name}</option>)}
          </select>
        </label>}
        {data?.relation && <section className="cad-result">
          По всей паре тел
          {data.relation.kind === "gap" ? <b>Зазор {fmt(data.relation.value)} мм</b>
            : data.relation.kind === "contact" ? <b>Касание в пределах точности ядра</b>
            : <b style={{ color: "var(--bad)" }}>Пересечение {fmt(data.relation.value)} мм³</b>}
          <span>В исходном положении до правок</span>
        </section>}
        {problem ? <div className="alert">{problem}</div> : !data ? "Читаю STEP…" : <>
          <span>Граней · {data.faces.length}</span>
          <p>Поверните деталь мышью. Колесо меняет масштаб. Выберите одну грань для размеров или две для расстояния.</p>
          {!peer && revision && <p>Для нового отверстия выберите точку на плоской грани.</p>}
          {!peer && revision && entry && ids.length === 1 && ids[0] === entry.face && <>
            <button onClick={() => setDrill(true)}>Добавить отверстие</button>
            {drill && <StepResize action="add" project={project} model={model} revision={revision}
              face={entry.face} point={entry.point} diameter={0} close={() => setDrill(false)} />}
          </>}
          {!peer && revision && <StepHoles key={revision} project={project} model={model}
            revision={revision} faceCount={data.faces.length} selected={ids}
            pick={(id, faces) => { setGroup(faces); setIds(id == null ? [] : [id]); setPair(undefined); setFailure(""); }} />}
          {ids.map((n) => <FaceCard key={n} face={data.faces[n]} id={n}
            label={peer ? (data.faces[n].owner ? peer : model) : undefined} />)}
          {failure && <div className="alert">{failure}</div>}
          {ids.length === 2 && !pair && !failure && "Вычисляю расстояние…"}
          {pair && <section className="cad-result">
            Между выбранными гранями
            <b>{fmt(pair.distance)} мм</b>
            {pair.axis_offset != null && <span>Смещение осей · {fmt(pair.axis_offset)} мм</span>}
            {pair.angle != null && <span>Угол между {pair.angle_kind} · {fmt(pair.angle)}°</span>}
          </section>}
          <button disabled={!ids.length} onClick={() => {
            setGroup([]); setIds([]); setPair(undefined); setFailure("");
          }}>Сбросить выбор</button>
        </>}
      </aside>
    </div>
  </dialog>;
}
