# Timeline markers

Markers make it easier to find a moment in a Steam recording. The timeline
can show game events supplied by Steam, Steam screenshots, and user markers
you add in Steempeg. Hover an icon to read its tooltip.

## Add a marker or jump to one

- Click **Add User Marker** in the player footer to put a marker at the
  playhead. To mark a different moment, right-click the timeline and choose
  **Add Marker Here**.
- Right-click your marker and choose **Edit Marker** to set its title,
  description, class, or icon. The same menu offers **Duplicate** and
  **Delete Marker**. Drag a user marker along the timeline to move it to
  another time.
- Click a marker in the row above the seek bar to jump two seconds before it.
  When **Markers on the strip** is enabled, use **Ctrl + click** for the same
  jump. In **Marker settings → On clip**, double-click a row to seek to the
  marker's exact time. A single click selects the row for editing.

<!-- Screenshot: assets/screens/player/marker-menu.png — Right-click a custom marker with Edit Marker, Duplicate, Delete Marker, and Set Trim Start Here visible. Include nearby Steam markers so the custom pin is easy to identify. -->

## Use a marker as a cut point

1. Find the event where your export should begin.
2. Right-click its icon and select **Set Trim Start Here**. Steempeg enables
   Trim if needed and moves the start handle to the marker.
3. Set the end handle and preview the result. See
   [Trim a clip](player.md#trim-a-clip) for exact positioning and Repeat.

If you want the action leading up to the marker, open
**Settings → Visual → Markers → Trim from marker**. Choose **Lead-in 1
second** or **Lead-in 2 seconds**. **Exact (at marker)** restores the default
start point.

## Capture or open a screenshot

- **Take Screenshot** in the footer saves the current frame as a PNG.
  **Take Screenshot Here** in the timeline menu captures the frame at the
  clicked time or marker.
- A Steam screenshot marker offers **Open Screenshot** and **Open
  Screenshot folder**. In **Marker settings → On clip**, selecting that
  marker also shows the saved file and the **Open file** and **Open folder**
  buttons when Steempeg can find it.
- To browse saved captures or open their recordings, see the
  [Screenshots library](../library/screenshots.md).

<!-- Screenshot: assets/screens/player/marker-screenshot.png — In Marker settings, select a Steam screenshot marker with a matching file. Include its time, the saved-file preview, and Open file / Open folder. -->

## Customize markers

Click the **Marker settings** gear in the player footer. When the marker
menu offers **Go to Marker Settings**, the window opens with that marker
selected.

### On clip

Select an event to edit its **Name**, **Description**, **Class**, or **Icon**.
You can choose a **Custom icon…** from a PNG, JPEG, or WebP file.
Some Steam events share a marker type, so an appearance change to that type
can apply to multiple events. Changes are saved as you edit.

**Reset this marker** or **Reset this type** clears the selected overrides.
**Reset game markers** clears Steam event overrides and keeps your custom
markers and classes. **Reset all** clears classes and marker settings while
keeping the CS2 icon-pack choice and the clip data.

<!-- Screenshot: assets/screens/player/marker-settings.png — Show the On clip tab with a named marker selected and its Name, Description, Class, and Icon controls visible. -->

### Classes

Use **+ Create** to add a named group such as Highlights or Funny moments.
Give the class an optional color and icon, then assign it from the
**Class** field on the **On clip** tab. **No color** leaves the class as a group
without applying a tint.

<!-- Screenshot: assets/screens/player/marker-classes.png — Show the Classes tab with one named class selected, a color swatch, and the optional class icon. -->

### Counter-Strike 2

The **CS2** tab appears for a Counter-Strike 2 clip. Turn on **Use Steempeg
hand-drawn icons** to switch game events to Steempeg's colored artwork. Clear
the option to use Steam-style white silhouettes. The open timeline updates
as you switch.
