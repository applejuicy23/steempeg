# Render settings

Render settings decide how the clip is exported. They have five tabs:
**ℹ️ Source Info**, **🎞 Video Settings**, **🎵 Audio Settings**,
**💾 Export Settings** and **Presets**.

Where they live depends on **Settings → General → Render panel → Desktop
layout**:

- **Like a Portable** *(stock)*: the purple **Render Settings** button next
  to **START RENDER** opens them in a separate window. Click it again
  (**Close Settings**) to close the window. **START RENDER**, **Pause**,
  **Cancel** and **Logs** stay in the main window.
- **It's a Desktop**: the classic render panel docked in the main window,
  with the buttons under the tabs.

Pick the tab that opens first in **Settings → General → Render panel →
Default tab** (stock: Video Settings).

---

## What the panel is editing

- **Basic**: the clip selected in the Clips Manager. **START RENDER** exports
  that clip with the panel settings and your trim.
- **Queue**: when a Render Queue job is selected, the panel edits **that
  job's** settings. Each job keeps its own settings, trim and output path,
  and the queue runs top to bottom.

See [Render Queue and History](queue-history.md) for adding clips, editing
jobs, and finding finished exports.

---

## ℹ️ Source Info

Read-only facts about the open clip: **Original resolution**, **Time**,
**FPS**, **Size**, video bitrate.

---

## 🎞 Video Settings

![Render Settings window on the Video Settings tab](../assets/screens/render/panel-video.png)

| Control | Options |
|---|---|
| **Quality Preset** | **Original (Lossless)**, a resolution ladder, your custom presets, **🎯 Target File Size...** |
| **Framerate (FPS)** | The clip's own FPS (Original), a listed rate, or Custom FPS when available |
| **Bitrate** | Bitrate tier for the chosen height |
| **Codec** | H.265 (HEVC), H.264 (AVC), AV1, VP9 |
| **Hardware Encoder** | Whatever your machine supports, for example **NVENC (NVIDIA GPU)** or **CPU (Software)** |
| **Encode Speed** | Ultra Fast · Fast · **Balanced** (default) · Quality · Max Quality |
| **🔇 Disable Audio (Video Only)** | Exports a silent video |

### Original vs re-encode

For an intact, untrimmed clip, **Original (Lossless)** with **Original**
FPS joins the recording chunks into one file without re-encoding the video.
Choose another quality preset to resize or re-encode the video with the
selected codec and encoder.

### Smart Renderer

In v61, **Smart Renderer** is on by default. It checks the recording during
an untrimmed **Original** MP4 export at **Original** FPS.

1. Select the Steam clip in **Clips Manager** and open **Render Settings**.
2. In **Video Settings**, choose **Original (Lossless)** and the **Original**
   frame rate. Keep **Smart Renderer** on.
3. Use **MP4** in **Export Settings**, clear any active Trim range, and
   start the render.

A healthy recording can still use the fast copy path. If Steempeg detects
a timing jump near the start of a single-part recording, it can re-encode
the affected section and copy the rest. It can fall back to re-encoding
when partial repair is unavailable or fails. Open **Logs** if the export
fails or you want to check why it took longer than a straight copy.

Use [Repair & salvage](../library/repair-salvage.md) when the source needs
inspection or recovery in Clips Manager. Use [Trim](../player/player.md#trim-a-clip)
when the goal is to export just a selected range.

<!-- Screenshot: assets/screens/render/smart-renderer.png — Video Settings with Original (Lossless), Original FPS and the enabled Smart Renderer switch. -->

### The resolution ladder

![Quality Preset list: Standard ladder on the left, Custom with Target File Size on the right](../assets/screens/render/quality-preset-menu.png){ width="520" }

The list shows only the steps that fit your clip, so a 1440p clip starts at
1440p.

| Height | Name |
|---|---|
| 4320p and taller | Goddess Quality |
| 2160p | Divine Quality |
| 1440p | Very good Quality |
| 1080p | Good Quality |
| 720p | Mid Quality |
| 480p | Bad Quality |
| 360p | Very bad Quality |
| 260p | Worst Quality |
| 144p | Old VHS tape |

### Target File Size

1. Open a clip, or select a job in the Render Queue. Set the Trim range
   first if you only want part of the recording.
2. Under **Quality Preset**, choose **🎯 Target File Size...**. Use the
   slider or select its custom stop and enter a size in MB.
3. Check **Safe Bitrate** and the planned quality. Open **Export Settings**
   to review the estimated size before starting the render.

Steempeg plans the bitrate and resolution from the duration, frame rate
and audio budget. The final file size can vary. For an upload limit, leave
some room below it.

<!-- Screenshot: assets/screens/render/target-file-size.png — Video Settings with Target File Size selected, the custom MB field visible and Safe Bitrate filled in. -->

### Encoding on Linux

On supported AMD and Intel systems, including Steam Deck, **Hardware Encoder**
can offer VAAPI. The encoder list depends on the codecs your system supports.
Use **CPU (Software)** when a hardware encoder is unavailable. Steempeg can
also retry a failed VAAPI encode on the CPU.

The **Hardware Encoder** choice applies when Steempeg encodes video. To
check an export that switched from GPU to CPU, look for **Retrying with
CPU…** in the status and the original encoder error in **Logs**.

<!-- Screenshot: assets/screens/render/linux-encoders.png — on a supported Linux system, open Hardware Encoder with a VAAPI option and CPU (Software) both visible. -->

### Encode Speed

Trades speed for compression. Each step maps to the encoder's own presets:

| Encode Speed | NVENC | x264 / x265 | SVT-AV1 |
|---|---|---|---|
| Ultra Fast | p1 | ultrafast | 12 |
| Fast | p3 | veryfast | 10 |
| Balanced | p4 | medium | 6 |
| Quality | p6 | slow | 4 |
| Max Quality | p7 | veryslow | 2 |

### Advanced Encoding (Steempeg PRO)

With PRO on, an extra block appears:

| Control | What it sets |
|---|---|
| **Rate Control** | **Bitrate** (fixed rate) or **Constant Quality** |
| **Constant Quality** | Quality level when Rate Control is Constant Quality |
| **Encoder Preset** | The encoder's raw preset, overriding Encode Speed |
| **Tune** | Content tuning (film / animation / grain…), depending on the encoder |
| **Keyframe Interval** | Distance between keyframes |
| **Two-pass encode (Target File Size)** | Lets supported encoders analyze the clip before allocating bitrate across it |
| **10-bit color** | Encodes with 10-bit color when supported by the selected encoder and codec |

Check **Final Render Details** after changing these controls. Presets can
remember advanced encoding settings, so review them when you apply another
recipe or switch to an encoder with different options.

<!-- Screenshot: assets/screens/render/advanced-encoding.png — expanded Advanced Encoding section in PRO with Rate Control, Two-pass encode and 10-bit color visible. -->

---

## 🎵 Audio Settings

| Control | Options |
|---|---|
| **Format** | AAC, MP3, Opus, FLAC, WAV, **Copy** (keeps the original audio untouched) |
| **Bitrate** | For lossy formats (AAC, MP3, Opus) |
| **🎞️ Disable Video (Extract Audio Only)** | Exports only the sound |

### Export audio alone or mute a video

To save only the sound, turn on **Disable Video (Extract Audio Only)**,
choose an audio format, and set a bitrate if the format offers one. Check
the output filename in **Export Settings** before rendering. Steempeg uses
the extension for the audio format and keeps your Trim range if one is set.
The audio controls are unavailable for a recording without an audio track.

To make a silent video, use **Disable Audio (Video Only)** in **Video
Settings**. The volume and mute controls under the player are for preview.

<!-- Screenshot: assets/screens/render/audio-only.png — Audio Settings with a source that has audio, Extract Audio Only enabled, and a lossy format and bitrate visible. -->

---

## 💾 Export Settings

![Export Settings tab with Final Render Details, Output preset, Container and Output Filename](../assets/screens/render/panel-export.png)

| Control | What it does |
|---|---|
| **Final Render Details** | Summary of everything that will be used, with the estimated file size |
| **Output preset** | **Custom**, or a ready combo (see below) |
| **Container** | MP4, MKV, MOV, WebM |
| **Output Filename** | File name without extension; the right one is added for you |
| **Save as…** | Where the file lands. The full path shows underneath, with a copy button |

| Output preset | Container | Video | Audio |
|---|---|---|---|
| **Share** | MP4 | H.264 (AVC) | AAC |
| **Edit** | MKV | H.265 (HEVC) | FLAC |
| **Web** | WebM | VP9 | Opus |

Combos that cannot work together (for example a codec the container does not
support) are disabled in the lists.

The default export folder is set in **Settings → General → Export**.

---

## Presets

Saves a full set of render settings under a name.

![Presets tab with the Apply ▾ menu open on a custom preset](../assets/screens/render/presets-tab.png)

- **Standard & Custom** lists the built-in presets and yours, with **Search…**.
- **Apply** loads the preset into the panel. Built-in presets have only this
  button; they can't be edited.
- Your own presets have **★** to pin them, a recipe you can expand to see
  every setting, and **Apply ▾**. Its arrow opens **✏️ Edit in editor…**,
  **🔄 Update from panel** (overwrite the preset with the current panel),
  **🏷️ Rename…**, **📑 Duplicate** and **🗑️ Delete**.
- To make a new one, type a **Preset name** and press **Save as new**
  (current panel settings), or **Create…** to build it in the editor.

### Reuse a setup on another clip

Select the next clip or queue job first, then open **Presets**, find the
recipe and click **Apply**. The checkmark stays on the recipe while its
settings match the panel. If you change a setting and want to restore the
recipe, click **Apply** again. Choose **Update from panel** when you want
to save the changed settings back into your own preset.

The preset editor includes the **Smart Renderer** switch. Saved recipes
with PRO options can also be opened on the standard plan. Steempeg shows
a warning and applies compatible settings while keeping the saved recipe.

<!-- Screenshot: assets/screens/render/preset-editor.png — a named custom recipe in Edit in editor, with quality, codec and the Smart Renderer toggle visible. -->

---

## While rendering

| Setting | Where | Effect |
|---|---|---|
| **Priority while rendering** | Performance | Process priority for FFmpeg |
| **Pause preview while rendering** | Performance | Stops the player so FFmpeg gets the CPU/GPU |
| **Notify when render finishes or fails** | Notifications | Toast and sound when Steempeg is minimized |
