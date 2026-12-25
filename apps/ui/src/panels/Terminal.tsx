/**
 * Терминал системного Claude Code или Codex. Окно показывает вывод CLI и
 * передаёт нажатия.
 *
 * Панель не размонтируется при закрытии: разговор с агентом обязан пережить
 * случайное нажатие на «скрыть». Скрывается она стилем, а процесс живёт до
 * закрытия приложения.
 *
 * ЗАПУСК — ПО ПРОСЬБЕ. Нижняя панель открыта с первого кадра, и поднимать
 * агента от одного её вида значило бы запускать его каждому, кто просто
 * открыл окно. Поэтому до первой просьбы — карточка с кнопкой; просьба — это
 * кнопка, пункт меню или «Агент» в строке состояния.
 *
 * ПОСЛЕ ПАДЕНИЯ ОКНА CLI продолжает работать в оболочке. Перезагруженная
 * страница спрашивает, жив ли он, и подключается сама: оболочка отдаёт хвост
 * вывода, и экран терминала — как был, разговор — тот же.
 */
import { FitAddon } from "@xterm/addon-fit";
import { Terminal as Xterm } from "@xterm/xterm";
import { Play, RotateCcw, SquareTerminal } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import "@xterm/xterm/css/xterm.css";

import type { AgentKind } from "../../../shell/src/main/agent-settings";
import { useDoc } from "../store/doc";
import { useUi } from "../store/ui";
import { AGENT_LABELS, agentBridge } from "../transport/agent";

/** Шрифт терминала: тот же моноширинный, что у чисел в окне. */
const MONO = '"JetBrains Mono Variable", "DejaVu Sans Mono", monospace';

/** Цвета под тему окна; фон — ровно фон нижней панели (`--dock`). */
const THEME = {
  background: "#0c1118",
  foreground: "#d5dde8",
  cursor: "#5fb3ff",
  cursorAccent: "#0c1118",
  selectionBackground: "#1f3552",
  black: "#141b24",
  red: "#ff6b7a",
  green: "#3ee08f",
  yellow: "#ffc861",
  blue: "#5aa9ff",
  magenta: "#c79bff",
  cyan: "#53d6e8",
  white: "#d5dde8",
  brightBlack: "#5d6b7e",
  brightRed: "#ff8a96",
  brightGreen: "#6cf0ab",
  brightYellow: "#ffd98a",
  brightBlue: "#86c1ff",
  brightMagenta: "#dbbcff",
  brightCyan: "#86e6f2",
  brightWhite: "#f3f6fb",
};

export function TerminalPanel({ visible }: { visible: boolean }) {
  const hostRef = useRef<HTMLDivElement>(null);
  const termRef = useRef<Xterm | null>(null);
  const fitRef = useRef<FitAddon | null>(null);
  const started = useRef(false);
  const launchId = useRef(0);
  const [kind, setKind] = useState<AgentKind | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [exited, setExited] = useState<number | null>(null);
  const [request, setRequest] = useState<"start" | "attach" | null>(null);
  const [ready, setReady] = useState(false);
  const wantsTerminal = request !== null || ready;
  const ask = useUi((s) => s.agentAsk);
  const state = useUi((s) => s.agent);
  const defaultAgent = useUi((s) => s.defaultAgent);
  const project = useDoc((s) => s.project);
  const { setAgent } = useUi.getState();

  const cleanupRef = useRef<(() => void) | null>(null);

  // Просьба снаружи — «Агент» в строке состояния или меню.
  useEffect(() => {
    if (ask > 0) setRequest("start");
  }, [ask]);

  // Восстановление окна подключается только к уже живому терминалу.
  useEffect(() => {
    const agent = agentBridge();
    let active = true;
    void agent?.settings().then((s) => {
      if (active) useUi.getState().setDefaultAgent(s.kind);
    }).catch(() => undefined);
    void agent?.status().then((s) => {
      if (!active || !s.running) return;
      setKind(s.kind);
      setRequest((before) => before ?? "attach");
    }).catch(() => undefined);
    return () => { active = false; };
  }, []);

  // Создание — при первой просьбе на ВИДИМОЙ панели. xterm меряет узел,
  // чтобы посчитать размер знакоместа; открытый в скрытой панели, он получает
  // нули — отсюда и не работавший ввод, и сорванный расчёт строк. Шрифт
  // дожидаемся по той же причине: знакоместо меряется по нему.
  useEffect(() => {
    const host = hostRef.current;
    const agent = agentBridge();
    if (!visible || !wantsTerminal || !host || !agent || termRef.current) return;
    let cancelled = false;

    void document.fonts.load(`13px ${MONO}`).catch(() => undefined).then(() => {
      if (cancelled || termRef.current) return;
      const term = new Xterm({
        fontFamily: MONO,
        fontSize: 13,
        lineHeight: 1.3,
        cursorBlink: true,
        scrollback: 20000,
        theme: THEME,
        // Агент рисует рамки и полосы прогресса псевдографикой; без этого рвётся.
        allowProposedApi: true,
      });
      const fit = new FitAddon();
      term.loadAddon(fit);
      term.open(host);
      termRef.current = term;
      fitRef.current = fit;

      term.onData((data) => agent.write(data));
      const offData = agent.onData((chunk) => term.write(chunk));
      const offExit = agent.onExit((code) => {
        term.writeln(`\r\n\x1b[90m— агент завершился, код ${code} —\x1b[0m`);
        launchId.current++;
        started.current = false;
        setExited(code);
        setAgent("exited");
      });

      const observer = new ResizeObserver(() => {
        if (host.clientHeight < 10) return;     // панель скрыта или ещё не разложена
        try {
          fit.fit();
          agent.resize(term.cols, term.rows);
        } catch {
          /* размер ещё не устоялся */
        }
      });
      observer.observe(host);

      cleanupRef.current = () => {
        observer.disconnect();
        offData();
        offExit();
        term.dispose();
        termRef.current = null;
      };
      setReady(true);
    });
    return () => {
      cancelled = true;
    };
  }, [visible, wantsTerminal, setAgent]);

  // Разбор — только при закрытии окна. Скрытие панели терминал не трогает:
  // разговор с агентом обязан пережить случайное нажатие на «скрыть».
  useEffect(() => () => cleanupRef.current?.(), []);

  useEffect(() => {
    if (!visible || !ready || !request) return;
    const term = termRef.current;
    const fit = fitRef.current;
    const agent = agentBridge();
    if (!term || !fit || !agent) return;
    const timer = window.setTimeout(() => {
      setRequest(null);
      if (started.current) return;
      started.current = true;
      const id = ++launchId.current;
      setProblem(null);
      setExited(null);
      setAgent("starting");
      try { fit.fit(); } catch { /* размер ещё не устоялся */ }
      const fail = (error: string) => {
        if (id !== launchId.current) return;
        setProblem(error);
        setAgent("failed");
        started.current = false;
      };
      void agent.start(term.cols, term.rows, request === "attach").then((result) => {
        if (id !== launchId.current) return;
        if (!result.ok) {
          fail(result.error);
          return;
        }
        setKind(result.kind);
        if (result.backlog !== undefined) {
          // Восстановить экран и попросить TUI перерисоваться под новый размер.
          term.reset();
          term.write(result.backlog);
          agent.resize(term.cols, Math.max(5, term.rows - 1));
          window.setTimeout(() => {
            if (id === launchId.current) agent.resize(term.cols, term.rows);
          }, 120);
        }
        setAgent("running");
        term.focus();
      }).catch((e: unknown) => {
        fail(e instanceof Error ? e.message : String(e));
      });
    }, 40);
    return () => window.clearTimeout(timer);
  }, [ready, request, setAgent, visible]);

  // Возврат фокуса после показа панели: без этого нажатия уходят кнопке,
  // которой её открыли, и человек печатает в пустоту.
  useEffect(() => {
    if (!visible || !ready || state !== "running") return;
    const id = window.setTimeout(() => termRef.current?.focus(), 200);
    return () => window.clearTimeout(id);
  }, [visible, ready, state]);

  const available = Boolean(agentBridge());
  const intro = (state === "idle" || state === "failed") && request === null;

  return (
    <div className="terminal" style={{ display: visible ? "flex" : "none" }}>
      {intro && (
        <div className="agent-intro">
          <div className="agent-intro-icon">
            <SquareTerminal size={26} strokeWidth={1.5} />
          </div>
          <div className="agent-intro-text">
            <div className="agent-intro-title">{AGENT_LABELS[defaultAgent]}</div>
            <div className="agent-intro-sub">
              Системный агент в каталоге{" "}
              <code>{project.split("/").slice(-2).join("/") || "проекта"}</code>. Работает теми
              же операциями, что и окно: его сборки и правки появляются здесь сразу.
            </div>
          </div>
          <button className="primary" disabled={!available} onClick={() => setRequest("start")}>
            <Play size={13} fill="currentColor" /> Запустить {AGENT_LABELS[defaultAgent]}
          </button>
        </div>
      )}
      {problem && <div className="alert">{problem}</div>}
      {exited !== null && !problem && (
        <div className="terminal-exit">
          <span className="dim">{kind ? AGENT_LABELS[kind] : "Агент"} завершился (код {exited}).</span>
          <button className="ghost" onClick={() => setRequest("start")} disabled={request !== null}>
            <RotateCcw size={13} /> Запустить {AGENT_LABELS[defaultAgent]}
          </button>
        </div>
      )}
      <div
        ref={hostRef}
        className="terminal-host"
        style={{ display: wantsTerminal && !intro ? "block" : "none" }}
        onMouseDown={() => termRef.current?.focus()}
      />
    </div>
  );
}
