# Engenio

[Русский](README.md) · **English**

**An AI-assisted engineering workspace for designing, analysing and preparing products for manufacture.**

Engenio combines parametric modelling, assemblies, measurements, engineering calculations and 3D-print preparation in a single application.

The engineer defines requirements, sets constraints and makes decisions. An AI agent helps build the model, evaluate the design and explore improvements. Model scripts, parameters and calculations remain available for independent review and editing.

> Engenio is under active development. Linux x86-64 is the primary platform. The interface and documentation are primarily in Russian.

## Capabilities

| Area | Available today |
| --- | --- |
| 3D modelling | Parametric Python parts, Boolean operations, chamfers, fillets, threads and text |
| Assemblies | Imported STEP component hierarchy, assembly sequence, joints, positioning and exploded views |
| Geometry inspection | Clearances, intersections, wall thickness, distances and angles |
| Engineering analysis | Beam, pin, screw-drive, bearing and stability calculations; finite element analysis |
| Mechanisms | Motion simulation, actuator loads, interference checks and MJCF/URDF export |
| Additive manufacturing | Printability analysis, orientation, STL/3MF export, slicer integration and G-code analysis |
| Project management | Traceable parameters, versions, geometry comparison and a decision journal |

## Workflow

1. **Define the task.** Describe the intended function, dimensions, loads, material and constraints.
2. **Design.** The agent creates editable part scripts and project parameters.
3. **Evaluate.** Inspect geometry, fits, assembly feasibility, strength and manufacturability as appropriate.
4. **Refine.** Measure the model in the workspace, adjust parameters and compare revisions.
5. **Prepare the result.** Export prepared parts for 3D printing and use the analysis results in further engineering work.

Engenio records whether a parameter is measured, assumed with a range, derived, taken from a standard or chosen. This helps identify critical inputs. Calculation results require engineering judgement based on the assumptions used.

## STEP and assembly inspection

Engenio reads solid STEP/STP files using OpenCASCADE and retains the original file. Assembly imports preserve the relative placement of components. The scene tree supports searching, hiding and zooming in on assembly nodes.

In the Models panel, open **Измерить грани STEP** (Measure STEP faces) for measurements on the original B-Rep geometry:

- overall dimensions, volume and surface area;
- radius and diameter of cylindrical surfaces;
- minimum distance between selected faces;
- angle between planes or cylinder axes;
- offset between parallel axes;
- clearance, contact and intersection volume for a selected pair of assembly components.

Analysis runs on demand and uses the original component positions before mesh repair or edits. Engenio's primary working model uses polygonal geometry. Full B-Rep editing and import of open surfaces are not yet supported.

Components of multi-solid STEP assemblies are excluded from printing by default. To export them for printing, enable printing in the relevant part scripts and set their individual bed positions.

## Installation

Requirements:

- Linux x86-64, Python 3.11 and Node.js 22.12+ with npm;
- a C++ compiler and `make` for the native terminal module;
- Claude Code or Codex on `PATH`, signed in, for agent-assisted workflows.

```sh
git clone https://github.com/Alexburn775/Engenio.git
cd Engenio
python3.11 -m venv .venv
.venv/bin/pip install --require-hashes -r py/requirements.lock
.venv/bin/pip install --no-deps -e py
scripts/bootstrap.sh
npm run build
make install
```

For STEP support, install the optional OpenCASCADE Python bindings:

```sh
.venv/bin/python -m pip install 'cadquery-ocp-novtk>=7.9'
```

Restart Engenio after installation. ElegooSlicer is optional for slicing from within the application.

See the [guide](docs/guide.en.md) for detailed instructions and troubleshooting.

## Getting started

```sh
engenio
engenio examples/arm
```

Open Agent Settings in the bottom panel, select Claude Code or Codex and start the agent. For example, give it this task:

> Design a wall-mounted holder for two 8 mm screwdrivers. Use PETG and print without supports. Propose a mounting method and check the wall thickness.

Engenio provides MCP tools, scene state and measurement results to the agent. Other compatible clients can connect using `engenio mcp --stdio`.

Terminal workflow:

```sh
engenio init ~/parts/holder
engenio build ~/parts/holder
engenio check ~/parts/holder
engenio export ~/parts/holder
```

Import a STEP file onto the working scene with `engenio import-bed examples/hello part.step`. Run `engenio --help` for the full operation list.

## Example projects

| Example | What it demonstrates |
| --- | --- |
| [latch](examples/latch) | Snap-fit enclosure, insertion force and assembly feasibility |
| [arm](examples/arm) | Two-link servo mechanism and motion simulation |
| [dispenser](examples/dispenser) | Dispenser assembly, analytical calculations and FEA |
| [gridfinity](examples/gridfinity) | Parametric storage system |
| [sculpt](examples/sculpt) | Field-based surface modelling |
| [spool](examples/spool) | Modelling repeated features |

## Architecture

- **Python** — Manifold geometry, optional OpenCASCADE for STEP, engineering calculations, simulation and project operations.
- **TypeScript, React, Three.js and Electron** — desktop interface and interactive 3D scene.
- **MCP** — connects AI agents to application tools.
- **Open project format** — Python scripts, YAML parameters and checks, and reviewable revision history.

Projects can be stored in regular directories, version control or `.engenio` archives. The engineering model remains accessible outside the application interface.

[Guide](docs/guide.en.md) · [Architecture](docs/architecture.md) · [Security](docs/security.md)

## Development direction

Engenio prioritises practical engineering capabilities while keeping the application manageable. Planned work includes:

- improving performance on large assemblies;
- recognising holes, mating surfaces and other features;
- expanding AI-assisted design analysis;
- preparing engineering drawings and bills of materials.

These items are on the development roadmap.

## Engenio team

- **[Alexburn775](https://github.com/Alexburn775)** — project owner, engineering vision and development.
- **Codex (OpenAI)** — AI collaborator on current development, implementation, code review and documentation.

## License

Engenio is distributed under the [MIT License](LICENSE). Original copyright notices and third-party component licences are retained. Run `make audit` or refer to the [documentation](docs/security.md) for dependency information.
