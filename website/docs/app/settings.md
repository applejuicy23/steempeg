# Settings

Open **Settings** from the gear in the title bar.

## Find a setting

Type a word or phrase such as `interface scale`, `render queue`, or `backup`
in **Search settings**. Matching cards appear in the main area, grouped by
page. You can change their controls directly in the results. Click a suggestion
or use the arrow keys and **Enter** to scroll to the matching control. Clear
the field or press **Esc** while searching to return to the settings pages.

<!-- Screenshot: assets/screens/app/settings-search.png — Show the search field populated with "interface scale", the suggestion list, and the matching Visual and Advanced cards. -->

## Apply changes

- **Apply** saves your changes and keeps Settings open so you can keep editing.
- **Save** saves your changes and closes Settings.
- **Cancel** discards changes made since you opened Settings or last applied
  them. Changes you already applied stay saved.

Some settings need a restart. Follow the hint next to the option for when
it takes effect. Use **Restart App** in the footer to quit and reopen
Steempeg. If you have unsaved edits, the restart dialog lets you save them,
restart with the last saved settings, or cancel the restart.

## General

| Setting | What it controls |
|---|---|
| **Updates** | Set the automatic check schedule and choose whether the title bar can show the update badge. See [Updates and backups](updates.md#checking). |
| **Export** | Choose the permanent output folder with **Browse…**. **Reset** returns to the default `rendered_videos` folder next to Steempeg. |
| **Render panel → Default tab** | Open Render Settings on **Source Info**, **Video Settings**, **Audio Settings**, **Export Settings**, or **Presets**. |
| **Render panel → Desktop layout** | **Like a Portable** opens a floating settings window from the purple **Render Settings** button. **It's a Desktop** uses the docked Render Settings panel. Portable uses a single Render window. |
| **Shell → UI shell** | Choose **Desktop** or **Portable (theatre)** for the next launch. **Ask which shell on startup** brings back the chooser on builds that offer it. |
| **Keep Steempeg running in the tray** | On systems with tray support, the red close button hides Steempeg so it can keep watching for new clips. Use **Quit** in the tray menu to exit. |
| **Start Steempeg with Windows** | Start hidden in the tray when you sign in. The Windows installer has the same option. |
| **Console mode (gamepad)** | Enable gamepad navigation in Portable. See [Portable and Steam Deck](portable.md#gamepad-controls) for **Simple** and **Actions**. |

<!-- Screenshot: assets/screens/app/settings-general.png — Show the General page with Default tab, Desktop layout and UI shell. Keep enough of the page visible to show which section each control belongs to. -->

## Resize the Desktop panels

Under **General**, turn on **Hide splitter handles** to set the width of
Clips Manager, the player, and the Render Queue with percentage fields or the
pencil button. The pencil opens a graphical editor so you can see how the
panels fit together. Turn the option off to resize the panels by dragging
their dividers. Portable uses a different layout.

1. Enable **Hide splitter handles** under **Settings → General**.
2. Click the pencil next to the **Clips**, **Player**, and **Queue** percentages.
3. Drag the guides over the actual main window to preview the widths.
4. Choose **Done** to return to Settings with the preview, or **Apply** in the
   editor to save the widths immediately. **Cancel** restores the last applied
   widths.

The docked queue and **Hover Render Queue** have separate widths. Under
**Visual → Side panels**, enable **Hover Render Queue** to reveal the queue
by moving the pointer to its side of the window. Clear it to keep the queue
docked.

<!-- Screenshot: assets/screens/app/settings-pane-editor.png — Show the graphical editor over the Desktop window with Clips Manager, the player, and Render Queue visible, including the guides and Done/Apply buttons. -->

## Interface scale

In v60 and later, open **Visual → Interface scale** and choose **Auto (system)**
or a value from **50%** to **150%**. The percentage is relative to your system
display scale. Save your changes and restart Steempeg to apply the new scale.

This scales Steempeg's controls and layout. For zoom inside the video or on the
timeline, see [Player](../player/player.md).

### Live Interface Scale in v61

On supported Qt builds, press **Ctrl +** or **Ctrl −** to scale the whole
interface while Steempeg is open. **Qt Live — whole interface (experimental)**
is enabled by default for new settings. If you previously turned it off,
your choice stays saved.

To turn off the shortcuts, clear **Settings → Advanced → Live Interface Scale**.
The **Qt Live** checkbox in the same section controls whether the native Qt
experiment loads when Steempeg starts.

The percentage badge in the title bar displays the current live scale. On
Linux and Steam Deck, clearing **Qt Live** also disables the scale shortcuts
after a restart. On Windows, the shortcuts can still resize the player and
render controls in manual mode if **Live Interface Scale** stays enabled.

<!-- Screenshot: assets/screens/app/settings-live-scale.png — Show Advanced › Experimental features with both scale checkboxes and the Restart App footer. -->

## Visual

- **Theme** offers **TrueDark**, **Default**, and **TrueDark OLED**. Where
  available, **UI font** on the same page changes the interface typeface.
- **Side panels** controls the side docks in Desktop. Use **Sides** to change
  the arrangement and **Hover Render Queue** to change how the queue opens.
- **Game icons** and **Library cards** control the appearance of the library.
  To switch card sizes or enable the classic table, see
  [Clips Manager](../library/clips-manager.md).
- **Player header**, **Player layout**, **Player timeline**, and **Player
  controls** group the appearance and placement controls for the player.
  **Markers on the strip** changes where marker icons are drawn.
- **Date & time** controls the formatting used by Steempeg.

On the **PRO** page, open **Accent color** to choose a custom color and use
**Reset** to return to the default PRO accent. The switches underneath control
whether to use the accent in the interface, tint the logo, or use the accent
for render progress.

<!-- Screenshot: assets/screens/app/settings-pro-accent.png — Show the PRO page with the chosen swatch, Reset, and all three accent switches. -->

## Notifications

- **Show announcements bell in title bar** shows or hides the inbox shortcut.
  See [Announcements](updates.md#announcements) for how messages reach a build.
- **Notify when render finishes or fails** lets the OS notify you while
  Steempeg is minimized.
- **Notify when a new clip appears** sends a notification while Steempeg is
  minimized or in the tray. Click it to open the clip. When Steempeg is open,
  look for the new clip card instead.

## Performance and storage

| Setting | What it controls |
|---|---|
| **Priority while rendering** | Sets the requested priority for FFmpeg, including render queue jobs. If the OS denies a priority change, rendering continues and Steempeg records the reason in the log. |
| **Pause preview while rendering** | Pause player preview to free resources while a render runs. |
| **Show the clip date on a repeat render** | Display the game and original clip date in the player for a repeat render. The info button still shows the real output filename. |
| **Library startup → On launch** | Choose **Progressive**, **Quick**, **Full**, or **Skip** and see the measured startup time. See [Launch modes](../library/launch-modes.md). |
| **Media cache → Size limit** | Cap cached posters and temporary remux files. Steempeg removes the oldest eligible files first. |
| **Advanced → Preview decode → Hardware decode** | Choose **Auto**, **Force on**, or **Off (software)** for playback. The choice takes effect when the player is recreated. Use [Render settings](../render/render-settings.md) to choose the encoder for saved exports. |

<!-- Screenshot: assets/screens/app/settings-performance.png — Show the expanded On launch selector, its guide, and the measured startup time. -->

## Advanced

- **Confirm before deleting clips / renders** controls the confirmation
  shown when you delete a Steam clip or an exported file.
- **Remember last library tab** restores the library tab you used before
  closing Steempeg.
- **Restore classic List view (Clips / Rendered / Screenshots)** adds
  a **List** tile to the library's **Size** popup.
- **Screenshots** sets the capture folder. **Reset** returns to the default
  `Screenshots` folder. **Library shelf** controls whether screenshot cards
  are prepared as you scroll or all placeholders are prepared after launch.
- **Skip grey flash on fullscreen enter/exit** skips the transition cover.
  If you see a black edge when leaving fullscreen, clear this option.
- **Developer mode** reveals the **Dev** button and developer tools for
  diagnostics and testing.

## Support

- **Show Ko-fi in Steempeg** restores the support shortcut after you hide it.
- **Hide helper text** reduces explanatory text in Settings. **Reset all**
  brings back dismissed **Don't show again** dialogs.
- **Open logs folder** opens the local logs. Under **Log levels**, **App**
  applies when settings are saved, **FFmpeg** applies on the next encode or
  thumbnail, and **MPV** applies when the player is recreated.
- **Clear cache…** asks before clearing the app's cache folder. This is a
  broader reset than the media cache size limit. It also deletes settings and
  the saved render queue from that folder.
- **Import from backup…** copies missing user files from a previous install
  backup. See [Import from backup](updates.md#import-from-backup).
