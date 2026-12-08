"""Open an hc terminal in a Ghostty tab (macOS), through Ghostty's AppleScript.

The command and the tab id are passed to the script as arguments, never
pasted into its text, so no name or path can change what the script does.
"""

from __future__ import annotations

import asyncio
import sys

# argv: command line to run, id of a tab to bring back ("" for none).
# Answers "existing:<id>" or "new:<id>".
SCRIPT = """
on run argv
  set cmd to item 1 of argv
  set wanted to item 2 of argv
  tell application "Ghostty"
    if wanted is not "" then
      repeat with w in windows
        repeat with t in tabs of w
          if (id of t) is wanted then
            select tab t
            activate window w
            activate
            return "existing:" & wanted
          end if
        end repeat
      end repeat
    end if
    set cfg to new surface configuration
    set command of cfg to cmd
    if (count of windows) is 0 then
      set w to new window with configuration cfg
      set t to selected tab of w
    else
      set t to new tab in front window with configuration cfg
    end if
    activate
    return "new:" & (id of t)
  end tell
end run
"""

# osascript's error number when the user has not allowed controlling Ghostty.
NOT_AUTHORIZED = "-1743"


class GhosttyError(Exception):
    pass


async def open_tab(command: str, tab_id: str = "") -> tuple[str, bool]:
    """Bring back tab `tab_id` if it is still open, else run `command` in a
    new tab. Returns (the tab's id, whether it was already open)."""
    if sys.platform != "darwin":
        raise GhosttyError("Ghostty のタブで開けるのは macOS だけです")
    try:
        proc = await asyncio.create_subprocess_exec(
            "osascript", "-", command, tab_id,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        out, err = await proc.communicate(SCRIPT.encode())
    except OSError as e:
        raise GhosttyError(f"osascript を実行できません: {e}") from e
    message = err.decode(errors="replace").strip()
    if proc.returncode != 0:
        if NOT_AUTHORIZED in message:
            raise GhosttyError(
                "Ghostty を操作する許可がありません。システム設定 > プライバシーとセキュリティ > "
                "オートメーション で、hcdash を動かしている端末に Ghostty の操作を許可してください"
            )
        raise GhosttyError(message or "Ghostty のタブを開けませんでした")
    kind, _, tab = out.decode().strip().partition(":")
    if kind not in ("new", "existing") or not tab:
        raise GhosttyError(f"Ghostty から想定外の応答がありました: {out.decode().strip()}")
    return tab, kind == "existing"
