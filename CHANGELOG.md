# Changelog

Each release's notes. The release workflow publishes the section for the
version in `eddb2/load.py` as the GitHub release notes.

## 1.3.1 - 2026-12-22

- Uses eddb2's stable plugin API (`/api/v1/plugin/*`).
- Says so in EDMC's window when your eddb2 account takes its data from another program.
- Events eddb2 refuses are dropped instead of sent again every 30 seconds.

## 1.3.0 - 2026-12-19

- eddb2 can show whether EDMC is connected: the plugin stays connected to the
  site while EDMC runs.
- Copy to the computer you play on: turn it on on your eddb2 account page, and
  the site's copy buttons put system and station names in the clipboard where
  EDMC runs instead of the browser's. The plugin's settings can refuse it.
- The plugin checks everything it copies, flight plan stops included: only
  what looks like a system or station name, from a site using https. It never
  reads the clipboard.
- When eddb2 stops supporting a version, the plugin stops working and says so in
  EDMC's main window, with a link to the latest release.
- The settings page shows the plugin's version and whether it's connected.

## 1.2.0 - 2026-12-19

- Each feature has its own setting in **File > Settings > eddb2**: your
  location, your ship, your plotted route, finding your EDDN messages, and
  copying the next flight plan stop.
- Finding your EDDN messages is now off by default, including after updating:
  tick **Find my EDDN messages** to keep using it. While it's off the plugin
  tells eddb2 not to match your jumps and dockings to EDDN messages either,
  and eddb2 drops any it hadn't matched yet.
- Your commander's name and your ships' names are no longer sent, unless you
  turn that on. eddb2 gets a random ID for each commander instead.
- EDMC's log lists what the plugin sends when it starts and when you save the
  settings.

## 1.1.1 - 2026-12-16

First release on GitHub; the plugin itself is unchanged from 1.1.1 as served
by eddb2.io.

- While you fly a flight plan, the plugin tells eddb2 whether it copied the
  next system to your clipboard, so the flight plan page doesn't ask you to
  copy it again.

## 1.1.0 - 2026-12-15

- Flight plans: each time you reach a stop, the next stop's system is copied
  to the clipboard, ready to paste into the galaxy map. It can be turned off
  in the settings.
- Sends the route you plot in the galaxy map (the systems only), so the flight
  plan page can tick off each jump.

## 1.0.4 - 2026-12-15

- Everything the plugin does is written to EDMC's log, as lines starting
  "eddb2".
- Sends when and where (only that) of the events EDMC also sends to EDDN, so
  eddb2 can show you your own EDDN messages.

## 1.0.3 - 2026-12-15

- Sends your ship and its outfit, so the trade forms can fill in your cargo,
  jump range and landing pad. When EDMC starts mid-session, it sends the ship
  EDMC knows.

## 1.0.2 - 2026-12-15

- The settings tab always shows, even when it can't be built: it then says
  what went wrong.

## 1.0.1 - 2026-12-15

- Settings work on newer EDMC versions.
- An error in the plugin is logged instead of breaking EDMC's window.

## 1.0.0 - 2026-12-14

- First version: reports your commander's location (system, and station while
  docked) to your eddb2 account.
