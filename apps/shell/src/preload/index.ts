/**
 * Мост между оболочкой и окном. Всё, что окно может попросить у Node, — здесь.
 *
 * Поверхность нарочно крошечная: окно исполняет код, собранный из исходников
 * проекта, и чем меньше ему доступно, тем меньше цена ошибки в нём.
 */
import { contextBridge, ipcRenderer } from "electron";
import type { StartResult } from "../main/agent";
import type { AgentKind, AgentSettings, SaveAgentSettingsResult } from "../main/agent-settings";

const agent = {
  settings: () => ipcRenderer.invoke("engenio:agent:settings") as Promise<AgentSettings>,
  saveSettings: (settings: AgentSettings) =>
    ipcRenderer.invoke("engenio:agent:save-settings", settings) as Promise<SaveAgentSettingsResult>,
  start: (cols: number, rows: number, attachOnly = false) =>
    ipcRenderer.invoke("engenio:agent:start", { cols, rows, attachOnly }) as Promise<StartResult>,
  status: () =>
    ipcRenderer.invoke("engenio:agent:status") as Promise<{ running: boolean; kind: AgentKind | null }>,
  context: () =>
    ipcRenderer.invoke("engenio:agent:context") as Promise<{ tokens: number; at: number } | null>,
  write: (data: string) => ipcRenderer.send("engenio:agent:write", data),
  resize: (cols: number, rows: number) => ipcRenderer.send("engenio:agent:resize", cols, rows),
  stop: () => ipcRenderer.send("engenio:agent:stop"),
  onData: (callback: (chunk: string) => void) => {
    const listener = (_event: unknown, chunk: string) => callback(chunk);
    ipcRenderer.on("engenio:agent:data", listener);
    return () => ipcRenderer.removeListener("engenio:agent:data", listener);
  },
  onExit: (callback: (code: number) => void) => {
    const listener = (_event: unknown, code: number) => callback(code);
    ipcRenderer.on("engenio:agent:exit", listener);
    return () => ipcRenderer.removeListener("engenio:agent:exit", listener);
  },
};

export type AgentBridge = typeof agent;

/**
 * Вызов открытия проекта с вестью «открываю <имя>»: проект открывается в том
 * же окне, и пока поднимается его сервер, окно показывает прежний проект.
 * Весть — обратным вызовом на время ОДНОГО вызова, а не отдельным ключом моста.
 */
function opening(channel: string, onOpening?: (name: string) => void, ...args: unknown[]) {
  const listener = (_event: unknown, name: string) => onOpening?.(String(name));
  ipcRenderer.on("engenio:switching", listener);
  return (ipcRenderer.invoke(channel, ...args) as Promise<{ ok: boolean; error: string }>)
    .finally(() => ipcRenderer.removeListener("engenio:switching", listener));
}

contextBridge.exposeInMainWorld("engenio", {
  /** Токен для подписи запросов к серверу и путь открытого проекта. */
  endpoint: () => ipcRenderer.invoke("engenio:endpoint"),
  platform: process.platform,

  /** Выбрать файл. Диалог рисует ОС; окно получает только выбранный путь. */
  pickFile: () => ipcRenderer.invoke("engenio:pick-file") as Promise<string | null>,

  /**
   * Открыть другой проект. Каталог выбирает человек в диалоге ОС; окно пути не
   * называет и не получает — оболочка открывает выбранный проект в этом же окне.
   */
  openProject: (onOpening?: (name: string) => void) => opening("engenio:open-project", onOpening),

  /** Открыть архив .engenio: диалог ОС, распаковка, проект — в этом же окне. */
  openArchive: (onOpening?: (name: string) => void) => opening("engenio:open-archive", onOpening),

  /**
   * Проекты как вещи («Файл → Проекты…»). Окно получает список с метками и
   * просит по метке: открыть, переименовать (название и папку), сделать новый
   * из этого. Пути оно не называет — оболочка берёт их из своего списка.
   */
  projects: {
    list: () => ipcRenderer.invoke("engenio:projects:list") as Promise<unknown[]>,
    thumb: (id: string) =>
      ipcRenderer.invoke("engenio:projects:thumb", id) as Promise<Uint8Array | null>,
    cache: (id: string) => ipcRenderer.invoke("engenio:projects:cache", id) as Promise<number>,
    clearCache: (id: string) =>
      ipcRenderer.invoke("engenio:projects:clear-cache", id) as Promise<{ ok: boolean; error: string }>,
    open: (id: string, onOpening?: (name: string) => void) =>
      opening("engenio:projects:open", onOpening, id),
    rename: (id: string, name: string, onOpening?: (name: string) => void) =>
      opening("engenio:projects:rename", onOpening, id, name),
    copy: (id: string, name: string, onOpening?: (name: string) => void) =>
      opening("engenio:projects:copy", onOpening, id, name),
  },

  /** Куда сохранить архив: диалог ОС; null — человек передумал. */
  chooseArchivePath: () => ipcRenderer.invoke("engenio:save-archive-path") as Promise<string | null>,

  /**
   * Размеры панелей между запусками. Только числа: оболочка сама решает, где
   * их хранить, и отбрасывает из присланного всё, кроме известных ключей.
   */
  layout: {
    load: () =>
      ipcRenderer.invoke("engenio:layout:load") as Promise<{ left?: number; right?: number; dock?: number }>,
    save: (data: { left?: number; right?: number; dock?: number }) =>
      ipcRenderer.send("engenio:layout:save", data),
  },

  agent,
});
