# SpotifyBridge 1.0.0

First public release of SpotifyBridge: see the Spotify song you're playing inside **World of Warcraft: Forever** and change tracks without Alt-Tabbing.

## Downloads

| What | Where |
|---|---|
| Companion app for Windows | `SpotifyBridgeCompanion.exe`, attached below |
| WoW Forever addon | CurseForge: [curseforge.com/wow/addons/spotifybridge](https://www.curseforge.com/wow/addons/spotifybridge), or search **SpotifyBridge** in the CurseForge app |

**SHA-256 of `SpotifyBridgeCompanion.exe`:**

```
101E8C75E0FCDC68CB14BCC74587CA2C84E45FCB80952115CEEADD316C176A4E
```

To check your download, run this in PowerShell in the folder you saved it to. It should print the same value:

```powershell
(Get-FileHash .\SpotifyBridgeCompanion.exe -Algorithm SHA256).Hash
```

## What's in 1.0.0

**Addon**
- Welcome window on first login with setup steps and tips (`/sp welcome` shows it again)
- Song window showing the current track title and artist
- Prev / Play / Next buttons, a minimap button and an opacity slider
- Keybinds for Next Track, Previous Track, Play / Pause and Toggle Window (Esc → Options → Keybindings → SpotifyBridge)
- Fades or hides in combat (`/sp combat`)
- Refreshes after button presses, after combat, after loading screens, on chat activity and on an optional timer (`/sp auto <seconds>`, default 10)
- Warns at 90%, 98% and 100% of the 4,000-slot image pool so you know when to `/reload`
- Slash commands: `/sp`, `/sp help`, `/sp welcome`, `/sp lock`, `/sp minimap`, `/sp status`, `/sp version`, `/sp sync`, `/sp reset`

**Companion app**
- Reads the current song through the Windows media-session interface; no Spotify login or API key needed
- Finds your WoW Forever addon folder automatically, or lets you pick it with **Change Folder**
- Shows which addon folder it is writing to
- Offers to start Spotify if it isn't running
- Keeps a list of songs it has sent to the game
- Minimizes to the system tray; hover the tray icon to see the current song, right-click it to show the window, start Spotify or quit
- The X button asks once whether to quit or minimize to the tray, with a Remember my choice option
- Optional **Start with Windows** from the tray menu (off by default; starts quietly in the tray)
- Logs to `%APPDATA%\SpotifyBridgeCompanion\companion.log`

## Good to know

- **Windows SmartScreen** may warn on first launch because the app isn't code-signed. Choose **More info → Run anyway** if the checksum matches.
- The companion reads only a 2x2 pixel square in the top-left corner of the game screen. It never reads WoW's memory, game files or network traffic, and never sends input to the game. See the README for the full explanation.
- Keep nothing covering the top-left corner of the screen, and run WoW on your primary monitor in windowed or borderless mode.
- Not affiliated with, endorsed by or approved by Blizzard Entertainment or Spotify AB.

## Help and feedback

Join the [SpotifyBridge Discord](https://discord.gg/WDmQR4nfG9) and post in **#help**. Include your addon version (`/sp version`), the companion version (in its window title) and the last lines of `companion.log`.

SpotifyBridge is free. Tips are welcome on [Ko-fi](https://ko-fi.com/musicbridgewow) but never expected, and they don't unlock anything.
