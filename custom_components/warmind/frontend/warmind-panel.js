/*
 * Warmind Network sidebar panel.
 *
 * One file, no build step, nothing loaded from the internet.
 * Home Assistant gives this element a `hass` object; we use it to call the
 * websocket command "warmind/overview" and draw what comes back.
 *
 * All text from the server is inserted with textContent, never innerHTML,
 * so a device called "<script>..." is shown as text and cannot run.
 */

const REFRESH_MS = 5000;
const SVG_NS = "http://www.w3.org/2000/svg";

/** Create an HTML element. h("div", {class: "x"}, "text", childElement) */
function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    if (key.startsWith("on")) el.addEventListener(key.slice(2), value); // onclick, oninput…
    else el.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

/** Create an SVG element. */
function s(tag, attrs = {}, text) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs)) el.setAttribute(key, value);
  if (text !== undefined) el.textContent = text;
  return el;
}

const STYLE = `
  :host {
    display: block;
    min-height: 100vh;
    box-sizing: border-box;
    padding: 20px clamp(12px, 3vw, 32px) 48px;
    background: var(--primary-background-color, #f4f5f7);
    color: var(--primary-text-color, #1c1e21);
    font-family: var(--paper-font-body1_-_font-family, system-ui, "Segoe UI", Roboto, sans-serif);
    font-size: 14px;
    line-height: 1.45;
    --hm-card: var(--card-background-color, #fff);
    --hm-line: var(--divider-color, rgba(128, 128, 128, 0.28));
    --hm-muted: var(--secondary-text-color, #6b7280);
    --hm-accent: var(--primary-color, #0b7285);
    --hm-read: #6b7f94;
    --hm-control: #2f8f5b;
    --hm-sensitive: #c9730a;
    --hm-admin: #c0392b;
    --hm-timer: #a66a00;
    --hm-target: #2a7f86;
  }
  * { box-sizing: border-box; }
  header { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; margin-bottom: 20px; }
  h1 { font-size: 22px; font-weight: 600; margin: 0; letter-spacing: -0.01em; }
  h2 { font-size: 15px; font-weight: 600; margin: 0 0 4px; }
  .hint { color: var(--hm-muted); margin: 0 0 14px; max-width: 70ch; }
  .pill {
    font-size: 12px; padding: 3px 10px; border-radius: 999px;
    border: 1px solid var(--hm-line); color: var(--hm-muted);
    font-variant-numeric: tabular-nums; overflow-wrap: anywhere;
  }
  section {
    background: var(--hm-card); border: 1px solid var(--hm-line);
    border-radius: 12px; padding: 18px 20px; margin-bottom: 18px;
  }
  section.attention { border-color: var(--hm-sensitive); border-width: 2px; }
  .empty { color: var(--hm-muted); padding: 14px 0 4px; }
  .error { color: var(--hm-admin); }

  /* risk and outcome chips */
  .chip {
    display: inline-block; font-size: 11px; font-weight: 600; letter-spacing: 0.03em;
    text-transform: uppercase; padding: 1px 7px; border-radius: 4px;
    color: #fff; background: var(--hm-read); white-space: nowrap;
  }
  .chip.control, .chip.allowed, .chip.approved { background: var(--hm-control); }
  .chip.sensitive, .chip.needs_confirmation { background: var(--hm-sensitive); }
  .chip.admin, .chip.denied, .chip.error, .chip.rejected { background: var(--hm-admin); }
  .chip.invalid { background: var(--hm-read); }

  /* pending approvals */
  .pending { display: flex; gap: 16px; align-items: flex-start; flex-wrap: wrap;
    padding: 12px 0; border-top: 1px solid var(--hm-line); }
  .pending:first-of-type { border-top: 0; }
  .pending .what { flex: 1 1 280px; min-width: 0; }
  .pending .summary { font-weight: 600; font-size: 15px; overflow-wrap: anywhere; }
  .pending .meta { color: var(--hm-muted); font-size: 12px; margin-top: 2px; }
  pre {
    margin: 8px 0 0; padding: 8px 10px; border-radius: 6px; font-size: 12px;
    background: var(--primary-background-color, #f4f5f7); border: 1px solid var(--hm-line);
    white-space: pre-wrap; overflow-wrap: anywhere; max-height: 160px; overflow: auto;
    font-family: ui-monospace, "Cascadia Mono", Consolas, monospace;
  }
  .buttons { display: flex; gap: 8px; }
  button {
    font: inherit; font-weight: 600; padding: 7px 16px; border-radius: 8px; cursor: pointer;
    border: 1px solid var(--hm-line); background: transparent; color: inherit;
  }
  button.approve { background: var(--hm-control); border-color: var(--hm-control); color: #fff; }
  button:hover { filter: brightness(1.08); }
  button:focus-visible { outline: 2px solid var(--hm-accent); outline-offset: 2px; }

  /* model server */
  .row { display: flex; flex-wrap: wrap; gap: 8px 12px; align-items: center; margin: 8px 0; }
  .pill.good { border-color: var(--hm-control); color: var(--hm-control); }
  .pill.bad { border-color: var(--hm-admin); color: var(--hm-admin); }
  .pill.warn { border-color: var(--hm-sensitive); color: var(--hm-sensitive); }
  details.logbox { margin: 12px 0 4px; border: 1px solid var(--hm-line); border-radius: 10px; padding: 8px 12px; }
  details.logbox summary { cursor: pointer; font-weight: 600; }
  details.logbox summary:focus-visible { outline: 2px solid var(--hm-accent); outline-offset: 2px; }
  pre.log { max-height: 280px; margin-top: 10px; font-size: 11.5px; line-height: 1.5; }
  .field { display: block; font-size: 11px; font-weight: 600; letter-spacing: 0.06em;
    text-transform: uppercase; color: var(--hm-muted); margin: 18px 0 6px; }
  input[type="text"], input[type="search"], input[type="number"] {
    font: inherit; padding: 7px 10px; border-radius: 8px; min-width: 0;
    border: 1px solid var(--hm-line); color: inherit;
    background: var(--primary-background-color, #f4f5f7);
  }
  input.wide { flex: 1 1 260px; }
  input:focus-visible { outline: 2px solid var(--hm-accent); outline-offset: 1px; }
  input[type="radio"] { accent-color: var(--hm-accent); margin: 0; }
  .list { border: 1px solid var(--hm-line); border-radius: 10px; overflow: hidden; }
  .item { display: flex; gap: 10px; align-items: center; padding: 8px 12px; min-width: 0;
    border-top: 1px solid var(--hm-line); }
  .item:first-child { border-top: 0; }
  .item .grow { flex: 1; min-width: 0; overflow-wrap: anywhere; }
  .item.dim { opacity: 0.6; }
  .item.pick { cursor: pointer; }
  .item.pick:hover, .item.pick:focus-visible { background: rgba(128, 128, 128, 0.12); outline: none; }
  .num { font-variant-numeric: tabular-nums; color: var(--hm-muted); white-space: nowrap; font-size: 12.5px; }
  button.small { padding: 4px 10px; font-size: 12.5px; }
  button[disabled] { opacity: 0.5; cursor: not-allowed; }
  .progress { height: 6px; border-radius: 3px; background: var(--hm-line); overflow: hidden; flex: 1 1 120px; }
  .progress > div { height: 100%; width: 0; background: var(--hm-accent); transition: width 300ms; }
  .chip.fits { background: var(--hm-control); }
  .chip.tight { background: var(--hm-sensitive); }
  .chip.toobig { background: var(--hm-admin); }
  .note { font-size: 12.5px; color: var(--hm-muted); margin-top: 8px; max-width: 80ch; }

  /* graph */
  .graph-scroll { overflow-x: auto; }
  svg.graph { display: block; min-width: 640px; width: 100%; height: auto; }
  .col-title { font-size: 11px; font-weight: 600; letter-spacing: 0.06em;
    text-transform: uppercase; fill: var(--hm-muted); }
  .node rect { fill: var(--hm-card); stroke: var(--hm-line); stroke-width: 1.5; }
  .node .bar { stroke: none; }
  .node.person .bar { fill: var(--hm-accent); }
  .node.timer .bar { fill: var(--hm-timer); }
  .node.rule .bar { fill: var(--hm-muted); }
  .node.target .bar { fill: var(--hm-target); }
  .node text { fill: var(--primary-text-color, #1c1e21); font-size: 13px; }
  .node .kind { fill: var(--hm-muted); font-size: 10.5px; letter-spacing: 0.04em; text-transform: uppercase; }
  .edge { fill: none; stroke: var(--hm-muted); stroke-width: 1.5; opacity: 0.55; }
  .edge-label { font-size: 10.5px; fill: var(--hm-muted); paint-order: stroke;
    stroke: var(--hm-card); stroke-width: 5px; stroke-linejoin: round; }
  svg.graph.focus .node:not(.lit), svg.graph.focus .edge:not(.lit),
  svg.graph.focus .edge-label:not(.lit) { opacity: 0.18; }
  svg.graph.focus .edge.lit { stroke: var(--hm-accent); opacity: 1; stroke-width: 2; }
  .node { cursor: default; transition: opacity 120ms; }
  .edge, .edge-label { transition: opacity 120ms; }

  /* modules */
  .modules { display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: 14px; }
  .module { border: 1px solid var(--hm-line); border-radius: 10px; padding: 12px 14px; min-width: 0; }
  .module.off { opacity: 0.55; }
  .module .title { display: flex; justify-content: space-between; gap: 8px; align-items: baseline; }
  .module .desc { color: var(--hm-muted); font-size: 12.5px; margin: 2px 0 8px; }
  .tool { display: flex; gap: 8px; align-items: baseline; padding: 4px 0;
    border-top: 1px dashed var(--hm-line); }
  .tool code { font-family: ui-monospace, "Cascadia Mono", Consolas, monospace; font-size: 12px;
    overflow-wrap: anywhere; min-width: 0; flex: 1; }
  .legend { display: flex; flex-wrap: wrap; gap: 6px 16px; color: var(--hm-muted);
    font-size: 12px; margin-bottom: 14px; }
  .legend span { display: inline-flex; gap: 6px; align-items: center; }

  /* activity */
  .table-scroll { overflow-x: auto; }
  table { border-collapse: collapse; width: 100%; font-size: 13px; }
  th { text-align: left; font-size: 11px; letter-spacing: 0.05em; text-transform: uppercase;
    color: var(--hm-muted); font-weight: 600; padding: 4px 12px 6px 0; }
  td { padding: 6px 12px 6px 0; border-top: 1px solid var(--hm-line); vertical-align: top; }
  td.time { white-space: nowrap; color: var(--hm-muted); font-variant-numeric: tabular-nums; }
  td.detail { color: var(--hm-muted); overflow-wrap: anywhere; }
  td code { font-family: ui-monospace, "Cascadia Mono", Consolas, monospace; font-size: 12px; }
  @media (prefers-reduced-motion: reduce) { .node, .edge, .edge-label { transition: none; } }
`;

/** 16388044896 -> "15.3 GB" */
function gigabytes(bytes) {
  const gb = bytes / 1024 ** 3;
  return gb >= 10 ? `${gb.toFixed(0)} GB` : `${gb.toFixed(1)} GB`;
}

/** Make an app log readable: drop colour codes, keep the last lines. */
function tidyLog(text, lines = 80) {
  return text
    .replace(/\u001b\[[0-9;]*[A-Za-z]/g, "")
    .split("\n")
    .map((line) => line.trimEnd())
    .filter((line, i, all) => line !== "" || (i > 0 && all[i - 1] !== ""))
    .slice(-lines)
    .join("\n")
    .trim();
}

/** Rough guide: will a model file of this size fit in this much GPU memory? */
function fitOf(bytes, vramGb) {
  const share = bytes / (vramGb * 1024 ** 3);
  if (share <= 0.8) return { cls: "fits", label: "fits" };
  if (share <= 0.95) return { cls: "tight", label: "tight" };
  return { cls: "toobig", label: "too big" };
}

const COLUMN_OF = { person: 0, timer: 0, rule: 1, target: 2 };
const COLUMN_TITLES = ["Who or when", "Rule", "Does this to"];
const KIND_LABEL = { person: "Person", timer: "Timer", rule: "Rule", target: "Device" };

class WarmindPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._data = null;
    this._error = null;
    this._lastJson = "";
    this._timer = null;
    this._busy = false;
    this._ticks = 0;
    // State of the "Model server" section. It is kept here, outside the DOM,
    // so the section can be redrawn without losing what you typed.
    this._ms = {
      status: null,       // last answer from warmind/server/status
      key: "",            // fingerprint of that answer, to skip needless redraws
      stale: false,       // a redraw is waiting for you to stop typing
      servers: "",        // the GPU machines text box
      serversDirty: false,
      selected: null,     // model file picked in the list
      query: "",
      results: null,      // search results
      repo: null,         // repository whose files are shown
      files: null,
      vram: Number(localStorage.getItem("warmind-vram")) || 48,
      busy: false,
      error: "",
      bars: new Map(),    // download name -> {bar, text} elements
      log: "",            // last lines of the model server app's log
      logOpen: null,      // null = decide automatically (open when there is a problem)
      logError: "",
    };

    // Fixed skeleton. Each box is refilled on its own schedule.
    this._headBox = h("div", {});
    this._pendingBox = h("div", {});
    this._serverBox = h("div", {});
    this._restBox = h("div", {});
    this._serverBox.addEventListener("focusout", () => {
      // You left a text box: do the redraw that was put off.
      setTimeout(() => {
        if (this._ms.stale && !this._typing()) this._renderServer();
      }, 0);
    });
    this.shadowRoot.append(
      h("style", {}, STYLE), this._headBox, this._pendingBox, this._serverBox, this._restBox
    );
  }

  set hass(hass) {
    const first = this._hass === null;
    this._hass = hass;
    if (first) {
      this._load();
      this._loadServer();
    }
  }

  set narrow(value) {
    this._narrow = value;
  }

  connectedCallback() {
    this._timer = setInterval(() => {
      this._ticks += 1;
      this._load();
      // The model server changes slowly: check every third tick, or every
      // tick while something is downloading.
      const downloading = (this._ms.status?.downloads || []).some((d) => d.state === "downloading");
      if (downloading || this._ticks % 3 === 0) this._loadServer();
    }, REFRESH_MS);
    this._render();
  }

  disconnectedCallback() {
    clearInterval(this._timer);
  }

  async _load() {
    if (!this._hass || this._busy) return;
    this._busy = true;
    try {
      const data = await this._hass.callWS({ type: "warmind/overview" });
      const json = JSON.stringify(data);
      if (json !== this._lastJson || this._error) {
        this._lastJson = json;
        this._data = data;
        this._error = null;
        this._render();
      }
    } catch (err) {
      this._error = (err && err.message) || "Could not load Warmind Network data.";
      this._render();
    } finally {
      this._busy = false;
    }
  }

  async _decide(type, actionId) {
    try {
      await this._hass.callWS({ type, action_id: actionId });
    } catch (err) {
      this._error = (err && err.message) || "That did not work.";
    }
    this._lastJson = "";
    await this._load();
  }

  // ---- model server ---------------------------------------------------------

  /** True while the cursor is in one of the section's text boxes. */
  _typing() {
    const active = this.shadowRoot.activeElement;
    return Boolean(active && active.tagName === "INPUT" && active.type !== "radio"
      && this._serverBox.contains(active));
  }

  async _loadServer(force = false) {
    if (!this._hass) return;
    const ms = this._ms;
    let status;
    try {
      status = await this._hass.callWS({ type: "warmind/server/status" });
    } catch (err) {
      return; // older backend or not loaded yet: leave the section as it is
    }
    const first = ms.status === null;
    ms.status = status;
    if (first) {
      ms.selected = status.app?.model || (status.files.length === 1 ? status.files[0].name : null);
    }
    if (!ms.serversDirty && status.app) ms.servers = status.app.rpc_servers.join(", ");
    // Progress numbers change constantly; leave them out of the fingerprint
    // and update the bars in place instead of redrawing everything.
    const key = JSON.stringify({ ...status, free: 0, downloads: status.downloads.map((d) => ({ ...d, done: 0 })) });
    if (force || key !== ms.key) {
      ms.key = key;
      if (!force && this._typing()) ms.stale = true;
      else this._renderServer();
    }
    for (const d of status.downloads) {
      const els = ms.bars.get(d.name);
      if (!els) continue;
      const percent = d.total ? Math.floor((d.done / d.total) * 100) : 0;
      els.bar.style.width = `${percent}%`;
      els.text.textContent = `${percent}% of ${gigabytes(d.total)}`;
    }
    // Keep the log fresh while it is on screen.
    if (status.app && this._logShown()) this._loadLog();
  }

  /** Is the log open? Unless you opened or closed it yourself, it opens by
   *  itself whenever the server is not answering. */
  _logShown() {
    const ms = this._ms;
    if (ms.logOpen !== null) return ms.logOpen;
    return Boolean(ms.status && ms.status.app && !ms.status.server.reachable);
  }

  /** Fetch the last lines of the app's log, the same way Home Assistant's own
   *  app page does. Only administrators can reach it. */
  async _loadLog() {
    const ms = this._ms;
    const app = ms.status && ms.status.app;
    if (!app || !this._hass.fetchWithAuth) return;
    let text = ms.log;
    let error = "";
    try {
      const response = await this._hass.fetchWithAuth(
        `/api/hassio/addons/${encodeURIComponent(app.slug)}/logs`,
        { headers: { Accept: "text/plain" } }
      );
      if (!response.ok) throw new Error(`Home Assistant answered ${response.status}`);
      text = tidyLog(await response.text());
    } catch (err) {
      error = `Could not read the log (${(err && err.message) || "unknown error"}). It is also under Settings → Apps → Warmind llama-server → Log.`;
    }
    if (text === ms.log && error === ms.logError) return;
    ms.log = text;
    ms.logError = error;
    // Update in place when possible, so nothing you are typing is disturbed.
    if (ms.logEl) {
      ms.logEl.textContent = error || text || "The log is empty.";
      ms.logEl.scrollTop = ms.logEl.scrollHeight;
    }
  }

  /** Run one model-server command, show any error, then refresh. */
  async _serverCall(message) {
    const ms = this._ms;
    ms.busy = true;
    ms.error = "";
    this._renderServer();
    let result = null;
    try {
      result = await this._hass.callWS(message);
    } catch (err) {
      ms.error = (err && err.message) || "That did not work.";
    }
    ms.busy = false;
    await this._loadServer(true);
    return result;
  }

  async _search() {
    const ms = this._ms;
    if (!ms.query.trim()) return;
    ms.repo = null;
    ms.files = null;
    ms.results = await this._serverCall({ type: "warmind/models/search", query: ms.query });
    this._renderServer();
  }

  async _openRepo(repo) {
    const ms = this._ms;
    ms.repo = repo;
    ms.files = await this._serverCall({ type: "warmind/models/files", repo });
    this._renderServer();
  }

  _renderServer() {
    const ms = this._ms;
    const st = ms.status;
    ms.stale = false;
    ms.bars = new Map();
    if (!st) {
      this._serverBox.replaceChildren();
      return;
    }
    const section = h("section", {},
      h("h2", {}, "Model server"),
      h("p", { class: "hint" }, "Which GPU machines to use, and which model to run on them."));

    // --- status ---
    const running = st.server.reachable;
    const loading = !running && st.server.loading;
    section.append(h("div", { class: "row" },
      h("span", { class: `pill ${running ? "good" : loading ? "warn" : "bad"}` },
        running ? `Answering: ${st.server.models.join(", ") || "model loaded"}`
          : loading ? "Loading model…" : "Not answering"),
      st.supervised && h("span", { class: "pill" },
        st.app ? `App ${st.app.version || ""} is ${st.app.state}`.replace("  ", " ") : "App not installed"),
      h("span", { class: "pill" }, `${gigabytes(st.free)} free on disk`)));
    // --- app version and update ---
    if (st.app) {
      const app = st.app;
      if (app.updating) {
        section.append(h("div", { class: "row" },
          h("span", { class: "pill warn" }, `Updating app to ${app.latest}…`),
          h("span", { class: "note" }, "The server is rebuilt for this machine. That takes several minutes; you can leave this page.")));
      } else {
        section.append(h("div", { class: "row" },
          app.update_available && h("button", {
            class: "approve", disabled: ms.busy,
            onclick: () => this._serverCall({ type: "warmind/server/update" }),
          }, `Update app to ${app.latest}`),
          h("button", {
            class: "small", disabled: ms.busy,
            onclick: async () => {
              const result = await this._serverCall({ type: "warmind/server/check_updates" });
              ms.checked = Boolean(result);
              this._renderServer();
            },
          }, "Check for app updates"),
          ms.checked && !app.update_available && h("span", { class: "note" }, "The app is up to date.")));
      }
      if (app.update_error) section.append(h("div", { class: "error", role: "alert" }, app.update_error));
    }
    if (loading) {
      section.append(h("div", { class: "note" },
        "The model is being loaded onto the GPU machines. A large model can take several minutes the first time. The log below shows progress."));
    } else if (!running && st.app && st.app.state === "started") {
      section.append(h("div", { class: "note" },
        "The app is running but the server is not answering yet. If this lasts more than a minute, the log below says why."));
    } else if (!running && st.app && (st.app.model || st.app.rpc_servers.length)) {
      section.append(h("div", { class: "note" },
        "The app is not running. If you pressed Save and start and it stopped again, the last lines of the log below say why."));
    }
    if (ms.error) section.append(h("div", { class: "error", role: "alert" }, ms.error));

    // --- log ---
    ms.logEl = null;
    if (st.app) {
      const open = this._logShown();
      const logEl = h("pre", { class: "log", tabindex: "0", "aria-label": "Model server log" },
        ms.logError || ms.log || "Loading the log…");
      ms.logEl = logEl;
      const details = h("details", { class: "logbox", open },
        h("summary", {}, "Model server log"),
        logEl,
        h("div", { class: "row" },
          h("button", { class: "small", onclick: () => this._loadLog() }, "Refresh log"),
          h("span", { class: "note" }, "The last lines the app wrote. Errors are usually at the bottom.")));
      details.addEventListener("toggle", () => {
        ms.logOpen = details.open;
        if (details.open) this._loadLog();
      });
      section.append(details);
      if (open) {
        this._loadLog();
        setTimeout(() => { logEl.scrollTop = logEl.scrollHeight; }, 0);
      }
    }

    // --- GPU machines ---
    section.append(
      h("label", { class: "field", for: "wm-servers" }, "GPU machines"),
      h("div", { class: "row" },
        h("input", {
          id: "wm-servers", class: "wide", type: "text", value: ms.servers,
          placeholder: "192.168.1.21, 192.168.1.22", autocomplete: "off", spellcheck: "false",
          oninput: (e) => { ms.servers = e.target.value; ms.serversDirty = true; },
        })),
      h("div", { class: "note" },
        "The address of each machine running ggml-rpc-server, separated by commas. Add :port if it is not 50052."));

    // --- models on disk ---
    section.append(h("div", { class: "field" }, "Models on this machine"));
    if (st.files.length) {
      section.append(h("div", { class: "list" }, st.files.map((f) => {
        const inUse = st.app && st.app.model === f.name && st.app.state === "started";
        return h("label", { class: `item ${f.partial ? "dim" : ""}` },
          h("input", {
            type: "radio", name: "wm-model", checked: ms.selected === f.name, disabled: f.partial,
            onchange: () => { ms.selected = f.name; },
          }),
          h("span", { class: "grow" }, f.name),
          f.partial && h("span", { class: "chip" }, "partly downloaded"),
          inUse && h("span", { class: "chip control" }, "in use"),
          h("span", { class: "num" }, gigabytes(f.size)),
          h("button", {
            class: "small", disabled: ms.busy || inUse,
            title: inUse ? "This model is loaded. Press Stop server, or switch to another model, before deleting it." : "",
            onclick: (e) => {
              e.preventDefault();
              if (confirm(`Delete ${f.name}? This cannot be undone.`)) {
                if (ms.selected === f.name) ms.selected = null;
                this._serverCall({ type: "warmind/models/delete", name: f.name });
              }
            },
          }, "Delete"));
      })));
    } else {
      section.append(h("div", { class: "empty" }, "No models yet. Find one below."));
    }

    // --- downloads in progress ---
    for (const d of st.downloads) {
      if (d.state === "downloading") {
        const bar = h("div", {});
        const text = h("span", { class: "num" }, "");
        ms.bars.set(d.name, { bar, text });
        section.append(h("div", { class: "row" },
          h("span", {}, `Downloading ${d.name}`),
          h("div", { class: "progress" }, bar), text,
          h("button", { class: "small", onclick: () => this._serverCall({ type: "warmind/models/cancel", name: d.name }) }, "Cancel")));
      } else if (d.state === "error") {
        section.append(h("div", { class: "error" }, `${d.name}: ${d.error}`));
      }
    }

    // --- save ---
    section.append(h("div", { class: "row" },
      h("button", {
        class: "approve", disabled: ms.busy || !st.app,
        onclick: () => {
          ms.serversDirty = false;
          this._serverCall({
            type: "warmind/server/apply",
            rpc_servers: ms.servers.split(",").map((s) => s.trim()).filter(Boolean),
            model: ms.selected || "",
          });
        },
      }, st.app && st.app.state === "started" ? "Save and restart" : "Save and start"),
      st.app && st.app.state === "started" && h("button", {
        disabled: ms.busy,
        title: "Unloads the model and frees the memory on the GPU machines",
        onclick: () => {
          if (confirm("Stop the model server? The assistant will not answer until you start it again.")) {
            this._serverCall({ type: "warmind/server/stop" });
          }
        },
      }, "Stop server"),
      !st.app && h("span", { class: "note" }, st.supervised
        ? "Install the Warmind llama-server app to control it from here."
        : `Not on Home Assistant OS: start llama-server yourself. Models are saved in ${st.models_dir}.`)));

    // --- find a model ---
    section.append(h("div", { class: "field" }, "Find a model on Hugging Face"));
    if (!st.downloads_allowed) {
      section.append(h("div", { class: "note" }, "Model downloads are switched off in the Warmind Network options."));
    } else {
      const searchBox = h("input", {
        id: "wm-search", class: "wide", type: "search", value: ms.query,
        placeholder: "For example: qwen instruct", autocomplete: "off", "aria-label": "Search Hugging Face",
        oninput: (e) => { ms.query = e.target.value; },
        onkeydown: (e) => { if (e.key === "Enter") this._search(); },
      });
      section.append(h("div", { class: "row" },
        searchBox,
        h("button", { disabled: ms.busy, onclick: () => this._search() }, "Search"),
        h("label", { class: "num", for: "wm-vram" }, "GPU memory (GB)"),
        h("input", {
          id: "wm-vram", type: "number", min: "4", max: "1024", value: String(ms.vram), style: "width: 5.5em",
          onchange: (e) => {
            ms.vram = Math.max(4, Number(e.target.value) || 48);
            localStorage.setItem("warmind-vram", String(ms.vram));
            this._renderServer();
          },
        })));

      if (ms.files && ms.repo) {
        const have = new Set(st.files.filter((f) => !f.partial).map((f) => f.name));
        const active = new Set(st.downloads.filter((d) => d.state === "downloading").map((d) => d.name));
        section.append(
          h("div", { class: "row" },
            h("button", { class: "small", onclick: () => { ms.repo = null; ms.files = null; this._renderServer(); } }, "← Back to results"),
            h("strong", {}, ms.repo)),
          ms.files.files.length
            ? h("div", { class: "list" }, ms.files.files.map((f) => {
                const fit = fitOf(f.size, ms.vram);
                return h("div", { class: "item" },
                  h("span", { class: "grow" }, f.name),
                  f.quant && h("span", { class: "pill" }, f.quant),
                  h("span", { class: `chip ${fit.cls}` }, fit.label),
                  h("span", { class: "num" }, gigabytes(f.size)),
                  h("button", {
                    class: "small", disabled: ms.busy || have.has(f.name) || active.has(f.name),
                    onclick: () => this._serverCall({ type: "warmind/models/download", repo: ms.repo, path: f.path }),
                  }, have.has(f.name) ? "Downloaded" : active.has(f.name) ? "Downloading" : "Download"));
              }))
            : h("div", { class: "empty" }, "No single-file models in this repository."),
          h("div", { class: "note" },
            "“Fits” compares the file size with the GPU memory you entered, leaving room for the conversation. It is a guide, not a guarantee."
            + (ms.files.skipped ? ` ${ms.files.skipped} file(s) hidden: vision add-ons and models split across several files are not supported yet.` : "")));
      } else if (ms.results) {
        section.append(ms.results.length
          ? h("div", { class: "list" }, ms.results.map((r) =>
              h("div", {
                class: "item pick", role: "button", tabindex: "0",
                onclick: () => this._openRepo(r.repo),
                onkeydown: (e) => { if (e.key === "Enter") this._openRepo(r.repo); },
              },
                h("span", { class: "grow" }, r.repo),
                h("span", { class: "num" }, `${r.downloads.toLocaleString()} downloads`))))
          : h("div", { class: "empty" }, "Nothing found. Try fewer words."));
      }
      section.append(h("div", { class: "note" },
        "Searching and downloading contact huggingface.co. Nothing else in Warmind Network uses the internet. Only download models from publishers you trust."));
    }
    this._serverBox.replaceChildren(section);
  }

  _render() {
    const header = h("header", {});
    if (this._narrow && customElements.get("ha-menu-button")) {
      const menu = document.createElement("ha-menu-button");
      menu.hass = this._hass;
      menu.narrow = true;
      header.append(menu);
    }
    header.append(h("h1", {}, "Warmind Network"));
    if (this._data) {
      header.append(
        h("span", { class: "pill" }, this._data.server.url),
        h("span", { class: "pill" }, `model: ${this._data.server.model}`)
      );
    }
    this._headBox.replaceChildren(header);
    if (this._error) this._headBox.append(h("section", {}, h("div", { class: "error" }, this._error)));

    if (!this._data) {
      this._pendingBox.replaceChildren();
      this._restBox.replaceChildren(
        ...(this._error ? [] : [h("section", {}, h("div", { class: "empty" }, "Loading…"))])
      );
      return;
    }
    this._pendingBox.replaceChildren(
      ...(this._data.pending.length ? [this._renderPending(this._data.pending)] : [])
    );
    this._restBox.replaceChildren(
      this._renderGraph(this._data.graph),
      this._renderModules(this._data.modules),
      this._renderAudit(this._data.audit)
    );
  }

  _renderPending(pending) {
    return h(
      "section",
      { class: "attention" },
      h("h2", {}, "Waiting for your approval"),
      h("p", { class: "hint" },
        "The assistant asked for these. Nothing happens until you approve. Requests expire on their own."),
      pending.map((item) =>
        h("div", { class: "pending" },
          h("div", { class: "what" },
            h("div", { class: "summary" }, item.summary),
            h("div", { class: "meta" },
              h("span", { class: `chip ${item.risk}` }, item.risk),
              ` asked via ${item.source} · expires in ${item.expires_in}s`),
            h("pre", {}, `${item.tool}\n${JSON.stringify(item.args, null, 2)}`)
          ),
          h("div", { class: "buttons" },
            h("button", { class: "approve", onclick: () => this._decide("warmind/approve", item.id) }, "Approve"),
            h("button", { onclick: () => this._decide("warmind/reject", item.id) }, "Reject")
          )
        )
      )
    );
  }

  _renderGraph(graph) {
    const section = h("section", {},
      h("h2", {}, "What triggers what"),
      h("p", { class: "hint" },
        "Left to right: a person a camera recognised or a timer, the rule it matches, and the devices that rule acts on. Hover a box to trace its connections.")
    );
    const nodes = graph.nodes.filter((n) => n.kind in COLUMN_OF);
    if (!nodes.length) {
      section.append(h("div", { class: "empty" },
        "No rules or timers yet. Try asking the assistant: “When the porch camera sees Anna, turn on the hallway light.”"));
      return section;
    }

    // --- layout: three columns, ordered to keep lines from crossing ---
    const byId = new Map(nodes.map((n) => [n.id, n]));
    const edges = graph.edges.filter((e) => byId.has(e.source) && byId.has(e.target));
    const columns = [[], [], []];
    for (const node of nodes) columns[COLUMN_OF[node.kind]].push(node);
    const row = new Map();
    columns[0].forEach((n, i) => row.set(n.id, i));
    for (const col of [1, 2]) {
      const weight = (n) => {
        const sources = edges.filter((e) => e.target === n.id && row.has(e.source));
        if (!sources.length) return Number.MAX_SAFE_INTEGER;
        return sources.reduce((sum, e) => sum + row.get(e.source), 0) / sources.length;
      };
      const weights = new Map(columns[col].map((n) => [n.id, weight(n)]));
      columns[col].sort((a, b) => weights.get(a.id) - weights.get(b.id));
      columns[col].forEach((n, i) => row.set(n.id, i));
    }

    const W = 960, BOX_W = 210, BOX_H = 46, GAP = 16, TOP = 34;
    const colX = [10, (W - BOX_W) / 2, W - BOX_W - 10];
    const rows = Math.max(...columns.map((c) => c.length));
    const H = TOP + rows * (BOX_H + GAP) + 6;
    const pos = new Map();
    columns.forEach((col, c) => {
      // centre shorter columns vertically
      const offset = ((rows - col.length) * (BOX_H + GAP)) / 2;
      col.forEach((n, i) => pos.set(n.id, { x: colX[c], y: TOP + offset + i * (BOX_H + GAP) }));
    });

    const svg = s("svg", { class: "graph", viewBox: `0 0 ${W} ${H}`, role: "img",
      "aria-label": "Graph of triggers, rules and devices" });
    COLUMN_TITLES.forEach((title, c) =>
      svg.append(s("text", { class: "col-title", x: colX[c], y: 16 }, title)));

    const edgeEls = [];
    for (const edge of edges) {
      const a = pos.get(edge.source), b = pos.get(edge.target);
      const x1 = a.x + BOX_W, y1 = a.y + BOX_H / 2, x2 = b.x, y2 = b.y + BOX_H / 2;
      const mid = (x1 + x2) / 2;
      const path = s("path", { class: "edge", d: `M${x1},${y1} C${mid},${y1} ${mid},${y2} ${x2},${y2}` });
      svg.append(path);
      edgeEls.push({ edge, els: [path] });
    }
    // Labels go on top of all lines, one per (device, action).
    const labelled = new Map();
    edgeEls.forEach((record) => {
      const { edge } = record;
      if (!edge.label) return;
      const key = `${edge.target}|${edge.label}`;
      if (!labelled.has(key)) {
        const b = pos.get(edge.target);
        const label = s("text", { class: "edge-label", x: b.x - 8, y: b.y + BOX_H / 2 - 6, "text-anchor": "end" }, edge.label);
        svg.append(label);
        labelled.set(key, label);
      }
      record.els.push(labelled.get(key));
    });

    const nodeEls = new Map();
    for (const node of nodes) {
      const p = pos.get(node.id);
      const g = s("g", { class: `node ${node.kind}`, transform: `translate(${p.x},${p.y})`, tabindex: "0" });
      g.append(s("title", {}, `${node.label}${node.detail ? " — " + node.detail : ""}`));
      g.append(s("rect", { width: BOX_W, height: BOX_H, rx: 8 }));
      g.append(s("rect", { class: "bar", width: 5, height: BOX_H - 12, x: 6, y: 6, rx: 2.5 }));
      g.append(s("text", { class: "kind", x: 20, y: 17 }, KIND_LABEL[node.kind]));
      const label = node.label.length > 26 ? node.label.slice(0, 25) + "…" : node.label;
      g.append(s("text", { x: 20, y: 35 }, label));
      svg.append(g);
      nodeEls.set(node.id, g);

      const focus = () => {
        // everything reachable from this node, upstream and downstream
        const lit = new Set([node.id]);
        const walk = (id, from, to) => {
          for (const e of edges) if (e[from] === id && !lit.has(e[to])) { lit.add(e[to]); walk(e[to], from, to); }
        };
        walk(node.id, "source", "target");
        walk(node.id, "target", "source");
        svg.classList.add("focus");
        nodeEls.forEach((el, id) => el.classList.toggle("lit", lit.has(id)));
        edgeEls.forEach(({ els }) => els.forEach((el) => el.classList.remove("lit")));
        edgeEls.forEach(({ edge, els }) => {
          if (lit.has(edge.source) && lit.has(edge.target)) els.forEach((el) => el.classList.add("lit"));
        });
      };
      const blur = () => svg.classList.remove("focus");
      g.addEventListener("mouseenter", focus);
      g.addEventListener("mouseleave", blur);
      g.addEventListener("focus", focus);
      g.addEventListener("blur", blur);
    }
    section.append(h("div", { class: "graph-scroll" }, svg));
    return section;
  }

  _renderModules(modules) {
    const chip = (risk) => h("span", { class: `chip ${risk}` }, risk);
    return h("section", {},
      h("h2", {}, "Modules and tools"),
      h("p", { class: "hint" }, "Everything the assistant is able to call, and how each call is treated."),
      h("div", { class: "legend" },
        h("span", {}, chip("read"), "looks only"),
        h("span", {}, chip("control"), "everyday actions"),
        h("span", {}, chip("sensitive"), "needs your approval"),
        h("span", {}, chip("admin"), "changes rules, needs your approval")),
      h("div", { class: "modules" },
        modules.map((m) =>
          h("div", { class: `module ${m.enabled ? "" : "off"}` },
            h("div", { class: "title" },
              h("strong", {}, m.name),
              h("span", { class: "pill" }, m.enabled ? "enabled" : "disabled")),
            h("div", { class: "desc" }, m.description),
            m.tools.map((t) =>
              h("div", { class: "tool", title: t.description }, h("code", {}, t.name), chip(t.risk)))
          )
        )
      )
    );
  }

  _renderAudit(audit) {
    const section = h("section", {},
      h("h2", {}, "Recent activity"),
      h("p", { class: "hint" },
        "Every tool call, including the ones that were refused. The full log is in warmind_audit.jsonl in your config folder."));
    if (!audit.length) {
      section.append(h("div", { class: "empty" }, "Nothing yet."));
      return section;
    }
    const time = (iso) => {
      const d = new Date(iso);
      return isNaN(d) ? iso : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    };
    section.append(
      h("div", { class: "table-scroll" },
        h("table", {},
          h("thead", {}, h("tr", {}, ["Time", "Result", "Tool", "From", "Detail"].map((c) => h("th", {}, c)))),
          h("tbody", {},
            audit.map((a) =>
              h("tr", {},
                h("td", { class: "time" }, time(a.time)),
                h("td", {}, h("span", { class: `chip ${a.outcome}` }, a.outcome.replace("_", " "))),
                h("td", {}, h("code", {}, a.tool)),
                h("td", {}, a.label || a.source),
                h("td", { class: "detail" }, a.detail || JSON.stringify(a.args))
              )
            )
          )
        )
      )
    );
    return section;
  }
}

if (!customElements.get("warmind-panel")) {
  customElements.define("warmind-panel", WarmindPanel);
}
