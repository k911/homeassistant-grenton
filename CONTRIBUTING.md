# Contributing to Home Assistant Grenton

## Set up a checkout

Fork the project on GitHub and replace `YOUR_GITHUB_USERNAME` with your username when cloning.

```bash
git clone https://github.com/YOUR_GITHUB_USERNAME/homeassistant-grenton.git
cd homeassistant-grenton
git switch -c feature/my-improvement
```

Use Python 3.14 for integration development and Node.js 22 for frontend tests. The test requirements pin Home Assistant to 2026.11.1. The separate CLI package supports Python 3.12 and newer.

```bash
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install -r tests/requirements.txt ./cli
```

## Run the checks

```bash
python -m pytest tests
python -m pytest cli/tests
node --test tests/*.test.mjs
mypy
ruff check custom_components/homeassistant_grenton cli
```

The integration suite runs against mocked CLUs. When changing native writes for shutter calibration or thermostat limits, also verify the behavior on supported hardware before release.

## Integration layout

- The package root contains Home Assistant entry points. `runtime.py` assembles a config entry, `entity_groups.py` routes entities to their subentries, and `entity_registry.py` reconciles saved settings and polling.
- `entities/` contains the Home Assistant implementations for widgets, CLUs, and physical modules.
- `discovery/` scans the configured CLUs. `firmware/` contains firmware checks, inventory, and scheduling. Both use the shared inventory model in `domain/`.
- `domain/api/` contains the wire protocol, UDP transport, and file parsers shared by the integration and CLI.
- `cli/` is an installable Python subproject. Protocol code lives in the Home Assistant integration. The checkout launcher imports that source directly, and the CLI build includes it in standalone distributions.

## Open a pull request

Keep the change focused and include the checks you ran, the hardware you tested if applicable, and a link to the related issue. Use a short commit subject such as `fix: handle an empty slider unit` or `docs: explain device discovery`.

Update the English and Polish translations when a change adds or renames entities, settings or controls. Keep the README focused on setup and everyday use. Put protocol details and automation examples in the [device and protocol reference](docs/reference.md).

## Report a problem

Include your Home Assistant and integration versions, steps to reproduce the problem, and what you expected to happen. Attach relevant screenshots, sanitized logs or a Grenton diagnostics export after reviewing them. [Issues](https://github.com/k911/homeassistant-grenton/issues) and [Discussions](https://github.com/k911/homeassistant-grenton/discussions) are available on GitHub. Report vulnerabilities through the private channels in the [security policy](SECURITY.md).

Contributions use the project's [GPL-3.0 license](LICENSE). Follow the [code of conduct](CODE_OF_CONDUCT.md) when contributing.
