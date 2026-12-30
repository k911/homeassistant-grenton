# RCLU setup guide (experimental)

Start with an existing Grenton entry in Home Assistant (HA). Configure the listener in HA, then install the library once on each CLU that needs access. After that, you can change the exposed values, actions and event subscriptions in HA.

The startup script worked on a Z-Wave CLU running 5.17.06. If you use a GATE HTTP, check the [gateway limitation](#http-gateway-limitation) before you start.

**Home Assistant listens on the configured LAN address.** By default HA opens TCP 2001 and the UDP service port of each selected CLU, normally 1234. Limit access to the selected controllers on your trusted LAN. Keep these ports closed to the internet. If you ran the standalone probe, [remove it first](#migration-from-earlier-setups).

## Configure Home Assistant

### Set up CLU Z-Wave in the UI

Open **Settings → Devices & services → Grenton → Configure → RCLU (experimental)** on an entry with a Z-Wave controller. You can complete setup without editing YAML.

1. In **Listener and controllers**, select the controllers that may access HA. Enter HA's LAN IPv4 address, enable RCLU and save. **Listener ports** shows the read-only port settings. HA uses TCP 2001 and each allowed controller's UDP service port unless you override them in YAML. Adding a controller initially leaves its event handlers alone.
2. [Install the library](#install-the-library-on-each-clu) in Object Manager. Check the version on the controller's device page. **HA_RCLU** shows the listener status and controls.
3. In **Exposed entities**, select **Add entity** and search for an HA entity. **Main state** is selected by default. Choose any additional readable attributes. Review the values and give each its own Lua alias. For example, expose `light.desk` as `desk` and its brightness as `desk_brightness`. Read them with `HA.Get("desk")` and `HA.Get("desk_brightness")`. A preview of `nil` means the CLU cannot currently read the value. For a climate entity you can deselect the text state and expose the numeric temperature instead.
4. In **Exposed scripts**, select **Add script** and choose an HA script. Give it an alias and optionally select or enter up to eight argument names in call order. Leave the response key empty to queue the script. See [optional script results](#optional-script-results) for requests that need a reply.
5. In **Event subscriptions**, choose a controller if you have more than one. Select **Add devices** to search and filter the inventory by device group. Use **One Wire** for sensors, **One Wire Hub** for hubs, and **LED** for either RGBW module variant and its channels. Use **Configure events** on each device to choose events and optional attributes. Select **Save subscriptions** to send the changes. Check for `confirmed` in **Listener status**.

To change an existing exposure, select **Edit** beside its alias. To stop exposing it, select **Remove** and choose **Continue** to confirm. Every controller allowed on the listener shares the exposed values and scripts.

Value and script changes apply immediately. Event edits resynchronize the affected controller when the listener is running. Enabling or disabling RCLU, changing controller access or changing the LAN address reloads the Grenton entry. **Start listener automatically** applies at the next startup or reload.

Grenton builds a device inventory in the background when the integration starts and after a detected CLU restart. Physical discovery and RCLU share it. Run **Discover and configure devices → Run device discovery** after changing a project if its controller stays online.

For One Wire sensors declared only in the controller project, RCLU offers the events and attributes shared by the supported One Wire catalog profiles.

To clear a device's UI subscriptions, uncheck it in **Add devices**, apply the selection, and select **Save subscriptions**. You can also remove individual events from the list. Removing the last managed subscription sends an empty list to clear forwarding. Wait for confirmation before revoking controller access.

### Combine YAML with the UI

**🔒 YAML** marks read-only settings. YAML owns each explicitly supplied listener setting, controller grant, alias and object/event pair. You can add other aliases or events in the UI. For example, if YAML subscribes to `OnClick`, you can add `OnHold` on the same input without changing `OnClick`. An explicit `null` or `[]` locks the entire event policy for that controller. To manage its events entirely in the UI, remove the controller from YAML and grant access in the UI. If this leaves no YAML controllers, also remove `enabled: true` from YAML and enable the listener in the UI.

Home Assistant stores UI settings separately. When YAML takes over a setting, the integration discards the conflicting saved UI value on load. Removing the YAML entry later will not restore the old grant. Check the effective settings after restarting HA.

### YAML setup

**Use your own CLU names in both YAML and Lua.** `CLU_Z_WAVE_1` and `CLU_Z_WAVE_2` are examples. Use the exact names from your Grenton entry. HA looks up each controller's address and service port when it loads the entry.

Start with one CLU and one read-only alias. Merge this example into `configuration.yaml`. Replace `192.0.2.35` with HA's LAN address, `CLU_Z_WAVE_1` with your controller name and `switch.salon_socket` with a switch in HA.

```yaml
grenton:
  rclu:
    enabled: true
    listen_ip: "192.0.2.35"
    subscriptions:
      CLU_Z_WAVE_1: null
    exposed_entities:
      salon: switch.salon_socket
```

The `null` entry leaves the CLU's event handlers alone. To give another CLU access, add its name under `subscriptions` at the same indentation. Names must be unique and belong to the same Grenton entry. **Every listed controller can read all exposed values and call all configured actions.**

Check the configuration and restart HA after each YAML change. RCLU is disabled by default. Once enabled, the listener starts automatically unless you set `auto_start: false` under `rclu`. Set `enabled: false` to disable RCLU.

The YAML-only settings `tcp_port` and `udp_port` change the local HA bindings only. Setting `udp_port` overrides all controller service ports with one local port. Custom ports require matching forwarding because the Lua peer takes only an address.

## HA_RCLU device

Open **Settings → Devices & services → Grenton → HA_RCLU**. If you set `auto_start: false`, press **Start listener**. Check that **Listener status** shows `listening` and the expected address and ports.

- **Listener** is on when HA owns the listening sockets. It can be on with zero connected CLUs.
- **Start listener** and **Stop listener** require an administrator. The admin action `grenton.rclu_listener` also supports `start`, `stop`, `clear_logs` and `log_status`. An optional `duration_minutes: 10` limits a manual start to ten minutes.
- **Listener status** shows `listening`, `stopped` or `error`. Its attributes include the bound ports, connected TCP peers, counts and recent activity.

A manual stop lasts until you start the listener or HA reloads the entry with automatic startup enabled.

## Install the library on each CLU

### Create HAIntegrationLib

In Object Manager, select the CLU and create a script named `HAIntegrationLib`. Add these parameters **in the script's parameter list**, in this order.

| Parameter | Type | Value to pass |
| --- | --- | --- |
| `address` | String | HA's IPv4 address from `listen_ip`, for example `"192.0.2.35"`. Omit the port. |
| `diagnostics` | Boolean | Use `false` for normal operation. Use `true` to log short receipts and save startup errors in `HAIntegrationLibError`. |

Paste the contents of [HAIntegrationLib.lua](HAIntegrationLib.lua) into the script body. Object Manager generates the function wrapper from the parameter list. Declaring variables in the calling script alone leaves the library without parameters.

The library creates a global Lua table named `HA`. Reserve that name for the library. Call its functions with a dot, for example `HA.Get("salon")` or `HA.Action("echo", 42)`.

### Run the library at startup

Use one of these options on the same CLU.

- **Existing startup script.** If the CLU's `OnInit` event already runs a script, append the lines below to that script. Keep the existing startup logic and event binding.
- **New startup script.** Create a separate script with no parameters, for example `CLUInitScript`. Paste the lines below into it. Select the CLU's `OnInit` event and add an action that runs this script.

Replace `CLU_Z_WAVE_1` with the name of the CLU running the script. Copy the IPv4 address from `listen_ip` and keep the quotes.

```lua
local address = "192.0.2.35"
local diagnostics = false
CLU_Z_WAVE_1->HAIntegrationLib(address, diagnostics)
```

Call the library once per boot. Keep manual tests and actions out of startup. Verify the project and publish it when you can restart the CLU. Repeat on each selected CLU using its own name and the same HA address.

To see receipts in HA logs, set `diagnostics` to `true` and enable **Debug log capture** on that CLU.

## Check each physical CLU

Open the physical CLU under **Settings → Devices & services → Grenton**. With RCLU enabled, each CLU in that entry has two diagnostics, even if you left it out of `subscriptions`. HA reads `HAIntegrationLibVersion` once for both sensors at startup and on the slow polling schedule (every 60 seconds by default). Polling continues while the listener is stopped.

| RCLU library version | RCLU library installed | What to check |
| --- | --- | --- |
| `0.1.0` | On | The helpers initialized. Run a [manual read](#reading-states-and-attributes) to test the connection. |
| `not_initialized` | Off | The variable is nil. Check that the library exists on this CLU and that its startup script ran. |
| Unknown | Unknown | The variable contains an unexpected value. Check the library source. |
| Unavailable | Unavailable | Check the CLU connection and the time of the last successful poll. |

**Installed** checks whether the running library reported a version. A saved script that never ran looks the same as a missing script. If you upgraded, your existing version sensor keeps its entity ID, which may still contain `ha_rclu`.

If the CLU prints `RCLU invalid address`, check that `address` is a String in Object Manager and contains four decimal octets without leading zeros. The generated `USER.LUA` should contain `function HAIntegrationLib(address,diagnostics)`. An empty parameter list discards both arguments, even when the startup call passes them correctly. Correct the parameters and publish again.

### HTTP gateway limitation

On a GATE HTTP running 1.4.2-2346, the gateway rejected static peer creation from the project's `OnInit` script. The gateway runs that script on event 1. Its system initializer uses event 0. Both the startup call and a later manual call failed with `Static object creation allowed during init only`. Adding the gateway under `subscriptions` grants access but cannot create that peer.

With `diagnostics = true`, the supplied library saves a short error in `HAIntegrationLibError` on failure. Read it from a manual script with `print(tostring(HAIntegrationLibError))`. The value `static peer requires init` means the gateway rejected peer creation at the time of the call. Check the version separately to confirm success.

## Registering events from HA

HA registers events only after the CLU reports version `0.1.0`. Use **Event subscriptions** in the UI or define the events under `grenton.rclu.subscriptions` in YAML and restart HA. Use physical object IDs from your project and event and attribute names from the installed Grenton interface catalog.

This example subscribes to a button click and a blind stopping on the first CLU. The second CLU keeps its existing callbacks. Omit the second entry if you have one CLU.

```yaml
subscriptions:
  CLU_Z_WAVE_1:
    - object: DIN1234
      event: OnClick
      attributes: [Value, HoldDelay]
    - object: Blind
      event: OnStop
      attributes: [Position]
  CLU_Z_WAVE_2: null
```

HA checks the library version on the CLU before registering events. It uses the shared device inventory to look up event and attribute indexes. Unknown objects, ambiguous entries and unreadable fields block the update for that CLU. Omit `attributes` to send just the event. Use up to eight short field names and values per message.

HA stages the full set before switching callbacks. A TCP reconnect triggers a fresh check. HA also checks every 30 seconds after confirmation to detect a CLU reboot. The listener activity shows the result. Events before registration are lost. Stopping HA leaves the CLU callbacks installed until the next successful update or CLU restart.

| YAML entry under `subscriptions` | RCLU access | What HA does on the controller |
| --- | --- | --- |
| A nonempty list of events | Enabled | Installs the listed callbacks and any UI additions |
| `CLU_Z_WAVE_1: []` | Enabled | Clears managed forwarding |
| `CLU_Z_WAVE_1: null` | Enabled | Leaves current callbacks alone |
| Name omitted | Controlled by UI, disabled by default | Follows the UI selections if configured |

To retire a controller, clear its list first and wait for confirmation before removing the name. Disable RCLU if it was the last controller. If you need a local boot default while HA starts, call `HA.RegisterEvent("DIN1234", "OnClick", 6, "Value", 0)` after the library initializes. The event slot and attribute index in this example are specific to this DIN type. HA replaces boot defaults on the first successful sync.

HA accepts well-formed events from listed CLUs, including locally registered callbacks. Listen for `grenton_rclu_event` in Developer Tools. Filter automations by `clu`, `object` and `event` since two CLUs can use the same object name. The event also includes an `attributes` mapping.

## Reading states and attributes

Create a manual script on each CLU and run the example below. Compare the printed value with the switch state in HA. Under **HA_RCLU → Listener status**, look for the correct controller name and `:get` in recent activity.

```lua
local isOn, reason = HA.Get("salon")
if isOn == nil then
    print(reason)
else
    print(tostring(isOn))
end
```

HA returns booleans for on and off, and numbers for numeric values. Check explicitly for `nil` so both false and zero remain valid. Missing, unknown and unavailable entities, absent attributes and unsupported values such as text and lists return `nil`. An unlisted alias returns `nil` and increments the rejection counter.

To read a specific attribute, give it a separate alias under `grenton.rclu.exposed_entities`. In this example, `HA.Get("desk")` reads the light's state and `HA.Get("desk_brightness")` reads its brightness.

```yaml
exposed_entities:
  salon: switch.salon_socket
  outside:
    entity_id: sensor.outside_temperature
  desk: light.desk
  desk_brightness:
    entity_id: light.desk
    attribute: brightness
```

A plain entity ID, a mapping with only `entity_id`, or a blank `attribute:` exposes the main state. Each alias can contain up to 32 ASCII letters, digits or underscores and must start with a letter or underscore. Exposing a value grants read access only.

## Toggle a fixed switch

Merge the following into the existing configuration. If HA includes `scripts.yaml`, put the `rclu_salon_toggle` entry there. Change the target to your switch.

```yaml
grenton:
  rclu:
    actions:
      salon_toggle:
        script: script.rclu_salon_toggle
script:
  rclu_salon_toggle:
    alias: RCLU salon toggle
    mode: single
    sequence:
      - action: switch.toggle
        target:
          entity_id: switch.salon_socket
```

Call `HA.Action("salon_toggle")` once from a manual script. Each run requests one toggle. A true reply means HA queued the script. Check the switch state in HA before trying again, especially after a timeout.

## Optional script results

For a read-only echo test, merge the following under your existing keys. If you use `script: !include scripts.yaml`, put only the `rclu_echo` entry in that file.

```yaml
grenton:
  rclu:
    # Keep the controller names and other settings above.
    actions:
      echo:
        script: script.rclu_echo
        arguments: [sample]
        response_key: result
script:
  rclu_echo:
    alias: RCLU echo
    sequence:
      - variables:
          reply:
            result: "{{ sample | int }}"
      - stop: Return test value
        response_variable: reply
```

`HA.Action("echo", 42)` should return 42. A script with `response_key` must expose the matching named HA action and return a boolean or number under that key within 200 ms. Use short scripts. Without `response_key`, true means HA queued the request. Validate argument values inside the HA script and keep its targets fixed. A timeout leaves the outcome unknown. Avoid retrying a toggle.

## Verify the setup

1. On **HA_RCLU**, check that **Listener status** shows `listening` and the configured ports.
2. On each selected CLU, check that **RCLU library installed** is on and **RCLU library version** reads `0.1.0`. Run the [manual read](#reading-states-and-attributes) and compare the result with HA.
3. If you subscribed to `OnClick`, wait for the CLU's subscriptions to show `confirmed` in **Listener status** activity. In **Developer Tools → Events**, listen for `grenton_rclu_event`. Tap the physical button mapped to the configured input (`DIN1234` in the example) once. Check for one `OnClick` event with the expected CLU, object and attributes. Any existing button action should still run once.
4. If you configured the [echo script](#optional-script-results), check that `HA.Action("echo", 42)` returns `42`.

### Optional restart checks

- At the next planned CLU restart, check that its TCP connection returns. If you configured events, wait for subscription confirmation. If you enabled **Debug log capture**, check that logging resumes. With multiple CLUs, check that the others stay connected.
- At the next HA restart, expect `listening` with the default `auto_start: true`. With `auto_start: false`, expect `stopped` until you press **Start listener**.
- To test a listener outage, choose a time when all connected CLUs can tolerate an interruption. Stop the listener and try a manual read. Expect a timeout. Start the listener and repeat the read without restarting the CLU.

## Migration from earlier setups

If your library used a numeric address, replace its body, change the `address` parameter to String and update the startup call. Update all callers to use `HA.Get`, `HA.Action` and `HA.RegisterEvent` in the same project upload. The experimental version still reads `0.1.0`, so verify the update with a manual `HA.Get` call.

If you ran the standalone probe, stop it before enabling RCLU. Remove its `grenton_rclu_probe:` configuration and sensor platform. Retire the probe dashboard and remove the old probe calls from startup.

Remove `clu_ips` and replace each IP key under `subscriptions` with its imported controller name. For a controller that only needs reads and actions, use `null`. An empty list `[]` asks HA to clear the managed callbacks on that CLU.

If you used the earlier domain groups, replace them with a flat alias map before restarting HA. For example, move `salon` out of the `switch` group and set its value to `switch.salon_socket`. Replace each entry in an old `attributes` list with its own alias and singular `attribute`.

Check the configuration, restart HA and [verify the setup](#verify-the-setup).
