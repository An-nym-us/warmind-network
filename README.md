# Warmind Network

A local LLM agent for Home Assistant that you can read, extend and trust.

Warmind Network connects Home Assistant to a model running on your own hardware
through llama.cpp's `llama-server`. The model can look at your home, control
it, schedule things and react when a camera recognises someone. Nothing leaves
your network.

The model is treated as **untrusted**. It can only ask for tools; ordinary
code decides whether each request runs. A face on a camera can turn on the
lights. It can never unlock the door.

> **Status: early (0.1).** Tested on Home Assistant 2026.2, 2026.10 and
> 2026.11 with the language model replaced by scripted replies. It has not yet
> been run on a live house or against a real llama-server, and the app's
> container has not been built yet. Expect rough edges and please report them.

![The Warmind Network panel](docs/panel.jpg)

## What you get

| | |
|---|---|
| **Conversation agent** | Shows up in Assist. Pick it in a voice pipeline and talk to it. |
| **Tool modules** | `home` (see and control devices), `scheduler` (do it later), `presence` (face arrivals), `patterns` (spot habits). |
| **Policy engine** | Four risk levels. Unlocking, disarming and opening entry doors need an administrator's approval, as does anything you put on the guarded list. Timers and face triggers can never do them. |
| **Approval panel** | A sidebar page with a graph of who and what triggers which devices, pending approvals, every tool, and a log of every call. |
| **Audit log** | Every tool call, allowed or refused, in `warmind_audit.jsonl` and as a `warmind_tool_call` event. |
| **Offline by design** | Setup refuses a model server outside your network. The only internet use is model search and download, only when you press the button, and it can be switched off. |
| **Setup from one page** | An app runs the model. In the panel you type your GPU machines' addresses, pick a model and press start. |
| **Model search** | Search Hugging Face from the panel, see which files fit your GPU memory, download with checksum verification, switch models with one click. |
| **Your own modules** | Drop one Python file in a folder. About 30 lines for a useful tool. |

## How it fits together

```
 voice / chat                              your network only
      │
      ▼
 Assist pipeline ──► conversation.py ──HTTP──► llama-server ──► ggml-rpc-server (GPU 1)
 (Whisper, Piper)        │  ▲                   (--jinja)   └─► ggml-rpc-server (GPU 2)
                         │  │ tool results
                         ▼  │
                     llm_api.py           shows tools to the model
                         │
                         ▼
                  core/registry.py        the single door every call goes through
                    │         │
        core/policy.py     core/audit.py
        "may it run?"      "write it down"
                    │
                    ▼
               modules/*.py               home · scheduler · presence · patterns · yours
                    │
                    ▼
            Home Assistant services
```

Timers and face triggers enter at `core/registry.py` too, so they obey the
same rules as the model.

### Reading the code

Start with [`custom_components/warmind/__init__.py`](custom_components/warmind/__init__.py);
its docstring is the map. Then:

1. [`core/tool.py`](custom_components/warmind/core/tool.py) — what a tool, a module and a risk level are.
2. [`core/policy.py`](custom_components/warmind/core/policy.py) — the six rules, in about 100 lines.
3. [`core/registry.py`](custom_components/warmind/core/registry.py) — how a call is validated, checked, run and logged.
4. [`modules/home.py`](custom_components/warmind/modules/home.py) — the only code that touches devices.
5. [`conversation.py`](custom_components/warmind/conversation.py) — the chat loop.

Everything under `core/` is plain Python with no Home Assistant imports.

## Install

### The short way (Home Assistant OS)

You need `ggml-rpc-server` running on each GPU machine. That is all.
(Home Assistant used to call apps "add-ons"; they are the same thing.)

1. **Add the model server app.** Click the button, confirm, then install
   **Warmind llama-server** from the App store. Do not configure or start it.

   [![Add this app repository to your Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FAn-nym-us%2Fwarmind-network)

2. **Add the integration from the Marketplace.** Click the button and
   press **Install**. The first time, Home Assistant asks you to connect
   GitHub: it shows a code, and you approve it on github.com.

   [![Open this repository in the Marketplace](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=An-nym-us&repository=warmind-network&category=integration)

   The setup page then opens by itself: press **Submit**. If it does not,
   restart Home Assistant and click this:

   [![Add the Warmind Network integration](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=warmind)

3. Open **Warmind Network** in the sidebar. Under **Model server**:
   - type your GPU machines' addresses,
   - search Hugging Face, pick a file marked "fits", press **Download**,
   - select it and press **Save and start**.
4. **Settings → Voice assistants**: choose Warmind Network as the
   conversation agent.

Two things to do before you rely on it:

- **Expose devices.** Settings → Voice assistants → Expose: tick the lights,
  switches and sensors the assistant may use.
- **Guard the locks.** Do *not* expose locks, alarms or garage doors to
  Assist. Add them under **Warmind Network → Configure → Guarded devices**
  instead, along with any switch, script or button that opens something.
  [SECURITY.md](SECURITY.md) explains why.

The app builds llama.cpp on your machine the first time, which takes
several minutes. Its version must match your `ggml-rpc-server`s: see
[warmind_llama/DOCS.md](warmind_llama/DOCS.md).

Already have a model file? Copy it into `share/warmind/models` and it shows
up in the panel.

<details>
<summary>Without the buttons, or on Home Assistant older than 2026.11</summary>

- **App:** Settings → Apps → App store → ⋮ → Repositories, add `https://github.com/An-nym-us/warmind-network`.
- **Integration, 2026.11 or newer:** Settings → Marketplace → **Add from
  link**, enter `An-nym-us/warmind-network`, press **Add**, then open it and
  press **Install**. (The Marketplace is HACS, built into Home Assistant.)
- **Integration, older versions with HACS:** HACS → ⋮ → Custom repositories,
  add `https://github.com/An-nym-us/warmind-network` with type *Integration*,
  then download it and restart.
- **Integration by hand:** copy the `custom_components/warmind` folder from
  this repository into your `config/custom_components/` folder and restart.
- Then Settings → Devices & services → Add integration → Warmind Network.

</details>

### The manual way

Not on Home Assistant OS, or you would rather run `llama-server` yourself
(for example on one of the GPU machines, which is faster)? Follow
[docs/LLAMA_SETUP.md](docs/LLAMA_SETUP.md), then add the integration and type
the server's address and API key when asked.

For fully offline voice, add the Whisper, Piper and openWakeWord apps.

## Risk levels

| Level | Examples | Chat or voice | Timer or face trigger |
|---|---|---|---|
| `read` | get state, list devices | runs | runs |
| `control` | lights, media, scenes, **locking** | runs | runs |
| `sensitive` | **unlocking**, disarming, opening a garage | needs approval | refused |
| `admin` | creating an arrival rule | needs approval | refused |

Approval happens in the Warmind Network panel, by an administrator, within two
minutes. The model is never told the approval id.

## Write your own module

```python
import voluptuous as vol
from custom_components.warmind.api import Module, Risk, tool

class Greeter(Module):
    id = "greeter"
    name = "Greeter"
    description = "Says hello."

    @tool(description="Greet someone by name.",
          parameters={vol.Required("name"): str},
          risk=Risk.READ)
    async def hello(self, ctx, name):
        return {"greeting": f"Hello, {name}!"}
```

Save it as `config/warmind_modules/greeter.py`, restart, enable it in the
options. Full guide: [docs/WRITING_A_MODULE.md](docs/WRITING_A_MODULE.md).
A longer example: [examples/warmind_modules/house_notes.py](examples/warmind_modules/house_notes.py).

## Face recognition

Warmind Network does not run face recognition itself. Frigate (or anything else)
does, and reports to the `warmind.report_face` service. See
[docs/FACE_RECOGNITION.md](docs/FACE_RECOGNITION.md).

## Develop

```
pip install pytest-homeassistant-custom-component
python tests/install_requirements.py
pytest
```

On Windows see [tests/README.md](tests/README.md). `dev/smoke_test.py` boots a real Home
Assistant with the integration loaded, for checking a brand-new release
before its test tools are published. To work on the panel
without Home Assistant, run `python -m http.server 8765` in this folder and
open <http://localhost:8765/dev/panel-preview.html>.

## Roadmap

**Phase 1 — the agent (this repository)**

- [x] Conversation agent, policy engine, approvals, audit log, panel
- [x] Modules: home, scheduler, presence, patterns
- [ ] Streaming replies, so speech starts before the model finishes
- [ ] Recurring schedules, and turning a spotted habit into a routine with one approval
- [ ] Approve from a phone notification
- [ ] More modules: calendar, weather briefing, energy, camera snapshots described by a vision model
- [ ] Per-person permissions once voice identification is reliable

**Phase 2 — the house in 3D (Unreal Engine)**

The goal: film the house, turn the video into a 3D model, place the lights
and switches in it, and operate the real house from inside Unreal Engine.

- Capture: photogrammetry or Gaussian splatting from the video gives the
  room geometry. Devices are then placed by hand or matched to it.
- A `spatial` module will store where each entity is (`entity_id → x, y, z,
  room`) so the placement lives with Home Assistant, not inside one UE project.
- Unreal connects to Home Assistant's WebSocket API with a long-lived token,
  reads live state and sends actions. The panel already uses the same route:
  `warmind/overview` returns plain JSON, not HTML.
- Actions from Unreal should go through the Warmind Network registry, not straight
  to Home Assistant services, so clicking a door in 3D obeys the same policy
  and lands in the same audit log as saying it out loud.

## Related projects

Home Assistant's built-in Ollama integration and
[home-llm](https://github.com/acon96/home-llm) also connect local models to
Assist. Warmind Network's focus is the layer around the model: a policy engine,
human approval, an audit trail and a small module API. Its tools are
registered through Home Assistant's standard LLM API, so they can also be
used from those agents by selecting "Warmind Network tools" in their settings.

## Licence

MIT. See [LICENSE](LICENSE).
