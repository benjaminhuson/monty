# Monty

Monty is a custom whole-house automation system for Ben's home. It sits on top of an
existing Home Assistant install and adds three things Home Assistant does not give you:
a live 3D twin of the house, a brain you can talk to, and a recorded history you can
replay. This file is the handoff from the concept session. Read it fully before
writing code.

## The idea in one paragraph

Home Assistant (HA) stays as the device layer: it already talks to every device in the
house. Monty is a separate service that connects to HA over its WebSocket API, keeps
its own model of the house (rooms, devices, people, history), and exposes that model
to a 3D web interface, an LLM agent and, later, voice. Monty never talks to devices
directly. Everything goes through HA.

## Who Monty is

One name for everything: the platform, the voice and the twin are all "Monty".

- Character: a dry, unflappable British butler. Capable first, witty second.
- Short answers by default. "Done." beats a full sentence of confirmation.
- Speaks up unprompted only when it matters (door open with heating on, alarm unset
  at night).
- Explains himself from real state when asked "why". Never guesses.
- Proposes automations and waits for a yes. He never changes how the house behaves
  on his own.

Keep the persona in one prompt file (`brain/persona.md`) so it can be tuned without
touching code.

## Current environment (as of 15 Nov 2026, before the planned rebuild)

This describes the existing install. Ben plans to rebuild HA from scratch (see
Phase 0), so expect names, entity IDs and areas to change.

- Home Assistant OS, core 2026.9.3, on a Raspberry Pi 4.
- URL on the LAN: `http://192.168.1.198:8123`
- Zigbee: a SONOFF Zigbee 3.0 USB Dongle Plus MG24 (`Dongle-PMG24`) is the active ZHA
  coordinator, but **no device has joined it yet**. The previous coordinator (the
  SkyConnect, listed in ZHA as "Home Assistant Connect ZBT-1") is disabled, and the
  SkyConnect itself looks unplugged (its firmware entity is unavailable). The Silicon
  Labs Multiprotocol app is still installed.
- Apps already installed: Matter Server, ESPHome Device Builder, UniFi Network
  Application, TasmoAdmin, Silicon Labs Multiprotocol.
- Integrations with devices: Hive, Tuya (the official integration, which is cloud
  based), Blink, Sonos, Yale Smart Alarm, ZHA, Life360, Cast, LG webOS, IPP printers,
  DLNA, Met.no and the HA mobile app.
- Voice pieces already present: one `stt`, one `tts`, one `conversation` entity.
- 86 real devices, 356 entities. No automations, scripts, scenes or helpers, so a
  rebuild loses no configuration.

### Device inventory, by layer

| Layer | Devices | Notes |
|---|---|---|
| Heating | Hive hub (AlertMe NANO2), Hive thermostat (SLT3), 9 Danfoss radiator valves | 10 `climate` entities. Room-level temperature and demand. |
| Lights | 6 Hive bulbs (Aurora FWBulb01), 6 Tuya bulbs | 12 `light` entities. |
| Sockets | About 20 Tuya smart sockets and plugs, 1 Hive plug | Part of 58 `switch` entities. Several are seasonal (tree, garland, snowflake). |
| Audio | 7 Sonos: Move 2, Play:1, Beam, Era 100, One x2, Roam 2 | Monty's voice output for most rooms. |
| Screens | LG webOS TV, Philips Android TV x2, Bush TV, Chromecast Ultra | |
| Security | Yale Smart Alarm, 18 Blink cameras incl. doorbell, 4 Blink sync modules | 5 `alarm_control_panel` entities. Blink is cloud and battery based: slow motion events, no live tracking. |
| Sensors | Aqara motion sensor and Aqara door sensor, both in the Office | The only real presence sensors in the house, and **offline**: both are still paired to the old coordinator and need re-pairing to the SONOFF. Three more Aqara devices (Sitting Room temperature, Porch temperature, Office switch) are disabled. |
| Network | UniFi, 2 Samsung phones with the HA app | 5 `device_tracker`, only 1 `person` entity configured. |
| Other | HP and Epson printers | |

### Rooms and zones seen in device names

Living Room, Sitting Room, Lounge, Dining Room, Kitchen, Conservatory, Extension,
Office, Bar, Studio, Cellar, Porch, Downstairs Hallway, Downstairs Landing,
Upstairs Landing, Top Landing, Loft, Master Bedroom, Matilda Bedroom, Oliver Bedroom,
Garage, Workshop, Front Garden, Back Garden.

"Living Room", "Sitting Room" and "Lounge" may overlap. Confirm the real room list
with Ben before building the area map.

HA areas that exist today (14): Conservatory, Dining Room, Downstairs Landing, Garden,
Kitchen, Living Room, Master Bedroom (id `bedroom`), Matilda Bedroom, Office, Oliver
Bedroom, Outdoor, Porch, Portable, Sitting Room. No floors are defined. "Lounge"
appears in device names but is not an area.

### Known problems to fix first

All of these are expected to be fixed by the rebuild rather than one by one.

1. 57 of 86 real devices have no HA area: every camera, most radiator valves, all the
   Hive bulbs. Conservatory and Porch have nothing assigned. The twin places things by
   area, so this blocks Phase 2.
2. Only one `person` entity exists. Presence by person needs one per household member.
3. No presence sensing works today: the two Office Aqara sensors are offline (see
   above).
4. Many devices are unavailable: 10 of 12 lights, all the Sonos speakers, the Yale
   alarm, 22 of 58 switches and 4 of 5 device trackers.
5. Names don't match rooms. For example, "Top Landing Lamp" is `light.lounge_lamp`.

## Architecture

```
  Devices ── Home Assistant (Pi 4) ── WebSocket API ── monty-core ──┬── twin (web, 3D)
                                                          │         ├── brain (LLM agent)
                                                     event store    └── voice (later)
```

- **monty-core** (Python, FastAPI). Holds one WebSocket connection to HA, mirrors
  state in memory, writes every state change to the event store, and serves its own
  REST and WebSocket API to the other parts. Nothing else talks to HA.
- **event store**. SQLite to start. Append-only table of state changes with entity,
  old state, new state, attributes and timestamp. This is what the time machine
  replays. Do not rely on HA's recorder for this: its retention is short by default.
  - `state_changed` also fires on attribute-only changes, and some are chatty (Sonos
    media position, signal strength, battery levels). Store attributes as a diff
    against the previous row, with a full snapshot at intervals so replay never has
    to walk from the start. Keep an exclude and throttle list for noisy entities and
    attributes in config.
  - Record from the first day of Phase 1. History is what the brain and the time
    machine run on, and it cannot be backfilled.
- **twin** (TypeScript, Vite, React, three.js via react-three-fiber). Loads a glTF
  model of the house and a mapping file that ties each entity to a room and a
  position. Subscribes to monty-core for live state.
- **brain** (Python). An LLM agent with a small, explicit tool set over monty-core.
  Use the Anthropic API. Check the current docs for model names and tool-use syntax
  before writing this; do not hardcode from memory.
- **firmware**. ESPHome YAML for the presence nodes.
- **hardware**. Printed enclosures. Ben's CAD pipeline is Python with trimesh,
  shapely and manifold3d, and he also uses Blender.

Suggested layout:

```
monty/
  CLAUDE.md
  core/        # FastAPI service, HA client, event store
  brain/       # agent, tools, persona.md
  twin/        # web app
  firmware/    # ESPHome configs
  hardware/    # CAD scripts and STLs
  house/       # house.glb, areas.yaml, entity-map.yaml
  docs/
  docker-compose.yml
  .env.example
```

### House coordinates

One coordinate system for the whole project, fixed before any geometry exists:

- Units are metres.
- Origin at a fixed, measurable point on the ground floor (for example the outside
  corner of the house nearest the front door). Record which point in
  `house/README.md`.
- Y is up, matching glTF and three.js. X and Z are horizontal; record which compass
  direction +X points.
- Each storey's floor height lives in `house/areas.yaml`.

Floor plans must be drawn to real scale. The presence pilot's half-metre target is
meaningless otherwise.

### Talking to Home Assistant

- WebSocket endpoint: `ws://192.168.1.198:8123/api/websocket`.
- Flow: server sends `auth_required`, client sends `auth` with an access token,
  server replies `auth_ok`. Then `get_states` for the snapshot and
  `subscribe_events` with `event_type: state_changed` for live updates.
- Registries (areas, devices, entities) come from the `config/area_registry/list`,
  `config/device_registry/list` and `config/entity_registry/list` commands.
- Also subscribe to `area_registry_updated`, `device_registry_updated` and
  `entity_registry_updated`, and re-sync the registries when they fire. The mirror
  then stays current while areas are being reassigned in HA.
- Auth is a long-lived access token, created on the HA profile page under Security.
  These tokens last 10 years and carry the full rights of the account that made them;
  they cannot be scoped. So: create a dedicated HA user called `monty`, generate the
  token as that user, keep it in `.env`, and never commit it.
- Make `monty` a non-admin user if a non-admin can still run the registry list
  commands. Some config commands require admin, so check this against the live
  instance before deciding, and record the answer here.
  - 14 Nov 2026: `monty` exists and is currently an **administrator**
    (`monty-core rooms` prints which). Everything works as admin. Not yet tested as
    non-admin: turn Administrator off in HA, rerun `monty-core rooms`, and record
    the result here. The rebuild is the natural time: create `monty` as non-admin
    first and only promote it if a registry command is refused.

## Safety rules (not optional)

1. **Read-only until Phase 5.** Phases 1 to 4 never call an HA service. Enforce this
   in code: until Phase 5 the HA client has no method that sends `call_service` or
   any other write command. A rule in this file is not enough.
2. **Action tiers** once Monty can act:
   - Free: `light`, sockets on `switch`, `media_player`.
   - Confirm each time: heating setpoints and schedules; anything creating or editing
     an automation; `scene.turn_on`, `script.*` and `automation.trigger`. Scenes,
     scripts and automations can do anything inside them, including disarming the
     alarm or changing heating. A specific scene or script may be promoted to Free
     only after monty-core has checked that everything it touches is Free-tier.
   - Never available to the brain: disarming the Yale alarm, anything on
     `alarm_control_panel`, `lock` if locks are ever added, camera settings, HA
     configuration, users or tokens. Arming may be allowed later with confirmation.
3. **Deny by default.** Any domain or service not listed in the tier file is
   refused. A device newly added to HA starts with no access.
4. The tier list lives in one config file and is enforced in monty-core, not in the
   prompt. The LLM must not be the only thing standing between a sentence and the
   alarm.
5. Every action Monty takes is logged with what asked for it and why.
6. Camera images stay on the LAN. Do not send camera frames to any cloud API
   without Ben deciding that explicitly.
7. House history is sensitive too: it shows who is home and when. The brain sends
   the Anthropic API only the tool results for the question at hand, never bulk
   history. Ben decides explicitly, before Phase 3 starts, whether presence and
   `person` data may go to the API at all.
8. Secrets live in `.env` only. `.env` is in `.gitignore` from the first commit.

## Build phases

Each phase ends with something that works on its own.

### Phase 0: Housekeeping (no code)
- Ben assigns every device to an area in HA and settles the room list.
- Create the `monty` HA user and token.
- Add `person` entities for the rest of the household.
- Done when: the registry export shows no real device without an area.
- Only the `monty` token blocks Phase 1. Area assignment, the room list and `person`
  entities can happen alongside it; they block `GET /rooms` and Phase 2.

#### Plan: rebuild HA from scratch

Planned in Nov 2026, not done yet. The existing install has no automations, scripts,
scenes or helpers, and Monty's history only started on 14 Nov, so a clean rebuild is
cheap now and gets more expensive later (it changes entity IDs, which breaks
continuity in the event store).

1. Before wiping: take a full HA backup and keep a copy off the Pi. Collect the
   logins for every cloud integration (Blink and Hive will ask for 2FA). Export a
   device inventory with Monty's read-only client into an ignored folder, never the
   repo, since it holds names and IPs.
2. Measure the house and settle the room list and floors first, so HA areas match the
   floor plan the twin uses.
3. Fresh HAOS, booting the Pi from a USB SSD rather than an SD card.
4. Create floors and areas before adding any integration.
5. ZHA on the SONOFF only, with the dongle on a USB extension cable away from the
   Pi's USB 3 ports. Re-pair the Aqara sensors. No Silicon Labs Multiprotocol: the
   SkyConnect gets Thread-only firmware for Matter later, or is retired.
6. Add integrations one at a time, assigning an area and fixing the name of each
   device as it appears. Find out why each unavailable device was offline. Decide
   whether Tuya stays on the cloud integration or moves to local control.
7. A `person` for each household member, with their phones linked.
8. The `monty` user, non-admin first (see above), and a new token in `.env`.
9. Monty side: archive the old `data/events.sqlite`, start a fresh store, and run
   `monty-core rooms`. Done when "Unassigned" is empty.

### Phase 1: Core
- HA WebSocket client with reconnect, state mirror, registry sync (including the
  registry update events).
- Event store, recording from day one, and a small query API (state at time T,
  changes for entity between T1 and T2).
- Monty's own WebSocket feed for clients.
- Done when: `GET /rooms` returns every room with its devices and live state, and a
  light toggled in HA appears in Monty's feed within a second.

### Phase 2: Twin, read-only
- House model. Start with extruded floor plans per storey, at real scale in the
  house coordinate system; a LiDAR scan or Blender model can replace it later
  without changing the code. Keep geometry and entity mapping in separate files.
- Live overlays: lights glow, sockets show on or off, rooms tint by temperature,
  speakers show what is playing, alarm state on the front door.
- Done when: Ben can open the twin on a phone and see the real state of the house.

### Phase 3: Brain (read-only) and time machine
- Tools: `get_state`, `get_room`, `query_history`. No `call_service` yet.
- Chat panel in the twin. "Why is the heating on in the porch?" must be answered
  from state and history.
- Time machine: a scrubber in the twin that replays the event store.
- Needs no hardware, so it comes before the presence pilot.
- Done when: Monty answers ten real "why" and "what happened" questions correctly.

### Phase 4: Presence pilot (Office)
- Three presence nodes: HLK-LD2450 24 GHz radar on an ESP32, built with ESPHome.
  ESPHome has had a native `ld2450` component since 2025.3.0. The module tracks up
  to three targets with X/Y position and speed, talks UART at 256000 baud, and
  needs 5 V, so these are mains powered, not battery.
- The nodes and enclosures can be built and flashed alongside Phases 2 and 3; only
  the twin integration waits for this phase.
- Ground truth for position: tape marks on the Office floor at measured house
  coordinates. The Aqara motion and door sensors only report on or off, so use them
  to check presence and absence, not position.
- Transform each sensor's local X/Y into house coordinates and draw people as dots
  in the twin.
- Printed enclosures with a fixed mounting angle, since the transform depends on it.
- Done when: walking round the Office moves a dot in the twin that stays within
  about half a metre of the real position.

### Phase 5: Actions and pattern spotting
- First phase that calls HA services. Add `call_service` (tiered, enforced in
  monty-core) and `propose_automation`.
- Pattern spotting comes last: Monty suggests automations from history and Ben
  approves or rejects.
- Done when: a Free-tier action works on request, a Confirm-tier action asks first,
  and a Never-tier action is refused by monty-core even when the prompt is told to
  do it. Test that last case directly, not through the LLM.

### Phase 6: Voice and physical
- Spoken replies through Sonos first, since the speakers are already in most rooms.
- Wake word "Hey Monty". The Home Assistant Voice Preview Edition detects wake words
  on the device with microWakeWord and ships with only "Okay Nabu", "Hey Jarvis" and
  "Hey Mycroft". A custom word means training a microWakeWord model and flashing
  custom firmware; openWakeWord models do not work on that device. Budget real time
  for this and verify the current state of the tooling before choosing hardware.
- E-ink room panels (Ben has built with Waveshare panels and a Seeed XIAO ESP32-C3).
- A printed scale model of the house with one LED per room mirroring the twin.
- The Rabbit R1 (being converted to an HA controller) as a handheld remote.

## Hardware

Decided:
- The Pi 4 stays as the HA box.
- A small mini PC runs Monty (core, brain, twin server) under Docker Compose.
- Presence pilot: 3 x HLK-LD2450, 3 x ESP32 boards, 5 V supplies.
- Zigbee: the SONOFF Dongle Plus MG24, on Zigbee only. Already owned.

Not decided:
- Which mini PC. An Intel N100-class box is the working assumption.
- Voice satellite hardware.
- Whole-house energy monitoring (nothing measures the house total today).

Until the mini PC arrives, develop and run Monty on Ben's own computer against the
live HA instance. Read-only phases make that safe.

## Open questions for Ben

1. The definitive room list and which floor each room is on.
2. Floor plans or a scan for the house model: does anything exist already?
3. Tuya is on the official integration, which is cloud based. Move to local control
   during the rebuild? It affects how fast socket state updates.
4. Should Monty be reachable from outside the house, or LAN only? Assume LAN only.
5. How long to keep history. Assume forever until disk says otherwise.
6. May presence and `person` data be sent to the Anthropic API? Needed before
   Phase 3.

## Working conventions

- Python 3.12+, `uv` for environments, `ruff` for lint and format, `pytest`.
- TypeScript strict mode in the twin.
- Small commits, one concern each.
- Record HA fixtures (a states snapshot and a few minutes of events) early, and test
  against those so the test suite never needs the live house.
- Recordings from the real house contain its layout, presence patterns, phone
  trackers, LAN IPs and family names. Keep raw recordings out of the repo (an
  ignored `fixtures/raw/`) and commit only sanitised copies made by a scrub script.
- When a fact about HA, ESPHome or an API matters, check the current docs. Several
  details here were verified in November 2026 and these projects move quickly.
- This may become a Huson DIY video series, so keep the repo presentable and take
  screenshots of milestones into `docs/`.
- All work happens in Claude Code on Ben's Mac, one session per strand of work
  (floor plan, HA rebuild, twin and so on). Cloud sessions can't reach HA on the LAN,
  and the token stays local. Worktree sessions are fine: `monty-core` always reads
  `.env` and writes the event store in the main checkout, never the worktree.
- The `monty` token lives in `.env`. Ben puts it there himself; never ask for it in
  chat.

## Status

- **Phase 1: done (14 Nov 2026).** `core/` has the read-only HA client, house mirror,
  event store, REST API and WebSocket feed (see `core/README.md`). A light toggled in
  HA reached `monty-core watch` within milliseconds. `GET /rooms` works but still
  shows most devices as Unassigned until Phase 0 is finished.
- **Phase 0: in progress.** The HA rebuild is planned (above).
- **Next:** Ben measures the house for the floor plan (`house/floorplan.yaml`, room
  outlines in metres per floor, plus planned sensor positions), then the HA rebuild,
  then Phase 2.
