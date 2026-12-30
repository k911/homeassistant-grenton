# Home Assistant Grenton

<img src="custom_components/homeassistant_grenton/brand/icon.png" alt="Grenton integration icon" width="80" height="80">

[![GitHub release](https://img.shields.io/github/v/release/k911/homeassistant-grenton?style=for-the-badge)](https://github.com/k911/homeassistant-grenton/releases)

Control Grenton lights, switches, shutters and thermostats in Home Assistant. Import widgets from a Grenton Object Manager mobile interface and choose which supported TF-BUS, Z-Wave and One Wire devices to add from your CLUs.

![Home Assistant dashboard with Grenton lights, multisensor readings and a door contact](assets/dashboard.png)

## Requirements

- Home Assistant 2026.11.0 or newer.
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
3. If setup finds supported physical devices, choose which ones to add on **Select physical devices**.

Expand the Grenton entry under **Settings → Devices & services** to see two groups.

- **Widgets and virtual objects** contains the widgets imported from the mobile interface.
- **Physical devices** contains CLUs and the modules you select. Custom CLU variables appear on their controller's device page.

If you change widgets or their bindings in Object Manager, use **⋮ → Reconfigure** to reimport the mobile interface. Grenton retains existing entity options.

## Discover physical devices

From the Grenton integration page, choose **Discover and configure devices → Configure devices** to open the cached device list. Choose **Run device discovery** to refresh it. The checklist shows devices with at least one supported native entity, including those whose entities are all disabled.

**Remove deselected devices** is on by default. Saving removes every unchecked device shown in the list and its entities from Home Assistant, including devices that were already unchecked. Turn the option off before saving to keep unchecked devices disabled.

Grenton reads `CONFIG.JSON` and `OM.LUA` in the background when the integration starts and after a detected CLU restart. Physical discovery and RCLU share this inventory. Supported One Wire sensors declared only in the CLU project expose read-only attributes. Grenton keeps the saved selection for an unreachable CLU. When the interface catalog cannot be downloaded and no cached copy exists, setup shows a warning and continues with widgets and controllers.

Module names include the catalog model when available, as in `TF-BUS IO_MODULE_DIN_8 330010841`. A matched module exposes readable attributes as sensors and verified writable attributes as switches, numbers or selects. Optional attributes start disabled. For newer TF-BUS hardware revisions, discovery can use the newest matching descriptor for the same hardware type, firmware type and firmware API.

Grenton registers the MAC address each controller reports so Home Assistant can link it to a device with the same MAC address in another integration. Reconfigure an existing Grenton entry if its controller MAC address is missing.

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

## Catalog and firmware updates

Open **Grenton → Configure → Check for updates now** to compare the installed interface catalog with the latest release and check firmware for reachable supported CLUs and all TF-BUS modules they report. The summary lists newer versions and identifies unverified devices with their last known firmware when available.

Grenton downloads the interface catalog on first use and caches it locally. The **Grenton interfaces** entity checks for catalog releases daily. Install a newer catalog from **Settings → Updates**. Home Assistant reloads the integration to apply the new definitions.

Use **Grenton → Configure → Firmware checks** to set the schedule for CLU Z-Wave and Gate HTTP. Grenton checks the stable firmware catalog daily by default and refreshes the controller inventory on Sundays at 04:00 in Home Assistant's time zone. It also checks the installed version after a controller restart.

Firmware comparisons use the stable release for the matching hardware. Gate HTTP checks confirm the running version against the controller inventory. An installed beta newer than stable counts as up to date. Z-WAVE peripherals appear as unverified because the firmware catalog lacks the vendor and product identifiers needed to match them. Configured TF-BUS modules have their own firmware update entities. Install CLU and module firmware through Grenton Object Manager.

## Configure entities

Open **Settings → Devices & services → Grenton → Configure widgets → Configure entities**. Select a widget entity, optionally filtering by type.

- For sensors and numbers, choose a device class and unit. Number controls also offer a display mode. Generic sensors support custom units, including `%`.
- Value widgets can be sensors or binary sensors. Positive values mean off by default for binary sensors. **Invert state** reverses the mapping.
- On/off widgets can be switches or lights. Grenton uses the imported name and icon to infer the default. A saved choice takes precedence.
- Dimmer and scene editors let you change state sources and actions where supported.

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

**Periodically refresh schedule** is on by default and refreshes the schedule while the thermostat is on in Auto. Turn it off to read the schedule when opening configuration or saving. Home Assistant's time zone should match the CLU clock.

Add the **Target temperature** sensor to a history graph to compare the thermostat setpoint with the measured room temperature.

## Connection settings and CLU variables

Choose **Discover and configure devices → Configure CLU** and select a controller.

- **Connection and polling** changes its polling interval, which defaults to 60 seconds. Temperatures and Gate HTTP values use polling. Other supported values use realtime updates where possible. Shorter polling intervals increase network traffic.
- **Edit variables** changes the display name, type and read mode of a discovered variable. Booleans appear as switches. Other types appear as sensors. Enable new variables from Home Assistant's entity settings when you need them.

The integration reads variable declarations from each CLU's Object Manager project. Use **Run device discovery** after changing the project to refresh the list.

Leave **Initial subscription ID** at its default unless troubleshooting a subscription conflict. Each controller has its own polling and subscription settings.

Grenton stops requesting a value when all entities that use it are disabled. Reads that support an enabled entity or controller monitoring continue.

## Controller diagnostics and logs

Choose **Download diagnostics** from the Grenton config entry menu for a report
covering every CLU in that entry. Report-local labels such as **CLU 1** tie
each controller's firmware, uptime and restart history to its connection status,
subscriptions and TF-BUS inventory. The report uses cached observations and
marks stale or unavailable data. Use a controller's device menu to export it
individually, or a module's device menu for its matched interfaces and methods.
Grenton omits credentials, network addresses, project names and serial numbers.

Open a CLU's device page to inspect **Connection**, **Request timeouts**, **Uptime**, **Last restart**, and other supported diagnostics. A detected restart identifies an uptime reset; it does not identify the cause. Restart tracking establishes a new baseline whenever the integration reloads.

For troubleshooting, supported controllers provide these optional switches:

| Switch | Effect |
| --- | --- |
| **Debug mode** | Enables native DEBUG logging; turning it off disables native logging. |
| **Debug log capture** | Enables DEBUG logging and streams CLU output into Home Assistant's full logs. |

Only one Telnet client can listen to a CLU at a time. Close Object Manager's or the CLI's log listener before enabling **Debug log capture**. When an active stream disconnects, including during a CLU restart, capture shows **Reconnecting** and retries for up to 60 seconds. Turning capture off cancels retries and closes the stream. Use **Debug mode** to turn off native logging.

If you enabled **Debug mode** on its own, Home Assistant restores it after detecting a CLU restart. Capture and automatic recovery apply for the current integration session.

Home Assistant logs an uptime-based warning when it detects a restart. The **Last restart** sensor includes the detection time and observed uptime.

## RCLU (experimental)

For CLU Z-Wave, open **Grenton → Configure → RCLU (experimental)** to select controllers, subscribe to physical object events, and expose Home Assistant states, attributes and scripts. Settings defined in YAML appear as read-only. Install the companion Lua library once on each controller. See the [RCLU setup guide](docs/rclu.md).

## Troubleshooting

- **Cannot connect:** check Object Manager's address, port and PIN, and connectivity from Home Assistant to the Grenton network.
- **Missing widget**. Check that the widget appears in the mobile interface, then run **Reconfigure**. A legacy `ROLLER_SHUTTER` widget has different support from `ROLLER_SHUTTER_V3`.
- **Missing physical module**. Run **Discover and configure devices → Run device discovery**. Check for an interface catalog update if a reachable module is absent from the list.
- **Old dialogs or missing settings after an update:** confirm the installed integration version, fully restart Home Assistant, then refresh the browser.
- **States update slowly:** inspect the CLU's Connection diagnostics and polling interval. Temperature and HTTP Gate values use polling. Repeated failed reads can make entities unavailable.
- **Settings fail to save:** complete the dialog and check **Settings → System → Logs**. Device writes are checked by reading back the result; a failed multi-setting save can leave partial changes, so reopen configuration to inspect current values.
- **Telnet capture fails or recovery times out:** close other log clients, then enable the capture switch again.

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
