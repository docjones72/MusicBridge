# MusicBridge 1.1.0

**SpotifyBridge is now MusicBridge.** It works with Spotify, Apple Music and YouTube Music, so the old name no longer fit. Your addon settings and keybinds carry over: the addon folder keeps its original name.

## Downloads

| What | Where |
|---|---|
| Companion app for Windows | `MusicBridgeCompanion.exe`, attached below |
| WoW Forever addon | CurseForge: search **MusicBridge** in the CurseForge app (it updates on its own) |

**Update both.** The new addon needs the new companion for compact view and volume.

**SHA-256 of `MusicBridgeCompanion.exe`:**

```
8E87C872A722A58650379E46781F2BB07E6FAD1933010E6D98A8F1A54A5FE7D6
```

To check your download, run this in PowerShell in the folder you saved it to. It should print the same value:

```powershell
(Get-FileHash .\MusicBridgeCompanion.exe -Algorithm SHA256).Hash
```

## What's new

**Music sources**
- Choose **Spotify**, **Apple Music** or **YouTube Music** (the installed app). The companion asks the first time it opens; change it any time under **Music source** or from the tray menu.
- If your music app isn't running when the companion opens, it offers to start it.

**Volume**
- Volume **−** / **+** buttons on the song window, plus **Music Volume Up / Down** keybinds.
- Steps follow loudness and never go fully silent.
- Changes only the music app's volume, never WoW's or your system's, and puts it back when WoW closes.

**New song window**
- Cleaner flat look with icon buttons.
- **Compact view:** a small window where long titles scroll (`/mb compact`, or the – button).
- **Settings window** (the cog or `/mb config`): opacity, compact view, lock, minimap button, combat mode, refresh timer, welcome tips and reset. Shift-click the minimap button to open it.

**Update reminders**
- The companion checks GitHub about once a day and shows **Update available** in its window, its tray menu and in game. Turn it off with **Check for updates** in the tray menu.
- After the addon updates, a one-time window reminds you to update the companion too (`/mb updated` shows it again).

**Smaller things**
- New `/mb` and `/musicbridge` commands (`/sp` still works).
- The companion tells you to check the addon is enabled if it can't see it in game.
- Fixed the addon's description in the AddOns list and the `/mb reset` message.

## Good to know

- **Windows SmartScreen** may warn on first launch because the app isn't code-signed yet. Choose **More info → Run anyway** if the checksum matches.
- The companion reads only a 2x2 pixel square in the top-left corner of the game screen. It never reads WoW's memory, game files or network traffic, and never sends input to the game. See the README for the full explanation.
- Not affiliated with, endorsed by or approved by Blizzard Entertainment, Spotify AB, Apple Inc. or Google LLC.

## Help and feedback

Join the [MusicBridge Discord](https://discord.gg/WDmQR4nfG9) and post in **#help**. Include your addon version (`/mb version`), the companion version (in its window title) and the last lines of `companion.log`.

MusicBridge is free. Tips are welcome on [Ko-fi](https://ko-fi.com/musicbridgewow) but never expected, and they don't unlock anything.
