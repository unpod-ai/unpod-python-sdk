# Telephony — numbers, call control and call events

`client.telephony` is the part of the SDK that works with phone calls on Unpod
numbers. It does three jobs:

| Job | Where | Status |
|---|---|---|
| Attach your numbers to an AI agent (or to your own app) | `client.telephony.numbers` | Shipped |
| Control live calls yourself: dial, bridge two people, play audio, speak text, transfer, DTMF, record | `client.telephony.calls`, `client.telephony.inbound` | **Preview** |
| Receive signed call events on your webhook | `unpod.telephony.parse_call_event`, `client.telephony.webhook_secret` | **Preview** |

The full product guide, with cURL for every request, lives at
[docs.unpod.ai/telephony](https://docs.unpod.ai/telephony/introduction). This page
is the SDK view: what to install, how to configure it, and which method does what.

- [Install](#install)
- [Configure](#configure)
- [Check your setup](#check-your-setup)
- [Numbers](#numbers)
- [Call control (preview)](#call-control-preview)
- [Inbound calls (preview)](#inbound-calls-preview)
- [IVR flows (preview)](#ivr-flows-preview)
- [Call events and webhooks (preview)](#call-events-and-webhooks-preview)
- [Errors](#errors)
- [Blocking or async client](#blocking-or-async-client)
- [Trunks (beta)](#trunks-beta)
- [Troubleshooting](#troubleshooting)
- [Method reference](#method-reference)

## Install

Python 3.12 or newer.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install "unpod>=0.6.2"
```

`0.6.2` is the first release on PyPI with `client.telephony.calls`,
`client.telephony.inbound` and `parse_call_event`. Telephony needs no extras.

A few newer methods ship in **0.7.0**, which is not on PyPI yet: recording
control (`stop_recording`, `pause_recording`, `resume_recording`,
`download_recording`), `parse_digits_request`, `EventName`, and the extra
call options (`time_limit`, `sip_headers`, `fallback_url`, ...). They are
marked *0.7.0* below. Until the release, install from GitHub to use them:

```bash
pip install "unpod @ git+https://github.com/unpod-ai/unpod-python-sdk"
```
The webhook example below uses FastAPI, which is **not** an SDK dependency:

```bash
pip install fastapi uvicorn   # only for the webhook receiver
```

## Configure

You need three values. Get both credentials from the Unpod dashboard:

| Variable | Value | Where to find it |
|---|---|---|
| `UNPOD_BASE_URL` | `https://unpod.ai` | Always this host. **Set it**: without it the SDK falls back to `api.unpod.ai`, which does not resolve |
| `UNPOD_PLATFORM_TOKEN` | Your API key | [Settings → Security → API keys](https://unpod.ai/settings/security/api-keys/) → **Generate New**. It acts as you, so keep it secret |
| `UNPOD_ORG_HANDLE` | Your org handle, e.g. `acme` | [Settings → Workspace → General](https://unpod.ai/settings/workspace/general/) → the **Domain** value without the leading `@` |

Put them in a `.env` file next to your script. The SDK loads `.env` by itself
when you `import unpod`:

```bash
# .env
UNPOD_BASE_URL=https://unpod.ai
UNPOD_PLATFORM_TOKEN=<your-api-key>
UNPOD_ORG_HANDLE=<your-org-handle>
```

Then `Client()` / `AsyncClient()` with no arguments picks them up and sends
`Authorization: Token <key>` plus `Org-Handle: <handle>` on every telephony
request.

> **Use the platform token, not `UNPOD_API_KEY`.** Telephony is scoped to an
> org, so it only accepts token auth with an org handle. A Bearer
> `UNPOD_API_KEY` alone gets 401/403. When `UNPOD_PLATFORM_TOKEN` is set it
> always wins over `UNPOD_API_KEY`.

To pass credentials in code instead of the environment:

```python
from unpod import AsyncClient, TokenAuth

client = AsyncClient(
    base_url="https://unpod.ai",
    auth=TokenAuth(token="<your-api-key>", org_handle="acme"),
)
```

## Check your setup

```python
from unpod import Client

with Client() as client:
    for n in client.telephony.overview():
        print(n.number, n.connection_state, n.agent_id)
```

An empty list is fine: it means your org has no numbers attached yet. A 401
means the token is wrong; a 403 usually means the org handle is wrong or you
are not a member of that org.

## Numbers

Every method takes the phone number itself in E.164 form (`+` and country
code, e.g. `+919876543210`), never an internal id.

### List

```python
from unpod import Client

with Client() as client:
    for n in client.telephony.numbers.list():
        print(n.number, n.status)
```

`status` is one of:

| `status` | Meaning |
|---|---|
| `not_assigned` | Free in the pool. You can attach it |
| `assigned` | Already attached to your org |
| `closed` | Not attachable (for example, inactive) |

The list holds the free pool **plus** your org's own numbers. Another org's
numbers never appear.

### Attach

One method attaches every kind of number: `client.numbers.attach(numbers, type=...)`. (`client.telephony.attach` is the same method under its first name.) It needs the platform token or a JWT; a bare API key reaches only the old speech-route form.

```python
result = client.numbers.attach("+919876543210", "agent", agent_id="paradise")
for r in result.numbers:
    print(r.number, r.ok, r.kind, r.connection_state, r.error)
```

`type` says what answers the numbers:

| `type` | Calls go to | Also pass |
|---|---|---|
| `"agent"` | Your **supervoice agent** (what `client.agents` creates) | `agent_id` |
| `"pilot"` | A **dashboard (Pilot) agent** | `agent_id` |
| `"application"` | The answer and hangup URLs of an [application](#applications) | `application_id` |
| `"human_call"` | Nobody automatically: your app drives the call with [call control](#call-control-preview) and the [inbound config](#inbound-calls-preview) | nothing else |

```python
# many numbers, one target, one request
client.numbers.attach(["+919876543210", "+919876543211"], "agent", agent_id="paradise")

# a number whose calls use an application's URLs
client.numbers.attach("+919876543210", "application", application_id=app.id)

# a number your own app answers, with no AI agent
client.numbers.attach("+919876543210", "human_call")
```

- `numbers` is one E.164 number or a list. All numbers in a call get the same target; for
  different targets make one call per target.
- It is **partial-success**: check `ok` and `error` on every item of `result.numbers`, because
  one number can fail while another succeeds. Each item also carries `kind` (what the number was
  attached as) and `application_id`.
- Optional: `channels_count` (concurrent channels per number, at least 1), `product_id` (stamps
  billing and call records; leave it out for the server's default), `bridge_slug`, `region`.
- A mistake (an unknown `type`, a missing or surplus `agent_id` or `application_id`, blank
  numbers) raises `ValueError` before any request is sent. A request the server refuses raises
  `httpx.HTTPStatusError`; the reason is in `e.response.text`.
- `"pipeline"` is accepted as another name for `"agent"` (the backend's word for a supervoice agent).

**The older attach methods.** These still work, unchanged and without a warning. The common method
is the one in the right column:

| Old | New |
|---|---|
| `client.telephony.numbers.attach(n, agent_id=...)` | `client.numbers.attach(n, "pilot", agent_id=...)` (its `agent_id` was always a dashboard agent) |
| `client.telephony.numbers.attach(n, attach_type="pipeline", pipe_id=...)` | `client.numbers.attach(n, "agent", agent_id=...)` |
| `client.telephony.numbers.attach(n, attach_type="human_call")` | `client.numbers.attach(n, "human_call")` |
| `client.telephony.numbers.attach(n, application_id=...)` | `client.numbers.attach(n, "application", application_id=...)` |
| `client.numbers.attach(number_id, agent_id)` and `client.agents.numbers.attach(agent_id, number)` | `client.numbers.attach(number, "agent", agent_id=...)` |
| `client.telephony.numbers.detach`, `client.numbers.detach`, `client.agents.numbers.detach` | `client.numbers.detach(numbers)` |

### Detach

```python
result = client.numbers.detach("+919876543210")  # or a list of numbers
```

Detach works whatever the number was attached to. The number is released, not deleted, so you
can attach it again later. Also partial-success.

### Applications

An application stores an answer URL, a hangup URL and a fallback answer URL, each
with an HTTP method. Connect it to numbers and their calls use those URLs.

```python
apps = client.telephony.applications

app = apps.create(
    "Support line",
    answer_url="https://example.com/answer",
    hangup_url="https://example.com/hangup",
)  # only `name` is required

page = apps.list(search="support", page=1, page_size=10)
print(page.total, [a.name for a in page])

apps.update(app.id, hangup_url="https://example.com/bye")  # only what you name changes
res = apps.connect(app.id, ["+919876543210", "+910000000000"])
for r in res.numbers:
    print(r.number, r.ok, r.result)  # linked / queued / not_found
print(apps.numbers(app.id))  # the connected numbers
apps.disconnect(app.id, "+919876543210")
apps.delete(app.id)  # its numbers are disconnected first
```

- **Connect** is for numbers you have already attached, whatever they were
  attached to. It is partial-success: read `ok` and `result` on every item.
  `queued` means the number is connected and the update to the call platform is
  retried automatically. To attach a new number and connect it in one step, use
  `client.numbers.attach(..., "application", application_id=...)` above.
- A number belongs to one application at a time. Connecting it to another one
  moves it.
- Names are unique in your organization, ignoring case. URLs must be `http` or
  `https`; methods are `"GET"` or `"POST"` (default `"POST"`). A bad value raises
  `ValueError` before any request is sent.
- Editing an application's answer or hangup URL moves every connected number to
  the new URLs. Pass `""` for a URL to clear it.
- The fallback answer URL is stored, but the call platform does not use it yet.
- `is_default_number_app` and `is_default_endpoint_app` mark one application per
  organization. They do not connect numbers by themselves.
- A request the server refuses raises `httpx.HTTPStatusError`; a 400 lists the bad
  fields in `e.response.text`.

These routes are org-scoped like the rest of `client.telephony`: they take
`TokenAuth` (`UNPOD_PLATFORM_TOKEN` + `UNPOD_ORG_HANDLE`) or `JWTAuth`. Under the
hood they call `/api/v2/platform/telephony/applications/`.

### Overview

`client.telephony.overview()` returns one `NumberOverview` per number with
`connection_state`, `agent_id`, `termination_kind` and `in_sync` — use it to see
whether a number is ready. A number whose `connection_state` is `NOT_LINKED`
cannot place calls yet.

## Start a call

One method starts every kind of call: `client.telephony.calls.create(from_, to, type=...)`.
`type` says which kind, and which path the request takes.

| `type` | What starts | Path | Returns |
|---|---|---|---|
| `"agent"` | An **agent call**: Unpod dials `to` and your supervoice agent talks. The agent's `dispatch_mode` picks LiveKit or the SBC. Pass `agent_id` (or `pipe_id`). | The agent route (`/speech/v1/calls`) | `Call` (queued: read `status` and `call_id`) |
| `"human"` | A call **your own app controls**, with no agent: it dials `to` through the SBC call API and your app drives it with [call control](#call-control-preview). | The SBC call API (`/sbc/v1/calls`) | `TelephonyCall` (`state="initiated"`) |

```python
# An agent call. from_ is optional: Unpod picks one of your numbers.
call = client.telephony.calls.create(
    "+918069760249",
    "+918847348129",
    type="agent",
    agent_id="paradise",
    instructions="Keep it short.",
)
print(call.call_id, call.status)

# A human call: your app controls it
leg = client.telephony.calls.create(
    "+918069760249",
    "+918847348129",
    type="human",
    answer_url="https://example.com/answer",
)
```

- `to` is always required. A human call also needs `from_`, one of your org's numbers.
- Agent arguments: `agent_id`, `pipe_id`, `instructions`, `data`. They belong to `type="agent"` only.
  Every other argument (`answer_url`, `record`, `ring_timeout`, `idempotency_key`, ...) belongs to
  `type="human"` only.
- A contradiction raises `ValueError` before any request is sent: `type="agent"` with no
  `agent_id`, `type="human"` with an agent argument, an unknown `type`, or an agent call with
  human-call options. The message names what does not belong.
- Both kinds raise `TelephonyAPIError` when the server refuses; branch on its `code`.
- Only a human call takes an `idempotency_key` (see [Safe retries](#safe-retries)). An agent call
  retried after a timeout can dial twice.
- A human call needs the call API switched on for your org. An agent call does not.
- `type` is optional only so existing code keeps working: left out, an `agent_id` or `pipe_id`
  makes an agent call and anything else a human call. Pass it in new code. `"human_call"` is
  accepted as another name for `"human"`.

**Moving from the old method.** `client.calls.create(...)` still works unchanged and now warns
(`DeprecationWarning`); it will be removed in a later release. Use
`client.telephony.calls.create(from_, to, type="agent", agent_id=...)`. The numbers are named `from_`
and `to` instead of `from_number` and `to_number`, and `user_number` is gone: pass `to`.

## Call control (preview)

> **Preview, off by default.** Ask the Unpod team to switch on the call API for
> your org. Until then every call-control request fails with
> `TelephonyAPIError` status 403, code `call_api_disabled`.

`client.telephony.calls` also controls the phone calls you run yourself (`type="human"`, above).
Agent calls start with the same `create` (`type="agent"`); the controls below (`add_participant`,
`transfer`, `hold`, ...) act on a human call.

### Words used here

| Word | Meaning |
|---|---|
| Call | One conversation, identified by `call_id`. It has at most two participants |
| Leg | One participant's phone connection inside a call, identified by `leg_id` |
| `role` | A free-text label you put on a leg (`"agent"`, `"customer"`, ...). It comes back on that leg's events |
| `from_` | The caller ID. Must be one of **your org's** numbers |
| `to` | Who to dial: an E.164 number or a SIP URI |

### Dial two people and bridge them

```python
import asyncio

from unpod import AsyncClient
from unpod.telephony import TelephonyAPIError

FROM = "+919000000001"  # your Unpod number
AGENT = "+919811111111"  # first person
CUSTOMER = "+919822222222"  # second person


async def main() -> None:
    async with AsyncClient() as client:
        calls = client.telephony.calls

        # 1. Dial the first person. Returns at once with state "initiated" (or "queued", see below);
        #    progress arrives as events at status_callback_url.
        call = await calls.create(
            FROM,
            AGENT,
            role="agent",
            ring_timeout=30,
            status_callback_url="https://your-app.example.com/call-events",
            status_callback_format="json",
        )
        print("call", call.call_id, call.state)

        try:
            # 2. Dial the second person; Unpod bridges them when they answer.
            leg = await calls.add_participant(
                call.call_id, FROM, CUSTOMER, role="customer"
            )
            print("leg", leg.leg_id)

            # 3. Say something to both legs.
            await calls.speak(call.call_id, "Connecting you now.")
        except TelephonyAPIError as e:
            print("call API error:", e.status_code, e.code, e.message)
            await calls.end(call.call_id)


asyncio.run(main())
```

In a real app you add the second participant from your webhook, when the
first leg's `Answered` event arrives, instead of right after `create`.

### Connect two numbers in one call

`calls.connect` dials `from_` first; when it answers, it dials `to` (both see
`caller_id`, one of your numbers) and bridges them. One call id.

```python
call = client.telephony.calls.connect(
    "+919800000001",
    "+919800000002",
    "+918069760248",
    wait_url="real",
    to_failed_playback_url="https://example.com/sorry.wav",
    custom_field="order_42",
)
```

After the call, `client.telephony.records.get(call.call_id)` lists both legs.

### What you can do on a live call

| Do this | Method |
|---|---|
| Look at a call and its legs | `get(call_id)`; `list(status=, direction=, page=)` for active calls |
| Play an audio file | `play_audio(call_id, url="https://.../hold.mp3", leg_id=None, loop=False)` → `PlayResult.play_id` |
| Stop audio | `stop_audio(call_id, leg_id=None, play_id=None)` |
| Speak text (max 1000 chars) | `speak(call_id, text, voice=None, language=None, leg_id=None)` |
| Send keypad tones | `send_dtmf(call_id, "1234#", leg=None)` (`leg`: `"caller"` / `"callee"`) |
| Transfer | `transfer(call_id, target, type="blind")`; for `type="attended"` finish with `transfer_complete(call_id, consult_leg)` or `transfer_cancel(...)` |
| Record | `record(call_id)` to start; `get_recording(call_id)` → `Recording.url` (two-channel WAV, first leg left, second right) |
| Pause, resume or stop recording *(0.7.0)* | `pause_recording(call_id)`, `resume_recording(call_id)`, `stop_recording(call_id)` |
| Save the recording to a file *(0.7.0)* | `download_recording(call_id, "call.wav")` → `Path` |
| IVR voicemail | `get_voicemail(call_id)` → `Voicemail` (`available`, `url`, `duration_secs`; one mono WAV); `download_voicemail(call_id, "vm.wav")` → `Path`. The `VoicemailRecorded` webhook (to the number's `recording_callback_url`) carries `RecordingURL` and `RecordingDuration` |
| Drop one person | `remove_participant(call_id, leg_id)` |
| End the call | `end(call_id)` ends every leg; `hangup(call_id, reason=, code=)` adds a reason and SIP code |

Omit `leg_id` to act on every leg of the call.

Extra options on `create` and `add_participant` *(0.7.0)*: `time_limit`
(max call seconds, 1–86400), `sip_headers` (sent to the carrier as
`X-PH-<key>`), `fallback_url` / `fallback_method` (used when `answer_url`
fails), `status_callback_events` (which event groups to send),
`end_mpc_on_exit` (this person leaving ends the call). `play_audio` also takes
`loop=<n>` (play n times; `0` or `True` until stopped) and `length=<seconds>`.

### Rules the server enforces

- `from_` must be one of your org's numbers → otherwise 400 `from_not_owned`.
- Every URL you pass (`status_callback_url`, `answer_url`,
  `recording_callback_url`, `play_audio(url=)`, `dial_music`) must be a
  **public `https`** URL of at most 2048 characters → otherwise 400
  `invalid_url`. `dial_music` also accepts `"none"` (silence) or `"real"`
  (normal ringback).
- `play_audio(file=...)` is refused through the hosted API; use `url=`.
- A call holds two participants; a third `add_participant` → 409
  `participant_limit`, unless rooms are on for your org (see [Rooms](#rooms-preview)):
  then more participants are dialled and the call moves into a room once a
  second one answers. A call with a stream running keeps the 409.
- `mute(call_id, leg)` is a real mute: the leg still hears everyone, nobody
  hears it, and it keeps sending silence (no RTP gap for the far end).
- `speak` → 503 `tts_unavailable` when text-to-speech is not configured.
- `get_recording` → 409 while the recording is still being written; retry.

### Safe retries

`create` and `add_participant` dial a phone, so a blind retry could ring
someone twice. The SDK sends a fresh `Idempotency-Key` on every call. If you
retry a request yourself, pass the **same** key both times and the server
returns the first result instead of dialing again:

```python
key = "order-4711-agent-leg"
call = await calls.create(FROM, AGENT, idempotency_key=key)
```

Attach your own ids to a leg with `metadata={"order_id": "4711"}`; they come
back on that leg's events.

## Rooms (preview)

A room is a conference where phones, browsers and AI bots meet: the server
mixes the audio and everyone hears everyone but themselves. Rooms are off by
default; ask Unpod to switch them on for your org (conference: everyone talks,
up to 50; webinar: 1-2 speakers and a listen-only audience). Otherwise every
call raises `TelephonyAPIError` 403 `rooms_disabled`.

```python
rooms = client.telephony.rooms
room = await rooms.create(name="standup")
await rooms.add_phone(room.room_id, FROM, "+919811111111", member_id="alice")
await rooms.add_bot(
    room.room_id, "wss://bot.example.com/ws", member_id="notes", role="listener"
)

# A browser: mint a token server-side, hand it to the page
tok = await rooms.create_token(room.room_id, "browser-1")
# page: joinRoom({ joinUrl: tok.join_url, token: tok.token, iceServers: tok.ice_servers })

await rooms.mute(room.room_id, "alice")  # still hears, not heard
await rooms.hold(room.room_id, "alice")  # neither hears nor is heard
await rooms.set_role(room.room_id, "notes", "speaker")
rec = await rooms.start_recording(room.room_id, per_participant=True)
await rooms.end(room.room_id)  # hangs up phones, drops browsers and bots
```

- A phone member dials from one of your numbers (same rules, limits and call
  record as `calls.create`); it joins when answered.
- A bot member is a public `wss://`/`ws://` URL speaking the `<Stream>`
  protocol; a `listener` bot only hears the room. The connection is signed
  with your webhook secret (`X-Unpod-Signature`).
- Browsers join with SuperSBC's browser SDK (`supersbc-room.js`); the token's
  `join_url` goes through Unpod, and audio flows straight to the call server.
- An answer URL can put an inbound or outbound call into a room by name:
  `Response().multi_party_call("standup")` (`role="Listener"` for listen-only).
  The room is created on the first join.
- Another org's room id answers 404.

## Inbound calls (preview)

For a number attached with `attach_type="human_call"`, the inbound config says
what happens when someone calls it. You can set it for a whole trunk, and
override it per number; the number override wins field by field.

```python
from unpod.telephony import InboundConfig

cfg = InboundConfig(
    answer_url="https://your-app.example.com/answer",  # your app decides what to do
    answer_fallback="static_routing",  # if your answer URL fails
    status_callback_url="https://your-app.example.com/call-events",
    status_callback_format="json",
)
client.telephony.inbound.set_did("+919000000001", cfg)  # one number
print(client.telephony.inbound.get_did("+919000000001"))  # effective config
```

`set_did` / `get_did` work on one number; `set_trunk` / `get_trunk` on a trunk
by name. A plain `dict` works in place of `InboundConfig`.

When a call arrives, Unpod POSTs to your `answer_url` and your app answers with
instructions (play, speak, dial, ...). The answer format is described in
[Answer URL & XML](https://docs.unpod.ai/telephony/apis/answer-url).

Instead of an answer URL, a number or trunk can run one of your
[IVR flows](#ivr-flows-preview). For a number, use `ivr_flows.attach(number, flow_id)`.
`ivr_flow` in the inbound config also works, but `answer_url` and `ivr_flow` are
exclusive (passing both raises `ValueError` before any request).

> **Warning:** `inbound.set_did(number, {"ivr_flow": ...})` replaces the number's
> whole inbound config, including the status callback Unpod uses for call logs and
> an application's hangup URL. Use `ivr_flows.attach` / `detach`, which change only
> the flow.

## IVR flows (preview)

An IVR flow is a call menu the call server runs for you: greet the caller,
take a key press, check opening hours, collect digits, call your API,
transfer, hang up. No answer URL of yours is involved.

A flow is `{"nodes": [...]}`. Each node has an `id`, a `type` and `to`, which
maps each of its outputs to the next node's id; an output left unconnected
ends the call.

| Type | Fields | Outputs |
|---|---|---|
| `start` | | `next` |
| `play` | `prompt` (text, or an http(s) URL to play) | `next` |
| `menu` | `prompt`, `opts`, `retries`, `timeout`; a key pressed during the prompt (or a `play` just before) is taken at once | each key, `invalid`, `timeout` |
| `hours` | `open`, `close` (`"HH:MM"`), `days` (0=Sun..6=Sat), in the flow's `timezone` | `open`, `closed` |
| `input` | `prompt`, `digits` (up to this many, 0-9 only; `#` ends), `var` | `valid`, `invalid` |
| `api` | `endpoint` | `success`, `failure` |
| `transfer` | `number`, `hold` (music while ringing) | `no answer` |
| `forward` | `number` | |
| `voicemail` | `prompt`, `timeout` (longest message, 1-300 s, default 120). The caller ends the message with `#`, by waiting out the length, or by hanging up; get it with `calls.get_voicemail` / `download_voicemail`, or the `VoicemailRecorded` webhook | `next` |
| `hangup` | `prompt` | |

Prompts fill `{var}` from collected variables.

```python
flows = client.telephony.ivr_flows
flow = await flows.create(
    "Support line",
    {
        "nodes": [
            {"id": "s", "type": "start", "to": {"next": "m"}},
            {
                "id": "m",
                "type": "menu",
                "prompt": "Press 1 for sales.",
                "opts": [{"key": "1", "label": "Sales"}],
                "retries": 2,
                "timeout": 5,
                "to": {"1": "t", "timeout": "h"},
            },
            {"id": "t", "type": "transfer", "number": "+919811111111", "to": {}},
            {"id": "h", "type": "hangup", "prompt": "Goodbye.", "to": {}},
        ]
    },
    timezone="Asia/Kolkata",  # the default; used by hours nodes
)
await flows.attach("+919000000001", flow.id)  # the flow answers; callbacks stay

await flows.update(flow.id, name="Sales line")  # only the fields you pass
print([n.type for n in (await flows.get(flow.id)).nodes])
```

- Put a flow on a number with `attach(number, flow_id)` and take it off with
  `detach(number)`. Attach: the flow answers the number in place of its answer
  URL and the number's callbacks stay; a number linked to a telephony
  application answers 409 (unlink it first). Detach: the flow comes off and the
  number's other settings stay; with no answer URL left, a dev/unpod pilot's
  number gets the common agent answer URL again.
  They return `IvrFlowAttachment` (`number`, `ivr_flow`,
  `sync_state`: `"synced"`, or `"pending"` until the call server has it).
- Don't attach a flow with `inbound.set_did(number, {"ivr_flow": ...})`: it
  replaces the number's whole inbound config and drops its callbacks. A trunk
  takes `ivr_flow` through `inbound.set_trunk`.
- Nodes can be dicts or `IvrFlowNode`; `flow` can also be the bare node list.
- `IvrFlow.sync_state` is `"synced"` once the call server has the latest save,
  `"pending"` while it is retried. `list()` items carry no nodes (`flow` is
  empty); `node_count` says how many there are. Use `get(flow_id)` for the nodes.
- `attach` with an unknown flow, or another org's, answers 400 `bad_request`;
  404 means the number is not one of your org's.
- The server checks a flow when you save it: a bad flow answers 400 naming the node.
- A flow still used by a number or trunk cannot be deleted (409 `TelephonyAPIError`).
- Calls in progress take an edited flow at their next step.

## Records of finished calls

`client.telephony.records` returns a call after it ends, with every leg (party) and
how it is linked to another call. Records arrive within about 5 minutes.

```python
rec = client.telephony.records.get(call_id)
print(rec.call_status, rec.conversation_duration_secs)
for leg in rec.legs:
    print(leg.leg_id, leg.status, leg.on_call_duration_secs)

page = client.telephony.records.list(start_time=datetime(2026, 12, 9), page_size=50)
```

| Field | Meaning (Exotel name) |
|---|---|
| `legs[].leg_id` | the leg's id: `<call_id>-callee`, or a participant's own call id |
| `legs[].status` | `completed`, `busy`, `no-answer`, `canceled` or `failed` (leg `Status`) |
| `legs[].on_call_duration_secs` | seconds the leg was answered (`OnCallDuration`) |
| `legs[].answered_by` | `null` for now (`AnsweredBy`) |
| `conversation_duration_secs` | seconds the parties were connected (`ConversationDuration`) |
| `parent_call_id` | on a participant, the call it was added to (`ParentCallSid`) |
| `bridged_with` | the other call of a bridge |

## Call events and webhooks (preview)

Unpod POSTs call events to the `status_callback_url` you set on a call or in
the inbound config: `Initiated`, `Ringing`, `Answered`, `Hangup`, `DTMF`,
`PlayStarted`, ... Each request is signed with your org's **webhook secret**.

### 1. Create the secret once

```python
from unpod import Client

with Client() as client:
    s = client.telephony.webhook_secret.rotate()  # org admin only
    print(s.secret)  # shown in full ONLY here — store it as UNPOD_WEBHOOK_SECRET
```

Each `rotate()` invalidates the previous secret. `webhook_secret.get()` shows
it masked. Until your org has a secret, events go out unsigned.
`webhook_secret.reveal()` *(0.7.0)* is meant to return the current secret
without rotating, but the server does not serve it yet (404).

### 2. Verify and parse each event

```python
import os

from fastapi import FastAPI, HTTPException, Request
from unpod.telephony import WebhookSignatureError, parse_call_event

SECRET = os.environ["UNPOD_WEBHOOK_SECRET"]
app = FastAPI()


@app.post("/call-events")
async def call_events(request: Request):
    body = await request.body()  # the RAW body: do not parse it first
    try:
        ev = parse_call_event(body, request.headers, secret=SECRET)
    except WebhookSignatureError:
        raise HTTPException(401)

    if ev.event == "Answered":
        print(ev.call_id, ev.leg_id, ev.role, "answered")
    elif ev.event == "Hangup":
        print(ev.call_id, ev.hangup_cause, ev.sip_code, ev.duration)
    return {"ok": True}  # any 2xx acknowledges the event
```

Run it with `uvicorn app:app --port 8000` behind a public https URL.

- Pass the raw body and the headers. Re-encoding the body breaks the signature.
- Form-encoded and JSON events both work; `Content-Type` decides.
- `parse_call_event` rejects signatures older than 300 s (`tolerance=`).
- The same event can arrive twice: de-duplicate on `ev.event_id`.
- Reply 2xx within 10 s, or Unpod retries the event.
- `ev.call_id` is the same on every event of a call; `ev.leg_id` differs per
  leg. `ev.raw` keeps every field exactly as received.
- Some requests are not signed yet: recording events and outbound answer-URL
  requests. Parse those with `verify=False` and confirm anything important
  with the API (for example `get_recording(ev.call_id)`).

Event names are also available as constants on `unpod.telephony.EventName`
*(0.7.0)*, e.g. `EventName.MPC_END`; `ev.event` stays a plain string. When your
answer-URL app collects keypad input (`<GetDigits>` / `<GetInput>`), parse the
action request with `parse_digits_request(body, headers, secret)` *(0.7.0)*:
it verifies the same signature and returns `DigitsRequest.digits`.

Every event name and field, with hangup causes, is listed in
[Webhooks](https://docs.unpod.ai/telephony/apis/webhooks).

## Errors

The telephony methods raise two kinds of exceptions:

| Methods | Exception | Read |
|---|---|---|
| `calls.*`, `inbound.*`, `webhook_secret.*` | `unpod.telephony.TelephonyAPIError` | `.status_code`, `.code` (machine code — branch on this), `.message`, `.body` |
| `numbers.*`, `trunks.*`, `overview()` | `httpx.HTTPStatusError` | `e.response.status_code`, `e.response.text` (the reason is in the body) |
| `parse_call_event` | `unpod.telephony.WebhookSignatureError` | signature missing, wrong or too old |

Common `TelephonyAPIError.code` values:

| `code` | Status | Fix |
|---|---|---|
| `call_api_disabled` | 403 | Ask Unpod to switch on the call API for your org |
| `organization_required` | 400 | Set `UNPOD_ORG_HANDLE` |
| `from_not_owned` | 400 | Use one of your org's numbers as `from_` |
| `invalid_url` | 400 | Use a public `https` URL (≤ 2048 chars) |
| `not_found` | 404 | Wrong `call_id`, or the call belongs to another org |
| `participant_limit` / `conflict` | 409 | A call holds two participants; or the recording is not ready yet |
| `tts_unavailable` | 503 | Text-to-speech is not configured; use `play_audio` |
| `too_many_requests` | 429 | Call window full (`e.limit == "calls_per_window"`, see `limit_value`, `window_secs`) or the org's CPS limit; wait `e.retry_after` seconds and retry |
| `forbidden` ("channel limit reached") | 403 | Org channels full (`e.channels_total`, `e.channels_live`, `e.queued`); no `Retry-After`, retry when a call ends |
| `node_capacity` | 503 | Node at capacity or stopping; retry after `e.retry_after` |

Rate-limit headers surface as `e.rate_limit`, `e.rate_limit_remaining` and
`e.channels_free` (`None` when absent). When the org's call window is full but
there is room to wait, `calls.create` succeeds with `call.state == "queued"` and
`call.queue_position`; the call dials when its turn comes.

```python
import httpx

from unpod.telephony import TelephonyAPIError

try:
    await client.telephony.calls.create(FROM, AGENT)
except TelephonyAPIError as e:
    if e.code == "call_api_disabled":
        ...

try:
    await client.numbers.attach("+919876543210", "agent", agent_id="paradise")
except httpx.HTTPStatusError as e:
    print(e.response.status_code, e.response.text)
```

## Blocking or async client

Every method exists on both clients with the same name and arguments:

```python
# Blocking: scripts, Django views, CLIs
from unpod import Client

with Client() as client:
    print(client.telephony.numbers.list())
```

```python
# Async: FastAPI, asyncio apps
import asyncio

from unpod import AsyncClient


async def main() -> None:
    async with AsyncClient() as client:
        print(await client.telephony.numbers.list())


asyncio.run(main())
```

`Client` cannot run inside an event loop that is already running (Jupyter,
FastAPI handlers): it raises `RuntimeError`. Use `AsyncClient` there.

## Trunks (beta)

`client.telephony.trunks` (`list`, `create`, `get`, `delete`,
`attach_numbers`, `detach_numbers`) is for bringing **your own SIP carrier**.
It is beta and not needed for Unpod numbers: to wire a number to an agent use
`client.numbers.attach`. Trunk methods take numeric `number_ids`, not E.164 numbers.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `httpx.ConnectError` / name resolution failure for `api.unpod.ai` | `UNPOD_BASE_URL` not set | Set `UNPOD_BASE_URL=https://unpod.ai` |
| 401 on every request | Wrong token, or only `UNPOD_API_KEY` set | Set `UNPOD_PLATFORM_TOKEN` |
| 403 on `numbers.*` / `overview()` | Wrong org handle, or not a member | Check `UNPOD_ORG_HANDLE` (no `@`) |
| `TelephonyAPIError 403 call_api_disabled` | Call API off for your org | Ask the Unpod team |
| `TelephonyAPIError 400 from_not_owned` | `from_` is not your number | Use a number from `numbers.list()` with `status="assigned"` |
| `TelephonyAPIError 403` "from is not a number available to this organization" | `from_` number not ready yet | Check `overview()`: `connection_state` must not be `NOT_LINKED` |
| `WebhookSignatureError` on every event | Body was parsed before verifying, or old secret after `rotate()` | Pass `await request.body()`; update `UNPOD_WEBHOOK_SECRET` |
| `RuntimeError: Client cannot be used from a running event loop` | Blocking `Client` inside async code | Use `AsyncClient` |
| Values from `.env` ignored | `.env` is not in the working directory | Run from the folder that holds `.env`, or `export` the variables |

Turn on request logging to see every URL, status and error body:

```python
import unpod

unpod.enable_logging("DEBUG")  # prints to stderr; error bodies are logged at WARNING
```

## Method reference

All under `client.telephony`. Source: `src/unpod/telephony/`.

| Method | Returns |
|---|---|
| `overview()` | `list[NumberOverview]` |
| `numbers.list()` | `list[Number]` |
| `attach(numbers, type, *, agent_id=, application_id=, channels_count=, product_id=, bridge_slug=, region=)` | `AgentAttachResult` |
| `detach(numbers)` | `AgentDetachResult` |
| `telephony.numbers.attach(...)` / `detach(...)` (older form) | `AgentAttachResult` / `AgentDetachResult` |
| `applications.create(name, *, answer_url=, answer_method=, hangup_url=, hangup_method=, fallback_answer_url=, fallback_method=, is_default_number_app=, is_default_endpoint_app=, is_public_uri=, subaccount=)` | `Application` |
| `applications.list(*, search=, page=, page_size=)` | `ApplicationList` |
| `applications.get(application_id)` | `Application` |
| `applications.update(application_id, *, name=, answer_url=, ...same options as create)` | `Application` |
| `applications.delete(application_id)` | `None` |
| `applications.connect(application_id, numbers)` / `applications.disconnect(application_id, numbers)` | `ApplicationNumbersResult` |
| `applications.numbers(application_id)` | `list[str]` |
| `calls.create(from_, to, *, type="agent", agent_id=, pipe_id=, instructions=, data=)` | `Call` |
| `calls.create(from_, to, *, type="human", role=, caller_name=, ring_timeout=, dial_music=, status_callback_url=, status_callback_format=, recording_callback_url=, record=, answer_url=, metadata=, idempotency_key=, ...)` | `TelephonyCall` |
| `calls.list(*, page=, page_size=, status=, direction=, caller=, callee=, number=, since=)` | `CallList` |
| `calls.get(call_id)` | `TelephonyCall` |
| `calls.add_participant(call_id, from_, to, *, ...same options as create)` | `Leg` |
| `calls.remove_participant(call_id, leg_id)` | `None` |
| `calls.play_audio(call_id, *, url=, leg_id=, loop=, length=, interrupt_on_dtmf=)` | `PlayResult` |
| `calls.stop_audio(call_id, *, leg_id=, play_id=)` | `None` |
| `calls.speak(call_id, text, *, voice=, language=, leg_id=, loop=)` | `PlayResult` |
| `calls.send_dtmf(call_id, digits, *, leg=)` | `None` |
| `calls.transfer(call_id, target, *, type="blind", leg=)` | `None` |
| `calls.transfer_complete(call_id, consult_leg)` / `calls.transfer_cancel(call_id, consult_leg)` | `None` |
| `calls.record(call_id, *, transcribe=)` | `None` |
| `calls.pause_recording(call_id)` / `resume_recording` / `stop_recording` *(0.7.0)* | `None` |
| `calls.download_recording(call_id, path)` *(0.7.0)* | `pathlib.Path` |
| `calls.get_recording(call_id)` | `Recording` |
| `calls.end(call_id)` / `calls.hangup(call_id, *, reason=, code=)` | `None` |
| `rooms.create(*, name=, max_members=, webinar_speakers=, empty_timeout_secs=, mode=)` | `Room` |
| `rooms.list(*, name=)` / `rooms.get(room_id)` | `list[Room]` / `Room` |
| `rooms.add_phone(room_id, from_, to, *, member_id=, role=, ring_timeout=, status_callback_url=, metadata=, idempotency_key=)` | `RoomMemberAdded` |
| `rooms.add_bot(room_id, url, *, member_id=, role=, content_type=, extra_headers=)` | `RoomMemberAdded` |
| `rooms.remove_member(room_id, member_id)` | `None` |
| `rooms.mute` / `unmute` / `hold` / `unhold(room_id, member_id)` | `None` |
| `rooms.set_role(room_id, member_id, role)` | `None` |
| `rooms.create_token(room_id, member_id, *, role=, ttl_secs=)` | `RoomToken` |
| `rooms.start_recording(room_id, *, per_participant=)` / `rooms.stop_recording(room_id)` | `RoomRecording` / `None` |
| `rooms.end(room_id)` | `None` |
| `inbound.set_did(number, config)` / `inbound.get_did(number)` | `InboundConfig` |
| `inbound.set_trunk(name, config)` / `inbound.get_trunk(name)` | `InboundConfig` |
| `ivr_flows.create(name, flow, timezone="Asia/Kolkata")` | `IvrFlow` |
| `ivr_flows.list()` / `ivr_flows.get(flow_id)` | `list[IvrFlow]` / `IvrFlow` |
| `ivr_flows.update(flow_id, *, name=, flow=, timezone=)` | `IvrFlow` |
| `ivr_flows.delete(flow_id)` | `None` |
| `ivr_flows.attach(number, flow_id)` / `ivr_flows.detach(number)` | `IvrFlowAttachment` |
| `webhook_secret.get()` / `webhook_secret.rotate()` | `WebhookSecret` |
| `webhook_secret.reveal()` *(0.7.0, server route not live yet)* | `WebhookSecret` |
| `unpod.telephony.parse_call_event(body, headers, secret, *, tolerance=300, verify=True)` | `CallEvent` |
| `unpod.telephony.verify_signature(body, signature, secret, *, tolerance=300)` | `bool` |
| `unpod.telephony.parse_digits_request(body, headers, secret, *, tolerance=300, verify=True)` *(0.7.0)* | `DigitsRequest` |

Every model accepts fields it does not know yet, so a newer server never
breaks an older SDK.

A runnable script: [`examples/sbc_call_control.py`](../examples/sbc_call_control.py).
