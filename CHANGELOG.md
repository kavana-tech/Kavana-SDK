# Changelog

## [Unreleased]

## [0.8.0] - 2026-12-23

### Added

- `device.set_on_license_expired(callback)` — called with a `LicenseExpiry`
  (`.expired_tier`, `.expires_at`) when a paid license runs out while the band
  is connected, over BLE or USB. The band then stops every sensor and any SD
  recording and resets the sensor settings to the FREE defaults; those changes
  arrive through the usual status callbacks right after. Needs firmware that
  sends the expiry notice: Mudra Pro 2.0.2.8, Mudra Ultimate 1.1.0.0. See
  [Callbacks](docs/CALLBACKS.md).
- mudra_connect shows a warning and refreshes the license and sensor indicators
  when the license expires.
- **Mudra Ultimate on-board Wi-Fi (preview).** With Mudra Ultimate firmware
  1.1.0.0, `MudraUltimate` gains
  `get_wifi_status()`, `set_wifi_network()`, `set_wifi_power()`,
  `clear_wifi_network()`, the `wifi_status` property and
  `set_on_wifi_status()`, over USB and BLE; and, USB only,
  `get_wifi_board()`, `get_wifi_module()`, `set_wifi_module()` and
  `get_wifi_irq()`. Over BLE, setting or clearing credentials needs a bonded
  link. Mudra Connect has a new **Wi-Fi** tab for Ultimate devices. See
  [Connection §9](docs/CONNECTION.md#9-wi-fi-mudra-ultimate-preview).
- **Connecting to a Mudra Ultimate over Wi-Fi (preview).** A third transport,
  `transport == "wifi"`: `Mudra.scan_wifi()` / `stop_scan_wifi()` hear the
  band's beacons, `Mudra.find_wifi_device(ip)` looks one up by IP, then
  `connect()`, the usual sensor callbacks and `disconnect()` work as over USB;
  `Mudra.get_wifi_link_stats()` counts datagrams received, lost and late per
  sensor. Mudra Connect gains **Wi-Fi Scan** and **Add Wi-Fi by IP**. Needs firmware
  1.1.0.0; see
  [Connection §9](docs/CONNECTION.md#connecting-over-wi-fi).
- **Mudra Ultimate shipping mode (preview).** `MudraUltimate` gains
  `arm_ship_mode()` and `cancel_ship_mode()`, over USB and BLE. They send the
  command only; a refusal arrives through the command-error callback. The
  command is `SYSTEM_SHIP` in the native command table
  (`UltimateFirmwareCommand.systemShip`), so it needs the rebuilt native
  library. Arming
  stops battery charging, and the band powers down into shipping mode when the
  USB cable is next unplugged; over BLE, a band on battery ships at once.
  Mudra Connect has **Arm / Cancel Shipping Mode** buttons on an Ultimate's
  **Advanced** tab. Needs firmware 1.1.0.0, and is not yet confirmed on a band;
  see
  [Connection §10](docs/CONNECTION.md#10-shipping-mode-mudra-ultimate-usb-and-ble).

### Changed

- Supported Mudra Ultimate firmware is now **1.1.0.0** — see [Firmware compatibility](docs/supported_devices.md#firmware-compatibility).
- Supported Mudra Pro firmware is now **2.0.2.8** — see [Firmware compatibility](docs/supported_devices.md#firmware-compatibility).
- The license token is now the 80-byte **v3** format: its serial field is just
  the device's 5-digit serial number, which the firmware binds on. The server
  issues v3 for both products; the SDK relays whatever the server returns, so no
  SDK logic changed. **Firmware dependency:** v3 needs firmware built with it
  (Mudra Pro 2.0.2.8, Mudra Ultimate 1.1.0.0); an older band rejects a v3
  token and stays FREE until updated.
- License provisioning now sends the device's serial with the token request,
  so the token is bound to that device (to the last 5 digits of its serial —
  one rule for Mudra Pro and both Mudra Ultimate serial formats). Until now no
  serial was sent and every token was an "any device" token. The SDK waits up
  to 3 s for the device's `DEVICE_INFO` reply to learn the serial; a device
  whose serial can't be read, or reads `N/A`, is no longer licensed.
  **Firmware dependency:** the last-5-digit bind needs firmware that has it.
  On Mudra Ultimate firmware up to 1.0.4.1, a unit with a 15-character serial
  fails the bind (that firmware compares the whole serial) and stays FREE
  until updated; 13-character Ultimate units and Mudra Pro units still bind.
- A license renewal is attempted at most once a minute, so a token the
  device refuses no longer triggers back-to-back renewal requests.

### Fixed

- Over USB, status notices the band sends on its own between commands (for
  example a sensor switching off) are now delivered to your callbacks; they
  used to be discarded unless they arrived during a command.

### Documentation

- Release notes for 0.8.0 in `docs/release_notes/0.8.0.md`, now the site's
  "What's new" page.
- Mudra Ultimate's status LED table lists every state with its wire ID and an
  animated preview: the firmware-update state `DFU` (11, constant purple),
  `EEPROM_UNINIT` (12, fast red blink) and the Wi-Fi states `WIFI_TRYING` (13,
  blinking yellow), `WIFI_CONNECTED` (14, blinking green) and `WIFI_FAULT`
  (15, blinking red), with which Wi-Fi `state` lights which. It used to say
  Ultimate had no firmware-update LED. See
  [supported_devices.md](docs/supported_devices.md#mudra-ultimate).
- [CONNECTION.md §6](docs/CONNECTION.md#what-the-led-shows-during-an-update)
  shows the LED at each `DfuStage` of a Mudra Ultimate update, and what an
  unplugged cable leaves behind at each stage: old firmware still running, or
  recovery mode waiting for the update to be run again.

## [0.7.0] - 2026-12-06

### Changed

- Supported Mudra Pro firmware is now **2.0.2.7** — see [Firmware compatibility](docs/supported_devices.md#firmware-compatibility).
- Supported Mudra Ultimate firmware is now **1.0.4.1** — see [Firmware compatibility](docs/supported_devices.md#firmware-compatibility).
  It's the 1.0.3 firmware with fixes (EMG/IMU/PPG data integrity, data-ready
  timestamps, v2 licenses for 15-character serials, BLE streaming) on a new
  single-slot flash layout. A unit on 1.0.3 can't be updated to it over USB
  (new bootloader); it needs factory programming. The SDK refuses that
  update (see Added). Its LED is purple during a firmware update: constant
  once the band accepts the update, glowing while it waits in recovery,
  constant while the image is uploaded.

### Removed

- IMU bandwidth and averaging controls, on both Mudra Pro and Mudra Ultimate:
  `set_/get_h_imu_acc_bw`, `_gyr_bw`, `_acc_avg`, `_gyr_avg` and their
  `f_imu` twins, the matching `ProFirmwareCommand` / `UltimateFirmwareCommand`
  members and `BtCmdHIMU` / `BtCmdFIMU` values, and the ACC_BW / GYR_BW /
  ACC_AVG / GYR_AVG rows in Mudra Connect's IMU tabs. The firmware no longer
  has these commands; the IMU runs at the sensor's defaults. The other
  commands keep their numbers.

### Added

- Mudra Connect's Firmware Update tab handles single-slot bands: the device
  window and its progress bar stay open while the band restarts into its
  USB recovery (the device shows as disconnected), the window closes a few
  seconds after a successful update, and Start Update works with no
  connected device when a band is waiting in recovery.
- Mudra Connect shows a band waiting in recovery (an interrupted single-slot
  update) during a CDC scan: a "Mudra Ultimate Recovery" card in the device
  list with an Update Firmware button, so the update can be resumed after
  the device window is gone or the app was restarted.
- Firmware update for Mudra Ultimate's single-slot firmware (1.0.4 and later
  on that line), which can't receive an image while running. `start_dfu()`
  detects it, restarts the band into its bootloader's USB recovery (new stage
  `DfuStage.RECOVERY`; the band reappears as "Mudra Ultimate Recovery",
  USB `1915:8523`) and uploads there. An interrupted update leaves the band
  in recovery; `Mudra().start_recovery_dfu(path)` (or `start_dfu()` again)
  resumes it, and `Mudra.recovery_ports()` lists bands waiting there. The
  pre-upload check knows the single-slot marker (`map=single-1792k-s20k`)
  and refuses a single-slot image on a two-slot band and vice versa.
- Firmware update checks the image against the device before sending
  anything (new stage `DfuStage.CHECK`, `"check"`). A firmware update can't
  replace a bootloader, so `start_dfu()` refuses with `DfuError` at `check`
  an image built for another Mudra Ultimate bootloader layout (the 1.0.3
  two-slot one, the single-slot one, the 1.1.0 line's `mudra-loader-2`),
  an image for another product or radio (e.g. Wi-Fi on a BLE band), or a
  file that isn't a signed image. Mudra Pro and Ultimate 1.0.3 images and
  devices carry no marker and update as before.

### Fixed

- The macOS native libraries weren't built: GitHub retired the `macos-14`
  runner image the build used. The build now runs on `macos-latest` and
  still targets macOS 14 and later, as before.
- The native library didn't build with newer GCC (the Linux CI runner's):
  `json11.cpp` used `uint8_t` without `#include <cstdint>`, which older
  compilers pulled in through other headers.
- IMU data was scaled for the wrong range after a refused range change:
  `set_h_imu_acc`/`set_h_imu_gyr`/`set_f_imu_acc`/`set_f_imu_gyr` switched the
  SDK's g/dps scaling before sending the command, but the device refuses a
  range change while the IMU streams (`ERR_BUSY`) and keeps its old range, so
  e.g. a band at rest on 4 g read 4 g instead of 1 g after asking for 16 g.
  The scaling now follows the IMU status the device pushes once a change is
  applied.
- Mudra Connect: changing a sensor setting on the Config tab while that
  sensor streamed did nothing (the device refuses configuration while a
  sensor runs, and the refusal wasn't shown). The app now stops the stream,
  applies the setting and restarts it — both PPG streams for a PPG setting,
  since they share one chip. The charts keep their history.
- A CDC scan that ran while a device was connected over USB probed that
  device's ports again. The second open of its DATA port made the live
  reader fail ("multiple access on port?"), which looked like a USB drop
  and disconnected the device. Connected devices are now skipped.
- License/device info over USB on newer Mudra Ultimate firmware (1.0.4+ and
  the 1.1.0 line): its `DEVICE_INFO?` reply gained `lic_ver=` (and on 1.1.0
  `loader=`) fields, so the line no longer matched
  and `set_on_license_device_info_received` never fired over USB. Every extra
  `key=value` field is now accepted, and a 15-character serial is kept whole
  instead of being cut to 13.
- License/device info over BLE for Mudra Ultimate units with a
  15-character serial, and for unprovisioned units on newer firmware: the SDK only
  recognised a 29-byte reply (13-character serial), so a 31-byte one was
  taken for a ping reply and `set_on_license_device_info_received` never
  fired (Mudra Connect showed "License —"). Replies of 19 (`N/A`), 29 and 31
  bytes are now all decoded.
- `LICENSE ERROR persist` over USB (the token was valid but the device
  could not store it) is reported as `ERR_INTERNAL`, as BLE reports it.
- USB command replies that arrive late or in pieces (Mudra Ultimate's 1.1.0
  line runs commands on a work queue of its own): the SDK now reads each
  reply until its line is complete (up to 1 s) instead of taking whatever
  had arrived 0.1 s after sending, which could cut a reply in two.
  `apply_license()` over USB waits (up to 5 s) for the `LICENSE` reply,
  which that firmware sends only once the token is stored, so the
  `get_device_info()` that follows sees the new tier.
  `Mudra().send_cdc_command()` now returns the reply line and takes
  `until=`/`timeout=` for such replies.

### Documentation

- A package's `timestamp` is its **first** sample's on Mudra Pro and on
  Mudra Ultimate 1.0.4+ (the supported firmware), and its **last** sample's on
  older Ultimate firmware (up to 1.0.3, and the 1.1.0 line); `data_format.md`
  and `LSL.md` say so. The LSL bridge assumes the first sample. Mudra
  Connect's test-mode timing decoder already accepts either.
- Customer-facing release notes for every release (0.4.4 to 0.7.0), one page
  per version in `docs/release_notes/`. Each describes everything the
  version supports (devices and firmware, sensors, license tiers,
  transports, host platforms, functions), then its new features, bug fixes
  and breaking changes. They're on the docs site under **What's new**
  (current release, plus **History** with every version), and are the text
  of each GitHub release.

## [0.6.0] - 2026-11-08

### Added

- `pyproject.toml`: the SDK installs with `pip` straight from the repository —
  `pip install "mudra_sdk @ git+https://github.com/kavana-tech/Kavana-SDK.git@<tag-or-commit>"`,
  or `pip install -e .` from a clone. The native library ships as package
  data, `pylsl` is the `lsl` extra, and the version is read from
  `mudra_sdk.__version__`. The `sys.path` style of use (the example apps) is
  unchanged.
- Mudra Connect: the Packet Loss tab is now **Sensor Test**. Each sensor row
  has its ODR, loss badge and Start/Stop as before (Start runs the sensor in
  packet-loss test mode), and the tab adds a sample-timing view for Mudra
  Pro and Mudra Ultimate firmware whose test mode also puts each sample's
  device timestamp on channel 1. That view is decoded
  from the ordinary ready callbacks, with no SDK change: per-sensor
  `ts[n+1] − ts[n]` charted against the timestamp; jumps (an interval over a
  per-sensor threshold — set on Start from the chosen ODR, e.g. EMG 600 µs
  at 2000 Hz, IMU 800 µs at 1600 Hz, PPG 2800 µs at 400 Hz; editable — or
  any lost samples, each marked lost vs timing) on the charts and in a log; lost
  samples, all-time min/max and PC-vs-device clock drift per sensor; and CSV
  recording of every sample (`sensor, timestamp_us, delta_us, host_time_us,
  host_delta_us, drift_us, counter, lost_before`) plus `<name>_jumps.csv`.
  On standard firmware only the packet-loss half runs.
- Cloud upload of a recording session. `MudraServer.start_upload` opens the
  session; `upload_json_data` sends a connected device's PC-side JSON
  recording, and `upload_data` sends local files with an `input_info` dict
  (the connect app reads it from a selected `device.json`, which it doesn't
  upload, or else from the window's device). The connect app exposes this
  under PC Recording on each device window's Recording tab (**Start Server
  Session**, then **Upload Session** for the device's PC recording or
  **Upload Files…** for files from disk). See `docs/SENSORS.md` §6.
- `MudraServer.upload_recording_session_files()` (the multipart upload
  behind `upload_data`/`upload_json_data`) and the `RecordingSession*`
  request/response dataclasses, exported from `mudra_sdk.cloud`.

### Changed

- The SDK is now named **Kavana SDK**. The repo and docs site moved to
  https://kavana-tech.github.io/Kavana-SDK/, and the README, docs and
  site title use the new name. The Python package is still imported as
  `mudra_sdk` — no code changes are needed.
- Mudra Connect's PPG charts now show 5x as many samples (12.8 s at the
  default 25 Hz, 5 s at 100 Hz), so several heartbeats fit on screen.
- **Breaking:** `mudra_sdk.cloud.MudraServerClient` is renamed
  `MudraServer`, and its module `mudra_sdk/cloud/mudra_server_client.py` is
  now `mudra_sdk/cloud/mudra_server.py`. Import it as
  `from mudra_sdk.cloud import MudraServer`; the old name is not kept as an
  alias.
- The SDK now talks to the production Mudra cloud
  (`https://users.mudra-server.com/` and `https://data.mudra-server.com/`)
  instead of the dev servers: `mudra_sdk.cloud.api_config.BASE_URL` defaults
  to `USER_PRODUCTION_BASE_URL`. Accounts, tokens and uploaded recordings on
  the dev servers are not visible from production — sign in again.

### Removed

- **Breaking:** `MudraDevice.upload_recording()` (and
  `DataRecorder.upload_recording()`). Upload a PC recording with
  `MudraServer().start_upload(...)` and then
  `upload_json_data(session_id, input_info, device.get_json_recording())` —
  see `docs/SENSORS.md` §6.
- **Breaking:** the previous recording/video upload and download calls on
  the cloud client — `get_video_upload_urls_api_call`,
  `upload_video_file_multipart_api_call`,
  `complete_video_recording_api_call`, `abort_video_recording_api_call`,
  `upload_recording_with_video`, `upload_data_recorder`,
  `upload_data_recorder_to_mongodb`, `download_recording_api_call` and
  `get_download_video_url` — and the `mudra_sdk.cloud` dataclasses
  `UploadVideoRequest`, `VideoUploadResponse`,
  `CompleteVideoRecordingRequest`, `DownloadRecordingRequest` and
  `DownloadRecordingResponse`.

### Fixed

- Mudra Connect's Explorer charts no longer flicker or stall while PPG is
  streaming. The PPG charts' Y axis now rescales only when the signal leaves
  the current range or shrinks well inside it, and a rescale redraws only that
  chart instead of the whole figure.

## [0.5.1] - 2026-10-13

### Changed

- Supported Mudra Ultimate firmware is now **1.0.3.9** — see [Firmware compatibility](docs/supported_devices.md#firmware-compatibility).
- The Mudra Connect example app (`examples/connect_app.py`) now connects to
  any number of devices at once and opens a separate window for each one,
  with its own sensor charts, config, recording, ping, packet-loss, command
  and firmware-update tabs. The main window keeps scanning, sign-in and the
  device list. Closing a device's window disconnects that device.
- `set_emg_test_mode`, `set_h_imu_test_mode`, `set_f_imu_test_mode`,
  `set_ppg_h_test_mode` and `set_ppg_f_test_mode` moved from `MudraPro` to
  `MudraDevice`, so they work on **Mudra Ultimate** too. Ultimate needs
  firmware newer than 1.0.3.8 for them. See
  [SENSORS.md §4](docs/SENSORS.md#4-packet-loss-test-mode).
- Mudra Connect's Packet Loss tab now runs on Mudra Ultimate the same way as
  on Pro, and offers each device's own EMG rates (Ultimate: 500–4000 Hz).
- Mudra Connect's window titles (main window and each device window) now
  show the SDK version, e.g. `Mudra Pro — Signal Explorer — SDK v0.5.1`.

### Documentation

- CDC test mode starts and stops the sensor, the same as BLE. The guide
  said it didn't.

## [0.5.0] - 2026-10-12

### Changed

- Supported Mudra Ultimate firmware is now **1.0.3.8** — see [Firmware compatibility](docs/supported_devices.md#firmware-compatibility).
- Supported Mudra Pro firmware is now **2.0.2.6** — see [Firmware compatibility](docs/supported_devices.md#firmware-compatibility).
- **Breaking: PPG is now two sensors, `PPG_H` (hand) and `PPG_F` (finger /
  ring)**, mirroring the hand/finger IMU split. Each has its own stream,
  status, enable/disable and per-channel settings, and always carries 2
  channels (`ch0`, `ch1`); `PPG_F` needs the ring connected. Needs firmware
  with the matching PPG_H/PPG_F protocol — the wire format changed (new
  `0xA0` PPG_F data section, 2-channel PPG samples, `PPG_H_*`/`PPG_F_*` USB
  commands) and older firmware won't work with this SDK. Every `*ppg*` API
  was replaced, with no aliases:
  - `set_on_ppg_ready` → `set_on_ppg_h_ready` / `set_on_ppg_f_ready`;
    `set_on_ppg_status_received` → `set_on_ppg_h_status_received` /
    `set_on_ppg_f_status_received`; `get_ppg_status` / `get_ppg_status_info`
    → `get_ppg_h_status` / `get_ppg_h_status_info` and the `_f_` pair.
  - Config: `set_ppg_odr`, `set_ppg_dec`, `set_ppg_led`, `set_ppg_tia`,
    `set_ppg_prpct`, `set_ppg_src`, their `get_*` twins and `ppg_clear()` →
    `set_ppg_h_odr` … `ppg_h_clear()` and `set_ppg_f_odr` … `ppg_f_clear()`.
    ODR, decimation and PRPCT are shared by both sensors (setting one
    through either changes both). LED/TIA/SRC take the sensor's own channel,
    0 or 1 — any other `ch` raises `ValueError`.
  - Packet loss: `get_ppg_packet_loss_stats`, `get_ppg_packet_loss_rate_hz`,
    `reset_ppg_packet_loss_window`, `sample_ppg_packet_loss` → `_ppg_h_` /
    `_ppg_f_` versions. Mudra Pro: `set_ppg_test_mode` →
    `set_ppg_h_test_mode` / `set_ppg_f_test_mode`.
  - Enums: `SensorTypes.PPG` / `BtCmdId.PPG` → `PPG_H` / `PPG_F`;
    `FirmwareDataType.ppg` → `ppgH` / `ppgF`;
    `FirmwareCallbacks.PPG_STATUS` → `PPG_H_STATUS` / `PPG_F_STATUS`;
    `RecordingDataType.ppg1`…`ppg4`/`ppgTS` → `ppgH1`, `ppgH2`, `ppgHTS`,
    `ppgF1`, `ppgF2`, `ppgFTS`; `PpgStatus.channel_count` and the
    `PPGChannelCount` enum are gone (every PPG sensor is 2 channels; with no
    ring, `get_ppg_f_status()` gets `ERR_STATE` like F_IMU's); `BtCmdPPG` → `BtCmdPPGH` /
    `BtCmdPPGF`; the `ProFirmwareCommand` / `UltimateFirmwareCommand` PPG
    members are now `ppgH*` / `ppgF*` (and `enablePpgH` / `enablePpgF`).
  - PC-side JSON recordings have `ppg_h` and `ppg_f` sections instead of
    `ppg`.
  - LSL: the `ppg` stream is replaced by `ppg_h` (`…-PPG_H`) and `ppg_f`
    (`…-PPG_F`), 2 channels each; `metadata.PPG` → `metadata.PPG_H` /
    `metadata.PPG_F`. The bridge skips `ppg_f` when no ring is connected.
- **Breaking: `set_storage_record()` takes a fifth sensor flag**:
  `set_storage_record(emg, ppg_h, imu_h, imu_f, ppg_f, *, file_num=…, …)`.
  Everything after the flags is now keyword-only, and a flag that isn't a
  bool raises `TypeError`, so an old call that passed `file_num`
  positionally fails instead of silently recording the wrong sensors.
  `RecordStatus` has `ppg_h` and `ppg_f` in place of `ppg`.
- Mudra Connect: PPG_F with no ring no longer reads as a red OFF — like F_IMU,
  it has no status then, so its indicator stays at a neutral "—". The PPG tabs keep
  their shared ODR in sync, pick the channel from a 0/1 list, default SRC to
  each sensor's own optics (PPG_F: LED 5 / PD 4), and say which settings
  are shared.

### Fixed

- Mudra Connect renders the same on Windows, macOS and Linux. Columns were
  fixed pixel widths while fonts weren't (Windows-only font names, and Linux
  desktop scaling enlarging text but nothing else), so on many machines the
  Connect button, the sensor Disable buttons and the Sensor Config tabs were
  cut off or squashed. Fonts, spacing and charts now follow the display's
  scale (override with `MUDRA_UI_SCALE`), side columns start at their
  content's width and can be dragged wider, device rows put Connect on its
  own line, and status/data rates moved to a bottom status bar. The mouse
  wheel now scrolls any panel under the pointer on all three OSes, and no
  longer changes a dropdown's value (which sent a command) while scrolling.
- Mudra Connect: a failed config command or stream toggle now shows its
  error in the status bar instead of raising `NameError` on the UI thread.
- Mudra Connect: the Packet Loss chart no longer smears every past spike into
  a solid band with a black box over the legend. It kept its first-draw size
  and background after the window (or display scale) changed, so each refresh
  only wiped a small corner of the plot.

### Documentation

- The README and the docs site now carry the **Kavana** logo instead of the
  Mudra one (README: wordmark with the "Neural Intent Data" tagline; docs
  sidebar: wordmark only; favicon: the K mark). Both have light and dark
  variants.
- Corrected connect readiness: `await device.connect()` returning is the
  point where the device is ready for sensor commands;
  `on_mudra_device_connected` fires earlier, when the link opens; and
  `connect()` doesn't raise on failure (check `Mudra().is_connected()`).
- License and user-ID provisioning is automatic on every connect while
  signed in — sign in before connecting.
- Cloud tokens are stored on disk (`~/.mudra_sdk/auth_storage.json`) and
  survive restarts and `auth.logout()`.
- The native library is required for any device work, not just data
  parsing; only cloud calls work without it.
- Callbacks must be plain `def` functions — an `async def` callback never
  runs.
- Windows: only 64-bit (x64) is supported.

## [0.4.8] - 2026-09-30

### Changed

- Supported Mudra Ultimate firmware is now **1.0.3.7** — see [Firmware compatibility](docs/supported_devices.md#firmware-compatibility).

### Added

- **Lab Streaming Layer publishing** (`mudra_sdk.lsl`, guide:
  `docs/LSL.md`). `MudraLslBridge` publishes a connected Mudra Pro or Mudra
  Ultimate device (BLE or USB) as one LSL stream per sensor —
  `MudraPro-<device_id>-EMG` / `-IMU_HAND` / `-IMU_RING` / `-PPG`
  (`MudraUltimate-…` on Ultimate), named like the Mudra Pro C++ SDK's LSL
  streams. Each stream's sample rate and channel count come from the
  device's status (3- or 8-channel EMG, 1–4 PPG channels), with channel
  labels and units and a stable `source_id`. Timestamps come from the
  device's own clock, converted to LSL time by `DeviceClockMapper`. The
  bridge turns on the sensors it publishes and turns them off on `stop()`.
  `pylsl` is
  an optional dependency (`pip install pylsl`); importing the package
  doesn't need it.
- `examples/lsl_app.py`: a headless command-line streamer — finds an
  already-connected or advertising device (BLE or USB), optionally signs in
  and changes sensor ODRs, then publishes the sensors to LSL until stopped.

- `supported_firmware.json`: the supported firmware version per model, in
  machine-readable form.

### Documentation

- `docs/data_format.md`: a package's `timestamp` is its **first** sample's
  device time, not its last (measured on Mudra Pro fw 2.0.2.0 and Mudra
  Ultimate fw 1.0.3.0).

- `docs/supported_devices.md`: new "Firmware compatibility" section — the
  firmware this SDK release supports: Mudra Pro 2.0.2.5 and Mudra Ultimate
  1.0.3.6. Also notes that Mudra Pro firmware has no finger IMU. Summarized
  in the README, `AGENTS.md` and `docs/installation.md`.

## [0.4.6] - 2026-09-28

### Changed

- The SDK got its own name (now **Kavana SDK**). The docs site moved to
  https://kavana-tech.github.io/Kavana-SDK/, and the README, docs and
  site title use the new name. The Python package is still imported as
  `mudra_sdk` — no code changes are needed.

## [0.4.5] - 2026-09-27

### Fixed

- A CDC (USB) device now fires `on_mudra_device_disconnected` when its USB
  link drops — cable unplugged or device rebooted — whether it was already
  connected or still connecting. Previously the drop went unreported and
  the device stayed marked as connected. A detach while the ports are
  still opening fires `on_mudra_device_connection_failed` followed by
  `on_mudra_device_disconnected`.
- Reconnecting over BLE after an unexpected disconnect (e.g. the device
  was powered off) works again on Windows. The dropped connection's GATT
  service handles were never released, so every later connection in the
  same process lost access to the Mudra service and failed with
  "Characteristic ... fff1 was not found" until the app was restarted.

### Documentation

- `docs/SENSORS.md`: turning off the sensors an app enabled is the app's
  responsibility — disconnecting or closing the app doesn't turn them off.

## [0.4.4] - 2026-09-27

Initial release.
