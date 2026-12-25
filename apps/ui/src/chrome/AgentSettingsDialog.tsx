import { X } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";

import type { AgentKind, AgentSettings } from "../../../shell/src/main/agent-settings";
import { useUi } from "../store/ui";
import { AGENT_LABELS, agentBridge } from "../transport/agent";

type ProxyMode = "environment" | "direct" | "custom";

export function AgentSettingsDialog({ onClose }: { onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [kind, setKind] = useState<AgentKind>("claude");
  const [mode, setMode] = useState<ProxyMode>("environment");
  const [proxy, setProxy] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState("");

  useEffect(() => {
    const el = dialog.current;
    el?.showModal();
    let active = true;
    const agent = agentBridge();
    void agent?.settings().then((settings) => {
      if (!active) return;
      setKind(settings.kind);
      setMode(settings.proxy === null ? "environment" : settings.proxy === "" ? "direct" : "custom");
      setProxy(settings.proxy ?? "");
      useUi.getState().setDefaultAgent(settings.kind);
      setLoaded(true);
    }).catch(() => {
      if (active) setProblem("Не удалось прочитать настройки агента.");
    });
    return () => {
      active = false;
      el?.close();
    };
  }, []);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const agent = agentBridge();
    if (!agent || !loaded || saving) return;
    if (mode === "custom" && !proxy.trim()) {
      setProblem("Введите адрес прокси с портом.");
      return;
    }
    const settings: AgentSettings = { kind, proxy: mode === "custom" ? proxy : mode === "direct" ? "" : null };
    setSaving(true);
    setProblem("");
    try {
      const result = await agent.saveSettings(settings);
      if (result.ok) {
        useUi.getState().setDefaultAgent(result.settings.kind);
        onClose();
      } else {
        setProblem(result.error);
      }
    } catch {
      setProblem("Не удалось сохранить настройки агента.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <dialog
      ref={dialog}
      className="modal agent-settings"
      aria-labelledby="agent-settings-title"
      onKeyDown={(event) => event.stopPropagation()}
      onCancel={(event) => { event.preventDefault(); if (!saving) onClose(); }}
    >
      <div className="modal-head">
        <h3 id="agent-settings-title">Настройки агента</h3>
        <button className="icon-button small" aria-label="Закрыть" disabled={saving} onClick={onClose}>
          <X size={15} />
        </button>
      </div>
      <form onSubmit={(event) => void save(event)}>
        <label>
          Агент по умолчанию
          <select value={kind} disabled={!loaded || saving} onChange={(event) => setKind(event.target.value as AgentKind)}>
            <option value="claude">{AGENT_LABELS.claude}</option>
            <option value="codex">{AGENT_LABELS.codex}</option>
          </select>
        </label>
        <label>
          Подключение
          <select value={mode} disabled={!loaded || saving} onChange={(event) => setMode(event.target.value as ProxyMode)}>
            <option value="environment">Из окружения</option>
            <option value="direct">Напрямую</option>
            <option value="custom">Через указанный прокси</option>
          </select>
        </label>
        {mode === "custom" && (
          <label>
            Адрес прокси с портом
            <input
              type="text" value={proxy} onChange={(event) => setProxy(event.target.value)}
              placeholder="http://127.0.0.1:10808" spellCheck={false} disabled={saving}
            />
          </label>
        )}
        <div className="sub">Настройки применятся при следующем запуске агента.</div>
        {problem && <div className="alert" role="alert">{problem}</div>}
        <div className="agent-settings-actions">
          <button type="submit" className="primary" disabled={!loaded || saving}>Сохранить</button>
        </div>
      </form>
    </dialog>
  );
}
