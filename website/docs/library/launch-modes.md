# Launch modes

How Steempeg loads the Clips Manager when it starts. Pick the mode in
**Settings → Performance → Library startup → On launch**.

![On launch list in Settings → Performance → Library startup](../assets/screens/library/launch-mode-setting.png){ width="560" }

| Mode | What happens on launch | Good for |
|---|---|---|
| **Progressive** (default) | Shows placeholders and loads cards as you scroll | Everyday launches and big libraries |
| **Quick** | Rescans clip folders and reuses saved health results | Finding new clips without rechecking every recording |
| **Full** | Rescans folders, checks every clip with ffprobe, and refreshes game icons and names | After moving or repairing many clips |
| **Skip** | Opens the list saved in the last session | Libraries that rarely change |

---

The picker includes a short explanation of each mode and can show measured
startup times from previous launches. Compare modes on your own library
because drive speed and the number of clips affect the result.

## Progressive

The Clips grid shows a placeholder for every clip almost instantly. Real
ClipCards are built only for what is on screen, plus a quiet fill in the
background while you are idle.

- A card that has loaded **stays loaded**, so scrolling back is smooth.
  Scrolling into a new stretch of the library can hitch for a moment while
  those cards are built.
- Clip durations and posters fill in after the list is up.
- **Refresh** and **adding a clips folder** always run a Full scan, even while
  Progressive is selected. Progressive only applies to the launch itself.

## Quick

Rescans every clip folder, so new and deleted clips show up correctly, but
reuses the health results saved from earlier checks instead of running
ffprobe again. Cards are still built only for the screen you are looking at.

## Full

The most thorough mode, and the slowest.

1. Rescans every clip folder.
2. Runs the full health check on every clip, including the ffprobe open test
   (see [Clip health](clip-health.md)).
3. Once the list is painted, refreshes **game icons**, then **game names**,
   from Steam.

!!! note "First launch is always Full"
    When Steempeg finds your Steam recording folders by itself on the very
    first launch, it runs Full **once**, whatever mode is selected. Later
    launches go back to your chosen mode.

## Skip

Steempeg saves the Clips list at the end of each session
(`cache/clips_library_cache.json`). Skip paints that saved list, then quietly
adds clips that appeared since.

Rendered Videos and Screenshots come back from their own saved lists too.

!!! warning
    With a large library Skip often feels as slow as a real scan, because
    every saved card still has to be painted. Progressive is usually faster.

---

## Doing a full pass by hand

You do not need to switch modes to refresh. The **Refresh ▾** menu under the
Clips grid has:

![Refresh menu with Refresh Clips Manager, game icons, game names and clip health](../assets/screens/library/refresh-menu.png){ width="460" }

| Item | What it does |
|---|---|
| **🔄 Refresh Clips Manager** | Full rescan of all clip folders |
| **🖼️ Refresh game icons from Steam…** | Re-downloads game icons |
| **🏷️ Refresh game names from Steam…** | Re-fetches game names |
| **🩺 Re-check clip health (ffprobe)…** | Full health check on every clip, with the ffprobe open test |
