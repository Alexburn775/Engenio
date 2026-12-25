/**
 * Терминал агента: поздний выход ОСТАНОВЛЕННОГО claude не трогает новый.
 *
 * `stop` не ждёт смерти процесса. Прежде его onExit, пришедший после запуска
 * следующего, обнулял ссылку на НОВЫЙ процесс (тот оставался без управления),
 * стирал его файлы сеанса и говорил окну «агент вышел»; поздний вывод
 * старого ложился в новый экран. Идея проверки — из Kadr.
 */
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

interface FakePty {
  pid: number;
  data: (chunk: string) => void;
  exit: (code: number) => void;
  killed: boolean;
  command: string;
  args: string[];
  options: { cwd: string; env: NodeJS.ProcessEnv };
}
const spawned: FakePty[] = [];
let spawnError: Error | null;

vi.mock("node-pty", () => ({
  spawn: (command: string, args: string[], options: FakePty["options"]) => {
    if (spawnError) throw spawnError;
    const fake: FakePty = {
      pid: 1000 + spawned.length, data: () => {}, exit: () => {}, killed: false,
      command, args, options,
    };
    spawned.push(fake);
    return {
      pid: fake.pid,
      onData: (cb: (chunk: string) => void) => { fake.data = cb; },
      onExit: (cb: (e: { exitCode: number }) => void) => { fake.exit = (code) => cb({ exitCode: code }); },
      write: () => {},
      resize: () => {},
      kill: () => { fake.killed = true; },
    };
  },
}));

const { Agent } = await import("../agent");
const { pythonExe } = await import("../paths");
const { pluginDir } = await import("../plugin");

const endpoint = { port: 1, token: "t", project: "/tmp" };
const size = { cols: 80, rows: 24 };
const claude = { kind: "claude", proxy: null } as const;
const codex = { kind: "codex", proxy: "http://127.0.0.1:8765" } as const;
let runtime = "";
const saved = { ...process.env };

beforeEach(() => {
  spawned.length = 0;
  spawnError = null;
  runtime = fs.mkdtempSync(path.join(os.tmpdir(), "engenio-agent-"));
  process.env.XDG_RUNTIME_DIR = runtime;
  process.env.ENGENIO_CLAUDE = "/bin/sh";               // существует; не запускается
  process.env.ENGENIO_CODEX = "/bin/sh";
});
afterEach(() => {
  process.env = { ...saved };
  fs.rmSync(runtime, { recursive: true, force: true });
});

const sessionFiles = () => fs.readdirSync(runtime).flatMap((dir) => {
  const session = path.join(runtime, dir);
  return fs.readdirSync(session).map((name) => path.join(session, name));
});

describe("агент", () => {
  it("поздний выход остановленного claude не трогает новый", () => {
    const agent = new Agent();
    const exits: number[] = [];
    const screen: string[] = [];
    expect(agent.start(endpoint, size, (c) => screen.push(c), (c) => exits.push(c), claude).ok).toBe(true);
    const [first] = spawned;

    agent.stop();                                     // убит, но ещё не вышел
    expect(first.killed).toBe(true);
    expect(agent.start(endpoint, size, (c) => screen.push(c), (c) => exits.push(c), claude).ok).toBe(true);
    const second = spawned[1];
    const files = sessionFiles();
    expect(files.length).toBe(2);                     // рукопожатие и конфиг нового

    first.data("поздний вывод старого");
    first.exit(129);

    expect(agent.running).toBe(true);                 // новый по-прежнему под управлением
    expect(exits).toEqual([]);                        // окну не сказано «вышел»
    expect(screen).toEqual([]);                       // чужой вывод не лёг на экран
    expect(sessionFiles()).toEqual(files);            // файлы нового целы

    second.data("свой вывод");
    second.exit(0);
    expect(screen).toEqual(["свой вывод"]);
    expect(exits).toEqual([0]);
    expect(agent.running).toBe(false);
    expect(sessionFiles()).toEqual([]);               // свои файлы убраны при выходе
  });

  it("обычный выход по-прежнему доходит до окна и убирает файлы", () => {
    const agent = new Agent();
    const exits: number[] = [];
    agent.start(endpoint, size, () => {}, (c) => exits.push(c), claude);
    expect(sessionFiles().length).toBe(2);
    spawned[0].exit(3);
    expect(exits).toEqual([3]);
    expect(agent.running).toBe(false);
    expect(sessionFiles()).toEqual([]);
  });

  it("повторный запуск при живом процессе отдаёт хвост, а не второй процесс", () => {
    const agent = new Agent();
    agent.start(endpoint, size, () => {}, () => {}, claude);
    spawned[0].data("экран до перезагрузки окна");
    const again = agent.start(endpoint, size, () => {}, () => {}, codex, true);
    expect(spawned.length).toBe(1);
    expect(again).toEqual({ ok: true, kind: "claude", backlog: "экран до перезагрузки окна" });
  });

  it("интегрирует Codex с выбранным прокси и хранит токен только в рукопожатии", () => {
    process.env.ENGENIO_HANDSHAKE = "/tmp/old";
    process.env.ENGENIO_DESKTOP_LAUNCH = "1";
    process.env.CODEX_THREAD_ID = "unrelated";
    const agent = new Agent();
    const project = { ...endpoint, token: "secret-token-fixture", project: "/tmp/деталь с пробелом" };
    expect(agent.start(project, size, () => {}, () => {}, codex)).toEqual({ ok: true, kind: "codex" });
    const [pty] = spawned;
    const [handshake] = sessionFiles();
    expect(sessionFiles()).toHaveLength(1);
    expect(pty.command).toBe(pythonExe);
    expect(pty.options.cwd).toBe(project.project);
    expect(pty.options.env.HTTPS_PROXY).toBe(codex.proxy);
    expect(pty.options.env.NO_PROXY).toContain("127.0.0.1");
    expect(pty.options.env.ENGENIO_HANDSHAKE).toBeUndefined();
    expect(pty.options.env.ENGENIO_DESKTOP_LAUNCH).toBeUndefined();
    expect(pty.options.env.CODEX_THREAD_ID).toBeUndefined();
    expect(pty.args).toEqual([
      "-I", "-m", "engenio.tools.codex_adapter", "launch", process.env.ENGENIO_CODEX, handshake, pluginDir,
    ]);
    expect(pty.args.join(" ")).not.toContain(project.token);
    expect(fs.statSync(handshake).mode & 0o777).toBe(0o600);
    expect(fs.statSync(path.dirname(handshake)).mode & 0o777).toBe(0o700);
    expect(JSON.parse(fs.readFileSync(handshake, "utf8"))).toMatchObject(project);
    pty.exit(0);
    expect(agent.kind).toBeNull();
    expect(sessionFiles()).toEqual([]);
  });

  it("убирает рукопожатие при ошибке запуска и позволяет повторить запуск", () => {
    const agent = new Agent();
    spawnError = new Error("PTY недоступен");
    expect(agent.start(endpoint, size, () => {}, () => {}, codex)).toEqual({
      ok: false, error: "PTY недоступен",
    });
    expect(fs.readdirSync(runtime)).toEqual([]);
    spawnError = null;
    expect(agent.start(endpoint, size, () => {}, () => {}, codex).ok).toBe(true);
  });

  it("перезагрузка окна не запускает новый процесс, если старый успел выйти", () => {
    const agent = new Agent();
    expect(agent.start(endpoint, size, () => {}, () => {}, codex, true).ok).toBe(false);
    expect(spawned).toEqual([]);
    expect(fs.readdirSync(runtime)).toEqual([]);
  });
});
