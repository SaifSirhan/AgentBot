---
name: stremio
description: "Watch movies and TV shows on the Desktop Stremio app with OS Control: search, click the exact poster, then the Torrentio 1080p link."
---

# Stremio

## Scope

`media[stream]` covers trailers, songs, and specific YouTube URLs. Full movies
and TV episodes belong here, in Stremio.

## Checklist

1. **Focus Stremio. Take a screenshot.** Use `desktop(action="list")`; if no
   title contains "Stremio", launch it with
   `system(action="open_app", input="Stremio")`. Then call
   `screen({"action": "screenshot", "input": "Stremio"})` to focus the app and
   capture the screen.

2. **Click the search bar. Type the requested show/movie name. Press Enter.
   Wait 3 seconds.** Use
   `screen({"action": "analyze", "input": "Stremio|Where is the search bar?"})`
   to get the X/Y, then `input_control[click]` ("x,y | Stremio"), then
   `input_control[type]` ("<title>{enter}"). Wait with
   `execute_python("import time; time.sleep(3)")`.

3. **Take a screenshot. Click the poster that exactly matches the title. Wait
   3 seconds.** Use
   `screen({"action": "analyze", "input": "Stremio|Where is the poster whose
   title exactly matches <title>?"})` to get the X/Y, then
   `input_control[click]` ("x,y | Stremio"). Wait 3 seconds.

4. **Take a screenshot. Find the Torrentio link that says '1080p'. Click it.**
   Use
   `screen({"action": "analyze", "input": "Stremio|Where is the Torrentio link
   that says 1080p?"})` to get the X/Y, then `input_control[click]` ("x,y | Stremio").

- DO NOT click any other link.
- DO NOT ask for permission.
- STOP after clicking the 1080p link.
- If a screenshot description is truncated, do not stop; continue to the next
  `screen` analyze call, which returns only coordinates.
- If there is no Torrentio 1080p link, say so plainly and stop. Do not click
  another stream.

## Setup

For instant playback, Stremio should be set to play in an external player
(mpv) in its settings. This is a one-time setting; do not stop the checklist
for it.
