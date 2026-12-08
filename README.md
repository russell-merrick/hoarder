# Hoarder

A sample browser for the files already on your disk. Downloaded packs and any other folders you add show up in the same list.

Hoarder only reads those folders. It never moves, renames, or deletes the audio.

## Run

Needs Python 3.12 and [ffmpeg](https://ffmpeg.org/) on `PATH` (pitch and tempo use it).

```powershell
python -m pip install -r requirements.txt
python -m hoarder
```

Or run `run.bat`, then open http://127.0.0.1:8770.

To open it as a window, run `launch.vbs` in this folder. A desktop shortcut can point at that file. It starts the server when http://127.0.0.1:8770/api/status is down, then opens Edge with no tabs or address bar. The first open is 1280×800. Later opens reuse the size and position saved for that window. Closing the window leaves the server running.

On a Mac, double-click `Hoarder.app` in this folder. It starts the server the same way and opens an app window in Microsoft Edge or Google Chrome, and it remembers the window the same way. The first launch may need a right-click and Open. If macOS says the app is damaged, run `chmod +x Hoarder.app/Contents/MacOS/launcher`. Without Edge or Chrome it opens a browser tab.

List your sample folders in `roots.json` first. Copy `roots.example.json` to `roots.json` and change the paths (`~` expands to your home folder). Keep the ids: `downloads`, `curated` and `user_library` decide which copy of a duplicate is shown. `downloads` wins over `curated`, and both win over any other folder. Leave project folders out. A folder that is offline is skipped; its files stay in the catalog until the drive is back and you rescan.

## What you can do

- Search by words in the name, folder, or pack, in any order. "techno kick" finds kicks in a Hard Techno pack. Results start in a session-shuffled order; click File name, BPM, Key, or Time to sort.
- Filter with sample tags (kick, clap, perc, bass, 808, pad, keys, loop, and so on) and genre tags. Click the `−` beside a sample tag to exclude it from the results. Open Genre and check the ones you want; several genres at once mean all of them. Click a tag under a sample to toggle that filter.
- Switch between All, Samples, and Presets. Hoarder indexes `.vstpreset` and `.adv` files alongside audio and plays their preview WAVs from `~/.abl/previews` (or `ABL_PREVIEW_DIR`) when present.
- Star a row (or press `F`) to favorite it, and toggle Favorites to filter to starred items. A `+` on a row adds or removes its sample and genre tags. Rescans keep both favorites and tag edits. Tagging one duplicate row does not tag the other.
- Limit by length, BPM, and key. Tempo is a range beside length, or type an exact BPM and press Enter.
- Open the folder button (Hoard) in the header to browse your indexed folders, open a folder in Explorer or Finder, or uncheck folders to hide them from search results. Folder exclusions persist across rescans and never touch the files on disk.
- Drag any row into the Bundle sidebar (or right-click it) to collect samples and presets into named bundles. Click Bundle to show or hide the sidebar, and press `Ctrl+Z` (`⌘Z` on macOS) to undo adding, removing, or deleting.
- The player sits at the bottom: Play, sample name, time, volume and mute, Speed (`½×`, `1×`, `2×`), Repeat, To key, and the waveform. Shortcuts: `↓`/`↑` play the next and previous sample, `Space` plays and stops, `/` focuses search, `F` toggles favorite, `R` plays a random match, and `Esc` closes menus. Clicking the waveform does not seek.
- Repeat restarts the sample on that grid, from a 16th note up to 4 bars, including when the file is already a loop. In 4/4, 1 bar is four beats. Copy modified and dragging a row both export that slice, with a suffix such as `1bar` in the filename. The original file on disk is not changed.
- Drag a row into Ableton. On both Windows and macOS, the drop is the same prepared file as Copy modified: pitched, tempo-matched, speed-adjusted, and trimmed to Repeat.
- To key changes pitch only. Pick major or minor. A relative key already fits, so an A minor loop in C major doesn't move. If Ableton has a saved set and Hoarder Link is not connected, loops with a BPM also match that set's tempo.
- The link mark turns green when Hoarder Link is connected. Clicking it does nothing. While it is connected, the preview plays in Live. Stopping Live's transport pauses it and the button returns to Play. Starting the transport again resumes that preview. Pressing Stop in Hoarder does not resume on the next transport start.
- The gear holds the theme (Dark, Light, Neon, Rainbow), font size (80% to 160%, remembered in this browser), hiding duplicates, and rescan. A duplicate is the same filename and the same file size. The header shows how many match the filters, over that catalog.
- Right-click a row to Open in Explorer (Show in Finder on macOS), Copy modified, or add it to a bundle.

Tempo comes from the filename: "125bpm", "125 BPM", or a bare 125 on a loop. Key comes from the filename or folder: "Am", "Amin", "A minor". A lone capital letter on a drum is read as a take letter, not a key.

The catalog is a local SQLite file, `library.db`, created on first run. It is not in this repo, and neither is `roots.json`.

## Future work

Sample tags are still a short list read from the filename and folder. Crash and ride both become Cymbal. Piano, organ, and Rhodes all become Keys.

A full instrument list is larger than the ten links on each family of a browse page. Keys is its own instrument. Crash and rides sit under cymbals. Bass, fx, fills, chords, leads, pads, and plucks are functional tags. Closed, open, and sub are sonic tags. There is no public classification API for that list.

Next step is to tag files with that fuller instrument list, and keep functional and sonic tags separate, still from the filename and folder.

Skins, later. A person should be able to make their own look for the page: a background image, plus colors for the panels, text, and tags. The built-in light and dark themes stay. A skin does not change search, tags, or playback.
