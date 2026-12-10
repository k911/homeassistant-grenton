# Grenton CLI Configuration Tool

A command-line tool for configuring and testing Grenton Object Manager connections.

## Installation

1. use venv

    ```bash
    export VENV_NAME="venv"
    python3 -m venv "$VENV_NAME"
    source "$VENV_NAME/bin/activate"
    ```

2. Install dependencies:

    ```bash
    brew install jpeg-turbo
    pip install -r requirements.txt
    ```

3. Make the script executable:

    ```bash
    chmod +x main.py
    ```

## Usage

### Basic usage (localhost)

    ```bash
    python3 main.py configure --pin 1234
    ```

### Connect to remote Object Manager

    ```bash
    python3 main.py configure --url http://192.168.1.100:9998 --pin 5678
    ```

### Using custom configuration path

    ```bash
    python3 main.py configure --pin 1234 --config /path/to/custom/config.yaml

    ```

### Update tracked objects from the interface

By default, `configure` leaves `grenton_tracked_objects` unchanged. To discover
all variables and attributes referenced anywhere in the fetched interface and
merge missing ones into the configuration, use:

```bash
python3 main.py configure --pin 1234 --update-tracked-objects
```

Existing group names and item customisations (for example `description` or
`sync`) are retained. Variables are matched by CLU name and variable name;
attributes are matched by object ID and index. Repeated references in the
interface are added only once, using the first referencing widget/component
label for a newly created group. Attribute indices are written as numbers. If
one label contains multiple attributes, their interface object-field names are
added as descriptions so the entries remain distinguishable.

### Set an attribute, call a method, or run a script

The `execute` command calls a method by default. Use `--call-type attribute` to
write an attribute through the CLU API, without sending a new Object Manager
configuration. For example, this sets thermostat attribute 10 (minimum
temperature) to 10°C when you choose to run it:

```bash
python3 main.py execute --clu CLU_Z_WAVE_1 --object THE6183 \
  --call-type attribute --action 10 --value 10
```

Use the CLU name from your saved configuration. Attribute 11 controls the maximum
temperature. The existing method syntax remains available:

```bash
python3 main.py execute --clu CLU_Z_WAVE_1 --object DOU0699 --action 2 --value 1
```

Use `--call-type script` to execute a script directly on the CLU. `--object`
specifies the script name, and `--action` is omitted. Arguments can be passed via
`--value` or omitted for a parameterless call:

```bash
python3 main.py execute --clu CLU_Z_WAVE_1 --object Evening --call-type script
python3 main.py execute --clu CLU_Z_WAVE_1 --object Evening --call-type script \
  --value '"room A", 42'
```

Values are passed as quoted strings for attributes and methods, or raw argument
expressions for scripts. Successful calls print the action (e.g. `set(...)`,
`execute(...)`, or `script(...)`); rejected calls and connection failures exit
with code 1.

### Stream CLU debug logs

Set the CLU's log level and follow its Telnet output until Ctrl+C:

```bash
python3 main.py debug-logs --clu CLU_Z_WAVE_1
python3 main.py debug-logs --clu CLU_Z_WAVE_1 --level INFO
```

`logs` is an alias for `debug-logs`. `--level` accepts `OFF`, `ERROR`, `WARNING`,
`INFO`, and `DEBUG` (case insensitive), mapped to values 0–4. The log-level
attribute is selected by controller type: 31 on CLU Z-Wave, 23 on GATE HTTP.
The default is `DEBUG`. The command selects the CLU by its name in the saved
configuration and writes its imported object ID's attribute through the encrypted
UDP API. Use `--config /path/to/config.yaml` for another configuration file.

Logs go directly to stdout, so they can be saved with shell redirection;
connection status and retry messages go to stderr:

```bash
python3 main.py debug-logs --clu CLU_Z_WAVE_1 > clu.log
```

The listener uses Telnet port 23 by default, negotiates options like Object
Manager, and sends CRLF keepalives every five seconds. `--port` selects another
existing Telnet port; it does not change the CLU's port configuration. Connection
attempts and initial negotiation have a five-second timeout each. A CLU supports
only one Telnet connection: stop logging in Object Manager before using this
command. If the initial session cannot be established, the command warns and
exits with code 1 rather than retrying indefinitely. Once a session has been
established, EOF or a connection failure triggers a retry after one second and
reapplies the selected level, including after a source
deployment resets the setting during `OnInit`. No Telnet username or password
exchange is used, matching the captured CLU behavior.

Ctrl+C closes both local UDP and Telnet connections. The selected CLU log level
remains set. To disable logging explicitly and exit without opening Telnet:

```bash
python3 main.py debug-logs --clu CLU_Z_WAVE_1 --level OFF
```

The global `--debug` option controls the CLI's own diagnostic messages on stderr;
`debug-logs --level` controls the CLU's verbosity. Custom Lua logging queues may
have their own destinations; this command streams the CLU's Telnet output.

### Read CLU diagnostics and installed firmware versions

Fetch a fresh diagnostic snapshot with CLU health, cloud connection, bus voltages,
device status, failure counters, and installed firmware:

```bash
python3 main.py diagnostics --clu CLU_Z_WAVE_1
python3 main.py diagnostics --clu CLU_Z_WAVE_1 --output json > diagnostics.json
```

Refresh and list the currently installed firmware versions for the CLU and its
TF-bus and Z-Wave devices:

```bash
python3 main.py firmware --clu CLU_Z_WAVE_1
python3 main.py firmware --clu CLU_Z_WAVE_1 --output json > firmware.json
```

The text output lists serial numbers, status, firmware versions, hardware type
and revision, firmware type and API version. Diagnostics also includes reported
voltages, failure counters and banned flags where available. A dash means the
export does not provide that field. Failure-counter time windows are unspecified;
the numbers do not by themselves identify recent failures. JSON output preserves
the full exported fields, including any additional metadata, and adds a
`firmware_check` object.

Both commands also fetch the small stable release index at
`https://objectmanager.grenton.com/firmware/v5/firmware.list`. They compare numeric
version/build components after matching **hwType, hwVer and fwType**, for the CLU
and each device with sufficient metadata. Results distinguish **up to date**,
**update available**, **newer than stable** (for example a beta), and **unknown**.
TF-bus devices often report only `major.minor.patch`, without a build. These
compare against the same three repository version components: a matching version
is shown as **version matches**, with **installed build not reported**, rather
than claiming an exact build match. Older/newer reported versions are still
identified. JSON results expose `comparison_scope` as `version` or
`version_and_build` when a comparison is possible.
The repository index is the source of available versions; this is not a
compatibility check for a complete CLU/module upgrade bundle. No firmware binary
is downloaded. An unreachable/blocked repository reports **unavailable** while
preserving the local diagnostics and a successful exit status. The index request
has a separate deadline of at most 10 seconds and a 64 KiB decoded size limit.
Use `--skip-firmware-check` for local inventory only. JSON preserves the native
export fields and includes refresh status when falling back to an existing file.

Both commands select the CLU by its name in the saved configuration. They accept
`--config /path/to/config.yaml`, `--output text|json` (also `--format`), and
`--timeout 10` for the management request deadline in seconds (maximum 300).
The diagnostics command requests `req_diagnostic_refresh`; the firmware command
requests `req_refresh_config`. Each then activates the transfer service with
`req_start_ftp` and downloads the appropriate JSON export over the captured
fixed-port TFTP protocol on UDP/69. TFTP preserves raw bytes and retries lost
blocks, with a 60-second transfer deadline and a 4 MiB size limit. Management
messages use the configured encrypted UDP connection, normally port 1234.

On Gate HTTP, a firmware refresh can time out even when the controller has a
readable `CONFIG.JSON`. The CLI reads that existing file, verifies its
controller serial, and reports **Inventory freshness unknown**. JSON includes
`inventory_refresh.status: unconfirmed`. A cached export is excluded from
stable catalog comparison. Gate HTTP reports the controller firmware itself.
Its bus arrays can be absent or empty, and the text output omits empty bus summaries.

These commands read installed versions and check available stable releases.
They fail with exit code 1 on CLU management request,
transfer or export-validation errors. All sockets close on completion, error or
cancellation.

### Discovery interface catalog

```bash
python3 main.py discover devices --all-objects --catalog
python3 main.py discover devices --all-objects --catalog /path/to/interfaces
python3 main.py discover devices --all-objects --catalog --update-catalog
```

Use `--catalog` to show interface details in `discover device`,
`discover devices`, `discover clu`, and `discover virtual-objects`.

- `--catalog` uses the cache under `~/.grenton/cache/device-interfaces/` and
  downloads the catalog when the cache is empty.
- `--catalog DIRECTORY` uses the specified XML directory.
- `--update-catalog` checks Grenton’s `device-interfaces.current` over HTTPS and
  downloads the named ZIP when its version is missing from the cache. Add
  `--catalog` to include interface details in the discovery output.

If an update fails, discovery warns and can still use a previously cached
catalog. With an explicit directory and `--update-catalog`, the CLI refreshes
the cache and uses the specified directory for the listing.

### Discover a physical device by object or serial

```bash
python3 main.py discover device --object DOU6424 --clu CLU_Z_WAVE_1
python3 main.py discover device --object DOU6424 --all-objects --output json
python3 main.py discover device --device 330010841 --all-objects --catalog /path/to/interfaces
```

Use `--object` with the generated object ID or exact project name, or use
`--device` with the module serial. The command reads the selected CLU's
existing `a:\CONFIG.JSON` for module information and `a:\OM.LUA` for object
information, up to 1 MB per file. A serial lookup reads just the inventory
unless `--all-objects` is set. Inventory status comes from the saved export.
An interface catalog adds the model and, for listed objects, attribute definitions and
methods with their parameters from the matching native interface.
`--all-objects` also lists the IDs, names, classes, and zero-based channels for
all objects declared on the same module. When a catalog is available, each
object under `objects` also has an `interface` field in JSON.

### Discover all modules on a CLU

```bash
python3 main.py discover devices --clu CLU_Z_WAVE_1 --all-objects
python3 main.py discover devices --clu CLU_Z_WAVE_1 --all-objects \
  --catalog /path/to/interfaces --output json
```

This reads the selected CLU's existing `CONFIG.JSON` once and lists its TF-BUS
and Z-WAVE modules. `--all-objects` also reads `OM.LUA` once for the entire CLU.
The interface catalog resolves the model and the listed objects' attributes and methods
from local XML files. JSON groups objects under their modules in `devices`.

### Discover CLU variables

```bash
python3 main.py discover variables --clu CLU_Z_WAVE_1
python3 main.py discover variables --clu CLU_Z_WAVE_1 --output json
```

The command downloads the selected CLU's `OM.LUA` once and lists the variable
names and types declared by Object Manager. It reads only declaration metadata,
so variables created dynamically by scripts and current variable values are
outside this listing.

### Discover native CLU attributes and project scripts

```bash
python3 main.py discover clu --clu CLU_Z_WAVE_1
python3 main.py discover clu --clu CLU_Z_WAVE_1 --catalog /path/to/interfaces --output json
```

The command reads the CLU's existing `CONFIG.JSON` once for its hardware and
firmware profile and reported MAC address. JSON exposes the address as `clu.mac`.
With `--catalog`, it lists native attribute indexes, types, units, and
read/write flags. If there is no unique XML match, it lists the built-in known
attributes. These are definitions from the interface, independent of the
current values.

It also reads `USER.LUA` once and lists the active Object Manager scripts with
their parameter names. The listing uses generated markers and excludes
commented-out scripts, bodies, and argument defaults. If the source read
fails, the attribute list is still returned with the script download error.

### Discover virtual objects

```bash
python3 main.py discover virtual-objects --clu CLU_Z_WAVE_1
python3 main.py discover virtual-objects --clu CLU_Z_WAVE_1 \
  --catalog /path/to/interfaces --output json
```

The command reads `OM.LUA` once and lists the deployed project’s named virtual
objects, including their IDs, project names, and native classes. When
`--catalog` resolves a catalog, it also reads `CONFIG.JSON` once to identify the
controller profile.
It uses the controller's advertised virtual-object versions to add interface
definitions with attributes and methods.

### Download files from a CLU

Download an existing file using its CLU path and an explicit local destination:

```bash
python3 main.py download --clu CLU_Z_WAVE_1 \
  --remote 'a:\CONFIG.JSON' --output clu-config.json --max-bytes 1000000
```

Quote remote paths so the shell preserves their backslashes. `--clu` selects a
controller from the saved configuration; `--config` selects a different config
file. The command activates transfers with encrypted `req_start_ftp`, then reads
the file over UDP/69. It preserves the received bytes without JSON parsing or
newline conversion, including empty files. It uses the CLU's observed `netascii`
transfer mode rather than assuming a general-purpose TFTP server.

Existing destination files are refused unless you add `--force`. The completed
download is saved atomically; failures and cancellation do not replace an old
file or publish a partial download. The output directory must already exist.
Status messages go to stderr.

`--timeout` sets the management request deadline (default 10 seconds). TFTP has
bounded per-block retries and a 60-second overall deadline. `--max-bytes` changes
the default 4 MiB download limit, for example `--max-bytes 8388608` for 8 MiB.

This command reads existing files without refreshing generated exports. Use
`diagnostics` or `firmware` to request fresh JSON data. A missing `debug.bin` or a
TFTP server error is reported as a failed download; an empty file that downloads
successfully remains a valid zero-byte result, not proof that no fault occurred.

The inspected CLU_ZWAVE_2 5.15.24/5.16.03 firmware contains native paths for
`a:\watchdog.log`, `a:\error_lua.txt` and `a:\log.txt`. These files are
conditional; a firmware reference does not guarantee they exist or that TFTP
can read them on a particular controller. The watchdog writer records the task
name before reset; Lua-error helpers append/read their separate error file.

If the controller has created these files, candidate reads are:

```bash
python3 main.py download --clu CLU_Z_WAVE_1 \
  --remote 'a:\watchdog.log' --output watchdog.log --max-bytes 1000000
python3 main.py download --clu CLU_Z_WAVE_1 \
  --remote 'a:\error_lua.txt' --output error_lua.txt --max-bytes 1000000
```

**`TFTP error 0: TFTP Server Failure` can mean the requested file does not
exist.** A live 5.15.24 check successfully read CONFIG.JSON but returned this
same error for nonexistent filenames. It is a generic server result, so the
CLI preserves its code/message and adds an explanation rather than classifying
every code-0 failure as File Not Found. If CONFIG.JSON works while a log path
fails, first check whether that conditional artifact has actually been created;
changing the timeout or switching transfer mode does not generate it.

The firmware's generated diagnostic-log export uses the literal **`m:debug.bin`**,
with a RAM-volume writer that formats text records. This differs from the
previous failed `a:\debug.bin` downloads and is not a proven automatic crash
dump. If that export is already known to exist, a candidate read is:

```bash
python3 main.py download --clu CLU_Z_WAVE_1 \
  --remote 'm:debug.bin' --output debug-export.bin --max-bytes 1000000
```

This command does not generate the export; its activation method and successful
TFTP retrieval remain unverified. Preserve the exact path and do not assume
`a:\debug.bin`, `m:debug.bin` and `m:\debug.bin` are aliases. Collect existing
files one at a time, using unique local names, before changing logging settings
or regenerating diagnostic exports. The explicit 1,000,000-byte cap above is a
client collection choice, not a firmware file-size limit.

### Watch attribute changes

Attributes are specified as `OBJECT.INDEX`:

```bash
python3 main.py watch-attribute --attribute DIN5696.0
```

Repeat `--attribute` to watch more than one attribute:

```bash
python3 main.py watch-attribute --clu CLU_Z_WAVE_1 \
  --attribute DIN5696.0 \
  --attribute DIN5697.1
```

CLU attributes use the same command. For example, watch **uptime (0)** and the
**internal log (1)** on your CLU Z-Wave:

```bash
python3 main.py watch-attribute --clu CLU_Z_WAVE_1 \
  --attribute CLU1.0 --attribute CLU1.1
```

`--clu` is the configured controller name; `CLU1` is its imported Lua object
ID. Use the actual object ID from your configuration, not the controller's
friendly name. The command prints the initial values, then changed values until
Ctrl+C; it does not write the attributes. `--output json` emits timestamped JSON
lines and preserves the complete log text, including embedded newlines:

```bash
python3 main.py watch-attribute --clu CLU_Z_WAVE_1 \
  --attribute CLU1.0 --attribute CLU1.1 --output json
```

The watcher uses realtime subscriptions. Uptime changes every second and can
cause the whole subscribed group, including the log, to be reported repeatedly.
For a single diagnostic sample use `fetch-values` below, or watch only the log
when continuous uptime updates are unnecessary. `--refresh-interval` controls
subscription renewal (default 45 seconds), not the CLU's change-report frequency.

Supported built-in diagnostic attribute indexes differ by controller type:

| Value | CLU Z-Wave | GATE HTTP |
| --- | ---: | ---: |
| Uptime | 0 | 0 |
| Internal log | 1 | Not exposed |
| State | 2 | Not exposed |
| Telnet log level | 31 | 23 |
| Reset reason | Not exposed | 26 |

State and reason values are returned as native numeric codes. On CLU Z-Wave,
state 0 means starting, 1 OK, 2 Telnet logging, 3 emergency, 4 critical error,
and 6 a nonresponding module. On GATE HTTP, reset reason 0 means power-on,
2 configuration reload, and 3 system exception; retain other raw values rather
than assuming they indicate a crash. A GATE reset reason describes that GATE,
not the separate CLU Z-Wave.

### Fetch selected values once

`fetch-values` reads attributes and variables through `SYSTEM:fetchValues` on
one control socket. It creates no realtime subscriptions and sends no writes.

```bash
python3 main.py fetch-values --clu CLU_Z_WAVE_1 \
  --attribute CLU1.0 --attribute THERMOSTAT1.14 --variable Counter
```

Read the supported native diagnostic values without opening subscriptions:

```bash
python3 main.py fetch-values --clu CLU_Z_WAVE_1 \
  --attribute CLU1.0 --attribute CLU1.1 \
  --attribute CLU1.2 --attribute CLU1.31 --output json

python3 main.py fetch-values --clu CLU_GATE_HTTP_1 \
  --attribute CLU521000922.0 --attribute CLU521000922.23 \
  --attribute CLU521000922.26 --output json
```

Repeat `--attribute OBJECT.INDEX` or `--variable NAME` as needed. For a safe
diagnostic capture, `--summary` prints only types and string lengths, and also
suppresses raw packet DEBUG logging even when `--debug` is enabled:

```bash
python3 main.py fetch-values --clu CLU_Z_WAVE_1 \
  --attribute THERMOSTAT1.9 --summary --format json
```

Use object IDs from your configuration. Output defaults to text; `--format json`
(`--output json` is an alias) produces a single result document. A real `nil`
is distinct from a failed read. Failed or incomplete reads exit with code 1;
an empty selection exits with code 2. The socket closes after the read, including
on failure or cancellation.

### Test subscription cleanup

```bash
python3 main.py test-client-destroy --clu CLU_Z_WAVE_1
```

Creates one temporary subscription to CLU uptime with its own ID and socket,
then sends `SYSTEM:clientDestroy(0,0,id)` on that socket. It observes reports
for 10 seconds before and after destruction, checks that the CLU still answers,
and closes the socket. No object values are changed. Output contains counts and
verification flags, without raw values. `--observe-seconds 5–15` changes each
observation window. Only `passed` exits with code 0; `failed` and `inconclusive`
exit with code 1. Acknowledgement alone does not establish successful cleanup.

### Test the shared report listener

```bash
python3 main.py test-subscriptions --clu CLU_Z_WAVE_1
```

Creates two small, temporary subscriptions to changing CLU counters. The test
checks ID routing through one listener, 10-second health pings, two 45-second
renewals, changing the initial ID, and explicit cleanup. It then keeps the
listener open for 10 seconds to verify that incoming reports actually stop.
The default run takes about two minutes and changes no object values. Output
contains counts and verification flags. `--duration 100` controls the first
observation window (100–300 seconds).

### Help:

```bash
python3 main.py --help
python3 main.py configure --help
```

## Configuration Storage

After a successful configuration, the tool automatically saves:

- Encryption details
- CLU objects (devices)
- Interface metadata

By default, configuration is stored in:

```
~/.grenton/config.yaml
```

The interface cache (JSON) is stored by default in:

```
~/.grenton/cache/interface.json
```

Both files contain encryption keys. Saves are atomic and use owner-only
permissions (`0600`), including when replacing an older file. Protect existing
copies and backups too; redact keys before sharing the cache or configuration.
See the [security guidance](../../SECURITY.md) for network and log handling.

You can specify a custom config path with the `--config` option. The parent directory will be created automatically if it doesn't exist. Inside `config.yaml` you can optionally set the cache path using either a top-level `cache_path: /path/to/interface.json` or a `cache:
 interface: /path/to/interface.json` mapping.

### Tracked objects (optional)

You can add extra variables/attributes to track even if they are not present in the interface cache. These will be merged with objects discovered from the cache. The mapping is per CLU name.

```yaml
grenton_tracked_objects:
  CLU_Z_WAVE_1:
    variables:
      "Garage door status":
        - name: GarageDoorStatusText
          description: Optional description
    attributes:
      "Front door power":
        - object: DOU0699
          index: 0
          description: Optional description
```

## Options

- `--url`: Grenton Object Manager URL (default: `http://localhost:9998`)
- `--pin`: Grenton Object Manager PIN (required)
- `--config`: Configuration file path (default: `~/.grenton/config.yaml`)
- `--update-tracked-objects`: Merge interface variables and attributes into tracked objects
- `--debug`: Enable debug logging output

## What it does

1. Connects to the Grenton Object Manager API
2. Fetches the mobile interface configuration
3. Parses the ZIP file and extracts interface data
4. **Saves configuration to `~/.grenton/config.yaml`**
5. Displays all configured CLUs with their details
6. Tests the connection to each CLU
7. Outputs connection status for each CLU

## Exit codes

- `0`: All CLUs connected successfully
- `1`: Connection or authentication error

## Tests

From this directory, run `python3 -m unittest test_config test_execute test_watch test_fetch_values test_client_destroy`.
The action tests mock the CLU connection and send no commands to live hardware.

## Watch implementation

Watch commands use the same `GrentonCluApi` as Home Assistant: one shared report
listener, unique IDs for groups of up to 30 keys, and one control-socket health
ping every 10 seconds. Groups renew every 45 seconds with fresh request IDs.
Report parsing is shared too,
including comma-containing and ambiguously quoted strings. Failed reads do not
overwrite the last displayed values. One-off state reads use `SYSTEM:fetchValues`
on the control socket, with individually marked large attributes using direct
`OBJECT:get(INDEX)` instead. These reads create no realtime subscriptions.
Keepalive and registration timers run independently; stopping a watch cancels
both tasks before closing its sockets.
