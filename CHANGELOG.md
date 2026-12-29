# Changelog

All notable changes to the `unpod` Python SDK are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
While the SDK is pre-1.0, breaking changes ship in a **minor** bump.

## [Unreleased]

## [0.8.0] - 2026-12-27

Runner and bridge protocol additions for sandboxed brains. Nothing existing changes on the wire: every new field is optional, and old peers still parse.

### Added
- `AgentRunner(service_key=...)`: log in with a service key, sent as `Authorization: Bearer <key>` with no `Org-Handle`. It is the alternative to `platform_token` + `org_handle`; when it is given, `UNPOD_PLATFORM_TOKEN` and `UNPOD_ORG_HANDLE` are ignored. Passing both `service_key` and `platform_token` raises `ValueError`.
- `AgentRunner(on_assign=...)`: an async function called with each accepted `JobAssign`, after `job.ack` is sent and before the bridge is dialed. Its return value reaches the entrypoint as the new `CallContext.assign_state` (default `None`), never in `CallContext.data`. If it raises, the job fails: the runner sends `job.completed` with `final_state="failed"` and does not dial. It runs in the job's task, so `job.cancel` cancels it. `dial_bridge(..., assign_state=)` and `handle_bridge_connection(..., assign_state=)` carry it.
- `HelloEvent.capabilities: list[str]` (default empty), set with `AgentRunner(hello_capabilities=[...])` (or `dial_bridge` / `handle_bridge_connection(..., capabilities=)`), so a brain can announce optional features such as `guard_recovery` and `take_back`.
- Per-job hello capabilities: if the `on_assign` result carries `capabilities` (a dict key `"capabilities"`, or else a `capabilities` attribute) that is a list of strings, that job's hello announces that list instead of `hello_capabilities`. An empty list announces none. A missing or invalid value falls back to `hello_capabilities`. This lets one pool serve brains with different features.
- New bridge messages: `take_back` (worker to brain, `TakeBackEvent` with `spoken`, `note`, `turn_id`), surfaced as the session hook `take_back`; `tool_log` (brain to worker, `ToolLogVerb`), sent with `session.send_tool_log(entries)` once after the hello; `job.result` (brain to a job bridge, `JobResultVerb`), sent with `session.send_job_result(payload)`. The hello advertises them in `supported_events` / `supported_verbs`.
- `guard.blocked` (worker to brain, `GuardBlockedEvent` with `turn_id`, `spoken`, `claims`, `mismatch`, `answered`, `recover`), sent to a brain that announces `guard_recovery`. The session fires the `guard_blocked` hook with the event, where the entrypoint repairs its history (for example `correct_last_reply(event.spoken, note)`). When `recover` is true, the session runs one extra round through the dialog adapter's optional `recover()` (an async iterator of text, like `stream`) and sends its reply as `agent.text.delta` / `agent.text.end` with that `turn_id`. An adapter without `recover()` gets `skip_recovery()` called if it has one, and the round ends with `agent.text.end` so the worker releases its turn gate.
- `AgentTextDeltaEvent` / `AgentTextEndEvent` gain `turn_id: int = 0` (0 means the worker's current turn, as before).

### Changed
- The missing-credential errors and the log line for a refused credential (close 4001 / 1008) now name both login forms.

### Fixed
- `UnpodFrameSerializer` follows Pipecat 1.19's serializer contract: on Pipecat 1.19+ `serialize()` / `deserialize()` return a list (empty when there is nothing), so Pipecat no longer warns that single values are deprecated (they go away in 2.0). On older Pipecat 1.x they still return one value or `None`, which is what those transports expect.

## [0.7.3.post1] - 2026-12-10

Docs only, no code change: the README's What's New (the PyPI project page) now covers 0.7.3 instead of 0.7.0, and the 0.7.3 changelog groups the rooms scenarios in one place.

## [0.7.3] - 2026-12-10

Telephony: one typed attach / detach / `calls.create`, `calls.connect`, call records, call-window errors and queued calls, and multi-party rooms (preview). Some calls that used to reach the server now raise `ValueError` first (see Changed).

### Deprecated
- `client.calls.create` now emits a `DeprecationWarning` naming `client.telephony.calls.create(from_, to, agent_id=...)`. It keeps working with unchanged behavior and will be removed in a later release.

### Added
- One way to start a call: `client.telephony.calls.create(from_, to, *, type=, agent_id=, pipe_id=, instructions=, data=, ...)`. `type="agent"` starts an **agent call** through the agent route (`/speech/v1/calls`, returns a `Call`); `type="human"` starts a call your own app controls through the SBC call API (`/sbc/v1/calls`, returns a `TelephonyCall`) exactly as before. `"human_call"` is accepted as another name for `"human"`. `type` is optional so existing callers keep working: left out, an `agent_id` or `pipe_id` means an agent call and anything else a human call. `from_` is optional for an agent call. A contradiction (`type="agent"` with no agent id, `type="human"` with `agent_id` / `pipe_id` / `instructions` / `data`, an unknown `type`, or an agent call with human-call options such as `answer_url`, `record` or `idempotency_key`) raises `ValueError` before any request and names what does not belong. Both kinds raise `TelephonyAPIError` for a refused request. A blank `agent_id` counts as none. The agent call sends the route's `to_number` / `from_number`; no backend change.
- One attach and one detach for every kind of number: `client.numbers.attach(numbers, type, *, agent_id=, application_id=, channels_count=, product_id=, bridge_slug=, region=)` and `client.numbers.detach(numbers)`. `type` is `"agent"` (a supervoice agent, sent to the backend as `pipeline`), `"pilot"` (a dashboard agent), `"application"` or `"human_call"`; `"pipeline"` is accepted as another name for `"agent"`. It names the two kinds of agent separately, where the old `agent_id` meant a dashboard agent in one method and a supervoice agent in another. Many numbers go in one request with one target; the result is partial-success and each item carries `kind` and `application_id`. A mistake (unknown `type`, missing or surplus `agent_id` / `application_id`, blank numbers, `channels_count` below 1) raises `ValueError` before any request. `ATTACH_TYPES` lists the accepted types. `client.telephony.attach` / `detach` are the same methods under their first name. No attach or detach method is deprecated or warns: `client.telephony.numbers.attach` / `detach`, `client.agents.numbers.attach` / `detach` and the old form `client.numbers.attach(number_id, agent_id)` / `client.numbers.detach(number_id)` keep working unchanged. The old form is used when `type` is not one of the four types or `number=` is given, and `detach` treats a plain id (not starting with `+`) as the old form. The typed form needs the platform token or a JWT, not a bare API key. The blocking client has both methods. The request is the backend's existing `POST /telephony/numbers/attach/` and `/detach/`; no backend change.
- `client.telephony.calls.connect(from_, to, caller_id, ...)`: connect two numbers in one call (like Exotel `Calls/connect`): dials `from_`, then `to` once it answers, and bridges them. Options: `ring_timeout`, `to_ring_timeout`, `time_limit`, `wait_url`, `record`, `recording_callback_url`, `stream_url` + `stream_begin`, `start_playback_to` + `start_playback_url`, `to_failed_playback_url`, status callbacks, `metadata`, `custom_field`, `caller_name`, `friendly_name`, `idempotency_key`. Needs an Unpod backend with the connect route.
- `client.telephony.records`: finished calls with every leg (`list` with day / status / number filters and paging, `get(call_id)`). Models `CallRecord`, `RecordLeg`, `CallRecordPage`. Field names follow Exotel's call details: per-leg `leg_id`, `status` (`completed`, `busy`, `no-answer`, `canceled`, `failed`), `on_call_duration_secs`, `answered_by`; per call `conversation_duration_secs`, `parent_call_id` (on a participant) and `bridged_with`. Needs an Unpod backend that returns them (records reach Unpod within about 5 minutes of the call's end).
- `TelephonyCall.bridged_with` and `TelephonyCall.parent_call_id` on a live call.
- The blocking `Client` now has `client.telephony.rooms` (it was only on the async client) and `client.telephony.records`.
- Preview: multi-party rooms, `client.telephony.rooms`: a conference where phones, browsers and AI bots meet and everyone hears everyone but themselves. Needs rooms switched on for the org (off by default; otherwise every call raises `TelephonyAPIError` 403 `rooms_disabled`) and an Unpod backend with the rooms routes. Two modes, set per org: conference (everyone talks, up to 50) and webinar (1-2 speakers and a listen-only audience). Models `Room`, `RoomMember`, `RoomMemberAdded`, `RoomToken`, `RoomRecording`. Scenarios:
  - **Build a room yourself:** `create`, `list`, `get`, `end` (hangs up phones, drops browsers and bots). Add members with `add_phone` (dial out a number) and `add_bot` (a WebSocket bot, e.g. a note-taker as `role="listener"`), and remove them with `remove_member`.
  - **Browsers join:** `create_token(room_id, member_id)` mints a `RoomToken` server-side with `join_url` and TURN `ice_servers` for the page.
  - **Moderate:** `mute` / `unmute` (still hears, not heard), `hold` / `unhold` (neither hears nor is heard), `set_role` (e.g. promote a listener to speaker).
  - **Record:** `start_recording(room_id, per_participant=)` / `stop_recording`.
  - **Send an inbound call into a room:** `AnswerResponse.multi_party_call(name, *, role=)` from an answer URL puts the caller into the org's room `name` (`<MultiPartyCall>`, JSON type `multi_party_call`).
  - **A call grows into a room:** with rooms on, `calls.add_participant` dials a third participant or more (up to the room size); once a second one answers, the call and its participants move into a room. Before, a third participant was always 409. A refused extra participant raises `TelephonyAPIError` with the reason in `code`: 403 `rooms_disabled`, 409 `stream_active` (stop the call's stream first) or 409 `participant_limit` (the room is full).
- `TelephonyAPIError.retry_after`: the response's `Retry-After` in seconds (else `None`). A `429` from `calls.create` / `calls.add_participant` (the org's call window, `limit="calls_per_window"`, or for an org without a window its calls-per-second limit, message "CPS limit reached") and a `503` `node_capacity` carry it; wait that long before retrying. A `403` "channel limit reached" (channels full) carries no `Retry-After`. Needs an Unpod backend that passes the header through.
- Call window: `calls.create()` can return `state="queued"` with `TelephonyCall.queue_position` when the org's call window is full. `TelephonyAPIError` gains `rate_limit`, `rate_limit_remaining`, `channels_free` (from the `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-Channels-Free` headers) and `limit`, `limit_value`, `window_secs`, `channels_total`, `channels_live`, `queued` (from the body), all `None` when absent. A 429 `limit="calls_per_window"` is the window; a 403 "channel limit reached" is channels full; branch on `code` / `limit`.

### Changed
- Docs: `calls.mute` is described as the real mute it now is (the leg still hears, nobody hears it).
- Checks before any request (found testing 0.7.2.dev1): `client.numbers.attach(numbers, "foo")` with an unknown `type` and an E.164 number or list now raises `ValueError` instead of attaching to an agent named `foo` (pass `agent_id=` by keyword for the old form with an E.164 number). `client.telephony.numbers.attach` raises `ValueError` for an unknown `attach_type`, for `attach_type="pipeline"` without `pipe_id`, and for `attach_type="human_call"` with an agent. Every `client.telephony.applications` call raises `ValueError` when `application_id` is not a whole number (`applications.get("abc")` used to reach the server and return an HTML 404).

### Requires
- No backend change for typed attach / detach and typed `calls.create` (they use the existing routes).
- An Unpod backend with the connect route (`calls.connect`), the `/cdr/` records (`telephony.records`), the call-window fields and headers (queued calls, `rate_limit`, `channels_free`, ...) and `Retry-After` passed through.
- Rooms: the rooms routes on the backend and rooms switched on for the org.

### Known issues
- Rooms are a preview: the rooms backend runs on QA only and is not deployed on prod yet. Phone-to-browser audio inside a room is unresolved (QA report).

## [0.7.2] - 2026-12-03

### Added
- Telephony applications: `client.telephony.applications` with `create`, `list`, `get`, `update` (a PATCH of only the fields you name), `delete`, `connect`, `disconnect` and `numbers`. An application holds an answer URL, a hangup URL and a fallback answer URL, each with an HTTP method; connected numbers use those URLs. Models `Application`, `ApplicationList`, `ApplicationNumbersResult`, `ApplicationNumberResult`. Inputs are checked client-side (`http`/`https` URLs, `GET`/`POST` methods, names up to 255 characters). The routes are the backend's `/api/v2/platform/telephony/applications/`; like the rest of `client.telephony` they take `TokenAuth` or `JWTAuth`. Needs a backend that serves them.
- `client.telephony.numbers.attach(..., application_id=...)` (`client.numbers.attach(numbers, "application", application_id=...)` is the common method): attach numbers as type `application` (naming `application_id` alone is enough; `attach_type="application"` also works). `ValueError` before any request for `application_id` with another `attach_type`, with `agent_id` or `pipe_id`, or `attach_type="application"` with no `application_id`. Each attach result item now carries `kind` and `application_id`. Needs a backend with the application routes.
- Thinking sound: a short clip played while the agent works out its reply, stopping as soon as it speaks. `ThinkingSound` enum (`keyboard_typing`, `realistic_office`, `busy_call_center`, `none`) and `thinking_sound` / `thinking_sound_volume` (a 0.0-1.0 gain, checked client-side by `unpod.agents.check_thinking_volume`) on `client.agents.voice.create`, `client.agents.update`, `client.agent.voice.create` and `client.pipes.create`; readable back on `Agent`, `AgentVoice` and `Pipe`. Off unless named. Needs supervoice with the thinking-sound fields.

## [0.7.0] - 2026-11-19

### Added
- `calls.create()` / `calls.add_participant()`: `time_limit`, `sip_headers` (dict or `"k=v,k=v"`), `fallback_url`, `fallback_method`, `status_callback_events`, `end_mpc_on_exit`. Each is sent only when set and validated client-side. Docs for the new `record` and `dial_music` values.
- Recording control: `calls.stop_recording()`, `pause_recording()`, `resume_recording()` (409 raises `TelephonyAPIError`), and `calls.download_recording(call_id, path)` which streams the WAV with the SDK's auth.
- `calls.play_audio()`: `loop` as `bool | int`, `length`, `mix`.
- `CallEvent`: `request_uuid`, `bill_duration`, `call_mode`, `participant_call_uuid`, `participant_role`, `mpc_end_reason`; `EventName` constants for the MPC and participant events.
- `parse_digits_request()` / `DigitsRequest` for `<GetDigits>` / `<GetInput>` action requests.
- `client.telephony.webhook_secret.reveal()`: the current full secret (org admin only). `get()` still returns it masked. Needs the backend `GET /sbc/webhook-secret/reveal` route.
- Preview: Pipecat bots on Unpod calls via audio streaming (needs an SBC with the `stream` answer action, and audio streaming switched on for the org). `unpod.pipecat.UnpodFrameSerializer` (built with `from_start()`, takes `InputParams`, G.711 coding in `unpod.pipecat.g711`; reads the stream's audio format, hangs up through the Unpod call API), `parse_unpod_websocket()`, `verify_stream_request()`; install with `unpod[pipecat]`. See `docs/09-pipecat-streaming.md` and `examples/pipecat_streaming/`.
- `unpod.telephony.answer.Response` (also `unpod.telephony.AnswerResponse`): build `answer_url` replies (`stream`, `speak`, `play`, `wait`, `dial`, `hangup`) as SBC JSON or XML.
- `unpod.telephony.stream`: the stream wire protocol without a Pipecat dependency (`MediaFormat`, `StreamStart`, `parse_start`, `decode_message`, `play_audio_message`, `clear_audio_message`).
- `CallEvent.stream_id` / `.stream_reason` and `STREAM_STARTED` / `STREAM_STOPPED` / `STREAM_FAILED` (and the `STREAM_EVENTS` set) for stream lifecycle callbacks.
- `answer.Response.stream(keep_call_alive=True, audio_track="inbound")`: emit the `keepCallAlive` and `audioTrack` attributes on `<Stream>`. With `keep_call_alive=False` the SBC runs the stream in the background and moves on to the next action (with none left it hangs up, "End Of XML Instructions"). A bidirectional stream must use `audio_track="inbound"`; anything else raises `ValueError`.
- Docs: a telephony guide (`docs/08-telephony.md`) and a Pipecat streaming guide (`docs/09-pipecat-streaming.md`) with a runnable example in `examples/pipecat_streaming/`. `pyproject.toml` gains a `pipecat` extra and a `Changelog` project link.
- `audio/x-alaw` (8 kHz) streams: `unpod.telephony.stream.ALAW`, `Response.stream(content_type=ALAW)` and A-law coding in `UnpodFrameSerializer`.
- `STREAM_DEGRADED` and `CallEvent.service_url`, `.extra_headers`, `.error`, `.event_time` (the ISO `Timestamp` of stream callbacks).
- REST streams on a live call: `client.telephony.calls.start_stream()`, `list_streams()`, `get_stream()`, `stop_stream()` (`CallStream`, `StreamStartResult`).
- `Response.stream()`: `stream_timeout`, `status_callback_method`, `extra_headers` (str or dict), `noise_cancellation`, `noise_cancellation_level`.
- Stream protocol: `checkpoint_message()`, `send_dtmf_message()`, `StreamStart.extra_headers`; in Pipecat, `OutputDTMFFrame` → `sendDTMF` and `playedStream` / `clearedAudio` → `InputTransportMessageFrame`.

### Changed
- `calls.send_dtmf()` and `calls.transfer()` take `leg="caller"|"callee"`, the side of the call (what the SBC accepts; a participant leg id got `400`). `leg_id=` still works for those two values and emits a `DeprecationWarning`; any other value raises `ValueError`.
- `<Stream>` now carries the sample rate in `contentType` only (`audio/x-mulaw;rate=8000`), the shape the SBC reads; the separate `sample_rate` action field is gone.
- Stream WebSocket upgrades are verified with SuperSBC's `X-Unpod-Signature: t=…,n=…,v1=hex(HMAC-SHA256(secret, "ws.<t>.<n>.<url>"))`. `verify_stream_request(headers, secret, *, url, public_base=None, tolerance=300, nonce_cache=None)` checks the age and, with `NonceCache`, replays; the host comes from `url`/`public_base`, never from request headers. `url=` is required. It does not accept `X-Webhook-Signature` on the upgrade (that header signs an empty body there). Callbacks keep `X-Webhook-Signature`. Needs a SuperSBC that sends `X-Unpod-Signature` (relay branch, 2026-11-17).
- Stream formats are validated as the SBC does: μ-law and A-law 8 kHz only, L16 at 8, 16 or 24 kHz.

### Fixed
- `UnpodFrameSerializer` ignores media frames whose `track` is not `inbound`, so with `audioTrack="both"` the bot no longer hears the audio the SBC plays back to the caller.
- Stream status callbacks: `STREAM_STARTED` / `STREAM_STOPPED` / `STREAM_FAILED` match what SuperSBC sends (`started`, `stopped`, `failed`), and `CallEvent.stream_reason` reads `StatusReason`.

### Requires
- A SuperSBC that signs stream upgrades with `X-Unpod-Signature` (relay branch, 2026-11-17). `verify_stream_request` no longer accepts the older V3 headers; bots must pass `url=`.
- The SBC org must have audio streaming switched on (`audio_stream_enabled`, default off); otherwise the stream fails with `start_failed` / "audio streaming is not enabled for this org".

### Known issues (SuperSBC side, not the SDK)
- `calls.send_dtmf` on a REST-created call plays fewer tones than requested, and the first send can take about 24 s to return.
- `calls.transfer` (blind and attended) on a REST-created call returns success but the transfer target never rings.

## [0.6.2] - 2026-11-04

Aligns the call-control preview with the SBC wire format (UNPO-183).

### Added
- `calls.create()` / `calls.add_participant()`: `answer_url` and `answer_method`, to run an answer-URL app (play, speak, dial, ...) on that leg once it connects instead of only bridging it.
- `CallEvent`: `start_time`, `answer_time`, `end_time`, `timestamp` and `record_file`. The snake_case JSON field names (`call_id`, `leg_id`, `call_status`, `hangup_cause`, `sip_code`, `digit`, ...) now map onto `CallEvent` as well as the form-encoded names, so an event parses the same in either format.
- `numbers.attach(attach_type="human_call")` documented: routes a number to a human-to-human call with no agent (omit `agent_id`).

### Fixed
- `calls.transfer()` and `calls.send_dtmf()` send the leg as `leg` (the SBC's field name), not `leg_id`.

## [0.6.1] - 2026-11-03

### Added
- Preview: SBC call control at `client.telephony.calls` (`create`, `list`, `get`, `end`, `hangup`, `add_participant`, `remove_participant`, `play_audio`, `stop_audio`, `speak`, `transfer`, `transfer_complete`, `transfer_cancel`, `send_dtmf`, `record`, `get_recording`) and `client.telephony.inbound` (trunk and DID inbound config), per the SuperSBC call API contract, through the unpod proxy at `/api/v2/platform/sbc/v1/...` (`unpod.telephony.CALL_API_PATHS`). `inbound.*` is not proxied yet.
- `client.telephony.webhook_secret.get()` / `.rotate()`: the org's call-event signing secret.
- `unpod.telephony.parse_call_event()`: verifies SuperSBC's `t=<ts>,v1=<hex>` webhook signature (with a replay window) and normalizes form or JSON call and recording events into `CallEvent`.
- `TelephonyAPIError` carrying the SuperSBC `code` or the proxy's `detail`.

## [0.6.0] - 2026-11-02

### Added
- `client.calls.attach(room_name, agent_id= or pipe_id=, ...)`: attach an agent to an existing LiveKit room and get a `Call` back; `callback_url=` / `callback_secret=` for call callbacks.

## [0.5.2] - 2026-10-29

Brings the package back in line with `main`: 0.5.1 was built from a branch cut
before 0.5.0, so it shipped without `client.tools`, `client.domain_dictionaries`
and `numbers.agent.change`. 0.5.2 has everything 0.5.0 and 0.5.1 had.

### Fixed
- Restored from 0.5.0, missing in 0.5.1: `client.tools`, `client.domain_dictionaries`, `client.numbers.agent.change()`, `agents.update(number=)` and the agent ambience and noise-cancellation arguments.

### Added
- `client.agents.tools.get(agent_id)` / `set(agent_id, handover=, voicemail=)`: typed per-agent handover and voicemail config (`ToolsConfig`, `HandoverTool`, `VoicemailTool`); `tools=` on `agents.voice.create`, and `agents.update(tools=)` takes a `ToolsConfig`.
- `AgentTransferVerb.fallback_targets`: further targets the worker tries in order when the first cannot be reached.

## [0.5.1] - 2026-10-28

### Added
- `client.flows` and `client.journeys` for autonomous agents: create, validate, update, activate, pause and archive flows; templates, profiles, versions, lead sources, operator actions and connection tests; `flows.create(idempotency_key=)` for a retry-safe create; `flows.agents()` lists the pilots and SDK agents (`sv:<agent_id>`) a step can use.
- `unpod.flows` builder classes (`Flow`, `AgentStep`, `MessageStep`): build a flow without writing its JSON.
- `client.flows.channels.list(space)` / `connect(channel)`: a space's mailboxes and numbers, and connecting one (Gmail sign-in URL, optional `wait=True` with `on_sign_in_url=`).
- `client.flows.link(flow, channel)`: point a flow's steps at a channel and add its email lead source.
- A space may be given as its handle, its token or a `Space` object; flow methods accept a `Flow` object in place of its id.
- `client.assistants`: build, deploy, chat, approvals, memory (export, forget, review), routines, run traces, scenario evals, MCP tool discovery, end users, threads, follow-ups and tasks.

### Fixed
- The blocking `Client` reuses one event loop per thread.

### Requires
- `flows.channels.list`/`connect` need proxy-mode auth (`JWTAuth` with an org handle).

## [0.5.0] - 2026-10-05

### Added
- `client.numbers.agent.change(number, agent_id)` — move an attached number to another agent of your organization without detaching.
- `client.agents.update(..., number=)` — attach or move a number to the agent in the same call; the returned `Agent` is re-read after the move, so its `number` is current.
- Direct-supervoice mode (`BearerAuth` / `UNPOD_API_KEY`): `numbers.list()`, `delete()`, `release()` and `numbers.agent.change()` call supervoice's own `/v1/numbers` routes. `change()` there is `PATCH /v1/numbers/{id}` and rebinds `sv_numbers` only — inbound routing moves only through the proxy, where Django owns the dispatch rule.

### Changed — BREAKING (behaviour)
- `client.numbers.list()` now returns your organization's numbers instead of the shared pool. Code that picked a free number from this list must use the pool listing instead.

### Fixed
- `client.numbers.delete()` / `release()` call routes that exist and remove the number everywhere.

### Requires
- In proxy mode, `numbers.agent.change()` and `agents.update(number=)` need the backend-core proxy's `PUT speech/v1/numbers/{id}/attach` reassign route; deploy that Django change before upgrading, or these calls 404/405.

## [0.4.2] - 2026-09-29

### Added
- `Call` declares every field supervoice's `GET /v1/calls` returns: `org_id`,
  `user_id`, `provider_trunk_id`, `scheduled_at`, `initial_call_id`,
  `latency_summary`, `latency_metrics`, `analytics` and `traces` (previously
  only reachable as untyped extras, or not returned at all).
- `Call.call_timings` — dial / connect / end in the LiveKit agent's shape
  (`call_dialed_at`, `call_connected_at`, `call_ended_at`,
  `ring_duration_seconds`, `talk_duration_seconds`), read from
  `traces.call_timings`; `{}` against a server that predates it.

### Changed
- Documented the call vocabulary supervoice now writes, the LiveKit agent's:
  terminal `status` is `connected` / `notConnected` / `failed` (older servers:
  `completed` / `not_connected`) and `end_reason` a LiveKit `CallEndReason`
  (`USER_DID_NOT_PICK_UP`, `USER_HUNG_UP_IN_CALL`, …). Both stay `str`, so no
  code change is needed to read either.

## [0.4.1] - 2026-09-28

### Changed — BREAKING
- `AgentRunner` registers with your Unpod platform token instead of a supervoice
  API key. Set `UNPOD_PLATFORM_TOKEN` and `UNPOD_ORG_HANDLE` (or pass
  `platform_token=` / `org_handle=`). `api_key=` / `UNPOD_API_KEY` is no longer
  accepted by `AgentRunner`; `Client` / `AsyncClient` are unchanged.
  Requires an orchestrator that accepts `Authorization: Token` on
  `/v1/internal/workers`.

#### Migrating
Replace `AgentRunner(..., api_key="sk_...")` with
`AgentRunner(..., platform_token="...", org_handle="your-org")`, or swap
`UNPOD_API_KEY` for `UNPOD_PLATFORM_TOKEN` + `UNPOD_ORG_HANDLE` in the runner's
environment.

### Fixed
- `client.tools` now addresses supervoice's real `/v1` routes. Every verb
  (`list`, `list_custom`, `create`, `delete`, `attach`, `detach`) previously
  resolved to `<base>/tools` or `<base>/custom-tools` and 404'd against
  supervoice, which mounts its platform routes under `/v1`; the same calls now
  return 200.

## [0.3.2] - 2026-09-04

### Added

- **`client.tools` — the tool catalog, tools you author, and one verb to
  connect either.** `list()` returns every built-in the deployment implements
  plus a `CustomToolSupport` describing what a tool of your own may look like
  here; `list_custom()`, `create()` and `delete()` manage this project's own
  HTTP tools; `attach(tool_id, agent_id)` / `detach(...)` connect either kind to
  an agent by id. Models live in `unpod.models.tool` (`BuiltinTool`,
  `CustomTool`, `CustomToolSupport`, `ToolCatalog`).
- A custom tool is stored **once and attached by id**, so editing its URL or
  headers reaches every agent using it — the same author-once/attach-many shape
  as domain dictionaries. `create` is create-or-replace (`PUT`), not a merge.
- `{{ args.NAME }}` and `{{ env.NAME }}` expand inside `url`, `headers` and
  `body`. `env` reads the **worker's** environment and deliberately not stored
  config: a credential in the tool row would sit in the database in plaintext
  and travel into a worker process shared with other tenants.
- Bad definitions are rejected on write, not silently at call time — an unknown
  arg type, a private/reserved URL, or an id shadowing a built-in all raise from
  `create`. `delete` also detaches from every agent, because an id attached to a
  tool that no longer exists resolves to nothing and looks identical to the
  model choosing not to call it.
- **Noise cancellation is settable per agent.** `noise_cancellation` on
  `client.agents.voice.create`, `client.agents.update`,
  `client.agent.voice.create` and `client.pipes.create`, plus a
  `NoiseCancellation` enum (`rnnoise`, `hush`, `aic`, `krisp`, `bvc`,
  `bvc_telephony`, `none`) exported from `unpod`. `AgentVoice`, `Agent` and
  `Pipe` declare the field, so a backend set through the API reads back.
- It filters the CALLER's audio before STT — what the agent hears, never what
  it says. `hush`/`rnnoise`/`aic`/`krisp` run inside the media pipeline on any
  transport; `bvc`/`bvc-telephony` are LiveKit Cloud's own canceller at the
  room layer.
- **Omitting the field is not `"none"`.** Unset leaves the deployment's
  `SUPERVOICE_NOISE_BACKEND` in charge — what every existing agent runs on —
  while `"none"` is that agent asking for raw audio. There is no way back to
  unset once a value is stored.

### Requires

- A supervoice deployment carrying `sv_agents.noise_cancellation`. Older ones
  reject the key on `/v1/agent/voice` (that model forbids extra keys) and
  ignore it silently on `/v1/pipes`.
- The chosen backend's library/model present on the worker. A missing one
  degrades to no filtering rather than failing the call, so a stored value is
  not by itself proof the model loaded.

## [0.3.1] - 2026-09-02 (never published to PyPI; ships inside 0.3.2)

### Added

- **Background sound is settable from the SDK.** `background_sound`,
  `background_sound_enabled` and `background_sound_volume` on
  `client.agents.voice.create`, `client.agents.update`,
  `client.agent.voice.create` and `client.pipes.create`, plus a
  `BackgroundSound` enum (`office`, `city`, `forest`, `crowded_room`, `none`)
  exported from `unpod`. The three response models (`AgentVoice`, `Agent`,
  `Pipe`) declare the fields, so a bed set through the API reads back.
- `background_sound_volume` is a **gain** in `0.0`-`1.0`, not a percentage, and
  is range-checked at the call site (`ValueError`) rather than on the round
  trip. Omitting it means the platform's default level, not silence; `0.0` is a
  silent bed and `background_sound_enabled=False` is the off switch, which
  keeps the chosen room.

### Requires

- A supervoice deployment carrying the ambience-volume field. Older
  deployments answer 422 on `/v1/agent/voice` for these keys and ignore them
  silently on `/v1/pipes` PATCH.

## [0.3.0] - 2026-08-31

Two things ship here: **domain dictionaries** — the words an agent hears and
says, authored once per domain and reused by every agent tagged with it — and a
round of route fixes that make the management resources actually reach the
platform. Several routes were pointing at paths that are not API paths on the
deployment, and `numbers.attach` was posting to a route that no longer exists.

### Breaking

- **`numbers.attach()` signature changed.** Was
  `attach(number_id, pipe_id, agent_id=None)`; is now
  `attach(number_id, agent_id, number=None)`.

  The binding is the **agent**, not the pipe: supervoice stopped storing a pipe
  pin and resolves the pipe from the agent at call time. The call now posts to
  the speech numbers endpoint
  (`/api/v2/platform/speech/v1/numbers/{id}/attach`) instead of the telephony
  route `/api/v2/platform/telephony/numbers/{id}/attach-numbers/`, which does
  not exist. The speech endpoint delegates to telephony's attach orchestration —
  that is the path that creates the `VoiceBridgeNumber` and the LiveKit trunks
  and pushes the number plus both trunk ids back to supervoice. Posting straight
  to supervoice bound the agent in mongo and left the number with nothing to
  route through.

  The new optional `number` argument is the E.164; pass it when `number_id` is a
  supervoice id so telephony can resolve the row it owns.

  ```python
  # before
  await client.numbers.attach(number_id, pipe.pipe_id)
  # after
  await client.numbers.attach(number_id, pipe.agent_id)
  await client.numbers.attach(
      number_id, agent_id, number="+919800000001"
  )  # supervoice id
  ```

- **`Call.transcript` now defaults to `None`, not `[]`.** `None` means the turns
  were **not loaded**; `[]` means the call genuinely has no turns.
  `calls.list()` projects the turns out to keep a page small, and the old `[]`
  default made "not loaded" indistinguishable from "silent call". Code doing
  `if not call.transcript:` still works; code doing `len(call.transcript)` on a
  list row must now handle `None`.

### Added

#### Domain dictionaries — `client.domain_dictionaries`

New resource (`unpod.management.domain_dictionaries.DomainDictionariesResource`,
speech route `/api/v2/platform/speech/v1/domain-dictionaries`) plus the models
`DomainDictionary`, `DomainListItem` and `KVItem`, all exported from
`unpod.models`. Present on both `AsyncClient` and the sync `Client`.

A dictionary is per-domain, tenant-scoped and reusable, with three sections:

| section | plane | `key` | `value` |
|---|---|---|---|
| `vocabulary` | STT | the term | an optional misheard variant |
| `pronunciation` | TTS | the term | its respelling |
| `fillers` | runtime | a language code | its phrases, one per line |

Methods: `list()`, `get(domain)`, `upsert(domain, vocabulary=…,
pronunciation=…, fillers=…, settings=…)`, `attach(domain, agent_id)`,
`detach(domain, agent_id)`, `clone(source_domain, new_domain)`,
`delete(domain)`. Sections accept a mapping (`{"IRDAI": "irda i"}`), a list of
`{"key":…, "value":…}` rows, or a list of `KVItem` — the dict is the ergonomic
spelling, the list is what a fetched dictionary round-trips as.

**Both steps are required — authoring a dictionary alone changes nothing:**

```python
await client.domain_dictionaries.upsert(
    "gamestop", vocabulary={"PowerUp Rewards": "power up rewords"}
)
await client.agents.voice.create("support", brain=Prompt(...), domain="gamestop")
```

The `domain` tag **on the agent** is what the runtime resolves; nothing looks a
dictionary up by name at call time. `attach()`/`detach()` write only the
dictionary's reverse index — to change which dictionary an agent actually
speaks with, pass `domain=` to `agents.voice.create()` or `agents.update()`.

Behaviour worth knowing before you call it:

- Reads are **merged**: a bundled seed (`banking`, `real_estate`, `hospital`)
  unioned with your rows, tenant winning per key. `seed_vocabulary` /
  `seed_pronunciation` expose the bundled half read-only so you can tell what
  you inherited from what you typed.
- `upsert()` **replaces** this tenant's layer — it is not a merge. To add one
  term, `get()` first and send back the edited list. The seed is untouched.
  Omitting `settings` leaves the stored filler knobs alone.
- `attach()` is **exclusive**: an agent has exactly one dictionary, so it is
  pulled out of every other domain.
- `clone()` returns **409** when the target already holds rows, rather than
  silently overwriting them.
- `delete()` on a **seeded** domain resets it (seed stays, tagged agents keep
  working); on a **custom** domain it ceases to exist and the agents and voice
  profiles pointing at it are untagged.
- `DomainDictionary.keyterms` mirrors the server's `to_keyterms`: a row's key
  and its variant both boost recognition, deduped, order preserved.
- Domain names are free text stored verbatim, so each is percent-encoded as
  exactly one path segment — a value containing `/` or `..` cannot re-point the
  request at a different route while carrying your credentials.

#### `domain=` on the agent-creating surfaces

- `agents.voice.create(..., domain=...)` and `AgentVoice.domain`
- `agents.update(..., domain=...)` — retags every voice; pass `""` to detach,
  omit to leave the current tag alone
- `agent.voice.create(..., domain=...)` — also stamped on the playbook doc when
  the brain is a playbook
- `pipes.create(..., domain=...)` (deprecated route, writes a complete agent
  row, so it tags identically), plus `Pipe.domain`, `PipeCreate.domain` and
  `PipeUpdate.domain` (`None` leaves the tag alone, `""` detaches)

#### Other

- `Call.transcript_turns: int` — turn count, present on list rows as well as
  detail reads, so a list row can say how much there is to fetch before you
  spend a `calls.get(call_id)`.
- `AgentVoice.voice_profile_name: str | None` — the voice profile's display
  name, joined server-side. Note `AgentVoice.name` is the **agent's** name; the
  two are unrelated and were easy to confuse when only the opaque
  `voice_profile_id` came back.

### Fixed

- **Speech routes now use the canonical external mount.** `sessions`,
  `transcripts` and `recordings` used the short `/v1/...` form, which is not an
  API path on the deployment — the edge 308s it to the Next.js app, so the SDK
  received a redirect or HTML where it expected JSON. All of these now use
  `/api/v2/platform/speech/v1/...` (`calls` already did, which is why it worked
  while its siblings did not):
  - `sessions.list()`, `sessions.get()`, `sessions.create_token()`
  - `transcripts.list()`, `transcripts.get()`
  - `recordings.list()`

  Session **lifecycle** calls (`end`, `transfer`, `merge`) are unchanged — they
  target the orchestrator service on a different base url and keep the bare
  `/v1/...` form.

### Docs

- `docs/03-management-sdk.md` documents the domain-dictionary surface end to
  end, including the two-step authoring/tagging flow.
- `examples/browser_agent.py` attaches numbers by `agent_id` and explains why
  the binding is the agent.
- Docstrings on `calls.list` / `calls.get` spell out the `None` vs `[]`
  transcript distinction and point at `transcript_turns`.

### Known issues

- 13 tests in `tests/` still assert the pre-migration routes and pre-`.env`
  auth behaviour and fail locally (385 passed / 13 failed; v0.2.1 was 358
  passed / 19 failed). No regression is introduced by this release; the
  remaining stale assertions are tracked for a follow-up.
- `ruff format --check` reports 28 pre-existing unformatted files, unrelated to
  this release. `ruff check` passes.

## [0.2.1]

See the git history for releases prior to this changelog.
