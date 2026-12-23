# Supported devices

The SDK supports two hardware models, both exposed as a shared
`MudraDevice` API with a small set of model-specific extras:

- **Mudra Pro** (`MudraPro`) — 3-channel EMG (ADS1293 AFE).
- **Mudra Ultimate** (`MudraUltimate`) — 8-channel EMG (ADS1298 AFE).

Every method common to both — connect/disconnect, sensor enable/disable,
status, config, licensing, recording — is defined once on the shared
`MudraDevice` base (`mudra_sdk/models/mudra_device.py`) and works identically
on either model. `MudraPro`/`MudraUltimate` (`mudra_sdk/models/mudra_pro.py`,
`mudra_sdk/models/mudra_ultimate.py`) only add what differs.

## Model detection

You never construct `MudraPro`/`MudraUltimate` directly — the SDK detects
the model automatically, both when a device is found via
`scan_ble()`/`scan_cdc()` and via `get_connected_devices()`, and hands you
back the right subclass:

- **BLE** — from the advertised name: it contains `"Mudra Pro"` or
  `"Mudra Ultimate"` (`MudraModel.from_ble_name`).
- **USB-CDC** — both models share one USB VID/PID, so the SDK probes the
  ports instead: a `CDC?` handshake tells the `CONFIG` port from the `DATA`
  port, and a `TSYNC?` probe tells Mudra Pro from Mudra Ultimate.

The same physical device seen over BLE and over USB shows up as **two
separate `MudraDevice` objects** (one keyed by BLE address, one by USB
serial). Check
`device.MODEL` (a `MudraModel.PRO`/`MudraModel.ULTIMATE` value) if your code
needs to branch on it — most callers don't, since the shared API covers
everything but the extras below.

## Firmware compatibility

<!-- firmware-versions:table -->

This SDK version (**0.8.0**) supports:

| Model | Firmware |
|---|---|
| Mudra Pro | 2.0.2.8 |
| Mudra Ultimate | 1.1.0.0 |

<!-- /firmware-versions -->

Keep your devices on these versions — other firmware versions aren't
supported by this SDK release. The same versions are available
programmatically in `supported_firmware.json` at the root of the SDK.

Versions are written the way the SDK reports them: `major.minor.patch.tweak`
(the fields of `FirmwareVersion`).
To read a device's version, call `await device.get_firmware_version()`; the
reply arrives through the `set_on_firmware_version_received` callback, and
afterwards `device.get_firmware_version_info().version_string` returns it
(e.g. `"2.0.2.5"`). Update a device's firmware over USB with the SDK's DFU
support — see [CONNECTION.md §6](CONNECTION.md#6-firmware-update-dfu-usb-only).

**Mudra Ultimate 1.0.4 can't be installed over USB on a unit running
1.0.3.** The single-slot firmware (1.0.4 and later) uses its own bootloader,
and a firmware update never replaces the bootloader, so a 1.0.3 unit needs
factory programming to move to it. The SDK's firmware update checks this
before sending anything and refuses such an image. Once a unit runs the
single-slot firmware, later updates go over USB through its recovery mode —
see [Firmware update](firmware_update.md).

**Purple LED during a firmware update (Mudra Ultimate 1.0.4).** The LED is
constant purple once the band accepts the update, **glows** purple while the
band waits in recovery, and is constant again while the image is uploaded. See
[Status LED](status_led.md#during-a-firmware-update) and
[Firmware update](firmware_update.md).

**No finger IMU on Mudra Pro** — Mudra Pro firmware has no finger (ring)
IMU: those pins are used by the SD-card slot. Enabling the finger IMU
(`F_IMU`) or querying its status reports an error through the
command-error callback instead of streaming — `BtCmdStatus.ERR_STATE` over
BLE, `BtCmdStatus.ERR_UNKNOWN` over USB-CDC.

## What differs

| | Mudra Pro | Mudra Ultimate |
|---|---|---|
| EMG channels | 3 (`EMG_CHANNEL_COUNT = 3`) | 8 (`EMG_CHANNEL_COUNT = 8`) |
| EMG AFE | ADS1293 | ADS1298 |
| EMG ODR enum | `ProEMGODR` — 200/400/800/1600/2133/3200/4267/6400 Hz | `UltimateEMGODR` — 500/1000/2000/4000 Hz |
| Packet-loss test mode | `set_emg_test_mode` / `set_h_imu_test_mode` / `set_f_imu_test_mode` / `set_ppg_h_test_mode` / `set_ppg_f_test_mode` — firmware-side counter overlay per sensor (see [SENSORS.md §4](SENSORS.md#4-packet-loss-test-mode)) | Same methods; needs firmware newer than 1.0.3.8 |
| EMG bench self-test | Not present | `set_emg_test(mode)` (input-mux self-test: normal / test signal / inputs shorted / temp sensor / supply monitor), `set_emg_channel_mask(mask)`, `set_emg_rld(enable)`, `emg_isolate()` — see `mudra_sdk/models/mudra_ultimate.py` |
| Host clock-sync / link stats | Not present | `get_tsync()` (echoes the firmware's 64-bit GRTC cycle counter), `get_linkstats()` (BLE notification-drop stats + connection params, BLE-only) — both replies currently appear only in the SDK's debug log; no callback receives them |
| Shipping mode | Not present | `arm_ship_mode()`, `cancel_ship_mode()` — send-only, USB and BLE, not Wi-Fi; needs firmware 1.1.0.0; see [CONNECTION.md §10](CONNECTION.md#10-shipping-mode-mudra-ultimate-usb-and-ble) |

`device.EMG_ODR_ENUM` always points at the right enum for whichever model
`device` actually is, so generic code can pick a rate without an
`isinstance` check:

```python
odr = device.EMG_ODR_ENUM.from_value(800)   # None if this model has no 800 Hz rate (Ultimate)
if odr is not None:
    await device.set_emg_odr(odr)
```

## Shared sensors

Both models expose the same five sensor streams (PPG as two: hand `PPG_H` and
finger/ring `PPG_F`, sharing one PPG chip), IMU/PPG config ranges, and
license-gated feature set — see the
[key enums quick reference](SDK_USAGE.md#5-quick-reference--key-enums-mudra_sdkmodelsenums)
for the full table (IMU ODR/accel/gyro ranges, PPG ODR, EMG
resolution).

`Format`/`Bytes per sample` below describe the raw **wire** encoding (before
the native parser scales it into the `samples: list[float]` your callback
receives — see [data_format.md](data_format.md) for that shape). Both are
runtime-configurable, so treat these as defaults, not fixed values.

| Sensor | `FirmwareDataType` | `SensorTypes` | Format | Bytes/sample |
|---|---|---|---|---|
| EMG | `emg` | `EMG` | channels × (i16 or i24), per `EmgRes` | 6/9 B (Mudra Pro, 3 ch) · 16/24 B (Mudra Ultimate, 8 ch) |
| Hand IMU | `imuH` | `H_IMU` | 6 × i16 (`ax,ay,az,gx,gy,gz`) | 12 B (fixed) |
| Finger IMU | `imuF` | `F_IMU` | 6 × i16 (`ax,ay,az,gx,gy,gz`) | 12 B (fixed) |
| Hand PPG | `ppgH` | `PPG_H` | 2 × i24 (`ch0,ch1`) | 6 B (fixed) |
| Finger PPG | `ppgF` | `PPG_F` | 2 × i24 (`ch0,ch1`) | 6 B (fixed) |

## Transports

Both models connect over either transport, unified behind the same API (see
[CONNECTION.md](CONNECTION.md)):

- **BLE** — advertised name containing `"Mudra Pro"` or `"Mudra Ultimate"`.
- **USB-CDC** — USB VID/PID `0x2FE3`/`0x0001` (shared by both models), two
  serial ports (`CONFIG` + `DATA`) told apart with a `CDC?` handshake; a
  `TSYNC?` probe identifies the model (see [Model detection](#model-detection)).
  Firmware update (DFU) is USB-CDC only.

## Status LED

Both models have one RGB status LED that shows the device's state — start-up,
charging, battery, BLE, sensors, Mudra Ultimate's Wi-Fi and firmware update —
by colour and animation. Every state, with animated previews, is on the
[Status LED](status_led.md) page.

## License tiers

Every device enforces a capability tier — **`FREE`**, **`PLUS`**, **`PRO`**
(`LicenseTier` in `mudra_sdk.models.enums`) — via a signed token, independent
of hardware model:

- Higher tiers unlock faster ODRs, wider EMG resolution, and extra ranges.
- SD-card recording ([SENSORS.md §5](SENSORS.md#5-sd-card-recording-ble-only))
  requires **`PRO`** specifically — starting a recording on `FREE`/`PLUS` is
  rejected with `BtCmdStatus.ERR_LICENSE`.

See [AUTH.md](AUTH.md) for how a tier gets onto a device in the first place —
connecting never requires an account, but reaching anything above `FREE`
usually does.

## Platform support (host side)

The native `MudraSDK` library ships prebuilt for:

| Platform | Architectures |
|---|---|
| Windows | x64 (64-bit Python required) |
| macOS | arm64, x86_64 (macOS 14 or later) |
| Linux | x86_64, aarch64 |

See [native_library.md](native_library.md) for how these are built and what
happens if one is missing for your platform.
