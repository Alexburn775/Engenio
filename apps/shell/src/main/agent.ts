/**
 * Терминал системного Claude Code или Codex. У каждого свой CLI, настройки
 * и авторизация. Временный MCP подключается к серверу открытого проекта.
 */
import { spawn as ptySpawn, type IPty } from "node-pty";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";

import { pythonExe } from "./paths";
import { Backlog } from "./backlog";
import { agentArgs, pluginDir } from "./plugin";
import { proxyEnvironment, type AgentKind, type AgentSettings } from "./agent-settings";

export const AGENT_LABELS: Record<AgentKind, string> = { claude: "Claude Code", codex: "Codex" };
const MCP_ARGS = ["-m", "engenio.cli", "mcp", "--stdio"];

export interface AgentEndpoint {
  port: number;
  token: string;
  project: string;
}

function canExecute(file: string): boolean {
  try {
    fs.accessSync(file, fs.constants.X_OK);
    return fs.statSync(file).isFile();
  } catch {
    return false;
  }
}

function findAgent(kind: AgentKind, variable: string): string | undefined {
  const explicit = process.env[variable];
  if (explicit) {
    const file = path.resolve(explicit);
    return canExecute(file) ? file : undefined;
  }
  const candidates = [
    path.join(os.homedir(), ".local", "bin", kind),
    ...(process.env.PATH ?? "").split(path.delimiter)
      .filter((dir) => path.isAbsolute(dir)).map((dir) => path.join(dir, kind)),
    `/usr/local/bin/${kind}`,
    `/usr/bin/${kind}`,
  ];
  return candidates.find(canExecute);
}

export type StartResult = { ok: true; kind: AgentKind; backlog?: string } | { ok: false; error: string };

export class Agent {
  private pty: IPty | null = null;
  private dir: string | null = null;
  private provider: AgentKind | null = null;
  private readonly backlog = new Backlog();
  /** Когда запущен нынешний `claude`, мс; 0 — не запущен. */
  private started = 0;

  get running(): boolean {
    return this.pty !== null;
  }

  get kind(): AgentKind | null {
    return this.provider;
  }

  /** Время запуска идущего `claude` — чтобы не принять прошлую сессию за эту. */
  get startedAt(): number {
    return this.pty ? this.started : 0;
  }

  /**
   * Рукопожатие с токеном лежит в файле 0600 внутри случайного каталога 0700.
   * MCP-клиенту передаётся путь. Codex получает конфиг только на этот запуск.
   */
  private prepare(endpoint: AgentEndpoint, kind: AgentKind, command: string): ReturnType<typeof agentArgs> {
    const base = process.env.XDG_RUNTIME_DIR || os.tmpdir();
    this.dir = fs.mkdtempSync(path.join(base, "engenio-agent-"));
    const handshake = path.join(this.dir, "handshake.json");
    fs.writeFileSync(
      handshake,
      JSON.stringify({ port: endpoint.port, token: endpoint.token,
                       pid: process.pid, project: endpoint.project }),
      { mode: 0o600, flag: "wx" },
    );
    if (kind === "codex") {
      // В каталоге проекта может лежать свой модуль engenio. Берём пакет из .venv.
      return { ok: true, args: ["-I", "-m", "engenio.tools.codex_adapter", "launch", command, handshake, pluginDir] };
    }
    const config = path.join(this.dir, "mcp.json");
    fs.writeFileSync(
      config,
      JSON.stringify(
        {
          mcpServers: {
            engenio: {
              command: pythonExe,
              args: MCP_ARGS,
              env: { ENGENIO_HANDSHAKE: handshake },
            },
          },
        },
        null,
        2,
      ),
      { mode: 0o600, flag: "wx" },
    );
    return agentArgs(config);
  }

  start(
    endpoint: AgentEndpoint,
    size: { cols: number; rows: number },
    onData: (chunk: string) => void,
    onExit: (code: number) => void,
    { kind, proxy }: AgentSettings,
    attachOnly = false,
  ): StartResult {
    // Уже работает — окно перезагрузилось (упал процесс отрисовки): отдаём
    // хвост вывода, и страница показывает экран как был. Данные дальше идут
    // тем же каналом ПОСЛЕ этого ответа, так что хвост и поток не расходятся.
    if (this.pty && this.provider) {
      this.resize(size.cols, size.rows);
      return { ok: true, kind: this.provider, backlog: this.backlog.text() };
    }
    if (attachOnly) return { ok: false, error: "Сеанс агента завершился." };
    const variable = kind === "claude" ? "ENGENIO_CLAUDE" : "ENGENIO_CODEX";
    const command = findAgent(kind, variable);
    if (!command) {
      return {
        ok: false,
        error: `${AGENT_LABELS[kind]} не найден. Установите CLI или укажите путь через ${variable}.`,
      };
    }
    const env = proxyEnvironment(proxy, process.env);
    env.TERM = "xterm-256color";
    delete env.ENGENIO_HANDSHAKE;
    delete env.ENGENIO_DESKTOP_LAUNCH;   // режим окна не должен переходить к дочерним командам
    delete env.ENGENIO_SCENARIO;
    delete env.CODEX_THREAD_ID;

    // Метки сессии, ЗАПУСТИВШЕЙ Engenio. Если Engenio открыт из другого Claude
    // Code, встроенный агент унаследовал бы их и счёл себя потомком чужой
    // сессии: делил бы сокет обмена сообщениями и токен, а запись истории
    // отключалась бы с предупреждением про CLAUDE_CODE_CHILD_SESSION.
    //
    // Это именно дескрипторы сеанса, а не настройка: настройки Claude Code
    // живут в ~/.claude/settings.json, и их это не касается. Пользовательские
    // ANTHROPIC_* под правило не попадают и наследуются как прежде.
    for (const name of Object.keys(env)) {
      if (name.startsWith("CLAUDE_CODE_") ||
          name === "CLAUDECODE" ||
          name === "CLAUDE_PID" ||
          name === "CLAUDE_EFFORT" ||
          name === "CLAUDE_BRIDGE_SESSION") {
        delete env[name];
      }
    }

    let pty: IPty;
    try {
      const launch = this.prepare(endpoint, kind, command);
      if (!launch.ok) {
        this.cleanup();
        return launch;
      }
      pty = ptySpawn(kind === "codex" ? pythonExe : command, launch.args, {
        name: "xterm-256color",
        cols: Math.max(20, size.cols),
        rows: Math.max(5, size.rows),
        // cwd — каталог проекта, поэтому Read/Edit/Grep у агента естественно
        // попадают в parts/, params/ и NOTES.md.
        cwd: endpoint.project,
        env,
      });
    } catch (e) {
      this.cleanup();
      return { ok: false, error: e instanceof Error ? e.message : String(e) };
    }
    this.pty = pty;
    this.provider = kind;
    this.started = Date.now();

    // Обработчики привязаны к СВОЕМУ процессу и своим файлам (идея из Kadr).
    // `stop` не ждёт смерти процесса: убитый claude может выйти уже после
    // того, как запущен следующий, — и прежде его onExit обнулял ссылку на
    // НОВЫЙ процесс (тот оставался без управления), стирал его файлы и
    // сообщал окну «агент вышел», а его поздний вывод ложился в чужой экран.
    const dir = this.dir;
    this.backlog.clear();
    pty.onData((chunk) => {
      if (this.pty !== pty) return;
      this.backlog.push(chunk);
      onData(chunk);
    });
    pty.onExit(({ exitCode }) => {
      removeSessionDir(dir);
      if (this.pty === pty) {
        this.pty = null;
        this.provider = null;
        this.dir = null;
        onExit(exitCode);
      }
    });
    return { ok: true, kind };
  }

  write(data: string): void {
    this.pty?.write(data);
  }

  resize(cols: number, rows: number): void {
    try {
      this.pty?.resize(Math.max(20, cols), Math.max(5, rows));
    } catch {
      /* терминал мог уже закрыться — не беда */
    }
  }

  stop(): void {
    const pty = this.pty;
    this.pty = null;
    this.provider = null;
    try {
      pty?.kill();
    } catch {
      /* уже мёртв */
    }
    this.cleanup();
  }

  private cleanup(): void {
    removeSessionDir(this.dir);
    this.dir = null;
  }
}

function removeSessionDir(dir: string | null): void {
  if (!dir) return;
  try {
    fs.rmSync(dir, { recursive: true, force: true });
  } catch {
    /* не прерывать остановку агента */
  }
}
