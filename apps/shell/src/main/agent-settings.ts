import { randomUUID } from "node:crypto";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";

export type AgentKind = "claude" | "codex";

export interface AgentSettings {
  kind: AgentKind;
  /** null — окружение; пустая строка — прямое подключение. */
  proxy: string | null;
}

export type SaveAgentSettingsResult =
  | { ok: true; settings: AgentSettings }
  | { ok: false; error: string };

const DEFAULTS: AgentSettings = { kind: "claude", proxy: null };
const HTTP_PROXY_KEYS = ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"];
const ALL_PROXY_KEYS = ["ALL_PROXY", "all_proxy"];

function settingsFile(env: NodeJS.ProcessEnv): string {
  return path.join(env.XDG_CONFIG_HOME || path.join(env.HOME || os.homedir(), ".config"),
    "engenio", "agent.json");
}

function checkedSettings(data: unknown): AgentSettings {
  if (!data || typeof data !== "object") throw new Error("Ожидались настройки агента.");
  const { kind, proxy } = data as Record<string, unknown>;
  if (kind !== "claude" && kind !== "codex") throw new Error("Неизвестный агент.");
  if (proxy === null) return { kind, proxy };
  if (typeof proxy !== "string") throw new Error("Укажите адрес прокси.");
  const address = proxy.trim();
  if (address === "") return { kind, proxy: "" };
  // Явный порт сохраняем и для стандартных 80/443, которые URL.port убирает.
  const match = /^https?:\/\/(?:\[[0-9a-f:.]+\]|[\w.-]+):(\d{1,5})\/?$/i.exec(address);
  if (!match || Number(match[1]) < 1 || Number(match[1]) > 65535 || !URL.canParse(address)) {
    throw new Error("Укажите HTTP(S)-адрес с портом, например http://127.0.0.1:10808.");
  }
  const url = new URL(address);
  return { kind, proxy: `${url.protocol}//${url.hostname}:${Number(match[1])}` };
}

export function loadAgentSettings(env: NodeJS.ProcessEnv = process.env): AgentSettings {
  try {
    return checkedSettings(JSON.parse(fs.readFileSync(settingsFile(env), "utf8")));
  } catch {
    return DEFAULTS;
  }
}

export function saveAgentSettings(
  data: unknown, env: NodeJS.ProcessEnv = process.env,
): SaveAgentSettingsResult {
  let settings: AgentSettings;
  try {
    settings = checkedSettings(data);
  } catch (e) {
    return { ok: false, error: (e as Error).message };
  }
  const file = settingsFile(env);
  const tmp = `${file}.${randomUUID()}.tmp`;
  try {
    fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
    fs.writeFileSync(tmp, JSON.stringify(settings, null, 2) + "\n", { mode: 0o600, flag: "wx" });
    fs.renameSync(tmp, file);
    return { ok: true, settings };
  } catch {
    try { fs.rmSync(tmp, { force: true }); } catch { /* запись уже не удалась */ }
    return { ok: false, error: "Не удалось сохранить настройки агента." };
  }
}

export function proxyEnvironment(
  proxy: AgentSettings["proxy"], parent: NodeJS.ProcessEnv,
): NodeJS.ProcessEnv {
  const env = { ...parent };
  // ENGENIO_PROXY из окружения — прежний способ явного выбора прокси.
  const configured = proxy ?? env.ENGENIO_PROXY?.trim() ?? null;
  if (proxy !== null) env.ENGENIO_PROXY = proxy;
  if (configured !== null) {
    for (const key of [...HTTP_PROXY_KEYS, ...ALL_PROXY_KEYS]) delete env[key];
    if (configured) {
      for (const key of HTTP_PROXY_KEYS) env[key] = configured;
    }
  }
  const exclusions = [env.NO_PROXY, env.no_proxy, "127.0.0.1,localhost,::1"]
    .flatMap((value) => value?.split(",").map((host) => host.trim()).filter(Boolean) ?? []);
  env.NO_PROXY = env.no_proxy = [...new Set(exclusions)].join(",");
  return env;
}
