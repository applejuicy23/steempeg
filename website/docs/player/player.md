# Player

The player sits in the middle of the window. It plays Steam clips straight
from their DASH chunks, so nothing is converted before you watch.

![Player with a clip open: header, video, timeline with markers and footer](../assets/screens/player/player-overview.png)

!!! tip "Preview never changes your export"
    Preview quality, speed, volume, Theater Mode, and zoom apply to playback.
    Trim sets the part of the source recording to export. The render settings
    determine the resolution, frame rate, and audio of the output.

---

## Header

The strip above the video.

![Player header: loupe, zoom, game name, Healthy and In queue chips, preview quality and close](../assets/screens/player/header.png)

| Element | What it does |
|---|---|
| **🔍 Loupe** | Click to arm: the mouse wheel zooms toward the cursor, dragging pans. Click again to turn it off. |
| **Preview zoom** *(the `100%` chip)* | Zoom steps: **100%**, **125%**, **150%**, **200%**, **300%**. |
| **Game icon + name** | The open clip. Hover **(i)** for date, time and duration. |
| **Health button** | `Healthy` / `Issues` / `Dead` / `Cured`; click for details. See [Clip health](../library/clip-health.md). |
| **In queue (N)** *(yellow chip)* | The clip's place in the Render Queue. If it is queued more than once, the number cycles. |
| **Preview quality** *(blue chip)* | Downscales the preview: **Source**, **1080p**, **720p**, **480p**, **360p**. |
| **Close clip** *(red chip)* | Closes the clip and frees the player. |

**Preview quality** switches while keeping your place in the clip. When the
source is already smaller than the selected height, playback stays at its
source size. Use a lower step if playback stutters while a render is running.

The **Preview zoom** percentage is a separate control from the interface scale
in the app's title bar. Use the player header when you want a closer look at
the video, or change [Interface scale](../app/settings.md#interface-scale)
when the controls themselves are too small.

---

## Footer controls

![Player footer in trim mode: volume, speed, time, play and skip, markers, screenshot, Cancel, trim tools, theatre and fullscreen](../assets/screens/player/footer-controls.png)

| Control | What it does |
|---|---|
| **▶ Play / Pause** | Also: **Space**, or a click on the picture. |
| **Skip back / forward** | Jumps 15 seconds. |
| **Volume** | Adjust the preview volume with the slider. Click the speaker to mute or restore the previous volume. |
| **Speed** *(the `1x` button)* | Playback speed, up to 5.0x by default. Pitch is corrected. |
| **📍 Add User Marker** | Drops your own marker at the playhead. |
| **Marker settings** | Inspect the events in the current clip, seek to a marker, or customize its appearance. See [Timeline markers](markers.md). |
| **📸 Take Screenshot** | Saves the current frame as PNG. |
| **✂ Trim** | Trim mode: drag the yellow handles to set in and out. While it is on, the button turns into a red **Cancel** and three tools appear under it: **Set Start (Cut Left)**, **Set End (Cut Right)** at the playhead, and **Jump to Start**. |
| **Theater Mode** | Hides the side and bottom panels so the video fills the window. |
| **Fullscreen** | Hides all chrome. **Esc** leaves. |

### Louder or faster than the stock caps

**Settings → Visual → Player controls**:

- **Volume ceiling**: `100%` (default) up to `500%`. Above 100% the sound is
  soft-amplified.
- **Speed ceiling**: `5.0x` (default), `8.0x` or `10.0x`.

---

## Timeline

![Timeline with Steam markers, user markers, a trimmed range and the scroll bar](../assets/screens/player/timeline-markers.png)

| Action | Result |
|---|---|
| Click / drag on the track | Seek |
| **Mouse wheel** | Scrolls the strip left and right |
| **Ctrl + wheel** or **Alt + wheel** | Zooms the timeline in and out |
| Right-click the track | **Add Marker Here** or **Take Screenshot Here** at the pointer position. A right-click inside a Trim range also offers **Always Repeat**. |
| Right-click a marker | Seek-related actions such as **Set Trim Start Here** and **Take Screenshot Here**. See [Timeline markers](markers.md) for actions specific to each marker type. |

A clip can show events from Steam, in-game screenshots, and markers you add in
Steempeg. **Settings → Visual → Markers → Markers on the strip** moves marker
icons onto the seek bar. With that layout, use **Ctrl + click** to jump to
just before the marker. Hover a marker to read its tooltip.

Zoom in on the timeline to make room for close cuts. The overview scrollbar
shows the visible part of the full clip and uses a white tick to mark the
playhead. Drag its thumb to browse the clip or right-click it for **Scroll
here**, **Left edge**, **Right edge**, and smaller scroll steps. Scrolling
keeps playback at its current position. Click the main track to seek.

<!-- Screenshot: assets/screens/player/timeline-overview.png — Zoom in on the timeline and open the overview scrollbar's context menu. Keep the main time ruler, thumb, and white playhead tick visible. -->

---

## Trim a clip

1. Open a Steam clip and move the playhead near the moment you want to keep.
2. Click **Trim**. Drag the yellow handles to mark the start and end. For a
   cut at the current playhead, use **Set Start (Cut Left)** or
   **Set End (Cut Right)** in the footer.
3. Use **Jump to Start** to return to the left handle. Play through the cut,
   or enable Repeat to check the timing several times.
4. Leave Trim active when starting an export or adding the clip to the
   Render Queue. To discard the range, click the red **Cancel** in the footer.

<!-- Screenshot: assets/screens/player/trim-range.png — Open a clip, enable Trim, and show both yellow handles and all three Trim buttons in one crop. -->

### Repeat the selected range

Right-click **inside the marked range** and choose **Always Repeat**. Playback
loops between the handles so you can check both cut points. You can move the
handles while Repeat is active. Open the timeline menu and choose
**Stop repeating** to keep the Trim range and play through it normally.

Steempeg remembers the repeat range for that clip while the player session is
open. **Cancel** clears the range and Repeat together. Express Player also
supports Repeat from the Trim range's right-click menu.

<!-- Screenshot: assets/screens/player/trim-repeat.png — Right-click inside an active Trim range with Always Repeat visible in the menu and both handles in frame. -->

## Find a screenshot's clip

In the **Screenshots** library, right-click an image and choose **Open related
clip**. The action is available when Steempeg can match the screenshot to a
recording. If you have several screenshots selected, choose which recording
to open from the submenu.

**Open** opens the screenshot and **Open folder** reveals where it is stored.

## Theatre and fullscreen

- **Theatre** keeps the window but collapses the Clips Manager and the render
  panel. Click the button again to bring them back exactly as they were.
- **Fullscreen** goes immersive inside the Steempeg window: header, footer and
  side panels hide, only the video stays. **Esc** or the button exits.
  Pressing fullscreen while in theatre leaves theatre first.

**Settings → Advanced → Fullscreen → Skip grey flash on fullscreen
enter/exit** is on by default. It removes the grey cover during the switch
and can briefly leave a black edge when exiting.

---

## Look and layout

Open **Settings → Visual** to preview these layouts. **Save** keeps the
change and **Cancel** restores the saved layout.

| Setting | Options |
|---|---|
| **Player header → Layout** | **Steam-like** (default): centered logo and name. **SteempegUI**: left-aligned title with date, time and duration. |
| **Player header → Size** | Small / Medium / **Large** (default) |
| **Player layout → Layout** | **Reunited**: header, video and footer as one block. **Fractured**: gaps between them. |
| **Player layout → Outline** | With lines / Without lines / With lines, not wrapping the video |
| **Player timeline → Strip size** | Small / Medium / **Large** (default): size of the time labels and ticks |

---

## Performance

| Setting | Where | Effect |
|---|---|---|
| **Pause preview while rendering** | Performance | Frees CPU/GPU for FFmpeg. Off by default. |
| **Hardware decode** | Advanced → Preview decode | Select **Auto**, **Force on**, or **Off (software)**. The choice applies when the player is recreated. |

---

## Express player

Click **Open** on the [New clip card](../library/clips-manager.md#new-clips-while-steempeg-is-running)
to open Express Player. Use it to check and export a single Steam recording.
Enable **Trim** before
exporting if you only want part of the clip. Press **Express** to render with
the current default, or use the arrow next to it to choose another action.

![Express player with timeline, Delete, Trim and the Express ▾ button](../assets/screens/player/express-player.png)

### Choose the export

| Action | Use it to |
|---|---|
| **Express render** | Export immediately with the current Express default. **Automatic** can copy a healthy recording's streams when the job allows it. |
| **Render with preset** | Use a saved render preset for this export. |
| **Use as Express default** | Choose a preset for future Express renders, or choose **Automatic** to restore the automatic recipe. |
| **Render settings…** | Choose the **Quality Preset**, **FPS**, **Codec**, and **Export folder** for this export. **Source resolution** and **Source FPS** preserve the corresponding source values. Click **Export video** to start. |
| **Target File Size…** | Set a target in MB with the slider or number field. Check the estimated output size, resolution, and bitrate before clicking **Export video**. The estimate uses the active Trim range when one is set. |
| **Add to Render Queue** | Put the clip and current Trim range in the queue. From the confirmation strip, **Open in Steempeg** opens the main queue so you can review it before starting. |
| **Open in Steempeg** | Open this recording in the full editor. |

Express displays a warning when a recording has health issues and stream
copy can carry a problem into the export. Read its description before
choosing whether to re-encode. An exact Trim requires re-encoding.

<!-- Screenshot: assets/screens/player/express-export-menu.png — Open the arrow menu beside Express so preset, target size, queue, and clipboard actions are visible. -->
<!-- Screenshot: assets/screens/player/express-target-size.png — Open Target File Size with a short Trim range selected. Include the MB controls, estimate, and Export video action. -->

### Find the exported video

While the export runs, the **Express** button shows its percentage. Click it
to cancel. After a successful Express render, the result strip shows the
filename.
Use **Show in folder** to reveal it or **Copy** to copy the exported file, for
example before pasting it into a file manager. The arrow menu's
**Copy to clipboard** action is available while the last export still exists.

<!-- Screenshot: assets/screens/player/express-result.png — Show the successful result strip with the filename, Show in folder, and Copy. -->

### Express shortcuts

| Key | Action |
|---|---|
| **Space** | Play / Pause |
| **← / →** | Skip back / forward |
| **F** | Fullscreen |
| **Esc** | Close an open screenshot preview or leave fullscreen |

Click a Steam screenshot marker in Express Player to preview the image.
