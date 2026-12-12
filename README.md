# Hoardr

![Hoardr pixel-art studio](docs/hoardr-banner.jpg)

Most producers end up as sample hoarders with tens of thousands of samples and synth presets scattered across downloaded packs, user folders, and external drives. Finding the right kick or pad is only half the problem — once you find it, you still want to hear it in context, chop it into a new pattern, or throw a rough groove together before committing to a full DAW session.

Hoardr puts all three steps in one local studio app: **Browse**, **Reroll**, and **Resample**. It reads the folders already on your disk and never moves, renames, or deletes your files.

## What's inside

### Browse
Your sample and preset library in one searchable list.

- **Fast search and tagging:** Match words in the filename, folder, or pack in any order ("techno kick" finds kicks inside a Hard Techno pack). Filter by sound role (kick, clap, bass, 808, pad, keys, loop, and so on), exclude tags with `−`, combine genres, and narrow by length, BPM, or key.
- **Samples and Serum presets together:** Switch between **All**, **Samples**, and **Presets**. Hoardr indexes audio files alongside `.fxp` (Serum 1), `.SerumPreset`, `.vstpreset`, and `.adv` files. Clicking an uncached Serum preset renders a 1-bar preview on demand and caches it for next time.
- **Pitch, tempo, and repeat:** Pitch-shift to a target key (relative keys stay put), switch speed (`½×`, `1×`, `2×`), or set a Repeat grid from a 16th note up to 4 bars.
- **DAW drag and Hoarder Link:** Drag any row straight into Ableton (pitched, tempo-matched, and trimmed to your Repeat setting) or right-click to copy the modified WAV. Connect [Hoarder Link](https://github.com/russell-merrick/hoarder-link) on a MIDI track in your DAW to lock previews to the live host tempo and playhead.
- **Bundles:** Drag samples and presets into named Bundles in the right sidebar (`Ctrl+Z` / `⌘Z` to undo). Bundles double as saved sessions for Reroll.
- **Hoard folder browser:** Open the folder icon in the header to browse indexed directories, reveal them in Explorer or Finder, or hide folders from search results without touching disk.
- **Keyboard shortcuts:** `Space` play/stop, `↑`/`↓` previous/next, `/` focus search, `F` favorite, `R` random match, `Esc` close menus.

### Reroll
An 8-track groove sketchpad fed directly by your Hoardr library and Bundles.

- **Instant grooves from your own sounds:** Pick a genre, BPM, key, and bar count to roll an 8-track loop combining drums, audio loops, and live-rendered Serum 1 & 2 presets.
- **Tied to Bundles:** Load any Bundle from Browse straight into Reroll, swap individual tracks, edit MIDI clips, lock tracks you like, and save the session back to your Bundle.
- **Export:** Bounce individual stems, MIDI clips, or the full loop to drop into your DAW.

### Resample
A live sample chopper and pitch-aware sequencer for turning any sound into a new loop.

- **One-click handoff:** Click **✂️ Resample** on the Browse player bar (or right-click a sample) to load it straight into Resample, or pull a random pitched sample from your library.
- **Chop, sequence, and bounce:** Detect pitch and transients, reshape the pattern with the sequencer and helm controls, audition live at your target BPM and key, and bounce the result back out.

### Studio-wide
- **Consistent themes:** Dark, Amber, Light, Neon, and Rainbow themes — plus font scaling (80% to 160%) — stay in sync across Browse, Reroll, and Resample.
- **Non-destructive catalog:** Everything lives in a local SQLite database (`library.db`) and `roots.json` (neither is tracked in git). Offline drives are skipped cleanly without wiping their catalog entries.

## Run from source

Needs Python 3.12 and [ffmpeg](https://ffmpeg.org/) on `PATH` (used for pitch shifting, time stretching, and format transcoding). Serum preset rendering uses `dawdreamer` and an installed Serum / Serum 2 VST3 if present.

1. Copy `roots.example.json` to `roots.json` and list your sample and preset folders (`~` expands to your home directory). Keep the `downloads`, `curated`, and `user_library` IDs if you want duplicate priority (`downloads` beats `curated`, and both beat other folders). Leave DAW project folders out.
2. Install dependencies and start the server:

```powershell
python -m pip install -r requirements.txt
python -m hoarder
```

Or run `run.bat`, then open http://127.0.0.1:8770.

### App window launchers
- **Windows:** Run `launch.vbs` (or point a desktop shortcut at it). It starts the server if http://127.0.0.1:8770/api/status is down and opens a standalone Edge app window with no tabs or address bar, remembering window size and position. Closing the window leaves the server running.
- **macOS:** Double-click `Hoarder.app`. It starts the server the same way and opens an Edge or Chrome app window (falling back to your default browser). On first run you may need Right-click -> Open, or `chmod +x Hoarder.app/Contents/MacOS/launcher`.

## How BPM and key parsing work

Tempo is read from the filename (`125bpm`, `125 BPM`, or a bare `125` on a loop). Key is read from the filename or folder (`Am`, `Amin`, `A minor`). A lone capital letter on a drum hit is treated as a take letter rather than a musical key.

## License

MIT — see [LICENSE](LICENSE).
