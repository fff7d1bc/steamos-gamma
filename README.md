# steamos-gamma

`steamos-gamma` is a standalone gamma slider for SteamOS Game Mode. **You don't need Decky Loader or root access to install or use it.**

Hold **Quick Access (⋯)** and move the **left stick** left to darken a game or right to lift its shadows. Moving the stick up or down still adjusts **screen brightness** with the Steam Deck's built-in controls or **volume** with a Steam Controller.

![BioShock 2 on Steam Deck OLED with the Gamma slider at 1.50, revealing more detail along the left wall](docs/gamma-1.50.png)

![The same scene with the Gamma slider at the default 1.00, with the left wall in deeper shadow](docs/gamma-1.00.png)

## What it is and how it came to be

I'm a low-vision gamer, and I usually need more contrast than most people. In some games it's so dark I can barely see where I'm going. In others, everything's so bright and washed out that it all blends together.

SteamOS doesn't have a gamma slider in Game Mode. I [asked for one back in 2023](https://github.com/ValveSoftware/SteamOS/issues/972) and never heard back from Valve, so I figured I'd have a go at adding one myself.

## Install

Tested with the Steam Deck OLED's built-in controls and with a Steam Controller paired to its Puck. Third-party controllers, including Xbox One gamepads, are untested and currently unsupported.

The installer uses SteamOS's built-in copies of Git and Python. Everything runs under your normal user account, without `sudo`, Homebrew or extra Python packages.

By default, the helper temporarily adjusts Steam's global shortcuts to keep the guide and side menu closed. **Your per-game controller layouts stay untouched.** To leave all Steam files alone, add `--passive` after `install`.

In Desktop Mode, open **Konsole** and paste this block.

```sh
src=$(mktemp -d) &&
  /usr/bin/git clone --depth 1 https://github.com/fff7d1bc/steamos-gamma "$src" &&
  "$src/manage.py" install
```

Return to Game Mode. The shortcut starts automatically.

## Use

1. Center the left stick, hold Quick Access and move sideways before Steam's shortcut guide appears.
2. Flick for one step or hold to repeat. To switch from gamma to brightness or volume, keep holding Quick Access, let the stick return to center, then move it up or down.
3. Release Quick Access when done. The bar disappears after three seconds.

Gamma ranges from **0.50 to 2.00** in steps of **0.05**. At **1.00** the image is neutral. Higher values brighten midtones. Lower values darken them. Black and white stay fixed.

The adjustment applies to the whole Game Mode session, including when you switch games. It survives controller reconnections and sleep in the same session. A reboot or a trip to Desktop Mode and back starts fresh at **1.00**.

### Optional keyboard shortcuts

Add `--keyboard` after `install` to use a keyboard alongside your controller. In Game Mode, hold either **Super (Windows)** key and tap **←** to darken or **→** to brighten. Each tap moves the slider one step. Holding an arrow won't repeat. This works even when the controller is asleep.

Release other keys first. On some Gamescope builds, releasing a movement key like **W** while holding the shortcut can leave the game thinking it's still pressed. Tap the affected key again to clear it.

## Update or uninstall

To update, repeat the install steps with your preferred flags. To change options offline, run `~/.local/bin/steamos-gamma install` with the new flags. Running it without flags restores the defaults.

Both `install` and `trial` accept these options.

| Option | Effect |
| --- | --- |
| `--passive` | Keep Quick Access + left stick without changing Steam files. Steam's menus may appear. |
| `--grips` | Hold L5 and press R4 to brighten or R5 to darken. Leaves Steam files untouched. |
| `--keyboard` | Add Super + Left/Right to any controller mode. |
| `--no-hud` | Hide the bar with any control scheme. |

In Game Mode, installation checks Wayland support and restarts the user service. Add `--next-session` to leave the current session alone, especially if an older gamma setting is active. Desktop Mode installs always wait for the next Game Mode session.

To stop the service, restore its changes and remove it, run the installed command. This works offline from Desktop Mode.

```sh
~/.local/bin/steamos-gamma uninstall
```

## Other commands

Use `~/.local/bin/steamos-gamma` or `/usr/bin/python3 -ISB steamos-gamma.pyz` with any of these commands.

| Command | Purpose |
| --- | --- |
| `status` | Check the service and Python environment. In Game Mode, also check the controller and Gamescope. |
| `demo` | Preview the bar for three seconds without changing gamma. |
| `reset` | Clear the current adjustment and keep the shortcut available. |
| `trial` | Try live gamma for two minutes without installing. Ctrl+C restores the previous adjustment early. |
| `restore-chord` | Recover a saved Steam layout after an interrupted trial while the helper is stopped. |

Run `demo`, `reset` and `trial` in Game Mode. A trial cannot run alongside the installed service. It accepts `--seconds` to set the duration and `--trace` to log stick direction, gamma and backlight changes. For service logs, use `journalctl --user -u steamos-gamma.service -b`.

## How it works

The helper reads a controller Steam already has open and draws a click-through overlay. It never writes to the backlight or injects code into Steam.

With `--keyboard`, the helper registers just the two shortcuts through Gamescope's Wayland `gamescope_action_binding_manager`. It never opens keyboard devices. If the interface is unavailable, the controller still works. Run `status` in Game Mode to check support.

By default, the helper assigns empty actions to the two horizontal directions of the left stick in Steam's stock `chord_neptune.vdf` or `chord_triton.vdf`. It saves the original alongside the file and restores it when the controller disconnects, Steam exits or the helper stops. If the directions are already assigned or the layout is unfamiliar, gamma still works in passive mode. The helper preserves any replacement from a Steam update.

**Gamma uses Gamescope's Wayland look interface** (`gamescope_control` v5 or newer with look support). Look for `Wayland file descriptors` in `status`. There is no filename-based fallback. The overlay uses Xwayland, and `xprop` handles display discovery, color checks and a private session marker.

The curve applies `1 / gamma` as an exponent to each RGB channel of **SDR content**, including SDR on an HDR display. Native HDR games use a separate color path. Color temperature, vibrance and Night Mode remain active.

Use this on stock SteamOS without other custom color tools. Gamescope replaces both custom color tables and cannot report another Wayland client's table. This helper supplies an SDR table and leaves the HDR slot empty. Use `reset` to release the table entirely.

The installer writes a self-contained Python archive to `~/.local/bin/steamos-gamma` and enables `~/.config/systemd/user/steamos-gamma.service` under `gamescope-session.target`. Curves are cached on demand under `$XDG_RUNTIME_DIR/steamos-gamma/`.

The command and service use isolated `/usr/bin/python3` with `PATH=/bin:/usr/bin:/sbin:/usr/sbin`. The global flag `--keep-path` preserves your path for one invocation only. The service always uses system paths.

## Development

`make build` produces `build/steamos-gamma.pyz` and its SHA-256 checksum. Use `make test` with Python 3.11 or newer. On SteamOS you can run both directly without Make.

```sh
/usr/bin/python3 -ISB steamos_gamma/release.py
/usr/bin/python3 -ISB -m unittest discover -s tests -t . -b
```

To install offline, copy `steamos-gamma.pyz` to the device and run `/usr/bin/python3 -ISB steamos-gamma.pyz install` from its directory.

To try a build on a device already in Game Mode, copy the archive and run it there.

```sh
scp build/steamos-gamma.pyz deck@steamdeck.local:
ssh -t deck@steamdeck.local '/usr/bin/python3 -ISB ~/steamos-gamma.pyz trial'
```

`/usr/bin/python3 -ISB tests/integration/gamescope.py` runs the packaged app in a private headless Gamescope session. It checks rendered colors, open file counts and recovery after interrupted trials.

[BSD 3-Clause License](LICENSE)
