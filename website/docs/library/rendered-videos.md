# Rendered videos

Open **Rendered videos** next to [Clips Manager](clips-manager.md) to browse
finished video and audio files. Click a file's card to preview it in the main
player. To work with its original Steam recording again, use **Open source
clip** from the card's menu.

<!-- Screenshot: assets/screens/rendered/library-overview.png — Rendered videos with several cards visible, one MP4 selected in the main player, and the Size, Sorting, Filters and Records folder controls included. -->

## Browse and filter files

The panel scans the default `rendered_videos` directory and the custom export
folder, if you have one set. It can also show compatible media copied into
those folders. Cards show the file type, date and size. For an export that
Steempeg can identify, the card may also show the source game's name and icon.

- Use **Size** to switch between Big, Medium and Small cards. To use a table,
  first turn on **Settings → Advanced → Library → Restore classic List view
  (Clips / Rendered / Screenshots)**, then choose **List** in the Size popup.
- Use **Sorting** to change the order. **Default** puts the newest files by
  modification time first. There are also options for game name, type, date
  and folder.
- Open the **Filters** funnel to narrow the library by **Games** and **Type**.
  **Apply Filters** shows the number of matching files. **Clear** immediately
  restores the complete list.

<!-- Screenshot: assets/screens/rendered/filters.png — Open Filters on Rendered videos with one game and MP4 selected, keeping Games, Type and the Apply Filters count visible. -->

## Preview an export in the main player

Click a card to check the finished file with the familiar
[player controls](../player/player.md). Use the timeline to seek through it
and verify the export before sharing it. With an active Render Queue, you can
preview a finished export while the render panel stays on the current queue
job.

## Open files in separate players

Right-click a single export and choose **Open** to play it in the system's
default app. To compare several exports side by side, use **Ctrl + click** to
select them and choose **Open files (N)** from the context menu. Dismiss the
information dialog to open one independent Steempeg player window per file.

**Open in folder** reveals the export in your file manager. With several
files selected, Steempeg groups them by their containing folders.

<!-- Screenshot: assets/screens/rendered/multi-select-menu.png — Select two exports and open their right-click menu. Include both outlines and the Open files (2) and Open source clip entries. -->

## Find the original Steam clip

Right-click an export and choose **Open source clip**. Steempeg shows this
action for a single file when its export metadata points to a Steam recording
that is still on disk. With several exports selected, choose which recording
to open from the submenu. Entries whose source is unavailable appear disabled.

## Change where exports are stored

1. Open **Rendered videos** and click **Records folder…** in the footer.
2. Select the directory for future exports. You can also set it in the
   **Export** section of **Settings → General**.
3. Use **Refresh** to rescan. The arrow beside **Refresh** offers a refresh
   for the active library only.

Changing the directory leaves existing exports where they are. When you
switch between custom folders, the old custom folder falls out of the scan
unless it is the default `rendered_videos` directory. When exporting outside
`rendered_videos`, the result dialog's **Open in Steempeg** button is limited
to files in the default directory. To preview a file from your active custom
folder, open its card in **Rendered videos**.

For the destination and file options in the render panel, see
[Export Settings](../render/render-settings.md#export-settings).

## Delete finished exports

Right-click the selected export and choose **Delete file** or **Delete
files (N)**. The selected exports are permanently deleted from disk. Review
the filenames in the confirmation before proceeding. The confirmation is
controlled by **Settings → Advanced → Safety → Confirm before deleting clips
/ renders**.

<!-- Screenshot: assets/screens/rendered/delete-confirmation.png — Delete file confirmation for a single disposable export. Show the filename and buttons, then cancel. -->
