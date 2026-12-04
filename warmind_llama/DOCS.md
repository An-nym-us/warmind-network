# Warmind llama-server

Runs llama.cpp's `llama-server` on your Home Assistant machine and spreads the
model over your GPU machines. Your Home Assistant machine does not need a GPU.

## Setup

1. **On each GPU machine**, start `ggml-rpc-server --host <that machine's address> -c`
   and let only this Home Assistant machine reach its port (50052). It has no
   password, so that firewall rule matters.
2. Install this app. You do not need to configure or start it here.
3. Add the **Warmind Network** integration, then open **Warmind Network** in
   the sidebar. Under **Model server**, enter the GPU machines, find and
   download a model, and press **Save and start**.
4. Watch this app's **Log** tab. The first load takes a while: the model is
   sent to the GPU machines over the network.

You can also do it by hand: copy a `.gguf` file into `share/warmind/models`
and fill in the options below.

## Options

| Option | What it is |
|---|---|
| `rpc_servers` | Addresses of your GPU machines. Add `:port` if not 50052. |
| `model` | File name of the model to load. Leave empty if the folder holds only one. |
| `context_size` | How much text the model can consider at once. 16384 suits most homes. |
| `cache_ram_mb` | Optional. Memory on this machine (in MiB) the server may use to remember earlier conversations, which makes follow-up replies start faster. Left out or 0 means none, which is safest on a small machine. |
| `api_key` | Only needed if you publish the port on the Network tab. |

## The versions must match

`llama-server` here and `ggml-rpc-server` on every GPU machine must be built
from the **same llama.cpp version**, or they refuse to connect.

This app builds **b12030**. To check a GPU machine, run
`llama-server --version` there: "build 12030" means tag `b12030`.

When you update llama.cpp on the GPU machines, change `LLAMA_CPP_REF` in
`build.yaml` to the new tag and rebuild the app.

## Not on Home Assistant OS?

Apps need Home Assistant OS or Supervised. With Home Assistant Container,
run `llama-server` yourself (see `docs/LLAMA_SETUP.md` in the repository) and
type its address when you add the integration.

## "Illegal instruction" in the log

The server was built for CPU features this machine does not have (version 0.1.0 assumed AVX2). Update the app to 0.1.1 or later, or use **Rebuild** on the app page. The rebuild compiles llama.cpp for this machine's own CPU.

## "Killed" in the log

The machine ran out of memory and Linux stopped the server. From 0.1.2 the server no longer keeps conversation copies in memory unless you set `cache_ram_mb`. If it still happens, lower `context_size`, and turn on **Watchdog** on the app page so it restarts by itself.
