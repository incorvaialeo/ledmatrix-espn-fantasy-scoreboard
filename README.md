# ESPN Fantasy Scoreboard

An independently written LEDMatrix plugin for **ESPN Fantasy Football head-to-head points leagues**. It is not affiliated with ESPN, Tronbyt, or ChuckBuilds. Inspired by the all-league matchup behavior of [ESPN Fantasy FB for Tronbyt](https://apps.tronbyt.com/details/espnfantasyfootball), but uses native LEDMatrix Python display and settings APIs.

## What it shows

- Both fantasy team abbreviations and current actual point totals (not projected totals).
- Current league matchup period from ESPN, with an option to display another period.
- Rotation between league matchups; optionally show only your own team.
- Leading/winning team's score highlighted in green by default.
- `FINAL` when ESPN reports a winner or tie, `BYE` for a bye, `STALE` if the last successful scores are no longer fresh, and `DEMO` for fictional test scores.
- A layout designed for 128×32 panels that adapts to other dimensions. It deliberately uses text and scores instead of downloading team logos to keep the display readable from a distance.

`preview.png` is an enlarged **offline mock rendering** using the test display's fonts, not an actual LEDMatrix hardware capture.

## Requirements

- ChuckBuilds LEDMatrix **3.8.0 or newer** (including the adaptive display APIs documented in the [plugin guide](https://github.com/ChuckBuilds/ledmatrix-plugins/blob/main/docs/LLM_PLUGIN_GUIDE.md)).
- The device/server running LEDMatrix must be able to reach ESPN over HTTPS.
- An existing ESPN Fantasy Football league to which you have legitimate access.
- No additional Python packages required by this plugin.

## Install using the LEDMatrix web interface (no SSH)

1. Extract this ZIP. Open the `espn-fantasy-scoreboard` folder.
2. On GitHub, create a new, empty repository, for example `ledmatrix-espn-fantasy-scoreboard`.
3. Upload **the contents inside that folder** to the repository, particularly `manifest.json`, `config_schema.json`, `manager.py`, `README.md`, and `LICENSE`. The manifest and manager must be at the repository root, not inside another folder. Do **not** put your ESPN cookies or league settings in your repository.
4. Open your LEDMatrix web dashboard (usually `http://YOUR-PI-IP:5000`).
5. Go to **Plugin Manager → Install from GitHub**. Paste the URL of the repository you created and install it.
6. Enable **ESPN Fantasy Scoreboard**. Open its settings/configuration tab and check **Demo Mode**. Leave **Team ID** at 0. Save settings. If necessary use **Overview → Restart Display Service**.
7. Confirm that the fictional DEMO scores rotate. Then set Demo Mode to off and enter your actual league information. Save again.

The standard installation guide describes installing a GitHub repo from the web interface rather than importing a local ZIP. The archive contains the complete source to upload; it is not a Tronbyt app or an official Plugin Store listing.

## Alternative: manual installation (if you use SSH)

From a terminal in the directory where you extracted the ZIP:

```sh
scp -r espn-fantasy-scoreboard YOUR_USER@YOUR_PI_IP:~/LEDMatrix/plugin-repos/
```

Adjust username, address, install location and the plugin directory to match your setup. LEDMatrix discovers plugins in the configured `plugin_system.plugins_directory`; recent installs use `plugin-repos`. If you run the display through a server, copy the directory to the server running the plugins instead of a display-only client. Restart the Display Service from the web dashboard, enable the plugin, and configure it. Do not overwrite a preexisting folder without backing it up.

## Configure your league

1. In your browser, log in to ESPN Fantasy Football and visit your league.
2. From your ESPN URL, copy the numeric value after `leagueId=`, or paste the entire ESPN league URL into the plugin's **League ID or ESPN League URL** setting.
3. Set **NFL Season** to 0 for auto (uses the current year, except January/February use the preceding year) or enter the explicit year; e.g. 2026 for the fall 2026 season.
4. **Team ID**: 0 shows everyone's matchup. To show only yours, visit your team in ESPN and copy the numeric value after `teamId=`. Your team is then always shown on the left.
5. **Demo Mode** must be off to display actual scores.

### Public versus private leagues

For public leagues, leave SWID and espn_s2 blank and try connecting first. For a private league, the unofficial ESPN endpoint commonly requires both the `SWID` and `espn_s2` values from an existing ESPN session authorized to view that league.

If ESPN requires authentication, sign in to ESPN in your own browser, then in browser developer tools (Chrome or Edge: F12 → Application → Storage → Cookies → the ESPN domain), locate the two cookies by name and copy their **values only** to the matching secret fields in your own local LEDMatrix dashboard. In Firefox use the Storage inspector. Do not change the cookie formatting (keep SWID braces and espn_s2 encoding as shown), do not paste credentials into chat, email, a GitHub repository, a public LEDMatrix web interface or screenshots. These cookies are session credentials. Use only a trusted, locally accessible LEDMatrix dashboard, and protect its saved secret configuration. If cookies expire, sign into ESPN again and replace the values locally. You can revoke your session through ESPN.

This is read-only and uses ESPN's undocumented fantasy data interface. Use it for your own authorized league, subject to ESPN's terms and any access limits. It does not bypass access controls, forward cookies on redirects, log cookie values, or send them to third parties. Do not continue if ESPN denies access. The ESPN endpoint may change or block requests at any time.

## Settings

| Setting | Default | Description |
|---|---:|---|
| Enabled | Off | Include this plugin in the display rotation. |
| Demo Mode | Off | Offline sample matchup display; no network request. |
| League ID or ESPN League URL | Blank | Required for real scores. |
| NFL Season | 0 | Auto year or explicit ESPN season. |
| Team ID | 0 | All teams, or a specific numeric team ID. |
| Matchup Period | 0 | Follow ESPN or select a specific matchup period. |
| SWID | Blank | Secret for private leagues. |
| espn_s2 | Blank | Secret for private leagues. |
| Display Duration | 30s | Time in LEDMatrix rotation. |
| Seconds Per Matchup | 5s | Duration of each matchup screen. |
| Score Refresh | 120s | Polling interval. Backoff occurs after failures. |
| Score Decimal Places | 1 | 0–2; narrowed on small panels. Set 2 for more exact scores. |
| Leading Team Score Color | Green | Color of leading/final winning score. |

For typical 12-team leagues and 5 seconds per matchup, a 30-second display duration accommodates six matchups. Larger leagues may need a longer display duration.

A temporarily unavailable API retains and labels the previous successful snapshot for up to 30 minutes in memory. If access is denied, stale scores are discarded. If no reliable scores are available, LEDMatrix advances to the next plugin.

## Troubleshooting

- **Plugin absent or import error:** confirm LEDMatrix 3.8+, that the folder contains the manifest at its root, and that the correct configured plugin directory is used.
- **Demo does not appear:** enable the plugin, set team ID 0, save, restart the display service, and check the Logs tab for `espn-fantasy-scoreboard`. Ensure the plugin is in the display rotation.
- **Demo works but real scores don't:** check league ID, season, ESPN access, private-league credentials and your internet connection. Confirm you can see the league in your ESPN browser session.
- **No selected team:** set Team ID to 0 first, then try your actual numeric team ID. Some teams may have no scheduled match during playoff elimination.
- **Scores look old:** the refresh interval is two minutes by default, and ESPN may delay stats processing. If you see STALE, inspect the LEDMatrix Logs tab.
- **Wrong week:** set Matchup Period explicitly. ESPN matchup periods may cover more than one NFL week during playoffs, so the header's W number refers to the matchup period, not necessarily the NFL schedule week.
- **Long names:** ESPN abbreviations are preferred on narrow panels; adjust decimal places if space is tight.

## Validation and limitations

This package passed offline checks of the ESPN response parser, simulated current/historical/final and multi-week playoff totals, unauthorized/error handling, team selection, request construction, configuration changes, demo mode, and simulated rendering at seven panel sizes. JSON schema defaults were also validated. Run:

```sh
python -m unittest discover -s tests -v
```

The tests use a mock of LEDMatrix's public display interfaces with Pillow. The actual LEDMatrix project could not be cloned in the development environment, and no real league/API session or physical LEDMatrix was available. As a result, this is a first release to test in your installation, not a claim of verified live operation. ESPN data formats may vary.

References for expected API data fields:
- [espn-api football league implementation](https://github.com/cwendt94/espn-api/blob/master/espn_api/football/league.py)
- [espn-api box score implementation](https://github.com/cwendt94/espn-api/blob/master/espn_api/football/box_score.py)
- [ESPN Fantasy API data reference (third-party)](https://sportsdataverse-py.sportsdataverse.org/docs/espn_fantasy/reference/espn_fantasy)

License: GPL-3.0-or-later. The plugin does not include player images, league logos, or an ESPN API key.
