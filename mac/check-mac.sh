#!/bin/bash
# MusicBridge: Mac readiness check.
# Only reads things and prints what it finds. It changes nothing, installs nothing,
# and doesn't start any app. Run it in Terminal:  bash check-mac.sh
# Then paste the output to Claude (it has no personal info, but look it over first).

echo "== MusicBridge Mac check =="
echo

echo "-- Mac --"
echo "macOS $(sw_vers -productVersion)  ($(uname -m))"
sysctl -n machdep.cpu.brand_string 2>/dev/null
echo

echo "-- World of Warcraft --"
WOW="/Applications/World of Warcraft"
if [ -d "$WOW" ]; then
  echo "WoW folder found: $WOW"
  for d in "$WOW"/_*_; do
    [ -d "$d" ] || continue
    echo "  game version folder: $(basename "$d")"
    if [ -d "$d/Interface/AddOns/SpotifyBridge" ]; then
      v=$(grep -m1 '^## Version' "$d/Interface/AddOns/SpotifyBridge/SpotifyBridge.toc" 2>/dev/null)
      echo "    MusicBridge addon installed  $v"
    else
      echo "    MusicBridge addon not installed here"
    fi
  done
else
  echo "No WoW folder in /Applications (if it's somewhere else, tell Claude where)"
fi
echo

echo "-- Music apps (only asks apps that are already open) --"
for app in Spotify Music; do
  if [ -d "/Applications/$app.app" ] || [ -d "/System/Applications/$app.app" ]; then
    running=$(osascript -e "application \"$app\" is running" 2>/dev/null)
    if [ "$running" = "true" ]; then
      song=$(osascript -e "tell application \"$app\" to if player state is playing then (name of current track) & \" - \" & (artist of current track)" 2>&1)
      echo "$app: open. Now playing: ${song:-(nothing playing)}"
    else
      echo "$app: installed, not open (open it and play a song, then run this again)"
    fi
  else
    echo "$app: not installed"
  fi
done
echo

echo "-- Tools --"
if xcode-select -p >/dev/null 2>&1; then
  echo "Apple command line tools: installed"
  python3 --version 2>&1
else
  echo "Apple command line tools: not installed (Python not checked, to avoid an install popup)"
fi
echo
echo "== done =="
