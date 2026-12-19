# eddb2 plugin for EDMC

A plugin for [EDMC](https://github.com/EDCD/EDMarketConnector) (Elite Dangerous
Market Connector) that links your commander to your
[eddb2.io](https://eddb2.io) account. The trade tools then start from where
you are with your ship's cargo and jump range, flight plans follow you live,
and, if you turn it on, you can find your own messages in the EDDN log.

## Install

1. Download `eddb2-edmc-plugin-<version>.zip` from the
   [latest release](https://github.com/stroebs/eddb2-edmc-plugin/releases/latest).
2. In EDMC, open **File > Settings > Plugins > Open** and unzip the file there,
   so there's an `eddb2` folder with `load.py` in it. Replace any older `eddb2`
   folder.
3. Restart EDMC.
4. Create an API key on your [eddb2 account page](https://eddb2.io/account) and
   paste it into **File > Settings > eddb2**.

To update, do the same with the new release. Your account page shows which
version each commander last used.

## What it sends

Only to your eddb2 account, and none of it is shared publicly. Each has its own
setting; all but the last are on unless you turn them off:

- **Where you are:** the system, and the station while docked (the journal's
  Location, FSDJump, CarrierJump, Docked and Undocked events, with those
  fields only).
- **Your ship:** the Loadout event, so the trade forms know your cargo, jump
  range and landing pad.
- **The route you plot** in the galaxy map: the systems only (NavRoute).
- **When and where of what EDMC sends to EDDN** (market, outfitting and
  shipyard visits, scans, docking permission and so on): only the event's
  name, time, system and market. eddb2 uses it to find your own messages in
  its EDDN log, because EDDN doesn't say who sent what. **Off unless you turn
  it on.**

**Your commander's name isn't sent**, nor what you named your ship, unless you
turn that on. The plugin makes a random ID for each commander and sends that
instead; you can give the commander a label on your account page. The reports
still belong to your eddb2 account, because they're sent with your API key.

Nothing is sent while you play the beta, or without an API key. Everything the
plugin does is written to EDMC's log, as lines starting `eddb2`.

## Settings

In **File > Settings > eddb2**:

- **API key:** from your eddb2 account page.
- **Site:** `https://eddb2.io` unless you run your own copy of eddb2.
- **Send my commander's name and my ships' names:** off by default.
- **Send my location**, **Send my ship's outfit**, **Send the route I plot**:
  on by default; untick any of them to stop sending it.
- **Find my EDDN messages:** off by default. Tick it to send when and where
  EDMC sent to EDDN, so your account's "Your EDDN messages" can find them
  (eddb2 also uses your jumps and dockings for that). While it's off, the
  plugin tells eddb2 not to match anything, and eddb2 drops whatever it
  hadn't matched yet.
- **Copy the next stop's system:** while you fly a flight plan, the plugin
  copies the next stop's system to the clipboard as you reach each stop,
  ready to paste into the galaxy map. It needs your location. Untick it to
  turn that off.

- **Commander ID:** the random ID sent instead of the name. If you use EDMC on
  another computer too, copy it there, so eddb2 sees one commander.

### Updating from 1.1.1 or earlier

Those versions sent your commander's name. After updating, the plugin asks in
EDMC's main window whether to keep the ships and history eddb2 has under it,
and sends nothing until you answer. **Keep them** sends the name one last time,
so eddb2 can replace it with the random ID. **Start fresh** never sends it;
unlink the old commander on your account page to delete what's there.

## Development

The plugin is one file, [`eddb2/load.py`](eddb2/load.py). It runs inside EDMC,
which provides `config`, `myNotebook` and `monitor`; the tests stand in for
them.

```bash
python -m pip install -r requirements-dev.txt
ruff check .
pytest
python scripts/build.py      # dist/eddb2-edmc-plugin-<version>.zip
```

Changes go through pull requests: `main` is protected, and the checks (lint,
tests on each Python version EDMC uses, and a build) must pass before merging.

## Releasing

1. In a pull request, raise `VERSION` in `eddb2/load.py` and add a section for
   it at the top of [`CHANGELOG.md`](CHANGELOG.md). The build check fails
   without one.
2. Once it's merged, tag the merge commit and push the tag:

   ```bash
   git tag v1.2.0 && git push origin v1.2.0
   ```

The release workflow checks that the tag matches `VERSION` and is on `main`,
builds the zip, and publishes a GitHub release with that version's notes from
the changelog and a build provenance attestation. eddb2.io's download links
lead to the latest release.

## License

[MIT](LICENSE).
