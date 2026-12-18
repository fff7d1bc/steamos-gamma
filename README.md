# steamos-gamma

`steamos-gamma` is a standalone gamma slider for SteamOS Game Mode. **You don't need Decky Loader or root access to install or use it.**

Hold **Quick Access (⋯)** and move the **left stick** right to bring out detail in the shadows, or left to darken the picture.

Here's the same scene from BioShock 2 on a Steam Deck OLED, first at **1.50** and then at the default **1.00**.

![BioShock 2 on Steam Deck OLED with the Gamma slider at 1.50, revealing more detail along the left wall](docs/gamma-1.50.png)

![The same scene with the Gamma slider at the default 1.00, with the left wall in deeper shadow](docs/gamma-1.00.png)

## What it is and how it came to be

I'm a low-vision gamer, and I usually need more contrast than most people. In some games it's so dark I can barely see where I'm going. In others, everything's so bright and washed out that it all blends together.

SteamOS doesn't have a gamma slider in Game Mode. I [asked for one back in 2023](https://github.com/ValveSoftware/SteamOS/issues/972) and never heard back from Valve, so I figured I'd have a go at adding one myself.

## Install

I've tested the Steam Deck OLED's built-in controls and a Steam Controller paired to its Puck. Third-party controllers, including Xbox One gamepads, are untested and unsupported for now.

The installer uses SteamOS's own copies of Git and Python. You won't need `sudo`, Homebrew or extra Python packages.

To keep Steam's menus out of the way, `steamos-gamma` temporarily changes two bindings in Steam's global shortcuts. **Your per-game layouts stay untouched.** If you'd rather leave Steam's files alone, add `--passive` after `install`.

In Desktop Mode, paste this into **Konsole**.

```sh
src=$(mktemp -d) &&
  /usr/bin/git clone --depth 1 https://github.com/fff7d1bc/steamos-gamma "$src" &&
  "$src/manage.py" install
```

`steamos-gamma` starts automatically when you switch back to Game Mode.

## Using the slider

Hold **Quick Access** and flick the **left stick** sideways to change gamma by **0.05**. Keep the stick pushed to one side for bigger changes. The bar disappears three seconds after your last adjustment.

You can keep holding Quick Access and move the stick up or down for **screen brightness** on the Deck's built-in controls or **volume** on the Steam Controller.

If you were already moving when you pressed Quick Access, just give the stick another flick. If Steam's shortcut guide pops up, try flicking a little sooner.

The slider goes from **0.50** to **2.00**. You keep the same gamma when you switch games, wake the device from sleep or reconnect your controller. A reboot or a trip to Desktop Mode resets it to **1.00**.

### Optional keyboard shortcuts

With `install --keyboard`, you can adjust gamma even while your controller is asleep. Hold either **Super (Windows)** key and tap **←** to darken or **→** to brighten. Each tap moves the slider one step.

## Options

Both `install` and `trial` take these options. Use `--passive` or `--grips` to leave Steam's files alone.

| Option | Effect |
| --- | --- |
| `--passive` | Keep Quick Access + left stick. Steam's menus may pop up. |
| `--grips` | Hold L5 and press R4 to brighten or R5 to darken. |
| `--keyboard` | Add Super + Left/Right alongside your controller. |
| `--no-hud` | Hide the gamma bar. |

In Game Mode, the installer checks for Wayland support and restarts the service right away. Use `install --next-session` if you'd like to finish playing first.

## Update or uninstall

For updates, [run the install steps again](#install) with the options you want to keep.

You can also change options offline. For example, `~/.local/bin/steamos-gamma install --keyboard` enables keyboard shortcuts. Run it without flags to go back to the defaults.

To uninstall and restore Steam's shortcuts, run this in Konsole. It works offline too.

```sh
~/.local/bin/steamos-gamma uninstall
```

## Other commands

Run these with `~/.local/bin/steamos-gamma` or, from the archive, `/usr/bin/python3 -ISB steamos-gamma.pyz`.

| Command | Purpose |
| --- | --- |
| `status` | Check the service and Python environment. In Game Mode, also check the controller and Gamescope. |
| `demo` | Show the bar for three seconds without changing gamma. |
| `reset` | Restore the original picture and keep the shortcut. |
| `trial` | Try the slider for two minutes without installing. Ctrl+C ends the trial early and restores your previous setting. |
| `restore-chord` | Restore Steam's shortcuts after an interrupted trial. Stop the service first. |

Run `demo`, `reset` and `trial` in Game Mode. Stop the service before starting a trial if it's already running. Use `--seconds` to change the duration or `--trace` to log stick direction, gamma and backlight changes.

For service logs, run `journalctl --user -u steamos-gamma.service -b`.

## How it works

### Steam shortcuts

`steamos-gamma` reads input from a controller Steam already has open. It doesn't inject code into Steam or touch the backlight.

Steam opens the guide when you hold Quick Access without using a shortcut. Adding two empty actions to Steam's global layout makes a sideways flick count as a shortcut, so the guide stays closed.

`steamos-gamma` backs up `chord_neptune.vdf` or `chord_triton.vdf` in the same directory and restores it when you disconnect the controller, exit Steam or stop the service. It won't overwrite a Steam update. If it doesn't recognize the layout or either direction is already in use, it leaves the file alone and runs in passive mode.

With `--keyboard`, `steamos-gamma` registers the two shortcuts with Gamescope's Wayland `gamescope_action_binding_manager` interface. It never opens a keyboard device. If the interface is missing, the controller still works. Run `status` in Game Mode to check support.

### Gamma and HDR

The slider adjusts **SDR games**, even on an HDR display. Native HDR games use a separate color path. SteamOS's color temperature, vibrance and Night Mode settings still work.

The curve raises each RGB channel to the power of `1 / gamma`. That changes the midtones while keeping black and white fixed.

Avoid running other custom color tools alongside `steamos-gamma`. Gamescope replaces both color tables at once and can't tell us what another Wayland client set. `steamos-gamma` supplies the SDR table and leaves the HDR slot empty. Run `reset` to remove the table entirely.

Gamma requires Gamescope's **Wayland look interface** (`gamescope_control` v5 or newer with look support). Look for `Wayland file descriptors` in `status`. There's no filename-based fallback. The click-through bar uses Xwayland. `xprop` finds the display, checks color settings and tracks the current adjustment.

### Files and startup

The installer puts a self-contained Python archive at `~/.local/bin/steamos-gamma` and enables `~/.config/systemd/user/steamos-gamma.service` under `gamescope-session.target`. The service caches gamma curves in `$XDG_RUNTIME_DIR/steamos-gamma/` as you use them.

The command and service both use isolated `/usr/bin/python3` with `PATH=/bin:/usr/bin:/sbin:/usr/sbin`. Pass `--keep-path` before a command to keep your own path for that run. The service always uses system paths.

## Development

Use `make test` with Python 3.11 or newer. `make build` creates `build/steamos-gamma.pyz` and its SHA-256 checksum. On SteamOS you can skip Make and run both directly.

```sh
/usr/bin/python3 -ISB steamos_gamma/release.py
/usr/bin/python3 -ISB -m unittest discover -s tests -t . -b
```

For an offline install, copy `steamos-gamma.pyz` to the device and run `/usr/bin/python3 -ISB steamos-gamma.pyz install` from its directory.

If your Deck is already in Game Mode, you can try a build over SSH.

```sh
scp build/steamos-gamma.pyz deck@steamdeck.local:
ssh -t deck@steamdeck.local '/usr/bin/python3 -ISB ~/steamos-gamma.pyz trial'
```

`/usr/bin/python3 -ISB tests/integration/gamescope.py` runs the packaged app in a private headless Gamescope session. It checks the rendered colors, keyboard shortcuts, bar timing, open file counts and recovery after interrupted trials.

[BSD 3-Clause License](LICENSE)
