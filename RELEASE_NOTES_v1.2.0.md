# MusicBridge 1.2.0

New options, better setup help, and fixes. Update **both** the addon (CurseForge) and the companion app (`MusicBridgeCompanion.exe` below). Your settings and keybinds carry over.

## New
- **Text colours:** pick the title and artist colours in Settings (green, steel blue, teal, lavender, amber, white, light grey or your class colour). The button hover colour follows the title colour.
- **Window size:** small, standard or large, in Settings.
- **Mute key:** mute and unmute your music app with a keybind or `/mb mute`. It's unmuted again when WoW closes.
- **Setup help:** if the companion app isn't installed, a one-time window shows the download link. `/mb download` opens it again.
- **"Not running" message:** if the companion app isn't running, the song window says so instead of showing an old song.
- **Version check:** `/mb version` shows the addon and companion app versions, so future updates can tell you when the companion needs updating.

## Fixed
- The companion now works with WoW in **windowed mode** and on a **second monitor**.
- The corner signal stays exactly 2x2 screen pixels at any UI scale, so ElvUI and other UI packs can't throw off the companion.
- Old songs no longer show up after the companion is closed while WoW is open.

## After updating
Start the new companion app first, then restart WoW once (a `/reload` isn't enough the first time).

## Checksum
SHA-256 of `MusicBridgeCompanion.exe`: `c75a6ad35b2136329a079eacda5c50962d4e856bf180c8e1c79b2846e8693c7d`

Questions or problems: the MusicBridge Discord, #help.
