# Management SDK — REST reference

`AsyncClient` / `Client` are the REST side of the SDK: everything you configure
*before* a call — Pipes, phone numbers, voice profiles, outbound calls, sessions,
recordings, transcripts, API keys. The surface spans **two independent planes**
(the supervoice management plane and the backend-core platform plane), and the
one decision that matters most is which of the **two number surfaces** you use:
the answer is `client.telephony.numbers.attach`. The runtime half of the SDK —
`AgentRunner`, the per-call `Session`, hooks — is a different package and lives
in [04-connectivity-sdk.md](04-connectivity-sdk.md).

Read the docs in the order *00 overview → 01 quickstart → 02 run-your-agent →
03 management (this doc) → connectivity → adapters*; the filenames on disk are
authoritative and every link here resolves.

## Planes and clients

Everything below hangs off `client.py::AsyncClient.__init__`, which builds three
HTTP clients and hands all of them the same `Auth` strategy. Three clients, two
planes: the orchestrator is a third *base URL* on the management plane, not a
plane of its own — its base is the management base with a trailing `/platform`
swapped for `/orchestrator`, and it carries the same auth.

```mermaid
flowchart LR
    app["Your script<br/>AsyncClient / Client"]
    subgraph mgmt["Management plane — supervoice"]
        m["pipes · calls · numbers · trunks<br/>sessions · recordings · transcripts · api_keys"]
        o["sessions.end / transfer / merge<br/>(orchestrator service)"]
    end
    subgraph plat["Platform plane — backend-core"]
        t["telephony.numbers · telephony.trunks<br/>telephony.overview · voice_profiles"]
    end
    app -- "_http · host/platform" --> m
    app -- "_orch_http · host/orchestrator" --> o
    app -- "_platform_http · host/api/v2/platform" --> t
```

| Namespace | HTTP client | Plane | Auth it accepts |
|---|---|---|---|
| `pipes`, `calls`, `numbers`, `trunks`, `sessions`, `recordings`, `transcripts`, `api_keys`, `domain_dictionaries`, `tools` | `_http` | Management (supervoice) | `Bearer` api key direct, or DRF token / JWT through the backend-core speech proxy |
| `sessions.end` / `.transfer` / `.merge` | `_orch_http` | Management (supervoice), orchestrator base | same strategy as above |
| `telephony.*`, `voice_profiles` | `_platform_http` | Platform (backend-core) | DRF token or JWT only — **never** a Bearer api key |

One `Auth` serves all three clients, so a single client object cannot be in
Bearer mode for the management plane *and* token mode for the telephony plane.
Build two clients when you need both.

`Client` is a blocking facade over `AsyncClient` (`client.py::_SyncResource`);
it raises `RuntimeError` when called from inside a running event loop
(`client.py::_run_blocking`). Every example below is async.

## Auth

Three strategies, all exported from the package root (`unpod/__init__.py`) and
all defined in `management/_auth.py`:

| Strategy | Header(s) it sends | Reaches |
|---|---|---|
| `BearerAuth(api_key)` | `Authorization: Bearer <key>` | supervoice directly — its dependency is `HTTPBearer` (`platform/auth.py::get_auth_context`), so any other scheme is refused |
| `TokenAuth(token, org_handle=None)` | `Authorization: Token <token>`, plus `Org-Handle` when set | backend-core DRF `TokenAuthentication` — the platform plane and the speech proxy |
| `JWTAuth(token, org_handle=None)` | `Authorization: JWT <token>`, plus `Org-Handle` when set | the same backend-core surfaces, with a platform user JWT |

### Precedence — read this before debugging a 401

`client.py::AsyncClient.__init__` picks a strategy in this order:

1. an explicit `auth=` argument;
2. **`UNPOD_PLATFORM_TOKEN`** → `TokenAuth(token, org_handle=UNPOD_ORG_HANDLE)`;
3. the `api_key=` argument, else `UNPOD_API_KEY` → `BearerAuth(api_key)`;
4. otherwise `ValueError`.

Step 2 sits *above* the `api_key=` argument: with `UNPOD_PLATFORM_TOKEN` set in
the environment, `AsyncClient(api_key="sk_...")` still sends `Authorization:
Token …` and your api key is never used. The SDK also calls `load_dotenv()` at
import time (`client.py`), so a `.env` file in the working directory counts as
"set". Getting this wrong shows up in one of two ways:

- token auth against direct supervoice — `HTTPBearer` refuses the request;
- Bearer auth against `client.telephony.*` or `client.voice_profiles` — DRF
  refuses it, because those views authenticate with `TokenAuthentication` /
  `UnpodJSONWebTokenAuthentication` only.

`Org-Handle` is attached only when the strategy is given an `org_handle`. The
telephony endpoints require it (their permission set includes `IsOrgMember`);
the voice-profile endpoints require an authenticated token but no org handle.

## Configuration

| Variable | Effect |
|---|---|
| `UNPOD_BASE_URL` | The single knob every base is *derived* from — `https://<host>/platform` (`_base_url.py::service_base`) and `https://<host>/api/v2/platform` (`_base_url.py::platform_base`) |
| `UNPOD_SERVICE_BASE_URL` | Overrides the management base |
| `UNPOD_PLATFORM_BASE_URL` | Overrides the platform (telephony / voice-profile) base — there is no constructor argument for this one |
| `UNPOD_ORCHESTRATOR_BASE_URL` | Overrides the base used by `sessions.end` / `.transfer` / `.merge` |
| `UNPOD_API_KEY` | Bearer api key (`Client`/`AsyncClient` direct mode only — `AgentRunner` no longer reads it) |
| `UNPOD_PLATFORM_TOKEN` | DRF token; **wins over** `UNPOD_API_KEY` for `Client`/`AsyncClient`, and is the only credential `AgentRunner` accepts (with `UNPOD_ORG_HANDLE`) |
| `UNPOD_ORG_HANDLE` | The `Org-Handle` sent alongside the token |

`UNPOD_ORCHESTRATOR_URL` is a different variable and belongs to the Agent
Runner's WebSocket connection (`connectivity/runner.py`), not to this client.

Resolution order per client, all in `client.py::AsyncClient.__init__`:

| Client | Order |
|---|---|
| Management (`_http`) | `base_url=` → `UNPOD_SERVICE_BASE_URL` → `service_base()` → `https://api.unpod.ai/platform` |
| Orchestrator (`_orch_http`) | `orchestrator_base_url=` → `UNPOD_ORCHESTRATOR_BASE_URL` → the management base with a trailing `/platform` swapped for `/orchestrator` → the management base unchanged |
| Platform (`_platform_http`) | `UNPOD_PLATFORM_BASE_URL` → `platform_base()` → the management base with a trailing `/platform` swapped for `/api/v2/platform` → the management base unchanged |

> **No single base URL serves every management resource today.** `pipes`,
> `calls` and `numbers` spell an `/api/v2/platform/...` prefix inside their own
> request paths, while `sessions`, `recordings`, `transcripts`, `api_keys` and
> `trunks` request bare `/v1/...` — and all of them run on the same `_http`
> client. Whichever value you pick, one half misses. The workaround the verified
> quickstart run used, and what a real fix requires, are in
> [01-quickstart.md § Known gaps](01-quickstart.md#known-gaps) (#1). The SDK's
> own tests still assert the pre-migration paths
> (`tests/test_management.py::test_numbers_list` expects `/v1/numbers`), which is
> the same drift seen from the other side.

## Numbers — two surfaces, one verdict

**Use `client.telephony.numbers.attach`.** Its module docstring
(`telephony/__init__.py`) calls attaching a number to an agent "the PRIMARY
flow"; it is the surface backed by live routes on both sides; and it is the one
that takes an `agent_id` — the same rendezvous key your Agent Runner registers
under, though on the default termination the platform additionally demands a
platform agent carrying that handle (the precondition below).

| | `client.telephony.numbers` (plane B) | `client.numbers` (plane A) |
|---|---|---|
| Module | `telephony/__init__.py::NumbersResource` | `management/numbers.py::NumbersResource` |
| Base | `https://<host>/api/v2/platform` | `https://<host>/platform` |
| Identifier | E.164 number (`"+14155550101"`) | opaque `number_id` (`NUM_…`) |
| Binds to | an `agent_id` (default) or a `pipe_id` | a `pipe_id` |
| Auth | DRF token / JWT plus `Org-Handle` | Bearer api key direct, or token via the proxy |
| Verdict | **Primary** | Legacy — three of its six methods aim at routes that do not exist (below) |

### `telephony.numbers.attach` — the primary flow

```python
available = await client.telephony.numbers.list()  # status "not_assigned" = attachable
result = await client.telephony.numbers.attach(
    "+14155550101",  # one E.164 string, or a sequence of them
    agent_id="my-voice-agent",
)
r = result.numbers[0]
print(r.ok, r.connection_state, r.error)
```

> **Precondition: that example only works if a platform agent whose handle is
> `my-voice-agent` is owned by your org.** With the default
> `attach_type="agent"`, backend-core gates the whole request on agent ownership
> *before it touches any number* —
> `views_telephony.py::TelephonyNumbersViewSet.attach` runs
> `Pilot.objects.filter(handle=agent_id, owner=org).exists()` and, on a miss,
> answers HTTP 400 with a body of `{"agent_id": …, "numbers": [], "message":
> "Agent not found for this organization."}`. It is an anti-IDOR gate: the agent
> path resolves the Pilot by handle alone, and handles are not globally unique,
> so an ungated attach could bind a number to — and mutate the telephony config
> of — another org's agent. A `pipes.create(agent_id=…)` Pipe or a running Agent
> Runner does **not** satisfy it: a Pilot is a platform-side record, created
> through the dashboard/platform API, not by this SDK.

**The escape hatch: `attach_type="pipeline"`.** That termination is deliberately
exempt from the Pilot gate — the gate's own condition is `agent_id and
attach_type != "pipeline"` — because the pipeline path never resolves a Pilot at
all: `telephony/services/attach.py::_attach_pipeline` creates the LiveKit trunks,
rebuilds the dispatch rule, and forwards `agent_id` to supervoice as an opaque
string, matched there against your own project-scoped pipes. Gating it would
force every supervoice agent to keep a Django twin. It costs one extra argument:
`pipe_id` is required, and the serializer rejects the request up front without it
(`serializers.py::AttachAgentToNumbersSerializer.validate`):

```python
result = await client.telephony.numbers.attach(
    "+14155550101",
    agent_id="my-voice-agent",  # opaque here — no Pilot row needed
    attach_type="pipeline",
    pipe_id=pipe.pipe_id,  # required on this path
)
```

Full signature (`telephony/__init__.py::NumbersResource.attach`) — everything
after `numbers` is keyword-only:

| Parameter | Type | Meaning |
|---|---|---|
| `numbers` | `str \| Sequence[str]` | One E.164 number or several. A bare `str` counts as one number, never iterated character by character (`telephony/__init__.py::_as_number_list`) |
| `agent_id` | `str \| None` | The agent the number routes to. Optional — omitting it wires the number for agent use without binding one yet, and skips the ownership gate entirely (the gate reads `if agent_id and attach_type != "pipeline"`). **When set on the default termination it must be the handle of a platform agent your org owns**, or the request 400s with `"Agent not found for this organization."` (precondition above) |
| `attach_type` | `"agent" \| "pipeline"` | Termination path. The SDK omits the key when unset and the platform defaults it to `"agent"`. `"pipeline"` is the Pilot-gate-exempt path — `agent_id` travels to supervoice as an opaque string |
| `pipe_id` | `str \| None` | **Required when `attach_type="pipeline"`** — the supervoice pipe the number routes to |
| `bridge_slug` | `str \| None` | Advanced: target a specific voice bridge instead of the org's resolved one |
| `region` | `str \| None` | Advanced: region for a newly created bridge |

Behaviour worth knowing:

- **E.164 validation lives on the platform**, so the SDK cannot drift from it.
- **Partial success.** The response is an `AgentAttachResult` whose `numbers`
  list carries one `NumberResult` per input, each with its own `ok` / `error`.
  The platform answers 201 when at least one number attached, 400 when none did.
- **`connection_state`** on each result is the SBC link lifecycle, echoed from
  the platform as the stored enum name: `NOT_LINKED`, `PENDING_VERIFY`, `LINKED`
  or `ERROR`.
- **`detach(numbers)`** is the inverse and needs only the numbers — termination,
  agent and pipe are read from the stored record. It *releases* the supervoice
  number record rather than deleting it, so the number stays available for a
  later attach.
- **`overview()`** on the namespace
  (`telephony/__init__.py::TelephonyNamespace.overview`) returns per-number
  lifecycle plus cross-plane sync state: `bridge_slug`, `connection_state`,
  `termination_kind`, `agent_id`, `provider`, `sync_state`, `in_sync`.

`list()` sends `include_assigned=true`, so you see your org's attached numbers
as well as the claimable pool; another org's assigned numbers are never returned
either way.

### Status vocabularies differ per plane

Same field name, two vocabularies — check which resource produced the object
before comparing its `status`.

| Plane | Values | Where they come from |
|---|---|---|
| `client.telephony.numbers` → `telephony/__init__.py::Number` | `not_assigned`, `assigned`, `closed` | Derived by `Number._derive_status` from the platform's `state` plus `active`, so `not_assigned` **always** means attachable: an unassigned-but-inactive number reports `closed` |
| `client.numbers` → `models/number.py::Number` | `available`, `assigned`, `in_call`, `disabled` | supervoice's `NumberStatus`. The field also accepts a raw `state` key (`AliasChoices("status", "state")`), so a platform response carrying `NOT_ASSIGNED` lands in `status` verbatim |

### `client.numbers` — what still works

The verdict column judges the request **path** against the routes that exist;
whether it lands also depends on the base URL composing correctly (the callout
above).

| Method | Path it sends | Live route? |
|---|---|---|
| `sync()` | `POST /api/v2/platform/speech/v1/numbers/sync` | Yes — the backend-core speech proxy forwards it to supervoice `platform/routers/numbers.py::sync_numbers` |
| `detach(number_id)` | `DELETE /api/v2/platform/speech/v1/numbers/{id}/attach` | Yes — same proxy, `platform/routers/numbers.py::detach_number` |
| `list(...)` | `GET /api/v2/platform/telephony/numbers/` | Reaches the **platform** pool listing, not supervoice's. Rows are `{id, number, active, state}`, which is why `status` reads `NOT_ASSIGNED` |
| `attach(number_id, pipe_id, agent_id=)` | `POST /api/v2/platform/telephony/numbers/{id}/attach-numbers/` | **No route matches.** The platform's attach is `telephony/numbers/attach/` (no id in the path); `attach-numbers/` belongs to trunks |
| `delete(number_id)` | `DELETE /api/v2/platform/telephony/numbers/{id}` | **No route matches** on that plane |
| `release(number_id)` | identical to `delete` | Same endpoint, two method names (`management/numbers.py::NumbersResource.release`) — neither is live |

`sync()` returns a **summary dict, not a list of numbers**:

```python
summary = await client.numbers.sync()
print(summary)  # {"synced": 12, "new": 2}
```

Those keys are supervoice's own return value
(`platform/routers/numbers.py::sync_numbers`): `synced` counts every number
found on the LiveKit inbound trunks, `new` counts the ones inserted this run.
Existing numbers are never downgraded.

The pipe-attach that *is* live — what `client.numbers.attach` aims at — is
`POST /v1/numbers/{id}/attach` with a body of `{"pipe_id": …, "agent_id": …}`
(`platform/routers/numbers.py::attach_number`). It answers `409 number_in_use`
when the number is mid-call and `409 number_already_assigned` when another
binding won the race. Detaching on this plane *deletes* the supervoice number
document, where the plane-B detach releases it.

## Voice profiles

Read-only catalog of STT + TTS bundles. **This resource moved planes**: it reads
backend-core's `/voice-profiles/` on `_platform_http`
(`management/voice_profiles.py`), not supervoice. Three consequences:

- it needs `UNPOD_PLATFORM_TOKEN` (or an explicit `TokenAuth` / `JWTAuth`); a
  Bearer `UNPOD_API_KEY` is refused;
- it does *not* need `Org-Handle` — that view's permission set is
  `IsAuthenticated` alone, unlike telephony's;
- its body is double-wrapped (the view returns `{"data": …}` and the platform
  renderer wraps that again), which the resource unwraps twice for you.

```python
profiles = await client.voice_profiles.list()
profile = await client.voice_profiles.get("VP_openai_alloy")
```

`list(language="hi")` accepts and sends the parameter
(`management/voice_profiles.py::VoiceProfilesResource.list` puts it in the query
string), but **the server does not honor it today**: the backing view
(`views.py::VoiceProfilesV2ViewSet.get`) reads no query params and returns every
`status=active` profile. The filter silently no-ops, so filter by `language` on
the client side.

Only `list` and `get` exist; profiles are managed upstream. When creating a Pipe
you may pass either `profile.name` or `profile.profile_id` — supervoice resolves
both (`platform/routers/pipes.py::_resolve_voice_profile`). Prefer the
`profile_id`: names are editable, and the seeded catalog has already renamed one
(`VP_openai_alloy` is `"Ankit"` in
`platform/seed/voice_profiles.py::GLOBAL_PROFILES`, not `"Alloy"`), which turns
a hard-coded name into a 422 `voice_profile_not_found`.

## Domain dictionaries — the words an agent hears and says

`client.domain_dictionaries` (`management/domain_dictionaries.py`, supervoice
`/v1/domain-dictionaries`). One dictionary per *domain*, reused by every agent
tagged with that domain. Three sections:

| Section | Feeds | `key` | `value` |
|---|---|---|---|
| `vocabulary` | STT keyterms | the term | an optional misheard variant |
| `pronunciation` | TTS | the term | its respelling |
| `fillers` | what the agent says while thinking | language code (`en`, `hi`) | phrases, one per line |

**Two steps, and both are load-bearing.** The dictionary is one object; the
agent's `domain` tag is another. Nothing looks a dictionary up by name at call
time — the runtime reads the tag off the agent row
(`supervoice/composition.py::_domain_of`) and loads the dictionary it names.
A dictionary with nothing tagged changes no call.

```python
# 1. author it (REPLACES this tenant's rows for the domain — not a merge)
await client.domain_dictionaries.upsert(
    "gamestop",
    vocabulary={"PowerUp Rewards": "power up rewords", "Xbox Series X": ""},
    pronunciation={"GameStop": "GAME-stop"},
    fillers={"en": "One moment…\nLet me check that…"},
)

# 2. tag the agent — this is what makes a call use it
await client.agents.voice.create(
    "gamestop-support", brain=Prompt("You are…"), domain="gamestop"
)
# or retag a live agent; reaches every voice of the group
await client.agents.update("gamestop-support", domain="gamestop")
```

`upsert` accepts a mapping (shown above), a list of `{"key":…, "value":…}` rows,
or a list of `models.KVItem` — so a fetched dictionary round-trips unedited.
Since it REPLACES the tenant layer, add a single term by reading first:

```python
doc = await client.domain_dictionaries.get("gamestop")
rows = [{"key": i.key, "value": i.value} for i in doc.vocabulary]
rows.append({"key": "Pro Day", "value": ""})
await client.domain_dictionaries.upsert("gamestop", vocabulary=rows)
```

**Three bundled seeds need no rows at all**: `banking`, `real_estate`,
`hospital`. Tagging an agent `domain="banking"` works with an empty project —
the seed resolves server-side, and your `upsert` rows layer on top (tenant wins
per key). A *custom* domain with no rows and no seed resolves to nothing, so the
tag applies no keyterms and no fillers; that is the one silent failure here, and
`get()` returning empty `vocabulary`/`fillers` is how you see it.

Reads are MERGED (seed ∪ tenant) — `vocabulary` is what the runtime will use,
`seed_vocabulary` is the bundled half read-only, so you can tell what you
inherited from what you typed. `.keyterms` computes the exact keyterm list the
recognizer receives (key AND variant, deduped).

`list()` rows carry the same merged sections as `get()`, so auditing every
domain takes one request:

```python
for row in await client.domain_dictionaries.list():
    print(row.domain, len(row.vocabulary), "terms →", row.keyterms)
    print("  agents:", row.agent_ids, "| fillers:", [f.key for f in row.fillers])

await client.domain_dictionaries.clone("banking", "acme-banking")  # 409 if it has rows
await client.domain_dictionaries.delete("gamestop")
```

A listing row reports what its agents actually boost, not only what you typed:
tagging a playbook `domain="banking"` creates the tenant document with
`agent_ids` and **no rows**, so a listing that echoed storage would say zero
terms while every call boosts the seed's eight. Both `list()` and `get()` run
the server's one merge (`domain_dictionary.resolve_dictionary`, the same call the
runtime makes), so a seed shipped in a later release shows up with no migration.

Two flags that are easy to misread on a listing row:

- **`seeded`** is a *filename* check. An alias domain — `"Medical"`, which
  resolves to the `hospital` seed — reports `seeded=False` while carrying that
  seed's words. It answers "is there a `Medical.yaml`?", which is also what
  `delete` branches on (reset vs. remove).
- **`resolved_key`** names the seed behind the words (`"hospital"` for the row
  above, `None` for a genuinely unseeded domain). This is the flag to read when
  you want to know where a row's content came from.

`list()` also carries `updated_by_user_id` / `updated_at` — who last edited the
dictionary and when, for a "last modified" column. Rows from a platform that
predates the widened listing parse fine: every section defaults to empty.

`delete` means two different things by design: a **seeded** domain is *reset*
(your overrides drop, the seed and the tags remain), a **custom** domain ceases
to exist (agents and voice profiles pointing at it are untagged).

`attach` / `detach` write only the `agent_ids` reverse index — what the
Dictionaries pane lists. They do **not** change which dictionary an agent
speaks with; that is the `domain=` tag. Creating an agent with `domain=` writes
both (`platform/routers/agents.py::_sync_dictionary_index`), so you rarely call
them directly. One dictionary per agent is enforced: attaching pulls the agent
out of every other domain.

The older `client.agent.voice.create(...)` surface takes `domain=` too, and for
a playbook brain stamps it on the playbook document as well, so the authoring UI
shows the same tag.

## Tools — built-ins, tools you author, and attaching either

`client.tools` (`management/tools.py`, supervoice `/v1/tools` and
`/v1/custom-tools`). Two kinds of tool, one id-based verb for connecting
either to an agent:

| Kind | Who implements it | How it reaches an agent |
|---|---|---|
| built-in | the platform (`handover_tool`, `end_call`, …) | `attach` flips its `config_key` |
| custom | you, as an HTTP call | stored once, referenced BY ID |

```python
catalog = await client.tools.list()
for t in catalog.builtin:
    print(t.name, t.availability, t.config_key)  # always | opt-in
print(catalog.custom.methods, catalog.custom.max_timeout_s)
```

**A custom tool is stored once and attached by id**, the same author-once /
attach-many shape as domain dictionaries. Editing the URL or headers later
reaches every agent using it. Embedding the definition on each agent instead
means a changed endpoint has to be rewritten on all of them, and the ones that
get missed keep calling the old URL in silence.

```python
tool = await client.tools.create(
    "check_order_status",  # the name the MODEL calls
    url="https://api.example.com/orders/{{ args.order_id }}",
    description="Look up the status of a customer order by its id.",
    method="GET",
    headers={"Authorization": "Bearer {{ env.ORDERS_API_KEY }}"},
    args={
        "order_id": {
            "type": "string",
            "description": "The order number the caller reads out.",
            "required": True,
        }
    },
    timeout=8,
)

await client.tools.attach("check_order_status", agent_id)  # your own tool
await client.tools.attach("handover_tool", agent_id)  # a built-in
```

`create` is create-or-**replace** (`PUT`) — a second call with the same
`tool_id` overwrites the definition, it does not merge into it.

Two template namespaces are expanded inside `url`, `headers` and `body`:

| Template | Resolves to |
|---|---|
| `{{ args.NAME }}` | an argument the model supplied on the call |
| `{{ env.NAME }}` | an environment variable **on the worker** |

`env` deliberately does not read stored config. A credential held in the tool
row would sit in the database in plaintext and travel into a worker process
shared with other tenants — so an operator sets the variable on the deployment
and the tool names it.

`args` is `{name: {"type": …, "description": …, "required": …}}` and becomes the
schema the model is offered. The description is the only thing the model has to
decide *when* to call the tool, so write it for a reader who cannot see your
API. `catalog.custom.arg_types` lists the types this deployment accepts.

Rejected **on write, not at call time**: an unknown arg type, a private or
reserved URL, and an id that shadows a built-in all raise from `create` — so a
broken tool never reaches a live call as a silent no-op.

```python
for t in await client.tools.list_custom():
    print(t.tool_id, t.method, t.url, t.agent_ids)

await client.tools.detach("check_order_status", agent_id)
await client.tools.delete("check_order_status")
```

`delete` removes the tool **and** detaches it from every agent. Both, because an
id left attached to a tool that no longer exists makes those agents resolve
nothing — which looks exactly like the model choosing not to call it.

An always-on built-in (`end_call`) reports itself attached and changes nothing;
`detach` on one answers **409**. `attach`/`detach` return the raw server payload
(a `dict`), not a model.

## Noise cancellation — cleaning the caller's audio

One knob, `noise_cancellation`, on the same surfaces as ambience. It filters
the CALLER's audio before it reaches STT, so it changes what the agent *hears*;
it never touches what the agent says.

| Value | Runs where | Needs |
|---|---|---|
| `rnnoise` | in the media pipeline, any transport | nothing |
| `hush` | in the media pipeline, any transport | the Weya NC library + model on the server |
| `aic` | in the media pipeline | ai-coustics SDK + licence |
| `krisp` | in the media pipeline | Krisp SDK + `.kef` model |
| `bvc`, `bvc-telephony` | LiveKit Cloud's room layer, before the pipeline | a LiveKit Cloud deployment |
| `none` | nowhere — raw audio | — |

```python
from unpod import Client, NoiseCancellation, Prompt

client = Client()

client.agents.voice.create(
    "gamestop-support",
    brain=Prompt("You are…"),
    noise_cancellation=NoiseCancellation.hush,
)

# or change it on a live agent; reaches every voice of the group
client.agents.update("gamestop-support", noise_cancellation="none")
```

**Omitting it is not the same as `"none"`.** Unset leaves the deployment's own
`SUPERVOICE_NOISE_BACKEND` in charge, which is what every agent created before
this field has been running on. `"none"` is this agent asking for raw audio.
There is no way back to "unset" through the API once a value is stored — name
the backend you want instead.

The field is stored on the agent row and read at call time, so it applies to
every brain type and every call door, like `domain`. The response models echo it
(`AgentVoice.noise_cancellation`, `Agent`, `Pipe`), so a write can be confirmed
without querying the database.

One caveat worth knowing: a backend whose model, library or licence is missing
on the server degrades to **no filtering** rather than failing the call. So a
202 here is proof the value was stored, not proof the model loaded — the worker
logs which backend it actually resolved.

## Background sound — the room a caller hears behind the agent

Ambience is mixed into the agent's outgoing audio for the whole call. Three
independent knobs, and conflating any two of them is the mistake worth avoiding:

| Argument | Says | Unset means |
|---|---|---|
| `background_sound` | WHICH room — `office`, `city`, `forest`, `crowded_room`, `none` | no bed (ambience is opt-in on the track) |
| `background_sound_enabled` | WHETHER any bed plays | on |
| `background_sound_volume` | HOW LOUD — a **gain** in `0.0`–`1.0`, not a percentage | the platform's own level (currently `0.3`), never silence |

```python
from unpod import BackgroundSound, Client, Prompt

client = Client()

client.agents.voice.create(
    "gamestop-support",
    brain=Prompt("You are…"),
    voice_profile="hindi-female-warm-hd",
    background_sound=BackgroundSound.office,
    background_sound_volume=0.45,
)

# Level alone; the room is untouched.
client.agents.update("gamestop-support", background_sound_volume=0.15)

# Off for now — the room is REMEMBERED, so switching back on picks it up again.
client.agents.update("gamestop-support", background_sound_enabled=False)
```

`background_sound_volume=0.0` is a **silent bed**, not the off switch — use
`background_sound_enabled=False` for that, and it keeps the chosen room. A level
outside the range raises `ValueError` at the call site rather than on the round
trip, because the mistake it catches (`30`, meaning "30%") would otherwise play
at full level.

Fixed for the call, by design: the agent cannot turn its own ambience up
mid-sentence, and nothing about the bed is reachable by the LLM or the caller.
Both creation surfaces take all three arguments — `client.agents.voice.create`
(`/v1/agents`) and `client.agent.voice.create` (`/v1/agent/voice`) — as does the
deprecated `client.pipes.create`. `client.pipes.update(pipe_id, **kwargs)`
forwards them too.

Requires supervoice with the ambience-volume field. Against an older
deployment, `/v1/agent/voice` answers **422** for these keys and
`/v1/pipes` PATCH ignores them silently.

## Thinking sound — what the caller hears while the agent thinks

A short clip that fills the silence between the caller finishing and the agent
replying. It starts when the caller's turn reaches the agent's brain and stops
the moment the agent starts speaking (a filler like "one moment" counts as
speaking, so the clip stops under it too). One clip per turn, picked at random
from the preset, played once. It is mixed **over** the background sound, never
instead of it, and works with no background sound at all.

| Argument | Says | Unset means |
|---|---|---|
| `thinking_sound` | WHICH clip — see the keywords below | **no thinking sound** (it is opt-in) |
| `thinking_sound_volume` | HOW LOUD — a **gain** in `0.0`–`1.0`, not a percentage | the platform's own level (currently `0.6`, which sits clearly above the default ambience) |

Keywords (`ThinkingSound` enum, or the plain string):

| Keyword | Sounds like |
|---|---|
| `keyboard_typing` | someone typing on a keyboard |
| `realistic_office` | a short burst of office activity |
| `busy_call_center` | a short burst of call-centre chatter |
| `none` | no thinking sound (use it to switch a set one off) |

```python
from unpod import Client, Prompt, ThinkingSound

client = Client()

client.agents.voice.create(
    "gamestop-support",
    brain=Prompt("You are…"),
    voice_profile="hindi-female-warm-hd",
    thinking_sound=ThinkingSound.keyboard_typing,
    thinking_sound_volume=0.6,
)

# Level alone; the preset is untouched.
client.agents.update("gamestop-support", thinking_sound_volume=0.8)

# Switch it off.
client.agents.update("gamestop-support", thinking_sound=ThinkingSound.none)
```

There is no separate on/off switch: the preset is the switch, and `none` is
off. Every clip is levelled to the same reference loudness, so one volume
number sounds about equally loud whichever preset is picked. A level outside
the range raises `ValueError` at the call site. The same create and update
surfaces as the background sound take both arguments
(`client.agents.voice.create`, `client.agents.update`,
`client.agent.voice.create`, the deprecated `client.pipes.create` /
`client.pipes.update`).

Requires supervoice with the thinking-sound fields. Against an older
deployment, `/v1/agent/voice` answers **422** for these keys and the other
routes ignore them silently.

## Pipes

A Pipe binds a voice profile to an `agent_id`. The real signature
(`management/pipes.py::PipesResource.create`):

```python
pipe = await client.pipes.create(
    name="my-voice-agent",
    voice_profile="VP_openai_alloy",  # optional; profile_id or catalog name
    agent_id="my-voice-agent",  # must match your AgentRunner's agent_id
    agent_endpoint=None,  # optional static fallback URL (legacy serve transport)
    recording=False,
    max_call_duration_s=3600,
)
```

There is no `system_prompt`, `first_message` or `first_speaker` parameter — what
the agent says lives in your entrypoint code. `update` is a PATCH taking
arbitrary keyword arguments (`PipesResource.update(pipe_id, **kwargs)`); PATCH is
supervoice's only pipe-update verb. `get`, `list` and `delete` complete the set.

## Calls

```python
call = await client.calls.create(
    agent_id="my-voice-agent",  # takes priority over pipe_id
    to_number="+19995550001",
    from_number="+14155550101",
    instructions="Customer prefers Hindi.",
    data={"customer_id": "C123"},
)
print(call.call_id, call.status)  # SCL_…  pending
```

`management/calls.py::CallsResource.create` resolves its arguments like this:

| Argument | Rule |
|---|---|
| `agent_id` / `agent` | `resolved_agent = agent_id or agent` — `agent=` is an alias kept for older callers |
| `pipe_id` | Optional. Given `agent_id`, the platform resolves the Pipe bound to that agent server-side; both keys are sent when both are supplied |
| `to_number` / `user_number` | `to_number or user_number` — `user_number=` is the alias |
| `from_number`, `instructions`, `data` | Sent only when not `None` |

Creation is asynchronous: the platform enqueues the call and the returned `Call`
reflects the queued state, not completion — poll `calls.get(call_id)`.
`calls.list(status=, pipe_id=)` filters (`status` goes out as `call_status`), and
`calls.hangup(call_id)` ends a live one, synthesising
`Call(status="hangup_requested")` when the platform answers with an empty body.

Outbound dispatch also passes a publish gate on the platform side that a
registered Agent Runner alone does not satisfy — see
[01-quickstart.md § Known gaps](01-quickstart.md#known-gaps) (#2).

### `calls.attach` — put an agent in a room you already have

```python
call = await client.calls.attach(
    room_name="my-livekit-room",  # existing room in the same LiveKit project
    agent_id="my-voice-agent",  # agent_id OR pipe_id, one is required
    from_number="+14155550101",
    to_number="+19995550001",
    direction="inbound",  # or "outbound"
    data={"metadata": {"task_id": "T1"}, "context": {"tier": "gold"}},
    callback_url="https://example.com/call-events",
    callback_secret="whsec_…",
)
print(call.call_id, call.status)
```

Attaches a platform agent to an **existing** LiveKit room (same LiveKit project)
that the platform does not own. This is not `numbers.attach`, which binds a phone
number to an agent.

| Argument | Rule |
|---|---|
| `room_name` | Required |
| `agent_id` / `pipe_id` | At least one must be non-empty, else `ValueError` before any request |
| `from_number`, `to_number`, `data`, `callback_url`, `callback_secret` | Sent only when not `None` |
| `direction` | Always sent; defaults to `"inbound"` |

Behaviour:

- Idempotent per `room_name`: a repeat returns the existing live call.
- The platform never deletes the room. `calls.hangup` on an attached call removes only the platform's agent from it.
- `data["metadata"]` is echoed on call events. `data["context"]` goes to the agent and is never stored or returned.
- `callback_url` / `callback_secret` give you signed call events.

Errors: 404 `agent_not_found` / `room_not_found`; 409 `room_busy` / `admission_refused` (with a `reason`); 503 `claims_unavailable`; 402 when the org is blocked.

## Sessions — and the three things called `Session`

The name collides three ways. They are unrelated types, and only the first is a
live object.

| Type | Import | What it is |
|---|---|---|
| `Session` (runtime) | `from unpod import Session` → `connectivity/session.py::Session` | The per-call object your entrypoint drives: `say`, `run`, `transfer`, hooks, `dialog_machine`. Documented in [04-connectivity-sdk.md](04-connectivity-sdk.md) |
| `Session` (REST DTO) | `from unpod.models import Session` → `models/session.py::Session` | What `sessions.list` / `.get`, `recordings.list` and `transcripts.list` / `.get` return: `session_id`, `status`, `transcript`, `recording_url`, timings |
| `OrchestratorSession` | `from unpod.models import OrchestratorSession` → `models/orchestrator_session.py::OrchestratorSession` | The orchestrator's own session shape (`tenant_id`, `state`, `participants`). Modelled and exported, but no resource method returns it today |

`from unpod import Session` and `from unpod.models import Session` are different
classes with the same name — alias one of them if you need both in a module.

```python
sessions = await client.sessions.list()
session = await client.sessions.get("RM_abc")
token = await client.sessions.create_token(pipe_id="pipe_xyz", metadata={"user": "u1"})
```

`create_token` mints a short-lived credential a backend hands to a browser so
the browser never sees the api key; it returns `SessionToken(token, expires_at)`.

Lifecycle operations run on the **orchestrator** client, not the platform one
(`management/sessions.py::SessionsResource`), and are unavailable through the
backend-core proxy, which fronts the management plane only:

```python
end = await client.sessions.end("RM_abc")  # → SessionEndResult
tr = await client.sessions.transfer(
    "RM_abc",
    to_type="sip",  # "sip" | "agent" | "webrtc" | "livekit"
    to_config={"number": "+15551230000"},
    mode="warm",  # "cold" (default) | "warm"
    warm_handoff_ms=4000,
    drop_participant_id=None,
)  # → SessionTransferResult
mg = await client.sessions.merge(
    primary_session_id="RM_primary",
    secondary_session_ids=["RM_other"],
    drop_participants=None,
)  # → SessionMergeResult
```

`SessionMergeResult.outcomes` reports one `MergeOutcome` per secondary session
(`session_id`, `status`, `moved_participant_ids`, `error`).

## Recordings and transcripts

Neither has a standalone object on the management plane. Both endpoints return
**sessions**, and the payload you want hangs off the session
(`management/recordings.py`, `management/transcripts.py`):

```python
for s in await client.recordings.list(call_id=None):
    print(s.session_id, s.recording_url)

for s in await client.transcripts.list():
    for turn in s.transcript:  # list[TranscriptEntry]
        print(turn.role, turn.content)  # "agent" | "user", then the text
```

`transcripts.get(session_id)` is a session read too — there is no per-transcript
endpoint. Note the second transcript shape in the package:
`models/transcript.py::TranscriptTurn` (`speaker`, `text`, `timestamp_ms`,
`timing`) and its `Transcript` container are modelled and exported but returned
by no resource; what you actually receive is
`models/session.py::TranscriptEntry`.

## SBC call control — `telephony.calls`, `telephony.inbound`, `parse_call_event`

**PREVIEW.** These methods go through the unpod call-API proxy
(`/api/v2/platform/sbc/v1/...`, backend-core UNPO-154), which checks org
membership and ownership of each call, and forwards to SuperSBC under its admin
key. The org must have the call API switched on (default off), otherwise the
proxy answers 403 `call_api_disabled`. Routes are in
`telephony/calls.py::CALL_API_PATHS`.
Do not confuse these with `client.calls`, which are agent calls. For a
step-by-step guide (credentials, webhook receiver, error codes,
troubleshooting) see [08-telephony.md](08-telephony.md).

```python
from unpod.telephony import TelephonyAPIError, parse_call_event

call = await client.telephony.calls.create(
    "+9180XXXXXXXX",
    "+9198XXXXXXXX",
    role="agent",
    status_callback_url="https://you.example/events",
    status_callback_format="json",
)
leg_b = await client.telephony.calls.add_participant(
    call.call_id, "+9180XXXXXXXX", "+9197XXXXXXXX", role="customer"
)
await client.telephony.calls.play_audio(
    call.call_id, url="https://you.example/hold.mp3"
)
await client.telephony.calls.end(call.call_id)

# In your webhook handler: pass the RAW body and the headers.
# The secret comes from client.telephony.webhook_secret (rotate() shows it in full once).
event = parse_call_event(raw_body, request.headers, secret=WEBHOOK_SECRET)
print(event.event, event.call_id, event.leg_id, event.hangup_cause)
```

| Method | Contract op |
|---|---|
| `calls.create(from_, to, ...)` | `createCall`; sends a fresh `Idempotency-Key` per call unless you pass `idempotency_key=` |
| `calls.list(...)` / `calls.get(id)` | `listCalls` / `getCall` |
| `calls.end(id)` / `calls.hangup(id, reason=, code=)` | `endCall` / `hangupCall` |
| `calls.add_participant(id, from_, to, ...)` / `calls.remove_participant(id, leg_id)` | `addParticipant` / `removeParticipant` (max 2 participants) |
| `calls.play_audio(id, url=)` / `calls.stop_audio(id)` / `calls.speak(id, text)` | `playAudio` / `stopAudio` / `speakAudio` (the proxy refuses `file=`: use a public https `url=`) |
| `calls.transfer(id, target, type=)` / `transfer_complete` / `transfer_cancel` | `transferCall` / `transferComplete` / `transferCancel` |
| `calls.send_dtmf(id, digits)` / `calls.record(id)` / `calls.get_recording(id)` | `sendDtmf` / `recordCall` / `getRecording` |
| `inbound.set_trunk` / `get_trunk` / `set_did` / `get_did` | `setTrunkInboundConfig` / `getTrunkInboundConfig` / `setDidInboundOverride` / `getDidInboundEffective` |
| `webhook_secret.get()` / `webhook_secret.rotate()` | the org's call-event signing secret (masked / full once; rotate is admin-only) |

Errors raise `TelephonyAPIError`. `.code` is SuperSBC's `code` or the proxy's
`detail` (`call_api_disabled`, `from_not_owned`, `invalid_url`, ...).

`parse_call_event` verifies SuperSBC's `X-Webhook-Signature: t=<ts>,v1=<hex>`
header (HMAC-SHA256 over `"<ts>.<raw body>"`), rejects signatures older than
`tolerance` seconds (default 300), and accepts form-encoded or JSON bodies. It
raises `WebhookSignatureError` on a missing, wrong or stale signature.

## Trunks — two surfaces, neither primary

| Surface | Path | Status |
|---|---|---|
| `client.trunks` | `/v1/trunks` on the management base | Direct-supervoice only. The route is live (`platform/routers/trunks.py`, mounted under `/platform/v1` by `platform/main.py::create_platform_app`) and the server needs `PLATFORM_ENCRYPTION_KEY` set, but the backend-core speech proxy deliberately does **not** forward `trunks` — so this resource is unreachable through a hosted proxy base URL |
| `client.telephony.trunks` | `/telephony/trunks/…` on the platform base | **BETA.** The Leg-A / bring-your-own-carrier path (your SIP carrier → SuperSBC). Leg A is the hardcoded SuperSBC default today, so this is not yet the production flow — `telephony/__init__.py::TrunksResource` says exactly that in its own docstring |

For wiring numbers to agents neither is the answer: use
`client.telephony.numbers.attach` (Leg B). `client.trunks` stays useful only
against a supervoice you address directly:

```python
from unpod.models import TrunkCreate

trunks = await client.trunks.list()
trunk = await client.trunks.create(
    TrunkCreate(
        name="main-trunk",
        type="livekit",  # "livekit" | "byo"
        provider_trunk_id="lk-trunk-id",
    )
)
await client.trunks.delete(trunk.trunk_id)
```

A BYO trunk instead carries `byo_config=ByoConfigCreate(provider=, sip_domain=,
auth_username=, auth_password=, transport="tls")`; the password is stored
server-side and never returned.

`client.telephony.trunks` adds `get`, `attach_numbers(trunk_id, number_ids,
bridge_slug=, region=)` and `detach_numbers(trunk_id, number_ids)`, which take
integer number **ids** (not E.164) and return an `AttachResult` carrying the
carrier `origin_endpoint` — the shape the BYO path needs and the agent-attach
path deliberately omits.

## API keys

```python
key = await client.api_keys.create(name="ci-pipeline", org_id="ORG_abc")
print(key.raw_key)  # plaintext — returned once, at creation only
```

`project_id` is optional and defaults to `org_id` server-side. `create` is the
resource's only method.

## Models reference

Fields as declared in `src/unpod/models/`. Every model sets `extra="allow"`, so
server-side additions surface as attributes without an SDK release.

### `models/number.py::Number` (plane A)

| Field | Type | Notes |
|---|---|---|
| `number_id` | `str` | Aliased from `id`; numbers coerce to `str` |
| `project_id` | `str \| None` | |
| `number` | `str` | E.164 |
| `trunk_id`, `provider_trunk_id` | `str \| None` | |
| `trunk_type` | `str` | Defaults to `"livekit"` |
| `country`, `capabilities` | `str \| None`, `list[str]` | |
| `status` | `str` | `available` / `assigned` / `in_call` / `disabled`; also accepts a raw `state` key |
| `pipe_id`, `active_call_id` | `str \| None` | |
| `created`, `modified` | `datetime \| None` | `created` aliases `created_at` |

### `telephony/__init__.py::Number` (plane B)

Two fields only — `number` and `status` — by design: the Postgres id is not
exposed, because every verb on that plane takes the E.164 number. Sibling result
models: `NumberResult` (`number_id`, `number`, `connection_state`, `agent_id`,
`ok`, `error`), `AgentAttachResult` (`agent_id`, `numbers`, `message`),
`AgentDetachResult` (`numbers`, `message`), `NumberOverview`, plus the
trunk-path `AttachResult` / `DetachResult` / `OriginEndpoint` / `Trunk`.

### `models/pipe.py::Pipe`

Carries `domain` — the domain dictionary this agent speaks with, or `None`
(applies no dictionary).

| Field | Type | Notes |
|---|---|---|
| `pipe_id`, `project_id`, `name` | `str` | |
| `voice_profile_id` | `str \| None` | Aliased from `voice_profile` |
| `agent_id` | `str \| None` | Your Agent Runner's rendezvous key |
| `agent_endpoint` | `str \| None` | Static fallback URL (legacy `serve` transport) |
| `recording` | `bool \| dict` | |
| `max_call_duration_s` | `int` | Default 3600 |
| `number_id`, `number` | `str \| None` | Set by attach, not by `pipes.create` |
| `status` | `str` | Default `"active"` |
| `first_speaker` | `str \| None` | |
| `fillers` | `dict` | |
| `created`, `modified` | `datetime \| None` | |

### `models/domain_dictionary.py::DomainDictionary`

`domain`, `resolved_key` (the bundled seed it resolved to, `None` for a custom
domain), `vocabulary` / `pronunciation` / `fillers` (merged — what the runtime
uses), `seed_vocabulary` / `seed_pronunciation` (bundled, read-only), `settings`
(filler knobs), `agent_ids` (reverse index), `updated_by_user_id`. Rows are
`KVItem(key, value)`. `.keyterms` is a computed property, not a server field.

`DomainListItem` is `domain` + `seeded` + `agent_ids`.

### `models/call.py::Call`

| Field | Type | Notes |
|---|---|---|
| `call_id` | `str` | Accepts `id` or `call_id` |
| `project_id`, `pipe_id`, `agent_id` | `str` / `str \| None` | |
| `direction` | `str` | Default `"outbound"` |
| `from_number`, `to_number` | `str \| None` | `to_number` also accepts `user_number` |
| `number_id`, `trunk_id`, `session_id`, `room_name` | `str \| None` | |
| `instructions` | `str \| None` | |
| `data` | `dict` | Arbitrary per-call payload |
| `started_at`, `ended_at`, `created`, `modified` | `datetime \| None` | |
| `duration_s` | `float \| None` | |
| `status` | `str` | Default `"pending"` |
| `end_reason` | `str \| None` | |

`Call.id` and `Call.user_number` are read-only aliases of `call_id` and
`to_number`.

### `models/session.py::Session`

| Field | Type | Notes |
|---|---|---|
| `session_id`, `project_id` | `str` | |
| `room_name`, `call_id`, `pipe_id` | `str \| None` | |
| `participant_count`, `participants`, `features` | `int`, `list[str]`, `list[str]` | |
| `started_at`, `ended_at`, `created`, `modified` | `datetime \| None` | |
| `duration_s` | `int \| None` | |
| `status` | `str` | Default `"active"` |
| `end_reason` | `str \| None` | |
| `transcript` | `list[TranscriptEntry]` | `role`, `content`, `timestamp` |
| `recording_url`, `summary` | `str \| None` | |
| `usage` | `dict` | |

### `models/voice_profile.py::VoiceProfile`

`profile_id` (accepts `profile_id` / `id` / `agent_profile_id`), `project_id`
(`None` = global), `name` (aliased `persona`), `description`, `gender`,
`quality` (aliased `quality_tier`), `languages`, `language`, `stt_provider`,
`stt_model`, `stt_languages`, `tts_provider`, `tts_model`, `tts_voice`,
`tts_language`, `voice_temperature`, `voice_speed`, `voice_prompt`,
`greeting_message`, `estimated_cost_per_min_usd` (aliased `price_per_minute`),
`latency_ms` (aliased `latency_p95_ms`), `created`, `modified`. The legacy
spellings are also exposed as read-only properties.

### `models/trunk.py::Trunk` and `models/api_key.py::ApiKey`

`Trunk`: `trunk_id`, `project_id`, `name`, `type` (`"livekit"` / `"byo"`),
`status`, `provider_trunk_id`, `byo_config_provider`, `byo_config_sip_domain`,
`byo_config_auth_username`, `byo_config_transport`, `created`, `modified`.
`ApiKey`: `key_id`, `name`, `org_id`, `project_id`, `status`, `created`,
`raw_key` (creation only).

### `models/tool.py::BuiltinTool`, `CustomTool`, `ToolCatalog`

Plain dataclasses, not pydantic models — so unlike the rest of this page they
do **not** carry `extra="allow"`, and a server-side field the SDK does not
declare is dropped on read.

`BuiltinTool` is `name`, `description`, `availability` (`always` | `opt-in`),
`config_key` (`None` when there is nothing to configure) and `parameters`.

`CustomTool` is `tool_id`, `description`, `method`, `url`, `headers`, `body`,
`args`, `timeout` and `agent_ids` (the agents it is attached to).

`ToolCatalog` is `builtin: list[BuiltinTool]` plus `custom: CustomToolSupport`
— `supported`, `config_key`, `arg_types`, `methods`, `default_timeout_s`,
`max_timeout_s`, `notes`, `example`: what a tool of your own may look like on
*this* deployment.

### Exported but returned by nothing here

`PipeCreate`, `PipeUpdate` and `CallCreate` are modelled request bodies, but
`pipes.create`, `pipes.update` and `calls.create` build plain dicts and never
use them. `Recording`, `Transcript`, `TranscriptTurn`, `TurnTiming` and
`OrchestratorSession` are returned by no method on this surface.
`CallMetrics`, `CostBreakdown`, `TokenUsage` and `RunnerStats` belong to the
connectivity runtime (`connectivity/metrics.py::MetricsTracker.live`,
`connectivity/runner.py::AgentRunner.stats`), not to any REST call.

## Next

- [01-quickstart.md](01-quickstart.md) — the verified end-to-end run these
  resources appear in, plus the two known gaps referenced above.
- [02-run-your-agent.md](02-run-your-agent.md) — the `agent_id` you attach
  numbers to, and the process that registers it.
- [04-connectivity-sdk.md](04-connectivity-sdk.md) — the runtime `Session`, not
  the REST one.
- [00-overview.md](00-overview.md) — the planes, the terminology canon, and what
  Unpod owns versus what you own.

## Autonomous agents (flows and journeys)

Drive Unpod's autonomous agents the same way you make calls. Requests go to the
backend's `/api/v2/platform/journey/v1/…` proxy, which checks your org and space
and forwards to the autonomous-agent service.

```python
from unpod import Client

client = Client()  # UNPOD_API_KEY, or a platform token + UNPOD_ORG_HANDLE

client.journeys.ping()  # {"ok": True, "checks": [...]} — setup check
client.flows.channels("my-space")  # accounts a step can send from (account_id)
client.flows.agentic_profiles()  # values for a flow's agentic_profile
flow = client.flows.create(
    "my-space", {"name": "Support", "steps": [...]}
)  # flow_id picked for you
client.flows.activate(flow.flow_id)
client.journeys.set_approval(
    "my-space", "autonomous"
)  # let the agent send without review

[started] = client.journeys.start(
    flow.flow_id,
    participant_id="em-ankit",
    contact={"email": "ankit@example.com", "name": "Ankit"},
)
journey = client.journeys.get(started.journey_id)
for message in client.journeys.conversation(journey):
    print(message.direction, message.text)
client.journeys.cancel(journey.journey_id)
```

### Building a flow without JSON

`unpod.flows` has builder classes, and `flows.channels` finds and connects the
mailbox a flow sends from. A space can be given as its handle, its token, or a
`Space`; a flow as its id or a flow object.

```python
from unpod.flows import AgentStep, Flow, MessageStep

channels = client.flows.channels.list("my-space")  # Channel objects; .ready once usable
gmail = next(c for c in channels if c.type == "gmail" and c.ready)
# not ready yet? client.flows.channels.connect(channel) links it to the space,
# or returns a Google sign-in URL for a new mailbox (wait=True, on_sign_in_url=print waits for it)

flow = client.flows.create(
    "my-space",
    Flow(
        name="Support inbox",
        goal="Answer customer emails",  # the agent's objective
        steps=[AgentStep(channel=gmail, agent="sv:support-bot")],
        review_sensitive=True,  # hold sensitive replies for a person
        review_topics=["pricing negotiations"],  # optional, on top of the built-in list
    ),
)
client.flows.link(flow, gmail)  # agent steps send from it; new mail starts journeys
client.flows.activate(flow)
```

| Builder | What it becomes |
|---|---|
| `AgentStep(channel=, agent=None, reply_wait=None)` | an agent-driven step on that channel (`agentic.enabled`); `agent` is one of `flows.agents()` |
| `MessageStep(channel=, body=, subject=None)` | a fixed message, sent as written |
| `Flow(name=, steps=, goal=, follow_ups=True, review_sensitive=False, review_topics=None)` | the flow; agent defaults (`agentic_profile="default"`, tools = the agent steps' connectors + `human`) are filled in |

`flows.channels.list`, `channels.connect` and resolving a space token reach the
Unpod app's own routes, which take a user's platform JWT only: use
`JWTAuth(token, org_handle=...)`. With other auth they raise `ValueError`.
`flows.channels(space)` still returns the raw account list.

| Method | What it does |
|---|---|
| `flows.channels.list(space)` · `channels.connect(channel, wait=False, timeout=300, on_sign_in_url=None)` | the space's channels (`ready` when its account is connected) · link one to the space, or start a Gmail sign-in (`sign_in_url`; with `wait=True` the URL goes to `on_sign_in_url` and this waits until the mailbox is ready). Django refusals (no permission, no write access) raise `ValueError` with Django's reason |
| `flows.link(flow, channel)` | the flow's agent steps send from `channel` and its agent may use the channel's connector; for a mailbox, adds the `email` lead source (once). Checks first, writes after: a channel from another space, or a flow already on another mailbox, changes nothing |
| `flows.create(space_id, flow)` · `validate(space_id, flow)` | create a flow (leave out `flow_id` and one is picked and returned) · check it without saving |
| `flows.templates()` · `create_from_template(space_id, template_id, name=, flow_id=)` | ready-made flows · a new draft from one |
| `flows.agents()` | every agent a step can use, pilots and `client.agents` agents in one list; each `agent_id` goes straight into a step |
| `flows.channels(space_id)` · `agentic_profiles()` | the space's connected accounts (use `account_id` in a step's `connector_account_ids`) · values for `agentic_profile` |
| `flows.status(flow_id)` | `{flow_id, status, version, journeys: {status: count}}` |
| `flows.update(flow_id, flow)` · `get(flow_id, version=None)` · `list(space_id)` · `versions(flow_id)` | edit (a new version) · read |
| `flows.activate(flow_id)` · `pause(flow_id)` · `archive(flow_id)` | on · off (running journeys finish) · retire |
| `journeys.start(flow_id, participant_id, contact)` or `start(flow_id, participants=[...])` | start for one or many contacts; one result each (`started` / `invalid` / …) |
| `journeys.get(journey_id)` · `list(space_id, flow_id=, participant_id=, status=)` · `cancel(journey_id)` | read · filter · stop |
| `journeys.send_event(journey_id, type, outcome, summary, content, channel)` | signal a running journey (a reply, an approval) |
| `journeys.conversation(journey)` | the inbox thread, oldest first (`[]` before one exists) |
| `journeys.set_approval(space_id, level)` | `autonomous` · `human_review` (default) · `shadow` · `blocked`; owners/editors only |
| `journeys.ping()` | can this org reach the autonomous-agent service? |
| `flows.lead_sources(flow_id)` · `add_lead_source(flow_id, type, mode=, account_id=, label=)` | where contacts come from: `space` · `csv` · `api_push` · `email` (an `api_push` token is returned once) |
| `flows.enroll_leads(flow_id, source_id, leads)` · `fetch_leads_now(...)` · `pause_lead_source(...)` · `regenerate_lead_source_token(...)` · `delete_lead_source(...)` | start a batch (CSV rows) · read a Space source now · pause · new push token · remove |
| `flows.test_connection(space_id, account_id)` | check a connected account live; a pass also clears one marked as failing |
| `journeys.draft(journey_id)` · `approve(journey_id, approved=True, response_text=)` | the draft held for review (`human_review`) · send or reject it |
| `journeys.reply(journey_id, text, subject=, request_id=, pause_agent=True)` | reply as a person; the agent stays paused until `release` |
| `journeys.takeover(journey_id)` · `release(journey_id)` · `resume(journey_id)` | a person takes the conversation · hands it back to the agent · resume a paused journey |
| `journeys.opt_out(journey_id, channel=None)` · `reactivate(journey_id)` | the contact opted out of everything (or one channel) · start an ended journey again |
| `journeys.alerts(space_id)` · `stuck_tasks(space_id)` | possible opt-outs for a person to decide · sends that never finished (never resent automatically) |

`approve` and `reply` count as a person's send, so the service must be able to
name the user acting (platform-token mode with `UNPOD_ORG_HANDLE`); otherwise it
answers 403.

A flow the service refuses raises `FlowValidationError` (from `create`,
`validate`, `update`, `create_from_template`, `activate`, and `journeys.start`
on a flow that is off). `status_code` is 422 (the definition) or 409 (its
state), and `problems` lists one readable line per issue:

```python
from unpod import FlowValidationError

try:
    client.flows.validate("my-space", draft)
except FlowValidationError as err:
    for problem in err.problems:
        print(problem)  # step 'step_1': fixed email content needs a body; ...
```

**Which agent a step uses.** A step's `agent_id` is a pilot handle from the
Unpod app, or `sv:<agent_id>` for an agent from `client.agents.list()`, so an
agent you built with this SDK can answer a flow's messages:

```python
step = {"id": "step_1", "order": 1, "action": "email",
        "agent_id": "sv:agt_123", "agentic": {"enabled": True}, ...}
```

The agent's prompt brain becomes the turn's instructions and its `llm_model`
its model; a playbook brain keeps the flow's own profile. `sv:` agents answer
message steps only: a `call` step still needs a pilot (a 422 says so).

`participant_id` must match `^[a-z0-9_-]+$`. Models (`Flow`, `Journey`,
`JourneyStartResult`, `ConversationMessage`) keep unknown fields, so a newer
engine never breaks an older SDK.
