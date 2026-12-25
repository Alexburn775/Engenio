# Всё, что проверяется перед коммитом, — одной командой: `make check`.
#
# CI нет: его роль играет этот файл.
# Окно проверяется сценариями в живом Electron — им нужен дисплей, и в `check`
# они не входят; `make ui` гоняет их отдельно.

PY      := .venv/bin/python
SCRATCH := $(or $(TMPDIR),/tmp)/engenio-make

.PHONY: check test-py test-ui build budget fem ui audit install mcp

check: test-py test-ui budget fem

test-py:
	cd py && ../$(PY) -m pytest tests -q -p no:warnings

test-ui:
	npm test

build:
	npm run build

budget:
	$(PY) scripts/budget.py

fem:
	cd py && ../$(PY) -m engenio.cli fem-verify 3000

# Сценарии окна. `live` правит файлы проекта — поэтому идёт на копии. Проект
# называется явно: без него окно открыло бы запомненный — тот, над которым
# человек сейчас работает, — и проверка зависела бы от его дел.
ui: build
	mkdir -p $(SCRATCH)
	ENGENIO_SCENARIO=scripts/ui/security.cjs npm start -- examples/latch
	ENGENIO_SCENARIO=scripts/ui/snapshot.cjs ENGENIO_OUT=$(SCRATCH)/snapshot.png npm start -- examples/latch
	ENGENIO_SCENARIO=scripts/ui/explode.cjs ENGENIO_OUT=$(SCRATCH)/explode.png npm start -- examples/latch
	ENGENIO_SCENARIO=scripts/ui/resize.cjs ENGENIO_OUT=$(SCRATCH)/resize.png npm start -- examples/latch
	ENGENIO_SCENARIO=scripts/ui/camera.cjs ENGENIO_OUT=$(SCRATCH)/camera.png npm start -- examples/latch
	ENGENIO_SCENARIO=scripts/ui/switch.cjs npm start -- examples/latch
	rm -rf $(SCRATCH)/import && $(PY) -m engenio.cli init $(SCRATCH)/import
	ENGENIO_SCENARIO=scripts/ui/import.cjs ENGENIO_OUT=$(SCRATCH)/import.png npm start -- $(SCRATCH)/import
	rm -rf $(SCRATCH)/latch-joint && cp -r examples/latch $(SCRATCH)/latch-joint && rm -rf $(SCRATCH)/latch-joint/.engenio
	printf 'joints:\n  крышка: {kind: prismatic, axis: "+Z", range: [0, 15]}\n' >> $(SCRATCH)/latch-joint/assembly.yaml
	ENGENIO_SCENARIO=scripts/ui/joints.cjs ENGENIO_OUT=$(SCRATCH)/joints.png ENGENIO_JOINT=крышка ENGENIO_JOINT_U=12 npm start -- $(SCRATCH)/latch-joint
	rm -rf $(SCRATCH)/latch-versions && cp -r examples/latch $(SCRATCH)/latch-versions && rm -rf $(SCRATCH)/latch-versions/.engenio $(SCRATCH)/latch-versions/snapshots
	$(PY) -m engenio.cli snapshot $(SCRATCH)/latch-versions v1 >/dev/null
	$(PY) -m engenio.cli set $(SCRATCH)/latch-versions CASE_H 24 >/dev/null
	$(PY) -m engenio.cli snapshot $(SCRATCH)/latch-versions v2 >/dev/null
	ENGENIO_SCENARIO=scripts/ui/versions.cjs ENGENIO_OUT=$(SCRATCH)/versions.png npm start -- $(SCRATCH)/latch-versions
	rm -rf $(SCRATCH)/latch-show && cp -r examples/latch $(SCRATCH)/latch-show && rm -rf $(SCRATCH)/latch-show/.engenio
	ENGENIO_SCENARIO=scripts/ui/show.cjs ENGENIO_OUT=$(SCRATCH)/show.png npm start -- $(SCRATCH)/latch-show
	rm -rf $(SCRATCH)/claude-config
	XDG_CONFIG_HOME=$(SCRATCH)/claude-window-config CLAUDE_CONFIG_DIR=$(SCRATCH)/claude-config \
		ENGENIO_CLAUDE=$(CURDIR)/scripts/ui/fake-claude.sh ENGENIO_SCENARIO=scripts/ui/crash.cjs npm start -- examples/latch
	agent_test=$$(mktemp -d "$(SCRATCH)/agent.XXXXXX") && \
		cp -r examples/latch "$$agent_test/latch" && rm -rf "$$agent_test/latch/.engenio" && \
		XDG_CONFIG_HOME="$$agent_test/config" ENGENIO_CODEX="$(CURDIR)/scripts/ui/fake-codex" \
		ENGENIO_CLAUDE="$(CURDIR)/scripts/ui/fake-claude.sh" ENGENIO_SCENARIO=scripts/ui/agent-settings.cjs \
		npm start -- "$$agent_test/latch"
	rm -rf $(SCRATCH)/latch-death && cp -r examples/latch $(SCRATCH)/latch-death && rm -rf $(SCRATCH)/latch-death/.engenio
	ENGENIO_SCENARIO=scripts/ui/server_death.cjs npm start -- $(SCRATCH)/latch-death
	rm -rf $(SCRATCH)/projects && mkdir -p $(SCRATCH)/projects/engenio/untitled
	cp -r examples/latch $(SCRATCH)/projects/engenio/untitled/коробка && rm -rf $(SCRATCH)/projects/engenio/untitled/коробка/.engenio
	$(PY) -m engenio.cli init --name "Второй" $(SCRATCH)/projects/engenio/untitled/второй >/dev/null
	XDG_DATA_HOME=$(SCRATCH)/projects ENGENIO_SCENARIO=scripts/ui/projects.cjs ENGENIO_OUT=$(SCRATCH)/projects.png npm start -- $(SCRATCH)/projects/engenio/untitled/коробка
	rm -rf $(SCRATCH)/latch-live && cp -r examples/latch $(SCRATCH)/latch-live
	rm -rf $(SCRATCH)/latch-live/.engenio
	ENGENIO_SCENARIO=scripts/ui/live.cjs ENGENIO_OUT=$(SCRATCH)/live npm start -- $(SCRATCH)/latch-live
	rm -rf $(SCRATCH)/arm-sim && cp -r examples/arm $(SCRATCH)/arm-sim && rm -rf $(SCRATCH)/arm-sim/.engenio
	ENGENIO_SCENARIO=scripts/ui/sim.cjs ENGENIO_OUT=$(SCRATCH)/sim.png npm start -- $(SCRATCH)/arm-sim
	rm -rf $(SCRATCH)/arm-launch && cp -r examples/arm $(SCRATCH)/arm-launch && rm -rf $(SCRATCH)/arm-launch/.engenio
	ENGENIO_SCENARIO=scripts/ui/sim_launch.cjs ENGENIO_OUT=$(SCRATCH)/launch.png npm start -- $(SCRATCH)/arm-launch

# Сети может не быть: код 2 — «отчёт неполон», и это не «чисто».
audit:
	$(PY) scripts/audit.py

# `.mcp.json` в корне — чтобы `claude`, запущенный в репозитории, видел
# инструменты Engenio. Путь к интерпретатору у каждого свой, поэтому файл не
# хранится в git, а пишется здесь.
mcp:
	$(PY) -c 'import json, os, sys; root = os.getcwd(); json.dump({"mcpServers": {"engenio": {"command": os.path.join(root, ".venv/bin/python"), "args": ["-m", "engenio.cli", "mcp", "--stdio"], "env": {"PYTHONPATH": os.path.join(root, "py")}}}}, open(".mcp.json", "w"), indent=2); print("→ .mcp.json")'

# Команда `engenio` на PATH — для dmenu, меню и терминала. Ссылка, а не копия:
# лаунчер находит репозиторий по своему настоящему пути.
BIN := $(HOME)/.local/bin

install: build
	mkdir -p $(BIN)
	ln -sfn $(CURDIR)/scripts/engenio $(BIN)/engenio
	@echo "engenio → $(BIN)/engenio"
