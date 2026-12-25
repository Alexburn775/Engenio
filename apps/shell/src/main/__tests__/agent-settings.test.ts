import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { loadAgentSettings, proxyEnvironment, saveAgentSettings } from "../agent-settings";

let config: string;
beforeEach(() => { config = fs.mkdtempSync(path.join(os.tmpdir(), "engenio-settings-")); });
afterEach(() => fs.rmSync(config, { recursive: true, force: true }));

describe("настройки агента", () => {
  it("запоминает выбранный агент и адрес с портом, включая стандартный порт", () => {
    const env = { XDG_CONFIG_HOME: config };
    expect(loadAgentSettings(env)).toEqual({ kind: "claude", proxy: null });
    const settings = { kind: "codex", proxy: "https://[::1]:443" };
    expect(saveAgentSettings({ ...settings, proxy: " https://[::1]:443/ " }, env))
      .toEqual({ ok: true, settings });
    expect(loadAgentSettings(env)).toEqual(settings);
    expect(fs.statSync(path.join(config, "engenio", "agent.json")).mode & 0o777).toBe(0o600);
  });

  it("отклоняет неизвестный CLI, прокси с учётными данными и URL без порта", () => {
    const env = { XDG_CONFIG_HOME: config };
    for (const data of [
      { kind: "/bin/sh", proxy: null },
      { kind: "codex", proxy: "http://user:password@127.0.0.1:10808" },
      { kind: "codex", proxy: "http://localhost" },
      { kind: "codex", proxy: "http://[::1]:99999" },
      { kind: "codex", proxy: "http://localhost:0" },
      { kind: "codex", proxy: "http://localhost:10808/path" },
    ]) {
      expect(saveAgentSettings(data, env).ok).toBe(false);
    }
    expect(fs.readdirSync(config)).toEqual([]);
  });
});

describe("окружение прокси", () => {
  const parent = {
    HTTPS_PROXY: "http://system:3128", http_proxy: "http://system:3128",
    ALL_PROXY: "socks5://system:1080", all_proxy: "socks5://system:1080",
    NO_PROXY: "intranet.example,localhost", no_proxy: "build.example",
  };

  it("без настройки сохраняет окружение и исключает петлю", () => {
    expect(proxyEnvironment(null, {})).toEqual({
      NO_PROXY: "127.0.0.1,localhost,::1", no_proxy: "127.0.0.1,localhost,::1",
    });
    expect(proxyEnvironment(null, parent)).toEqual({
      ...parent, NO_PROXY: "intranet.example,localhost,build.example,127.0.0.1,::1",
      no_proxy: "intranet.example,localhost,build.example,127.0.0.1,::1",
    });
  });

  it("учитывает явный ENGENIO_PROXY и выбор пользователя", () => {
    const env = { ...parent, ENGENIO_PROXY: " http://env:10808 " };
    expect(proxyEnvironment(null, env).https_proxy).toBe("http://env:10808");
    const custom = proxyEnvironment("http://custom:8080", env);
    expect(custom).toMatchObject({
      ENGENIO_PROXY: "http://custom:8080", HTTPS_PROXY: "http://custom:8080",
      HTTP_PROXY: "http://custom:8080", http_proxy: "http://custom:8080",
      https_proxy: "http://custom:8080",
    });
    expect(custom.ALL_PROXY).toBeUndefined();
    expect(custom.all_proxy).toBeUndefined();
    const direct = proxyEnvironment("", env);
    expect(direct.HTTPS_PROXY).toBeUndefined();
    expect(direct.http_proxy).toBeUndefined();
    expect(proxyEnvironment(null, { ...env, ENGENIO_PROXY: "" })).toEqual(direct);
  });
});
