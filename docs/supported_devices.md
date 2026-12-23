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
see [CONNECTION.md §6](CONNECTION.md#6-firmware-update-dfu-usb-only).

**Purple LED during a firmware update (Mudra Ultimate 1.0.4).** The LED is
constant purple once the band accepts the update, **glows** purple while the
band waits in recovery, and is constant again while the image is uploaded. See
[Status LED → Mudra Ultimate](#mudra-ultimate) and
[CONNECTION.md §6](CONNECTION.md#what-the-led-shows-during-an-update).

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

Both models drive a single RGB status LED through a **priority-based state
machine** in the device firmware. Several states can be active at once; the
**highest-priority active state owns the LED**. This SDK doesn't wrap it in a
typed method — see ["Controlling it"](#controlling-it-raw-commands-only)
below — so the tables here describe the firmware's behavior, not this SDK's
own code.

Brightness is capped at 10% of the PWM duty cycle; RGB below is `(R, G, B)`,
each `0–100` as a percentage *of that cap* — `(0, 100, 0)` is full-intensity
green at the 10% ceiling, not the LED's absolute maximum.

### Mudra Pro

Listed highest priority first:

| State | ID | Priority | Color (R,G,B) | Animation | Shown when |
|---|---|---|---|---|---|
| `ERROR` | 9 | 255 | (100, 0, 0) red | constant | a fault is signalled |
| `DFU_ACTIVE` | 10 | 80 | (100, 0, 100) purple | pulse | a firmware update (MCUmgr/SMP) is uploading — see [CONNECTION.md §6](CONNECTION.md#6-firmware-update-dfu-usb-only) |
| `STARTUP` | 1 | 75 | (50, 100, 85) white | one-shot fade | boot (runs to completion before lower states) |
| `BATTERY_FULL` | 8 | 70 | (0, 10, 100) blue+green | constant | charger attached, charge complete |
| `CHARGING` | 7 | 60 | (0, 10, 100) blue+green | pulse | charging |
| `STREAMING` | 6 | 50 | (0, 100, 100) teal | constant | a sensor is streaming data |
| `SENSOR_ON` | 5 | 40 | (0, 100, 0) green | constant | a sensor is on but not streaming |
| `ADVERTISING` | 4 | 30 | (100, 100, 0) yellow | pulse | BLE advertising (not connected) |
| `IDLE` | 3 | 15 | (0, 100, 0) green | pulse | idle / connected, nothing active |
| `CUSTOM` | 2 | 10 | caller-set | const / pulse / blink / one-shot | app drives it (see below) |

### Mudra Ultimate

The same state machine, with more states. Listed highest priority first; the
previews replay the firmware's timing (their colours approximate the
`(R, G, B)` values — they aren't photographs):

| Look | State | ID | Priority | Color (R,G,B) | Animation | Shown when |
|:---:|---|:---:|:---:|---|---|---|
| <img src="_static/led_renders/ultimate/dfu.svg" width="40" style="min-width:40px" alt="constant purple"> | `DFU` | 11 | 80 | (100, 0, 100) purple | constant | the band accepted a firmware update and is restarting into its recovery mode — see [CONNECTION.md §6](CONNECTION.md#what-the-led-shows-during-an-update) |
| <img src="_static/led_renders/ultimate/startup.svg" width="40" style="min-width:40px" alt="white fade"> | `STARTUP` | 1 | 75 | (50, 100, 85) white | one-shot fade | boot (runs to completion before lower states) |
| <img src="_static/led_renders/ultimate/eeprom_uninit.svg" width="40" style="min-width:40px" alt="fast red blink"> | `EEPROM_UNINIT` | 12 | 74 | (100, 0, 0) red | **fast** blink, 125/125 ms | the band's ID memory was never programmed: no serial number and no license. Needs factory service |
| <img src="_static/led_renders/ultimate/charge_fault.svg" width="40" style="min-width:40px" alt="constant red"> | `CHARGE_FAULT` | 9 | 72 | (100, 0, 0) red | constant | charger attached but refusing to charge |
| <img src="_static/led_renders/ultimate/battery_full.svg" width="40" style="min-width:40px" alt="constant blue"> | `BATTERY_FULL` | 8 | 70 | (0, 10, 100) blue+green | constant | charger attached, charge complete |
| <img src="_static/led_renders/ultimate/charging.svg" width="40" style="min-width:40px" alt="pulsing blue"> | `CHARGING` | 7 | 60 | (0, 10, 100) blue+green | pulse | charging |
| <img src="_static/led_renders/ultimate/battery_low.svg" width="40" style="min-width:40px" alt="pulsing red"> | `BATTERY_LOW` | 10 | 55 | (100, 0, 0) red | pulse | battery SOC ≤ 15% (clears at ≥ 20%, hysteresis) |
| <img src="_static/led_renders/ultimate/streaming.svg" width="40" style="min-width:40px" alt="constant teal"> | `STREAMING` | 6 | 50 | (0, 100, 100) teal | constant | a sensor is streaming data |
| <img src="_static/led_renders/ultimate/sensor_on.svg" width="40" style="min-width:40px" alt="constant green"> | `SENSOR_ON` | 5 | 40 | (0, 100, 0) green | constant | a sensor is on but not streaming |
| <img src="_static/led_renders/ultimate/wifi_fault.svg" width="40" style="min-width:40px" alt="blinking red"> | `WIFI_FAULT` | 15 | 36 | (100, 0, 0) red | blink, 500/500 ms | Wi-Fi: wrong passphrase (`auth_fail`) or Wi-Fi hardware fault (`hw_fault`) |
| <img src="_static/led_renders/ultimate/wifi_connected.svg" width="40" style="min-width:40px" alt="blinking green"> | `WIFI_CONNECTED` | 14 | 35 | (0, 100, 0) green | blink, 500/500 ms | Wi-Fi connected, with an IP address |
| <img src="_static/led_renders/ultimate/wifi_trying.svg" width="40" style="min-width:40px" alt="blinking yellow"> | `WIFI_TRYING` | 13 | 34 | (100, 100, 0) yellow | blink, 500/500 ms | Wi-Fi starting, listening for credentials, connecting or retrying |
| <img src="_static/led_renders/ultimate/advertising.svg" width="40" style="min-width:40px" alt="pulsing yellow"> | `ADVERTISING` | 4 | 30 | (100, 100, 0) yellow | pulse | BLE advertising (not connected) |
| <img src="_static/led_renders/ultimate/idle.svg" width="40" style="min-width:40px" alt="pulsing green"> | `IDLE` | 3 | 15 | (0, 100, 0) green | pulse | idle / connected, nothing active |
| <img src="_static/led_renders/ultimate/custom.svg" width="40" style="min-width:40px" alt="any colour"> | `CUSTOM` | 2 | 10 | caller-set | const / pulse / blink / one-shot | app drives it (see below) |

Compared with Mudra Pro: what Mudra Pro calls a single `ERROR` state is split
into `CHARGE_FAULT` and `BATTERY_LOW`; the firmware-update state is `DFU`
(ID 11, **constant** purple) rather than Mudra Pro's `DFU_ACTIVE` (ID 10,
pulse); and `EEPROM_UNINIT` and the three Wi-Fi states exist only on Mudra
Ultimate. IDs 1–8 are the same on both models.

`CHARGE_FAULT` outranks `BATTERY_FULL` (70) so a refused charge can't read
as a finished one, but stays below `STARTUP` (75). `BATTERY_LOW` outranks
`STREAMING` (50) so a capture that's about to be cut short says so, but sits
below `CHARGING`/`BATTERY_FULL` (60/70) — a charger being attached takes
precedence over the low-battery warning, by construction of the priority
table rather than a special case at every call site.

**Wi-Fi states blink; the others pulse or stay constant.** Wi-Fi sits below the
sensor, charging and battery states, so while a sensor is on or streaming, or
while the band charges, those show instead, and the Wi-Fi blink comes back
afterwards. With Wi-Fi off, none of the three is shown. Each one stands for a
group of the `state` values your `set_on_wifi_status` callback receives
([CONNECTION.md §9](CONNECTION.md#9-wi-fi-mudra-ultimate-preview)):

| Wi-Fi `state` | LED |
|---|---|
| `starting`, `listening`, `no_creds`, `connecting`, `retry` | `WIFI_TRYING` — blinking yellow |
| `connected` | `WIFI_CONNECTED` — blinking green |
| `auth_fail`, `hw_fault` | `WIFI_FAULT` — blinking red |
| `off` | none |

**While the band is in recovery mode** (during a firmware update, or after an
interrupted one) its firmware isn't running, so none of the states above
apply: the bootloader drives the LED itself — purple, **glowing** while it
waits for an image and **constant** while one is being written. See
[CONNECTION.md §6](CONNECTION.md#what-the-led-shows-during-an-update).

Colour alone is ambiguous; the animation tells the look-alikes apart:

| Colour | constant | pulse | blink | fast blink |
|---|---|---|---|---|
| red | `CHARGE_FAULT` | `BATTERY_LOW` | `WIFI_FAULT` | `EEPROM_UNINIT` |
| green | `SENSOR_ON` | `IDLE` | `WIFI_CONNECTED` | — |
| yellow | — | `ADVERTISING` | `WIFI_TRYING` | — |
| blue+green | `BATTERY_FULL` | `CHARGING` | — | — |
| purple | `DFU`; recovery mode, writing | recovery mode, waiting | — | — |

Mudra Pro's look-alike pairs are the blue+green and green rows' first two
columns: `CHARGING` vs `BATTERY_FULL` and `IDLE` vs `SENSOR_ON`.

### Controlling it (raw commands only)

This SDK exposes the LED only as raw, untyped commands — there's no
`MudraDevice.set_led(...)`/`get_led_state()` method. Send these with
`await device.send_command(...)` over BLE, built from the matching
`ProFirmwareCommand`/`UltimateFirmwareCommand` member (`BT_CMD_LED` / `0x60`
on the wire), or as an ASCII line over USB-CDC with
`await Mudra().send_cdc_command(device, "LED_STATE 3")` — see
[CONNECTION.md §4](CONNECTION.md#4-raw--advanced-commands):

| Command | CDC token | Payload | Notes |
|---|---|---|---|
| `ledSetState` | `LED_STATE` | 1 byte: `state_id` | `state_id` is the raw enum ordinal from the table above — any state can be forced this way, not just `CUSTOM` |
| `ledClrState` | `LED_CLR` | 1 byte: `state_id` | Clears that state's vote; another active state (or none) then shows |
| `ledRgb` | `LED_RGB` | `r, g, b, anim` (4 bytes, each `0–100` / anim code) | Sets `CUSTOM`; firmware stashes every other currently-active state first so the custom color is actually visible, and restores them on `LED_OFF` |
| `ledBlink` | `LED_BLINK` | `r, g, b, count` (4 bytes; `count = 0` is infinite) | Same stash/restore behavior as `ledRgb` |
| `ledOff` | `LED_OFF` | *(none)* | Clears `CUSTOM` and restores whatever was stashed — pair every finite `ledBlink` with this, or the stashed states stay cleared |
| `ledGet` | `LED?` | *(none)* | Replies with 1 byte: the **currently displayed** (highest-priority active) `state_id`, not necessarily whatever you last set |

### What it looks like

Close-ups of the status LED in the states shared by both models — the
renders are zoomed to the LED recess; the rest of the band is cropped away.
Pulsing states animate. (`DFU_ACTIVE` has no photographed render yet;
`CUSTOM` has no fixed look, so it isn't shown either. Mudra Ultimate's own
states follow in a second gallery below.)

```{raw} html
<div class="led-grid">
  <figure class="led-card" style="--led:#ff3b30">
    <img loading="lazy" src="_static/led_renders/closeups/Mudra_Pro_error.png"
         alt="Status LED in the ERROR state: solid red">
    <figcaption><span class="led-name">ERROR</span>
      <span class="led-anim">constant</span></figcaption>
  </figure>
  <figure class="led-card" style="--led:#dfe9e4">
    <img loading="lazy" src="_static/led_renders/closeups/Mudra_Pro_startup.png"
         alt="Status LED in the STARTUP state: white fade at boot">
    <figcaption><span class="led-name">STARTUP</span>
      <span class="led-anim">fade</span></figcaption>
  </figure>
  <figure class="led-card" style="--led:#2f6bff">
    <img loading="lazy" src="_static/led_renders/closeups/Mudra_Pro_battery_full.png"
         alt="Status LED in the BATTERY_FULL state: constant blue with green">
    <figcaption><span class="led-name">BATTERY_FULL</span>
      <span class="led-anim">constant</span></figcaption>
  </figure>
  <figure class="led-card" style="--led:#2f6bff">
    <img loading="lazy" src="_static/led_renders/closeups/Mudra_Pro_charging_pulse.gif"
         alt="Status LED in the CHARGING state: pulsing blue with green">
    <figcaption><span class="led-name">CHARGING</span>
      <span class="led-anim led-anim--pulse">pulse</span></figcaption>
  </figure>
  <figure class="led-card" style="--led:#14b8b8">
    <img loading="lazy" src="_static/led_renders/closeups/Mudra_Pro_streaming.png"
         alt="Status LED in the STREAMING state: constant teal">
    <figcaption><span class="led-name">STREAMING</span>
      <span class="led-anim">constant</span></figcaption>
  </figure>
  <figure class="led-card" style="--led:#22c55e">
    <img loading="lazy" src="_static/led_renders/closeups/Mudra_Pro_sensor_on.png"
         alt="Status LED in the SENSOR_ON state: constant green">
    <figcaption><span class="led-name">SENSOR_ON</span>
      <span class="led-anim">constant</span></figcaption>
  </figure>
  <figure class="led-card" style="--led:#d9a400">
    <img loading="lazy" src="_static/led_renders/closeups/Mudra_Pro_advertising_pulse.gif"
         alt="Status LED in the ADVERTISING state: pulsing yellow">
    <figcaption><span class="led-name">ADVERTISING</span>
      <span class="led-anim led-anim--pulse">pulse</span></figcaption>
  </figure>
  <figure class="led-card" style="--led:#22c55e">
    <img loading="lazy" src="_static/led_renders/closeups/Mudra_Pro_idle_pulse.gif"
         alt="Status LED in the IDLE state: pulsing green">
    <figcaption><span class="led-name">IDLE</span>
      <span class="led-anim led-anim--pulse">pulse</span></figcaption>
  </figure>
</div>
```

#### Mudra Ultimate-only states

Animated previews of the states Mudra Pro doesn't have, including the two
looks of recovery mode during a firmware update. They replay the firmware's
timing; the colours approximate the LED rather than photograph it.

```{raw} html
<div class="led-grid">
  <figure class="led-card" style="--led:#c04dff">
    <img loading="lazy" src="_static/led_renders/ultimate/dfu.svg"
         alt="Status LED, constant purple: update accepted, restarting into recovery">
    <figcaption><span class="led-name">DFU</span>
      <span class="led-anim">constant</span></figcaption>
  </figure>
  <figure class="led-card" style="--led:#c04dff">
    <img loading="lazy" src="_static/led_renders/ultimate/loader_waiting.svg"
         alt="Status LED, glowing purple: in recovery mode, waiting for an image">
    <figcaption><span class="led-name">RECOVERY</span>
      <span class="led-anim led-anim--pulse">glow</span></figcaption>
  </figure>
  <figure class="led-card" style="--led:#c04dff">
    <img loading="lazy" src="_static/led_renders/ultimate/loader_writing.svg"
         alt="Status LED, constant purple: in recovery mode, writing an image">
    <figcaption><span class="led-name">RECOVERY</span>
      <span class="led-anim">constant</span></figcaption>
  </figure>
  <figure class="led-card" style="--led:#ff3b30">
    <img loading="lazy" src="_static/led_renders/ultimate/eeprom_uninit.svg"
         alt="Status LED, fast-blinking red: ID memory not programmed">
    <figcaption><span class="led-name">EEPROM_UNINIT</span>
      <span class="led-anim led-anim--pulse">fast</span></figcaption>
  </figure>
  <figure class="led-card" style="--led:#ff3b30">
    <img loading="lazy" src="_static/led_renders/ultimate/charge_fault.svg"
         alt="Status LED, constant red: charger refusing to charge">
    <figcaption><span class="led-name">CHARGE_FAULT</span>
      <span class="led-anim">constant</span></figcaption>
  </figure>
  <figure class="led-card" style="--led:#ff3b30">
    <img loading="lazy" src="_static/led_renders/ultimate/battery_low.svg"
         alt="Status LED, pulsing red: battery low">
    <figcaption><span class="led-name">BATTERY_LOW</span>
      <span class="led-anim led-anim--pulse">pulse</span></figcaption>
  </figure>
  <figure class="led-card" style="--led:#ff3b30">
    <img loading="lazy" src="_static/led_renders/ultimate/wifi_fault.svg"
         alt="Status LED, blinking red: Wi-Fi wrong passphrase or hardware fault">
    <figcaption><span class="led-name">WIFI_FAULT</span>
      <span class="led-anim led-anim--pulse">blink</span></figcaption>
  </figure>
  <figure class="led-card" style="--led:#22c55e">
    <img loading="lazy" src="_static/led_renders/ultimate/wifi_connected.svg"
         alt="Status LED, blinking green: Wi-Fi connected">
    <figcaption><span class="led-name">WIFI_CONNECTED</span>
      <span class="led-anim led-anim--pulse">blink</span></figcaption>
  </figure>
  <figure class="led-card" style="--led:#d9a400">
    <img loading="lazy" src="_static/led_renders/ultimate/wifi_trying.svg"
         alt="Status LED, blinking yellow: Wi-Fi starting, connecting or retrying">
    <figcaption><span class="led-name">WIFI_TRYING</span>
      <span class="led-anim led-anim--pulse">blink</span></figcaption>
  </figure>
</div>
```

The swatch dots are indicative; the precise per-channel values are in the
tables above.

The `state_id` values are the **ID** column of the state tables above. The
numeric `anim` codes accepted by `ledRgb` are not documented here — they're
defined by the device firmware, not by this SDK.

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
