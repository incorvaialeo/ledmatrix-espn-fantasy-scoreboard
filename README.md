# ESPN Fantasy Scoreboard for LEDMatrix

**Version 1.2.0** · Community plugin for [ChuckBuilds LEDMatrix](https://github.com/ChuckBuilds/LEDMatrix)

Display your ESPN Fantasy Football league's head-to-head scores, projected totals and league standings on your LED matrix. Designed for 128 × 32 pixels, with an adaptive layout for other panel sizes.

![Split-row matchup and standings screens](preview.png)

*Enlarged preview of the v1.2.0 renderer using fictional demo teams and scores.*

## Features

- Stacked, color-coded team rows with full names and a separate projected-score column.
- Leading or winning team's actual score highlighted in green.
- Rotate all league matchups, or pin any team by its ESPN name, abbreviation or numeric ID.
- Optional exact opponent selection to pin a particular pairing.
- Season-to-date league standings, including rank, win–loss–tie record and points for on wider displays.
- Team logos when publicly accessible; colored initials when a logo is unavailable.
- Demo mode for testing without an ESPN account or network request.
- Current matchup period or a manually selected period, with visible final, bye, stale and connection-status indicators.

## Installation from GitHub (web interface)

1. Open your existing LEDMatrix web dashboard.
2. Open **Plugin Manager** and choose **Install from GitHub** (wording can vary by LEDMatrix version).
3. Paste the following repository URL and install:

   ```text
   https://github.com/incorvaialeo/ledmatrix-espn-fantasy-scoreboard
   ```

4. Enable **ESPN Fantasy Scoreboard** and open its plugin settings.
5. Switch on **Demo Mode**, leave the matchup selectors blank, set Team ID to `0`, and save.
6. If needed, restart the display service. Confirm the demo appears in the display rotation.
7. Configure your own ESPN league below, then turn off Demo Mode.

You do not need to create your own GitHub repository or install a Tronbyt app.

### Requirements

- LEDMatrix 3.8.0 or newer, with its adaptive display APIs and Pillow available.
- An ESPN Fantasy Football head-to-head points league you are authorized to access.
- Internet access from the device or server running LEDMatrix.

No additional Python packages are required by the plugin on a LEDMatrix installation that supplies Pillow.

## League configuration

| Setting | What to enter |
| --- | --- |
| League ID or ESPN League URL | The numeric value after `leagueId=` in your ESPN league URL, or the entire league URL. |
| NFL Season | `0` for automatic selection; or a four-digit season year. For the 2026 season and its January 2027 playoffs use `2026`. |
| Demo Mode | Off when displaying real league data. |
| Matchup Period | `0` to follow the current ESPN matchup period, or an explicit period number. |

### Public and private leagues

For a public league, first try leaving **SWID** and **espn_s2** blank. A private league generally requires the two session cookies from your own authorized ESPN login:

1. Sign into ESPN Fantasy Football in your browser and open your league.
2. In Chrome or Edge, open Developer Tools (F12), then **Application → Storage → Cookies**. In Firefox, use the Storage inspector.
3. Locate the ESPN cookies named `SWID` and `espn_s2`. Enter their values in the corresponding secret fields in your trusted local LEDMatrix dashboard, preserving their original formatting.
4. Save the configuration.

**Keep these cookies private.** They are session credentials, not public API keys. Never upload them, saved device configuration or a screenshot containing the values to GitHub, an issue, or a public dashboard. If ESPN rejects a private-league session, sign into ESPN again and refresh the values on your own device. Do not attempt to bypass ESPN access controls.

## Pin a specific matchup

| Setting | Default | Behavior |
| --- | --- | --- |
| Pin Matchup — Team Name or Abbreviation | Blank | Enter the exact ESPN team name, abbreviation or numeric ID; case-insensitive. This field overrides the legacy Team ID. |
| Pin Matchup — Opponent (Optional) | Blank | Leave blank to follow the selected team's current opponent. Specify an opponent to require that exact pairing. |
| Pinned Matchup Only | On | Show only the selected matchup. Turn off to also rotate through standings if standings are enabled. |
| Team ID (Optional / Legacy) | 0 | Numeric team selection if the first pin field is blank. |

For example, in the built-in demo, enter `Blitz Crew` or `BLITZ` to pin its matchup. The display badge may say `BC`; badge initials are not necessarily the ESPN abbreviation.

To show every matchup again, clear both pin fields and set Team ID to `0`.

If a chosen pair is not scheduled in the current period, the plugin displays a selection diagnostic. In playoff periods, eliminated teams may have no matchup.

## Display settings

| Setting | Default | Behavior |
| --- | --- | --- |
| Show Matchups | On | Include head-to-head scoreboard screens. |
| Show Team Logos | On | Attempt public HTTPS team logos; use initials if unavailable. |
| Show Projected Scores | On | Include the PROJ column. Missing and final projections appear as `--`. |
| Show League Standings | On | Include standings pages. When pinning a matchup, also turn off Pinned Matchup Only to display them. |
| Display Duration | 45 s | Time allotted to this plugin in the overall LEDMatrix rotation. |
| Seconds Per Matchup | 5 s | Time per matchup or standings page, extended when necessary to page long names. |
| Score Refresh | 120 s | Polling interval; backs off automatically upon failures. |
| Score Decimal Places | 1 | Choose 0–2 decimals; very tight layouts may display fewer. |
| Leading Team Score Color | Green | Color of the leading or winning score. |

For a 12-team league, there are normally six matchup screens and four standings pages on a 128 × 32 panel. A 60-second display duration is a good starting point to allow all pages to rotate.

To show only standings, turn off Show Matchups. To show only matchups for the whole league, turn off Show League Standings.

## Troubleshooting

| Display message | What to check |
| --- | --- |
| SET LEAGUE ID | Enter the league ID or valid ESPN league URL. |
| HTTP 404 | Check league ID, NFL season and whether your authorized session can reach the league. A team-name typo alone should not cause HTTP 404. |
| COOKIES MISSING / COOKIE FORMAT | Check the two saved cookie values privately on the device. |
| HTTP 401 / 403 | ESPN denied access. Check permissions and refresh the session cookies. |
| TEAM NOT FOUND | Enter the exact ESPN name, abbreviation or team ID, not the generated badge initials. |
| AMBIGUOUS TEAM | Use a unique numeric team ID. |
| SET FIRST TEAM / CHOOSE TWO TEAMS | Enter a valid primary team and a different opponent. |
| NO MATCHUP / SET OPPONENT | Check the matchup period, selected team and opponent. |
| NO SCHEDULE / SET PERIOD | Check the league and season, or select the matchup period explicitly. |
| NETWORK ERROR / STALE / SCORES EXPIRED | Check the device's connection and LEDMatrix logs. |

If demo mode works but your league does not, verify your league URL, season, and access first. If updating from an older version, use LEDMatrix's plugin update mechanism or reinstall from this repository if necessary (back up your private settings locally first), restart the display service, and confirm the manifest version is 1.2.0.

If opening an [issue](https://github.com/incorvaialeo/ledmatrix-espn-fantasy-scoreboard/issues), include the plugin version, LEDMatrix version, panel dimensions, whether demo mode works and the exact error message. Redact all private league information and session cookies from logs and screenshots.

## Data, privacy and limitations

- Uses ESPN's unofficial, undocumented fantasy data interface in read-only mode. Availability and response formats can change. Use it only with leagues you are authorized to access.
- Projections are ESPN's expected final totals for unfinished matchups when ESPN supplies them. The plugin does not invent missing projections. Multi-week playoff projections are only shown when sufficient data is available.
- Standings rank uses ESPN's playoff seeds where complete. Otherwise, a labeled record-based ranking uses win percentage, points for and team ID rather than claiming to reproduce all ESPN custom tiebreakers. Standings are season-to-date even when viewing a past matchup period.
- Logo downloads use no ESPN credentials, are restricted to public HTTPS destinations and are bounded and cached. Third-party logo hosts can see the requesting device's public IP. Disable Show Team Logos to avoid logo downloads.
- Full names wrap into two lines; exceptionally long names page through additional segments while the plugin is active. The compact bitmap font removes Latin accents and substitutes question marks for unsupported characters, including emoji.
- In case of a temporary API failure, the plugin may show a stale snapshot for up to 30 minutes. Access-denied responses discard cached scores.

## Validation

Version 1.2.0 passed 32 offline unit tests covering the parser, mocked ESPN requests, private-league diagnostics, team and opponent selection, projections, standings, logo safety checks, demo mode and drawing at seven simulated panel sizes. The test suite uses a Pillow substitute for the display, not a physical LEDMatrix. ESPN sessions and hardware configurations can vary; compatibility with every installation is not guaranteed.

To run the included offline tests from the repository root with Python and Pillow installed:

```sh
python -m unittest discover -s tests -v
```

## License and acknowledgments

Licensed under the [GNU General Public License](LICENSE). This independently developed community plugin is not affiliated with ESPN, Tronbyt or ChuckBuilds.

Inspired by the matchup-display behavior of [ESPN Fantasy FB for Tronbyt](https://apps.tronbyt.com/details/espnfantasyfootball). Uses the native LEDMatrix plugin architecture; see the [LEDMatrix plugin guide](https://github.com/ChuckBuilds/ledmatrix-plugins/blob/main/docs/LLM_PLUGIN_GUIDE.md).
