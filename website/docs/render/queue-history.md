# Render Queue and History

Use the **Render Queue** to save several export jobs and run them in order.
Each job has its own source clip, Trim range, render settings, and output
path. **Render History** keeps the results of finished exports and batches.

## Add clips to the queue

1. Select the clip in **Clips Manager**. If you want a highlight, set its
   [Trim range](../player/player.md#trim-a-clip) before adding it.
2. Set the output in [Render Settings](render-settings.md).
3. Right-click the clip and choose **Add to queue**. You can also select
   several clips and choose **Add to queue (N)** from the context menu.
4. Review the jobs in the **Render Queue** panel. If **Hover Render Queue**
   is enabled in Desktop, move the pointer to the queue-side edge of the
   window. In Portable, open **Render** to see the queue beside the settings.
   Select a card to review or change its settings before starting the batch.

An unverified **Dead** clip is skipped when you add a selection. See
[Repair & salvage](../library/repair-salvage.md) for what you can recover.
If you add another job for the same clip, check its Trim range. A duplicate
starts without the Trim range from the other queued job, so you can set up
a different cut.

<!-- Screenshot: assets/screens/render/add-to-queue.png — Clips Manager with two clips selected and Add to queue (2) visible in the context menu. -->

## Edit and reorder jobs

Select a job card or right-click it and choose **Select in editor**. The
player, Trim controls, and Render Settings follow that job. Use the card
summary to verify the clip and preset, then check **Export Settings** for
the filename and folder.

Drag cards up or down to change the order while the batch is idle.
Use **Remove from queue** to drop a single job or **Clear** to empty the
queue. Removing a job leaves its source clip and any existing export on disk.
The queue is saved across app restarts.

**Leave** keeps the jobs and returns the main controls to the current
library clip. Use it when you want to make a one-off export before running
the batch. **Resume** returns the controls to the queue. Press the render
button when you are ready to start.

<!-- Screenshot: assets/screens/render/queue-edit.png — three numbered jobs with one selected, Render Settings open for the selection, and Leave visible near the render controls. -->

## Run a batch

1. Open or resume **Render Queue** and confirm the jobs are in the right
   order.
2. Press **Render Queue (N)** in the Desktop render controls or **Start
   Queue (N)** in Portable. Steempeg runs pending jobs from top to bottom.
3. Watch the progress strip and the status on each card. **Pause** pauses
   the active encode where supported, **Cancel** stops it, and **Logs**
   opens the render log.
4. Check the result cards when the batch finishes. Each card shows the
   outcome for its clip. Use **Details** on a failed job to inspect the
   error before adding the clip again.

The batch results are saved to **Render History** before the finished
batch leaves the queue.

<!-- Screenshot: assets/screens/render/batch-results.png — Batch render complete with a finished export, its output path and Open Render History. A mixed-result batch can also show the Details action. -->

## Find an export in Render History

Open the **Render History** button in the queue panel or choose
**Open Render History** in a render completion dialog. Select the action
you need on the result card.

| Action | What it opens |
|---|---|
| **Open folder** | The export's location in your file manager |
| **Open file** | The file in your system player |
| **Rendered videos** | A preview in Steempeg |
| **Details** | Job information for a failed export or an output that is unavailable |
| **Source clip** | The Steam clip in Clips Manager, if the source folder still exists |

After a single render you can also use the arrow beside **Play** in the
completion dialog and choose **Open in Steempeg**. **Clear all** in Render
History clears the saved history entries. The exported files stay on disk.

<!-- Screenshot: assets/screens/render/history.png — Render History with one finished batch, result cards and their available actions. -->

## Find files to clean up with Smart Deletor

In the desktop Render Queue panel, press **+** and open **Smart Deletor**.
Choose whether to look in **Clips**, **Rendered videos**, or both. Use
rules such as **Larger than**, **Older than**, **Game**, or **Clips already
rendered** and press **Find**.

Review the matches and select only the items you want to remove. A card's
context menu lets you **Preview in player** or **Open in folder** before
you decide. The default **Recycle** action sends the selection to the
Recycle Bin. **Delete permanently** skips the bin, so check the selection
and count again before confirming.

<!-- Screenshot: assets/screens/render/smart-deletor.png — Smart Deletor showing a scan with both source filters, the matches and selected count, and Delete permanently unchecked. -->
