# Chargewatch

**Live page: [liamrawsthorne.github.io/chargewatch](https://liamrawsthorne.github.io/chargewatch/)**, updated about every 15 minutes.

Chargewatch checks how often Scotland's public electric vehicle chargers actually work. It reads the live status that charge point operators must publish by law and logs every change. From that log it shows which chargers are working, which are out of order, and which have gone quiet.

![The map page: every charger on ChargePlace Scotland, coloured and shaped by whether it works](docs/map.png)

## Why

Public charging in Scotland is going through a messy change. ChargePlace Scotland, the government-funded network most council chargers joined, is closing in 2026. Councils are moving their chargers to new operators, such as EZO in Highland and the north-east, ScottishPower in Argyll and the islands, and WattStop in Edinburgh. Old ChargePlace cards stop working on a charger once it moves.

Reliability was already a problem. A [BBC Scotland investigation](https://www.scotsman.com/lifestyle/cars/chargeplace-scotland-1-in-4-public-ev-chargers-has-a-fault-3902988) found faults at 22% of ChargePlace Scotland chargers.

Since November 2024, the [Public Charge Point Regulations 2023](https://www.legislation.gov.uk/uksi/2023/1168) have required every operator to publish each socket's live status, free and in a standard format. Apps show that status as it is now. Chargewatch keeps the history, so you can ask better questions:

- How much of the time does this charger actually work?
- Which ones have been out of order for days?
- Which council areas keep their chargers running?
- Which chargers have stopped reporting altogether?

It also shows a gap in the official measure. The regulations' reliability rule for rapid chargers counts a socket that reports "unknown" as reliable. A charger that tells the network nothing still counts towards the 99% target. Chargewatch shows that time separately as "no signal", and gives both figures side by side.

## Quick start

You need Python 3.10 or later. There are no packages to install.

```bash
python3 chargewatch.py check     # test the connection to the feed
python3 chargewatch.py           # collect live status and open the map page
```

The map page opens at <http://127.0.0.1:8650/> and refreshes every minute. Leave it running: the time-based figures and the chart build up as polls come in.

Before running it for real, put your project name or contact in `app_name` in `config.json`. It's sent with every request so operators know who is calling.

### Try it without waiting

`sample/` holds a recording of the real feed. Replay it to see the page straight away:

```bash
python3 chargewatch.py replay sample/chargeplace-scotland-2026-12-11.jsonl.gz
```

It holds 15 minutes of the feed on the evening of 11 December 2026. That's enough for the map, the headline and the lists: 1,732 chargers still reporting, 67% of them fully working, and 661 gone quiet. The time figures and the chart need the collector running for longer.

To make your own recording while collecting, run `python3 chargewatch.py record my-recording.jsonl.gz`.

## Run it online with GitHub

The repository includes a GitHub Actions workflow (`.github/workflows/update.yml`) that runs Chargewatch without a computer of your own:

- Every 15 minutes it polls the feed once (`python3 chargewatch.py poll`).
- It keeps the history as a compressed SQLite file on a branch called `data`, replaced on every run so the repository stays small.
- It builds the page as static files (`python3 chargewatch.py export site`) and publishes them with GitHub Pages.

To set it up:

1. Put this folder in a **public** GitHub repository. Pages and scheduled workflows are free for public repositories.
2. In the repository, go to **Settings → Pages**, and under **Build and deployment** set **Source** to **GitHub Actions**.
3. Go to **Actions → Update Chargewatch → Run workflow** to run it once straight away. After that it runs on its own.

The page appears at `https://<your-username>.github.io/<repository>/`. GitHub sometimes delays scheduled runs, so the hosted settings in `deploy/config.json` count gaps of up to 90 minutes. GitHub also pauses scheduled workflows in a public repository after 60 days with no activity. The history commits count as activity, so this shouldn't happen while the workflow is running.

## What the page shows

- **Search and near me**: search for any postcode, town or charger, or let the page use your location. A list shows the nearest chargers that are working right now, with distances, and each site opens as a card with its plugs, status, how often it works and a Directions link.
- **The headline**: how many of the chargers still reporting are fully working right now.
- **One dot per charger**, grouped by state. Select a dot to find it on the map.
- **The map**, with each site shaped and coloured by its state. You can show only rapid chargers (50 kW and up), or include the chargers that have gone quiet.
- **Time figures** for the last 24 hours, 7 days or 30 days: the share of socket time working, out of order and with no signal, plus the regulations' figure for comparison. The period switch sits beside the figures it changes, and a longer period only opens up once there's more data than the shorter one covers.
- **Out of order now**, longest first.
- **By council area**, sorted by the share of chargers working right now.
- **The official figures** next to Chargewatch's, for each council area, and the chargers ChargePlace Scotland rated 99% or better while they were silent.
- **Official figures since 2022**: ChargePlace Scotland's monthly uptime and charger counts, for Scotland or any council area.
- **Gone quiet**: chargers that have reported nothing for 30 days or more, by area.
- **Sockets working over time.**

Each charger also has its own page (`charger.html?id=cps-52118`), with a link to share:

- whether it works right now, and since when if it doesn't
- how often it has worked over the last 24 hours, 7 days and 30 days, beside ChargePlace Scotland's own rating
- an hour-by-hour strip for the last week
- when it's usually busy and usually free, once there are a few days of data
- its sockets and its recent changes
- **Report a fault**: the charger's details ready to copy, ChargePlace Scotland's fault form, its helpline and a prefilled email

**Your chargers and an iPhone widget.** The star on a charger's page, or in a site's card on the map, saves it to "Your chargers" (the star in the top bar), kept in that browser. That page shows their status and sets up a home-screen widget through Scriptable, a free iPhone app that runs scripts as widgets: one button copies `web/chargewatch-widget.js` with the saved chargers built in. The widget reads each charger's own small file (`api/charger/<id>.json`), shows one charger in a small widget, three in medium and eight in large, refreshes about every 15 minutes, keeps a copy for when there's no signal, and says when the feed is down. Charger numbers typed into the widget's Parameter box override the built-in list.

**Alerts.** The widget can also send phone notifications: when one of your chargers with nothing free gets a free socket, and when one that was out of order or silent starts working again. It compares each refresh with the last one, watches all your chargers (not only the ones that fit the widget), sends nothing while the feed is down, and needs no account or server. Alerts come when iOS refreshes the widget, so they can be a few minutes late. The choices are made on "Your chargers" and copied into the script.

**UK operators: the open data watchdog.** Every UK charge point operator has to publish reference and availability data openly (Public Charge Point Regulations 2023, regulation 10). `python3 chargewatch.py watch` downloads every feed listed in `cw/data/uk_feeds.json` that anyone can open, and keeps a summary of each check. The same rules that protect Chargewatch's own figures judge each feed: down (no answer), frozen (no status changes for two hours, or a day for feeds that don't show sockets in use) or reset (almost everything "unknown" at once). `operators.html` shows each feed's state now, how often its sockets were working, out of order or silent while the feed was live, how much of the time the feed was live, an hour-by-hour strip for the last 7 days, and the operators that ask for a sign-up, key or form before handing over their data. The first feeds: ChargePlace Scotland, char.gy (checked hourly, as its feed comes 50 locations a page), Mer and Clenergy EV. To add an operator, add its feed to the registry: `ocpi` for one file, `ocpi-paged` for pages linked with `Link: rel="next"`, or a new format in `cw/watchdog.py`.

**Other networks on the map.** The network picker over the map switches between ChargePlace Scotland, each other network the watchdog can read, and all of them together. The watchdog keeps each network's chargers from its latest check (`api/network-<id>.json`), and the map draws them on a canvas with the same shapes, so thousands stay quick. Their cards show live status, plugs and directions; search and "near me" cover whichever networks are shown. Only ChargePlace Scotland has charger pages, history and favourites so far.

**Light and dark.** The pages follow the phone or computer's own setting, and the button in the top bar switches between them. The choice is kept in that browser; switching back to match the device returns to following it. The dark colours were chosen and checked for the dark background, not flipped from the light ones.

**Feeds.** Anyone can follow changes in a feed reader: `feeds/out-of-order.xml` lists chargers out of order for a day or more, and `feeds/charger/<id>.xml` follows one charger.

![A site's details: each charger's state, power, plugs and how much of the time it has worked](docs/site.png)

## The official figures

ChargePlace Scotland publishes its own reliability figures every month: uptime for each council area, and a reliability percentage for each charger. For October 2026 it reported its chargers up 98.7% of the time and rated 1,703 of its 1,765 chargers at 99% or better.

Its uptime doesn't count a lost connection as a fault, according to a [Scottish Government information release](https://gov.scot/publications/foi-202400438776). So a charger that has stopped talking to the network keeps scoring as up. Chargewatch puts the two side by side:

- **The dot plot** shows, for each council area, ChargePlace Scotland's published uptime, Chargewatch's share of time working, and Chargewatch's figure if no signal is counted as working. On the sample, the last one lands close to the official figure: 94.3% against 98.7%. Most of the gap is chargers that aren't reporting.
- **Rated 99% or better while silent** lists chargers that the feed hadn't heard from since before the month began, but that the monthly report still rated 99% or better. In the sample there are five, including one last heard in October 2025 that was rated 100% for October 2026.

**Since 2022.** `cw/data/official-history.json` holds every monthly summary Chargewatch could read, from October 2022 to October 2026, built by `tools/backfill_official.py`. Over that time ChargePlace Scotland went from a peak of 2,898 listed chargers (November 2024) to 1,765 (October 2026), while its published uptime stayed between 95.6% and 99.9%. Two things stand out in the figures themselves:

- From January 2025 the summaries come in a new format, and Scotland's uptime jumps from 98.1% to 99.6% in a single month.
- In March, April and May 2023, almost every area's uptime is identical to the month before, and so are most in October 2023. The page marks those months.

![ChargePlace Scotland's published uptime and charger counts since 2022](docs/history.png)

The periods don't match: the official figures are for the latest month published, and Chargewatch's are for the time it has been running. A charger can break after a good month, so the page says so. Chargers silent for the whole month are the cleanest evidence, because timing can't explain them.

![The official figures beside Chargewatch's, by council area](docs/official.png)

## How it works

```
operator feeds ──► collector ──► tracker ──────────► SQLite ──► stats ──► map page
 (OCPI, every        (cw/collector)  (cw/tracker)        (cw/store)  (cw/stats)  (web/)
  10 minutes)                       one "run" per stretch
                                    of the same status
```

**Data.** ChargePlace Scotland publishes its chargers as an [OCPI 2.2.1](https://evroaming.org/ocpi/) locations feed: sites, each with EVSEs (one per socket or cable you can plug into), each with a status. The feed needs no key. It's about 7 MB and isn't compressed, so Chargewatch polls every 10 minutes by default.

**Status history.** Each poll gives every socket's status now. The tracker keeps one open "run" per socket. If the status hasn't changed, the run is stretched to this poll. If it has, the old run ends and a new one starts. If Chargewatch was off for more than 45 minutes, the gap is left out rather than guessed. The feed's own `last_updated` field doesn't change when a status does, so polling is the only way to see changes.

**States.** Each socket falls into one of three groups:

| Group | OCPI statuses | Why |
|---|---|---|
| Working | available, charging, reserved, blocked | Blocked means a car is in the bay, not that the charger is broken |
| Out of order | inoperative, out of order | The operator says it can't charge |
| No signal | unknown | The charger isn't telling the network anything |

A charger is **fully working** when all its sockets work, has **a socket down** when only some do, is **out of order** when none work and at least one says so, and has **no signal** when none are reporting. A charger whose sockets have all said "unknown" for 30 days or more has **gone quiet**. Most of these have moved to another network. They're counted separately and left out of every other figure.

**Official figures.** Chargewatch finds the newest monthly summary and charge point report on ChargePlace Scotland's [monthly performance page](https://chargeplacescotland.org/monthly-charge-point-performance/), reads both spreadsheets and matches them to chargers by their ID and to council areas by name.

**Owners and areas.** Owners come from ChargePlace Scotland's monthly [asset register](https://chargeplacescotland.org/transition-resource-hub/). Chargewatch finds the newest copy on that page and reads it with the standard library. Council areas come from the ONS boundaries for Scotland's 32 councils, bundled in `cw/data/`.

## Privacy

Search sends what you type to [postcodes.io](https://postcodes.io), a free postcode and place lookup, to turn it into a location. "Near me" uses your browser's location, which stays on your device. The page sets no cookies.

## When the feed itself fails

A feed can fail in ways that look like chargers failing. Two have been seen in ChargePlace Scotland's:

- **Frozen**: the feed keeps answering, but no status changes. Across thousands of sockets something always changes within an hour or two, so after two hours with no change at all Chargewatch treats the statuses as stale, from the last poll where anything changed.
- **Wiped**: almost every socket flips to "unknown" at once. Chargewatch dates this from the feed's own timestamps. If nothing had changed for an hour before it, the feed was already stuck, and the outage starts from the last change instead.

While an outage lasts, every charger keeps its last known status, nothing is added to the history, and none of the time counts in any figure. The page says what happened and when, the map and site cards say "last known", and each outage is listed under "When the feed failed". The outage ends at the first poll where statuses change again and at least half the sockets that were reporting before are reporting again.

The first outage, on 11 and 12 December 2026, began before Chargewatch could spot outages. `tools/repair_outage.py` marked it in the saved history after the fact: it puts back each charger's last real status and, from an older copy of the history, the real "last heard" times the wipe had overwritten.

## Limits worth knowing

- **One network so far.** Chargewatch reads ChargePlace Scotland only. The networks taking over its chargers, and the big commercial ones, either need an access key or haven't published a feed address I could find. Add any you get access to (see below).
- **Statuses are only as good as the operator's data.** A charger can report "available" and still fail to start a session.
- **"Since" times are minimums** for chargers that were already out of order when tracking began. They're marked with a +.
- **The regulations' 99% rule applies to rapid chargers**, and to each operator's network over a calendar year. The comparison figure applies the same counting to every charger here, to show the size of the gap, not to judge compliance.
- **Boundaries are simplified.** A charger on a pier can fall outside every council shape. It then goes to the council with the nearest boundary point within 10 km.

## Settings

Change these in `config.json`. Anything you leave out uses the default in `cw/config.py`.

| Setting | Default | What it does |
|---|---|---|
| `app_name` | `chargewatch/0.1` | Identifies you to the operators |
| `poll_minutes` | 10 | How often to fetch each feed |
| `feeds` | ChargePlace Scotland | OCPI locations feeds to read |
| `area` | `scotland` | Keep only chargers in Scotland, or `null` for everything in the feed |
| `silent_days` | 30 | Days of "unknown" before a charger counts as gone quiet |
| `max_gap_minutes` | 45 | Longer gaps in polling aren't counted |
| `owners.enabled` | true | Fetch owner names from the asset register |
| `published.enabled` | true | Fetch ChargePlace Scotland's monthly reliability figures |
| `site_url` | empty | Where the site is published, for links in the feeds |
| `port` | 8650 | Port for the map page |

## Adding another feed

Any feed published under the regulations works, because they all use OCPI. Add it to `feeds`:

```json
{ "id": "ezo", "name": "EZO", "url": "https://…/ocpi/2.2.1/locations", "headers": { "Authorization": "Token …" } }
```

Chargers from UK-wide feeds are kept only if they're in Scotland, using a rough outline in `cw/geo.py`.

## Tests

```bash
python3 -m unittest discover -s tests
```

The tests cover parsing, the Scotland filter, status runs, gaps, sockets dropping out of the feed, restarts, charger and site states, the time shares, gone-quiet chargers, recording and replay, the asset register reader, council lookups, and reading and comparing the official figures.

## Files

```
chargewatch.py       command line: run, collect, serve, replay, record, check, poll, export
config.json          your settings
cw/sources.py        OCPI feed client, recorder and replay
cw/tracker.py        turns snapshots into a status history
cw/owners.py         reads the ChargePlace Scotland asset register
cw/published.py      reads ChargePlace Scotland's monthly reliability figures
cw/councils.py       which council area a charger is in
cw/stats.py          the numbers for the page
cw/chargers.py       everything about one charger, for its page and feed
cw/feeds.py          Atom feeds
cw/server.py         local web server
cw/data/             council boundaries and the official monthly figures since 2022
deploy/config.json   settings for the scheduled GitHub version
.github/workflows/   the scheduled GitHub workflow
tools/               rebuilds the official history file
web/                 the map page and charger page (Leaflet, OpenStreetMap)
tests/               unit tests
sample/              a recording you can replay
```

## Data and licences

- Charger data: ChargePlace Scotland's open data feed, published under the Public Charge Point Regulations 2023, which require it to be free to use without conditions. The recording in `sample/` is that data.
- Charger owners: ChargePlace Scotland asset register.
- Official figures: ChargePlace Scotland monthly charge point performance.
- Council boundaries: Office for National Statistics, Local Authority Districts (December 2024), Open Government Licence v3.0. Contains OS data © Crown copyright and database right 2024.
- Map data © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors.
- Code: MIT licence (see `LICENSE`).
