# Code signing policy

Free code signing provided by [SignPath.io](https://about.signpath.io), certificate by [SignPath Foundation](https://signpath.org)

## What is signed

Only `MusicBridgeCompanion.exe`, the Windows companion app built from this repository. It is built by GitHub Actions on GitHub-hosted runners (see [`.github/workflows/build.yml`](.github/workflows/build.yml)) straight from the source code in this repository, and then sent to SignPath for signing. Nothing built on a personal computer is ever signed.

The WoW addon is not signed: it is plain Lua and is distributed through CurseForge.

## Team roles

MusicBridge is maintained by one person.

- Committers and reviewers: [Docjones72](https://github.com/docjones72)
- Approvers: [Docjones72](https://github.com/docjones72)

Every signing request is approved by hand. Changes from anyone else (pull requests) are reviewed by the maintainer before they are merged. The maintainer uses multi-factor authentication for GitHub and SignPath.

## Privacy

This program will not transfer any information to other networked systems unless specifically requested by the user or the person installing or operating it.

The one network request the companion makes is an optional update check: once at start and once a day it asks GitHub (`api.github.com`) whether a newer MusicBridge release exists. Nothing about you, your music or the game is sent. You can turn it off in the tray menu ("Check for updates"). GitHub's own privacy statement applies to that request: <https://docs.github.com/site-policy/privacy-policies/github-general-privacy-statement>

Everything else stays on your PC. The companion reads the current song from Windows' media controls, writes song images into the addon's folder, and reads 4 pixels in the top-left corner of the screen to know when you press a MusicBridge button.
