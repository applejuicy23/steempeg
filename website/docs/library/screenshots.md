# Screenshots

Open **Screenshots** next to [Clips Manager](clips-manager.md) and
[Rendered videos](rendered-videos.md). The library brings together frames
saved by Steempeg and screenshots detected from Steam. You can filter the
sources, open images, or jump back to the corresponding moment in a clip.

<!-- Screenshot: assets/screens/screenshots/library-overview.png — Screenshots tab with cards from both Steam and Steempeg visible. Include the Size, Sorting, Filters and Screenshots folder controls. -->

## Take a screenshot

1. Open a clip in the [player](../player/player.md).
2. Pause on the frame you want and click **Take Screenshot** (camera icon).
   To capture a different moment, right-click the timeline or a marker and
   choose **Take Screenshot Here**.
3. Open **Screenshots** to find the saved PNG. Steempeg captures the video
   frame directly, so the image contains the video without the controls
   around it.

<!-- Screenshot: assets/screens/screenshots/camera-button.png — Player paused on the frame to capture, with the pointer on the camera button so its tooltip is visible. -->

## Browse and filter

- Click a photo card to open it in your system image viewer. In the classic
  List view, double-click the row or use **Open** from the right-click menu.
- Use **Ctrl + click** or **Alt + click** to add and remove individual cards
  from the selection. **Shift + click** selects a range. Right-click the
  selection and use **Open files (N)** to open the images or **Open folder**
  to reveal them in your file manager.
- Use **Size** to switch between Big, Medium and Small photos. To add the
  **List** tile, enable **Settings → Advanced → Library → Restore classic
  List view (Clips / Rendered / Screenshots)**.
- Use **Sorting** to order photos by game name or date. In **Filters**,
  **Folders** selects the source (**Steam** or **Steempeg**) and **Games**
  narrows the results further. Check the match count on **Apply Filters**
  before applying. **Clear** immediately restores the complete list.

<!-- Screenshot: assets/screens/screenshots/source-filters.png — Screenshots filter popup with Steam selected and one game active. Show the Folders and Games groups and the Apply Filters count. -->

## Find the related clip

1. Right-click an image and select **Open related clip**. For several
   selected images, choose an entry from the submenu.
2. If Steempeg finds several matching clips, pick one from the list.
3. Steempeg opens the recording in Clips Manager and seeks to the screenshot's
   capture time when that time is available.

New Steempeg captures can carry a link to their clip. For older Steempeg
screenshots, the library can sometimes identify the clip from the stored
filename or a single matching game. A Steam screenshot needs a recording in
your library that contains the moment it was taken. A Steam screenshot can
remain available after the corresponding recording has been removed.

<!-- Screenshot: assets/screens/screenshots/related-clip.png — Right-click a Steempeg photo that was just taken from a clip, with Open related clip enabled. -->

## Screenshot storage and loading

Use **Screenshots folder…** in the library footer to choose where Steempeg
saves its captures. The same location is available under **Settings →
Advanced → Screenshots**. **Reset** there restores the default `Screenshots`
folder in Steempeg's save directory. Steam captures still come from Steam's
own storage.

If an image you added to the folder does not appear, use the arrow next to
**Refresh** and select the Screenshots-only refresh. Steempeg can index PNG,
JPG, JPEG, WebP and BMP files in your configured screenshots folder.

In **Settings → Advanced → Screenshots → Library shelf**, **As you scroll
(no lag on open)** adds more cards as you move through a large collection.
**Full shelf after launch (like v50)** fills out the scroll range sooner by
adding the whole list after startup. Full shelf can cause a brief hitch
while cards are added.

<!-- Screenshot: assets/screens/screenshots/storage-settings.png — Settings on the Advanced page with the Screenshots section in view. Keep the folder field, Browse, Reset and Library shelf options visible. -->
