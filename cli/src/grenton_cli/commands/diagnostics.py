"""Display CLU diagnostic exports and installed device firmware inventory."""

import argparse
import asyncio
import json
import math

from grenton_cli._protocol.domain.api.clu_files import INVENTORY_REFRESH
from grenton_cli._protocol.domain.device_types import CLU_GATE_HTTP, clu_device_type
from grenton_cli.config import get_config_path
from grenton_cli.firmware_catalog import check_firmware
from grenton_cli.grenton_api import GrentonManager


def report_timeout(value: str) -> float:
    """Reject invalid/unbounded deadlines before opening sockets."""
    try:
        timeout = float(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("timeout must be a number in (0, 300]") from error
    if not math.isfinite(timeout) or not 0 < timeout <= 300:
        raise argparse.ArgumentTypeError("timeout must be between 0 (exclusive) and 300 seconds")
    return timeout


def format_report(report: dict, kind: str, output: str) -> str:
    """Keep the full JSON export or render a compact device table."""
    if output == "json":
        return json.dumps(report, indent=2, ensure_ascii=False)
    fields = [
        ("Serial", "sn"), ("Status", "status"), ("Firmware", "fwVer"),
        ("HW type", "hwType"), ("HW rev", "hwVer"),
        ("FW type", "fwType"), ("FW API", "fwApiVer"),
    ]
    if kind == "diagnostics":
        fields.extend([("Voltage", "voltage"), ("Fails", "fails"), ("Banned", "banned")])
        arrays = (("TF-bus", "tfbusDiagnostic"), ("Z-Wave", "zwaveDiagnostic"))
    else:
        arrays = (("TF-bus", "tfbusDevices"), ("Z-Wave", "zwaveDevices"))
    rows = [["CLU", *[str(report.get(key, "-")) for _, key in fields]]]
    gate_http = clu_device_type(str(report.get("sn", ""))) == CLU_GATE_HTTP
    arrays = [
        (bus, key) for bus, key in arrays
        if key in report and (not gate_http or report[key])
    ]
    for bus, key in arrays:
        rows.extend([bus, *[str(device.get(field, "-")) for _, field in fields]]
                    for device in report[key])
    headers = ["Bus", *[title for title, _ in fields]]
    widths = [max(len(row[i]) for row in [headers, *rows]) for i in range(len(headers))]
    lines = ["  ".join(value.ljust(width) for value, width in zip(row, widths)).rstrip()
             for row in [headers, *rows]]
    lines.extend(f"{bus} devices: {len(report[key])}" for bus, key in arrays)
    if refresh := report.get(INVENTORY_REFRESH):
        lines.append(f"Inventory freshness unknown (existing CONFIG.JSON). {refresh['error']}")
    if kind == "diagnostics":
        lines.extend(f"{label}: {report[key]}" for label, key in (
            ("CLU address", "ipAddress"), ("Cloud connected", "cloudConn"),
        ) if key in report)
        if arrays:
            lines.append("Fails are reported device counters; their time window is unspecified.")
    if check := report.get("firmware_check"):
        def describe(item):
            status = item["status"].replace("_", " ")
            if "latest_version" in item:
                description = f"{status}; installed {item['installed_version']}, latest stable {item['latest_version']}"
                if item.get("comparison_scope") == "version":
                    description += "; installed build not reported"
                return description
            return f"{status}; {item.get('reason', 'version cannot be compared')}"

        lines.append(f"CLU firmware: {describe(check)}")
        for device in check.get("devices", []):
            lines.append(f"Device {device['sn']} firmware: {describe(device)}")
        lines.append(f"Stable firmware index: {check['source']}")
    return "\n".join(lines)


def diagnostics_command(args: argparse.Namespace) -> None:
    """Fetch a fresh diagnostic pack or installed firmware inventory."""
    manager = GrentonManager()
    method = manager.diagnostics if args.report_kind == "diagnostics" else manager.firmware
    async def collect():
        report = await method(get_config_path(args.config), args.clu, timeout=args.timeout)
        if not args.skip_firmware_check and INVENTORY_REFRESH not in report:
            report = {**report, "firmware_check": await check_firmware(
                report, args.report_kind, timeout=min(args.timeout, 10)
            )}
        return report

    report = asyncio.run(collect())
    print(format_report(report, args.report_kind, args.output))
