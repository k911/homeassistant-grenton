# Home Assistant Grenton

<img src="custom_components/homeassistant_grenton/brand/icon.png" alt="Grenton integration icon" width="80" height="80">

[![GitHub release](https://img.shields.io/github/v/release/k911/homeassistant-grenton?style=for-the-badge)](https://github.com/k911/homeassistant-grenton/releases)

Control Grenton lights, switches, shutters, thermostats and other devices in Home Assistant. Import a mobile interface from Grenton Object Manager, then customize entities through the integration's configuration dialogs. The interface supplies device bindings; Home Assistant communicates with the CLUs for control and state updates.

![Grenton Integration](assets/dashboard.png)

## Requirements

- **Home Assistant 2026.11.0 or newer**. Tested with **2026.11.1**.
- A Grenton mobile interface available in Object Manager, its PIN, and network access from Home Assistant to Object Manager and the CLUs.

## Installation

### Home Assistant Marketplace

1. Go to **Settings → Marketplace** and search for **Grenton**.
2. If the repository is missing, choose **Add from link** and enter `https://github.com/k911/homeassistant-grenton`. Connect GitHub if prompted. If the Marketplace asks for a type, choose **Integration**.
3. Open **Grenton**, install it, and restart Home Assistant when prompted.

[![Open Grenton in the Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=k911&repository=homeassistant-grenton&category=integration)

Grenton forks share the `grenton` integration domain. When switching forks, keep only one Grenton repository in the Marketplace and retain your existing entry under **Settings → Devices & services**.

### Manual installation

1. Download and extract the [latest release](https://github.com/k911/homeassistant-grenton/releases).
2. Copy the contents of `custom_components/homeassistant_grenton/` into `/config/custom_components/grenton/`.
3. Restart Home Assistant.

After an update, restart Home Assistant and refresh the browser to load the updated configuration controls.

## Setup

1. If setup did not open after installation, go to **Settings → Devices & services → Add integration** and search for **Grenton**.
2. Enter the Object Manager IP address, port (default **9998**), and mobile-interface PIN.
3. Confirm the import. Supported widgets and CLU controllers appear as Home Assistant devices.

If you add devices or change bindings in Object Manager later, open the Grenton integration's **⋮ → Reconfigure** menu to import the interface again. Existing entity options are retained.

## Supported widgets

| Grenton widget | Home Assistant entity |
| --- | --- |
| `VALUE_V2` | Sensor or binary sensor |
| `VALUE_DOUBLE` | Two independently configurable sensors or binary sensors |
| `ON_OFF`, `ON_OFF_DOUBLE` | Switches or on/off lights |
| `DIMMER_V2` | Dimmable light |
| `LED` | Light, with brightness and color where supplied |
| `CONTACT_SENSOR`, `CONTACT_SENSOR_DOUBLE` | One or two binary sensors |
| `SLIDER` | Number control |
| `THERMOSTAT_V2` | Thermostat with optional cooling and weekly schedules |
| `MULTISENSOR` | Multiple sensors |
| `ROLLER_SHUTTER_V3` | Shutter/blind cover with optional slat control and calibration |
| `ROLLER_SHUTTER` | Legacy state sensor and action button |
| `CAMERA` | Camera |
| `SCENE` | Configurable action button |

Supported CLUs also expose controller status and diagnostic entities, including uptime, connection status, firmware version and cloud settings. Available diagnostics depend on the controller model.

### Firmware checks

Open **Grenton → Configure → Check for updates now** to check the interface catalog and compare firmware for reachable CLUs and all TF-BUS modules they report. The results list available updates and show how many devices could be checked. If a newer interface catalog is available, the results link to **Settings → Updates**.

For CLU Z-Wave and Gate HTTP, open **Grenton → Configure → Firmware checks** to choose how often to check Grenton's stable catalog and when to check the local controller inventory. The defaults are a daily catalog check and an inventory check on Sunday at 04:00 in Home Assistant's time zone. The integration checks the installed version again after a controller restart.

Home Assistant compares the installed firmware with the latest stable version for the controller's hardware, including when the public catalog omits the installed build. It compares major, minor, patch, and build numbers in that order. When the installed build is ahead of stable, such as a newer beta, the entity shows both versions and reports no update available. Install updates in Object Manager.

Gate HTTP checks compare the saved inventory with the running firmware version reported by the controller.

Configured TF-BUS modules have their own firmware update entities. Home Assistant compares the module version from its parent CLU's inventory with Grenton's catalog for the matching hardware and refreshes it with the controller inventory. Install module updates in Grenton Object Manager.

## Configure entities

Open **Settings → Devices & services → Grenton → Configure widgets → Configure entities**. Select a widget entity, optionally filtering by type.

- **Sensors and numbers:** choose a device class, unit and, for numbers, display mode. Choose **None** for no device class or unit; custom units and `%` are also available.
- **Value widgets:** choose Sensor or Binary sensor. For binary sensors, positive values mean off by default; **Invert state** reverses the mapping. Missing values remain unknown.
- **On/off controls:** choose Switch or Light. Imported light names/icons are detected automatically; a saved choice takes precedence.
- **Dimmers and scenes:** configure the state source or action when the imported bindings need adjustment.
- **Thermostats and shutters:** use the controls described below.

Changing an entity between domains, such as Switch and Light, changes its entity ID. Update affected dashboards and automations. Devices can be renamed through Home Assistant's device settings; custom names survive reloads and interface imports.

### Shutters and blinds

Select a `ROLLER_SHUTTER_V3` entity, then choose **Shutter settings** or **Opening and closing time calibration**.

Settings include opening/closing travel times, motor startup compensation, reverse position and optional slat control. Enabling slat control reveals its movement-time field. Disabling it saves the slat time as **0 ms**. Home Assistant displays 0% as closed and 100% as open.

To calibrate travel times:

1. Choose opening or closing, review that direction's movement time, and configure slat support if needed.
2. Make sure the shutter is fully at the opposite end. The positioning button moves it in the appropriate direction; wait for the module to finish before continuing.
3. Start measurement. Without slats, finish when the shutter reaches the end. With slats, mark both stages: opening measures slat rotation first, then travel; closing measures travel first, then slat rotation.
4. Review and save the result. The summary preserves the exact measured times and shows the currently configured times. Editable suggestions round up to 100 ms.

**Keep total time unchanged** links travel and slat adjustments. The slat time is shared by both directions; an additional checkbox, off by default, adjusts the opposite travel time to preserve that direction's total runtime. After a slat calibration, test angles from **0° (open)** to **90° (closed)** and adjust the timings if necessary.

**Finishing measurement or cancelling the wizard does not stop the motor's calibration movement.** The module completes that movement independently. A result can be saved while calibration finishes; slat testing waits until it is complete.

### Thermostats

`THERMOSTAT_V2` supports **Heat**, optional **Cool**, **Auto** (weekly schedule), and **Off**. The schedule runs on the CLU and continues while Home Assistant is offline. Choose Heat or Cool to edit the manual target; Auto follows the saved schedule.

Select the thermostat under **Configure entities** to enable cooling, change control direction, edit temperature limits or edit its weekly schedule. Changing direction in Auto preserves schedule mode.

The schedule editor groups days with the same settings. Each day starts at midnight; further periods use 15-minute boundaries and temperatures in 0.5°C increments. Saving replaces the complete week. The **Schedule** sensor on the thermostat's device page shows the current scheduled target and next change.

**Automatically sync schedule** is enabled by default and refreshes the schedule while the thermostat is on in Auto. Turn it off to read schedules only when opening configuration or saving. Home Assistant's time zone should match the CLU clock.

### Grenton device groups

Expand the Grenton entry under **Settings → Devices & services** to see two groups.
**Widgets and virtual objects** contains imported widgets.
**Physical devices** contains the controllers and the TF-BUS and Z-WAVE modules
you select during setup. Custom CLU variables appear on their controller's device
page. Module names include the catalog model when matched,
for example `TF-BUS IO_MODULE_DIN_8 330010841`.
Setup and reconfiguration register the MAC address reported by each controller.
Home Assistant can use it to identify linked devices across integrations that
register the same MAC address. Reconfigure an existing Grenton entry to load a
missing controller MAC address.

### Discover and manage physical devices

Open **Discover and configure devices** and choose **Run devices discovery**.
The checklist shows modules with at least one supported native entity, including
modules whose entities are all disabled. It preselects the enabled modules
already configured. Check the modules you want Home Assistant to use and save.
Uncheck a module to disable it. Turn on **Remove deselected devices** before
saving to remove unchecked modules and their entities from Home Assistant.
Discovery reads the CLU's `CONFIG.JSON` inventory and `OM.LUA` object bindings
using the existing connection. It needs no Object Manager PIN. If a CLU is
unreachable, its saved selection is retained.
For a TF-BUS module whose hardware revision is newer than the catalog lists,
discovery uses the latest catalog revision for the same hardware type, firmware
type, and firmware API.

A matched module exposes readable attributes as sensors and verified writable
attributes as switches, numbers, or selects. Optional attributes start
disabled and can be enabled in the entity settings. **Download diagnostics** on
the module's device page includes the matched native definitions and methods.

Home Assistant downloads the interface catalog on first use and keeps it in its
local configuration storage. The **Grenton interfaces** update entity checks
for new versions daily. Installing one reloads the integration to apply the new
definitions. If the catalog is unavailable and there is no cached copy, setup
shows a warning and can continue with widgets and controllers.

### Connection settings and CLU variables

Under **Discover and configure devices → Configure CLU**, select a controller:

- **Connection and polling:** set its polling interval (default **60 seconds**). Temperature readings use polling; other entities use realtime updates where the controller supports them. HTTP Gate uses polling. Shorter intervals increase network traffic.
- **Edit variables** lets you configure the display name, type, and read mode of a discovered variable. Boolean variables appear as switches and other types appear as sensors. New discoveries start disabled. Enable a variable in Home Assistant's entity settings when you need it.

The integration reads variable declarations from each CLU's Object Manager project. Use **Run devices discovery** after changing the project to refresh the list.

Leave **Initial subscription ID** at its default unless troubleshooting a subscription conflict. Each controller has its own polling and subscription settings.

### Controller diagnostics and logs

Choose **Download diagnostics** from the Grenton config entry menu for a report
covering every CLU in that entry. Report-local labels such as **CLU 1** tie
each controller's firmware, last observed uptime, restart evidence, connection
health, subscription freshness, and TF-BUS inventory together. The report uses
cached observations and marks stale or unavailable data. For a single
controller, use its device menu. Grenton's diagnostic data omits network
addresses, project names, and device serial numbers.

Open a CLU's device page to inspect **Connection**, **Request timeouts**, **Uptime**, **Last restart**, and other supported diagnostics. A detected restart identifies an uptime reset; it does not identify the cause. Restart tracking establishes a new baseline whenever the integration reloads.

For troubleshooting, supported controllers provide these optional switches:

| Switch | Effect |
| --- | --- |
| **Debug mode** | Enables native DEBUG logging; turning it off disables native logging. |
| **Debug log capture** | Enables DEBUG logging and streams CLU output into Home Assistant's full logs. |

Only one Telnet client can listen to a CLU at a time. Close Object Manager's or the CLI's log listener before enabling **Debug log capture**. Capture starts off after every Home Assistant restart or integration reload. Turning it off closes the stream but leaves native DEBUG enabled; turn off **Debug mode** separately when finished.

Home Assistant logs an uptime-based warning when it detects a restart. The **Last restart** sensor includes the detection time and observed uptime.

## Troubleshooting

- **Cannot connect:** check Object Manager's address, port and PIN, and connectivity from Home Assistant to the Grenton network.
- **New device missing:** check that its widget is in the mobile interface, then run **Reconfigure**. A legacy `ROLLER_SHUTTER` widget has different support from `ROLLER_SHUTTER_V3`.
- **Old dialogs or missing settings after an update:** confirm the installed integration version, fully restart Home Assistant, then refresh the browser.
- **States update slowly:** inspect the CLU's Connection diagnostics and polling interval. Temperature and HTTP Gate values use polling. Repeated failed reads can make entities unavailable.
- **Settings fail to save:** complete the dialog and check **Settings → System → Logs**. Device writes are checked by reading back the result; a failed multi-setting save can leave partial changes, so reopen configuration to inspect current values.
- **Telnet capture fails:** close other log clients, then enable the capture switch again. Disconnected streams do not reconnect automatically.

## Security and privacy

Keep Object Manager and CLU services on a trusted local network; do not expose their management, Telnet or TFTP ports to the internet. Imported interfaces contain encryption keys, and diagnostic files or logs may contain installation details. Remove secrets before sharing captures or backups. See [security guidance and private vulnerability reporting](SECURITY.md).

## Advanced use and development

- [Device and protocol reference](docs/reference.md): detailed behavior, attribute bindings, schedule encoding and automation examples for `grenton.run_script`, `grenton.run_scene`, and `grenton.set_thermostat_schedule`.
- [CLI guide](cli/README.md) for installing `grenton`, running diagnostics, inspecting attributes and variables, and downloading files.
- [Contributing](CONTRIBUTING.md): development setup and test commands.
- [Release notes](CHANGELOG.md).

## Support and license

[Report an issue](https://github.com/k911/homeassistant-grenton/issues) or [ask a question](https://github.com/k911/homeassistant-grenton/discussions). Include the Home Assistant and integration versions, reproduction steps, and sanitized logs.

Licensed under [GPL-3.0](LICENSE). Thanks to [@sszczep](https://github.com/sszczep), author of the original integration, and the Home Assistant community.
