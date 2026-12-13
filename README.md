9yyv Generate - Port Installer
================================

WHAT IT DOES
------------
9yyv Generate prepares your port folder automatically in one step:

1. You select the port folder (or drop it anywhere on the window).
2. The tool detects the port executable by itself.
3. It checks the files beside the executable and reports any likely
   cause of failure (conflicting leftover folders/files, an older
   copy, missing files, or errors recorded in the log).
4. After you confirm, it removes the conflicting items and installs
   everything beside the port executable.

HOW TO USE
----------
1. Close the game/port before installing.
2. Run "9yyv Generate.exe".
3. Select the port folder with Browse, paste its path and press
   Enter, or drag & drop the folder onto the window.
4. Review the detection result and the issues list.
5. Click Install and confirm the suggested fixes.

The first launch can take 10-20 seconds because everything is
packed inside the single exe file. This is normal.

REQUIREMENTS
------------
- Windows 10/11 (64-bit)
- Microsoft Edge WebView2 runtime (built into Windows 11 and most
  current Windows 10 installations)
- No Python installation is needed.

FIRST-RUN NOTES
---------------
- Windows SmartScreen may warn because the exe is not signed.
  Click "More info" -> "Run anyway".
- If the port folder is inside Program Files, run the tool as
  administrator (right-click -> Run as administrator).

TROUBLESHOOTING
---------------
- The header pill should show "Payload ready". If it does not,
  re-download and re-extract the zip.
- The issues list names the exact file beside your executable
  that can cause a failure. Install applies the suggested fixes
  after your confirmation.
- Make sure the game is fully closed before installing.

CONTACT
-------
Discord:   9yyv
Instagram: zlsm
