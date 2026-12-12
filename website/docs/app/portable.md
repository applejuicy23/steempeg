# Portable and Steam Deck

The **Portable (theatre)** shell puts the player and timeline in the main
window. Open **Choose a Clip** to browse the library and **Render** to open
the render controls and queue. Desktop keeps library and render panels around
the player.

## Open Portable

On Windows and desktop Linux, choose **Portable (theatre)** at startup or
set **Settings → General → Shell → UI shell** to **Portable (theatre)** and
restart. The Steam Deck build starts in Portable by default.

<!-- Screenshot: assets/screens/app/portable-theatre.png — Show the full Portable window with a clip loaded, the Choose a Clip and Render buttons in the header, and the timeline at the bottom. -->

## Install on Steam Deck

1. Press the **Steam** button, open **Power**, and choose **Switch to Desktop**.
2. Download `Steempeg_vXX_steamdeck.zip` from
   [GitHub Releases](https://github.com/applejuicy23/steempeg/releases/latest).
3. Extract the archive in a writable folder in your home directory, such as
   `~/Applications/Steempeg`. Keep the files that arrived together in that
   folder.
4. Open **Steempeg.desktop** in Dolphin. If your file manager prompts you to
   trust the launcher, confirm the prompt after checking the filename. You
   can also open a terminal in the extracted folder and use the launcher:

   ```bash
   ./Steempeg-linux
   ```

   If the launcher lost its executable permission during extraction, run
   `chmod +x Steempeg-linux` from that folder and launch again.

The archive includes Python, Qt, libmpv, FFmpeg and FFprobe. Use the Deck ZIP
to receive Steam Deck updates in [Update Center](updates.md#your-platform-only).

<!-- Screenshot: assets/screens/app/steamdeck-folder.png — In Dolphin, show the extracted folder with Steempeg.desktop and Steempeg-linux visible. Crop out unrelated files and account names. -->

## Find your Steam recordings

Open **Choose a Clip** and use the discovery option in the folder menu. If
you need to pick the folder manually, the usual path is
`~/.local/share/Steam/userdata/<Steam account ID>/gamerecordings/clips`.
Pick the **clips** folder for the Steam account that made the recordings.
Saved clips appear in Clips Manager. See
[Library Folders](../library/clips-manager.md#library-folders) for additional
Steam accounts or recording drives.

<!-- Screenshot: assets/screens/app/portable-picker.png — Show Choose a Clip with cards in the grid and the folder button visible at the bottom. -->

## Gamepad controls

Open **Settings → General** to enable **Console mode (gamepad)** and choose a
**Console style**. The Deck build starts with console mode enabled.

- **Simple** uses a focus highlight. Move it with the D-pad and click the
  left stick (**L3**) to press the highlighted control. **A** also presses it
  inside a window such as **Choose a Clip** or **Settings**. In the main player,
  **A** toggles playback or sets the Trim end.
- **Actions** gives the player direct shortcuts. Inside the sheets and
  Settings, use **L1** or **R1** for tabs, the D-pad to move the highlight,
  **A** to confirm, and **B** to go back.

| Button | Main player | While Trim is on |
|---|---|---|
| **A** | Play or pause | Set Trim end |
| **X** | Add to the render queue | Set Trim start |
| **Y** | Enter Trim | Leave Trim |
| **L1 / R1** | Seek back or forward 15 seconds | Seek back or forward 15 seconds |
| **L2** | | Jump to Trim start |
| **R2** | Toggle fullscreen | Toggle fullscreen |
| **View / Menu** | Open **Choose a Clip** / **Render** | Open **Choose a Clip** / **Render** |

<!-- Screenshot: assets/screens/app/portable-gamepad.png — Show Settings › General with Console mode enabled and Console style open. If a Deck capture is available, show the focus highlight in Choose a Clip as a second image. -->

## Export from Portable

1. Load a clip through **Choose a Clip**.
2. Use **Trim** if you only want part of it.
3. Open **Render** to configure your export or review the queue. Use
   [Render settings](../render/render-settings.md) to choose the format,
   quality, and destination.
4. Start the job. Find the output in
   [Rendered videos](../library/rendered-videos.md).

<!-- Screenshot: assets/screens/app/portable-render.png — Show the Portable Render window with its settings tabs and a queued job or the Start control visible. -->
