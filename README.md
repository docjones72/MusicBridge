# MusicBridge — WoW Addon & Windows Companion

*Formerly SpotifyBridge.*

**Created by:** Docjones72
**Support & Feedback:** [Discord](https://discord.gg/WDmQR4nfG9) (`#help`)
**Version:** addon 1.5.0, companion app 1.4.0  |  **License:** MIT  |  [Code signing policy](CODE_SIGNING_POLICY.md)

Display the song you're playing in **Spotify, Apple Music or YouTube Music** (title, artist, album art and song time) inside **World of Warcraft**, and control playback and music volume using in-game buttons, a minimap button, or custom keybinds — no Alt-Tabbing required. Works in **Forever, retail, Classic Era, Anniversary and Mists of Pandaria Classic**.

---

## Why I Made MusicBridge

I got tired of Alt-Tabbing out of WoW every time I wanted to skip a song, pause, or see what was playing. MusicBridge is for music lovers who want easier access to their music while they play: see the current track and change it right from the game, without leaving it.

---

## Screenshots

**Your music app closed:** when the companion opens, it offers to start Spotify, Apple Music or YouTube Music, whichever you picked.

![Companion app showing "Spotify not running"](docs/images/1-music-not-running.png)

![Start Spotify question](docs/images/2-start-prompt.png)

**Running:** the companion keeps a list of the songs it has sent to the game.

![Companion app running](docs/images/3-companion-running.png)

**In game:** the current song, with volume, Prev / Play / Next, compact view and settings buttons.

![In-game song window](docs/images/4-song-window.png)

**Compact view:** a smaller window; long titles scroll.

![Compact song window](docs/images/5-compact-view.png)

**Settings:** opacity, compact view, window size, title and artist colours, lock, minimap button, combat behaviour and refresh timer. Open it with the cog or `/mb config`.

![MusicBridge settings window](docs/images/6-settings.png)

**Keybinds:** bind Next Track, Previous Track, Play / Pause, Toggle Window, music volume and Mute / Unmute Music under **Esc → Options → Keybindings → MusicBridge**.

![MusicBridge keybindings in the WoW Options menu](docs/images/7-keybindings.png)

---

## Disclaimer & Important Notices

* **Supported WoW versions:** Forever, retail, Classic Era, Anniversary and Mists of Pandaria Classic. Versions other than Forever need companion app 1.4.0 or newer.
* **Not Affiliated With Blizzard, Spotify, Apple or Google:** MusicBridge is an independent, fan-made community tool. It is not endorsed by, affiliated with, sponsored by, or reviewed or approved by Blizzard Entertainment, Spotify AB, Apple Inc. or Google LLC.
* **How In-Game Communication Works (ToS Transparency):**
  * World of Warcraft addons cannot read external files while the game runs and cannot open network connections. The only way an addon can show outside content is an image file in its own folder. WoW also caches images by file path, so a changed file is not picked up until the UI reloads.
  * To work within that, the companion app writes `.tga` song images into the addon's `Slots` folder ahead of time, using a pool of 4,000 numbered files (`slot_1.tga` … `slot_4000.tga`). The **addon itself** moves to the next slot on its own events: after you press Prev / Play / Next, when combat ends, after a loading screen, when a song ends, and on an optional timer (default every 10 seconds). Unused slots are tiny blank 1x1 images. Each slot also has a small image with the album cover, and two blank images whose *sizes* tell the addon how long the song is and when it started.
  * The addon draws a `2x2` pixel square in the top-left corner of the game screen (`0,0`). While idle it shows the addon's current slot number as a color. When you click **Prev**, **Play**, **Next**, or volume **−** / **+** (or press a bound key), it briefly flashes red, green, blue, white, yellow or magenta instead. The companion app reads only those 4 screen pixels, and only to learn the current slot and to see those button presses.
  * The companion app controls your music app through the Windows media-session interface (play/pause, next, previous). Volume changes use the music app's own slider in the Windows volume mixer, never WoW's or your system volume, and the companion puts it back the way it was when WoW closes. It does not send any keyboard or mouse input to the game.
  * **Update check:** about once a day the companion asks GitHub for the latest release number, so it can tell you when an update is out. Nothing about you or the game is sent. Turn it off from the tray menu (**Check for updates**).
  * **No Memory Reading or Game Injection:** MusicBridge never reads or modifies WoW's process memory, game files, or network packets. It does not use any game data such as your character, chat, or inventory, and it never automates gameplay or character actions. The addon uses combat and loading-screen events only as a signal for *when* to load its next image.
* **Windows SmartScreen / Antivirus Notice:** Because `MusicBridgeCompanion.exe` is distributed as a standalone Windows executable without paid EV signing, Windows Defender SmartScreen may display a prompt on first launch or new releases. Click **More info -> Run anyway** if you downloaded it from the official source. Each release lists the file's SHA-256 checksum; in PowerShell, `Get-FileHash .\MusicBridgeCompanion.exe` should print the same value.
* **Use at Your Own Risk:** This software is provided "as is," without warranty of any kind.

---

## Where Files Go

* **Companion App Folder (e.g., `C:\MusicBridgeCompanion\`):** Place `MusicBridgeCompanion.exe` in its own dedicated folder — not inside `Interface\AddOns\`.
* **Addon Folder (for example `...\World of Warcraft\_forever_\Interface\AddOns\SpotifyBridge\`):** Installed and updated automatically via **CurseForge**. The folder keeps its original name, so existing installs and settings carry over.
* **Companion Log (for troubleshooting):** `%APPDATA%\SpotifyBridgeCompanion\companion.log`

---

## Installation & Setup

### 1. Install the Addon via CurseForge
1. Open the **CurseForge** app and select the World of Warcraft version you play.
2. Search for **MusicBridge** and click **Install**, or open the [MusicBridge CurseForge page](https://www.curseforge.com/wow/addons/spotifybridge).
3. Launch the game and confirm **MusicBridge** is enabled on the **AddOns** screen (or type `/reload` in chat).

### 2. Install & Run `MusicBridgeCompanion.exe`
1. Download `MusicBridgeCompanion.exe` from the [latest GitHub release](https://github.com/docjones72/MusicBridge/releases/latest) and place it in a dedicated folder on your PC (for example, `C:\MusicBridgeCompanion\MusicBridgeCompanion.exe`). Avoid running it out of a temporary browser download folder.
2. If Windows Defender SmartScreen appears on first launch, select **More info -> Run anyway**.
3. Start the companion **before** WoW if you can. On launch, with WoW closed, it resets all slot images to blanks. If WoW is already open, it leaves the existing files alone.
4. The first time it opens, the companion asks which music player you use: **Spotify**, **Apple Music** or **YouTube Music**. Change it any time under **Music source** or from the tray menu.
5. Open your music app and start playing a track. If it isn't running when the companion opens, the companion offers to start it. The companion detects your playback and fills the next slots in:
   ```text
   ...\World of Warcraft\_forever_\Interface\AddOns\SpotifyBridge\Slots\
   ```
6. The companion finds the addon in every WoW version you have and follows whichever game you launch. If it can't find it, point the app at your `SpotifyBridge` addon folder.
7. **Keep it out of the way:** minimize the companion and it hides in the system tray (the icons by the clock, or under the **^** arrow). Left-click the tray icon to bring the window back, or right-click it to quit. The window's **X** button asks whether to quit or minimize to the tray; tick **Remember my choice** to skip the question, and change it later from the tray menu.
8. **Optional:** right-click the tray icon → **Start with Windows**, so it's always ready before you launch WoW. It starts quietly in the tray. Untick it to turn it off, or switch it off in Windows **Settings → Apps → Startup**.

---

## Album Art & Song Time

* The window shows the album cover and a progress bar. Full view also shows the time played and the song's length.
* Turn either one off in Settings (**Album art**, **Song time**).
* Both need companion app 1.4.0 or newer. After updating, start the companion first, then restart WoW once.
* If your music app doesn't report a cover or its position to Windows, you'll see a placeholder picture or no bar.

---

## Music Sources & Volume

* **Spotify** and **Apple Music:** the Windows apps.
* **YouTube Music:** the installed app only, not a browser tab. Install it from music.youtube.com in Chrome or Edge (the **Install** icon in the address bar), or use the YouTube Music desktop app.
* **Volume − / +** change the music app's volume in steps that follow loudness, and never go all the way to silent (use ⏯ for that). This is the app's slider in the Windows volume mixer, so the music app's own slider won't move. When WoW closes, the volume goes back to where it was.
* **Mute** (a keybind or `/mb mute`) mutes and unmutes the music app the same way, and it's unmuted again when WoW closes.
* YouTube Music installed from Chrome or Edge plays through the browser, which Windows can't adjust on its own, so the volume buttons leave it alone. The YouTube Music desktop app works.

---

## How Updates Work

The song window refreshes when:

* you press **Prev**, **Play**, or **Next** (about 2.5 seconds later, to let your music app change tracks),
* combat ends, or you zone / pass a loading screen,
* a song reaches its end,
* the optional timer fires (default every **10 seconds**, change it with `/mb auto <seconds>`),
* you show the window, or run `/mb sync`.

A song that changes on its own will show at the next of these. The addon does not poll your music app itself, since addons cannot talk to outside programs.

---

## The Slot Pool & Reloads

Each refresh uses one slot, so the pool of 4,000 lasts roughly 11 hours at the default 10-second timer. WoW remembers each image by file name, so the pool can only be reused after a UI reload.

| Pool used | What you'll see |
|---|---|
| 90% | A short yellow message in the song window: type `/reload` soon |
| 98% | A short orange message: type `/reload` now |
| 100% | A red message stays up and refreshes stop until you `/reload` |

After a `/reload` the counter starts again from the beginning. Logging out and back in restarts it too.

---

## Slash Commands

| Command | What it does |
|---|---|
| `/mb` | Show or hide the window |
| `/mb help` | List commands |
| `/mb config` | Open the settings window (or click the cog) |
| `/mb compact` | Switch between full and compact view |
| `/mb mute` | Mute or unmute your music app |
| `/mb download` | Open the companion app download window |
| `/mb welcome` | Show the first-run tips window again |
| `/mb updated` | Show the "MusicBridge was updated" reminder again |
| `/mb lock` | Lock or unlock window dragging |
| `/mb combat` | Cycle combat mode (fade / hide / off) |
| `/mb minimap` | Show or hide the minimap button |
| `/mb auto <seconds>` | Set the auto-refresh timer (minimum 5, `0` = off) |
| `/mb status` | Show the addon version, current slot, pool usage, and timer |
| `/mb version` | Show the addon and companion app versions |
| `/mb sync` | Load the next slot now |
| `/mb reset` | Reset opacity, compact view and the minimap button |

---

## Troubleshooting

* **Companion says "Can't see the addon":** make sure MusicBridge is enabled on WoW's **AddOns** screen, then `/reload`.
* **The window says the companion isn't running:** start `MusicBridgeCompanion.exe`, then press play or skip in game.
* **Nothing shows up:** Make sure the companion is running and your music app is playing. Run `/reload` once. Check that nothing covers the top-left corner of the screen, and that WoW runs on your primary monitor in windowed or borderless mode.
* **Old song still showing:** `/reload`. WoW can hold a cached image until the UI reloads.
* **Window is blank after a `/reload`, relog, or starting the companion late:** wait for the next refresh, or press **Next**.
* **Something else is wrong:** post the last lines of `%APPDATA%\SpotifyBridgeCompanion\companion.log` in **#help** on the [Discord](https://discord.gg/WDmQR4nfG9), and include the addon version (`/mb version`) and the companion version (`/mb version` shows both).

---

## Building From Source

The companion app is plain Python, so you can run or build it yourself on Windows:

```powershell
python -m pip install -r requirements.txt
python MusicBridgeCompanion.py          # run it directly
python build_exe.py                       # build dist\MusicBridgeCompanion.exe
python build_exe.py --onedir              # or a folder build in dist\onedir\
```

Official builds are made by GitHub Actions from this repository (see `.github/workflows/build.yml`), so each download can be traced back to the source code here.

---

## Code signing policy

Free code signing provided by [SignPath.io](https://about.signpath.io), certificate by [SignPath Foundation](https://signpath.org)

Only the companion app is signed, and only builds made by GitHub Actions from this repository. Who can approve signing, and what the app does and doesn't send over the network, is in the [code signing policy](CODE_SIGNING_POLICY.md).

---

## Support the Project

MusicBridge is free and will stay free for everyone. If it has made your sessions better and you would like to say thanks, a tip is appreciated but never expected. Tips do not unlock anything.

[![Support me on Ko-fi](https://img.shields.io/badge/Support%20me%20on-Ko--fi-72a4f2?style=for-the-badge&logo=ko-fi&logoColor=white)](https://ko-fi.com/musicbridgewow)

## License

MusicBridge is released under the **MIT License** (see `LICENSE`). Copyright (c) 2026 Docjones72. The logo and icon artwork are not covered by the license; please ask before reusing them.
