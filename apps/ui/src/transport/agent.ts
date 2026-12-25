import type { AgentKind } from "../../../shell/src/main/agent-settings";
import type { AgentBridge } from "../../../shell/src/preload/index";

export const AGENT_LABELS: Record<AgentKind, string> = { claude: "Claude Code", codex: "Codex" };

export function agentBridge(): AgentBridge | undefined {
  return (window as unknown as { engenio?: { agent?: AgentBridge } }).engenio?.agent;
}
