/**
 * Навык Engenio приходит к встроенному агенту плагином — в любом проекте. Без
 * плагина агент не запускается: без правил он работал бы хуже, и незаметно.
 */
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";

import { describe, expect, it } from "vitest";

import { agentArgs, pluginDir, pluginSkills } from "../plugin";

describe("навык Engenio у встроенного агента", () => {
  it("плагин из репозитория — с манифестом и навыком engenio", () => {
    expect(fs.existsSync(path.join(pluginDir, ".claude-plugin", "plugin.json"))).toBe(true);
    const manifest = JSON.parse(fs.readFileSync(path.join(pluginDir, ".claude-plugin", "plugin.json"), "utf8"));
    expect(manifest.name).toBe("engenio");
    expect(pluginSkills()).toContain("engenio");
    // Сессии в самом репозитории видят ТОТ ЖЕ навык — ссылкой, а не копией.
    const inRepo = path.join(pluginDir, "..", ".claude", "skills", "engenio");
    expect(fs.realpathSync(inRepo)).toBe(fs.realpathSync(path.join(pluginDir, "skills", "engenio")));
  });

  it("агент запускается с MCP и с плагином", () => {
    const launch = agentArgs("/run/engenio/mcp.json");
    expect(launch).toEqual({ ok: true, args: ["--mcp-config", "/run/engenio/mcp.json", "--plugin-dir", pluginDir] });
  });

  it("плагина нет — отказ, а не агент без правил", () => {
    const empty = fs.mkdtempSync(path.join(os.tmpdir(), "engenio-plugin-"));
    const launch = agentArgs("/x.json", empty);
    expect(launch.ok).toBe(false);
    expect(launch.ok ? "" : launch.error).toContain("навыком Engenio");
  });
});
