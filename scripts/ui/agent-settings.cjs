/** Настройка запуска, настоящий MCP, восстановление терминала и смена проекта. */
const assert = require('node:assert/strict');
const { once } = require('node:events');
const { setTimeout: sleep } = require('node:timers/promises');

async function until(check, reason) {
  for (let i = 0; i < 120; i++) {
    if (await check()) return;
    await sleep(250);
  }
  assert.fail(reason);
}

module.exports = async function run({ win }) {
  const wc = win.webContents;
  const js = (code) => wc.executeJavaScript(code);
  const status = () => js('window.engenio?.agent.status()');
  const screenHas = (text) => js(`document.querySelector('.xterm-rows')?.innerText.includes(${JSON.stringify(text)})`);
  const click = (selector) => js(`document.querySelector(${JSON.stringify(selector)}).click()`);
  const fill = (selector, value) => js(`(() => {
    const el = document.querySelector(${JSON.stringify(selector)});
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value').set.call(el, ${JSON.stringify(value)});
    el.dispatchEvent(new Event(el.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }));
  })()`);
  const openSettings = async () => {
    await click('button[aria-label="Настройки агента"]');
    await until(() => js('document.querySelector(".agent-settings select:enabled") !== null'), 'настройки открылись');
  };
  const save = () => click('.agent-settings button[type="submit"]');
  const dialogClosed = () => js('document.querySelector(".agent-settings") === null');
  const launch = () => click('.agent-intro button.primary');

  await until(() => js('document.querySelector(".part .name") !== null'), 'детали проекта загрузились');
  assert.deepEqual(await status(), { running: false, kind: null });
  await openSettings();
  await fill('.agent-settings select:first-of-type', 'codex');
  await fill('.agent-settings label:nth-child(2) select', 'custom');
  await fill('.agent-settings input', 'http://localhost');
  await save();
  await until(() => js('document.querySelector(".agent-settings [role=alert]")?.textContent.includes("порт")'),
    'адрес без порта отклонён');
  await fill('.agent-settings input', 'http://127.0.0.1:1');
  await save();
  await until(dialogClosed, 'настройки сохранились');
  assert.deepEqual(await js('window.engenio.agent.settings()'), { kind: 'codex', proxy: 'http://127.0.0.1:1' });
  assert.match(await js('document.querySelector(".agent-intro button").textContent'), /Codex/);

  await launch();
  await until(() => screenHas('CODEX_MCP_OK'), 'Codex получил состояние окна и данные проекта по MCP');
  await js('window.engenio.agent.write("show\\n")');
  await until(() => js('document.body.textContent.includes("Показано через MCP Codex")'), 'показ через MCP дошёл до окна');

  // Новые настройки применяются к следующему CLI, текущий переживает reload.
  await openSettings();
  await fill('.agent-settings select:first-of-type', 'claude');
  await fill('.agent-settings label:nth-child(2) select', 'direct');
  await save();
  await until(dialogClosed, 'настройки второго запуска сохранились');
  const loaded = once(wc, 'did-finish-load', { signal: AbortSignal.timeout(15000) });
  wc.reload();
  await loaded;
  await until(() => screenHas('CODEX_MCP_OK'), 'терминал Codex восстановился с прежним выводом');
  assert.deepEqual(await status(), { running: true, kind: 'codex' });
  await js('window.engenio.agent.write("after-reload\\n")');
  await until(() => screenHas('эхо: after-reload'), 'прежний Codex принимает ввод');

  const before = wc.getURL();
  void js(`(async () => {
    const current = (await window.engenio.projects.list()).find((entry) => entry.current);
    await window.engenio.projects.copy(current.id, 'Второй агент');
  })()`).catch(() => undefined);
  await until(() => wc.getURL() !== before, 'окно переключилось на другой проект');
  await until(async () => (await status())?.running === false, 'старый Codex остановился');
  await until(() => js('document.querySelector(".agent-intro button")?.textContent.includes("Claude Code")'),
    'сохранился следующий агент по умолчанию');
  assert.deepEqual(await js('window.engenio.agent.settings()'), { kind: 'claude', proxy: '' });
  await launch();
  await until(() => screenHas('поддельный claude'), 'Claude Code запустился после Codex');
  console.log('ОК: настройки агента, MCP Codex, перезагрузка окна и смена проекта.');
};
