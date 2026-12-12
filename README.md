# Buds Focus

Hands-free multi-monitor keyboard focus switcher powered by Samsung Galaxy Buds 3 Pro live head-orientation telemetry on Windows.

## Features
- **Head-turn focus switching:** Look at your left monitor or main monitor to switch keyboard focus automatically without touching the mouse (auto-switches to 1-screen split test mode when only one monitor is connected).
- **Quick window throw:** Hold `Left Shift` alone and flick your head left or right to throw the active window to the other screen.
- **Auto-drift & Away/Welcome-Back recovery:** Gently cancels gyro drift while typing/clicking, pauses when you tilt away >40°, and snap-recenters automatically when you return.
- **Slouch guard:** Plays a soft chime if your neck stays pitched down past 25° for 3 minutes.
- **Wear detection:** Automatically pauses switching when you pull an earbud out.
- **System tray mode:** Hides into a live color-coded tray icon (blue = Main, purple = Left, amber = Paused).

## Requirements
- Windows 10/11 with Python 3.11+ (zero external Python packages required)
- Samsung Galaxy Buds 3 Pro paired over Bluetooth (`Seamless earbud connection` recommended)

## Run
```powershell
pythonw buds_focus.py
```

## Hotkeys
- `Ctrl + Alt + 1` — Set Main screen angle
- `Ctrl + Alt + 2` — Set Left screen angle
- `Ctrl + Alt + R` — Recenter Main (or 1-key quick calibrate using saved screen gap)
- `Ctrl + Alt + P` — Pause / Resume
- `Ctrl + Alt + Space` — Switch screens without Buds
- Hold `Left Shift` + quick head flick — Throw active window to the other screen
