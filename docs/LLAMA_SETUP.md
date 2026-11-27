# Setting up llama.cpp across several GPU machines

Warmind Network talks to one thing: `llama-server`'s HTTP API. How that server
finds its GPUs is llama.cpp's business. This page covers the common home-lab
layout: two machines with one GPU each, and a Home Assistant box with none.

The commands on this page were checked against llama.cpp **b12030**
(October 2026). Names change between releases: in older versions the GPU-side
program was called `rpc-server`. Check `--help` on your build.

> **On Home Assistant OS there is a shorter way.** The *Warmind llama-server*
> app runs `llama-server` for you: you type the GPU machines' addresses and
> press Start. See the README. You still need `ggml-rpc-server` on each GPU
> machine and the firewall rules from "Lock it down" below. This page is for
> running `llama-server` yourself.

## The three programs

| Program | Runs on | Job |
|---|---|---|
| `ggml-rpc-server` | every GPU machine | Lends that machine's GPU to a remote `llama-server`. |
| `llama-server` | one machine (the "head") | Loads the model, splits it over the GPUs, serves the HTTP API. |
| Home Assistant + Warmind Network | the HA box | Calls the HTTP API. |

Build llama.cpp with RPC support on every machine involved
(`-DGGML_RPC=ON`, plus `-DGGML_CUDA=ON` on the GPU machines).

## Where to run `llama-server`

**Option A (recommended): on one of the GPU machines.** It uses its own GPU
directly and reaches the second one over RPC. Only half the model's data
crosses the network.

```
 HA box ──HTTP :8080──► GPU box 1: llama-server ──RPC :50052──► GPU box 2: ggml-rpc-server
```

**Option B: on the Home Assistant box.** Both GPUs are reached over RPC. This
works, but every token's data crosses the network twice and the HA box
needs enough RAM and a fast link. Loading the model is slow because the
weights are sent over the network.

## Commands

Example addresses: GPU box 1 is `192.168.50.11`, GPU box 2 is
`192.168.50.12`, Home Assistant is `192.168.50.10`.

On GPU box 2:

```
ggml-rpc-server --host 192.168.50.12 --port 50052 -c
```

Without `--host` it listens on `127.0.0.1` only and nothing else can reach it.

`-c` caches model data on local disk so later loads are faster. Bind to the
machine's LAN address, not `0.0.0.0`.

On GPU box 1 (Option A):

```
llama-server \
  -m /models/your-model.gguf \
  --rpc 192.168.50.12:50052 \
  -ngl all \
  -c 16384 \
  --jinja \
  --host 192.168.50.11 --port 8080 \
  --api-key "a-long-random-string"
```

- `--rpc` lists the remote GPU machines, comma separated.
- `-ngl all` puts every layer on a GPU.
- `--jinja` is required: it lets the model's chat template emit tool calls.
- `--api-key` is the key you enter in Warmind Network's setup screen.
- Do **not** add `--tools`. That switches on llama-server's own built-in
  tools, which include running shell commands on that machine. Warmind
  Network supplies its own tools and never needs it.

Then in Home Assistant enter `http://192.168.50.11:8080` and the key.

## Lock it down

`ggml-rpc-server` has **no authentication and no encryption**. llama.cpp's
documentation says never to run it on an open network. Treat port 50052 like
an open root shell on your GPU.

On each `ggml-rpc-server` machine, allow only the head (Linux with `ufw`):

```
ufw allow from 192.168.50.11 to any port 50052 proto tcp
ufw deny 50052/tcp
```

On the `llama-server` machine, allow only Home Assistant:

```
ufw allow from 192.168.50.10 to any port 8080 proto tcp
ufw deny 8080/tcp
```

Better still, put the GPU machines and the HA box on their own VLAN or a
direct cable, with no route to the internet. For "offline" to be true, block
those machines' outbound internet access at the router as well.

## Choosing a model

- It must support tool calling through its chat template. Recent Qwen,
  Mistral Small and Gemma instruct models do.
- For voice, speed matters more than size. Time to first word is what you
  feel. A model that fits on **one** GPU avoids the RPC overhead entirely and
  leaves the second GPU free for speech recognition or camera processing.
  Try that first, then try a larger model split over both and compare.
- Give it enough context (`-c`). The system prompt lists your exposed devices
  and every tool, which can run to several thousand tokens.

## Check it works

```
curl http://192.168.50.11:8080/v1/models -H "Authorization: Bearer a-long-random-string"
```

You should see your model's name. If Warmind Network's setup says "Could not
reach llama-server", this command will tell you why.
