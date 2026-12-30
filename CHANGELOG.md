# Release notes

## 0.6.0

Requires Home Assistant **2026.11.0 or newer**. Restart Home Assistant and refresh your browser after updating.

### RCLU (experimental)

- Set up RCLU for CLU Z-Wave under **Grenton → Configure → RCLU (experimental)**. See the listener ports, search for devices to subscribe to their events, preview exposed entity values, and choose which scripts controllers may run. Edit YAML-managed settings under `grenton.rclu` in `configuration.yaml`.
- Allowed controllers can send device events, read exposed Home Assistant states and attributes, and run exposed scripts that can return a number or a boolean. The `HA_RCLU` device shows listener status and start and stop controls. Administrators can also use `grenton.rclu_listener`.
- Grenton reports the **HAIntegrationLib** version and installation status on each controller. It syncs event subscriptions at listener startup and after controller restarts. Install the companion Lua library by following the [RCLU setup guide](docs/rclu.md).

### Physical device discovery

- Open **Configure devices** to use the cached device list, or choose **Run device discovery** to refresh it. Grenton builds the inventory in the background at startup and after a detected CLU restart. Both device discovery and RCLU use this list, which includes supported One Wire sensors declared in the controller project.
- **Remove deselected devices** is now on by default. Saving removes unchecked devices shown in the list and their entities from Home Assistant, including devices that were already unchecked. Turn the option off before saving to keep those devices disabled.

### Diagnostics and Telnet logging

- Keep **Debug log capture** active across disconnects and CLU restarts: the switch remains on, reports `reconnecting`, and retries for up to 60 seconds while confirming native DEBUG before opening Telnet. Turning capture off cancels retries and closes the stream.
- Restore **Debug mode** after a detected CLU restart when it was enabled through Home Assistant during the current integration session.

[Full changelog](https://github.com/k911/homeassistant-grenton/compare/0.5.1...0.6.0)

## 0.5.1

Requires Home Assistant **2026.11.0 or newer**. Restart Home Assistant after updating.

### Thermostat history and temperature limits

- The climate **History graph** shows the scheduled setpoint in **Auto** for new readings. The setpoint remains read-only in Auto. Grenton uses positive CLU output to identify heating or cooling by direction and reports zero output as idle while the thermostat is on.
- Enable **Activity** for a state timeline or to track daily heating and cooling time with **History Stats**. The UI translates the labels, and automations use `off`, `idle`, `heating`, and `cooling`. Enable **Target temperature** to collect long-term setpoint statistics.
- Enable **Minimum temperature** and **Maximum temperature** on the thermostat device page to edit them under **Configuration**. Grenton checks the schedule and confirms changes from the CLU. A new maximum preserves the saved weekly setpoints. Use the widget editor to change both limits and the schedule together.
- The optional sensors and controls start disabled on first registration. Existing entities keep their IDs and enabled settings. Existing read-only limit sensors move to **Diagnostics**.

[Thermostat changes (#14)](https://github.com/k911/homeassistant-grenton/pull/14) · [Full changelog](https://github.com/k911/homeassistant-grenton/compare/0.5.0...0.5.1)

## 0.5.0

Requires Home Assistant **2026.11.0 or newer**. Restart Home Assistant and refresh the browser after updating.

### Physical device discovery

- Discover supported TF-BUS and Z-WAVE modules directly from their CLU. Select modules during setup or open **Discover and configure devices → Run devices discovery** on an existing entry. Rediscovery uses the saved CLU connection and can remove deselected modules when you choose that option.
- Grenton groups imported widgets under **Widgets and virtual objects** and CLUs and selected modules under **Physical devices**. Use **Configure widgets → Configure entities** for widget settings and **Discover and configure devices → Configure CLU** for polling and custom variables.
- Custom CLU variables appear on their controller's device page. Grenton preserves existing entity settings and starts newly discovered variables disabled. It registers controller MAC addresses to support matching devices across integrations.

### Catalog and firmware updates

- **Grenton → Configure → Check for updates now** checks the interface catalog, firmware for reachable CLU Z-Wave and Gate HTTP controllers, and every TF-BUS module they report. The summary shows available updates and lists unverified devices with their last known firmware when available.
- Install interface catalog updates from **Settings → Updates**. Configured TF-BUS modules have firmware update entities. Install CLU and module firmware through Grenton Object Manager.

### Diagnostics and entity changes

- **Download diagnostics** on the Grenton entry exports one JSON report with firmware, uptime and restart evidence, connection and subscription health, and TF-BUS inventory. The export works from cached data when controllers are offline and omits credentials and device identifiers. [#9](https://github.com/k911/homeassistant-grenton/issues/9)
- Disabling entities or devices removes their unused sources from polling and subscriptions. Grenton keeps reads that enabled entities or controller monitoring still need.
- `THERMOSTAT_V2` exposes a **Target temperature** sensor for history and statistics. Voltage sensors suggest two decimal places. Grenton uses Home Assistant's current `DeviceInfo` attribute API.

### CLI

- Install the `grenton` command with `python -m pip install ./cli` from the repository root. The CLI requires Python 3.12 or newer.
- Discover connected devices, related objects, CLU attributes and scripts, variables and virtual objects. The discovery commands can use a cached or local interface catalog to include attributes and methods. Pass `--update-catalog` to refresh the cache. [CLI guide](cli/README.md)

[Full changelog](https://github.com/k911/homeassistant-grenton/compare/0.4.0...0.5.0)

## 0.4.0

Requires Home Assistant **2026.11.0+**. Install Grenton from the Marketplace.
For an existing installation, use **Settings → Updates** and restart Home Assistant.

### Firmware and diagnostics

- Home Assistant shows when a newer compatible stable firmware is available for a CLU Z-Wave. Checks run daily by default, with a weekly inventory refresh and a delayed recheck after a CLU restart. Change the schedule under **Grenton → Configure → Firmware checks**. Install firmware in Grenton Object Manager. [#10](https://github.com/k911/homeassistant-grenton/issues/10)
- A CLU that stops responding now raises a warning in Home Assistant Repairs. The warning clears when communication resumes.
- Restart diagnostics use Home Assistant logs and optional Telnet forwarding. Automatic downloads of `debug.bin` were removed.
- The example CLI compares CLU and supported TF-bus firmware versions with Grenton's stable catalog. If a Gate HTTP refresh times out, it can read the existing inventory and report that its freshness is unconfirmed.

### Configuration and device fixes

- Set the CLU Z-Wave subscription renewal interval under CLU settings. The default is **45 seconds** and the maximum is **60 seconds**.
- Turn off **Periodically refresh schedule** for a thermostat to read its schedule when you open the editor. The CLU continues to run its saved schedule.
- Paste a Mobile Interface PIN from Object Manager with spaces. Setup strips the spaces automatically.
- Thermostat cooling requires explicit control-direction bindings. Selecting Heat no longer writes to an inferred attribute.
- Object Manager imports validate entity mappings before saving. Oversized reads and subscriptions are skipped without blocking other values, and LED writes to the same target run in sequence.

[Full changelog](https://github.com/k911/homeassistant-grenton/compare/0.3.0...0.4.0)

## 0.3.0

Requires Home Assistant **2026.11.0+**. Restart Home Assistant and refresh the
browser after updating.

- Configure roller shutter V3 travel times, reverse position, motor startup
  compensation and optional slat control from one settings dialog.
- Calibrate opening/closing and slat times with a stable timer, separate measured
  and editable results, optional preservation of total times, and slat-angle
  testing. Cancelling a measurement leaves the module's movement running.
- Add native CLU status/log-level diagnostics, uptime-based restart detection,
  opt-in diagnostic file capture and Telnet log forwarding.
- Add standalone CLI commands for diagnostics, firmware inventory, native logs,
  attribute/variable inspection and bounded file downloads.
- Update Home Assistant APIs for device metadata, entity renaming and thermostat
  temperature readings; fix Polish/English shutter menu titles and labels.
- Bound interface downloads and JSON decompression, suppress PIN-bearing HTTP
  exception tracebacks, and save CLI encryption keys atomically with owner-only
  permissions.
- Simplify the README and move protocol details and automation examples into the
  [device and protocol reference](docs/reference.md).

Shutter timing settings are written to the CLU. Slat movement time is shared by
both directions; compensating the opposite direction is optional and starts off.

## 0.2.0

Requires Home Assistant **2026.9.4+**.

- Add `THERMOSTAT_V2` climate entities with heating, optional cooling, and
  manual/schedule mode independent of control direction.
- Manage weekly schedules with day sections, 15-minute periods, 0.5°C targets,
  a schedule sensor and configurable automatic synchronization.
- Fix schedule decoding, preserve unchanged encoded values and verify schedule
  writes through readback.
- Add minimum/maximum temperature sensors and configurable thermostat limits.
- Configure polling intervals and initial subscription IDs per CLU. Move
  variable management into CLU configuration and support per-variable read modes.
- Reduce realtime traffic by polling temperatures and diagnostic values with
  `fetchValues`, and reading large attributes with isolated `OBJECT:get(index)`
  requests.
- Refactor subscriptions, shared report listeners, renewal timing and shutdown
  cleanup based on Object Manager traffic analysis.
- Improve availability handling and timeout logs with CLU, subscription and
  target-key context.
- Improve dimmer actions, ON/OFF light detection by name/icon, entity filtering,
  translations and sensor units without a device class.
- Simplify Grenton source/action attributes, expand device documentation and
  add regression coverage.

Thanks to [@sszczep](https://github.com/sszczep) for creating the original integration.

[Full changelog](https://github.com/k911/homeassistant-grenton/compare/0.1.5...0.2.0)
