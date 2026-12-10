Pecunia 1.0.0 - Windows x64 distribution

Extract the entire Pecunia folder before starting. Keep Pecunia.exe and
_internal together. Double-click Pecunia.exe. Your normal default browser
opens the interface; no Python or development tools need to be installed.
Pecunia has no window of its own: it works in the background while the
browser shows it. If it cannot start, a message box says why.

To stop, open the profile menu and choose Exit Pecunia. Closing the
browser alone leaves Pecunia running for about ten minutes; then it stops
by itself.

Updates: Pecunia checks for a new version only when you choose Check
for updates in the profile menu, or once a day if you enable automatic
checks there. A portable copy downloads the new ZIP through your browser:
extract it into a separate folder, close Pecunia, then start the new
version. Your profiles are preserved.

Installed copy: Setup installs Pecunia only for you (default) or, with
administrator permission, for all users of the computer. An installation
only for you updates itself after your consent. An installation for all
users does not: run the new installer from the official release page.
Uninstalling removes the program and keeps your data. Only when you
uninstall a copy installed only for you is there an unticked option to
delete your data as well, chosen before anything is removed; Cancel
there stops the uninstallation and changes nothing.

Data is stored in %LOCALAPPDATA%\Pecunia, separately from this folder.
Extracting another copy does not create a separate data folder.
Do not use the --data-dir testing option with personal data.

This executable is unsigned. Windows may show a security
warning. Do not disable SmartScreen or other security protections.

Pecunia is licensed under GPL-3.0-or-later. The licence is in
_internal\LICENSE; third-party notices are in _internal\licenses, the
runtime packages' .dist-info folders and _internal\issigtool\license.txt
(ISSigTool, used to verify update signatures). The corresponding source and
native build materials are available from the release page:
https://github.com/stelligera/pecunia/releases
