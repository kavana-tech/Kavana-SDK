# Troubleshooting

Common problems when integrating against the SDK, and how to resolve them.
If something here doesn't cover your case, [SDK_USAGE.md](SDK_USAGE.md) and
the guide pages it links to explain the design in more depth.

## Nothing happens after calling a `get_*`/`set_*` method

Almost everything in this SDK is **fire-and-forget** — the reply comes back
asynchronously through a registered callback, not the coroutine's return
value. Register the callback *before* triggering the request if you need to
be sure not to miss it. See [SENSORS.md §7](SENSORS.md#7-sensor-pitfalls) and
[CALLBACKS.md](CALLBACKS.md).

## Sensor data never arrives

- **You didn't register a streaming callback.** Setting
  `set_on_emg_ready`/`set_on_imu_h_ready`/`set_on_imu_f_ready`/`set_on_ppg_h_ready`/`set_on_ppg_f_ready`
  to a non-`None` function *is* the enable action — there's no separate
  "power on" call. See [SENSORS.md §1](SENSORS.md#1-enable--disable-a-sensors-data-stream).
- **The connection actually failed.** `await device.connect()` never raises
  — a failure is reported through `on_mudra_device_connection_failed`. Check
  `await Mudra().is_connected(device)` after `connect()` returns before
  enabling sensors.
- **You enabled sensors from `on_mudra_device_connected`.** That callback
  fires as soon as the link opens, *before* the SDK finishes its connect
  sequence (BLE: notifications subscribed; CDC: initial status queries and
  `START`). Enable sensors after `await device.connect()` has returned
  instead. On CDC you never send `START` yourself — the SDK sends it inside
  `connect()`. See [SDK_USAGE.md §4](SDK_USAGE.md#4-minimal-end-to-end-example).
- **You reconnected the same `MudraDevice` object.** Disconnecting (expected
  or not) clears every streaming/status/storage/error/ping callback — you
  must re-register them after reconnecting. See
  [CALLBACKS.md §3](CALLBACKS.md#3-callbacks-dont-survive-a-disconnect).

## Config change (ODR/resolution/range) seems to do nothing, or corrupts the stream

`set_*_odr`/`set_*_res`/range calls don't stop the sensor for you — the
firmware doesn't either. Disable the sensor
(`set_on_<sensor>_ready(None)`), change config, then re-enable it if it was
running. Over USB-CDC the firmware may reject a config change on a running
sensor outright — it arrives on the command-error callback as
`BtCmdStatus.ERR_BUSY`. See [SENSORS.md §3](SENSORS.md#3-configure-a-sensor-odr-resolution-ranges-etc).

## Streaming works, but at a lower tier than expected

Connecting to a device **never requires an account** — a signed-out app
still streams fine, at whatever tier the device already holds (usually
`FREE`). Nothing raises if you skip sign-in, so this fails silently:

- Call `auth.sign_in_email(...)` **before** connecting. While signed in,
  the SDK provisions the license tier (and user_id) itself on every connect,
  and `LicenseManager` renews the license before it expires — renewal also
  needs the sign-in, so it stops once you're signed out.
- If you sign in after the device is already connected, call
  `await auth.provision_device(device)` (and `await auth.provision_user_id(device)`)
  yourself, or reconnect. Both are no-ops while signed out.
- The sign-in itself is per process: after a restart, call
  `sign_in_email(...)` again before provisioning does anything.
- Read the device's actual tier back via
  `set_on_license_device_info_received` rather than assuming sign-in success
  implies the device got provisioned — the two are asynchronous and
  independent.

See [AUTH.md](AUTH.md) for the full checklist.

## SD recording rejected with `ERR_LICENSE` or `ERR_STATE`

- **`ERR_LICENSE`** — SD-card recording requires the device's **`PRO`** tier;
  `FREE`/`PLUS` are rejected without touching any sensor. See
  [supported_devices.md](supported_devices.md#license-tiers).
- **`ERR_STATE`** — `set_user_id(...)` was never sent. This is normally
  automatic (sent right after connecting, if signed in — see
  [AUTH.md](AUTH.md#user_id-provisioning-sd-card-recording)); this fires if
  the device connected while signed out. Sign in and reconnect, or call
  `set_user_id(...)` yourself. See
  [SENSORS.md §5](SENSORS.md#5-sd-card-recording-ble-only).
- **On CDC** — every SD/storage call reports `BtCmdStatus.ERR_UNKNOWN`
  immediately; there is no SD storage protocol over CDC at all, by design.

## Recording upload fails

Cloud upload ([SENSORS.md §6](SENSORS.md#6-upload-a-recording-session)) is
separate from SD recording above. Sign in before **Start Server Session**.

- **Not signed in** — with no stored access token, `start_upload` /
  `upload_json_data` / `upload_data` raise
  `requests.HTTPError("Unauthorized: No valid access token available")`.
  Sign in first; see [AUTH.md](AUTH.md). Note the reverse case too: the
  cloud client keeps its tokens in `~/.mudra_sdk/auth_storage.json`, so
  uploads keep working after `auth.logout()` and in a new process. To sign
  out fully, also call `from mudra_sdk.cloud import AuthStorage; AuthStorage().clear()`.
- **"No recording JSON yet"** (connect app) / **`ValueError: No recording
  JSON to upload`** (SDK) — a connected device uploads
  `get_json_recording()`. Start and stop a PC recording first.
- **"Connect a device, or include device.json."** (connect app, **Upload
  Files…**) — the files need input data: either a `device.json` whose only
  keys are `name` and `info`, selected with them, or the window's device
  still connected. Pick at least one file besides `device.json`; the app
  doesn't upload `device.json` itself.
  Called directly, `upload_data` raises `ValueError` for an empty
  `file_paths` and `FileNotFoundError` for a missing path.
- **Native library missing** — `get_json_recording()` needs it. Uploading
  files already on disk does not.

## The native library won't load

Symptom: a log warning ("Could not load native library: ...") right after
constructing `Mudra()`. `Mudra()` itself still constructs, but the library
is **required for any device work**: every `MudraDevice` raises
`RuntimeError("Native library is not loaded")` when it's created (so scans
find nothing), and command encoding, sensor-data parsing and
`get_json_recording()` all depend on it. Only cloud calls (`mudra_sdk.auth`,
`MudraServer` — e.g. uploading files already on disk) work without it.

- Check that a prebuilt binary exists for your platform/arch under
  `mudra_sdk/libs/<platform>/<arch>/`.
- On Windows, use **64-bit Python** — only `windows/x64` is built and
  supported. See [supported_devices.md](supported_devices.md#platform-support-host-side)
  for the supported list, and [native_library.md](native_library.md) for how
  it's built.

## Firmware update (`start_dfu`) fails

- **`DfuError` mid-flow** — its `.stage`/`.message` identify which step
  failed (connect / check / recovery / upload / mark / reset). MCUboot swaps and boots the new
  image on its own after reset; there's no device-side "update complete"
  push, so reconnect afterward to confirm the new version actually landed.
  `DfuError` is a subclass of `RuntimeError`, so catch it **first** if you
  handle both.
- **`DfuError` at stage `check`** — nothing was sent: the image doesn't fit
  the device's bootloader, and `.message` says why. The usual cases: a
  single-slot image (Mudra Ultimate 1.0.4+) for a band still on the two-slot
  1.0.3 bootloader, or a two-slot image for a single-slot band. Moving a band
  between bootloader layouts needs factory programming. Also: an image for
  the other product or radio, or a file that isn't a signed firmware image.
- **`DfuError` at stage `recovery`** (single-slot firmware) — the band refused
  to restart into its USB recovery (its firmware could not switch off the
  power-management watchdog first), another band was already waiting in
  recovery, or the band did not reappear as "Mudra Ultimate Recovery" within
  30 s. Nothing was written yet.
- **The device disconnects in the middle of an update** — expected on
  single-slot firmware: the band restarts into its bootloader, which is a
  different USB device. The update carries on there.
- **A band shows up only as "Mudra Ultimate Recovery"** — a single-slot update
  was interrupted and the band has no running firmware (its LED glows
  purple; constant purple means an upload is still being written — see
  [If the USB cable is disconnected](CONNECTION.md#if-the-usb-cable-is-disconnected)). Run the update again:
  `Mudra().start_recovery_dfu(path)`. In Mudra Connect, a CDC scan doesn't
  list it as a device (it has no firmware to connect to) but shows a
  **Mudra Ultimate Recovery** card with an Update Firmware button; Start
  Update in a still-open device window works too. If no recovery port appears
  after replugging the USB cable, reset the band: the bootloader's USB may not
  reconnect after an unplug.
- **Plain `RuntimeError` before anything starts** — either `device` has no CDC
  identity (DFU is USB-only, no BLE transport exists on either product yet)
  or the SDK couldn't find a third USB-CDC SMP port on the device (it needs
  DFU-enabled firmware already running).
- **`FileNotFoundError` / `OSError`** — the firmware image path is wrong or
  unreadable.

See [CONNECTION.md §6](CONNECTION.md#6-firmware-update-dfu-usb-only).

## LSL consumers can't see the streams

`MudraLslBridge.start()` returned and `bridge.streams` lists the streams, but
LabRecorder / `pylsl.resolve_streams()` on another machine shows nothing:

- **Firewall / several network interfaces.** `liblsl` finds streams over UDP
  multicast and sends data over TCP — both must be allowed, on the interface
  that actually reaches the other machine. This is by far the most common
  cause and has nothing to do with the bridge. Check on the publishing
  machine first (`python -c "import pylsl; print(pylsl.resolve_streams(2.0))"`).
- **`ImportError: mudra_sdk.lsl needs pylsl`** — install the optional
  dependency: `pip install pylsl`. On Linux, also install `liblsl` itself.
- **`RuntimeError: none of the requested sensors reported status`** — no
  sensor answered its status query within `status_timeout` (default 3 s).
  Start the bridge only after `await device.connect()` has returned and
  `await Mudra().is_connected(device)` is true (not from
  `on_mudra_device_connected`, which fires before the device is set up), and
  give the first status replies a moment; raise `status_timeout` on a slow
  link (see "Sensor data never arrives" above).
- **A stream went quiet after you registered your own callback** — the
  bridge uses the `set_on_*_ready` slot of every sensor it publishes; read
  the samples back from LSL instead. See [LSL.md §4](LSL.md#4-the-bridge-turns-sensors-on-and-off).
- **Streams went quiet after the device reconnected** — a disconnect clears
  the bridge's callbacks; call `bridge.start()` again. See
  [LSL.md §6](LSL.md#6-changing-configuration-and-reconnecting).

## `bleak`/`smpclient` import errors when installing

`bleak` is pinned to the [wearable-devices fork's](https://github.com/wearable-devices/bleak)
`develop` branch, not upstream PyPI `bleak` — make sure you installed from
`mudra_sdk/requirements.txt` rather than a stray `pip install bleak`. `git`
must be on your `PATH`, with access to that fork, for the install to succeed.
