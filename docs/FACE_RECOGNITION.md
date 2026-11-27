# Face recognition and arrival rules

Warmind Network does not process camera images. A separate system recognises
faces and tells Warmind Network who it saw. Warmind Network then decides what to do.

```
 camera ──► Frigate (or similar) ──► Home Assistant automation ──► warmind.report_face
                                                                        │
                                                          presence module matches rules
                                                                        │
                                                     home__control, as the "face" source
```

## 1. Report sightings

Call the service whenever a face is recognised:

```yaml
action: warmind.report_face
data:
  name: anna
  camera: front_door
  confidence: 0.93      # 0 to 1
```

### From Frigate

Frigate (0.16 and later) has built-in face recognition and publishes results
over MQTT. An automation along these lines forwards them. **Check the topic
and field names against your Frigate version's MQTT documentation**; they
have changed between releases.

```yaml
alias: Frigate face to Warmind Network
triggers:
  - trigger: mqtt
    topic: frigate/tracked_object_update
conditions:
  - condition: template
    value_template: >
      {{ trigger.payload_json.type == 'face'
         and trigger.payload_json.name not in (none, '', 'unknown') }}
actions:
  - action: warmind.report_face
    data:
      name: "{{ trigger.payload_json.name }}"
      camera: "{{ trigger.payload_json.camera }}"
      confidence: "{{ trigger.payload_json.score }}"
mode: queued
```

Run Frigate on one of your GPU machines; face recognition is too heavy for a
CPU-only Home Assistant box with several cameras.

## 2. Create rules

Ask the assistant:

> When the front door camera sees Anna, turn on the hallway light and start
> the welcome home scene.

The assistant calls `presence__add_arrival_rule`. Because that changes how
the house behaves, it waits in the Warmind Network panel for your approval, where
you can read exactly what the rule will do.

A rule has:

| Field | Meaning | Default |
|---|---|---|
| `person` | Name as reported by the camera system | required |
| `actions` | What to do, same shape as `home__control` | required |
| `camera` | Only this camera | any |
| `min_confidence` | Minimum match score | 0.85 |
| `must_be_home_entity` | A `person` or `device_tracker` that must also be `home` | none |
| `cooldown_minutes` | Fire at most this often | 10 |

Rules appear in the panel's graph: person → rule → devices.

## 3. What a face can and cannot do

A photo can fool a camera, so a face is treated as a hint.

- **Can:** lights, scenes, media, climate, anything at the `control` level.
- **Cannot:** unlock, disarm, or open a garage or gate. Such a rule is
  rejected when created. If one existed anyway, the policy refuses the
  action when the rule fires, because nobody is present to approve it.

For "unlock when I arrive", use Home Assistant's own automations with a
signal you trust more than a camera, and accept that risk knowingly.

## Events you can build on

| Event | When |
|---|---|
| `warmind_person_seen` | every reported sighting |
| `warmind_tool_call` | every tool call, with its outcome |
| `warmind_confirmation_requested` | something is waiting for approval |
