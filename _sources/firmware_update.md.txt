# Firmware update

Both models update their firmware over **USB** with a signed firmware image.
This page explains the whole process from the device's side: what happens at
each step, what the status LED shows, and what an interruption — an unplugged
cable, a closed app, a flat battery — leaves behind and how to recover from it.
For the API (`start_dfu()`, its stages and errors), see
[Connection guide §6](CONNECTION.md#6-firmware-update-dfu-usb-only). In the
Mudra Connect app, use the device window's firmware update tab.

The LED previews on this page replay the firmware's timing; their colours
approximate the LED and aren't photographs. Every LED state is on the
[Status LED](status_led.md) page.

## Before you start

- **Use the image for your model**, `app_flpr.signed.bin` for Mudra Ultimate.
  The SDK checks the image against the device before anything is written (see
  [The image check](#the-image-check)), so a wrong file is refused, not
  installed.
- **Connect over USB.** There is no firmware update over Bluetooth or Wi-Fi.
- **Stop streaming and turn the sensors off** first.
- **Charge the battery**, or keep the device on the charger.
- **Update one Mudra Ultimate at a time.** While it updates, it shows up as a
  different USB device, and the SDK can't tell two of those apart.

## Mudra Ultimate: how an update works

Mudra Ultimate (firmware 1.0.4 and later, 1.1.0.0 included) keeps **one** copy
of its firmware. The running firmware can't receive an image, so an update goes
through the band's **recovery mode** (see [below](#recovery-mode)), which
writes the new image straight over the old one.

<img src="_static/led_renders/ultimate/dfu_storyboard.svg" width="100%" alt="Firmware update LED sequence: constant purple when the update is accepted, glowing purple while waiting in recovery mode, constant purple while the image is written, then the white start-up fade of the new firmware">

| Step | What happens | `on_stage` | LED |
|:---:|---|---|---|
| 1 | The SDK checks the image against the band. Nothing is written yet | `check` | unchanged |
| 2 | The band accepts the update and restarts into recovery mode. It drops off USB, so your app sees it disconnect | `recovery` | <img src="_static/led_renders/ultimate/dfu.svg" width="36" style="min-width:36px" alt="constant purple"> constant purple |
| 3 | The band comes back as a single USB device, **Mudra Ultimate Recovery**, and waits. The SDK finds it (it waits up to 30 s) | `recovery` | <img src="_static/led_renders/ultimate/loader_waiting.svg" width="36" style="min-width:36px" alt="glowing purple"> glowing purple |
| 4 | The SDK uploads the image. It is written over the old firmware as it arrives | `upload` | <img src="_static/led_renders/ultimate/loader_writing.svg" width="36" style="min-width:36px" alt="constant purple"> constant purple |
| 5 | The SDK restarts the band. The bootloader checks the new image and starts it | `reset`, `done` | <img src="_static/led_renders/ultimate/startup.svg" width="36" style="min-width:36px" alt="white fade"> white start-up fade, then the usual states |

There is no "update finished" message from the band. Reconnect after step 5
and read the firmware version to confirm the new version is running.

Steps 4 and 5 are the window that matters: from the first part of the image
written until the update completes, the old firmware is gone and the new one
isn't complete. What protects the band in that window is recovery mode.

## What the LED shows

The LED is purple for as long as the band's firmware isn't running:

| Look | Meaning |
|:---:|---|
| <img src="_static/led_renders/ultimate/dfu.svg" width="44" style="min-width:44px" alt="constant purple"> | **Constant purple, for a moment, then the band drops off USB**: the update was accepted and the band is restarting into recovery mode |
| <img src="_static/led_renders/ultimate/loader_waiting.svg" width="44" style="min-width:44px" alt="glowing purple"> | **Glowing purple**: recovery mode, waiting for an image |
| <img src="_static/led_renders/ultimate/loader_writing.svg" width="44" style="min-width:44px" alt="constant purple"> | **Constant purple, in recovery mode**: an image is being written. If no data arrives for 3 s, the LED goes back to glowing |
| <img src="_static/led_renders/ultimate/startup.svg" width="44" style="min-width:44px" alt="white fade"> | **White fade**: the new firmware is starting |

## Recovery mode

Recovery mode is the band's bootloader running on its own, without the
firmware. In recovery mode the band:

- shows up on USB as **Mudra Ultimate Recovery** (USB ID `1915:8523`), not as a
  Mudra Ultimate. It can't be scanned, connected to or streamed from, and
  `Mudra.recovery_ports()` lists it;
- glows purple;
- accepts only a firmware image.

It is entered in two ways:

- **By an update** (step 2). This lasts for one start-up only: if the band
  restarts before any of the image was written, it starts its old firmware
  again.
- **By itself**, whenever the band starts without a complete, valid firmware —
  for example after an interrupted upload. Then it comes back on every
  start-up, until an update completes.

Because an update never touches the bootloader, recovery mode is always there
to receive the image again.

## If the update is interrupted

Wherever the update stops, the band is left either on its old firmware or in
recovery mode, waiting for the update to be run again:

<img src="_static/led_renders/ultimate/dfu_interrupted.svg" width="100%" alt="Interrupted update: constant purple while writing, still constant for 3 s after the cable is pulled, then glowing purple in recovery mode until the update is run again">

| Interrupted during… | The band is left | LED | What to do |
|---|---|---|---|
| step 1, the check | on its old firmware, unchanged | unchanged | nothing — run the update again when ready |
| steps 2–3, before the upload starts | in recovery mode, **old firmware intact** | glowing purple | reconnect and run the update. If the band restarts first, it simply starts its old firmware |
| step 4, the upload | in recovery mode, old firmware **partly overwritten — no running firmware** | constant for 3 s, then glowing purple | reconnect and run the update again (see [Resuming](#resuming-an-interrupted-update)). Until then the band returns to recovery mode on every start-up |
| step 5, after the upload | in recovery mode, **new image complete** | glowing purple | run the update again. If the band restarts first, it starts the new firmware |

"Interrupted" means anything that stops the upload: the USB cable pulled, the
computer going to sleep, the app closed or crashing. All of them look the same
to the band. If the **battery runs flat** in recovery mode, the band switches
off; once charged, it starts the old firmware if the upload hadn't begun, and
returns to recovery mode otherwise.

## Resuming an interrupted update

A band in recovery mode has no firmware to connect to, so the update is sent
to its recovery port directly:

- **In code:** `device.start_dfu(path)` on the same device finds the recovery
  port by itself when the band's normal port is gone, or call
  `Mudra().start_recovery_dfu(path)`; `Mudra.recovery_ports()` tells you
  whether a band is waiting. See
  [Connection guide §6](CONNECTION.md#6-firmware-update-dfu-usb-only).
- **In Mudra Connect:** a USB scan shows a **Mudra Ultimate Recovery** card
  with an Update Firmware button, even after the device window was closed or
  the app restarted.

The upload starts from the beginning and, once complete, the band starts the
new firmware as in a normal update.

## Things to know

- **The recovery port may not come back after a replug.** If you unplug and
  replug the cable while the band is in recovery mode and no recovery port
  appears, the band has to restart before its recovery mode shows up on USB
  again.
- **Recovery mode uses the battery.** Don't leave a band there: finish the
  update, or keep it on the charger.
- **Only one band in recovery mode at a time** per computer.
- **A Mudra Ultimate on firmware 1.0.3 or older** has a different bootloader,
  and an update never replaces the bootloader: it can't take 1.0.4 or later
  over USB and needs factory programming once — please
  [contact us](https://www.kavana.tech/#contact). The SDK refuses that update
  before anything is written.

## Mudra Pro

Mudra Pro keeps a second copy of its firmware, so it updates while its firmware
is running:

| Step | What happens | `on_stage` |
|:---:|---|---|
| 1 | The SDK checks the image | `check` |
| 2 | The image is uploaded next to the running firmware; the LED pulses purple (`DFU_ACTIVE`) | `upload` |
| 3 | The new image is marked to be installed | `mark` |
| 4 | The SDK restarts the device; the bootloader installs and starts the new image | `reset`, `done` |

The running firmware stays in place until the new image is complete and
marked, so an interrupted upload leaves the device on its current firmware:
run the update again. As on Mudra Ultimate, reconnect afterwards and read the
firmware version to confirm it.

## The image check

Before anything is written, the SDK reads the image's signed marker and asks
the device which bootloader it has. It stops with a `DfuError` at stage
`check`, with the reason in `.message`, when the image doesn't fit:

- a Mudra Ultimate single-slot image (1.0.4 and later) for a device with the
  older two-slot bootloader (Mudra Ultimate 1.0.3, Mudra Pro);
- any other image for a Mudra Ultimate with the single-slot bootloader;
- a file that isn't a signed firmware image.

Nothing is sent to the device in these cases, and it keeps running its
current firmware.

If an update fails in some other way, see
[Troubleshooting](troubleshooting.md#firmware-update-start_dfu-fails).
