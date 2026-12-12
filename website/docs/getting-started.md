# Getting Started

Extract the zip for your platform and run, or use the Windows installer. Pick
the build from
**[Releases](https://github.com/applejuicy23/steempeg/releases/latest)**.

| Platform | Download | Launch |
|---|---|---|
| **Windows (installer)** | `Steempeg_vXX_setup.exe` | Start menu / desktop shortcut |
| **Windows (portable)** | `Steempeg_vXX.zip` (no platform suffix) | `Steempeg.exe` |
| **Linux** | `Steempeg_vXX_linux.zip` | `Steempeg-linux` / `Steempeg.sh` |
| **Steam Deck** | `Steempeg_vXX_steamdeck.zip` | `Steempeg.desktop` / `Steempeg-linux` in Desktop Mode |

---

## Windows

1. Get Steempeg one of two ways:
    - **Installer:** run **`Steempeg_vXX_setup.exe`**. It installs for your
      user only into `%LocalAppData%\Programs\Steempeg`, no admin needed.
      Options: a desktop shortcut and **Start Steempeg with Windows** (hidden
      in the tray, catches new Steam clips). Uninstall from Windows Settings →
      Apps.
    - **Portable:** extract **`Steempeg_vXX.zip`** to any folder and run
      **`Steempeg.exe`**.
2. At first launch, pick **Desktop** or **Portable** shell (you can keep that choice later).
3. Point Steempeg at your Steam clips folder (or let it auto-detect), open a clip, set quality, hit **Start**.

Steam Game Recording clips usually live under your Steam userdata `gamerecordings/clips` tree.

---

## Linux (desktop)

1. Download **`Steempeg_vXX_linux.zip`**.
2. Extract somewhere writable (for example `~/Apps/Steempeg`).
3. Make the launcher executable if needed:

   ```bash
   chmod +x Steempeg-linux Steempeg.sh
   ```

4. Double-click **`Steempeg.desktop`**, or run `./Steempeg-linux`.
5. On a Wayland desktop, the launcher uses the Qt `xcb` backend through
   XWayland by default.
6. Point Steempeg at your Steam Game Recording clips folder and export as usual.

The portable ZIP includes Python, Qt, libmpv, FFmpeg and FFprobe.

---

## Steam Deck / SteamOS

Switch to **Desktop Mode**, extract **`Steempeg_vXX_steamdeck.zip`** into a
writable folder, and open **Steempeg.desktop** or run `./Steempeg-linux`.
The Deck build opens in Portable. See [Portable and Steam Deck](app/portable.md)
for the installation steps, Steam recording folders, and gamepad controls.

In-app updates on Deck follow the **steamdeck** channel only (`*_steamdeck.zip`).

---

## First export (any platform)

1. Open a clip from the library (or **Choose a Clip** in Portable).
2. Set in/out on the timeline if you want a trim.
3. Open **Render Settings**. Set quality and codec in **Video Settings** and
   review your destination under **Export Settings**.
4. Click **Start** for one export, or add jobs to the **Render Queue** and
   start a batch. See [Render Queue and History](render/queue-history.md).
5. Open **Rendered videos** in the library to find the exported file.

---

## Requirements

- **Windows 10 / 11**, **Linux**, or **SteamOS** (Desktop Mode) on x86-64.
- A compatible GPU is optional for exports. See
  [Render settings](render/render-settings.md) for hardware and software encoding options.
- **Steam Game Recording** clips (`clip_*` folders with `.mpd` manifests)

---

## Next

- [Docs home](index.md) — more guides as they appear  
- [GitHub Releases](https://github.com/applejuicy23/steempeg/releases/latest) — downloads  
- [Product site](https://applejuicy23.github.io/steempeg/) — overview
