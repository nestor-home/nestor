# AGENTS.md

Nestor is an open-source framework for intelligent home assistants. This file is for coding agents:
read it before changing anything.

## Commands

```bash
uv sync                      # installs the dev group by default
uv run lefthook install      # once: ruff, ty, the lockfile, Biome and tsc on the files you push
uv run ruff check && uv run ruff format --check && uv run ty check && uv run pytest
```

All four must pass before a change is done; CI runs them on Python 3.12 to 3.14 with `uv sync --locked`.
`pytest` also measures branch coverage and fails under 95 %. It runs the tests in random order
(pytest-randomly; CI seeds every part of a run alike): replay a failure with `--randomly-seed=<the seed it printed>`.
Manage dependencies with `uv add` / `uv remove` only, and commit `uv.lock`.

## Layout

```text
src/nestor/
├── core/                 kernel shared by everything (stdlib only)
│   ├── contracts/        Component lifecycle, capabilities
│   ├── events/           versioned Event base, JSON codec for the log
│   ├── shared/           identifiers, clock
│   └── exceptions.py     error hierarchy
├── modules/              domain modules
│   ├── channels/         entry points (voice, messaging, web) and the assistant they reach
│   ├── conversation/     the central agent (Agent), persona, history rebuilt from the journal (its start summed up once long)
│   ├── cognition/
│   │   ├── model/        the central agent's language model
│   │   ├── tools/        direct tools, the toolbox that runs and logs them
│   │   └── delegation/   executors, durable tasks rebuilt from the journal, delegation tools
│   ├── household/        people and their accounts on channels
│   ├── home/             the home system plugged once (`Home`): its presence, its actions as tools, its rooms
│   ├── memory/           memories filed by place, tied to what they hold for, tidied every night: journaled changes, searchable store, agent tools
│   ├── identity/         diarization and speaker identification ports (opt-in, never authorisation)
│   ├── connectors/       third-party services plugged in from the admin: OAuth, vault, tools, inbound
│   ├── satellites/       pairing, additions, manifests, the `nestor.satellite/1` wire format and its JSON Schemas
│   │                     (the standard: https://nestorhome.dev/docs/satellites/protocol/)
│   ├── initiative/       what the agent says unprompted
│   │   ├── delivery/     the courier and its presence-aware policy
│   │   └── alerts/       alerts rung by a time or by items from inbound sources, triage
│   ├── behavior/         attitude and expressions, translated by the plugged body
│   └── journal/          the append-only event log, live subscriptions, blobs
├── runtime/              composition: configuration, adapter registry, lifecycle
├── http/                 what Nestor's HTTP servers share: a body read within a limit, a file that never runs
├── admin/                the admin over the assembled Nestor: accounts sign in to a JSON API (`api/v1`) that
│                         the web front of `web/` is built on; it also serves that front once built
├── mcp_server/           Nestor's MCP server for executors, served by the admin at `/mcp`: an executor's key
│                         (`Authorization`) and its task's capability (`task`) on every call, tools scoped to the task
│   └── tools/            a module per subject, each a `register(mcp, access)`, listed in `tools/__init__.py`
├── bench/                `nestor bench`: the engine (cases, variants, runs, replay cache, reports); its
│   └── suites/           suites, one folder each with its dataset (`nestor.benches` entry points)
├── cli.py                the `nestor` command, above runtime and admin
├── adapters/             adapters/<family>/<provider>/ — the only place for third-party SDKs (see "Adapters by provider")
│   └── models/           <provider>/: the types of model a provider serves (see "Models" below)
│   └── storage/          SQLite (one WAL database, migrations in schema.py), blobs on disk
└── testing/              doubles and contract suites, mirroring modules/ (shipped with the package)
tests/                    mirrors src/nestor
```

Every domain package follows the same template: `types.py` (values and enums), `ports.py` (abstract
contracts adapters implement), `events.py` (what it writes to the log), `service.py` (domain logic,
or a file named after its class when there are several), `assistant.py` (the tools and instruction
section the central agent gets from it), and an `__init__.py` that exposes the public names. Split a
module into sub-packages as soon as it holds more than one concept (`cognition/model`,
`cognition/delegation`, `initiative/delivery`, `initiative/alerts`); tests mirror the same tree.

New modules (memory, home, initiative, channels, identity, perception) and the `runtime/` and
`adapters/` packages are created when their first ticket lands, not before.

Layers only depend on more stable ones: `core` ← `modules` ← `runtime` ← `admin`, and `bench` beside
the admin; `testing` sees `core` and `modules`; adapters may import anything and are the only place for third-party SDKs; the
runtime may assemble the built-in storage adapters, and the admin may use FastAPI and pydantic.
`tests/test_architecture.py` enforces it.

## Architecture rules

1. **The core never depends on a vendor.** Third-party SDKs are imported only inside
   `nestor.adapters`. Allowing a package elsewhere (`THIRD_PARTY_ALLOWED`) is a design decision.
2. **Contract first.** Define or evolve the port and its contract suite before writing an adapter.
3. **Minimum hardware is a CPU, a microphone and a speaker.** Robots, cameras, screens are optional
   capabilities: their absence disables a feature, never breaks the assistant.
4. **The central agent stays fast.** Nothing slow sits in the conversation loop; long work is
   delegated to an `Executor`, frequent short actions are direct tools.
5. **The event log is the source of truth.** Every observable effect (turn, tool call, task, memory
   change, proactive speech, policy decision) is an `Event`.
6. **Integrate, don't reimplement.** Home Assistant for the home, MCP for third-party tools,
   external agents for long tasks, an existing voice pipeline for realtime audio.
7. **Measure before adopting.** Providers, models and tuning are chosen on reproducible benchmarks;
   untested capabilities are labelled as such.

## Models

A model is one of six types (`ModelType`: language, embedding, image, speaker, transcription, speech). Each type is an
abstract class deriving from `nestor.core.Model`, owned by the module that uses it (`LanguageModel` in cognition,
`EmbeddingModel` in cognition.embedding, `ImageModel` in cognition.images, `SpeakerModel` in identity,
`TranscriptionModel` and `SpeechModel` in channels), with its contract suite in `nestor.testing` when it has methods
to check. A provider is a package `adapters/models/<provider>/` laid out as every adapter (see "Adapters by
provider"), with one module per type it serves (`language.py`, `embedding.py`, `image.py`, `transcription.py`,
`speech.py`, `speaker.py`) holding the class `<Provider><Type>` deriving from the type, and nothing else.
`settings.py` holds, per type, `<Provider><Type>Settings` and `build_<type>`; the wire format has modules of its
own (`wire.py` for what it encodes, `stream.py` for a streamed answer it decodes, `api.py` for its HTTP client).
`__init__.py` defines one plugin per type, named after the type:
`language = Plugin(Family.MODEL, "<provider>", <Provider>LanguageSettings, build_language, serves=LanguageModel)`,
declared as the entry point `<provider>-<type> = "nestor.adapters.models.<provider>:<type>"`. The configuration
names a model by `type` and `provider`; the runtime builds it and checks it is of that type. Transcription and speech
models run in the voice pipeline: they derive from `adapters/models/pipecat` (shared by the family, not a provider)
and wrap their Pipecat service, so a new provider is a few lines; `adapters/models/common.py` is what the providers
share (the OpenAI-compatible endpoints' settings, tool calls streamed in fragments, files in base64, the dialogue as
the turns of a native API). A new type is a member of `ModelType`, its base class and its contract, and its counting
wrapper in `modules/usage/metered.py`.

Every call says what it consumed with `nestor.core.report(Usage(units, cost, served))`, once it is billed (after the
provider answered, and in a stream's `finally`, so that a cut or failed answer counts what it cost): the units the
provider counts (`Unit`: tokens, cached and written to the cache apart, pictures, seconds heard, characters spoken),
what it billed when it says (`Money`, nano-dollars, never a float), and the model that answered. An adapter never
prices nor attributes: the runtime wraps every model of `models` in a counted one (`metered`), the `PriceBook` prices
(the provider's word, the model's `price:`, the public list, nothing for `local` models), and the work says on whose
behalf it runs (`attributed`, `attribute`) where it starts. Each call becomes a `usage.recorded`; the ledger
(`/api/v1/usage`, `nestor usage`) is its projection. Plugins get the models themselves (`Services.models`), not counted:
the live voice pipeline is not in the ledger.

## Adapters by provider

Every provider is a package of its own, split by concern; nothing monolithic. What several providers of a family
share lives at the family's root (`adapters/<family>/<shared>.py` or a `common/` package), never inside one
provider's package.

```text
adapters/<family>/<provider>/
  __init__.py    the provider's documentation (what it is, how it is configured, its limits), its plugin(s) and
                 `__all__`: no class, no function
  settings.py    its pydantic settings and `build` (models: one settings class and one `build_<type>` per type)
  <role>.py      the adapter class(es): channel.py, connector.py, executor.py, source.py; models: one module per type
  <protocol>.py  one module per protocol, API or format it speaks: api.py for its HTTP or RPC client, events.py or
                 messages.py for what it receives, wire.py for what it encodes, stream.py for what it decodes,
                 tools.py for its tools…
```

Every plugin carries its card (`card=Card(summary=..., docs=..., needs=...)`, from `nestor.modules.system.selfmap`):
one line in English saying what it lets Nestor do, its page of the documentation on nestorhome.dev by slug and section
(`tools#search`), and what the household provides (a key, an account, a server…). The runtime builds the map of Nestor
from the cards (`runtime/selfmap.py`: plugged, installed but not configured, missing what it imports, and the packages of
the ecosystem in `ECOSYSTEM`), and the agent reads it with `about_nestor`, with the section of the page, read online.
`pytest -m live tests/adapters/docs` checks every card's page and section against the site.

One plugin per provider, `plugin = Plugin(...)` in `<provider>/__init__.py`, declared as
`<kind> = "nestor.adapters.<family>.<provider>:plugin"`; models declare one per type (see "Models"). Tests mirror the
packages (`tests/adapters/<family>/<provider>/`), tests of shared code sit at the family's root. A private helper used
by another module of the package becomes a public name of the module that owns it; a helper two providers need goes
to the family's shared module (for channels, `adapters/channels/messaging.py`, the base of every messaging channel;
for executors, `adapters/executors/common.py`, `process.py` and `jsonrpc.py`).

## Code conventions

- **Ports** are abstract classes deriving from `Component` (name, capabilities, `start`/`close`,
  async context manager). Their docstring states the contract; `nestor.testing` checks it.
- **Values** are frozen dataclasses (`slots=True`, `kw_only=True` when there are many fields);
  closed sets are `StrEnum`s. No dicts of loosely typed data across module boundaries.
- **Events** are declared in the owning module's `events.py`:
  `class TaskStarted(Event, event_type="task.started")`. Payloads are plain data (see
  `nestor.core.codec`); changing one means bumping `version` and overriding `upgrade`, which
  turns a record of the previous version into the new one as it is read.
- **Errors** derive from `NestorError`. Adapters translate vendor exceptions into `ProviderError`
  (with `transient` set) — a vendor exception never reaches a module.
- **Async**: explicit timeouts, cancellation honoured, resources released in `close`.
- **Logs** are for whoever runs the instance: WARNING for a fault, INFO for a change of state that matters to
  them (started, connected, a service back), DEBUG for the rest. Nothing is logged again and again while nothing
  changes: an outside service that stops answering is told once and its return once, with how long it was gone
  (`Availability`, in `adapters/common/availability.py`); the retries in between are DEBUG. Libraries chatty at
  INFO (`httpx`, `mcp`) are set to WARNING by the command line unless `--verbose`.
- **Helpers**: a generic helper (encoding, HTTP, text, files) lives in a module of its own, shared by what
  needs it (`adapters/models/common.py`, `adapters/common/text.py`, `http/files.py`), never as a
  private function at the bottom of a business file. Look for an existing one before writing it, and prefer
  the standard library or a proven implementation to a hand-rolled one.
- **Public API**: each module exposes its names in `__init__.py` (`__all__`); import from the module
  (`from nestor.modules.cognition import Executor`), not from its files, outside that module.
- Python 3.12+ syntax (`type` aliases, `X | None`), fully typed and checked with `ty`; `ruff`,
  line length 120. Code, docstrings and identifiers in English.
- **Texts**: what people read goes through Fluent (`locales/<lang>/*.ftl`), in every locale shipped.
  What the model reads stays in English in the code, whatever the household's language: the prompt's
  rules, tool names and descriptions, and their schemas (the model answers in the persona's language).
  Logs, exception messages for developers and the command line's help are English too.
- No secrets in the repository; secrets come from the environment.
- Keep the repository lean: no new Markdown files unless users or agents need them.
- **The admin API has one contract.** A closed set in a response or a query is its domain `StrEnum`
  (never a `Literal` or a `str` restating it, never a `cast`), so `web/openapi.json` lists its values.
  The admin reads the client generated from that file (`pnpm api:generate`: `src/api/schema.gen.ts`,
  with each enum's values) and names its schemas in `src/api/types.ts`; no hand-written shape, union
  or list repeats the server, and the mocks keep their state in those types. The API sends values,
  not their labels: the admin ships Nestor's labels (`locales/*/labels.ftl`) and labels a value with the
  server's select message (`role-name`, `task-status`, `journal-kind`…), which has a variant for every value. What
  the mock server answers beyond the schema (configuration schemas, the kind of each event type, the
  scopes of each role) is written by `nestor admin mocks` into `web/src/mocks/server/`. Tests check
  that `openapi.json` and those files are current, and CI that the client is. A table the admin keys
  by a server enum is a `Record` over it, so a new value fails the typecheck until the admin handles it.
- **The admin API is laid out by resource** (`admin/api/v1/<resource>/`; `app.py` assembles them):
  1. `schemas.py` holds what the resource takes and sends, nothing else; each `XOut` is built from the
     domain by its `of`, so a conversion lives with the shape it produces.
  2. `routes.py` holds the handlers and their dependencies, thin: check, call the domain, `XOut.of`. No
     module-level helper.
  3. What a resource reads or decides gets a module named for it (`journal/feed.py`); domain knowledge goes
     down into `modules/` or the runtime (`Nestor.heard_rooms`), sessions into `admin/auth` (`SessionCookie.open`).
  4. A resource imports nothing of another but its `schemas.py`, to send a shape that resource owns (the
     household sends `ConnectionOut`). `shared.py` holds only what every resource builds on (`Input`,
     `PersonRef`, `People`, `MessageOut`), `access.py` who may reach what (one rule per thing, on
     `Caller`) and whether a feature is on, `errors.py` the error shapes.
  5. Tests follow the same tree (`tests/admin/api/v1/<resource>/`); what crosses resources (the OpenAPI
     document, permissions) stays at the top. Moving code keeps `web/openapi.json` byte for byte.

## Admin (`web/`)

React (Vite, TanStack Router and Query, Tailwind, shadcn/ui on Base UI, Project Fluent), built into
`src/nestor/admin/static/app/` and served by Nestor. On the mocks, sign in as `mathis` (owner) or `lea`
(admin) with the password `nestor`; satellites pair with the code `424242`.
`NESTOR_URL=http://localhost:8470 E2E_LOGIN=… E2E_PASSWORD=… pnpm e2e:live` runs the e2e suite on a
throwaway instance. The visual identity lives in `web/src/styles/tokens.css`, the logo slot in
`web/src/components/wordmark.tsx`, the admin's texts in `web/src/locales/{en,fr}/*.ftl` (the server's own
messages come from `GET /api/v1/i18n/{locale}`), and the agent's figure is the
[`@nestor-home/character`](https://github.com/nestor-home/nestor-character) package, shown through
`web/src/components/agent-figure.tsx`.

- `pnpm lint` runs the project's Biome plugins (`web/lint/*.grit`): no native form controls or
  hand-written ARIA widgets in features, no Base UI or cmdk imports outside `components/ui`, no presence
  variants on cmdk attributes, no boolean `data-*` attributes that render `"false"`.
- Copy: a text earns its place only if it tells the person something they need (a consequence, a rule,
  the next step, how to fix an error). No description that restates its title, no "here you can…" intro,
  and almost no em dashes (a period, a colon, parentheses or a middle dot instead):
  `web/src/i18n/catalog.test.ts` fails on all three. The agent speaks in the first person only where it
  speaks (its line on the home page, empty states, toasts after what it does); system texts stay neutral.

### Interface

The admin is built around what the household does, not around the server's modules.

- **Spaces.** The rail (it folds to its icons: `[` or ⌘B, remembered) holds four spaces and settings
  (`features/shell/nav.ts`): Today (the household now),
  Talk, Ongoing (everything the agent does on its own, by where it stands) and The house (people, rooms,
  devices). Settings holds what the installation is made of. A new feature joins the space where a person
  would look for it; it never gets a rail entry of its own. Detail pages belong to a space (`covers`) and their
  breadcrumb leads back to it.
- **Depth.** A page shows; a thing opens in place. A list item opens a side sheet (`SideSheet` with `SheetPanel`:
  kind, title, facts, actions at its foot) when a glance and one action are enough, and leads to its page only
  when it has a story of its own (a person, a connection, a task's whole run). Creating or changing is a
  `FormDialog` or `FormSheet` opened by a button; a destructive or sensitive action is a `Confirm` over whatever
  is open. No form at the bottom of a page.
- **One set of pieces** (`components/`), never a hand-written copy: `PageHeader` (title, one sentence, actions),
  then the page's body in `grid gap-10`; `Section` (title, count, aside); `.surface` for anything raised that
  holds content (a card, a list: `RowList`, a `Panel`), `Empty` inside the place where things would be;
  `IconTile` for what kind of thing a card is, `Avatar` for a person, `BrandMark`/`KindMark` for a service or a
  channel, `Status` for a state, `Tag` for data, `Facts`/`Fact` for a thing's facts, `Chips` for the lanes of a
  list, `TabNav` for the pages of one thing. A card that opens is a `button` or a `Link` with `.surface`.
- **Add where it is listed.** Wherever a page lists things one can add (a person's accounts, the household,
  the devices), the way to add one is there: an `AddCard` closing the grid, or a button in the section's `aside`
  that opens the form in place or leads to it with what is already known (`?owner=` for a person's account).
  What only the agent creates (alerts, tasks) offers to ask it.
- **Visual, not flat.** A card leads with a mark (tile, avatar, logo), then its title in medium weight, then one
  muted line; a state is a colour and a word, never a colour alone. Titles in the display face (`display-2` for
  a page, `display-3` for a section, `font-serif` 1.35rem for a card that stands for a thing), everything else
  in the UI face. Mono only for what is typed or copied (ids, tool names, commands). No uppercase labels, no
  eyebrow above a title, no decorative left border, no numbered markers unless the content is a sequence.
- **Colour and shape** come from `styles/tokens.css` and `styles/world.css` only: paper and ink, ember for what
  is live or the agent's, sage, amber and brick for states, `--radius-surface` for surfaces and the small
  radius for controls. The rail and the sky of the Today scene set their own `color-scheme`, so the tokens
  resolve dark inside them whatever the theme.
- **Charts** are drawn in SVG by the pieces of `features/usage/charts.tsx` (stacked columns, ranked bars, hour by
  day, sparkline, segmented bar), never a chart library: thin marks, a 2px gap of paper between touching marks,
  hairline grids, text in ink, a tooltip on every mark that the page repeats elsewhere, and the series colours
  `--series-1…6` in that order (each validated in both themes; a seventh value is "other", `--rule-strong`). A colour
  follows its value whatever the filters: people and models in the configuration's order, the server's values in
  their enum's.
- **Phone first.** Every screen is laid out for 375 px, then widened: grids go from one column up, a row of
  actions wraps, a sheet takes the screen from below. Nothing scrolls sideways but a row of `Chips`.

### Front tests

Vitest runs the test files in one module graph (`isolate: false`) and in random order: whatever a test changes
outside React must be back as it was when it ends. `src/test/setup.ts` does it for everything shared: rendered
trees, the mock server's handlers and data, spies and stubbed globals, the locale, `localStorage` and
`sessionStorage`, the CSRF token, faked time. A test that changes anything else (a module's own state, a global
it sets by hand) puts it back in its own `afterEach`, or the reset goes into `setup.ts` when several need it. A file
that replaces a module with `vi.mock` is listed in `MOCKING` (`vite.config.ts`), which runs it in a graph of its own.

## Benchmarks

A variant is a fragment of `nestor.yaml` (a whole one works too), with the suite's knobs under `bench`;
`${NAME}` resolves from the environment and the `.env` next to it. `--replay` scores a run again from the
recorded replies, `nestor bench compare <run> <run>` sets two side by side. A run writes
`bench-results/<suite>/<started>-<variant>/results.json` (dataset hash, variant with its secrets masked,
the models that answered, Nestor's version and commit, every case's output and model calls with latency,
tokens and cost) and a self-contained `report.html`; replies are cached in `.bench-cache/`, keyed by
model, request, repetition and seed. Neither folder is committed.

A suite is a plugin: a `nestor.bench.Suite` in the `nestor.benches` entry-point group, with its JSONL
dataset next to its code (`src/nestor/bench/suites/alert_triage/` is the example). It reads the records
into cases, runs one case with the trial's models (every call measured and replayable) and sums the
results into metrics and findings, whose labels are Fluent messages. A suite calls the models of the roles
it measures; with a single model in the variant, every role takes it.
`models: {fake: {type: language, provider: alert-triage-fake}}` runs alert-triage without a network.

## Docker

The image starts as root only to give `/data` to its `nestor` user (uid 1000) when the folder is not
already its own, as Docker creates a missing bind mount owned by root, then runs as that user
(`docker-entrypoint.sh`); started with `--user`, it runs as given.

## Tests

A test earns its place by catching a bug no other test catches. Before writing one, answer:

1. Which observable behaviour or contract does it protect, and which credible regression makes it fail?
2. Why does no existing test prove it? A contract has **one owner**, at its strongest boundary: the real owner
   with fake I/O beats a mocked collaborator. Extend the keeper's table rather than add a sibling test.
3. Does it need an export, a parameter or a hook that only tests use? Then test at the real boundary instead,
   and never add the seam.

Write down how the code could fail before writing the test. Then:

- Prove the test can fail: break the owner once (an inverted condition, a dropped write), see it red, restore it.
  A fix or a regression test that never went red proves nothing.
- Assert what a user or a caller observes. Never a private attribute, a call shape, a storage key, or an expected
  value the code under test computed. Strict outcomes: "allowed" is the success status, not "not 403".
- The name is a promise: a test called "without secrets" checks for the secrets; a contract that names accents
  feeds accents.
- Doubles are not under test. They run a port's contract suite only where they stand in for the real thing, and
  mocks are fed by the real source (the admin's mocks read the server's catalogues and error codes).
- Ports have a **contract suite** in `nestor.testing`; real adapters run it, and each suite rejects a broken
  double.
- Think through the provider outage, the cancellation, the restart and the missing optional capability when
  listing how the code could fail; test those that are contracts, not each one by habit.
- Coverage is measured, and stays above 95 % through real behaviours: uncovered code is tested for a behaviour
  or deleted, never covered by a test written for the line, never excluded.
- Hardware and network paths use doubles; real-provider tests are marked `live` and opt-in.
- An audit marks every test (retain, fix, consolidate into a named keeper, delete with the proof that remains),
  reads the owner before deciding, and breaks the owner to check every fix and merge.
