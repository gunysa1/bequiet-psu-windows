# bqpsu: be quiet! Dark Power Pro 14 IO telemetry on Windows

`bqpsu.py` is a read-only reader for the USB telemetry in be quiet!'s
**Dark Power Pro 14 IO** power supplies. It needs only Python 3.8+ (standard library) on
Windows 10 or 11. You don't need IO Center, a browser, a driver or administrator rights.

This is a Windows port of [tema-mazy/bequiet-psu-linux](https://github.com/tema-mazy/bequiet-psu-linux),
which did the protocol work. `winhid.py` replaces Linux's `hidraw`; the rest is nearly unchanged.

| USB ID | Model |
|---|---|
| `373f:0023` | Dark Power Pro 14 IO 1300W (tested upstream on Linux: firmware 1.07.0) |
| `373f:0024` | Dark Power Pro 14 IO 1600W (same protocol, untested) |

**Status:** the Windows port has been tested against a simulated PSU, not yet a real one.

## 1. Connect the PSU

1. Plug the supplied cable into the **IO USB** (USB-C) port on the PSU's modular panel.
2. Plug the other end into a free **internal USB 2.0 header** on the motherboard.
3. Boot and check that Windows sees it:

   ```powershell
   Get-PnpDevice -PresentOnly | Where-Object InstanceId -like '*VID_373F*'
   ```

## 2. Use

```powershell
python bqpsu.py --list            # detected PSUs
python bqpsu.py                   # one reading, as a table
python bqpsu.py --info            # serial, firmware, features, sensor metadata
python bqpsu.py --json            # one JSON line (for scripts)
python bqpsu.py --watch 1         # table every second
python bqpsu.py --watch 1 --json  # JSON line every second
python bqpsu.py --csv psu.csv     # append CSV every 1 s (with --watch N for another interval)
python bqpsu.py --device '<path>' # pick one PSU; copy the path from --list and keep the quotes
```

By default every detected PSU is read. Stop with Ctrl-C or Ctrl-Break; the session is
closed cleanly. If the process is killed, the PSU's 2 s session timeout should end it.

### What you get

The PSU exposes 23 sensors:

- uptime and total runtime
- fan RPM and temperature
- error state
- AC input power and voltage
- current and voltage on 3.3 V, 5 V and 12V1 to 12V6

The reader also computes:

- watts per rail and total DC output
- efficiency, as a single sample and as a running average
- the fan mode and rail mode, read only

**12V2 to 12V6 only appear in multi-rail mode.** In single-rail mode the PSU disables
those sensors (enabled mask `ff 1f 00`), and all 12 V current is reported on 12V1.

**Efficiency is noisy under bursty loads.** The AC and DC sensors each refresh on their
own 500 ms timer. With a GPU training job swinging hundreds of watts within a second,
one sample's DC/AC ratio can read 60–150%. Use `efficiency_avg_pct` over a long
`--watch` run, or average the CSV yourself.

### Log in the background (optional)

This starts a logger at every logon, with no window. Adjust the
folder, but keep it somewhere only you can write to: other users can usually change files in
folders created directly under `C:\`.

```powershell
$action = New-ScheduledTaskAction -Execute (Get-Command pythonw).Source `
    -Argument 'bqpsu.py --watch 5 --csv psu.csv' -WorkingDirectory "$env:USERPROFILE\bqpsu"
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit 0 -AllowStartIfOnBatteries
Register-ScheduledTask bqpsu -Action $action -Settings $settings `
    -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME)
```

## Troubleshooting

| Symptom | Fix |
|---|---|
| `No ... PSU found` | Check the cable and the command in step 1. The internal USB header may be disabled in BIOS. |
| `access denied` | Another program has the PSU open exclusively. Close it. |
| `did not grant an active session` / `BUSY` | Another client holds the PSU, e.g. IO Center or IO Center Web. The PSU allows one session at a time. Close the other client. |
| `in use by another bqpsu.py` | A second copy is running, perhaps the scheduled task. |
| `timeout waiting for PSU reply` | Replug the USB cable. |

## Tests

```powershell
python tests/test_fake_psu.py     # simulated PSU, no hardware needed
```

## Protocol

These notes are for anyone extending the reader.

- **Transport:** USB HID, vendor usage page `0xFF00`, 64-byte input and output
  reports, no report ID. On Windows, reads and writes are both 65 bytes:
  `0x00` (the report ID) followed by the 64 bytes.
- **Packet layout:**

  | Byte | Field |
  |---|---|
  | 0 | payload length (data + 6) |
  | 1 | sequence ID (bit 7 = more frames follow) |
  | 2 | session ID |
  | 3 | status |
  | 4 | request ID (1–255, rolling) |
  | 5 | feature ID |
  | 6 | command ID |
  | 7…61 | data |
  | 62–63 | CRC-16/MODBUS of bytes 0–61, little-endian |

- **Notifications** have request ID 0 and sequence 0.
- **Session:**
  1. `ROOT/OpenSession` with data = random u32 + client type (2 = Web). The reply gives
     the session ID (byte 4), state (byte 5, 1 = active) and timeout in seconds (byte 6;
     2 s on firmware 1.07).
  2. Send `ROOT/KeepAlive` at least every timeout/2.
  3. End with `ROOT/CloseSession` [session ID].
- **Features on this PSU:** ROOT(1) v2, DEVICE_INFO(3), SENSORS(48), CONTROLS(49) and
  KEY_VALUE_STORAGE(52), all v1.
- **SENSORS commands:**
  - `GetInfo` (1) returns a count and an enabled bitmask.
  - `GetSensorInfo` (2) [idx] returns the type, the value type (0 = u8, 2 = u16, 6 = u64, …)
    and an exponent (i8). The value is raw × 10^exp.
  - `GetSensorValue` (3) [idx] returns the raw value, little-endian.
- **CONTROLS:**
  - Control 0 is the fan mode: 0 = Silent/semi-passive, 1 = Performance.
  - Control 1 is the 12 V rail mode: 0 = Single, 1 = Multi.

### Write commands (deliberately not implemented)

`bqpsu.py` refuses to build anything outside its read-only allowlist. The protocol does
have these write commands:

| Feature / command | Effect |
|---|---|
| `CONTROLS/SetControlValue` (4) | **switch fan mode or 12 V rail mode** (what IO Center's toggles send) |
| `CONTROLS/SetControlConfig` (6), `SetControlCurve` (8), `SetControlPID` (10) | change control behaviour (curve/PID modes; not used by the PSU UI) |
| `SENSORS/SetSensorConfig` (5) | change sensor update rate / notification throttling |
| `ROOT/RequestStateChange` (7), `SendStateChangeDecision` (8) | device state transitions (exact effect unknown) |
| `DEVICE_INFO/SetSerialNumber` (3), `ResetSerialNumber` (4) | overwrite the serial number |
| `DEVICE_INFO/FactoryReset` (5) | factory reset |
| `DFU` feature (2) | firmware update |
| `KEY_VALUE_STORAGE` (52) | persistent storage on the PSU |

Switching the rail mode under load changes how over-current protection behaves. If
support for it is added, do it with the system idle.

My site: 
[be quiet! Dark Power Pro 14 IO telemetry on Linux](https://meow.kyiv.ua/be-quiet-dark-power-pro-14-io-telemetry-on-linux/diy/)
