# Changelog

Each release's notes. The release workflow publishes the section for the
version in `eddb2/load.py` as the GitHub release notes.

## 1.2.0 - 2026-12-19

- Each feature has its own setting in **File > Settings > eddb2**: your
  location, your ship, your plotted route, finding your EDDN messages, and
  copying the next flight plan stop.
- Finding your EDDN messages is now off by default, including after updating:
  tick **Find my EDDN messages** to keep using it. While it's off the plugin
  tells eddb2 not to match your jumps and dockings to EDDN messages either,
  and eddb2 drops any it hadn't matched yet.
- Your commander's name and your ships' names are no longer sent, unless you
  turn that on. eddb2 gets a random ID for each commander instead. After
  updating, the plugin asks in EDMC's window whether to keep the ships and
  history eddb2 has under your name, and sends nothing until you answer.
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
