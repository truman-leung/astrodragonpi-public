# OnStepX reference notes for this platform

Reviewed against upstream `hjd1964/OnStepX` `main` at commit `826cb9f6119106bc4ef9ae67fadc97d1df5444df` (2026-10-12). Upstream source does not identify the firmware actually flashed on the FYSETC E4; re-check if the installed version differs.

## How tracking speed is produced
- `AXIS1_STEPS_PER_DEGREE` is the only Axis1 scale. `AXIS1_COUNTS_PER_DEGREE` defaults to it (`src/Config.defaults.h:232`). The config comment's formula is `steps/degree = motor_steps × microsteps × overall_reduction / 360`; "overall reduction" includes the rod-to-platform ratio.
- Tracking frequency = sidereal rate × steps per measure (`src/telescope/mount/Mount.cpp:397`, `src/lib/axis/Axis.cpp:694`). Sidereal ratio is `1.002737909350795` (`src/lib/Constants.h:183`). There is no separate tracking-speed multiplier: changing steps/degree changes tracking speed **and** angular scale (goto/slew distances) together.
- With `TRACK_COMPENSATION_DEFAULT OFF`, tracking is plain sidereal; no refraction or model compensation.

## Which steps/degree is active
- Axis settings (steps/degree, limits, driver parameters) can come from `Config.h` or from runtime NV (EEPROM) storage (`src/lib/axis/Axis.cpp:100-160`).
- Default on first boot is Config.h (`revert = {true, …}`, `Axis.cpp:9`).
- `:SXAC,0#` switches to NV settings; `:SXAC,1#` returns to Config.h; `:SXA1,R#` reverts Axis1 on next boot (`src/lib/axis/Axis.command.cpp:125-165`). While NV settings are enabled, editing and reflashing `Config.h` axis values has no effect.
- Readback of NV axis values (`:GXA1,1#`) only works while NV settings are enabled; it returns an error while using Config.h (`Axis.command.cpp:35`).

## Microstepping on the TMC2209 / FYSETC E4
- OnStepX sets TMC2209 microsteps over UART: `mstep_reg_select(true)` then `microsteps(n)` (`src/lib/axis/motor/stepDir/tmc/tmcStepper/tmc2209/Tmc2209.cpp:84-121`). Tracking uses `AXIS1_DRIVER_MICROSTEPS` (8); slews switch to `AXIS1_DRIVER_MICROSTEPS_GOTO` (2) and OnStepX divides the step rate to compensate (`src/lib/axis/motor/stepDir/StepDir.cpp:235-315`).
- These UART writes are not read back. Driver presence is checked only if `MOTOR_DRIVER_DETECT` is defined (`Tmc2209.cpp:103-109`).
- E4 pinmap: one hardware UART to all drivers. With `SERIAL_A` enabled (it is, 115200), TMC TX is GPIO15 (Z-MIN) and RX GPIO0; Axis1 is UART address 1 (`src/pinmaps/Pins.FYSETC_E4.h:17-36`). The E4 pinmap is labelled experimental (`src/Constants.h:10`).
- [VERIFIED 2026-10-16 from FYSETC's E4 V1.0 schematic, `hardware/E4 V1.0.zip` → `Trinamic driver.SchDoc` in github.com/FYSETC/FYSETC-E4, net-traced] The E4 hard-wires each TMC2209's MS1/MS2 pins, which set both the UART address and the standalone (UART-fallback) microstepping:

  | Socket | Driver | MS1 | MS2 | UART address | Fallback microsteps | OnStepX axis |
  |---|---|---|---|---|---|---|
  | X | U7 | 3.3 V | GND | 1 | 1/32 | Axis1 |
  | Y | U9 | 3.3 V | 3.3 V | 3 | 1/16 | Axis2 |
  | Z | U6 | GND | GND | 0 | 1/8 | Axis3 |
  | E0 | U8 | GND | 3.3 V | 2 | 1/64 | Axis4 |

  This matches OnStepX's `SERIAL_TMC_ADDRESS_MAP` in `Pins.FYSETC_E4.h` (Axis1→1, Axis2→3, Axis3→0, Axis4→2). TMC2209 table (MS2,MS1): GND,GND 1/8; GND,VIO 1/32; VIO,GND 1/64; VIO,VIO 1/16 (Watterott TMC2209 pinconfig).
- [INFERENCE] If UART configuration fails, Axis1 runs at 1/32 instead of the configured 1/8: tracking 4× slower than Config.h implies, and goto microstep switching (to 1/2) ineffective. The 2026-10-15 indoor run measured a coupler period of 10.92 min vs 2.72 min predicted at 8 µsteps (= the 32-µstep figure), consistent with this but not proof; an active NV steps/deg of ~58,000 at 8 µsteps would give the same period. Separators: OnStepX Axis1 driver status (comms error?), or a commanded 2° slew moving ~4.6 mm of strip (stuck at 1/32) vs ~18 mm (UART working, ~58k active).

## Manual moves (app direction buttons)
Checked 2026-10-18 against upstream `main` `b0f18a29a8f52d4e3aa0bcb99b00f27d5dda1314`.
- `:Mw#`/`:Me#` start Axis1 at the current guide rate with a time limit of `GUIDE_TIME_LIMIT`×1000 ms (`src/telescope/mount/guide/Guide.command.cpp:53-62`); the guide task stops the move when it expires, even if the button is still held (`Guide.cpp:59`, `:445`). Config.h has `GUIDE_TIME_LIMIT 10`, so **one press moves for at most 10 s**. The limit is a safety stop against runaway after a lost connection.
- The guide rate resets to 20× sidereal at every boot (`Guide.cpp:35`). Above 2×, the move runs at rate ± tracking rate (`Guide.cpp:76`), i.e. 21× forward / 19× reverse.
- Microstep mode switching only starts above 2 × `TRACK_BACKLASH_RATE` (`StepDir.cpp:289`), i.e. 40× here, so a 20× move uses the tracking microsteps and keeps the tracking scale whatever the UART state.
- 4×–48× selections are capped at half the goto rate (`Guide.cpp:244`): 24× at `SLEW_RATE_BASE_DESIRED 0.2`. Only "max" (48×, `Guide.cpp:263`) is faster and crosses the mode-switch threshold.
- [COMPUTED 2026-10-18 from plate-solved rotations, `validation/2026-10-17_platesolve_redo/press_duration.json`; assumes 20× rate and platform speed 1.26–1.39×] The 2026-10-17 slews imply 2.5–3.9 s moves on the first attempt and 8.9–10.0 s on the redo, where the user reports holding about as long as advised (8–10× longer). That matches the 10 s cut. One full press ≈ 1.1° of platform rotation ≈ 8 mm of strip [INFERENCE: C4 lever].
- [MEASURED 2026-10-23, bench test, motor unloaded] Pulse guiding PHD2 → INDI `LX200 OnStep` (serial `/dev/cu.usbserial-1140`, 115200, "Use Pulse Cmd" On) works. Two East 5000 ms pulses moved the controller's reported RA by +5.0 s and two West pulses by −5.0 s, i.e. **0.50× sidereal**, matching the OnStepX default pulse rate (`GR_HALF`, `Guide.h`). An INDI session left over from before an E4 power cycle showed frozen time/RA and silently dropped pulses; disconnect/reconnect fixed it.

## Practical rules
- Calibrate tracking only from measured star drift: new steps/degree = current active value × required speed factor. Do not apply a second rate multiplier.
- After changing steps/degree, confirm which source (Config.h or NV) is active, then verify with a star run.
- Source config is not runtime readback; record the source of any value claimed as active.
