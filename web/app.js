"use strict";

const D = [0, 10, 30, 60, 300, 600];
const L = ["0s", "10s", "30s", "60s", "300s", "600s"];
const NS = "http://www.w3.org/2000/svg";
const COL = { pos: "#5BD68C", neg: "#FF6B5E", am: "#F2A93B" };
const LINE = "#EDE5D3";
const motionOff = () =>
  Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
const SAMPLE_ORDER = { sniper: 0, smart1: 1, smart2: 2, bot: 3 };
const COSTS = [0, 0.5, 1, 2];
const STAMP_RANK = { COPYABLE: 0, MARGINAL: 1, UNCOPYABLE: 2 };

const state = {
  health: null,
  demo: false,
  samples: [],
  analysis: null,
  currentSample: null,
  currentKey: null,
  view: "scan",
  cost: 0,
  raw: D.map(() => null),
  coverage: 0,
  commonTrades: 0,
  analyzedTrades: 0,
  served: null,
  archetype: null,
  markDriven: false,
  compare: null,
  scanReplay: false,
  deeper: false,
  token: {
    query: "",
    data: null,
    timer: null,
    tries: 0,
    error: null,
    notice: null,
    tick: null,
    scanSeq: 0,
    elapsedBase: null,
    elapsedAt: 0,
    suggest: { items: [], index: -1, timer: null, seq: 0 },
  },
  paper: { cap: 1000, delay: 30 },
  analysisNote: "",
  hover: 2,
  hx: null,
  st: { v: D.map(() => null), f: 0, c: 0 },
  bound: 5.2,
  curveEpoch: 0,
  renderedEpoch: 0,
  raf: null,
  requestSeq: 0,
  loading: false,
  scan: null,
  scanSort: { key: "_p30", dir: "desc" },
  scanTimer: null,
  scanTries: 0,
};

const activeScans = { wallet: null, token: null, market: null };

function abortError() {
  const error = new Error("Scan canceled");
  error.code = "canceled";
  return error;
}

function isCancelError(error, signal) {
  return Boolean(signal?.aborted) || error?.name === "AbortError" || error?.code === "canceled";
}

function sleepAbortable(ms, signal) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(abortError());
      return;
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      reject(abortError());
    };
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

function cancelActiveScan() {
  let canceled = false;
  if (activeScans.wallet && cancelWalletScan()) canceled = true;
  if (activeScans.token && cancelTokenScan()) canceled = true;
  if (activeScans.market && cancelMarketScan()) canceled = true;
  return canceled;
}

const $ = (selector) => document.querySelector(selector);
const el = (tag, attrs, parent) => {
  const node = document.createElementNS(NS, tag);
  for (const key in attrs) node.setAttribute(key, attrs[key]);
  if (parent) parent.appendChild(node);
  return node;
};
const numberOrNull = (value) => {
  if (value == null || value === "") return null;
  const number = Number(value);
  return Number.isNaN(number) ? null : number;
};
const fp = (value) =>
  value == null
    ? "—"
    : `${value > 0 ? "+" : value < 0 ? "−" : ""}${Math.abs(value).toFixed(2)}%`;
const fpp = (value) =>
  value == null
    ? "—"
    : `${value > 0 ? "+" : value < 0 ? "−" : ""}${Math.abs(value).toFixed(2)} pp`;
const bigNumHtml = (text) =>
  String(text).replace(/-/g, "−").replace(/\./g, '<span class="num-dot">.</span>');
const cls = (value) => (value >= 0 ? "pos" : "neg");
function verdictLabel(key, p0) {
  if (p0 != null && p0 <= 0) return "NO EDGE";
  if (key === "UNCOPYABLE") return "UNPROFITABLE";
  if (key === "NOEDGE") return "NO EDGE";
  return key;
}
function verdictClass(key, p0) {
  if (p0 != null && p0 <= 0) return "noedge";
  if (key === "UNCOPYABLE") return "unprofitable";
  if (key === "NOEDGE") return "noedge";
  return String(key || "").toLowerCase();
}
// A value inside the fidelity band is indistinguishable from zero.
const inBand = (value, fidelity) =>
  value != null && fidelity != null && Math.abs(value) <= fidelity + 0.05;
const dc = (value) => (inBand(value, state.st.f) ? "am" : value == null ? "" : cls(value));
const esc = (value) =>
  String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const compactHero = () => window.AfterglowHero?.collapse();
const clamp = (value, low, high) => Math.max(low, Math.min(high, value));
const median = (values) => {
  const sorted = values.filter((value) => value != null && !Number.isNaN(value)).sort((a, b) => a - b);
  if (!sorted.length) return null;
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
};

function shortAddr(value) {
  const text = String(value || "");
  return text.length <= 10 ? text : `${text.slice(0, 4)}…${text.slice(-4)}`;
}

function formatSpan(first, last) {
  if (first == null || last == null) return "—";
  const total = Math.max(0, Math.round(last - first));
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const minutes = Math.round((total % 3600) / 60);
  if (days) return `${days}d ${hours}h`;
  if (hours) return `${hours}h ${minutes}m`;
  return `${minutes}m`;
}

const UTC_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function shortDate(iso) {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return String(iso);
  const hh = String(date.getUTCHours()).padStart(2, "0");
  const mm = String(date.getUTCMinutes()).padStart(2, "0");
  return `${UTC_MONTHS[date.getUTCMonth()]} ${date.getUTCDate()} ${hh}:${mm} UTC`;
}

function formatSeconds(seconds) {
  if (seconds == null) return "—";
  if (seconds < 10) {
    const text = seconds.toFixed(1).replace(/\.0$/, "");
    return `${text}s`;
  }
  if (seconds < 60) return `${Math.round(seconds)}s`;
  const minutes = Math.floor(Math.round(seconds) / 60);
  const rest = Math.round(seconds) % 60;
  return rest ? `${minutes}m ${rest}s` : `${minutes}m`;
}

async function fetchJson(url, options) {
  const response = await fetch(url, options);
  let data = {};
  try {
    data = await response.json();
  } catch (error) {
    data = {};
  }
  if (!response.ok) {
    const failure = new Error(data?.error?.message || `HTTP ${response.status}`);
    failure.data = data;
    failure.status = response.status;
    throw failure;
  }
  return data;
}

/* ------------------------------------------------------------------ model */

function sampleMeta(item) {
  const label = String(item.label || "");
  const kindKey =
    item.kind === "sniper"
      ? "sniper"
      : item.kind === "bot"
        ? "bot"
        : label.includes("#1")
          ? "smart1"
          : label.includes("#2")
            ? "smart2"
            : "sample";
  const base =
    kindKey === "sniper"
      ? item.role === "hero"
        ? "Sniper"
        : "Sniper (ref)"
      : kindKey === "smart1"
        ? "Smart #1"
        : kindKey === "smart2"
          ? "Smart #2"
          : kindKey === "bot"
            ? "Bot"
            : label || "Sample";
  const name = item.role === "hero" ? `Hero · ${base}` : item.role === "survivor" ? `Survivor · ${base}` : base;
  return {
    ...item,
    key: `${kindKey}-${String(item.wallet).slice(0, 4)}`,
    kindKey,
    base,
    name,
    short: shortAddr(item.wallet),
    p0: numberOrNull(item.return_0s_pct),
    p30: numberOrNull(item.return_30s_pct),
    p600: numberOrNull(item.return_600s_pct),
    fidelity: numberOrNull(item.fidelity_pct),
    outlierShare: numberOrNull(item.outlier_share),
    archetype: item.archetype || "",
    archetypeKey: item.archetype_key || "UNKNOWN",
    archetypeReason: item.archetype_reason || "",
  };
}

function sortSamples(samples) {
  const role = { hero: 0, survivor: 1, other: 2 };
  return [...samples].sort((a, b) => {
    const ra = role[a.role] ?? 2;
    const rb = role[b.role] ?? 2;
    if (ra !== rb) return ra - rb;
    const ka = SAMPLE_ORDER[a.kindKey] ?? 9;
    const kb = SAMPLE_ORDER[b.kindKey] ?? 9;
    if (ka !== kb) return ka - kb;
    return String(a.name).localeCompare(String(b.name));
  });
}

/* --------------------------------------------------------- cost & verdict */

const net = (value) => (value == null ? null : value - state.cost);
const effective = () => state.raw.map(net);

const isCopyable = (stamp) =>
  (typeof stamp === "string" ? stamp : stamp?.key) === "COPYABLE";

function stampInfo(p0, p30, fidelity, coverage) {
  if (p0 == null || p30 == null) return { key: "UNRATED", why: "Not enough priced trades" };
  const band = Number(fidelity) || 0;
  if (p0 <= 0 || p30 <= 0) {
    return {
      key: "UNCOPYABLE",
      why: p0 <= 0 ? "No edge at 0s" : "Negative at 30s",
    };
  }
  if (Math.abs(p30) <= band + 0.05) {
    return { key: "MARGINAL", why: "30s edge is inside the fidelity band" };
  }
  if (coverage < 60) {
    return { key: "MARGINAL", why: "Thin common-set coverage" };
  }
  if (p30 < p0 * 0.5) {
    return { key: "MARGINAL", why: "Loses half its edge by 30s" };
  }
  return { key: "COPYABLE", why: "Keeps a measurable edge at 30s" };
}

function breakevenFor(values, delays = D) {
  const points = [];
  values.forEach((value, index) => {
    if (value != null) points.push({ t: delays[index], v: value });
  });
  points.sort((a, b) => a.t - b.t);
  if (!points.length) return { seconds: null, kind: "unknown", label: "—", short: "—" };
  if (points[0].v <= 0) return { seconds: null, kind: "negative_at_zero", label: "Negative at 0s", short: "0s" };
  for (let i = 1; i < points.length; i += 1) {
    const a = points[i - 1];
    const b = points[i];
    if (b.v <= 0 && a.v > 0) {
      const span = a.v - b.v;
      const seconds = span ? a.t + (a.v / span) * (b.t - a.t) : a.t;
      return {
        seconds,
        kind: "dies",
        label: `Edge dies at ${formatSeconds(seconds)}`,
        short: formatSeconds(seconds),
      };
    }
  }
  const last = points[points.length - 1];
  if (points.every((point) => point.v > 0)) {
    return { seconds: null, kind: "survives", label: `Survives >${last.t}s`, short: `>${last.t}s` };
  }
  return { seconds: null, kind: "unknown", label: "—", short: "—" };
}

function tokenSymbol(value) {
  const text = String(value || "").trim();
  if (!text) return "";
  const base = text.split("/")[0].trim();
  if (!base) return "";
  if (base.length > 22) return `$${base.slice(0, 4)}…`;
  return base.startsWith("$") ? base : `$${base}`;
}

function money(value) {
  if (value == null) return "—";
  const sign = value < 0 ? "−" : value > 0 ? "+" : "";
  return `${sign}$${Math.abs(Math.round(value)).toLocaleString("en-US")}`;
}

function rowForDelay(delay) {
  return (state.analysis?.results || []).find((row) => Number(row.delay) === Number(delay)) || null;
}

function fillReserve(fill) {
  const direct = Number(fill?.reserve_usd || 0);
  if (direct > 0) return [direct, "reserve"];
  const impact = Number(fill?.impact || 0);
  const size = Number(fill?.size_usd || 0);
  if (impact > 0 && size > 0) {
    const reserve = fill.side === "sell" ? size / impact - size : size / impact;
    if (reserve > 0) return [reserve, "derived"];
  }
  return [0, "unavailable"];
}

function syncUrl(view) {
  if (!history.replaceState) return;
  const url = new URL(location.href);
  url.hash = "";
  if (view === "scan") {
    url.searchParams.set("view", "scan");
    url.searchParams.delete("wallet");
    url.searchParams.delete("q");
  } else if (view === "token") {
    url.searchParams.set("view", "token");
    if (state.token.query) url.searchParams.set("q", state.token.query);
    else url.searchParams.delete("q");
    url.searchParams.delete("wallet");
  } else if (view === "methodology") {
    url.searchParams.set("view", "methodology");
    url.searchParams.delete("q");
    url.searchParams.delete("wallet");
  } else {
    url.searchParams.delete("view");
    url.searchParams.delete("q");
    if (state.analysis?.wallet) url.searchParams.set("wallet", state.analysis.wallet);
    else url.searchParams.delete("wallet");
  }
  history.replaceState(null, "", url);
}

function setScanStatus() {
  const scan = state.scan;
  const live = $("#live");
  const text = $("#livetext");
  if (!scan) {
    setStatus({ cached: false });
    return;
  }
  if (scan.source === "benchmarks") {
    live.classList.add("demo");
    text.textContent = "Cached · benchmark set";
    live.title = "Bundled benchmarks, not a live market scan.";
    return;
  }
  if (scan.updated_at) {
    setStatus({ cached: true, as_of: scan.updated_at });
    return;
  }
  if (scan.progress?.scanning) {
    live.classList.remove("demo");
    text.textContent = "Live scan";
    live.title = "A live Market Scan is building.";
    return;
  }
  setStatus({ cached: false });
}

const SCAN_ENTRY_BASIS = "Entry prices from 1-second CoinGecko on-chain pool candles · 0.3% fee + price impact modeled";
function cleanScanNote(text) {
  return String(text || "").replace(/:\s*$/, "");
}
function scanNote() {
  const scan = state.scan;
  if (!scan) return cleanScanNote("Market Scan · loading…");
  if (!scan.ready) {
    const progress = scan.progress || {};
    return cleanScanNote(`Market Scan · scanning ${progress.done || 0}/${progress.total || "…"}…`);
  }
  const scanned = (scan.wallets || []).length;
  const judged = scan.aggregate?.total || 0;
  if (scan.source === "benchmarks") {
    return cleanScanNote(`Market Scan · bundled benchmark set · ${judged} judged · ${SCAN_ENTRY_BASIS}`);
  }
  const pools = (scan.pools_scanned || []).length;
  if (scan.pinned) {
    return cleanScanNote(`Market Scan · snapshot ${shortDate(scan.updated_at)} · ${pools} pools · ${scanned} scanned / ${judged} judged · ${SCAN_ENTRY_BASIS}`);
  }
  return cleanScanNote(`Market Scan · ${pools} pools · ${scanned} scanned / ${judged} judged${scan.updated_at ? ` · cached ${shortDate(scan.updated_at)}` : ""} · ${SCAN_ENTRY_BASIS}`);
}

function archetypeFor(result) {
  const byDelay = new Map((result.results || []).map((row) => [Number(row.delay), row]));
  const value = (delay) => {
    const row = byDelay.get(delay);
    return row && row.total_pct != null ? Number(row.total_pct) : null;
  };
  const p0 = value(0);
  const p30 = value(30);
  const p600 = value(600);
  const half = result.half_life_s ?? result.half_life_robust_s;
  const botLike = Boolean(result.bot?.is_bot_like);
  if (p0 == null) return { key: "UNKNOWN", label: "Unrated", reason: "Not enough priced trades." };
  if (p0 <= 0) return { key: "NEGATIVE_EDGE", label: "Negative Edge", reason: `Negative at 0s (${p0.toFixed(2)}%).` };
  const decay = p30 != null ? (p0 - p30) / p0 : null;
  const survives = p30 != null && p30 > 0 && p600 != null && p600 > 0;
  if (survives && (half == null || half > 60) && (decay == null || decay <= 0.5)) {
    return { key: "CONVICTION_SWING", label: "Conviction Swing", reason: `30s ${p30.toFixed(1)}% and 600s ${p600.toFixed(1)}%; edge survives.` };
  }
  if ((half != null && half <= 60) || (p30 != null && p30 <= 0) || (decay != null && decay >= 0.6) || (botLike && decay != null && decay >= 0.3)) {
    return { key: "MEV_SNIPER", label: "MEV / Sniper", reason: half != null ? `Half-life ${half.toFixed(1)}s.` : "Rapid collapse after 0s." };
  }
  return { key: "MOMENTUM_SCALPER", label: "Momentum Scalper", reason: `Positive at 0s, decays to ${p30 != null ? p30.toFixed(1) + "%" : "—"} by 30s.` };
}

function isMarkDriven(result) {
  const share = Number(result?.outlier?.share);
  if (Number.isFinite(share) && share > 0.5) return true;
  const trades = Number(result?.trades?.analyzed ?? result?.trades_analyzed ?? 0);
  return trades > 0 && trades < 5;
}

function renderCaveat() {
  const p0 = effective()[0];
  const noEdge = p0 != null && p0 <= 0;
  const node = $("#caveat");
  if (node) node.hidden = noEdge || !state.markDriven;
  const arch = $("#arch");
  if (arch) arch.hidden = noEdge;
}

function renderArchetype() {
  const node = $("#arch");
  const arch = state.archetype;
  if (!arch || arch.key === "UNKNOWN") {
    node.textContent = "Unrated";
    node.className = "archetype unrated";
    node.title = arch?.reason || "No archetype for this wallet.";
    return;
  }
  node.textContent = arch.label;
  node.className = `archetype ${arch.key.toLowerCase()}`;
  node.title = arch.reason;
}

const UNRATED_MESSAGE =
  "Not enough priced swaps in the last 30 days to judge — try a more active wallet.";
const LOAD_STAGES = [
  { key: "trades", label: "Fetching trades…" },
  { key: "pools", label: "Resolving pools…" },
  { key: "candles", label: "Pricing 1s candles…" },
  { key: "replay", label: "Replaying copied trades…" },
];

function exampleSample() {
  return (
    state.samples.find((sample) => sample.role === "survivor") ||
    state.samples.find((sample) => sample.role === "hero") ||
    state.samples[0] ||
    null
  );
}

function fallbackVerdict(p0, p30, fidelity) {
  if (p0 == null || p30 == null) return UNRATED_MESSAGE;
  if (inBand(p0, fidelity)) {
    return p30 < 0
      ? "No measurable edge at 0s; negative by 30s."
      : "No measurable edge at 0s; still not negative at 30s.";
  }
  if (p0 <= 0 && p30 <= 0) return "Copying this wallet is unprofitable even at 0s.";
  if (p0 > 0 && p30 < 0) return "Copying this wallet 30s late turns its edge negative.";
  if (p0 <= 0 && p30 > 0) return "Unprofitable at 0s but positive at 30s; inspect the common set.";
  if (p30 <= p0 * 0.5) return "Still profitable at 30s delay, but loses half its edge or more.";
  if (p30 < p0 * 0.9) return "Still profitable at 30s delay, but loses part of its edge.";
  return "Still profitable at 30s delay, with most of its edge intact.";
}

/* ------------------------------------------------------------------ data */

async function startAnalysis(wallet, onProgress, signal) {
  const accepted = await fetchJson("/api/analyze", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ wallet }),
    signal,
  });
  if (!accepted.status_url) {
    throw new Error(accepted?.error?.message || "Analysis failed.");
  }
  let job = await fetchJson(accepted.status_url, { signal });
  const report = (current) => {
    if (!onProgress || !current) return;
    if (current.status === "queued" || current.status === "running") onProgress(current);
  };
  report(job);
  const started = Date.now();
  while (job.status === "queued" || job.status === "running") {
    if (signal?.aborted) throw abortError();
    if (Date.now() - started > 10 * 60 * 1000) {
      throw new Error("Analysis timed out.");
    }
    await sleepAbortable(650, signal);
    job = await fetchJson(accepted.status_url, { signal });
    report(job);
  }
  if (job.status === "error") {
    const failure = new Error(job?.error?.message || "Analysis failed.");
    failure.code = job?.error?.code;
    throw failure;
  }
  return job.result;
}

function setNote(text, tone = "") {
  const note = $("#note");
  note.textContent = text || "";
  note.className = `note mono ${tone}`.trim();
}

function setStatus(served) {
  const live = $("#live");
  const text = $("#livetext");
  if (served && served.sample) {
    live.classList.add("demo");
    const scanAt = state.scan?.updated_at;
    text.textContent = scanAt ? `Sample · scan ${shortDate(scanAt)}` : "Benchmark sample";
    live.title = scanAt
      ? `Bundled benchmark sample, not a live replay. Market scan updated ${shortDate(scanAt)}.`
      : "Bundled benchmark sample, not a live replay.";
    return;
  }
  const cached = Boolean(served && served.cached);
  live.classList.toggle("demo", cached);
  text.textContent = cached ? `Cached · ${shortDate(served.as_of)}` : "Live";
  live.title = cached
    ? `Served from the warm cache; analyzed ${served.as_of ? shortDate(served.as_of) : "earlier"}`
    : "Fresh live analysis";
}

function setActive(key) {
  state.currentKey = key;
  document.querySelectorAll("#seg button").forEach((button) => {
    button.classList.toggle("on", button.dataset.key === key);
  });
  document.querySelectorAll("#rows .row").forEach((row) => {
    row.classList.toggle("on", row.dataset.key === key);
  });
  moveHl();
}

function applyAnalysis(result, sample) {
  state.analysis = result;
  const matched =
    sample || state.samples.find((item) => item.wallet === result.wallet) || null;
  state.currentSample = matched;
  state.currentLabel =
    result.demo?.label || matched?.base || shortAddr(result.wallet);
  setActive(matched ? matched.key : null);

  const byDelay = new Map((result.results || []).map((row) => [row.delay, row]));
  state.raw = D.map((delay) => {
    const row = byDelay.get(delay);
    return row && row.total_pct != null ? Number(row.total_pct) : null;
  });
  state.st.f = numberOrNull(result.fidelity?.median_error_pct) ?? 0;
  state.analyzedTrades = Number(result.trades?.analyzed || 0);
  state.commonTrades = Number(result.common?.trades || 0);
  state.coverage = state.analyzedTrades ? (state.commonTrades / state.analyzedTrades) * 100 : 0;
  state.served = result.served
    ? { ...result.served, sample: result.served.source === "sample" }
    : {
        kind: result.demo?.enabled ? "cached" : "live",
        cached: Boolean(result.demo?.enabled),
        as_of: result.demo?.analyzed_at || result.analyzed_at,
      };

  const flatArchetype = result.archetype_key
    ? { key: result.archetype_key, label: result.archetype, reason: result.archetype_reason }
    : result.archetype && typeof result.archetype === "object"
      ? result.archetype
      : archetypeFor(result);
  state.archetype = flatArchetype;
  state.markDriven = isMarkDriven(result);

  if (state.view === "single") setStatus(state.served);
  const laddersub = $("#laddersub");
  if (laddersub) laddersub.hidden = true;
  renderArchetype();
  renderCaveat();
  renderVerdict();
  renderDetails();
  renderLadder();
  state.hover = 2;
  hideCrosshair();
  resetKpis();
  animateTo(effective(), 900);

  const trades = state.analyzedTrades;
  const source = state.served?.source;
  state.scanReplay = source === "market_scan";
  const deeperAllowed =
    state.scanReplay &&
    Boolean(result.wallet) &&
    !state.samples.some((sample) => sample.wallet === result.wallet);
  $("#deeper").hidden = !deeperAllowed;
  if (source === "market_scan") {
    state.analysisNote = `Scan replay · ${trades} trades · ${result.demo?.label || shortAddr(result.wallet)} · analyzed ${shortDate(result.analyzed_at)}`;
  } else if (source === "token_scan") {
    state.analysisNote = `Token Scan · $${result.demo?.token || result.token || ""} · ${trades} trades · analyzed ${shortDate(result.analyzed_at)}`;
  } else if (result.demo?.enabled) {
    const label = result.demo.label || matched?.name || "Frozen sample";
    state.analysisNote = state.served?.sample
      ? `${label} · benchmark sample`
      : `${label} · analyzed ${shortDate(result.demo.analyzed_at || result.analyzed_at)}`;
  } else if (state.deeper) {
    state.analysisNote = `Full live replay · ${trades} trades · ${shortDate(result.analyzed_at)}`;
  } else if (state.served?.cached) {
    const label = result.demo?.label || matched?.name || "Benchmark";
    state.analysisNote = `${label} · cached ${shortDate(state.served.as_of)}`;
  } else {
    state.analysisNote = `Live analysis · ${trades} trades · ${shortDate(result.analyzed_at)}`;
  }
  state.deeper = false;
  renderPaper();
  renderGuardrails();
  renderCompareOptions();
  renderCompare();
  if (state.view === "single") {
    setNote(state.analysisNote);
    syncUrl("single");
    refreshViewHeadline();
  }
  $("#svg").setAttribute(
    "aria-label",
    `Return versus copy delay for ${matched?.name || shortAddr(result.wallet)}`
  );
}

function renderVerdict() {
  const values = effective();
  const p0 = values[0];
  const p30 = values[2];
  const fidelity = state.st.f;
  const stamp = stampInfo(p0, p30, fidelity, state.coverage);
  const noEdge = p0 != null && p0 <= 0;
  const stampKey = verdictLabel(stamp.key, p0);
  const node = $("#stamp");
  const changed = node.textContent !== stampKey;
  node.textContent = stampKey;
  node.className = `stamp ${verdictClass(stamp.key, p0)}`;
  node.title = noEdge ? "Not profitable at 0s; later gains aren't a copyable edge." : stamp.why;
  if (changed && !motionOff()) {
    void node.offsetWidth;
    node.classList.add("slam");
  }
  renderCaveat();

  const banded = inBand(p0, fidelity);
  document.body.dataset.tone = banded
    ? "warn"
    : p0 != null && p0 > 0 && p30 != null && p30 > 0
      ? "good"
      : "bad";
  const unrated = stampKey === "UNRATED" || p0 == null || p30 == null;
  const base = state.analysis?.verdict?.text || fallbackVerdict(state.raw[0], state.raw[2], fidelity);
  const vt = $("#vt");
  vt.textContent = unrated
    ? UNRATED_MESSAGE
    : state.cost > 0
      ? `${fallbackVerdict(p0, p30, fidelity)} Net of ${state.cost.toFixed(1)}% extra cost.`
      : base;
  const verdictBox = vt.closest(".verdict");
  if (verdictBox) verdictBox.classList.toggle("wide", unrated);
  const exampleBtn = $("#unratedExample");
  const example = exampleSample();
  if (exampleBtn) {
    exampleBtn.hidden = !(unrated && example);
    if (example) exampleBtn.textContent = `Try ${example.name}`;
  }
}

function renderDetails() {
  const result = state.analysis || {};
  const trades = result.trades || {};
  const common = result.common || {};
  const fidelity = numberOrNull(result.fidelity?.median_error_pct);
  const dropped =
    Number(trades.dropped_trade_cap || 0) +
    Number(trades.dropped_pool_cap || 0) +
    Number(trades.dropped_chunk_cap || 0) +
    Number(trades.dropped_unpriced || 0) +
    Number(trades.dropped_quote_base || 0);
  const span = formatSpan(trades.first_ts, trades.last_ts);
  const atDelay = (delay) =>
    (result.results || []).find((row) => Number(row.delay) === Number(delay)) || null;
  const splitRow = atDelay(30) || atDelay(0);
  const split =
    splitRow && splitRow.realized_usd != null && splitRow.unrealized_usd != null
      ? `${money(splitRow.realized_usd)} / ${money(splitRow.unrealized_usd)}`
      : "";
  const stamp = stampInfo(state.raw[0], state.raw[2], fidelity, state.coverage).key;
  const fields = [
    ["Trades analyzed", trades.analyzed == null ? "" : String(trades.analyzed)],
    ["Common set", trades.analyzed == null ? "" : `${common.trades ?? "—"} / ${trades.analyzed}`],
    ["Fidelity", fidelity == null ? "" : `±${fidelity.toFixed(2)}%`],
    ["Dropped trades", dropped ? String(dropped) : ""],
    ["Trade span", span === "—" ? "" : span],
    ["Analysis window", result.window?.days ? `${result.window.days}d` : ""],
    ["Pools", result.pools_analyzed == null ? "" : String(result.pools_analyzed)],
    ["Bot signals", result.bot ? (result.bot.is_bot_like ? "Bot-like" : "No strong signals") : ""],
    ["Common coverage", trades.analyzed == null ? "" : stamp === "UNRATED" ? "n/a" : `${state.coverage.toFixed(0)}%`],
    ["Return basis", "gross, incl. unrealized (mark-to-market)"],
    ["Realized / unrealized @ 30s", split],
  ].filter(([, value]) => value !== "");
  $("#det").innerHTML = fields.length
    ? fields
        .map(([label, value]) => `<div><span>${esc(label)}</span><b>${esc(value)}</b></div>`)
        .join("")
    : `<div><span>Details</span><b>Cached replay only · run a deeper live replay for the full breakdown</b></div>`;
}

/* --------------------------------------------------------- sample loading */

const LOAD_LINES = [
  "› resolving pools",
  "› fetching 1s candles",
  "› replaying 0s → 600s",
  "› scoring verdict",
];
let logTimer = 0;

function stopLoadLog() {
  clearTimeout(logTimer);
  logTimer = 0;
}

function startLoadLog() {
  stopLoadLog();
  const node = $("#sklog");
  if (!node) return;
  node.textContent = "";
  if (motionOff()) {
    node.textContent = LOAD_LINES.slice(0, 3).join("\n");
    return;
  }
  let line = 0;
  let char = 0;
  let text = "";
  const type = () => {
    if (line >= LOAD_LINES.length) return;
    const current = LOAD_LINES[line];
    text += current[char];
    char += 1;
    node.textContent = text;
    if (char < current.length) {
      logTimer = setTimeout(type, 14);
    } else {
      line += 1;
      char = 0;
      text += "\n";
      node.textContent = text;
      logTimer = setTimeout(type, 170);
    }
  };
  logTimer = setTimeout(type, 140);
}

function setLoadProgress(stage) {
  stopLoadLog();
  const normalized = !stage || stage === "queued" ? "trades" : stage;
  const found = LOAD_STAGES.findIndex((item) => item.key === normalized);
  const index = found < 0 ? 0 : found;
  const step = LOAD_STAGES[index];
  const skel = $("#skel");
  if (skel) skel.querySelector(".sk-label").textContent = step.label;
  const log = $("#sklog");
  if (log) {
    log.textContent = LOAD_STAGES.map(
      (item, i) => `${i < index ? "✓" : i === index ? "›" : "·"} ${item.label}`
    ).join("\n");
  }
  const vt = $("#vt");
  if (vt && state.loading) vt.textContent = step.label;
  if (state.view === "single") setNote(step.label);
}

function setLoading(loading, label = "Replaying delays…") {
  state.loading = loading;
  const chart = $("#chart");
  chart.classList.toggle("loading", loading);
  chart.setAttribute("aria-busy", String(loading));
  const skel = $("#skel");
  if (skel) skel.querySelector(".sk-label").textContent = label;
  if (loading) {
    stopCurveIntro();
    hideCrosshair();
    startLoadLog();
    $("#deeper").hidden = true;
    const exampleBtn = $("#unratedExample");
    if (exampleBtn) exampleBtn.hidden = true;
    const verdictBox = $("#vt")?.closest(".verdict");
    if (verdictBox) verdictBox.classList.remove("wide");
    $("#vt").textContent = "Loading…";
    $("#stamp").className = "stamp";
    $("#stamp").textContent = "…";
    $("#arch").className = "archetype unrated";
    $("#arch").textContent = "—";
    document.querySelectorAll("#kpis .wkpi .n").forEach((node) => {
      node.textContent = "—";
      node.className = "n";
    });
    $("#be b").textContent = "—";
    ["#p0out", "#p1out", "#pnet"].forEach((selector) => {
      $(selector).textContent = "—";
      $(selector).className = "";
    });
    $("#pnote").textContent = "Loading…";
    $("#guardgrid").innerHTML = "";
    $("#guardnote").textContent = "";
    $("#rows").classList.add("dim");
  } else {
    stopLoadLog();
    const wcancel = $("#wcancel");
    if (wcancel) wcancel.hidden = true;
    $("#rows").classList.remove("dim");
  }
}

async function loadSample(sample, { initial = false } = {}) {
  const token = ++state.requestSeq;
  setActive(sample.key);
  setLoading(true, `Loading ${sample.name}…`);
  if (state.view === "single") setNote(`Loading ${sample.name}…`);
  try {
    const result = await fetchJson(`/api/samples/${encodeURIComponent(sample.wallet)}`);
    if (token !== state.requestSeq) return;
    applyAnalysis(result, sample);
  } catch (error) {
    if (token !== state.requestSeq) return;
    if (state.view === "single") setNote(error.message, "err");
    if (initial && !state.analysis) setEmptyState();
  } finally {
    if (token === state.requestSeq) setLoading(false);
  }
}

function scanRowFor(wallet) {
  const rows = state.scan && state.scan.ready ? state.scan.wallets || [] : [];
  return rows.find((row) => row.wallet === wallet) || null;
}

function analysisBusyMessage(error) {
  const code = error?.code || error?.data?.error?.code || "";
  if (error?.status === 429 || code === "rate_limited" || code === "live_busy") {
    return "Analysis is busy — retry in 60s.";
  }
  return "";
}

async function applyCachedWallet(wallet) {
  const cached = await fetchJson(`/api/cached-wallet/${encodeURIComponent(wallet)}`).catch(() => null);
  if (cached?.source === "market_scan") {
    applyScanRow(cached.row);
    return true;
  }
  if (cached?.source === "token_scan") {
    applyTokenRow(cached.row);
    return true;
  }
  return false;
}

function showUnratedState() {
  setEmptyState();
  state.analysisNote = UNRATED_MESSAGE;
  renderVerdict();
  setStatus({ cached: false });
  const det = $("#det");
  if (det) det.innerHTML = `<div><span>Status</span><b>${esc(UNRATED_MESSAGE)}</b></div>`;
  msSetPlainHeadline(esc(UNRATED_MESSAGE));
}

function setWalletCancelVisible(show) {
  const button = $("#wcancel");
  if (button) button.hidden = !show;
}

function restoreWalletPrevious(previous) {
  state.deeper = false;
  if (previous) {
    applyAnalysis(previous.result, previous.sample);
  } else {
    setEmptyState();
    if (state.view === "single") msSetPlainHeadline("Scan canceled");
  }
  setNote("Scan canceled");
}

function cancelWalletScan() {
  const scan = activeScans.wallet;
  if (!scan) return false;
  scan.canceled = true;
  activeScans.wallet = null;
  setWalletCancelVisible(false);
  scan.controller.abort();
  restoreWalletPrevious(scan.previous);
  return true;
}

async function loadWallet(wallet, { initial = false, deeper = false } = {}) {
  if (!initial) compactHero();
  const form = $("#sf");
  if (!/^[1-9A-HJ-NP-Za-km-z]{32,44}$/.test(wallet)) {
    form.classList.remove("err");
    void form.offsetWidth;
    form.classList.add("err");
    setNote("Enter a valid Solana address (32–44 base58 characters).", "err");
    return;
  }
  form.classList.remove("err");
  if (activeScans.wallet) {
    const stale = activeScans.wallet;
    stale.canceled = true;
    activeScans.wallet = null;
    stale.controller.abort();
    setWalletCancelVisible(false);
  }
  const token = ++state.requestSeq;
  if (!deeper) {
    const cachedSample = state.samples.find((item) => item.wallet === wallet);
    if (cachedSample) {
      await loadSample(cachedSample);
      return;
    }
    const cachedRow = scanRowFor(wallet);
    if (cachedRow) {
      setLoading(false);
      applyScanRow(cachedRow);
      return;
    }
  }
  state.deeper = deeper;
  const previous = state.analysis ? { result: state.analysis, sample: state.currentSample } : null;
  const button = $("#go");
  form.classList.add("scan");
  button.textContent = "Scanning…";
  button.disabled = true;
  const controller = new AbortController();
  const scan = { controller, token, previous, canceled: false };
  activeScans.wallet = scan;
  setLoading(true, "Fetching trades…");
  setWalletCancelVisible(true);
  setLoadProgress("trades");
  try {
    const result = await startAnalysis(
      wallet,
      (job) => {
        if (scan.canceled || token !== state.requestSeq) return;
        setLoadProgress(job.stage);
      },
      controller.signal
    );
    if (scan.canceled || token !== state.requestSeq) return;
    const sample = state.samples.find((item) => item.wallet === wallet) || null;
    applyAnalysis(result, sample);
  } catch (error) {
    state.deeper = false;
    if (scan.canceled || isCancelError(error, controller.signal)) return;
    if (token === state.requestSeq) {
      const code = error.code || error.data?.error?.code || "";
      const busyMessage = analysisBusyMessage(error);
      if (code === "no_trades") {
        showUnratedState();
        setNote(UNRATED_MESSAGE);
      } else if (busyMessage) {
        const cached = await applyCachedWallet(wallet);
        if (token !== state.requestSeq) return;
        if (!cached) {
          if (previous) {
            applyAnalysis(previous.result, previous.sample);
          } else {
            setEmptyState();
            msSetPlainHeadline(esc(busyMessage));
          }
          setNote(busyMessage, "err");
        }
      } else {
        if (previous) {
          applyAnalysis(previous.result, previous.sample);
          setNote(error.message, "err");
        } else {
          if (initial && !state.analysis) setEmptyState();
          setNote(error.message, "err");
        }
      }
    }
  } finally {
    if (activeScans.wallet === scan) {
      activeScans.wallet = null;
      setWalletCancelVisible(false);
    }
    if (token === state.requestSeq) {
      form.classList.remove("scan");
      button.textContent = "Analyze";
      button.disabled = false;
      setLoading(false);
    }
  }
}

/* ------------------------------------------------------------------ tabs */

function renderTabs() {
  const seg = $("#seg");
  seg.querySelectorAll("button").forEach((button) => button.remove());
  state.samples.forEach((sample) => {
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.key = sample.key;
    button.setAttribute("role", "tab");
    const caveat =
      sample.outlierShare > 0.5 || (sample.trades_analyzed > 0 && sample.trades_analyzed < 5)
        ? " · mark-driven"
        : "";
    button.title = `${sample.label || sample.name} · ${sample.short}${caveat}`;
    button.innerHTML = `${esc(sample.name)}<small>${esc(sample.short)} · ${esc(fp(sample.p30))}${esc(caveat)}</small>`;
    button.addEventListener("click", () => {
      compactHero();
      switchView("single");
      loadSample(sample);
    });
    seg.appendChild(button);
  });
  moveHl();
}

function moveHl() {
  const seg = $("#seg");
  const hl = $("#hl");
  const active = seg.querySelector("button.on");
  if (!active) {
    hl.style.opacity = 0;
    return;
  }
  hl.style.opacity = 1;
  hl.style.width = `${active.offsetWidth}px`;
  hl.style.transform = `translate(${active.offsetLeft}px,0)`;
}

function moveViewHl() {
  const hl = $("#vhl");
  const active = document.querySelector("#view button.on");
  if (!hl) return;
  if (!active) {
    hl.style.opacity = 0;
    return;
  }
  hl.style.opacity = 1;
  hl.style.width = `${active.offsetWidth}px`;
  hl.style.transform = `translateX(${active.offsetLeft}px)`;
}

/* ---------------------------------------------------------------- ladder */

function ladderValue(sample) {
  return sample.p30 == null ? null : sample.p30 - state.cost;
}

function ladderBound() {
  const values = state.samples
    .flatMap((sample) => [ladderValue(sample), sample.fidelity])
    .filter((value) => value != null)
    .map(Math.abs);
  return niceBound(Math.max(3, ...values));
}

function niceBound(maxAbs) {
  const step = maxAbs <= 3 ? 1 : maxAbs <= 20 ? 2 : 5;
  return Math.max(3, Math.ceil((maxAbs * 1.1) / step) * step);
}

function renderLadder() {
  const rows = $("#rows");
  rows.innerHTML = "";
  const bound = ladderBound();
  $("#axis-lo").textContent = `−${bound}%`;
  $("#axis-hi").textContent = `+${bound}%`;
  $("#ladder-cost").textContent = state.cost ? `net ${state.cost.toFixed(1)}%` : "raw";
  state.samples.forEach((sample) => {
    const row = document.createElement("div");
    row.className = "row";
    row.tabIndex = 0;
    row.dataset.key = sample.key;
    row.dataset.stamp = sample.stamp || "";
    row.innerHTML = `<div class="nm"><i></i>${esc(sample.name)}<small>${esc(sample.short)}</small></div><div class="track"><div class="bar2"></div></div><div class="val"></div>`;
    row.addEventListener("click", () => {
      compactHero();
      switchView("single");
      loadSample(sample);
    });
    row.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        compactHero();
        switchView("single");
        loadSample(sample);
      }
    });
    rows.appendChild(row);
  });
  [...rows.children].forEach((row, index) => {
    row.classList.add("in");
    row.style.animationDelay = motionOff() ? "0ms" : `${Math.min(index * 40, 240)}ms`;
  });
  paintLadder(bound, true);
}

function paintLadder(bound = ladderBound(), intro = false) {
  let survivors = 0;
  const growing = [];
  state.samples.forEach((sample) => {
    const row = document.querySelector(`#rows .row[data-key="${sample.key}"]`);
    if (!row) return;
    const value = ladderValue(sample);
    const bar = row.querySelector(".bar2");
    const val = row.querySelector(".val");
    if (value == null) {
      bar.className = "bar2";
      bar.style.width = "0%";
      bar.style.left = "50%";
      val.textContent = "—";
      val.className = "val";
    } else {
      const width = Math.min((Math.abs(value) / bound) * 50, 50);
      bar.className = `bar2 ${value >= 0 ? "p" : "n"}${inBand(value, sample.fidelity) ? " a" : ""}`;
      if (intro) {
        bar.style.width = "0%";
        bar.style.left = "50%";
      }
      growing.push({ bar, width, left: value >= 0 ? 50 : 50 - width });
      val.textContent = fp(value);
      val.className = `val ${inBand(value, sample.fidelity) ? "am" : cls(value)}`;
      if (value > 0) survivors += 1;
    }
    row.classList.toggle("on", sample.key === state.currentKey);
  });
  const grow = () => {
    growing.forEach(({ bar, width, left }, index) => {
      if (intro) bar.style.transitionDelay = motionOff() ? "0ms" : `${index * 40}ms`;
      bar.style.width = `${width}%`;
      bar.style.left = `${left}%`;
    });
  };
  if (intro && growing.length && !motionOff()) {
    void $("#rows").offsetWidth;
    requestAnimationFrame(grow);
  } else {
    grow();
  }
  $("#lf").innerHTML = `<b>${survivors} of ${state.samples.length}</b> benchmark wallets are still profitable at 30s${state.cost ? ` after ${state.cost.toFixed(1)}% extra cost` : ""}. Returns are gross, incl. unrealized (mark-to-market).`;
}

/* ----------------------------------------------------------------- chart */

const svg = $("#svg");
const PL = 44;
const PR = 20;
const PT = 14;
const PB = 40;
let CW = 820;
let CH = 270;

function applyViewport() {
  const mobile = window.innerWidth < 700;
  const short = window.innerHeight < 780;
  const nextW = mobile ? 390 : 820;
  const nextH = mobile ? 300 : short ? 238 : window.innerHeight >= 840 ? 300 : 270;
  if (nextW === CW && nextH === CH) return;
  CW = nextW;
  CH = nextH;
  svg.setAttribute("viewBox", `0 0 ${CW} ${CH}`);
  renderChart();
}
const X = (index) => PL + (index * (CW - PL - PR)) / (D.length - 1);
const Y = (value) => PT + ((state.bound - value) / (2 * state.bound)) * (CH - PT - PB);

function curvePath(values) {
  let path = `M${X(0)},${Y(values[0])}`;
  for (let i = 1; i < values.length; i += 1) {
    const mid = (X(i - 1) + X(i)) / 2;
    path += ` C${mid},${Y(values[i - 1])} ${mid},${Y(values[i])} ${X(i)},${Y(values[i])}`;
  }
  return path;
}

function segmentsPath(values) {
  let path = "";
  let open = false;
  for (let i = 0; i < values.length; i += 1) {
    if (values[i] == null) {
      open = false;
      continue;
    }
    if (!open) {
      path += `M${X(i)},${Y(values[i])}`;
      open = true;
    } else {
      const mid = (X(i - 1) + X(i)) / 2;
      path += ` C${mid},${Y(values[i - 1])} ${mid},${Y(values[i])} ${X(i)},${Y(values[i])}`;
    }
  }
  return path;
}

function renderChart() {
  const values = state.st.v;
  const fidelity = Math.max(0, state.st.f || 0);
  const bound = state.bound;
  const zero = Y(0);
  const allFinite = values.every((value) => value != null);
  const line = allFinite ? curvePath(values) : segmentsPath(values);
  const area = allFinite
    ? `${line} L${X(values.length - 1)},${zero} L${X(0)},${zero} Z`
    : "";
  const fresh = Boolean(state.analysis) && state.curveEpoch !== state.renderedEpoch;
  if (fresh) state.renderedEpoch = state.curveEpoch;

  const grid = [-bound, -bound / 2, bound / 2, bound]
    .map((value) => {
      const label = `${value > 0 ? "+" : "−"}${Math.abs(value)}%`;
      return `<line x1="${PL}" x2="${CW - PR}" y1="${Y(value)}" y2="${Y(value)}" stroke="rgba(255,255,255,.055)"/><text x="${PL - 10}" y="${Y(value) + 4}" text-anchor="end" fill="#5A6069">${label}</text>`;
    })
    .join("");
  const vertical = D.map(
    (_, index) =>
      `<line x1="${X(index)}" x2="${X(index)}" y1="${PT}" y2="${CH - PB}" stroke="rgba(255,255,255,.03)"/>`
  ).join("");
  const xLabels = L.map(
    (label, index) =>
      `<text x="${X(index)}" y="${CH - 22}" text-anchor="middle" fill="#8A9099" font-size="11">${label}</text>`
  ).join("");
  const band =
    fidelity > 0
      ? `<rect x="${PL}" y="${Y(fidelity)}" width="${CW - PL - PR}" height="${Y(-fidelity) - Y(fidelity)}" fill="rgba(255,255,255,.06)" rx="3"/><text x="${CW - PR - 4}" y="${Y(fidelity) - 5}" text-anchor="end" fill="#8A9099">fidelity ±${fidelity.toFixed(2)}%</text>`
      : "";
  const points = values
    .map((value, index) =>
      value == null
        ? ""
        : `<circle cx="${X(index)}" cy="${Y(value)}" r="4.5" fill="${COL[dc(value)] || LINE}" stroke="#07080A" stroke-width="2"/>`
    )
    .join("");
  const noFills = state.analysis
    ? values
        .map((value, index) => {
          if (value != null) return "";
          const anchor = index === 0 ? "start" : index === values.length - 1 ? "end" : "middle";
          const label = `<text x="${X(index)}" y="${CH - 7}" text-anchor="${anchor}" fill="#5A6069" font-size="11">no fills</text>`;
          return `<g class="nf"><circle cx="${X(index)}" cy="${zero}" r="3" fill="none" stroke="#5A6069" stroke-width="1" stroke-dasharray="1.5 2"/>${label}</g>`;
        })
        .join("")
    : "";
  const cmpValues = compareValues();
  const cmpPath = cmpValues.some((value) => value != null) ? segmentsPath(cmpValues) : "";
  const cmpPoints = cmpValues
    .map((value, index) =>
      value == null
        ? ""
        : `<circle cx="${X(index)}" cy="${Y(value)}" r="3" fill="#D8962E" stroke="#07080A" stroke-width="1.5"/>`
    )
    .join("");

  svg.innerHTML = `
    <defs>
      <filter id="gf" filterUnits="userSpaceOnUse" x="0" y="0" width="${CW}" height="${CH}"><feGaussianBlur stdDeviation="5"/></filter>
      <linearGradient id="gx" gradientUnits="userSpaceOnUse" x1="0" y1="${PT}" x2="0" y2="${CH - PB}">
        <stop offset="0" stop-color="#fff" stop-opacity="0"/><stop offset=".22" stop-color="#fff" stop-opacity=".36"/>
        <stop offset=".78" stop-color="#fff" stop-opacity=".36"/><stop offset="1" stop-color="#fff" stop-opacity="0"/>
      </linearGradient>
      <linearGradient id="gt" gradientUnits="userSpaceOnUse" x1="${PL}" y1="0" x2="${CW - PR}" y2="0">
        <stop offset="0" stop-color="#2EC27E"/><stop offset=".14" stop-color="#2EC27E"/>
        <stop offset=".34" stop-color="#D8962E"/><stop offset=".6" stop-color="#DF5360"/>
        <stop offset="1" stop-color="#8A9099"/>
      </linearGradient>
      <linearGradient id="gu" gradientUnits="userSpaceOnUse" x1="0" y1="${PT}" x2="0" y2="${zero}">
        <stop offset="0" stop-color="#2EC27E" stop-opacity=".2"/><stop offset="1" stop-color="#2EC27E" stop-opacity="0"/>
      </linearGradient>
      <linearGradient id="gd" gradientUnits="userSpaceOnUse" x1="0" y1="${zero}" x2="0" y2="${CH - PB}">
        <stop offset="0" stop-color="#DF5360" stop-opacity="0"/><stop offset="1" stop-color="#DF5360" stop-opacity=".2"/>
      </linearGradient>
      <clipPath id="cu"><rect x="0" y="0" width="${CW}" height="${zero}"/></clipPath>
      <clipPath id="cd"><rect x="0" y="${zero}" width="${CW}" height="${CH - zero}"/></clipPath>
    </defs>
    <rect x="${PL}" y="${PT}" width="${CW - PL - PR}" height="${Math.max(0, zero - PT)}" fill="rgba(46,194,126,.02)"/>
    <rect x="${PL}" y="${zero}" width="${CW - PL - PR}" height="${CH - PB - zero}" fill="rgba(223,83,96,.025)"/>
    ${vertical}${grid}
    ${band}
    <line x1="${PL}" x2="${CW - PR}" y1="${zero}" y2="${zero}" stroke="rgba(255,255,255,.38)" stroke-dasharray="3 5"/>
    ${CW >= 700 ? `<text x="${CW - PR - 4}" y="${zero + 13}" text-anchor="end" fill="#6B7280">0% BREAKEVEN</text>` : ""}
    ${xLabels}
    ${area ? `<path d="${area}" fill="url(#gu)" clip-path="url(#cu)"/><path d="${area}" fill="url(#gd)" clip-path="url(#cd)"/>` : ""}
    ${cmpPath ? `<path d="${cmpPath}" fill="none" stroke="#D8962E" stroke-width="2" stroke-dasharray="6 5" stroke-linecap="round" opacity=".95"/>${cmpPoints}` : ""}
    <path d="${line}" fill="none" stroke="url(#gt)" stroke-width="6" stroke-linecap="round" opacity=".16" filter="url(#gf)"/>
    <path class="curve${fresh ? " ink" : ""}" pathLength="1" d="${line}" fill="none" stroke="url(#gt)" stroke-width="2.6" stroke-linecap="round"/>
    ${points}${noFills}
    <line id="xh" x1="${PL}" x2="${PL}" y1="${PT}" y2="${CH - PB}" stroke="url(#gx)" stroke-width="1" opacity="0"/>
    <circle id="xhr" cx="${PL}" cy="${zero}" r="8" fill="none" stroke="${LINE}" stroke-width="1.5" opacity="0"/>
  `;
  const lineNode = svg.querySelector("#xh");
  const ringNode = svg.querySelector("#xhr");
  if (lineNode && state.hx != null && xhSmooth != null) {
    lineNode.setAttribute("opacity", "1");
    lineNode.setAttribute("x1", xhSmooth);
    lineNode.setAttribute("x2", xhSmooth);
    if (ringNode) {
      const value = valueAtX(xhSmooth);
      if (value != null) {
        ringNode.setAttribute("opacity", "1");
        ringNode.setAttribute("cx", xhSmooth);
        ringNode.setAttribute("cy", Y(value));
        ringNode.setAttribute("stroke", COL[dc(value)] || LINE);
      }
    }
  }
}

let xhRaf = 0;
let xhSmooth = null;
let tipKey = "";

function delayAtX(x) {
  const step = (CW - PL - PR) / (D.length - 1);
  const pos = (x - PL) / step;
  const i = Math.floor(pos);
  const t = pos - i;
  if (i < 0) return D[0];
  if (i >= D.length - 1) return D[D.length - 1];
  return D[i] + (D[i + 1] - D[i]) * t;
}

function valueAtX(x) {
  const step = (CW - PL - PR) / (D.length - 1);
  const pos = (x - PL) / step;
  const i = Math.floor(pos);
  const t = pos - i;
  if (i < 0 || i >= D.length - 1) return null;
  const a = state.st.v[i];
  const b = state.st.v[i + 1];
  if (a == null || b == null) return null;
  return a + (b - a) * t;
}

function renderTip(x, value) {
  const tip = $("#tip");
  const delay = delayAtX(x);
  const shown = delay < 0.5 ? 0 : Math.round(delay);
  const key = `${shown}:${value == null ? "" : value.toFixed(2)}:${state.st.f}:${state.cost}`;
  if (key !== tipKey) {
    tipKey = key;
    if (value == null) {
      tip.innerHTML = `<div class="t">≈${shown}s delay</div><div class="v">—</div><div class="e">No priced fill at this delay</div>`;
    } else {
      const tone = dc(value);
      const base = state.st.v[0];
      const delta = base == null ? null : value - base;
      const edge =
        shown === 0
          ? "Baseline entry, no delay"
          : delta == null
            ? ""
            : `Δ vs 0s <span class="mono ${delta < 0 ? "neg" : delta > 0 ? "pos" : ""}">${delta > 0 ? "+" : delta < 0 ? "−" : ""}${Math.abs(delta).toFixed(2)} pp</span>`;
      tip.innerHTML =
        `<div class="t">≈${shown}s delay</div>` +
        `<div class="v ${tone}">${fp(value)}</div>` +
        (edge ? `<div class="e">${edge}</div>` : "") +
        (tone === "am"
          ? `<div class="e am">Within ±${state.st.f.toFixed(2)}% fidelity</div>`
          : "");
    }
  }
  const rect = svg.getBoundingClientRect();
  const anchor = value == null ? Y(0) : Y(value);
  tip.style.left = `${Math.min((x / CW) * rect.width + 16, rect.width - tip.offsetWidth - 4)}px`;
  tip.style.top = `${Math.max((anchor / CH) * rect.height - tip.offsetHeight - 14, 4)}px`;
  tip.classList.add("on");
}

function paintCrosshair() {
  const line = svg.querySelector("#xh");
  const ring = svg.querySelector("#xhr");
  const tip = $("#tip");
  if (!line || !ring) return;
  const x = xhSmooth;
  if (state.hx == null || x == null || !state.analysis) {
    line.setAttribute("opacity", "0");
    ring.setAttribute("opacity", "0");
    tip.classList.remove("on");
    return;
  }
  line.setAttribute("x1", x);
  line.setAttribute("x2", x);
  line.setAttribute("opacity", "1");
  const value = valueAtX(x);
  if (value == null) {
    ring.setAttribute("opacity", "0");
  } else {
    ring.setAttribute("cx", x);
    ring.setAttribute("cy", Y(value));
    ring.setAttribute("opacity", "1");
    ring.setAttribute("stroke", COL[dc(value)] || LINE);
  }
  renderTip(x, value);
}

function xhTick() {
  xhRaf = 0;
  if (state.hx == null) {
    xhSmooth = null;
    paintCrosshair();
    return;
  }
  if (xhSmooth == null) xhSmooth = state.hx;
  xhSmooth += (state.hx - xhSmooth) * 0.3;
  if (Math.abs(state.hx - xhSmooth) < 0.2) xhSmooth = state.hx;
  paintCrosshair();
  if (xhSmooth !== state.hx) xhRaf = requestAnimationFrame(xhTick);
}

function moveCrosshair(clientX) {
  if (!state.analysis) return;
  const rect = svg.getBoundingClientRect();
  const x = clamp(((clientX - rect.left) / rect.width) * CW, PL, CW - PR);
  state.hx = x;
  const step = (CW - PL - PR) / (D.length - 1);
  state.hover = clamp(Math.round((x - PL) / step), 0, D.length - 1);
  if (xhSmooth == null) xhSmooth = x;
  paintCrosshair();
  if (!xhRaf) xhRaf = requestAnimationFrame(xhTick);
}

function hideCrosshair() {
  state.hx = null;
  xhSmooth = null;
  tipKey = "";
  $("#tip").classList.remove("on");
  const line = svg.querySelector("#xh");
  const ring = svg.querySelector("#xhr");
  if (line) line.setAttribute("opacity", "0");
  if (ring) ring.setAttribute("opacity", "0");
}

svg.addEventListener("pointermove", (event) => moveCrosshair(event.clientX));
svg.addEventListener("pointerleave", () => {
  state.hover = 2;
  hideCrosshair();
});

/* ------------------------------------------------------------------ KPIs */

const KPI_DEFS = ["0s Entry", "30s Delay", "Δ 0s→30s", "Breakeven", "Coverage"];
const kpiSlots = new Array(5).fill(null);

function initKpis() {
  $("#kpis").innerHTML = KPI_DEFS.map(
    (label) => `<div class="wkpi"><div class="l">${label}</div><div class="n">—</div><div class="s"></div></div>`
  ).join("");
}

function resetKpis() {
  kpiSlots.forEach((slot) => {
    if (slot) cancelAnimationFrame(slot.raf);
  });
  kpiSlots.fill(null);
}

function setKpiValue(index, node, target, fmt) {
  const slot = kpiSlots[index];
  if (target == null) {
    if (slot) {
      cancelAnimationFrame(slot.raf);
      clearTimeout(slot.guard);
    }
    kpiSlots[index] = null;
    node.textContent = "—";
    return;
  }
  if (slot && slot.target === target) return;
  if (slot) {
    cancelAnimationFrame(slot.raf);
    clearTimeout(slot.guard);
  }
  const from = slot ? slot.cur : 0;
  const record = { target, cur: target, raf: 0, guard: 0, done: false };
  kpiSlots[index] = record;
  if (from === target || motionOff()) {
    node.innerHTML = bigNumHtml(fmt(target));
    return;
  }
  const finish = () => {
    if (record.done) return;
    record.done = true;
    record.cur = target;
    node.innerHTML = bigNumHtml(fmt(target));
  };
  record.cur = from;
  record.guard = setTimeout(finish, 900);
  const start = performance.now();
  const tick = (now) => {
    if (record.done) return;
    const t = Math.min((now - start) / 700, 1);
    const eased = 1 - Math.pow(1 - t, 3);
    record.cur = from + (target - from) * eased;
    node.innerHTML = bigNumHtml(fmt(record.cur));
    if (t < 1) {
      record.raf = requestAnimationFrame(tick);
    } else {
      clearTimeout(record.guard);
      finish();
    }
  };
  record.raf = requestAnimationFrame(tick);
}

function renderKpis() {
  const nodes = document.querySelectorAll("#kpis .wkpi");
  const v0 = state.st.v[0];
  const v30 = state.st.v[2];
  const fidelity = state.st.f;
  const be = breakevenFor(effective());
  const delta = state.raw[0] == null || state.raw[2] == null ? null : state.raw[2] - state.raw[0];
  const costSub = state.cost ? `net of ${state.cost.toFixed(1)}% cost` : "outside fidelity band";
  const beNum =
    be.kind === "dies" ? be.seconds : be.kind === "survives" ? 600 : be.kind === "negative_at_zero" ? 0 : null;
  const beFmt =
    be.kind === "dies"
      ? (v) => formatSeconds(v)
      : be.kind === "survives"
        ? (v) => `>${Math.round(v)}s`
        : () => "0s";
  const values = [
    {
      num: v0,
      fmt: (v) => fp(v),
      tone: dc(v0),
      sub: v0 == null ? "No priced entry" : inBand(v0, fidelity) ? "inside fidelity band" : costSub,
    },
    {
      num: v30,
      fmt: (v) => fp(v),
      tone: dc(v30),
      sub: v30 == null ? "No priced fill" : inBand(v30, fidelity) ? "inside fidelity band" : costSub,
    },
    {
      num: delta,
      fmt: (v) => fpp(v),
      tone: delta == null ? "" : delta < 0 ? "neg" : "pos",
      sub: delta == null ? "needs both delays" : delta < 0 ? "negative = edge lost" : delta > 0 ? "positive = delay gained" : "no change",
    },
    {
      num: beNum,
      fmt: beFmt,
      tone: be.kind === "survives" ? "pos" : be.kind === "negative_at_zero" ? "neg" : "",
      sub: state.cost ? `after ${state.cost.toFixed(1)}% cost` : "first zero crossing",
    },
    {
      num: state.st.c,
      fmt: (v) => `${Math.round(v)}%`,
      tone: "",
      sub: `${state.commonTrades}/${state.analyzedTrades} trades`,
    },
  ];
  nodes.forEach((node, index) => {
    const item = values[index];
    const number = node.querySelector(".n");
    const sub = node.querySelector(".s");
    setKpiValue(index, number, item.num, item.fmt);
    number.className = `n ${item.tone}`.trim();
    sub.textContent = item.sub;
  });
  $("#be b").textContent = be.label;
  $("#be").dataset.kind = be.kind;
}

/* ----------------------------------------------------------------- tween */

function drawAll() {
  renderChart();
  renderKpis();
}

function animateTo(values, introMs = 0) {
  cancelAnimationFrame(state.raf);
  state.st.v = values.slice();
  state.st.f = Number(state.st.f) || 0;
  state.st.c = Number(state.coverage) || 0;
  state.bound = niceBound(
    Math.max(
      1,
      ...values.filter((value) => value != null).map(Math.abs),
      ...compareValues().filter((value) => value != null).map(Math.abs),
      state.st.f
    )
  );
  if (introMs) state.curveEpoch += 1;
  drawAll();
  if (introMs) playCurveIntro();
}

let introRaf = 0;
let introTimer = 0;

function stopCurveIntro() {
  clearTimeout(introTimer);
  cancelAnimationFrame(introRaf);
  introTimer = 0;
  introRaf = 0;
  const dot = $("#trail");
  const ring = $("#trailring");
  if (dot) dot.classList.remove("on");
  if (ring) ring.classList.remove("go");
}

function svgToChart(point) {
  const rect = svg.getBoundingClientRect();
  const host = $("#chart").getBoundingClientRect();
  return {
    x: rect.left - host.left + point.x * (rect.width / CW),
    y: rect.top - host.top + point.y * (rect.height / CH),
  };
}

function playCurveIntro() {
  stopCurveIntro();
  if (motionOff()) return;
  const dot = $("#trail");
  const ring = $("#trailring");
  const path = svg.querySelector("path.curve");
  if (!dot || !ring || !path || !path.getTotalLength) return;
  const v30 = state.st.v[2];
  if (v30 == null) return;
  const total = path.getTotalLength();
  let lo = 0;
  let hi = total;
  for (let i = 0; i < 32; i += 1) {
    const mid = (lo + hi) / 2;
    if (path.getPointAtLength(mid).x < X(2)) lo = mid;
    else hi = mid;
  }
  const target = (lo + hi) / 2;
  introTimer = setTimeout(() => {
    dot.classList.add("on");
    const start = performance.now();
    const travel = 700;
    const step = (now) => {
      const t = Math.min((now - start) / travel, 1);
      const eased = 1 - Math.pow(1 - t, 3);
      const pos = svgToChart(path.getPointAtLength(target * eased));
      dot.style.left = `${pos.x}px`;
      dot.style.top = `${pos.y}px`;
      if (t < 1) {
        introRaf = requestAnimationFrame(step);
      } else {
        const end = svgToChart({ x: X(2), y: Y(v30) });
        ring.style.left = `${end.x}px`;
        ring.style.top = `${end.y}px`;
        ring.classList.remove("go");
        void ring.offsetWidth;
        ring.classList.add("go");
      }
    };
    introRaf = requestAnimationFrame(step);
  }, 850);
}

function setEmptyState() {
  stopCurveIntro();
  hideCrosshair();
  resetKpis();
  state.analysis = null;
  state.currentSample = null;
  state.raw = D.map(() => null);
  state.coverage = 0;
  state.commonTrades = 0;
  state.analyzedTrades = 0;
  setActive(null);
  state.st = { v: D.map(() => null), f: 0, c: 0 };
  state.bound = 5.2;
  state.hover = 2;
  state.hx = null;
  document.body.dataset.tone = "warn";
  $("#vt").textContent = "Select a wallet or pick a sample.";
  const emptyVerdict = $("#vt").closest(".verdict");
  if (emptyVerdict) emptyVerdict.classList.remove("wide");
  const emptyExample = $("#unratedExample");
  if (emptyExample) emptyExample.hidden = true;
  $("#stamp").textContent = "—";
  $("#stamp").className = "stamp";
  $("#arch").textContent = "—";
  $("#arch").className = "archetype";
  $("#deeper").hidden = true;
  $("#det").innerHTML = "";
  $("#be b").textContent = "—";
  state.archetype = null;
  state.markDriven = false;
  renderCaveat();
  const laddersub = $("#laddersub");
  if (laddersub) laddersub.hidden = false;
  state.compare = null;
  state.analysisNote = "";
  renderPaper();
  renderGuardrails();
  renderCompare();
  drawAll();
}

/* ------------------------------------------------------------------- cost */

function setCost(value) {
  if (!COSTS.includes(value) || value === state.cost) return;
  state.cost = value;
  document.querySelectorAll("#cost button").forEach((button) => {
    button.classList.toggle("on", Number(button.dataset.cost) === value);
  });
  renderLadder();
  renderVerdict();
  renderKpis();
  renderPaper();
  renderGuardrails();
  renderCompare();
  if (state.analysis) animateTo(effective(), 0);
  msOnCostChange();
  if (state.view === "token") renderToken();
}

/* ------------------------------------------------------------ paper copy */

const PAPER_DELAYS = [0, 10, 30, 60, 600];
const PAPER_CAP_MAX = 1000000;

function initPaper() {
  $("#pdelay").innerHTML = PAPER_DELAYS.map(
    (delay) => `<button type="button" data-delay="${delay}" class="${state.paper.delay === delay ? "on" : ""}">${delay}s</button>`
  ).join("");
  const input = $("#pcapital");
  if (input) {
    input.value = String(state.paper.cap);
    const applyCap = () => {
      const raw = Number(String(input.value).replace(/[^0-9.]/g, ""));
      if (!Number.isFinite(raw) || raw <= 0) return;
      state.paper.cap = Math.max(1, Math.min(PAPER_CAP_MAX, raw));
      renderPaper();
    };
    input.addEventListener("input", applyCap);
    input.addEventListener("change", () => {
      applyCap();
      input.value = String(state.paper.cap);
    });
    input.addEventListener("blur", () => {
      input.value = String(state.paper.cap);
    });
  }
  $("#pdelay").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-delay]");
    if (!button) return;
    state.paper.delay = Number(button.dataset.delay);
    renderPaper();
    renderGuardrails();
  });
}

function moneyAbs(value) {
  if (value == null) return "—";
  const n = Math.round(value);
  return `${n < 0 ? "−" : ""}$${Math.abs(n).toLocaleString("en-US")}`;
}

function signedPct(value) {
  if (value == null) return "—";
  const sign = value > 0 ? "+" : value < 0 ? "−" : "";
  return `${sign}${Math.abs(value).toFixed(2)}%`;
}

function renderPaper() {
  document.querySelectorAll("#pdelay button").forEach((button) => {
    button.classList.toggle("on", Number(button.dataset.delay) === state.paper.delay);
  });
  const cap = state.paper.cap;
  const row = rowForDelay(state.paper.delay);
  const p0 = state.raw[0];
  const copyPct = row && row.total_pct != null ? Number(row.total_pct) - state.cost : null;
  const originalRaw = p0 == null ? null : (cap * p0) / 100;
  const copyRaw = copyPct == null ? null : (cap * copyPct) / 100;
  const original = originalRaw == null ? null : Math.round(originalRaw);
  const copy = copyRaw == null ? null : Math.round(copyRaw);
  const net = original == null || copy == null ? null : copy - original;
  const ending = copyPct == null ? null : cap + cap * (copyPct / 100);

  const p0Node = $("#p0out");
  const p1Node = $("#p1out");
  const netNode = $("#pnet");
  p0Node.textContent = money(original);
  p0Node.className = original == null ? "" : original >= 0 ? "pos" : "neg";
  p1Node.textContent = copyPct == null ? "—" : `You'd have ${moneyAbs(ending)} (${signedPct(copyPct)})`;
  p1Node.className = copyPct == null ? "" : copyPct >= 0 ? "pos" : "neg";
  netNode.textContent = money(net);
  netNode.className = net == null ? "" : net >= 0 ? "pos" : "neg";

  const fills = row?.fills || [];
  const measured = fills.map(fillReserve);
  const reserves = measured.map((item) => item[0]).filter((value) => value > 0);
  const medianReserve = median(reserves);
  const derived = measured.some((item) => item[1] === "derived");
  const fee = Number(state.analysis?.params?.fee ?? 0.003);
  const feeText = `${(fee * 100).toFixed(fee * 100 % 1 === 0 ? 0 : 1)}% fee + price impact modeled. `;
  const costText = state.cost ? `Copy is net of ${state.cost.toFixed(1)}% extra cost. ` : "";
  let note;
  if (!state.analysis) {
    note = "Load a wallet to size a simulated copy.";
  } else if (copyPct == null) {
    note = `No priced fill at a ${state.paper.delay}s delay. Dollars use return on copied notional, not a bankroll replay.`;
  } else if (!medianReserve) {
    note = "No pool depth on this delay's fills; dollars are return-scaled only.";
  } else if (derived && medianReserve < 1000) {
    note =
      `Median depth is estimated from small fills (~$${Math.round(medianReserve).toLocaleString("en-US")}); ` +
      "token-level slippage is uncertain. Dollars are return on copied notional.";
  } else {
    const ratio = (cap / medianReserve) * 100;
    note =
      `Capital is ${ratio.toFixed(ratio < 1 ? 2 : 1)}% of median pool depth` +
      (derived ? " (estimated from fill impact)" : "") +
      (ratio > 1 ? " — copy impact is likely understated." : "; inside the 1% impact guardrail.") +
      " Dollars are return on copied notional.";
  }
  $("#pnote").textContent =
    feeText + costText + note + " Returns are gross, incl. unrealized (mark-to-market).";
}

/* --------------------------------------------------------------- compare */

function compareSources() {
  const sources = new Map();
  state.samples.forEach((sample) => {
    sources.set(sample.wallet, {
      wallet: sample.wallet,
      label: sample.name,
      curve: sample.curve || [],
      fidelity: sample.fidelity,
      coverage: sample.coverage_pct,
      archetype: sample.archetype || "",
      stamp: sample.stamp,
      p0: sample.p0,
      p30: sample.p30,
    });
  });
  (state.scan?.wallets || []).forEach((row) => {
    if (sources.has(row.wallet)) return;
    sources.set(row.wallet, {
      wallet: row.wallet,
      label: row.label || "Top trader",
      curve: row.curve || [],
      fidelity: row.fidelity_pct,
      coverage: row.coverage_pct,
      archetype: row.archetype || "",
      stamp: row.stamp,
      p0: row.return_0s_pct,
      p30: row.return_30s_pct,
    });
  });
  return [...sources.values()];
}

function compareValues() {
  if (!state.compare) return [];
  return D.map((delay) => {
    const point = (state.compare.curve || []).find((item) => Number(item.delay) === delay);
    if (!point || point.total_pct == null) return null;
    return Number(point.total_pct) - state.cost;
  });
}

function renderCompareOptions() {
  const select = $("#cmp");
  if (!select) return;
  const sources = compareSources().filter((source) => source.wallet !== state.analysis?.wallet);
  if (state.compare && !sources.some((source) => source.wallet === state.compare.wallet)) {
    state.compare = null;
  }
  if (state.compare) {
    const fresh = sources.find((source) => source.wallet === state.compare.wallet);
    if (fresh) state.compare = fresh;
  }
  select.innerHTML =
    '<option value="">None</option>' +
    '<option value="__preset__">Hero vs Survivor…</option>' +
    sources
      .map((source) => `<option value="${esc(source.wallet)}">${esc(source.label)} · ${esc(shortAddr(source.wallet))}</option>`)
      .join("");
  select.value = state.compare?.wallet || "";
}

function setCompare(wallet) {
  const source = compareSources().find((item) => item.wallet === wallet) || null;
  state.compare = source && state.analysis?.wallet !== source.wallet ? source : null;
  $("#cmp").value = state.compare?.wallet || "";
  renderCompare();
  animateTo(effective(), 0);
}

function comparisonText(entry, values, fidelity, coverage, stamp) {
  const be = breakevenFor(values);
  return `${fp(values[0])} · ${fp(values[2])} · BE ${be.short} · ${esc(entry.archetype || "Unrated")} · ${stamp}`;
}

function renderCompare() {
  const row = $("#cmprow");
  if (!row) return;
  if (!state.compare || !state.analysis) {
    row.hidden = true;
    return;
  }
  row.hidden = false;
  const activeLabel = state.currentSample?.name || state.currentLabel || shortAddr(state.analysis.wallet);
  const activeValues = effective();
  const activeStamp = verdictLabel(stampInfo(activeValues[0], activeValues[2], state.st.f, state.coverage).key, activeValues[0]);
  const compareVals = compareValues();
  const compareStamp = verdictLabel(
    stampInfo(compareVals[0], compareVals[2], state.compare.fidelity, state.compare.coverage || 0).key,
    compareVals[0]
  );
  $("#cmpA").className = "cmpwallet";
  $("#cmpA").innerHTML =
    `<i></i><b>${esc(activeLabel)}</b><span>${comparisonText({ archetype: state.archetype?.label }, activeValues, state.st.f, state.coverage, activeStamp)}</span>`;
  $("#cmpB").className = "cmpwallet dash";
  $("#cmpB").innerHTML =
    `<i></i><b>${esc(state.compare.label)}</b><span>${comparisonText(state.compare, compareVals, state.compare.fidelity, state.compare.coverage, compareStamp)}</span>`;
}

function presetCompare() {
  const hero = state.samples.find((sample) => sample.role === "hero");
  const survivor = state.samples.find((sample) => sample.role === "survivor");
  let target = null;
  if (state.analysis?.wallet === hero?.wallet) target = survivor || state.samples.find((sample) => sample.wallet !== hero.wallet);
  else if (state.analysis?.wallet === survivor?.wallet) target = hero;
  else target = survivor || hero || state.samples.find((sample) => sample.wallet !== state.analysis?.wallet);
  if (target) setCompare(target.wallet);
}

/* ------------------------------------------------------------- guardrails */

function computeGuardrailsJSON() {
  if (!state.analysis) return null;
  const values = effective();
  const p0 = values[0];
  const p30 = values[2];
  const fidelity = state.st.f || 0;
  const be = breakevenFor(values);
  const stampKey = stampInfo(p0, p30, fidelity, state.coverage).key;
  let maxDelay = 0;
  if (p0 != null && p0 > 0) {
    if (be.kind === "survives") maxDelay = 600;
    else if (be.kind === "dies") maxDelay = Math.max(0, Math.floor(be.seconds * 0.6));
  }
  const maxExtra = stampKey === "COPYABLE" ? Math.max(0, (p30 == null ? 0 : p30) - fidelity) : 0;
  const breakevenS =
    be.kind === "dies" ? Number(be.seconds.toFixed(1)) : be.kind === "survives" ? 600 : be.kind === "negative_at_zero" ? 0 : null;
  const row = rowForDelay(state.paper.delay);
  const measured = (row?.fills || []).map(fillReserve);
  const reserves = measured.map((item) => item[0]).filter((value) => value > 0);
  const medianReserve = median(reserves);
  return {
    wallet: state.analysis.wallet,
    stamp: verdictLabel(stampKey, p0),
    archetype: state.archetype?.label || "Unrated",
    copy_allowed: stampKey === "COPYABLE",
    max_delay_s: maxDelay,
    max_extra_cost_pct: Number(maxExtra.toFixed(2)),
    breakeven_s: breakevenS,
    coverage_pct: Number(state.coverage.toFixed(2)),
    analyzed_at: state.analysis.analyzed_at,
    cost_pct: state.cost,
    copy_delay_s: state.paper.delay,
    liquidity: {
      fills_total: measured.length,
      fills_with_reserve: reserves.length,
      reserves_direct: measured.filter((item) => item[1] === "reserve").length,
      reserves_derived: measured.filter((item) => item[1] === "derived").length,
      median_reserve_usd: medianReserve == null ? null : Number(medianReserve.toFixed(2)),
    },
    note: "Heuristic caps from the replayed curve and pool depth; not financial advice.",
  };
}

function renderGuardrails() {
  const grid = $("#guardgrid");
  if (!grid) return;
  const guards = computeGuardrailsJSON();
  if (!guards) {
    grid.innerHTML = "";
    $("#guardnote").textContent = "";
    return;
  }
  grid.innerHTML = `
    <div><span>Copy allowed</span><b class="${guards.copy_allowed ? "pos" : "neg"}">${guards.copy_allowed ? "YES" : "NO"}</b></div>
    <div><span>Max delay</span><b>${guards.max_delay_s}s</b></div>
    <div><span>Max extra cost</span><b>${guards.max_extra_cost_pct.toFixed(2)}%</b></div>`;
  const be = breakevenFor(effective());
  $("#guardnote").textContent =
    `${be.label} · coverage ${guards.coverage_pct.toFixed(0)}% · ` +
    (guards.liquidity.median_reserve_usd
      ? `median pool depth $${Math.round(guards.liquidity.median_reserve_usd).toLocaleString("en-US")}`
      : "pool depth unavailable");
}

function copyGuardrails() {
  const guards = computeGuardrailsJSON();
  if (!guards) {
    setNote("Load a wallet before copying guardrails.", "err");
    return;
  }
  navigator.clipboard
    .writeText(JSON.stringify(guards, null, 2))
    .then(() => setNote("Guardrails JSON copied.", "ok"))
    .catch(() => setNote("Clipboard unavailable; open Details and select the values.", "err"));
}

function csvCell(value) {
  const text = value == null ? "" : String(value);
  return /[",\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
}

function downloadCsv(name, rows) {
  const csv = "﻿" + rows.map((row) => row.map(csvCell).join(",")).join("\n");
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
  const link = document.createElement("a");
  link.download = name;
  link.href = URL.createObjectURL(blob);
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 4000);
}

function exportCurveCsv() {
  if (!state.analysis) {
    setNote("Load a wallet before exporting trades.", "err");
    return;
  }
  const rows = [["delay_s", "total_pct", "coverage_pct", "trades_priced", "unpriced"]];
  (state.analysis.results || []).forEach((row) => {
    rows.push([row.delay, row.total_pct, row.coverage_pct, row.trades_priced, row.unpriced]);
  });
  downloadCsv(`afterglow-curve-${shortAddr(state.analysis.wallet).replace("…", "")}.csv`, rows);
  setNote("Delay curve exported.", "ok");
}

function exportScanCsv() {
  if (!state.scan || !state.scan.ready) {
    setNote("Market Scan is not ready to export yet.", "err");
    return;
  }
  const rows = [
    ["wallet", "label", "token", "stamp", "archetype", "return_0s_pct", "return_30s_pct", "kept_30s_pct", "breakeven_s", "coverage_pct", "extra_cost_pct"],
  ];
  scanRows().forEach((row) => {
    const be = row._be;
    const beSeconds = be.kind === "dies" ? Number(be.seconds.toFixed(1)) : be.kind === "survives" ? 600 : be.kind === "negative_at_zero" ? 0 : "";
    rows.push([
      row.wallet,
      row.label,
      row.token,
      verdictLabel(row._stamp.key, row._p0),
      row.archetype || "",
      row._p0,
      row._p30,
      msKeptDisplay(row._p0, row._p30),
      beSeconds,
      row.coverage_pct,
      state.cost,
    ]);
  });
  downloadCsv(`afterglow-market-scan-${new Date().toISOString().slice(0, 10)}.csv`, rows);
  setNote(`${scanNote()} · leaderboard exported.`, "ok");
}

/* -------------------------------------------------------------- market scan */

let sparkSeq = 0;

function sparkline(values, width = 64, height = 22) {
  const finite = (values || []).filter((value) => value != null);
  if (!finite.length) return `<span class="spark spark-empty" aria-hidden="true"></span>`;
  const maxAbs = Math.max(0.5, ...finite.map(Math.abs));
  const source = values.length > 1 ? values : [values[0], values[0]];
  const step = width / (source.length - 1);
  const points = [];
  source.forEach((value, index) => {
    if (value == null) return;
    points.push([index * step, height / 2 - (value / maxAbs) * (height / 2 - 2)]);
  });
  const id = `sp${++sparkSeq}`;
  const path = points.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
  const last = points[points.length - 1];
  const tone = source[source.length - 1] >= 0 ? "#2EC27E" : "#DF5360";
  return `<svg class="spark" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" aria-hidden="true"><defs><linearGradient id="${id}" x1="0" y1="0" x2="${width}" y2="0"><stop offset="0" stop-color="#2EC27E"/><stop offset=".5" stop-color="#D8962E"/><stop offset="1" stop-color="#DF5360"/></linearGradient></defs><line x1="0" y1="${height / 2}" x2="${width}" y2="${height / 2}" stroke="rgba(255,255,255,.13)" stroke-dasharray="2 3"/><path d="${path}" fill="none" stroke="url(#${id})" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/><circle cx="${last[0].toFixed(1)}" cy="${last[1].toFixed(1)}" r="2" fill="${tone}"/></svg>`;
}

function scanRows() {
  if (!state.scan || !Array.isArray(state.scan.wallets)) return [];
  const curated = new Set(state.samples.map((sample) => sample.wallet));
  return state.scan.wallets
    .filter((row) => state.scan.source === "benchmarks" || !curated.has(row.wallet))
    .map((row) => {
    const p0 = net(numberOrNull(row.return_0s_pct));
    const p30 = net(numberOrNull(row.return_30s_pct));
    const curve = D.map((delay) => {
      const point = (row.curve || []).find((item) => Number(item.delay) === delay);
      return point && point.total_pct != null ? net(Number(point.total_pct)) : null;
    });
    const stamp = stampInfo(p0, p30, row.fidelity_pct, row.coverage_pct || 0);
    const be = breakevenFor(curve);
    const loss = p0 == null || p30 == null ? null : p30 - p0;
    return { ...row, _p0: p0, _p30: p30, _stamp: stamp, _be: be, _loss: loss, _curve: curve };
    });
}

function scanAggregate(rows) {
  const judged = rows.filter((row) => row._p30 != null);
  const negative = judged.filter((row) => row._p30 <= 0);
  return {
    total: judged.length,
    negative: negative.length,
    positive: judged.length - negative.length,
    copyable: judged.filter((row) => isCopyable(row._stamp)).length,
    median: median(judged.map((row) => row._p30)),
  };
}

let scanBigRec = null;

function setScanBig(count, total) {
  const node = $("#scanbig");
  if (!node || count == null) return;
  if (scanBigRec && scanBigRec.target === count && scanBigRec.total === total) return;
  const from = scanBigRec ? scanBigRec.cur : 0;
  if (scanBigRec) {
    cancelAnimationFrame(scanBigRec.raf);
    clearTimeout(scanBigRec.guard);
  }
  const record = { target: count, total, cur: count, raf: 0, guard: 0, done: false };
  scanBigRec = record;
  const text = (v) => `${Math.round(v)} of ${total}`;
  if (from === count || motionOff()) {
    node.textContent = text(count);
    return;
  }
  const finish = () => {
    if (record.done) return;
    record.done = true;
    record.cur = count;
    node.textContent = text(count);
  };
  record.cur = from;
  record.guard = setTimeout(finish, 900);
  const start = performance.now();
  const tick = (now) => {
    if (record.done) return;
    const t = Math.min((now - start) / 700, 1);
    const eased = 1 - Math.pow(1 - t, 3);
    record.cur = from + (count - from) * eased;
    node.textContent = text(record.cur);
    if (t < 1) {
      record.raf = requestAnimationFrame(tick);
    } else {
      clearTimeout(record.guard);
      finish();
    }
  };
  record.raf = requestAnimationFrame(tick);
}

function renderScan() {
  const scan = state.scan;
  const rows = scanRows();
  const wrap = $("#scantable");
  const big = $("#scanbig");
  const text = $("#scantext");
  const sub = $("#scansub");
  const refresh = $("#rescan");
  const ready = scan && scan.ready && rows.length;
  const scanning = Boolean(scan && (scan.scanning || scan.progress?.scanning));
  if (refresh) {
    refresh.disabled = scanning;
    refresh.textContent = scanning ? "Scanning…" : "Rescan";
  }

  if (!ready) {
    if (scanBigRec) cancelAnimationFrame(scanBigRec.raf);
    scanBigRec = null;
    const progress = scan?.progress || {};
    const total = progress.total || 0;
    const done = progress.done || 0;
    big.textContent = progress.scanning ? `${done}/${total || "…"}` : "—";
    text.textContent = progress.scanning
      ? "scanning trending Solana traders — the leaderboard appears when the first wallets finish"
      : "the market scan has not run yet";
    sub.textContent = progress.stage === "discovering" ? "Finding top traders on trending tokens…" : "Replaying recent trades at 0s / 30s…";
    wrap.innerHTML = Array.from({ length: 6 })
      .map(() => `<div class="scanrow skelrow"><span></span><span></span><span></span><span></span><span></span><span></span><span></span></div>`)
      .join("");
    $("#scankpis").innerHTML = "";
    $("#survbar").innerHTML = "";
    $("#survlegend").innerHTML = "";
    $("#scanf").textContent =
      [scan?.note, progress.warning].filter(Boolean).join(" ") ||
      "Live scan runs in the background; cached for 6 hours.";
    return;
  }

  const agg = scanAggregate(rows);
  const noun = scan.source === "benchmarks" ? "benchmark wallets" : "trending Solana wallets";
  setScanBig(agg.negative, agg.total);
  text.textContent = `${noun} with a priced 30s fill are unprofitable at a 30s copy delay${state.cost ? ` plus ${state.cost.toFixed(1)}% extra cost` : ""}.`;
  sub.textContent =
    scan.source === "benchmarks"
      ? "Bundled benchmark set"
      : `Cached ${shortDate(scan.updated_at)} · ${(scan.pools_scanned || []).length} pools · ${rows.length} scanned / ${agg.total} judged`;
  const scanWarnings = scan.warnings || [];
  $("#scanf").textContent =
    (scan.note ? `${scan.note} ` : "") +
    (scan.cost_note ? scan.cost_note : "") +
    (scanWarnings.length ? ` · Warning${scanWarnings.length === 1 ? "" : "s"}: ${scanWarnings.join("; ")}` : "");

  const judged = rows.filter((row) => row._p30 != null);
  const counts = { COPYABLE: 0, MARGINAL: 0, UNCOPYABLE: 0 };
  judged.forEach((row) => {
    if (row._stamp.key in counts) counts[row._stamp.key] += 1;
  });
  const withEdge = judged.filter((row) => row._p0 != null && row._p0 > 0 && row._loss != null);
  const medianLoss = median(withEdge.map((row) => row._loss));
  const pools = (scan.pools_scanned || []).length;
  $("#scankpis").innerHTML = [
    ["Pools scanned", pools || "—", scan.source === "benchmarks" ? "bundled set" : "trending Solana"],
    ["Wallets rated", agg.total, `${rows.length} scanned`],
    ["Rated copyable", `${agg.copyable} / ${agg.total}`, "COPYABLE stamp only"],
    ["Median edge lost @ 30s", fpp(medianLoss), "wallets that had a 0s edge"],
  ]
    .map(
      ([label, value, sub]) =>
        `<div class="scan-kpi"><span>${esc(label)}</span><b>${esc(value)}</b><small>${esc(sub)}</small></div>`
    )
    .join("");
  const barTotal = judged.length || 1;
  const tones = { COPYABLE: "c", MARGINAL: "m", UNCOPYABLE: "u" };
  $("#survbar").innerHTML = Object.entries(counts)
    .filter(([, count]) => count > 0)
    .map(
      ([key, count]) =>
        `<i class="${tones[key]}" style="width:${(count / barTotal) * 100}%" title="${key}: ${count}"></i>`
    )
    .join("");
  $("#survlegend").innerHTML = Object.entries(counts)
    .map(([key, count]) => `<span><i class="${tones[key]}"></i>${key} <b>${count}</b></span>`)
    .join("");

  const columns = [
    { key: "wallet", label: "Wallet" },
    { key: "spark", label: "Curve" },
    { key: "_stamp", label: "Verdict" },
    { key: "_p0", label: "0s" },
    { key: "_p30", label: "30s" },
    { key: "_loss", label: "Δ 0s→30s" },
    { key: "_be", label: "Breakeven" },
    { key: "coverage_pct", label: "Coverage" },
  ];
  const { key, dir } = state.scanSort;
  const sorted = [...rows].sort((a, b) => {
    const extract = (row) => {
      if (key === "spark") return 0;
      if (key === "_stamp") return STAMP_RANK[row._stamp.key] ?? 9;
      if (key === "_be") return row._be.seconds ?? (row._be.kind === "negative_at_zero" ? -1 : 1e9);
      if (key === "wallet") return (row.label || row.wallet || "").toLowerCase();
      const value = row[key];
      return value == null ? -Infinity : value;
    };
    const av = extract(a);
    const bv = extract(b);
    if (av === bv) return String(a.wallet).localeCompare(String(b.wallet));
    return (av < bv ? -1 : 1) * (dir === "asc" ? 1 : -1);
  });

  wrap.innerHTML =
    `<div class="scanrow scanhead">${columns
      .map((column) =>
        column.key === "spark"
          ? `<span>${esc(column.label)}</span>`
          : `<button type="button" data-sort="${column.key}" class="${key === column.key ? "on" : ""}">${esc(column.label)}${key === column.key ? (dir === "asc" ? " ↑" : " ↓") : ""}</button>`
      )
      .join("")}</div>` +
    sorted
      .map((row) => {
        const label = row.label || shortAddr(row.wallet);
        const noEdge = row._p0 != null && row._p0 <= 0;
        const stamp = verdictLabel(row._stamp.key, row._p0);
        const stampClass = verdictClass(row._stamp.key, row._p0);
        const archetype = row.archetype || "Unrated";
        const archetypeKey = String(row.archetype_key || "UNKNOWN").toLowerCase();
        const symbol = tokenSymbol(row.token);
        const coverage =
          row._stamp.key === "UNRATED" || row.coverage_pct == null
            ? "n/a"
            : `${Math.round(row.coverage_pct)}%`;
        const markCaveat =
          Number(row.outlier_share) > 0.5 ||
          (Number(row.trades_analyzed) > 0 && Number(row.trades_analyzed) < 5);
        const meta = [
          symbol ? `<span class="tsym">${esc(symbol)}</span>` : "",
          noEdge ? "" : `<em class="badge arch ${esc(archetypeKey)}">${esc(archetype)}</em>`,
          markCaveat ? `<em class="caveat-inline">small sample, mark-driven</em>` : "",
        ].filter(Boolean);
        return `<button type="button" class="scanrow" data-wallet="${esc(row.wallet)}">
          <span class="sw"><b title="${esc(row.wallet)}">${esc(label)}</b><small>${meta.join(" · ")}</small></span>
          <span class="sparkwrap">${sparkline(row._curve)}</span>
          <span class="vcell"><em class="badge ${stampClass}" title="${esc(row._stamp.why)}">${stamp}</em></span>
          <span class="br" aria-hidden="true"></span>
          <span class="mono st ${row._p0 == null ? "" : row._p0 >= 0 ? "pos" : "neg"}" data-l="0s">${fp(row._p0)}</span>
          <span class="mono st ${row._p30 == null ? "" : row._p30 >= 0 ? "pos" : "neg"}" data-l="30s">${fp(row._p30)}</span>
          <span class="mono st ${row._loss == null ? "" : row._loss < 0 ? "neg" : row._loss > 0 ? "pos" : ""}" data-l="Δ 0s→30s">${row._loss == null ? "—" : fpp(row._loss)}</span>
          <span class="mono st" data-l="breakeven">${row._be.short}</span>
          <span class="mono st" data-l="coverage">${coverage}</span>
        </button>`;
      })
      .join("");

  wrap.querySelectorAll("[data-sort]").forEach((button) => {
    button.addEventListener("click", () => {
      const next = button.dataset.sort;
      if (state.scanSort.key === next) {
        state.scanSort.dir = state.scanSort.dir === "asc" ? "desc" : "asc";
      } else {
        state.scanSort = { key: next, dir: next === "wallet" ? "asc" : "desc" };
      }
      renderScan();
    });
  });
  wrap.querySelectorAll("button[data-wallet]").forEach((button) => {
    button.addEventListener("click", () => {
      const row = sorted.find((item) => item.wallet === button.dataset.wallet);
      if (row) applyScanRow(row);
    });
  });
  staggerRows(wrap);
  renderCompareOptions();
}

function staggerRows(wrap) {
  const rows = wrap.querySelectorAll(".scanrow:not(.scanhead)");
  rows.forEach((row, index) => {
    row.classList.add("in");
    row.style.animationDelay = motionOff() ? "0ms" : `${Math.min(index * 30, 450)}ms`;
  });
}

function applyScanRow(row) {
  const result = {
    wallet: row.wallet,
    analyzed_at: row.analyzed_at,
    results: (row.curve || []).map((point) => ({
      delay: point.delay,
      total_pct: point.total_pct,
      coverage_pct: point.coverage_pct,
    })),
    fidelity: { median_error_pct: row.fidelity_pct },
    trades: {
      analyzed: row.trades_analyzed,
      first_ts: row.trades_first_ts,
      last_ts: row.trades_last_ts,
    },
    common: { trades: row.common_trades },
    window: row.window_days ? { days: row.window_days } : null,
    pools_analyzed: row.pools_analyzed ?? null,
    bot: { is_bot_like: row.bot_like },
    outlier: row.outlier_share != null ? { share: Number(row.outlier_share) } : null,
    verdict: row.verdict,
    archetype: row.archetype,
    archetype_key: row.archetype_key,
    archetype_reason: row.archetype_reason,
    served: {
      kind: "cached",
      source: "market_scan",
      as_of: row.analyzed_at,
      cached: true,
    },
    demo: {
      enabled: true,
      label: row.label || row.token || shortAddr(row.wallet),
      token: row.token || "",
      analyzed_at: row.analyzed_at,
    },
  };
  switchView("single", { noAuto: true });
  const sample = state.samples.find((item) => item.wallet === row.wallet) || null;
  applyAnalysis(result, sample);
}

function setMarketCancelVisible(show) {
  const button = $("#msCancel");
  if (button) button.hidden = !show;
}

function clearMarketScan(scan) {
  if (activeScans.market === scan) activeScans.market = null;
  clearTimeout(state.scanTimer);
  state.scanTimer = null;
  setMarketCancelVisible(false);
}

function restoreMarketPrevious(previous) {
  state.scanMode = previous?.scanMode || "snapshot";
  state.snapshotScan = previous?.snapshotScan || null;
  state.scanTries = 0;
  if (previous?.scan) {
    state.scan = previous.scan;
    if (typeof msOnScanData === "function") msOnScanData(previous.scan, { force: false });
  }
  if (state.view === "scan") {
    setScanStatus();
    refreshViewHeadline();
  }
}

function cancelMarketScan() {
  const scan = activeScans.market;
  if (!scan) return false;
  scan.canceled = true;
  activeScans.market = null;
  scan.controller.abort();
  clearTimeout(state.scanTimer);
  state.scanTimer = null;
  setMarketCancelVisible(false);
  restoreMarketPrevious(scan.previous);
  setNote("Scan canceled");
  return true;
}

async function loadScan(force = false, liveView = false, scan = null) {
  if (!scan) clearTimeout(state.scanTimer);
  if (scan && (scan.canceled || activeScans.market !== scan)) return;
  try {
    const url = force
      ? "/api/market-scan?refresh=1"
      : liveView
        ? "/api/market-scan?live=1"
        : "/api/market-scan";
    const data = await fetchJson(url, scan?.controller ? { signal: scan.controller.signal } : undefined);
    if (scan && (scan.canceled || activeScans.market !== scan)) return;
    if (data && data.error) {
      setNote(data.error.message, "err");
      if (typeof msSetBusy === "function") msSetBusy(false);
      if (scan && activeScans.market === scan) clearMarketScan(scan);
      return;
    }
    if (force) state.scanTries = 0;
    if (data && data.pinned) {
      state.snapshotScan = data;
      state.scanMode = "snapshot";
    } else if (force || liveView) {
      state.scanMode = "live";
    } else if (data && data.source === "benchmarks") {
      state.scanMode = "benchmarks";
    } else if (data && !state.scanMode) {
      state.scanMode = "live";
    }
    state.scan = data;
    if (typeof msOnScanData === "function") msOnScanData(data, { force });
    if (state.view === "scan") {
      setScanStatus();
      setNote(scanNote());
      refreshViewHeadline();
    }
    const livePoll = state.scanMode === "live";
    if (!data.ready && state.view === "scan" && state.scanTries < 480) {
      const stage = data.progress && data.progress.stage;
      if (stage !== "error") {
        state.scanTries += 1;
        state.scanTimer = setTimeout(() => loadScan(false, livePoll, scan), 2500);
      } else if (scan && activeScans.market === scan) {
        clearMarketScan(scan);
      }
    } else if (scan && activeScans.market === scan) {
      clearMarketScan(scan);
    }
    if (data.ready) state.scanTries = 0;
  } catch (error) {
    if (scan && (scan.canceled || isCancelError(error, scan.controller.signal))) return;
    setNote(error.message, "err");
    if (typeof msSetBusy === "function") msSetBusy(false);
    if (scan && activeScans.market === scan) clearMarketScan(scan);
    if (!state.scan && typeof msSetScanError === "function") msSetScanError("Could not reach the Market Scan endpoint.");
  }
}

const VIEW_TOP = {
  scan: { key: "scan", title: "Market Scan", kicker: "AFTERGLOW / SCAN REPORT", panel: "scanview" },
  token: { key: "token", title: "Token Scan", kicker: "AFTERGLOW / TOKEN REPORT", panel: "tokenview" },
  single: { key: "wallet", title: "Wallet", kicker: "AFTERGLOW / WALLET REPORT", panel: "dash" },
  methodology: { key: "methodology", title: "Methodology", kicker: "AFTERGLOW / METHODOLOGY", panel: "methodview" },
};

function switchView(view, opts) {
  opts = opts || {};
  if (!VIEW_TOP[view]) view = "scan";
  if (state.view === "scan" && view !== "scan" && typeof msOnLeaveScan === "function") msOnLeaveScan();
  state.view = view;
  if (view !== "token") clearTimeout(state.token.timer);
  const meta = VIEW_TOP[view];
  document.querySelectorAll(".navitem[data-view]").forEach((link) => {
    const on = link.dataset.view === meta.key;
    link.classList.toggle("active", on);
    if (on) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  ["scanview", "tokenview", "dash", "methodview"].forEach((id) => {
    const node = document.getElementById(id);
    if (node) node.hidden = id !== meta.panel;
  });
  const title = $("#viewTitle");
  if (title) {
    title.textContent = meta.title;
    title.dataset.kicker = meta.kicker;
  }
  const panel = document.getElementById(meta.panel);
  if (!motionOff() && panel) {
    panel.classList.remove("v-enter");
    void panel.offsetWidth;
    panel.classList.add("v-enter");
  }
  if (view === "scan") {
    if (typeof msEnterScan === "function") msEnterScan();
    setScanStatus();
    setNote(scanNote());
    syncUrl("scan");
    if (!state.scan || (!state.scan.ready && state.scanTries < 480)) loadScan(false);
    refreshViewHeadline();
  } else if (view === "token") {
    setTokenStatus();
    setNote(tokenNote());
    renderToken();
    syncUrl("token");
    refreshViewHeadline();
    if (!opts.skipTokenLoad && state.token.query && (!state.token.data || state.token.data.query !== state.token.query)) {
      loadTokenScan(state.token.query);
    }
  } else if (view === "methodology") {
    clearTimeout(state.scanTimer);
    setStatus({ cached: false });
    $("#livetext").textContent = "Docs · methodology";
    setNote("Methodology · verdict rules, costs and limits");
    syncUrl("methodology");
    refreshViewHeadline();
  } else {
    clearTimeout(state.scanTimer);
    if (state.served) setStatus(state.served);
    if (state.analysisNote) setNote(state.analysisNote);
    if (!opts.noAuto && !state.analysis && state.samples.length) {
      const hero = state.samples.find((sample) => sample.role === "hero") || state.samples[0];
      loadSample(hero);
    }
    syncUrl("single");
    moveHl();
    refreshViewHeadline();
  }
}

/* --------------------------------------------------------------- token scan */

function usdCompact(value) {
  if (value == null) return "—";
  const number = Number(value);
  if (!Number.isFinite(number)) return "—";
  if (number >= 1e9) return `$${(number / 1e9).toFixed(2)}B`;
  if (number >= 1e6) return `$${(number / 1e6).toFixed(2)}M`;
  if (number >= 1e3) return `$${(number / 1e3).toFixed(1)}K`;
  return `$${number.toFixed(0)}`;
}

const TOKEN_QUOTE_SYMBOLS = new Set([
  "USDC", "USDT", "PYUSD", "USDS", "USDE", "DAI", "FDUSD", "TUSD",
  "USDP", "GUSD", "BUSD", "USDD", "USD1", "USDG", "EURC", "USD",
]);
const TOKEN_QUOTE_MINTS = new Map([
  ["So11111111111111111111111111111111111111112", "SOL"],
  ["EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", "USDC"],
  ["Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB", "USDT"],
  ["2b1kV6DkPAnxd5ixfnxCpjxmKwqjjaYmCZfHsFu24GXo", "PYUSD"],
  ["USDSwr9ApdHk5bvJKMjzff41FfuX8bSxdKcR81vTwcA", "USDS"],
  ["DEkqHyPN7GMRJ5cArtQFAWefqbZKUJ87WTmq2BRYgFhar", "USDE"],
  ["EjmyN6qEC1Tf1JxiG1ae7UTJhUxSwk1TCWNWqxWV4J6o", "DAI"],
]);

function quoteAssetLabel(value) {
  const text = String(value || "").trim().replace(/^\$/, "").trim();
  if (!text) return "";
  if (TOKEN_QUOTE_MINTS.has(text)) return TOKEN_QUOTE_MINTS.get(text);
  const upper = text.toUpperCase();
  if (upper === "SOL" || upper === "WSOL") return "SOL";
  if (TOKEN_QUOTE_SYMBOLS.has(upper)) return upper;
  return "";
}

function quoteAssetMessage(symbol) {
  return `${symbol} is the quote asset of most pools, so there are no '${symbol} buyers' to replay. Try a token like WIF or BONK.`;
}

function tokenEmptyHtml(message) {
  return `<div class="tokenempty"><p>${esc(message)}</p><div class="tokenempty-actions"><button type="button" class="tkpick" data-token="WIF">WIF</button><button type="button" class="tkpick" data-token="BONK">BONK</button></div></div>`;
}

function bindTokenEmptyPicks(root) {
  if (!root) return;
  root.querySelectorAll("button[data-token]").forEach((button) => {
    button.addEventListener("click", () => loadTokenScan(button.dataset.token));
  });
}

function setTokenFailure(error) {
  const message = error?.message || "Token scan failed.";
  state.token.data = null;
  if (/no active pool found/i.test(message)) {
    state.token.error = null;
    state.token.notice = message;
  } else {
    state.token.error = message;
    state.token.notice = null;
  }
}

function tokenDisplaySymbol() {
  const data = state.token.data;
  const token = data?.token || data?.progress?.token || null;
  const raw = String(token?.symbol || "").trim().replace(/^\$+/, "").trim();
  if (raw) {
    if (/^[1-9A-HJ-NP-Za-km-z]{32,44}$/.test(raw)) {
      return `$${shortMint(token?.mint || raw)}`;
    }
    return `$${raw.toUpperCase()}`;
  }
  const mint = String(token?.mint || "").trim();
  if (mint) return `$${shortMint(mint)}`;
  const query = String(state.token.query || "").trim().replace(/^\$+/, "").trim();
  if (!query) return "$?";
  if (/^[1-9A-HJ-NP-Za-km-z]{32,44}$/.test(query) || query.length > 20) {
    return `$${shortMint(query)}`;
  }
  return `$${query.toUpperCase()}`;
}

function tokenPartialBanner(data) {
  if (!data?.partial) return "";
  const replayed = Number(data.replayed ?? 0);
  const total = Number(data.total_traders ?? data.verdict?.scanned ?? replayed);
  const reason =
    data.stop_reason === "rate_limit"
      ? "rate limit reached"
      : data.stop_reason === "time_cap"
        ? "time cap reached"
        : "scan stopped early";
  return `Partial result · ${replayed} of ${total || "…"} traders replayed · ${reason}`;
}

function tokenNote() {
  const token = state.token;
  if (token.notice) return `Token Scan · ${token.notice}`;
  if (!token.query) return "Token Scan · search a symbol or paste a mint";
  const label = tokenDisplaySymbol();
  if (token.error) return `Token Scan · ${label} · ${token.error}`;
  const data = token.data;
  if (!data) return `Token Scan · ${label} · loading…`;
  if (!data.ready) {
    const progress = data.progress || {};
    return `Token Scan · ${label} · scanning ${progress.done || 0}/${progress.total || "…"}…`;
  }
  const partial = tokenPartialBanner(data);
  const verdict = data.verdict || {};
  const stamp = data.served?.note
    ? data.served.note.charAt(0).toLowerCase() + data.served.note.slice(1)
    : `cached · ${shortDate(data.updated_at)}`;
  if (partial) return `Token Scan · ${label} · ${partial} · ${stamp}`;
  if (!Number(verdict.judged || 0)) {
    return `Token Scan · ${label} · no active traders to replay`;
  }
  return `Token Scan · ${label} · ${verdict.survive_5s ?? 0} of ${verdict.judged ?? 0} survive 5s · ${stamp}`;
}

function stopTokenTick() {
  clearInterval(state.token.tick);
  state.token.tick = null;
}

function telemetryElapsed() {
  const token = state.token;
  if (token.elapsedBase == null) return 0;
  return Math.max(0, Math.floor(token.elapsedBase + (Date.now() - token.elapsedAt) / 1000));
}

function noteElapsed(data) {
  const elapsed = data?.progress?.elapsed_s;
  if (elapsed == null) return;
  state.token.elapsedBase = Number(elapsed) || 0;
  state.token.elapsedAt = Date.now();
}

function renderTelemetry(progress = {}) {
  const panel = $("#tktele");
  if (!panel) return;
  const scanning =
    Boolean(state.token.query) &&
    !state.token.notice &&
    !state.token.error &&
    !state.token.data?.ready;
  const cancelBtn = $("#tcancel");
  if (cancelBtn) cancelBtn.hidden = !(scanning && activeScans.token);
  panel.hidden = !scanning;
  if (!scanning) {
    stopTokenTick();
    return;
  }
  const stage = progress.stage || "searching";
  const order = ["searching", "trades", "analyzing"];
  const index = Math.max(0, order.indexOf(stage));
  const done = Number(progress.done) || 0;
  const total = Number(progress.total) || 0;
  const symbol = tokenDisplaySymbol();
  $("#teleheadline").textContent = `Scanning ${symbol} · Replaying 1s candles…`;
  $("#teleelapsed").textContent = `${telemetryElapsed()}s`;
  panel.querySelectorAll("#telestages li").forEach((item, i) => {
    item.classList.toggle("done", stage === "done" || i < index);
    item.classList.toggle("on", stage !== "done" && i === index);
  });
  $("#telecount").textContent = stage === "analyzing" && total ? `${done} / ${total}` : "";
  const pct =
    stage === "searching"
      ? 4
      : stage === "trades"
        ? 12
        : stage === "analyzing"
          ? total
            ? 12 + 88 * Math.min(done / total, 1)
            : 16
          : 100;
  const bar = $("#telebar");
  bar.classList.toggle("warm", stage !== "analyzing");
  bar.classList.toggle("none", stage === "analyzing" && !total);
  $("#telefill").style.width = `${Math.min(Math.max(pct, 3), 100)}%`;
  $("#telepill").textContent = total
    ? `Replayed ${done} of ${total} traders`
    : "Discovering the pool and its active traders";
  $("#teleeta").textContent =
    stage === "analyzing" && total
      ? `${Math.max(total - done, 0)} wallet${total - done === 1 ? "" : "s"} left · 1s candles`
      : "live CoinGecko 1-second candles";
  if (!state.token.tick) {
    state.token.tick = setInterval(() => {
      const node = $("#teleelapsed");
      if (node && !panel.hidden) node.textContent = `${telemetryElapsed()}s`;
    }, 1000);
  }
}

function shortMint(mint) {
  const text = String(mint || "");
  return text.length > 12 ? `${text.slice(0, 4)}…${text.slice(-4)}` : text;
}

const TOKEN_LOGO_CACHE = new Map();
try {
  const savedLogos = JSON.parse(localStorage.getItem("afterglow.tokenLogos") || "{}");
  Object.entries(savedLogos || {}).forEach(([mint, url]) => {
    if (mint && typeof url === "string" && url) TOKEN_LOGO_CACHE.set(mint, url);
  });
} catch (error) {
  /* storage unavailable — logos still use the browser cache */
}
const TOKEN_LOGO_PENDING = new Set();
const TOKEN_LOGO_FAILED = new Set();
const TOKEN_LOW_LIQUIDITY_USD = 50_000;
const TOKEN_LOW_VOLUME_USD = 10_000;

function cacheTokenLogo(mint, url) {
  if (!mint || !url) return;
  if (TOKEN_LOGO_CACHE.get(mint) === url) return;
  TOKEN_LOGO_CACHE.set(mint, url);
  try {
    const recent = [...TOKEN_LOGO_CACHE.entries()].slice(-200);
    localStorage.setItem("afterglow.tokenLogos", JSON.stringify(Object.fromEntries(recent)));
  } catch (error) {
    /* ignore storage limits */
  }
}

function tokenLogoUrl(item) {
  if (!item) return "";
  if (item.image_url) {
    cacheTokenLogo(item.mint, item.image_url);
    return item.image_url;
  }
  return item.mint ? TOKEN_LOGO_CACHE.get(item.mint) || "" : "";
}

function tokenInitials(value) {
  const clean = String(value || "").replace(/^\$+/, "").trim();
  if (!clean) return "?";
  const parts = clean.split(/[\s._-]+/).filter(Boolean);
  if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
  return clean.slice(0, 2).toUpperCase();
}

function tokenIsLowLiquidity(item) {
  const liq = Number(item?.liquidity_usd);
  const vol = Number(item?.volume_24h_usd);
  if (!Number.isFinite(liq) || liq < TOKEN_LOW_LIQUIDITY_USD) return true;
  if (!Number.isFinite(vol) || vol < TOKEN_LOW_VOLUME_USD) return true;
  return false;
}

function paintTokenLogo(host, item) {
  if (!host) return;
  const url = tokenLogoUrl(item);
  const initials = tokenInitials(item?.symbol || item?.name || "?");
  const fallback = () => {
    host.innerHTML = "";
    const node = document.createElement("span");
    node.className = "tokenlogo-initials";
    node.textContent = initials;
    host.appendChild(node);
  };
  if (!url) {
    fallback();
    return;
  }
  host.innerHTML = "";
  const img = document.createElement("img");
  img.width = 24;
  img.height = 24;
  img.alt = "";
  img.loading = "lazy";
  img.decoding = "async";
  img.src = url;
  img.addEventListener("error", fallback);
  host.appendChild(img);
}

function ensureTokenLogo(item) {
  if (!item?.mint || tokenLogoUrl(item)) return;
  if (TOKEN_LOGO_PENDING.has(item.mint) || TOKEN_LOGO_FAILED.has(item.mint)) return;
  TOKEN_LOGO_PENDING.add(item.mint);
  fetchJson(`/api/token-suggest?q=${encodeURIComponent(item.mint)}`)
    .then((data) => {
      const hit = (data.tokens || []).find((row) => row.mint === item.mint);
      if (!hit?.image_url) {
        TOKEN_LOGO_FAILED.add(item.mint);
        return;
      }
      cacheTokenLogo(item.mint, hit.image_url);
      if (state.token.data?.token?.mint === item.mint) {
        const token = state.token.data.token;
        token.image_url = hit.image_url;
        paintTokenLogo($("#tklogo"), token);
      }
    })
    .catch(() => {
      TOKEN_LOGO_FAILED.add(item.mint);
    })
    .finally(() => TOKEN_LOGO_PENDING.delete(item.mint));
}

function closeTokenSuggest() {
  const box = $("#tsug");
  if (!box) return;
  box.hidden = true;
  box.innerHTML = "";
  state.token.suggest.items = [];
  state.token.suggest.index = -1;
  $("#tsq").setAttribute("aria-expanded", "false");
}

function renderTokenSuggest(items) {
  const box = $("#tsug");
  const suggest = state.token.suggest;
  suggest.items = items;
  suggest.index = -1;
  if (!items.length) {
    closeTokenSuggest();
    return;
  }
  items.forEach((item) => {
    if (item.image_url) cacheTokenLogo(item.mint, item.image_url);
  });
  box.innerHTML = items
    .map((item, index) => {
      const rawSymbol = String(item.symbol || "").trim();
      const symbolLabel = rawSymbol ? `$${rawSymbol.replace(/^\$+/, "").toUpperCase()}` : "—";
      const name = item.name || rawSymbol || "Unknown token";
      const low = tokenIsLowLiquidity(item);
      const verified = Boolean(item.verified || item.coingecko_coin_id);
      const vol = Number(item.volume_24h_usd);
      const liq = Number(item.liquidity_usd);
      return `<button type="button" role="option" class="tsugitem${low ? " low" : ""}" data-i="${index}">
        <span class="tokenlogo tsuglogo" data-logo-index="${index}" aria-hidden="true"></span>
        <span class="tsugmain">
          <span class="tsugline1">
            <span class="tsugname">${esc(name)}</span>
            <span class="tsugsym">${esc(symbolLabel)}</span>
            ${verified ? '<span class="tsugverify" title="Verified on CoinGecko"><i>✓</i><span class="tsugverify-text"> Verified on CoinGecko</span></span>' : ""}
          </span>
          <span class="tsugline2 mono">
            <span class="tsugmint">${esc(shortMint(item.mint))}</span>
            ${low ? '<span class="tsuglow">Low liquidity</span>' : ""}
          </span>
        </span>
        <span class="tsugmetrics mono">Top pool · Vol 24h ${esc(Number.isFinite(vol) && vol > 0 ? usdCompact(vol) : "—")} · Liq ${esc(Number.isFinite(liq) && liq > 0 ? usdCompact(liq) : "—")}</span>
      </button>`;
    })
    .join("");
  box.hidden = false;
  $("#tsq").setAttribute("aria-expanded", "true");
  box.querySelectorAll(".tsuglogo").forEach((logo) => {
    const item = items[Number(logo.dataset.logoIndex)];
    paintTokenLogo(logo, item);
  });
  box.querySelectorAll(".tsugitem").forEach((button) => {
    button.addEventListener("click", () => pickTokenSuggest(Number(button.dataset.i)));
  });
}

function pickTokenSuggest(index) {
  const item = state.token.suggest.items[index];
  if (!item) return;
  closeTokenSuggest();
  loadTokenScan(item.mint);
  $("#tsq").value = item.symbol || item.mint;
}

function moveTokenSuggest(delta) {
  const suggest = state.token.suggest;
  if (!suggest.items.length) return;
  suggest.index = (suggest.index + delta + suggest.items.length) % suggest.items.length;
  const buttons = $("#tsug").querySelectorAll(".tsugitem");
  buttons.forEach((button, index) => button.classList.toggle("on", index === suggest.index));
  const active = $("#tsug").querySelector(".tsugitem.on");
  if (active) active.scrollIntoView({ block: "nearest" });
}

async function fetchTokenSuggest(value) {
  const query = String(value || "").trim().replace(/^\$/, "").trim();
  const suggest = state.token.suggest;
  if (query.length < 2) {
    closeTokenSuggest();
    return;
  }
  const seq = ++suggest.seq;
  try {
    const data = await fetchJson(`/api/token-suggest?q=${encodeURIComponent(query)}`);
    if (seq !== suggest.seq || state.view !== "token") return;
    if (document.activeElement !== $("#tsq")) return;
    renderTokenSuggest(data.tokens || []);
  } catch (error) {
    if (seq === suggest.seq) closeTokenSuggest();
  }
}

function setTokenStatus() {
  const data = state.token.data;
  const live = $("#live");
  const text = $("#livetext");
  if (state.token.notice) {
    live.classList.add("demo");
    text.textContent = "Token Scan";
    live.title = state.token.notice;
    return;
  }
  if (state.token.error) {
    live.classList.add("demo");
    text.textContent = "Token Scan";
    live.title = state.token.error;
    return;
  }
  if (data?.ready && data.updated_at) {
    setStatus({ cached: true, as_of: data.updated_at });
    return;
  }
  if (data && !data.ready) {
    live.classList.remove("demo");
    text.textContent = "Live scan";
    live.title = "A live Token Scan is building.";
    return;
  }
  setStatus({ cached: false });
}

function tokenRows() {
  const data = state.token.data;
  if (!data) return [];
  const source =
    Array.isArray(data.traders) && data.traders.length
      ? data.traders
      : !data.ready && Array.isArray(data.progress?.traders)
        ? data.progress.traders
        : [];
  if (!data.ready && !source.length) return [];
  return source.map((row, index) => {
    const p0 = net(numberOrNull(row.net_0s));
    const p5 = net(numberOrNull(row.net_5s));
    const p30 = net(numberOrNull(row.net_30s));
    const results = row.analysis?.results || [];
    const curve = D.map((delay) => {
      const point = results.find((item) => Number(item.delay) === delay);
      return point && point.total_pct != null ? net(Number(point.total_pct)) : null;
    });
    const fidelity = numberOrNull(row.analysis?.fidelity?.median_error_pct);
    const stamp = stampInfo(p0, p30, fidelity, row.coverage_pct || 0);
    return {
      ...row,
      _p0: p0,
      _p5: p5,
      _p30: p30,
      _curve: curve,
      _be: breakevenFor(curve),
      _stamp: stamp,
      _index: index,
    };
  });
}

function tokenVerdict(rows, options = {}) {
  const partial = Boolean(options.partial);
  const judged = rows.filter((row) => row._p5 != null && row._p30 != null);
  const survive5 = judged.filter((row) => row._p5 > 0).length;
  const survive30 = judged.filter((row) => row._p30 > 0).length;
  const symbol = tokenDisplaySymbol();
  if (!judged.length) {
    if (partial) {
      return {
        label: `Replaying active traders on ${symbol}…`,
        tone: "muted",
        survive5: 0,
        survive30: 0,
        judged: 0,
        partial: true,
      };
    }
    return {
      label: `No active traders with priced swaps on ${symbol} — try a more active token like WIF or BONK.`,
      tone: "muted",
      survive5: 0,
      survive30: 0,
      judged: 0,
    };
  }
  let label = `${survive5} of ${judged.length} active traders on ${symbol} survive a 5s copy delay`;
  if (partial) {
    label += " so far";
  } else if (survive5 === 0) {
    const bots = rows.filter((row) => row.bot_like).length;
    label +=
      bots * 2 >= judged.length
        ? " — mostly bot/MEV flow"
        : " — no copyable edge in this sample";
  }
  return {
    label,
    tone: survive5 === 0 ? (partial ? "warn" : "bad") : survive5 < judged.length ? "warn" : "good",
    survive5,
    survive30,
    judged: judged.length,
    partial,
  };
}

function renderTokenLed(rows, verdict) {
  const cells = $("#tkledcells");
  const label = $("#tkledlabel");
  if (!cells) return;
  const judged = rows.filter((row) => row._p5 != null).slice(0, 10);
  cells.innerHTML = Array.from({ length: 10 })
    .map((_, index) => {
      const row = judged[index];
      if (!row) return "<i></i>";
      const tone = row._p5 > 0 ? "em" : row._stamp.key === "MARGINAL" ? "am" : "cr";
      return `<i class="on ${tone}" title="${esc(shortAddr(row.wallet))}"></i>`;
    })
    .join("");
  if (label) {
    label.textContent = verdict.judged
      ? `${verdict.survive5} of ${verdict.judged} lit · 5s copy-delay survival`
      : verdict.partial
        ? "replaying traders…"
        : "no active traders with priced swaps";
  }
}

function tokenTableRow(row) {
  const archetype = row.archetype || "Unrated";
  const archetypeKey = String(row.archetype_key || "UNKNOWN").toLowerCase();
  const noEdge = row._p0 != null && row._p0 <= 0;
  const beShort = noEdge ? "—" : row._be.short;
  const stamp = verdictLabel(row._stamp.key, row._p0);
  const stampClass = verdictClass(row._stamp.key, row._p0);
  const symbol = tokenSymbol(row.token || state.token.data?.token?.symbol);
  const coverage =
    row._stamp.key === "UNRATED" || row.coverage_pct == null
      ? "n/a"
      : `${Math.round(row.coverage_pct)}%`;
  const markCaveat =
    Number(row.outlier_share ?? row.analysis?.outlier?.share) > 0.5 ||
    (Number(row.trades_analyzed) > 0 && Number(row.trades_analyzed) < 5);
  const meta = [
    symbol ? `<span class="tsym">${esc(symbol)}</span>` : "",
    noEdge ? "" : `<em class="badge arch ${esc(archetypeKey)}">${esc(archetype)}</em>`,
    markCaveat ? `<em class="caveat-inline">small sample, mark-driven</em>` : "",
  ].filter(Boolean);
  return `<button type="button" class="scanrow tokenrow" data-token-index="${row._index}">
    <span class="sw"><b title="${esc(row.wallet)}">${esc(shortAddr(row.wallet))}</b><small>${meta.join(" · ")}</small></span>
    <span class="sparkwrap">${sparkline(row._curve)}</span>
    <span class="vcell"><em class="badge ${stampClass}">${stamp}</em></span>
    <span class="br" aria-hidden="true"></span>
    <span class="mono st ${row._p0 == null ? "" : row._p0 >= 0 ? "pos" : "neg"}" data-l="0s">${fp(row._p0)}</span>
    <span class="mono st ${row._p5 == null ? "" : row._p5 >= 0 ? "pos" : "neg"}" data-l="5s">${fp(row._p5)}</span>
    <span class="mono st ${row._p30 == null ? "" : row._p30 >= 0 ? "pos" : "neg"}" data-l="30s">${fp(row._p30)}</span>
    <span class="mono st" data-l="breakeven">${beShort}</span>
    <span class="mono st" data-l="coverage">${coverage}</span>
  </button>`;
}

function renderTokenHead(token) {
  const head = $("#tokenhead");
  if (!head) return;
  head.hidden = false;
  $("#tksym").textContent = tokenDisplaySymbol();
  $("#tkname").textContent = token.name || "";
  const mintNode = $("#tkmint");
  if (mintNode) mintNode.textContent = token.mint ? shortMint(token.mint) : "";
  const logoHost = $("#tklogo");
  if (logoHost) {
    paintTokenLogo(logoHost, token);
    if (!tokenLogoUrl(token)) ensureTokenLogo(token);
  }
  $("#tkliq").textContent = usdCompact(token.liquidity_usd);
  $("#tkvol").textContent = usdCompact(token.volume_24h_usd);
  $("#tkpool").textContent = token.pool ? shortAddr(token.pool) : "—";
  $("#tkpool").title = token.pool || "";
}

function renderTokenTable(rows, { progressive = false } = {}) {
  const table = $("#tokentable");
  if (!table) return;
  if (!rows.length) {
    table.classList.remove("empty");
    table.innerHTML = "";
    return;
  }
  table.classList.remove("empty");
  table.innerHTML =
    `<div class="scanrow scanhead"><span>WALLET</span><span>CURVE</span><span>VERDICT</span><span>0S</span><span>5S</span><span>30S</span><span>BREAKEVEN</span><span>COVERAGE</span></div>` +
    rows.map(tokenTableRow).join("");
  table.querySelectorAll("button[data-token-index]").forEach((button) => {
    button.addEventListener("click", () => {
      const row = rows.find((item) => item._index === Number(button.dataset.tokenIndex));
      if (row) applyTokenRow(row);
    });
  });
  if (!progressive) staggerRows(table);
}

function renderToken() {
  const data = state.token.data;
  const head = $("#tokenhead");
  const table = $("#tokentable");
  const footer = $("#tokenf");
  if (!head || !table) return;
  const rescan = $("#tkrescan");
  if (rescan) {
    const busy = Boolean(state.token.query && data && data.ready === false);
    rescan.disabled = !state.token.query || busy || Boolean(state.token.notice);
    rescan.textContent = busy ? "Scanning…" : "Rescan";
  }
  if (state.view === "token") { setNote(tokenNote()); refreshViewHeadline(); }

  if (state.token.notice) {
    head.hidden = true;
    footer.classList.remove("err");
    renderTelemetry({});
    footer.textContent = "Try WIF or BONK, or search another Solana token.";
    table.classList.add("empty");
    table.innerHTML = tokenEmptyHtml(state.token.notice);
    bindTokenEmptyPicks(table);
    if (state.view === "token") setTokenStatus();
    return;
  }

  if (!data || !data.ready) {
    footer.classList.toggle("err", Boolean(state.token.error));
    if (state.token.error) {
      head.hidden = true;
      table.classList.remove("empty");
      table.innerHTML = "";
      renderTelemetry({});
      footer.textContent = state.token.error;
      return;
    }
    if (state.token.query) {
      const progress = data?.progress || {};
      renderTelemetry(progress);
      const partialToken = data?.token || progress.token || null;
      const partialRows = tokenRows();
      if (partialToken && (partialToken.symbol || partialToken.mint)) {
        renderTokenHead(partialToken);
        const provisional = tokenVerdict(partialRows, { partial: true });
        const verdictNode = $("#tkverdict");
        verdictNode.textContent = provisional.label;
        verdictNode.className = `tkverdict ${provisional.tone}`;
        renderTokenLed(partialRows, provisional);
        renderTokenTable(partialRows, { progressive: true });
        footer.textContent = `Live telemetry above · ${progress.done || 0} of ${progress.total || "…"} traders replayed · rows appear as each replay finishes`;
      } else {
        head.hidden = true;
        table.classList.remove("empty");
        table.innerHTML = "";
        footer.textContent = `Live telemetry above · ranked buyers appear as each replay finishes${data ? "" : " (starting…)"}`;
      }
      return;
    }
    head.hidden = true;
    table.classList.remove("empty");
    table.innerHTML = "";
    renderTelemetry({});
    footer.textContent = "Search a symbol or paste a Solana mint to rank its recent buyers.";
    return;
  }

  footer.classList.remove("err");
  renderTelemetry({ stage: "done" });
  const token = data.token || {};
  const rows = tokenRows();
  const verdict = tokenVerdict(rows);
  const banner = tokenPartialBanner(data);
  renderTokenHead(token);
  const verdictNode = $("#tkverdict");
  verdictNode.textContent = banner ? `${banner} — ${verdict.label}` : verdict.label;
  verdictNode.className = `tkverdict ${banner ? "warn" : verdict.tone}`;
  renderTokenLed(rows, verdict);
  if (!rows.length) {
    table.classList.add("empty");
    table.innerHTML = tokenEmptyHtml(banner || verdict.label);
    bindTokenEmptyPicks(table);
  } else {
    renderTokenTable(rows, { progressive: false });
  }
  const tokenWarnings = data.warnings || [];
  footer.textContent =
    `${banner ? `${banner} · ` : ""}${data.method || "Recent buyers replayed with the copy-delay engine."}` +
    " · Pool lookup: GeckoTerminal" +
    (tokenWarnings.length
      ? ` · Warning${tokenWarnings.length === 1 ? "" : "s"}: ${tokenWarnings.join("; ")}`
      : "");
  if (state.view === "token") {
    setNote(tokenNote());
    setTokenStatus();
    refreshViewHeadline();
  }
}

function applyTokenRow(row) {
  const result = { ...(row.analysis || {}) };
  if (!result.wallet) result.wallet = row.wallet;
  if (!result.trades?.analyzed && row.trades_analyzed != null) {
    result.trades = { ...(result.trades || {}), analyzed: row.trades_analyzed };
  }
  if (!result.outlier && row.outlier_share != null) {
    result.outlier = { share: Number(row.outlier_share) };
  }
  result.demo = {
    enabled: true,
    label: `$${row.token || state.token.data?.token?.symbol || ""}`,
    token: row.token || state.token.data?.token?.symbol || "",
    analyzed_at: result.analyzed_at,
  };
  result.served = {
    kind: "cached",
    source: "token_scan",
    as_of: result.analyzed_at,
    cached: true,
  };
  switchView("single", { noAuto: true });
  applyAnalysis(result, null);
}

function setTokenCancelVisible(show) {
  const button = $("#tcancel");
  if (button) button.hidden = !show;
}

function abortTokenScanQuiet() {
  const scan = activeScans.token;
  if (!scan) return;
  scan.canceled = true;
  activeScans.token = null;
  scan.controller.abort();
  clearTimeout(state.token.timer);
  state.token.timer = null;
  stopTokenTick();
  setTokenCancelVisible(false);
}

function clearTokenScan(scan) {
  if (activeScans.token === scan) activeScans.token = null;
  clearTimeout(state.token.timer);
  state.token.timer = null;
  stopTokenTick();
  setTokenCancelVisible(false);
}

function restoreTokenPrevious(previous) {
  state.token.query = previous?.query ?? "";
  state.token.data = previous?.data ?? null;
  state.token.error = previous?.error ?? null;
  state.token.notice = previous?.notice ?? null;
  state.token.tries = 0;
  state.token.elapsedBase = previous?.elapsedBase ?? 0;
  state.token.elapsedAt = previous?.elapsedAt ?? Date.now();
  const input = $("#tsq");
  if (input) input.value = previous?.inputValue ?? state.token.query;
  renderToken();
  if (state.view === "token") setTokenStatus();
}

function cancelTokenScan() {
  const scan = activeScans.token;
  if (!scan) return false;
  scan.canceled = true;
  state.token.scanSeq += 1;
  activeScans.token = null;
  scan.controller.abort();
  clearTimeout(state.token.timer);
  state.token.timer = null;
  stopTokenTick();
  setTokenCancelVisible(false);
  restoreTokenPrevious(scan.previous);
  setNote("Scan canceled");
  return true;
}

async function requestTokenScan(query, force = false, signal = null) {
  const url = `/api/token-scan?q=${encodeURIComponent(query)}${force ? "&refresh=1" : ""}`;
  return fetchJson(url, signal ? { signal } : undefined);
}

function scheduleTokenPoll(query, scan) {
  clearTimeout(state.token.timer);
  if (state.token.tries >= 240) {
    clearTokenScan(scan);
    renderToken();
    return;
  }
  state.token.tries += 1;
  state.token.timer = setTimeout(() => {
    if (
      activeScans.token === scan &&
      state.token.scanSeq === scan.seq &&
      state.view === "token" &&
      state.token.query === query
    ) {
      pollTokenScan(query, scan);
    }
  }, 1200);
}

async function pollTokenScan(query, scan) {
  if (!scan || activeScans.token !== scan || scan.canceled || state.token.scanSeq !== scan.seq) return;
  try {
    const data = await requestTokenScan(query, false, scan.controller.signal);
    if (scan.canceled || activeScans.token !== scan || state.token.scanSeq !== scan.seq) return;
    if (scan.controller.signal.aborted) throw abortError();
    state.token.data = data;
    state.token.error = null;
    state.token.notice = null;
    noteElapsed(data);
    if (data.ready) clearTokenScan(scan);
    renderToken();
    setTokenStatus();
    if (!data.ready) scheduleTokenPoll(query, scan);
  } catch (error) {
    if (
      scan.canceled ||
      activeScans.token !== scan ||
      state.token.scanSeq !== scan.seq ||
      isCancelError(error, scan.controller.signal)
    )
      return;
    clearTokenScan(scan);
    setTokenFailure(error);
    renderToken();
    setTokenStatus();
    setNote(tokenNote());
  }
}

async function loadTokenScan(value, { force = false } = {}) {
  const query = String(value || "").trim().replace(/^\$/, "");
  if (!query) return;
  const quoteLabel = quoteAssetLabel(query);
  const previous = activeScans.token
    ? activeScans.token.previous
    : {
        query: state.token.query,
        data: state.token.data,
        error: state.token.error,
        notice: state.token.notice,
        inputValue: $("#tsq").value,
        elapsedBase: state.token.elapsedBase,
        elapsedAt: state.token.elapsedAt,
      };
  const retry = Boolean(state.token.error);
  const seq = ++state.token.scanSeq;
  abortTokenScanQuiet();
  state.token.query = query;
  state.token.data = null;
  state.token.error = null;
  state.token.notice = quoteLabel ? quoteAssetMessage(quoteLabel) : null;
  state.token.tries = 0;
  state.token.elapsedBase = 0;
  state.token.elapsedAt = Date.now();
  clearTimeout(state.token.timer);
  state.token.timer = null;
  stopTokenTick();
  $("#tsq").value = query;
  if (state.view !== "token") switchView("token", { skipTokenLoad: true });
  if (quoteLabel) {
    closeTokenSuggest();
    setNote(tokenNote());
    renderToken();
    syncUrl("token");
    setTokenStatus();
    return;
  }
  const controller = new AbortController();
  const scan = { controller, seq, previous, query, canceled: false };
  activeScans.token = scan;
  setTokenCancelVisible(true);
  setNote(tokenNote());
  renderToken();
  syncUrl("token");
  try {
    const data = await requestTokenScan(query, force || retry, controller.signal);
    if (scan.canceled || seq !== state.token.scanSeq) return;
    if (controller.signal.aborted) throw abortError();
    state.token.data = data;
    state.token.error = null;
    state.token.notice = null;
    noteElapsed(data);
    if (data.ready) clearTokenScan(scan);
    renderToken();
    setTokenStatus();
    if (!data.ready) scheduleTokenPoll(query, scan);
  } catch (error) {
    if (scan.canceled || seq !== state.token.scanSeq || isCancelError(error, controller.signal)) return;
    clearTokenScan(scan);
    setTokenFailure(error);
    renderToken();
    setTokenStatus();
    setNote(tokenNote());
  }
}

/* -------------------------------------------------------------- share card */

function roundedRect(ctx, x, y, width, height, radius) {
  ctx.beginPath();
  ctx.moveTo(x + radius, y);
  ctx.arcTo(x + width, y, x + width, y + height, radius);
  ctx.arcTo(x + width, y + height, x, y + height, radius);
  ctx.arcTo(x, y + height, x, y, radius);
  ctx.arcTo(x, y, x + width, y, radius);
  ctx.closePath();
}

function drawCard() {
  if (!state.analysis) return null;
  const canvas = $("#card");
  const ctx = canvas.getContext("2d");
  const W = canvas.width;
  const H = canvas.height;
  const S = 2;
  ctx.setTransform(S, 0, 0, S, 0, 0);
  const w = W / S;
  const h = H / S;

  ctx.fillStyle = "#07080A";
  ctx.fillRect(0, 0, w, h);
  const glow = ctx.createRadialGradient(w * 0.2, h * 0.1, 0, w * 0.2, h * 0.1, w * 0.9);
  glow.addColorStop(0, "rgba(251,191,36,.10)");
  glow.addColorStop(1, "rgba(5,6,8,0)");
  ctx.fillStyle = glow;
  ctx.fillRect(0, 0, w, h);

  ctx.strokeStyle = "rgba(255,255,255,.045)";
  ctx.lineWidth = 1;
  for (let x = 40; x < w; x += 40) {
    ctx.beginPath();
    ctx.moveTo(x, 0);
    ctx.lineTo(x, h);
    ctx.stroke();
  }
  for (let y = 40; y < h; y += 40) {
    ctx.beginPath();
    ctx.moveTo(0, y);
    ctx.lineTo(w, y);
    ctx.stroke();
  }

  // brand
  ctx.strokeStyle = "#e8e8ec";
  ctx.lineWidth = 2.2;
  ctx.beginPath();
  ctx.moveTo(60, 54);
  ctx.bezierCurveTo(78, 54, 84, 62, 92, 72);
  ctx.bezierCurveTo(102, 84, 110, 90, 126, 90);
  ctx.stroke();
  ctx.strokeStyle = "rgba(255,255,255,.3)";
  ctx.lineWidth = 1;
  ctx.setLineDash([2, 2]);
  ctx.beginPath();
  ctx.moveTo(60, 72);
  ctx.lineTo(126, 72);
  ctx.stroke();
  ctx.setLineDash([]);
  ctx.fillStyle = "#ededf0";
  ctx.font = '600 26px "Instrument Sans", "Segoe UI", sans-serif';
  ctx.fillText("Afterglow", 142, 76);
  ctx.fillStyle = "#6b6b76";
  ctx.font = '500 13px "JetBrains Mono", monospace';
  ctx.textAlign = "right";
  ctx.fillText(state.served?.cached ? `CACHED · ${shortDate(state.served.as_of)}` : "LIVE", w - 60, 72);
  ctx.textAlign = "left";

  // verdict stamp
  const values = effective();
  const p0 = values[0];
  const p30 = values[2];
  const stamp = stampInfo(p0, p30, state.st.f, state.coverage);
  const noEdge = p0 != null && p0 <= 0;
  const stampLabel = verdictLabel(stamp.key, p0);
  const colors = {
    COPYABLE: "#2EC27E",
    MARGINAL: "#D8962E",
    UNCOPYABLE: "#DF5360",
    UNRATED: "#8A9099",
  };
  const color = noEdge ? "#DF5360" : colors[stamp.key];
  ctx.fillStyle = "rgba(255,255,255,.035)";
  roundedRect(ctx, 60, 118, 330, 76, 14);
  ctx.fill();
  ctx.strokeStyle = color;
  ctx.globalAlpha = 0.65;
  ctx.stroke();
  ctx.globalAlpha = 1;
  ctx.fillStyle = color;
  ctx.beginPath();
  ctx.arc(92, 156, 6, 0, Math.PI * 2);
  ctx.fill();
  ctx.font = '700 34px "JetBrains Mono", monospace';
  ctx.fillText(stampLabel, 112, 168);
  if (!noEdge) {
    ctx.fillStyle = "#8A9099";
    ctx.font = '500 14px "JetBrains Mono", monospace';
    ctx.fillText((state.archetype?.label || "Unrated").toUpperCase(), 60, 222);
  }

  const sample = state.currentSample;
  const address = shortAddr(state.analysis?.wallet);
  const rawLabel = sample?.base || state.currentLabel || address;
  const unnamed =
    rawLabel === address ||
    rawLabel === state.analysis?.wallet ||
    !rawLabel;
  const title = unnamed ? "Unnamed wallet" : rawLabel;
  const label = title.length > 28 ? `${title.slice(0, 27)}…` : title;
  ctx.fillStyle = "#ededf0";
  ctx.font = '600 44px "Instrument Sans", "Segoe UI", sans-serif';
  ctx.fillText(label, 60, 260);
  ctx.fillStyle = "#8a90a0";
  ctx.font = '400 20px "JetBrains Mono", monospace';
  ctx.fillText(address, 60, 292);

  // stats
  const be = breakevenFor(values);
  const stats = [
    ["0s entry", fp(p0), p0 == null ? "#ededf0" : p0 >= 0 ? "#2EC27E" : "#DF5360"],
    ["30s delay", fp(p30), p30 == null ? "#ededf0" : p30 >= 0 ? "#2EC27E" : "#DF5360"],
    ["Breakeven", be.kind === "dies" ? be.short : be.kind === "survives" ? be.short : be.kind === "negative_at_zero" ? "0s" : "—", be.kind === "survives" ? "#2EC27E" : be.kind === "negative_at_zero" ? "#DF5360" : "#ededf0"],
    ["Extra cost", `${state.cost.toFixed(1)}%`, "#ededf0"],
  ];
  stats.forEach(([name, value, tone], index) => {
    const x = 60 + index * 270;
    ctx.fillStyle = "#6b6b76";
    ctx.font = '500 12px "Instrument Sans", "Segoe UI", sans-serif';
    ctx.fillText(name.toUpperCase(), x, 342);
    ctx.fillStyle = tone;
    ctx.font = '600 40px "JetBrains Mono", monospace';
    ctx.fillText(value, x, 388);
  });

  // curve
  const left = 60;
  const right = w - 60;
  const top = 426;
  const bottom = 524;
  const maxAbs = Math.max(1, ...values.filter((value) => value != null).map(Math.abs), state.st.f);
  const bound = niceBound(maxAbs);
  const xAt = (index) => left + (index * (right - left)) / (D.length - 1);
  const yAt = (value) => top + ((bound - value) / (2 * bound)) * (bottom - top);
  const zero = yAt(0);

  ctx.fillStyle = "rgba(255,255,255,.04)";
  ctx.fillRect(left, yAt(state.st.f), right - left, yAt(-state.st.f) - yAt(state.st.f));
  if (state.st.f > 0) {
    ctx.fillStyle = "#6b6b76";
    ctx.font = '400 11px "JetBrains Mono", monospace';
    ctx.textAlign = "right";
    ctx.fillText(`fidelity ±${state.st.f.toFixed(2)}%`, right, yAt(state.st.f) - 5);
    ctx.textAlign = "left";
  }
  ctx.strokeStyle = "rgba(255,255,255,.28)";
  ctx.setLineDash([4, 5]);
  ctx.beginPath();
  ctx.moveTo(left, zero);
  ctx.lineTo(right, zero);
  ctx.stroke();
  ctx.setLineDash([]);

  ctx.strokeStyle = "#e8e8ec";
  ctx.lineWidth = 2.4;
  ctx.beginPath();
  let open = false;
  values.forEach((value, index) => {
    if (value == null) {
      open = false;
      return;
    }
    const x = xAt(index);
    const y = yAt(value);
    if (!open) {
      ctx.moveTo(x, y);
      open = true;
    } else {
      const prev = values[index - 1];
      const mid = (xAt(index - 1) + x) / 2;
      ctx.bezierCurveTo(mid, yAt(prev), mid, y, x, y);
    }
  });
  ctx.stroke();
  values.forEach((value, index) => {
    if (value == null) return;
    ctx.fillStyle = value >= 0 ? "#2EC27E" : "#DF5360";
    ctx.beginPath();
    ctx.arc(xAt(index), yAt(value), 5, 0, Math.PI * 2);
    ctx.fill();
    ctx.strokeStyle = "#07080A";
    ctx.lineWidth = 2;
    ctx.stroke();
    ctx.fillStyle = "#6b6b76";
    ctx.font = '400 12px "JetBrains Mono", monospace';
    ctx.textAlign = "center";
    ctx.fillText(L[index], xAt(index), bottom + 20);
    ctx.textAlign = "left";
  });

  ctx.fillStyle = "#6b6b76";
  ctx.font = '400 11px "Instrument Sans", "Segoe UI", sans-serif';
  ctx.fillText("Returns: gross, incl. unrealized (mark-to-market)", 60, 574);
  if (state.markDriven) {
    ctx.fillStyle = "#D8962E";
    ctx.font = '500 11px "JetBrains Mono", monospace';
    ctx.textAlign = "right";
    ctx.fillText("small sample, mark-driven", w - 60, 574);
    ctx.textAlign = "left";
  }

  // footer
  ctx.fillStyle = "#ededf0";
  ctx.font = '600 19px "JetBrains Mono", monospace';
  ctx.fillText("afterglow.mk84.business", 60, 606);
  ctx.fillStyle = "#6b6b76";
  ctx.font = '400 12px "Instrument Sans", "Segoe UI", sans-serif';
  ctx.textAlign = "right";
  ctx.fillText(`CoinGecko Onchain · 1s candles · analyzed ${shortDate(state.analysis?.analyzed_at)} · read-only`, w - 60, 606);
  ctx.textAlign = "left";
  return canvas;
}

async function shareCard() {
  if (!state.analysis) {
    setNote("Load a wallet before sharing a card.", "err");
    return;
  }
  if (document.fonts) {
    try {
      await document.fonts.ready;
    } catch (error) {
      /* draw with fallback fonts */
    }
  }
  const canvas = drawCard();
  if (!canvas) return;
  const out = document.createElement("canvas");
  out.width = 1200;
  out.height = 630;
  const octx = out.getContext("2d");
  octx.imageSmoothingEnabled = true;
  octx.imageSmoothingQuality = "high";
  octx.drawImage(canvas, 0, 0, 1200, 630);
  out.toBlob((blob) => {
    if (!blob) return;
    const stamp = $("#stamp").textContent.toLowerCase();
    const link = document.createElement("a");
    link.download = `afterglow-${stamp}-${shortAddr(state.analysis.wallet).replace("…", "")}.png`;
    link.href = URL.createObjectURL(blob);
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 4000);
    setNote("Share card downloaded.", "ok");
  }, "image/png");
}

/* --------------------------------------------------------------- palette */

const palette = $("#pal");
const paletteInput = $("#pi");
const paletteList = $("#pl");
let paletteItems = [];
let paletteSel = 0;

function toggleDetails() {
  const drawer = $("#dr");
  const open = drawer.classList.toggle("open");
  drawer.querySelector("button").setAttribute("aria-expanded", String(open));
}

function scrub(index) {
  if (!state.analysis) return;
  state.hover = clamp(index, 0, D.length - 1);
  state.hx = X(state.hover);
  xhSmooth = state.hx;
  paintCrosshair();
}

function paletteVcls(key, p0) {
  if (p0 != null && p0 <= 0) return "NOEDGE";
  if (key === "UNCOPYABLE") return "UNPROFITABLE";
  if (key === "NOEDGE") return "NOEDGE";
  return String(key || "UNRATED");
}
function paletteSource() {
  const plain = (g, t, hint, k, run) => ({
    g,
    t,
    s: hint || "",
    addr: "",
    token: hint || "",
    verdict: "",
    vcls: "",
    ret: "",
    k: k || "",
    run,
  });
  const wallets = state.samples.map((sample, index) => {
    const key = sample.stamp || stampInfo(sample.p0, sample.p30, sample.fidelity, sample.coverage_pct || 0).key;
    const label = verdictLabel(key, sample.p0);
    return {
      g: "Benchmark wallets",
      t: sample.name,
      s: sample.short,
      addr: sample.short,
      token: "—",
      verdict: label,
      vcls: paletteVcls(key, sample.p0),
      ret: `${fp(sample.p30)} @30s`,
      k: String(index + 1),
      run: () => {
        switchView("single");
        loadSample(sample);
      },
    };
  });
  const scanWallets = (state.scan?.wallets || []).slice(0, 60).map((row) => {
    const p0 = row.return_0s_pct == null ? null : Number(row.return_0s_pct);
    const key = row.stamp || "UNRATED";
    const label = verdictLabel(key, p0);
    return {
      g: "Market Scan wallets",
      t: row.label || row.token || "Wallet",
      s: `${shortAddr(row.wallet)}${row.token ? ` · ${row.token}` : ""}`,
      addr: shortAddr(row.wallet),
      token: row.token || "—",
      verdict: label,
      vcls: paletteVcls(key, p0),
      ret: row.return_30s_pct == null ? "—" : `${fp(Number(row.return_30s_pct))} @30s`,
      k: "",
      run: () => {
        switchView("scan");
        if (typeof msSelectByAddress === "function") msSelectByAddress(row.wallet);
      },
    };
  });
  const typed = (paletteInput?.value || "").trim();
  const analyzeItem = /^[1-9A-HJ-NP-Za-km-z]{32,44}$/.test(typed)
    ? [{
        g: "Analyze",
        t: "Analyze wallet",
        s: typed,
        addr: shortAddr(typed),
        token: typed,
        verdict: "",
        vcls: "",
        ret: "",
        k: "↵",
        run: () => {
          switchView("single");
          loadWallet(typed);
        },
      }]
    : [];
  const scrubItems = [0, 2, 5].map((index) =>
    plain("Scrub", `Inspect ${L[index]} delay`, "Wallet view", "", () => {
      switchView("single");
      scrub(index);
    })
  );
  return [
    ...analyzeItem,
    ...wallets,
    ...scanWallets,
    plain("Views", "Market Scan", "trending traders · wallet × delay · replay", "M", () => switchView("scan")),
    plain("Views", "Token Scan", "rank recent buyers of a Solana token", "T", () => switchView("token")),
    plain("Views", "Wallet", "single-wallet copy-delay dashboard", "", () => switchView("single")),
    plain("Views", "Methodology", "verdict rules, costs and limits", "", () => switchView("methodology")),
    plain("Views", "Share Card (PNG)", "1200×630", "S", shareCard),
    plain("Cost", "Extra cost: raw", "", "", () => setCost(0)),
    plain("Cost", "Extra cost: 0.5%", "", "", () => setCost(0.5)),
    plain("Cost", "Extra cost: 1.0%", "", "", () => setCost(1)),
    plain("Cost", "Extra cost: 2.0%", "", "", () => setCost(2)),
    ...scrubItems,
    plain("Actions", "Toggle details", "Wallet view", "D", () => { switchView("single"); toggleDetails(); }),
    plain("Actions", "Focus wallet search", "", "/", () => { switchView("single"); $("#q")?.focus(); }),
    plain("Actions", "Copy link to this view", "", "", () => {
      if (navigator.clipboard) navigator.clipboard.writeText(location.href);
      setNote("Link copied.", "ok");
    }),
  ];
}

function paintPalette() {
  const query = paletteInput.value.toLowerCase().trim();
  paletteItems = paletteSource().filter((item) =>
    `${item.t} ${item.addr || ""} ${item.token || ""} ${item.verdict || ""} ${item.ret || ""} ${item.s || ""}`
      .toLowerCase()
      .includes(query)
  );
  paletteSel = Math.min(paletteSel, Math.max(paletteItems.length - 1, 0));
  let group = "";
  paletteList.innerHTML = paletteItems.length
    ? paletteItems
        .map((item, index) => {
          const heading = item.g !== group ? `<div class="pg">${(group = item.g)}</div>` : "";
          const pill = item.verdict ? `<span class="pill ${esc(item.vcls || "")}">${esc(item.verdict)}</span>` : "";
          return (
            `${heading}<div class="pi${index === paletteSel ? " sel" : ""}" data-i="${index}" role="option" aria-selected="${index === paletteSel ? "true" : "false"}">` +
            `<span class="p-name">${esc(item.t)}</span>` +
            `<span class="p-addr">${esc(item.addr || "")}</span>` +
            `<span class="p-token">${esc(item.token || "")}</span>` +
            `<span class="p-verdict">${pill}</span>` +
            `<span class="p-return">${esc(item.ret || "")}</span>` +
            `<span class="p-key">${item.k ? `<kbd>${esc(item.k)}</kbd>` : ""}</span>` +
            `</div>`
          );
        })
        .join("")
    : '<div class="pg">No matches</div>';
}

function openPalette() {
  palette.classList.add("on");
  palette.setAttribute("aria-hidden", "false");
  paletteInput.value = "";
  paletteSel = 0;
  paintPalette();
  paletteInput.focus();
}

function closePalette() {
  palette.classList.remove("on");
  palette.setAttribute("aria-hidden", "true");
  paletteInput.blur();
}

function runPaletteSelection() {
  const item = paletteItems[paletteSel];
  if (!item) return;
  closePalette();
  item.run();
}

/* ----------------------------------------------------------------- events */

function bindEvents() {
  $("#sf").addEventListener("submit", (event) => {
    event.preventDefault();
    switchView("single");
    loadWallet($("#q").value.trim());
  });
  const searchBtn = $("#searchBtn");
  if (searchBtn) searchBtn.addEventListener("click", openPalette);
  if (!/Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent)) {
    const kbd = $("#searchKbd");
    if (kbd) kbd.textContent = "Ctrl K";
  }
  $("#dr > button").addEventListener("click", toggleDetails);
  $("#share").addEventListener("click", shareCard);
  document.querySelectorAll("#demopicks [data-demo]").forEach((button) => {
    button.addEventListener("click", () => openDemoPick(button.dataset.demo));
  });
  const rescan = $("#msRescan");
  if (rescan)
    rescan.addEventListener("click", () => {
      if (activeScans.market) return;
      if (typeof msSetBusy === "function") msSetBusy(true);
      state.scanTries = 0;
      const controller = new AbortController();
      const scan = {
        controller,
        canceled: false,
        previous: {
          scan: state.scan,
          scanMode: state.scanMode,
          snapshotScan: state.snapshotScan,
        },
      };
      activeScans.market = scan;
      setMarketCancelVisible(true);
      loadScan(true, false, scan);
    });
  const msCancel = $("#msCancel");
  if (msCancel) msCancel.addEventListener("click", () => cancelMarketScan());
  const wcancel = $("#wcancel");
  if (wcancel) wcancel.addEventListener("click", () => cancelWalletScan());
  const tcancel = $("#tcancel");
  if (tcancel) tcancel.addEventListener("click", () => cancelTokenScan());
  const backToSnapshot = $("#backToSnapshot");
  if (backToSnapshot) backToSnapshot.addEventListener("click", () => msBackToSnapshot());
  const scanCsv = $("#msCsv");
  if (scanCsv) scanCsv.addEventListener("click", exportScanCsv);
  $("#tsf").addEventListener("submit", (event) => {
    event.preventDefault();
    loadTokenScan($("#tsq").value);
  });
  $("#tchips").addEventListener("click", (event) => {
    const chip = event.target.closest("button[data-token]");
    if (chip) loadTokenScan(chip.dataset.token);
  });
  $("#tkrescan").addEventListener("click", () => {
    const query = state.token.query;
    const data = state.token.data;
    if (!query || (data && !data.ready)) return;
    loadTokenScan(query, { force: true });
  });
  const tokenInput = $("#tsq");
  tokenInput.addEventListener("input", () => {
    const suggest = state.token.suggest;
    clearTimeout(suggest.timer);
    const value = tokenInput.value;
    suggest.timer = setTimeout(() => fetchTokenSuggest(value), 250);
  });
  tokenInput.addEventListener("keydown", (event) => {
    const suggest = state.token.suggest;
    if ($("#tsug").hidden) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      moveTokenSuggest(1);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      moveTokenSuggest(-1);
    } else if (event.key === "Enter" && suggest.index >= 0) {
      event.preventDefault();
      pickTokenSuggest(suggest.index);
    } else if (event.key === "Escape") {
      event.preventDefault();
      closeTokenSuggest();
    }
  });
  document.addEventListener("click", (event) => {
    const wrap = document.querySelector(".tsearchwrap");
    if (wrap && !wrap.contains(event.target)) closeTokenSuggest();
  });
  $("#deeper").addEventListener("click", () => {
    if (state.analysis?.wallet) loadWallet(state.analysis.wallet, { deeper: true });
  });
  const unratedExample = $("#unratedExample");
  if (unratedExample)
    unratedExample.addEventListener("click", () => {
      const example = exampleSample();
      if (!example) return;
      switchView("single", { noAuto: true });
      loadSample(example);
    });
  $("#csv").addEventListener("click", exportCurveCsv);
  $("#copyguards").addEventListener("click", copyGuardrails);
  $("#cmp").addEventListener("change", (event) => {
    if (event.target.value === "__preset__") {
      presetCompare();
      return;
    }
    setCompare(event.target.value);
  });
  $("#cmpclear").addEventListener("click", () => setCompare(""));
  document.querySelectorAll(".navitem[data-view]").forEach((link) => {
    link.addEventListener("click", (event) => {
      event.preventDefault();
      const target = link.dataset.view === "wallet" ? "single" : link.dataset.view;
      switchView(target);
    });
  });
  document.querySelectorAll("#cost button").forEach((button) => {
    button.addEventListener("click", () => setCost(Number(button.dataset.cost)));
  });
  paletteInput.addEventListener("input", () => {
    paletteSel = 0;
    paintPalette();
  });
  paletteList.addEventListener("click", (event) => {
    const row = event.target.closest(".pi");
    if (row) {
      paletteSel = Number(row.dataset.i);
      runPaletteSelection();
    }
  });
  paletteList.addEventListener("mousemove", (event) => {
    const row = event.target.closest(".pi");
    if (row && Number(row.dataset.i) !== paletteSel) {
      paletteSel = Number(row.dataset.i);
      paintPalette();
    }
  });
  palette.addEventListener("click", (event) => {
    if (event.target === palette) closePalette();
  });

  addEventListener("keydown", (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
      event.preventDefault();
      palette.classList.contains("on") ? closePalette() : openPalette();
      return;
    }
    if (palette.classList.contains("on")) {
      if (event.key === "Escape") closePalette();
      else if (event.key === "ArrowDown") {
        event.preventDefault();
        paletteSel = (paletteSel + 1) % Math.max(paletteItems.length, 1);
        paintPalette();
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        paletteSel = (paletteSel - 1 + paletteItems.length) % Math.max(paletteItems.length, 1);
        paintPalette();
      } else if (event.key === "Enter") {
        event.preventDefault();
        runPaletteSelection();
      }
      const selected = paletteList.querySelector(".sel");
      if (selected) selected.scrollIntoView({ block: "nearest" });
      return;
    }
    if (event.key === "Escape" && cancelActiveScan()) {
      event.preventDefault();
      return;
    }
    if (/INPUT|TEXTAREA/.test(document.activeElement.tagName) || event.metaKey || event.ctrlKey || event.altKey) {
      return;
    }
    if (event.key >= "1" && event.key <= "5") {
      const sample = state.samples[Number(event.key) - 1];
      if (sample) {
        switchView("single");
        loadSample(sample);
      }
    } else if (event.key.toLowerCase() === "m") {
      switchView("scan");
    } else if (event.key.toLowerCase() === "t") {
      switchView("token");
    } else if (event.key.toLowerCase() === "s" && !event.shiftKey) {
      shareCard();
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      scrub(state.hover + 1);
    } else if (event.key === "ArrowLeft") {
      event.preventDefault();
      scrub(state.hover - 1);
    } else if (event.key.toLowerCase() === "d") {
      toggleDetails();
    } else if (event.key === "/") {
      event.preventDefault();
      if (state.view === "single" && $("#q")) $("#q").focus();
      else openPalette();
    }
  });

  addEventListener("hashchange", () => {
    if (location.hash === "#scan") {
      switchView("scan");
      return;
    }
    const key = location.hash.slice(1);
    const sample = state.samples.find((item) => item.key === key);
    if (sample && sample.key !== state.currentKey) {
      switchView("single");
      loadSample(sample);
    }
  });
  let resizeTimer = null;
  addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      applyViewport();
      moveHl();
      moveViewHl();
      if (typeof msOnResize === "function") msOnResize();
    }, 120);
  });
  if (document.fonts) {
    document.fonts.ready.then(() => {
      applyViewport();
      moveHl();
      moveViewHl();
      if (typeof msOnResize === "function") msOnResize();
    });
  }
}

async function openDemoPick(wallet) {
  const sample = state.samples.find((item) => item.wallet === wallet);
  if (sample) {
    switchView("single");
    await loadSample(sample);
    return;
  }
  let row = (state.scan?.wallets || []).find((item) => item.wallet === wallet);
  if (!row) {
    await loadScan(false);
    row = (state.scan?.wallets || []).find((item) => item.wallet === wallet);
  }
  if (row) applyScanRow(row);
  else setNote("That demo wallet is not in the current Market Scan.", "err");
}

/* ============================================================================
   v10 Market Scan — ported from afterglow-dashboard-v10.html, wired to real
   /api/market-scan data and the app's existing scoring (stampInfo/breakeven).
   ========================================================================== */

const MS_DELAYS = [0, 10, 30, 60, 600];
const MS_RAIL_MAX = Math.log10(1 + MS_DELAYS[MS_DELAYS.length - 1]);
const MS_DURATION = 12000; /* ms for the forward 0s -> 600s sweep; 70% is spent on 0-60s */
const MS_RETURN_MS = 1000; /* ms easing 600s back to 30s after the sweep; ~13s total */
const MS_RETURN_DELAY = 30;
const MS_KF = [
  [0.00, 0],
  [0.23, 10],
  [0.47, 30],
  [0.70, 60],
  [1.00, 600],
];
const MS_SLOPES = (function () {
  const n = MS_KF.length;
  const h = [];
  const delta = [];
  for (let i = 0; i < n - 1; i += 1) {
    h[i] = MS_KF[i + 1][0] - MS_KF[i][0];
    delta[i] = (MS_KF[i + 1][1] - MS_KF[i][1]) / h[i];
  }
  const m = new Array(n).fill(0);
  m[0] = delta[0];
  m[n - 1] = delta[n - 2];
  for (let i = 1; i < n - 1; i += 1) {
    if (delta[i - 1] * delta[i] <= 0) m[i] = 0;
    else {
      const w1 = 2 * h[i] + h[i - 1];
      const w2 = h[i] + 2 * h[i - 1];
      m[i] = (w1 + w2) / (w1 / delta[i - 1] + w2 / delta[i]);
    }
  }
  return m;
})();

function msPchip(x) {
  const kf = MS_KF;
  const m = MS_SLOPES;
  const n = kf.length;
  if (x <= kf[0][0]) return kf[0][1];
  if (x >= kf[n - 1][0]) return kf[n - 1][1];
  let i = 0;
  while (i < n - 2 && x > kf[i + 1][0]) i += 1;
  const h = kf[i + 1][0] - kf[i][0];
  const t = (x - kf[i][0]) / h;
  const t2 = t * t;
  const t3 = t2 * t;
  const h00 = 2 * t3 - 3 * t2 + 1;
  const h10 = t3 - 2 * t2 + t;
  const h01 = -2 * t3 + 3 * t2;
  const h11 = t3 - t2;
  return h00 * kf[i][1] + h10 * h * m[i] + h01 * kf[i + 1][1] + h11 * h * m[i + 1];
}

function msEase(k) {
  if (k <= 0) return 0;
  if (k >= 1) return 1;
  const flat = (x) => x * x * (3 - 2 * x);
  const ein = 0.10;
  const eout = 0.14;
  if (k < ein) return ein * flat(k / ein);
  const end = 1 - eout;
  if (k > end) return end + eout * flat((k - end) / eout);
  return k;
}

function msReplayValueAt(ms) {
  const k = Math.max(0, Math.min(1, ms / MS_DURATION));
  const e = msEase(k);
  const d = msPchip(e);
  return { d, done: k >= 1 };
}

/* ---------- v10 sound: synthesized slot-reel clicks (Web Audio, no assets) ---------- */
const SFX = (function () {
  let ctx = null;
  let master = null;
  let noise = null;
  let on = true;
  let lastTick = 0;
  let lastDelay = null;
  function ensure() {
    if (ctx) return ctx;
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return null;
    try {
      ctx = new AC();
      master = ctx.createGain();
      master.gain.value = 0.38;
      master.connect(ctx.destination);
      const len = Math.floor(ctx.sampleRate * 0.25);
      const buf = ctx.createBuffer(1, len, ctx.sampleRate);
      const d = buf.getChannelData(0);
      let last = 0;
      for (let i = 0; i < len; i += 1) {
        const w = Math.random() * 2 - 1;
        last = (last + 0.05 * w) / 1.05;
        d[i] = last * 2.4;
      }
      noise = buf;
    } catch (e) {
      ctx = null;
    }
    return ctx;
  }
  function resume() {
    const c = ensure();
    if (c && c.state === "suspended") c.resume().catch(function () {});
  }
  function now() {
    return ctx ? ctx.currentTime : 0;
  }
  function envGain(peak, attack, decay, t) {
    const g = ctx.createGain();
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(Math.max(0.0002, peak), t + attack);
    g.gain.exponentialRampToValueAtTime(0.0001, t + attack + decay);
    return g;
  }
  function tone(freq, peak, attack, decay, type, when, dest) {
    if (!on) return;
    const c = ensure();
    if (!c) return;
    const t = when !== undefined ? when : now();
    const o = c.createOscillator();
    o.type = type || "sine";
    o.frequency.setValueAtTime(freq, t);
    const g = envGain(peak, attack, decay, t);
    o.connect(g);
    g.connect(dest || master);
    o.start(t);
    o.stop(t + attack + decay + 0.04);
  }
  function noiseBurst(peak, decay, filterFreq, when, dest) {
    if (!on) return;
    const c = ensure();
    if (!c) return;
    const t = when !== undefined ? when : now();
    const src = c.createBufferSource();
    src.buffer = noise;
    const f = c.createBiquadFilter();
    f.type = "bandpass";
    f.frequency.value = filterFreq || 2400;
    f.Q.value = 1.2;
    const g = envGain(peak, 0.002, decay, t);
    src.connect(f);
    f.connect(g);
    g.connect(dest || master);
    src.start(t);
    src.stop(t + decay + 0.05);
  }
  return {
    get on() {
      return on;
    },
    prewarm: function () {
      ensure();
    },
    unlock: resume,
    toggle: function () {
      on = !on;
      if (on) resume();
      return on;
    },
    reel: function (digit) {
      if (!on) return;
      const t = performance.now();
      if (t - lastTick < 75) return;
      lastTick = t;
      if (!ensure()) return;
      const f = 680 + (digit || 0) * 70;
      noiseBurst(0.026, 0.02, 2600);
      tone(f, 0.028, 0.003, 0.036, "triangle");
    },
    delayTick: function (dd) {
      if (dd === lastDelay) return;
      lastDelay = dd;
      if (!on) return;
      if (!ensure()) return;
      noiseBurst(0.018, 0.016, 3400);
      tone(980, 0.018, 0.002, 0.026, "square");
    },
    resetDelay: function () {
      lastDelay = null;
    },
    click: function () {
      if (!on) return;
      if (!ensure()) return;
      noiseBurst(0.04, 0.02, 2000);
      tone(520, 0.04, 0.003, 0.04, "square");
      tone(260, 0.03, 0.003, 0.055, "triangle");
    },
    snap: function () {
      if (!on) return;
      if (!ensure()) return;
      noiseBurst(0.04, 0.018, 1600);
      tone(180, 0.06, 0.004, 0.08, "triangle");
      tone(90, 0.04, 0.006, 0.1, "sine");
    },
    lever: function () {
      if (!on) return;
      if (!ensure()) return;
      const t0 = now();
      for (let i = 0; i < 4; i += 1) {
        noiseBurst(0.028, 0.018, 1900 + i * 150, t0 + i * 0.042);
        tone(300 + i * 60, 0.026, 0.002, 0.026, "square", t0 + i * 0.042);
      }
      tone(110, 0.065, 0.01, 0.14, "triangle", t0 + 0.18);
      noiseBurst(0.045, 0.04, 800, t0 + 0.18);
    },
    finale: function () {
      if (!on) return;
      if (!ensure()) return;
      const t0 = now() + 0.02;
      const notes = [523.25, 659.25, 783.99, 1046.5, 1318.5, 1568];
      notes.forEach(function (f, i) {
        tone(f, 0.05, 0.006, 0.3, "triangle", t0 + i * 0.075);
        tone(f * 2, 0.013, 0.004, 0.18, "sine", t0 + i * 0.075);
        noiseBurst(0.01, 0.024, 5200 + i * 250, t0 + i * 0.075);
      });
    },
  };
})();

/* ---------- helpers ---------- */
function msPts(v) {
  if (v == null || Number.isNaN(v)) return "—";
  return `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(2)} pts`;
}
function msKeptPctValue(r0, r) {
  if (r0 === null || r0 === undefined || r === null || r === undefined) return null;
  const base = Number(r0);
  const value = Number(r);
  if (!Number.isFinite(base) || !Number.isFinite(value)) return null;
  if (base <= 0 || Math.abs(base) < 1) return null;
  const raw = (value / base) * 100;
  if (!Number.isFinite(raw)) return null;
  return Math.max(-999, Math.min(999, Math.round(raw)));
}
function msKeptDisplay(r0, r) {
  const value = msKeptPctValue(r0, r);
  return value === null ? "—" : `${value}%`;
}
function msKeptTitle(r0, r, measured, delayS) {
  if (r === null || r === undefined) return "No priced fill at this delay";
  if (r0 === null || r0 === undefined) return "No 0s return baseline";
  const base = Number(r0);
  const value = Number(r);
  if (!Number.isFinite(base) || !Number.isFinite(value)) return "Kept% unavailable";
  if (base <= 0) return "0s return is at or below zero; Kept% is not shown";
  if (Math.abs(base) < 1) return "0s return is below 1% in magnitude; Kept% is not shown";
  const raw = (value / base) * 100;
  if (raw > 999 || raw < -999) return "Kept% capped at ±999%";
  if (measured === false) return "Interpolated between measured delays";
  const ds = delayS != null && Number.isFinite(Number(delayS)) ? Math.round(Number(delayS)) : 30;
  return `${ds}s return as % of 0s return`;
}
function msUsd(v) {
  if (v == null || Number.isNaN(Number(v))) return "—";
  const n = Number(v);
  const a = Math.abs(n);
  let s;
  if (a >= 1e9) s = `${(a / 1e9).toFixed(2)}B`;
  else if (a >= 1e6) s = `${(a / 1e6).toFixed(2)}M`;
  else if (a >= 1000) s = `${(Math.round(a / 100) / 10).toFixed(1)}k`;
  else s = String(Math.round(a));
  return `${n < 0 ? "−$" : "$"}${s}`;
}
function msTs(ts) {
  if (ts == null) return "—";
  const n = Number(ts);
  if (!Number.isFinite(n)) return "—";
  return `${new Date(n * 1000).toISOString().slice(0, 16).replace("T", " ")} UTC`;
}
function msTokenSymbol(value) {
  const text = String(value || "").trim();
  if (!text) return "";
  const base = text.split("/")[0].trim();
  if (!base) return "";
  return base.startsWith("$") ? base : `$${base}`;
}

const MS = {
  scan: null,
  wallets: [],
  sel: 0,
  delay: 30,
  filter: "all",
  replay: null,
  replayRaf: 0,
  kpiPrev: null,
  bigPrev: null,
  hlText: "",
  hlLocked: 0,
  hlTimer: 0,
  edgeGeo: null,
  barGeo: null,
  cols: { centers: null, lefts: null, span: 80 },
  mark: { top: 0, h: 0 },
  trail: { els: [], ptr: 0, raf: 0, lastX: 0, lastT: 0 },
  railScale: 1,
  railZero: 30,
  particles: {
    canvas: null,
    ctx: null,
    w: 0,
    h: 0,
    dpr: 1,
    field: null,
    raf: 0,
    last: 0,
    running: false,
    t: 0,
    target: 0,
    from: 0,
    start: 0,
    inten: 0,
    intTarget: 0,
    intFrom: 0,
    intStart: 0,
    replayDelay: null,
  },
  rescanBusy: false,
  inited: false,
  booted: false,
};

/* ---------- data model ---------- */
function msNormalizeRow(row, index) {
  const rawByDelay = {};
  (row.curve || []).forEach((point) => {
    if (!point || point.delay == null) return;
    const d = Number(point.delay);
    rawByDelay[d] = {
      value: numberOrNull(point.total_pct),
      coverage: numberOrNull(point.coverage_pct),
    };
  });
  if (row.return_0s_pct != null && !("0" in rawByDelay)) rawByDelay[0] = { value: numberOrNull(row.return_0s_pct), coverage: numberOrNull(row.coverage_pct) };
  if (row.return_30s_pct != null && !("30" in rawByDelay)) rawByDelay[30] = { value: numberOrNull(row.return_30s_pct), coverage: numberOrNull(row.coverage_pct) };
  if (row.return_600s_pct != null && !("600" in rawByDelay)) rawByDelay[600] = { value: numberOrNull(row.return_600s_pct), coverage: numberOrNull(row.coverage_pct) };

  const rawValues = MS_DELAYS.map((d) => {
    const cell = rawByDelay[d];
    return cell && cell.value != null ? cell.value : null;
  });
  const coverages = MS_DELAYS.map((d) => {
    const cell = rawByDelay[d];
    if (cell && cell.coverage != null) return cell.coverage;
    return numberOrNull(row.coverage_pct);
  });
  const values = rawValues.map((v) => (v == null ? null : v - state.cost));
  const coveragePct = numberOrNull(row.coverage_pct) ?? 0;
  const fidelity = numberOrNull(row.fidelity_pct) ?? 0;
  const rated = values.some((v) => v != null);
  return {
    raw: row,
    address: String(row.wallet || ""),
    label: String(row.label || ""),
    display: row.label || shortAddr(row.wallet),
    token: String(row.token || ""),
    pnl_usd: numberOrNull(row.pnl_usd),
    trades: numberOrNull(row.trades_analyzed),
    first_ts: row.trades_first_ts,
    last_ts: row.trades_last_ts,
    coverage_pct: coveragePct,
    fidelity,
    bot_like: Boolean(row.bot_like),
    outlier_share: numberOrNull(row.outlier_share),
    half_life_s: row.half_life_s,
    archetype: row.archetype || (row.archetype_key === "UNKNOWN" ? "Unrated" : row.archetype_key || ""),
    archetype_key: row.archetype_key || "UNKNOWN",
    archetype_reason: row.archetype_reason || "",
    values,
    coverages,
    rated,
    _i: index,
  };
}

function msIsMeasuredExact(d) {
  return MS_DELAYS.some((x) => Math.abs(x - d) < 1e-9);
}
function msIsMeasuredNow(d) {
  return MS_DELAYS.some((x) => Math.abs(x - d) < 0.75);
}
function msNearestMeasured(d) {
  let best = MS_DELAYS[0];
  let bd = Infinity;
  for (let i = 0; i < MS_DELAYS.length; i += 1) {
    const dd = Math.abs(MS_DELAYS[i] - d);
    if (dd < bd) {
      bd = dd;
      best = MS_DELAYS[i];
    }
  }
  return best;
}
function msValueAt(w, d) {
  if (d == null || Number.isNaN(Number(d))) return null;
  d = Number(d);
  for (let i = 0; i < MS_DELAYS.length; i += 1) {
    if (Math.abs(MS_DELAYS[i] - d) < 1e-9) return w.values[i];
  }
  if (d <= MS_DELAYS[0]) return w.values[0];
  if (d >= MS_DELAYS[MS_DELAYS.length - 1]) return w.values[MS_DELAYS.length - 1];
  let lo = 0;
  while (lo < MS_DELAYS.length - 2 && d > MS_DELAYS[lo + 1]) lo += 1;
  const a = w.values[lo];
  const b = w.values[lo + 1];
  if (a == null || b == null) return null;
  const t = (d - MS_DELAYS[lo]) / (MS_DELAYS[lo + 1] - MS_DELAYS[lo]);
  return a + (b - a) * t;
}
function msVerdictObj(w, d) {
  const p0 = w.values[0];
  if (p0 == null) return { key: "UNRATED", label: "UNRATED", cls: "UNRATED", why: "Not enough priced trades to judge." };
  const v = msValueAt(w, d);
  if (v == null) {
    return {
      key: "NODATA",
      label: "n/a",
      cls: "NODATA",
      why: `No priced fill at ${Math.round(d)}s delay; left blank rather than counted as 0%.`,
    };
  }
  if (p0 <= 0) return { key: "NOEDGE", label: "NO EDGE", cls: "NOEDGE", why: "Not profitable at 0s; later gains aren't a copyable edge." };
  const info = stampInfo(p0, v, w.fidelity, w.coverage_pct);
  const key = info.key;
  const label = key === "UNCOPYABLE" ? "UNPROFITABLE" : key === "UNRATED" ? "UNRATED" : key;
  const cls = key === "UNCOPYABLE" ? "UNPROFITABLE" : key;
  const why = key === "UNCOPYABLE" ? info.why.replace("at 30s", `at ${Math.round(d)}s`) : info.why;
  return { key, label, cls, why };
}
function msVerdictKeyFast(w, v) {
  const p0 = w.values[0];
  if (p0 == null) return "UNRATED";
  if (v == null) return "NODATA";
  if (p0 <= 0) return "NOEDGE";
  if (v <= 0) return "UNCOPYABLE";
  if (Math.abs(v) <= w.fidelity + 0.05) return "MARGINAL";
  if (w.coverage_pct < 60) return "MARGINAL";
  if (v < p0 * 0.5) return "MARGINAL";
  return "COPYABLE";
}
function msBuildReplayRows() {
  const tb = $("#tbody");
  const thead = $("#thead");
  if (!tb || !thead) return null;
  const ths = thead.querySelectorAll("th");
  const trs = tb.querySelectorAll("tr");
  const n = trs.length;
  const rows = [];
  trs.forEach((tr, ri) => {
    const w = MS.wallets[+tr.getAttribute("data-i")];
    if (!w) return;
    const rev = tr.querySelectorAll("td.rev");
    const delayTds = [];
    for (let i = 0; i < MS_DELAYS.length; i += 1) {
      const td = rev[i + 1] || null;
      if (td) {
        td._rvQ = undefined;
        td._rvOff = undefined;
        td._rvRest = undefined;
      }
      delayTds.push(td);
    }
    rows.push({
      tr,
      w,
      ri,
      rowFrac: n > 1 ? ri / (n - 1) : 0,
      keptCell: tr.querySelector(".keptcell"),
      vCell: tr.querySelector(".vcell"),
      delayTds,
      lastKept: null,
      lastKeptTitle: null,
      lastKeptTone: null,
      lastKey: null,
      glowIdx: -1,
      lastGlowKey: null,
      recedeKey: null,
      _lastNear: -1,
    });
  });
  const thRev = [];
  if (ths.length > 6) {
    for (let i = 0; i < MS_DELAYS.length; i += 1) {
      const th = ths[1 + i] || null;
      if (th) {
        th._rvQ = undefined;
        th._rvOff = undefined;
        th._rvRest = undefined;
      }
      thRev.push(th);
    }
    thead._nearIdx = -1;
    thead._keptText = null;
  }
  return { rows, ths, thRev };
}
function msReplayQuickStats(d) {
  const counts = { COPYABLE: 0, MARGINAL: 0, UNCOPYABLE: 0, NOEDGE: 0, NODATA: 0, UNRATED: 0 };
  let ratedTotal = 0;
  let missing = 0;
  const pairs = [];
  for (let i = 0; i < MS.wallets.length; i += 1) {
    const w = MS.wallets[i];
    if (w.rated) ratedTotal += 1;
    const v = msValueAt(w, d);
    if (v === null) {
      if (w.rated) missing += 1;
      continue;
    }
    const k = msVerdictKeyFast(w, v);
    counts[k] = (counts[k] || 0) + 1;
    pairs.push([v, k]);
  }
  pairs.sort((a, b) => b[0] - a[0]);
  let med = null;
  if (pairs.length) {
    const len = pairs.length;
    const m = len >> 1;
    med = len % 2 ? pairs[m][0] : (pairs[m - 1][0] + pairs[m][0]) / 2;
  }
  const noCopyable = (counts.UNCOPYABLE || 0) + (counts.NOEDGE || 0);
  const kpiSig = `${counts.COPYABLE || 0}|${noCopyable}|${med == null ? "" : med.toFixed(2)}|${pairs.map((p) => p[1]).join(",")}`;
  return { counts, median: med, ratedTotal, missing, measured: msIsMeasuredNow(d), kpiSig };
}
function msPill(vo, extraClass) {
  return `<span class="pill ${vo.cls}${extraClass ? ` ${extraClass}` : ""}" title="${esc(vo.why)}">${esc(vo.label)}</span>`;
}
function msThinLiquidity(w) {
  if (!w) return false;
  return w.outlier_share != null && w.outlier_share > 0.5;
}
function msThinTag(w) {
  if (!msThinLiquidity(w)) return "";
  return '<span class="thin-tag" title="One trade drives most of this return on a low-liquidity pool">OUTLIER</span>';
}
function msRatedAt(d) {
  return MS.wallets.filter((w) => msValueAt(w, d) !== null);
}
function msMedianAtD(d) {
  const values = msRatedAt(d)
    .map((w) => msValueAt(w, d))
    .filter((v) => v != null)
    .sort((a, b) => a - b);
  if (!values.length) return null;
  const m = values.length >> 1;
  return values.length % 2 ? values[m] : (values[m - 1] + values[m]) / 2;
}
function msSelW() {
  return MS.wallets[MS.sel] || MS.wallets[0] || null;
}
function msRatedAll() {
  return MS.wallets.filter((w) => w.rated).length;
}

/* ---------- tweens & svg helpers ---------- */
let msTweenRaf = 0;
function msSparkSvg(vals) {
  const s = (vals || []).filter((v) => v !== null && v !== undefined);
  if (s.length < 2) return "";
  let mn = Math.min.apply(null, s);
  let mx = Math.max.apply(null, s);
  if (mn > 0) mn = 0;
  if (mx < 0) mx = 0;
  if (mn === mx) mx = mn + 1;
  const W = 80;
  const CH = 38;
  const H = 50;
  const pad = 4;
  const X = (i) => pad + ((W - 2 * pad) * i) / (vals.length - 1);
  const Y = (v) => CH - pad - ((v - mn) / (mx - mn)) * (CH - 2 * pad);
  const pts = [];
  vals.forEach((v, i) => {
    if (v !== null && v !== undefined) pts.push({ x: X(i), y: Y(v) });
  });
  if (pts.length < 2) return "";
  let d = `M${pts[0].x.toFixed(1)} ${pts[0].y.toFixed(1)}`;
  for (let i = 0; i < pts.length - 1; i += 1) {
    const p0 = pts[i - 1] || pts[i];
    const p1 = pts[i];
    const p2 = pts[i + 1];
    const p3 = pts[i + 2] || p2;
    const t = 0.2;
    const c1x = p1.x + (p2.x - p0.x) * t;
    const c1y = p1.y + (p2.y - p0.y) * t;
    const c2x = p2.x - (p3.x - p1.x) * t;
    const c2y = p2.y - (p3.y - p1.y) * t;
    d += ` C${c1x.toFixed(1)} ${c1y.toFixed(1)} ${c2x.toFixed(1)} ${c2y.toFixed(1)} ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`;
  }
  const area = `${d} L${pts[pts.length - 1].x.toFixed(1)} ${(CH - pad).toFixed(1)} L${pts[0].x.toFixed(1)} ${(CH - pad).toFixed(1)} Z`;
  const zy = Y(0).toFixed(1);
  const idx30 = vals.length > 2 ? 2 : -1;
  const v30 = idx30 >= 0 ? vals[idx30] : null;
  const dot30 = v30 !== null && v30 !== undefined
    ? `<circle cx="${X(idx30).toFixed(1)}" cy="${Y(v30).toFixed(1)}" r="4.6" fill="rgba(255,226,176,.16)"/>` +
      `<circle cx="${X(idx30).toFixed(1)}" cy="${Y(v30).toFixed(1)}" r="2.6" fill="#FFE2B0"/>`
    : "";
  const tickX = [X(0), X(idx30 >= 0 ? idx30 : 2), X(vals.length - 1)];
  const tickMark = (x) =>
    `<line x1="${x.toFixed(1)}" x2="${x.toFixed(1)}" y1="${CH}" y2="${(CH + 2.5).toFixed(1)}" stroke="rgba(237,230,214,.34)" stroke-width="1"/>`;
  const tickFont = `font-family="'IBM Plex Mono',monospace" font-size="7"`;
  const uid = `gsp${Math.random().toString(36).slice(2, 7)}`;
  return (
    `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" aria-hidden="true">` +
    `<defs>` +
    `<linearGradient id="${uid}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#6FB7FF" stop-opacity=".32"/><stop offset="1" stop-color="#6FB7FF" stop-opacity="0"/></linearGradient>` +
    `<linearGradient id="${uid}L" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#F2A93B"/><stop offset="1" stop-color="#6FB7FF"/></linearGradient>` +
    `</defs>` +
    `<line x1="0" y1="${zy}" x2="${W}" y2="${zy}" stroke="rgba(237,230,214,.28)" stroke-width="1" stroke-dasharray="2 3"/>` +
    `<path d="${area}" fill="url(#${uid})"/>` +
    `<path d="${d}" fill="none" stroke="url(#${uid}L)" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>` +
    dot30 +
    tickMark(tickX[0]) + tickMark(tickX[1]) + tickMark(tickX[2]) +
    `<text x="1" y="47" fill="#8A96A8" ${tickFont}>0s</text>` +
    `<text x="21" y="47" fill="#6C766D" ${tickFont} text-anchor="middle">·</text>` +
    `<text x="40" y="47" fill="#A6AFA2" ${tickFont} text-anchor="middle">30s</text>` +
    `<text x="54" y="47" fill="#6C766D" ${tickFont} text-anchor="middle">·</text>` +
    `<text x="79" y="47" fill="#8A96A8" ${tickFont} text-anchor="end">600s</text>` +
    `</svg>`
  );
}
function msNiceTicks(min, max, count) {
  const span = max - min;
  if (span <= 0) return [min];
  const raw = span / count;
  const mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const norm = raw / mag;
  let step = norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 2.5 ? 2.5 : norm <= 5 ? 5 : 10;
  step *= mag;
  const out = [];
  for (let v = Math.ceil(min / step) * step; v <= max + 1e-9; v += step) out.push(+v.toFixed(6));
  return out;
}
function msSmoothPath(p) {
  if (!p || !p.length) return "";
  if (p.length === 1) return `M${p[0].x.toFixed(1)} ${p[0].y.toFixed(1)}`;
  let d = `M${p[0].x.toFixed(1)} ${p[0].y.toFixed(1)}`;
  for (let i = 0; i < p.length - 1; i += 1) {
    const p0 = p[i - 1] || p[i];
    const p1 = p[i];
    const p2 = p[i + 1];
    const p3 = p[i + 2] || p2;
    const t = 0.2;
    const c1x = p1.x + (p2.x - p0.x) * t;
    const c1y = p1.y + (p2.y - p0.y) * t;
    const c2x = p2.x - (p3.x - p1.x) * t;
    const c2y = p2.y - (p3.y - p1.y) * t;
    d += ` C${c1x.toFixed(1)} ${c1y.toFixed(1)} ${c2x.toFixed(1)} ${c2y.toFixed(1)} ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`;
  }
  return d;
}

/* ---------- headline ---------- */
function msHeadlineParts(d) {
  const measured = msIsMeasuredNow(d);
  const ratedAll = MS.wallets.filter((w) => w.rated);
  const m = ratedAll.length;
  const missing = m - ratedAll.filter((w) => msValueAt(w, d) !== null).length;
  const counts = msVerdictCounts(d);
  const n = counts.unprofitable + counts.noedge;
  const dd = Math.round(d);
  const noun = MS.scan?.source === "benchmarks" ? "benchmark wallets" : "trending Solana wallets";
  const delayTxt = measured ? `${dd}s` : `≈${dd}s`;
  const nTip = "Wallets with no copyable edge = UNPROFITABLE + NO EDGE (matches the filter chips at this delay)";
  let t = `<b title="${esc(nTip)}">${n}</b> of <b>${m}</b> ${noun} have no copyable edge after a <span class="blue">${delayTxt}</span> copy delay`;
  const notes = [];
  if (missing > 0) notes.push(`${missing} rated wallet${missing === 1 ? " has" : "s have"} n/a at ${dd}s (excluded from the count, not the denominator)`);
  if (!measured) notes.push("interpolated between measured delays");
  if (state.cost) notes.push(`net of ${state.cost.toFixed(1)}% extra cost`);
  if (notes.length) t += `<span class="note has">${esc(notes.join(" · "))}</span>`;
  else t += `<span class="note">.</span>`;
  return t;
}
function msHeadlineMaskedHtml(html) {
  const tmp = document.createElement("div");
  tmp.innerHTML = html;
  let idx = 0;
  (function walk(node) {
    Array.from(node.childNodes).forEach(function (n) {
      if (n.nodeType === 3) {
        const parts = n.textContent.split(/(\s+)/);
        const frag = document.createDocumentFragment();
        parts.forEach(function (p) {
          if (!p) return;
          if (/^\s+$/.test(p)) {
            frag.appendChild(document.createTextNode(p));
            return;
          }
          const w = document.createElement("span");
          w.className = "hw";
          w.style.setProperty("--i", idx++);
          const wi = document.createElement("span");
          wi.className = "hwi";
          wi.textContent = p;
          w.appendChild(wi);
          frag.appendChild(w);
        });
        node.replaceChild(frag, n);
      } else if (n.nodeType === 1) walk(n);
    });
  })(tmp);
  return tmp.innerHTML;
}
function msSetPlainHeadline(html) {
  const host = $("#headline");
  if (!host) return;
  if (MS.hlLocked) {
    clearTimeout(MS.hlLocked);
    MS.hlLocked = 0;
  }
  if (MS.hlTimer) {
    clearTimeout(MS.hlTimer);
    MS.hlTimer = 0;
  }
  MS.hlText = html;
  host.innerHTML = `<span class="hl-a">${html}</span>`;
}
function msSetHeadline(html, instant) {
  const host = $("#headline");
  if (!host) return;
  if (html === MS.hlText) return;
  MS.hlText = html;
  const reduced = motionOff();
  if (reduced) {
    host.innerHTML = `<span class="hl-a">${html}</span>`;
    return;
  }
  if (MS.replay) {
    clearTimeout(MS.hlLocked);
    MS.hlLocked = 0;
    host.innerHTML = `<span class="hl-a">${html}</span>`;
    return;
  }
  if (instant || !host.querySelector(".hl-a")) {
    host.innerHTML = `<span class="hl-a">${html}</span>`;
    MS.hlLocked = 0;
    return;
  }
  const cur = host.querySelector(".hl-a");
  let other = host.querySelector(".hl-b");
  if (!other) {
    host.insertAdjacentHTML("beforeend", '<span class="hl-b"></span>');
    other = host.querySelector(".hl-b");
  }
  other.innerHTML = msHeadlineMaskedHtml(html);
  other.style.opacity = "1";
  if (cur) {
    cur.style.opacity = "0";
    cur.style.transform = "translateY(-5px)";
  }
  clearTimeout(MS.hlLocked);
  MS.hlLocked = setTimeout(function () {
    const b = host.querySelector(".hl-b");
    if (b) {
      const h = b.innerHTML;
      host.innerHTML = `<span class="hl-a">${h}</span>`;
    }
  }, 850);
}
function msRenderHeadline() {
  const host = $("#headline");
  if (!host) return;
  const html = msHeadlineParts(MS.delay);
  MS.hlText = html;
  if (motionOff()) {
    host.innerHTML = `<span class="hl-a">${html}</span>`;
    return;
  }
  host.innerHTML = `<span class="hl-a hl-intro">${msHeadlineMaskedHtml(html)}</span>`;
  MS.hlTimer = setTimeout(function () {
    const l = host.querySelector(".hl-intro");
    if (l) l.classList.remove("hl-intro");
    MS.hlTimer = 0;
  }, 1200);
}

/* ---------- end verdict settle ---------- */
function msEndVerdictSettle() {
  if (motionOff()) return;
  const hl = $("#headline");
  if (hl) {
    hl.classList.remove("verdict");
    void hl.offsetWidth;
    hl.classList.add("verdict");
    setTimeout(() => hl.classList.remove("verdict"), 1050);
  }
  const rows = Array.from(document.querySelectorAll("#tbody tr")).slice(0, 5);
  rows.forEach((tr, i) => {
    tr.querySelectorAll("td").forEach((td) => td.classList.add("sweepHost"));
    setTimeout(() => {
      tr.querySelectorAll("td.sweepHost").forEach((td) => {
        td.classList.remove("sweeping");
        void td.offsetWidth;
        td.classList.add("sweeping");
      });
    }, i * 40);
  });
  setTimeout(() => {
    document.querySelectorAll("td.sweepHost").forEach((td) => td.classList.remove("sweeping"));
  }, 1200);
}

/* ---------- odometer digits ---------- */
function msOdoStr(n, opts) {
  opts = opts || {};
  if (opts.str !== undefined && opts.str !== null) return String(opts.str);
  let s = String(Math.abs(Math.round(n)));
  const pad = opts.pad | 0;
  if (pad > 0 && s.length < pad) s = new Array(pad - s.length + 1).join("0") + s;
  return s;
}
function msOdoDigits(n, opts) {
  opts = opts || {};
  const neg = !!opts.neg;
  const str = msOdoStr(n, opts);
  const width = opts.w || 0.62;
  function col(d) {
    let rows = "";
    for (let i = 0; i < 10; i += 1) rows += `<span class="onn">${i}</span>`;
    rows += '<span class="onn">0</span>';
    return `<span class="odc" style="--odw:${width}em"><span class="odt noroll" data-d="${d}" data-pad="${d}">${rows}</span></span>`;
  }
  let h = `<span class="odo"${opts.signSlot ? ' data-signslot="1"' : ""}>`;
  if (opts.prefix) h += `<span class="odo-pre">${opts.prefix}</span>`;
  if (opts.signSlot) h += `<span class="odo-sign">${neg ? "−" : ""}</span>`;
  else if (neg) h += '<span class="odo-sign">−</span>';
  for (let i = 0; i < str.length; i += 1) {
    h += col(+str[i]);
    if (opts.dotAt === i && i < str.length - 1) h += '<span class="odo-dot">.</span>';
  }
  if (typeof opts.suffix === "string" && opts.suffix) h += `<span class="odo-suf">${opts.suffix}</span>`;
  h += "</span>";
  return h;
}
function msOdoOffset(t) {
  const tr = getComputedStyle(t).transform;
  if (!tr || tr === "none") return 0;
  const m = tr.match(/matrix\(([^)]+)\)/);
  if (!m) return 0;
  const parts = m[1].split(",").map(Number);
  return Number.isFinite(parts[5]) ? parts[5] : 0;
}
function msOdoCancel(t) {
  if (!t) return;
  if (t._anim) {
    try {
      t._anim.cancel();
    } catch (_) {}
    t._anim = null;
  }
  if (t._snapTimer) {
    clearTimeout(t._snapTimer);
    t._snapTimer = 0;
  }
}
function msOdoApplyColumn(t, d, animate) {
  const pad = +(t.getAttribute("data-pad"));
  const cur = +(t.getAttribute("data-d"));
  if (cur === d) return;
  if (animate && !(MS.replay && MS.replay.scrubbing)) SFX.reel(d);
  const wasPad = pad === 9 && d === 0;
  let fromY = null;
  if (t._anim) fromY = msOdoOffset(t);
  else if (t._lastY !== undefined && t._lastY !== null) fromY = t._lastY;
  msOdoCancel(t);
  t.setAttribute("data-d", d);
  t.setAttribute("data-pad", d);
  const em = parseFloat(getComputedStyle(t).fontSize) || 16;
  if (motionOff() || !animate) {
    t.style.transition = "none";
    t.style.transform = `translateY(${(-d * em).toFixed(2)}px)`;
    t._lastY = -d * em;
    return;
  }
  if (fromY === null) fromY = -cur * em;
  const targetDigit = wasPad ? 10 : d;
  const targetY = -targetDigit * em;
  t.style.transition = "none";
  t.style.transform = `translateY(${fromY.toFixed(2)}px)`;
  const anim = t.animate(
    [
      { transform: `translateY(${fromY.toFixed(2)}px)` },
      { transform: `translateY(${targetY.toFixed(2)}px)` },
    ],
    { duration: 420, easing: "cubic-bezier(.22,.72,.28,1)", fill: "forwards" }
  );
  t._anim = anim;
  const finish = () => {
    if (t._anim !== anim) return;
    t._anim = null;
    if (t._snapTimer) {
      clearTimeout(t._snapTimer);
      t._snapTimer = 0;
    }
    anim.cancel();
    const finalDigit = wasPad ? 0 : d;
    t.style.transition = "none";
    t.style.transform = `translateY(${(-finalDigit * em).toFixed(2)}px)`;
    t._lastY = -finalDigit * em;
  };
  anim.addEventListener("finish", finish);
  if (anim.finished && anim.finished.catch) anim.finished.catch(() => {});
  if (wasPad) t._snapTimer = setTimeout(finish, 540);
}
function msOdoSet(el, n, opts) {
  opts = opts || {};
  if (!el) return;
  const want = msOdoStr(n, opts);
  const odo = el.querySelector(".odo");
  if (!odo) {
    msOdoInit(el, n, opts);
    return;
  }
  const negWant = !!opts.neg;
  const sign = odo.querySelector(".odo-sign");
  if (odo.hasAttribute("data-signslot")) {
    const wantSign = negWant ? "−" : "";
    if (sign) {
      if (sign.textContent !== wantSign) sign.textContent = wantSign;
    } else {
      const s = document.createElement("span");
      s.className = "odo-sign";
      s.textContent = wantSign;
      odo.insertBefore(s, odo.firstChild);
    }
  } else if (sign && !negWant) sign.remove();
  else if (!sign && negWant) {
    const s = document.createElement("span");
    s.className = "odo-sign";
    s.textContent = "−";
    odo.insertBefore(s, odo.firstChild);
  }
  const cols = odo.querySelectorAll(".odc");
  if (cols.length !== want.length) {
    msOdoInit(el, n, opts);
    return;
  }
  for (let i = 0; i < cols.length; i += 1) {
    const t = cols[i].querySelector(".odt");
    if (t) msOdoApplyColumn(t, +want[i], !(opts.static || motionOff()));
  }
}
function msOdoInit(el, n, opts) {
  if (!el) return;
  opts = opts || {};
  el.querySelectorAll(".odt").forEach((t) => msOdoCancel(t));
  el.innerHTML = msOdoDigits(n, opts);
  el.querySelectorAll(".odt").forEach((t) => {
    const d = +t.getAttribute("data-d");
    const em = parseFloat(getComputedStyle(t).fontSize) || 16;
    t.classList.add("noroll");
    t.style.transition = "none";
    t.style.transform = `translateY(${(-d * em).toFixed(2)}px)`;
    t._lastY = -d * em;
  });
}

/* ---------- KPI cards ---------- */
function msBuildKpis() {
  const host = $("#msKpis");
  if (!host) return;
  const tot = MS.wallets.length;
  const ratedAll = msRatedAll();
  const unrated = tot - ratedAll;
  const meds = MS_DELAYS.map((d) => msMedianAtD(d));
  let popTicks = "";
  for (let i = 0; i < tot; i += 1) popTicks += `<i${i < ratedAll ? ' class="lit"' : ""}></i>`;
  const pctRated = tot ? Math.round((ratedAll / tot) * 100) : 0;
  host.innerHTML =
    `<div class="card kpi d1"><div class="kpi-l"><div class="label">Wallets rated</div>` +
    `<div class="kpi-val"><b>${ratedAll}</b><span class="of">/ ${tot}</span></div>` +
    `<div class="kpi-cap">${unrated} unrated (not enough priced trades)</div></div>` +
    `<div class="kpi-r tickbox"><div class="popwrap"><span class="tickpct">${pctRated}%</span>` +
    `<div class="popticks" aria-hidden="true">${popTicks}</div></div></div></div>` +
    `<div class="card kpi d2"><div class="kpi-l"><div class="label" id="k2l">Copyable at 30s</div>` +
    `<div class="kpi-val"><b id="k2">0</b><span class="of" id="k2of">of 0</span></div>` +
    `<div class="kpi-cap" id="k2cap">rated wallets that keep a copyable edge</div></div>` +
    `<div class="kpi-r tickbox"><span class="tickpct" id="copyPct">0%</span>` +
    `<div class="statticks" id="copyTicks" aria-hidden="true"></div></div></div>` +
    `<div class="card kpi d1 kpi-median"><div class="kpi-l"><div class="label" id="k3l">MEDIAN RETURN AT 30s COPY</div>` +
    `<div class="kpi-val"><b id="k3" class="neu">—</b><span class="flat-tag" id="k3flat" hidden>≈ flat</span></div>` +
    `<div class="kpi-cap" id="k3cap">median gross return across rated wallets</div></div>` +
    `<div class="kpi-r sparkbox">${msSparkSvg(meds)}</div></div>` +
    `<div class="card kpi d2"><div class="kpi-l"><div class="label" id="k4l">NO COPYABLE EDGE</div>` +
    `<div class="kpi-val"><b id="k4">0</b><span class="of" id="k4of">of 0</span></div>` +
    `<div class="kpi-cap" id="k4cap">rated wallets without a copyable edge at 30s</div></div>` +
    `<div class="kpi-r tickbox"><span class="tickpct" id="unprofPct">0%</span>` +
    `<div class="statticks risk" id="unprofTicks" aria-hidden="true"></div></div></div>`;
  host.querySelectorAll(".card").forEach((c) => c.classList.add("sheen"));
}
function msKpiKpis(rd) {
  const rated = msRatedAt(rd);
  const rat = rated.length;
  const counts = msVerdictCounts(rd);
  return {
    rat,
    unprof: counts.unprofitable + counts.noedge,
    copy: counts.copyable,
    med: msMedianAtD(rd),
  };
}
function msKpiTickData(rd) {
  return msRatedAt(rd)
    .map((w) => ({ w, r: msValueAt(w, rd), v: msVerdictObj(w, rd) }))
    .sort((a, b) => b.r - a.r);
}
function msUpdateCopyTicks(rd, k) {
  const host = $("#copyTicks");
  if (!host) return;
  const pctEl = $("#copyPct");
  const pctTxt = `${Math.round(k.rat ? (k.copy / k.rat) * 100 : 0)}%`;
  if (pctEl && pctEl.textContent !== pctTxt) pctEl.textContent = pctTxt;
  const rows = msKpiTickData(rd);
  const sig = rows.map((x) => x.v.key).join("|");
  if (host._sig === sig) return;
  host._sig = sig;
  host.innerHTML = rows
    .map((x) => {
      const c = x.v.key === "COPYABLE" ? "cp" : x.v.key === "MARGINAL" ? "mg" : x.v.key === "UNCOPYABLE" || x.v.key === "NOEDGE" ? "un" : "nd";
      return `<i class="${c}" title="${esc(shortAddr(x.w.address))} · ${esc(x.v.label)} · ${fp(x.r)}"></i>`;
    })
    .join("");
}
function msUpdateUnprofTicks(rd, k) {
  const host = $("#unprofTicks");
  if (!host) return;
  const pctEl = $("#unprofPct");
  const pctTxt = `${Math.round(k.rat ? (k.unprof / k.rat) * 100 : 0)}%`;
  if (pctEl && pctEl.textContent !== pctTxt) pctEl.textContent = pctTxt;
  const rows = msKpiTickData(rd);
  const noCopy = (x) => x.v.key === "UNCOPYABLE" || x.v.key === "NOEDGE";
  const sig = rows.map((x) => (noCopy(x) ? "1" : "0")).join("");
  if (host._sig === sig) return;
  host._sig = sig;
  host.innerHTML = rows
    .map((x) => `<i class="${noCopy(x) ? "bad" : "ok"}" title="${esc(shortAddr(x.w.address))} · ${esc(x.v.label)} · ${fp(x.r)}"></i>`)
    .join("");
}
function msKpiFrameUpdate(rd) {
  const host = $("#msKpis");
  if (!host || !host.querySelector("#k2")) return;
  const k = msKpiKpis(rd);
  const dTxt = Math.round(rd);
  const measured = msIsMeasuredNow(rd);
  const k2 = $("#k2");
  const k2of = $("#k2of");
  const k2l = $("#k2l");
  const k2cap = $("#k2cap");
  const k3 = $("#k3");
  const k3l = $("#k3l");
  const k3flat = $("#k3flat");
  const k3cap = $("#k3cap");
  const k4 = $("#k4");
  const k4of = $("#k4of");
  const k4cap = $("#k4cap");
  const reduced = motionOff();
  if (k2) {
    if (!k2.querySelector(".odo")) msOdoInit(k2, k.copy, { w: 0.62 });
    else msOdoSet(k2, k.copy, { w: 0.62 });
    if (reduced) k2.textContent = String(k.copy);
  }
  if (k2of) k2of.textContent = `of ${k.rat}`;
  if (k2l) k2l.textContent = `Copyable at ${dTxt}s${measured ? "" : " ≈"}`;
  if (k2cap) k2cap.textContent = `rated wallets that keep a copyable edge${measured ? "" : " · interpolated"}`;
  msUpdateCopyTicks(rd, k);
  if (k3) {
    const flat = k.med !== null && Math.abs(k.med) < 0.5;
    k3.className = k.med === null ? "neu" : flat ? "flat" : k.med > 0 ? "pos" : "neg";
    if (k3flat) k3flat.hidden = !flat;
    if (k3l) k3l.textContent = `MEDIAN RETURN AT ${dTxt}s COPY${measured ? "" : " ≈"}`;
    if (k.med === null) {
      if (k3.textContent !== "—") k3.textContent = "—";
      k3._odon = null;
    } else {
      const neg = k.med < 0;
      const absTxt = Math.abs(k.med).toFixed(2);
      const intPart = absTxt.split(".")[0];
      const cents = absTxt.split(".")[1];
      const allDigits = intPart + cents;
      const dotAt = intPart.length - 1;
      const key = `${allDigits.length}|${dotAt}`;
      const need = !k3.querySelector(".odo") || k3._odokey !== key;
      if (reduced) {
        const txt = fp(k.med);
        if (k3.textContent !== txt) k3.textContent = txt;
        k3._odokey = key;
        k3._odon = null;
      } else if (need) {
        msOdoInit(k3, 0, { str: allDigits, w: 0.6, neg, dotAt, suffix: "%", signSlot: true });
        k3._odokey = key;
      } else {
        msOdoSet(k3, 0, { str: allDigits, w: 0.6, neg, dotAt, suffix: "%", signSlot: true });
      }
    }
  }
  if (k3cap) k3cap.textContent = `median gross return across ${k.rat} rated at ${dTxt}s${measured ? "" : " (interpolated)"}`;
  if (k4) {
    if (!k4.querySelector(".odo")) msOdoInit(k4, k.unprof, { w: 0.62 });
    else msOdoSet(k4, k.unprof, { w: 0.62 });
    if (reduced) k4.textContent = String(k.unprof);
  }
  if (k4of) k4of.textContent = `of ${k.rat}`;
  if (k4cap) k4cap.textContent = `rated wallets without a copyable edge at ${dTxt}s${measured ? "" : " ≈"}`;
  msUpdateUnprofTicks(rd, k);
}
function msRenderKpis() {
  msKpiFrameUpdate(MS.delay);
  if (!MS.replay) {
    const k = msKpiKpis(MS.delay);
    MS.kpiPrev = { copy: k.copy, med: k.med, unprof: k.unprof };
  }
}

/* ---------- delay rail + replay button ---------- */
function msDelayLogFrac(d) {
  return Math.log10(1 + Math.max(0, d)) / MS_RAIL_MAX;
}
function msFracToDelay(f) {
  f = Math.max(0, Math.min(1, f));
  return Math.pow(10, f * MS_RAIL_MAX) - 1;
}
function msRailSparkBuild() {
  const svg = $("#railSpark");
  const track = $("#railTrack");
  if (!svg || !track) return;
  const W = Math.max(140, Math.round(track.clientWidth || MS.railW || 320));
  MS.railW = W;
  const H = 28;
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("preserveAspectRatio", "none");
  const meds = MS_DELAYS.map((d) => msMedianAtD(d));
  const nums = meds.filter((v) => v !== null && v !== undefined);
  if (nums.length < 2) {
    svg.innerHTML = "";
    return;
  }
  let mn = Math.min.apply(null, nums);
  let mx = Math.max.apply(null, nums);
  if (mn > 0) mn = 0;
  if (mx < 0) mx = 0;
  if (mn === mx) {
    mn -= 1;
    mx += 1;
  }
  const padY = 5;
  const y0 = padY;
  const y1 = H - padY;
  const Y = (v) => y1 - ((v - mn) / (mx - mn)) * (y1 - y0);
  const X = (i) => 12 + (W - 24) * msDelayLogFrac(MS_DELAYS[i]);
  let d = "";
  let pen = false;
  meds.forEach((v, i) => {
    if (v === null || v === undefined) {
      pen = false;
      return;
    }
    const x = X(i);
    const y = Y(v);
    d += `${pen ? " L" : " M"}${x.toFixed(1)} ${y.toFixed(1)}`;
    pen = true;
  });
  const zeroY = mn <= 0 && mx >= 0 ? Y(0) : null;
  const dots = meds
    .map((v, i) => {
      if (v === null || v === undefined) return "";
      const x = X(i);
      const y = Y(v);
      return (
        `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="2.1" fill="#0E1210" stroke="url(#railSparkGrad)" stroke-width="1.4" opacity=".5"/>` +
        `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="2.4" fill="#FFE2B0" clip-path="url(#railSparkClip)"/>`
      );
    })
    .join("");
  svg.innerHTML =
    `<defs>` +
    `<linearGradient id="railSparkGrad" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#F2A93B"/><stop offset="1" stop-color="#6FB7FF"/></linearGradient>` +
    `<clipPath id="railSparkClip"><rect id="railSparkClipRect" x="0" y="0" width="0" height="${H}"/></clipPath>` +
    `</defs>` +
    (zeroY !== null ? `<line x1="12" y1="${zeroY.toFixed(1)}" x2="${(W - 12).toFixed(1)}" y2="${zeroY.toFixed(1)}" stroke="rgba(236,228,211,.18)" stroke-width="1" stroke-dasharray="2 3"/>` : "") +
    `<path d="${d}" fill="none" stroke="url(#railSparkGrad)" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" opacity=".2"/>` +
    `<path d="${d}" fill="none" stroke="url(#railSparkGrad)" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" clip-path="url(#railSparkClip)"/>` +
    dots;
  const readout = $("#railReadout");
  if (readout) MS.railReadoutW = Math.max(72, readout.offsetWidth || 72);
  msUpdateRailVisual(MS.replay ? MS.replay.d : MS.delay);
}
function msRailBuild() {
  const track = $("#railTrack");
  if (track) {
    MS.railW = Math.max(140, Math.round(track.clientWidth || MS.railW || 320));
    const readout = $("#railReadout");
    if (readout) MS.railReadoutW = Math.max(72, readout.offsetWidth || 72);
  }
  msUpdateRailVisual(MS.replay ? MS.replay.d : MS.delay);
}
function msUpdateRailVisual(d) {
  d = Number(d);
  if (!Number.isFinite(d)) d = 0;
  const track = $("#railTrack");
  if (!track) return;
  const W = MS.railW || Math.round(track.clientWidth || 320);
  const p = msDelayLogFrac(d);
  const usable = Math.max(1, W - 24);
  const x = 12 + usable * p;
  const play = $("#railPlay");
  if (play) play.style.transform = `translate3d(${x.toFixed(2)}px,0,0)`;
  const fill = $("#railFill");
  if (fill) fill.style.transform = `scaleX(${p.toFixed(4)})`;
  const clip = $("#railSparkClipRect");
  if (clip) clip.setAttribute("width", x.toFixed(2));
  const num = $("#railReadoutNum");
  const dd = String(Math.round(d));
  let readoutChanged = false;
  if (num && num.textContent !== dd) {
    num.textContent = dd;
    readoutChanged = true;
  }
  const tag = $("#railReadoutTag");
  if (tag) {
    const measured = msIsMeasuredNow(d);
    const t = measured ? "measured" : "interpolated";
    if (tag.textContent !== t) {
      tag.textContent = t;
      tag.classList.toggle("interp", !measured);
      readoutChanged = true;
    }
  }
  const readout = $("#railReadout");
  if (readout) {
    if (readoutChanged || !MS.railReadoutW) MS.railReadoutW = Math.max(72, readout.offsetWidth || 72);
    const rw = MS.railReadoutW;
    const cx = Math.max(rw / 2 + 2, Math.min(W - rw / 2 - 2, x));
    readout.style.transform = `translate3d(${(cx - rw / 2).toFixed(2)}px,0,0)`;
  }
  const wrap = $("#replayWrap");
  if (wrap) wrap.style.setProperty("--rp", Math.max(0, Math.min(1, d / 600)).toFixed(4));
  MS.railP = p;
}
function msRenderSeg() {
  const activeD = MS.replay ? msNearestMeasured(MS.replay.d) : MS.delay;
  const seg = $("#msSeg");
  if (!seg) return;
  const btns = seg.children;
  if (btns.length === MS_DELAYS.length && btns[0].getAttribute("data-d") !== null) {
    for (let i = 0; i < MS_DELAYS.length; i += 1) {
      const b = btns[i];
      const on = Math.abs(MS_DELAYS[i] - activeD) < 1e-9;
      b.classList.toggle("active", on);
      b.setAttribute("aria-checked", on ? "true" : "false");
    }
  } else {
    seg.innerHTML = MS_DELAYS.map(
      (d) =>
        `<button type="button" role="radio" aria-checked="${Math.abs(d - activeD) < 1e-9}" class="${Math.abs(d - activeD) < 1e-9 ? "active" : ""}" data-d="${d}" style="--p:${msDelayLogFrac(d).toFixed(4)}">${d}s</button>`
    ).join("");
  }
  msRenderDelayCap();
}
function msRenderDelayCap() {
  const cap = $("#delayCap");
  const replaying = !!MS.replay;
  let html;
  if (replaying) {
    const d = MS.replay.d;
    const atM = msIsMeasuredNow(d);
    const dd = Math.round(d);
    SFX.delayTick(msNearestMeasured(d));
    html = `Delay <b>${dd}s</b><span class="delaytag${atM ? " measured" : ""}">${atM ? "measured" : "interpolated"}</span>${MS.replay.slow ? '<span class="delaytag">0.3×</span>' : ""}`;
    if (cap) cap.classList.remove("muted");
  } else {
    const dd = msNearestMeasured(MS.delay);
    html = `Selected: ${dd}s`;
    if (cap) cap.classList.add("muted");
  }
  if (cap && cap._lastHtml !== html) {
    cap.innerHTML = html;
    cap._lastHtml = html;
  }
  const dNow = replaying ? MS.replay.d : MS.delay;
  msUpdateRailVisual(dNow);
  const note = $("#delayNote");
  if (note && note._on !== replaying) {
    note.classList.toggle("on", replaying);
    note.setAttribute("aria-hidden", replaying ? "false" : "true");
    note._on = replaying;
  }
}
function msRailMedianAt(d) {
  if (d <= MS_DELAYS[0]) return msMedianAtD(MS_DELAYS[0]);
  if (d >= MS_DELAYS[MS_DELAYS.length - 1]) return msMedianAtD(MS_DELAYS[MS_DELAYS.length - 1]);
  let lo = 0;
  while (lo < MS_DELAYS.length - 2 && d > MS_DELAYS[lo + 1]) lo += 1;
  const a = msMedianAtD(MS_DELAYS[lo]);
  const b = msMedianAtD(MS_DELAYS[lo + 1]);
  if (a === null || b === null) return a === null ? b : a;
  const t = (d - MS_DELAYS[lo]) / (MS_DELAYS[lo + 1] - MS_DELAYS[lo]);
  return a + (b - a) * t;
}
function msMedianLabelAt(d) {
  const m = msRailMedianAt(d);
  return m === null ? "median —" : `median ${fp(m)}`;
}
function msShowRailTip(d) {
  const tip = $("#railTip");
  const track = $("#railTrack");
  if (!tip || !track) return;
  const atM = msIsMeasuredNow(d);
  tip.innerHTML = `Delay <b>${Math.round(d)}s</b><span class="ttag${atM ? " measured" : ""}">${atM ? "measured" : "interpolated"}</span><span class="tmed">${msMedianLabelAt(d)}</span>`;
  tip.classList.add("on");
  const r = track.getBoundingClientRect();
  const x = 12 + (r.width - 24) * msDelayLogFrac(d);
  const w = tip.offsetWidth || 150;
  const cx = Math.max(w / 2 + 2, Math.min(r.width - w / 2 - 2, x));
  tip.style.left = `${cx.toFixed(1)}px`;
}
function msHideRailTip() {
  const tip = $("#railTip");
  if (tip) {
    tip.classList.remove("on");
    tip.style.left = "12px";
  }
}
function msBumpRailPlay() {
  if (motionOff()) return;
  const p = $("#railPlay");
  if (!p) return;
  p.classList.remove("bump");
  void p.offsetWidth;
  p.classList.add("bump");
  setTimeout(function () {
    p.classList.remove("bump");
  }, 400);
}

/* ---------- edge decay chart ---------- */
function msEdgeTitle() {
  const w = msSelW();
  const title = $("#edgeTitle");
  if (!title || !w) return;
  title.innerHTML = `Edge decay · ${esc(shortAddr(w.address))} <span class="muted">${esc(w.token || w.label || "")}</span>`;
  const sub = $("#edgeSub");
  if (sub) sub.textContent = w.rated ? `gross return by copy delay${state.cost ? ` · net ${state.cost.toFixed(1)}%` : ""}` : "no delay data";
}
function msEdgeBuild() {
  const w = msSelW();
  const wrap = $("#edgeWrap");
  const svg = $("#edgeChart");
  if (!wrap || !svg) return;
  if (!w) {
    svg.innerHTML = "";
    MS.edgeGeo = null;
    return;
  }
  const W = Math.max(280, Math.floor(wrap.clientWidth) || 420);
  const H = 320;
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.style.width = "100%";
  svg.style.height = "auto";
  const padL = 52;
  const padR = 24;
  const padT = 28;
  const padB = 48;
  const x0 = padL;
  const x1 = W - padR;
  const y0 = padT;
  const y1 = H - padB;
  const stepX = (x1 - x0) / (MS_DELAYS.length - 1);
  const xs = MS_DELAYS.map((_, i) => x0 + stepX * i);
  const vals = w.values.slice();
  const nums = vals.filter((v) => v !== null);
  if (!nums.length) {
    svg.innerHTML = `<text x="${W / 2}" y="${H / 2}" text-anchor="middle" font-size="13" fill="#A6AFA2">No delay data for this wallet</text>`;
    MS.edgeGeo = null;
    return;
  }
  let mn = Math.min.apply(null, [0].concat(nums));
  let mx = Math.max.apply(null, [0].concat(nums));
  if (mn === mx) {
    mn -= 1;
    mx += 1;
  }
  const pad = (mx - mn) * 0.2;
  mn -= pad;
  mx += pad;
  const Y = (v) => y1 - ((v - mn) / (mx - mn)) * (y1 - y0);
  const ticks = msNiceTicks(mn, mx, 5);
  let g = "";
  MS_DELAYS.forEach((dl, i) => {
    g += `<line x1="${xs[i].toFixed(1)}" y1="${y0}" x2="${xs[i].toFixed(1)}" y2="${y1}" stroke="rgba(236,228,211,.08)" stroke-width="1"/>`;
  });
  ticks.forEach((t) => {
    const y = Y(t);
    const lab = Math.abs(t) < 0.001 ? "0%" : Math.abs(t) >= 1 ? `${t.toFixed(0)}%` : `${t.toFixed(1)}%`;
    g += `<line x1="${x0}" y1="${y.toFixed(1)}" x2="${x1}" y2="${y.toFixed(1)}" stroke="rgba(236,228,211,.08)" stroke-width="1"/>`;
    g += `<text x="${x0 - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="12" fill="#A6AFA2">${lab}</text>`;
  });
  if (mn < 0 && mx > 0) {
    g += `<line x1="${x0}" y1="${Y(0).toFixed(1)}" x2="${x1}" y2="${Y(0).toFixed(1)}" stroke="rgba(236,228,211,.32)" stroke-width="1" stroke-dasharray="4 4"/>`;
  }
  const pts = [];
  MS_DELAYS.forEach((dl, i) => {
    if (vals[i] !== null) pts.push({ i, x: xs[i], y: Y(vals[i]), v: vals[i], d: dl, cov: w.coverages[i] });
  });
  let ghost = "";
  const last = pts[pts.length - 1];
  if (vals[vals.length - 1] === null && last) {
    ghost =
      `<line x1="${last.x.toFixed(1)}" y1="${last.y.toFixed(1)}" x2="${xs[4].toFixed(1)}" y2="${last.y.toFixed(1)}" stroke="#5A665C" stroke-width="1.6" stroke-dasharray="5 5"/>` +
      `<circle cx="${xs[4].toFixed(1)}" cy="${last.y.toFixed(1)}" r="4" fill="none" stroke="#5A665C" stroke-width="1.6" stroke-dasharray="3 3"/>`;
  }
  const line = msSmoothPath(pts);
  const area = pts.length > 1 ? `${line} L${pts[pts.length - 1].x.toFixed(1)} ${y1} L${pts[0].x.toFixed(1)} ${y1} Z` : "";
  let dots = "";
  pts.forEach((p) => {
    dots += `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="4.2" fill="#0E1210" stroke="${p.v >= 0 ? "#5BD68C" : "#FF6B5E"}" stroke-width="2"/>`;
  });
  const miss = vals[vals.length - 1] === null ? `<text x="${x1}" y="${y0 - 10}" text-anchor="end" font-size="12" fill="#A6AFA2">no data at 600s</text>` : "";
  svg.innerHTML =
    `<defs><linearGradient id="gEdge" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#6FB7FF" stop-opacity=".28"/><stop offset="1" stop-color="#6FB7FF" stop-opacity="0"/></linearGradient></defs>` +
    g +
    (area ? `<path d="${area}" fill="url(#gEdge)"/>` : "") +
    ghost +
    (line ? `<path d="${line}" fill="none" stroke="#6FB7FF" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>` : "") +
    dots +
    `<text x="${((x0 + x1) / 2).toFixed(1)}" y="${H - 6}" text-anchor="middle" font-size="12" fill="#9AA59B">copy delay (measured points)</text>` +
    miss +
    `<g id="edgeSel"></g>`;
  MS.edgeGeo = { W, H, x0, x1, y0, y1, xs, vals, Y, pts };
  msEdgeSel(true);
}
function msEdgeSel(rebuild) {
  const grp = document.getElementById("edgeSel");
  if (!grp || !MS.edgeGeo) return;
  const g = MS.edgeGeo;
  const idx = MS_DELAYS.indexOf(msNearestMeasured(MS.delay));
  let labs = grp.querySelectorAll(".exlab");
  if (rebuild || labs.length !== MS_DELAYS.length) {
    let h = "";
    MS_DELAYS.forEach((dl, i) => {
      h += `<text class="exlab" data-i="${i}" x="${g.xs[i].toFixed(1)}" y="${g.y1 + 22}" text-anchor="middle" font-size="12" font-weight="400" fill="#A6AFA2">${dl}s</text>`;
    });
    grp.innerHTML = h;
    labs = grp.querySelectorAll(".exlab");
  }
  labs.forEach((t, i) => {
    t.setAttribute("font-weight", i === idx ? 600 : 400);
    t.setAttribute("fill", i === idx ? "#EDE5D3" : "#A6AFA2");
  });
  let dot = grp.querySelector(".edgeSelDot");
  let pill = grp.querySelector(".edgeSelPill");
  if (g.vals[idx] !== null && g.vals[idx] !== undefined) {
    const x = g.xs[idx];
    const y = g.Y(g.vals[idx]);
    const v = g.vals[idx];
    const label = fp(v);
    const pw = Math.max(66, label.length * 7.6 + 18);
    const px = Math.min(Math.max(x, pw / 2 + 4), g.W - pw / 2 - 4);
    const py = Math.max(y - 40, 4);
    const NS = "http://www.w3.org/2000/svg";
    if (!dot) {
      dot = document.createElementNS(NS, "circle");
      dot.setAttribute("class", "edgeSelDot");
      dot.setAttribute("r", "6");
      dot.setAttribute("fill", "#6FB7FF");
      dot.setAttribute("stroke", "#0E1210");
      dot.setAttribute("stroke-width", "2.5");
      grp.appendChild(dot);
    }
    dot.setAttribute("cx", x.toFixed(1));
    dot.setAttribute("cy", y.toFixed(1));
    if (!pill) {
      pill = document.createElementNS(NS, "g");
      pill.setAttribute("class", "edgeSelPill");
      const rc = document.createElementNS(NS, "rect");
      rc.setAttribute("rx", "2");
      rc.setAttribute("fill", "#0E1210");
      rc.setAttribute("stroke", "#3A4238");
      const tx = document.createElementNS(NS, "text");
      tx.setAttribute("text-anchor", "middle");
      tx.setAttribute("font-size", "12");
      tx.setAttribute("font-weight", "600");
      tx.setAttribute("fill", "#EDE5D3");
      pill.appendChild(rc);
      pill.appendChild(tx);
      grp.appendChild(pill);
    }
    const rc = pill.firstChild;
    const tx = pill.lastChild;
    rc.setAttribute("x", (px - pw / 2).toFixed(1));
    rc.setAttribute("y", py.toFixed(1));
    rc.setAttribute("width", pw.toFixed(1));
    rc.setAttribute("height", "24");
    tx.setAttribute("x", px.toFixed(1));
    tx.setAttribute("y", (py + 16).toFixed(1));
    tx.textContent = label;
  } else {
    if (dot) dot.remove();
    if (pill) pill.remove();
  }
}

/* ---------- median bars ---------- */
function msBarsBuild() {
  const wrap = $("#barsWrap");
  const svg = $("#barsChart");
  if (!wrap || !svg) return;
  const W = Math.max(210, Math.floor(wrap.clientWidth) || 280);
  const H = 320;
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.style.width = "100%";
  svg.style.height = "auto";
  const padL = 8;
  const padR = 8;
  const padT = 36;
  const padB = 44;
  const x0 = padL;
  const x1 = W - padR;
  const y0 = padT;
  const y1 = H - padB;
  const meds = MS_DELAYS.map((d) => msMedianAtD(d));
  const nums = meds.filter((v) => v !== null);
  if (!nums.length) {
    svg.innerHTML = "";
    MS.barGeo = null;
    return;
  }
  let mn = Math.min.apply(null, [0].concat(nums));
  let mx = Math.max.apply(null, [0].concat(nums));
  if (mn === mx) {
    mn -= 1;
    mx += 1;
  }
  const pad = (mx - mn) * 0.28;
  mn -= pad;
  mx += pad;
  const Y = (v) => y1 - ((v - mn) / (mx - mn)) * (y1 - y0);
  const zero = Y(0);
  const colW = (x1 - x0) / MS_DELAYS.length;
  const barW = colW * 0.44;
  let h = `<rect id="barHL" x="${x0}" y="${y0 - 6}" width="${Math.max(24, colW - 10).toFixed(1)}" height="${y1 - y0 + 12}" rx="2" fill="rgba(242,169,59,.08)"/>`;
  h += `<line x1="${x0}" y1="${zero.toFixed(1)}" x2="${x1}" y2="${zero.toFixed(1)}" stroke="rgba(236,228,211,.32)" stroke-width="1" stroke-dasharray="4 4"/>`;
  meds.forEach((v, i) => {
    if (v === null) return;
    const bx = x0 + colW * i + (colW - barW) / 2;
    const y = v >= 0 ? Y(v) : zero;
    const bh = Math.max(1, Math.abs(Y(v) - zero));
    h += `<rect class="bar" data-i="${i}" x="${bx.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" rx="1" fill="${v >= 0 ? "#5BD68C" : "#FF6B5E"}"/>`;
    const ly = v >= 0 ? y - 9 : y + bh + 18;
    h += `<text class="blab" data-i="${i}" x="${(bx + barW / 2).toFixed(1)}" y="${ly.toFixed(1)}" text-anchor="middle" font-size="12" font-weight="500" fill="${v >= 0 ? "#7FE3AA" : "#FF9A90"}">${fp(v)}</text>`;
  });
  MS_DELAYS.forEach((dl, i) => {
    const cx = x0 + colW * i + colW / 2;
    h += `<rect class="bhit" data-i="${i}" x="${(x0 + colW * i).toFixed(1)}" y="${y0}" width="${colW.toFixed(1)}" height="${y1 - y0}" fill="transparent" style="cursor:pointer"/>`;
    h += `<text class="bxlab" data-i="${i}" x="${cx.toFixed(1)}" y="${y1 + 24}" text-anchor="middle" font-size="12" fill="#A6AFA2">${dl}s</text>`;
  });
  svg.innerHTML = h;
  MS.barGeo = { x0, x1, y0, y1, colW };
  msBarsHL();
}
function msBarsHL() {
  const svg = $("#barsChart");
  const g = MS.barGeo;
  if (!svg || !g) return;
  const idx = MS_DELAYS.indexOf(msNearestMeasured(MS.delay));
  const hl = svg.querySelector("#barHL");
  if (hl) {
    hl.setAttribute("x", g.x0.toFixed(1));
    hl.style.transform = `translateX(${(g.colW * idx + 5).toFixed(1)}px)`;
  }
  svg.querySelectorAll(".bar").forEach((el) => {
    el.style.opacity = +el.getAttribute("data-i") === idx ? 1 : 0.55;
  });
  svg.querySelectorAll(".bxlab").forEach((el) => {
    const on = +el.getAttribute("data-i") === idx;
    el.setAttribute("fill", on ? "#EDE5D3" : "#A6AFA2");
    el.setAttribute("font-weight", on ? 600 : 400);
  });
}

/* ---------- wallet card ---------- */
function msWalletCard(skeleton) {
  const el = $("#msWalletCard");
  if (!el) return;
  if (skeleton) {
    el.innerHTML =
      '<div class="sk" style="height:18px;width:55%"></div>' +
      '<div class="sk" style="height:14px;width:38%;margin-top:10px"></div>' +
      '<div class="sk" style="height:38px;width:62%;margin-top:16px"></div>' +
      '<div class="sk" style="height:12px;width:48%;margin-top:10px"></div>' +
      '<div class="sk" style="height:64px;width:100%;margin-top:18px"></div>' +
      '<div class="sk" style="height:92px;width:100%;margin-top:14px"></div>';
    return;
  }
  const w = msSelW();
  if (!w) {
    el.innerHTML = '<p class="muted" style="font-size:12px">Select a wallet in the table.</p>';
    return;
  }
  const rated = w.rated;
  const r0 = w.values[0];
  const r30 = w.values[2];
  const r60 = w.values[3];
  const costRows = MS_DELAYS.map((dd, i) => {
    const rr = w.values[i];
    const vv = msVerdictObj(w, dd);
    const keptCost = rr === null ? "n/a" : msKeptDisplay(r0, rr);
    const keptCostTitle = msKeptTitle(r0, rr, true, dd);
    const retHtml =
      rr === null
        ? `<span class="muted" title="No priced fill at ${dd}s delay">n/a</span>`
        : `<span class="${rr > 0 ? "pos" : rr < 0 ? "neg" : ""}">${fp(rr)}</span>`;
    const vHtml = ["COPYABLE", "MARGINAL", "UNCOPYABLE", "NOEDGE"].includes(vv.key)
      ? msPill(vv)
      : `<span class="muted" title="${esc(vv.why)}">${vv.key === "NODATA" ? "n/a" : "—"}</span>`;
    return (
      `<button type="button" class="costrow" data-d="${dd}">` +
      `<span class="cdelay">${dd}s</span>` +
      `<span class="cret">${retHtml}</span>` +
      `<span class="ckept" title="${esc(keptCostTitle)}">${keptCost}</span>` +
      `<span class="cverdict">${vHtml}</span>` +
      `</button>`
    );
  }).join("");
  const isCurated = state.samples.some((sample) => sample.wallet === w.address);
  const deeperAllowed = !isCurated;
  const metaLine = [w.label, w.token].filter(Boolean).join(" · ");
  el.innerHTML =
    `<div class="wchead"><span class="waddr" title="${esc(w.address)}">${esc(shortAddr(w.address))}</span>` +
    `<span class="wcheadbtns"><button class="copybtn" id="msOpenWallet" type="button" title="Open this wallet in the full Wallet dashboard">Open in Wallet</button>` +
    (deeperAllowed ? `<button class="copybtn" id="msDeeper" type="button" title="Run a full live replay instead of the cached scan replay">Deeper replay</button>` : "") +
    `<button class="copybtn" id="copyBtn" type="button">Copy</button></span></div>` +
    `<div class="wtoken"><span class="wtmeta">${esc(metaLine || "—")}</span> <span class="wtpill" id="wtpill"></span>${msThinTag(w)}</div>` +
    `<div class="wret neu" id="wret">—</div>` +
    `<div class="wsub" id="wsub"></div>` +
    `<div class="warch"><b>${esc(w.archetype || "Unrated")}</b><p>${esc(w.archetype_reason || "Not enough priced trades to classify.")}</p></div>` +
    `<div class="mgrid">` +
    `<div class="mcell"><div class="k">Trades</div><div class="v">${w.trades != null ? w.trades : "—"}</div></div>` +
    `<div class="mcell"><div class="k" id="mKeptK">Kept at 30s</div><div class="v" id="mKept">—</div></div>` +
    `<div class="mcell"><div class="k">Coverage</div><div class="v">${rated && w.coverage_pct != null ? `${w.coverage_pct.toFixed(1)}%` : "—"}</div></div>` +
    `<div class="mcell"><div class="k">0s return</div><div class="v ${r0 === null ? "" : r0 > 0 ? "pos" : r0 < 0 ? "neg" : ""}">${r0 === null ? "—" : fp(r0)}</div></div>` +
    `<div class="mcell"><div class="k">30s / 60s</div><div class="v wrap">${r30 === null ? "—" : fp(r30)} / ${r60 === null ? "—" : fp(r60)}</div></div>` +
    `<div class="mcell"><div class="k">Reported PnL</div><div class="v ${rated && w.pnl_usd != null ? (w.pnl_usd > 0 ? "pos" : w.pnl_usd < 0 ? "neg" : "") : ""}">${msUsd(w.pnl_usd)}</div></div>` +
    `</div>` +
    `<div class="wtimes">First trade ${esc(msTs(w.first_ts))}<br>Last trade ${esc(msTs(w.last_ts))}</div>` +
    `<p class="note">Gross return incl. unrealized (mark-to-market)${state.cost ? `, net of ${state.cost.toFixed(1)}% extra cost` : ""}. Not net of fees, slippage or tax.</p>` +
    `<div class="costwait">` +
    `<div class="costhead"><span class="costtitle">Cost of waiting</span><span class="muted costsub">click a row to set delay</span></div>` +
    `<div class="costrows">${costRows}</div>` +
    `</div>`;
  const cb = el.querySelector("#copyBtn");
  if (cb)
    cb.addEventListener("click", function () {
      const txt = w.address;
      const done = () => {
        cb.textContent = "Copied";
        setTimeout(() => {
          if (cb) cb.textContent = "Copy";
        }, 1200);
      };
      if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(txt).then(done, done);
      else done();
    });
  const openBtn = el.querySelector("#msOpenWallet");
  if (openBtn)
    openBtn.addEventListener("click", function () {
      if (MS.replay) msStopReplay(false);
      applyScanRow(w.raw);
    });
  const deeperBtn = el.querySelector("#msDeeper");
  if (deeperBtn)
    deeperBtn.addEventListener("click", function () {
      if (MS.replay) msStopReplay(false);
      switchView("single");
      loadWallet(w.address, { deeper: true });
    });
  el.querySelectorAll(".costrow").forEach((row) => {
    row.addEventListener("click", function () {
      msSetDelay(+row.getAttribute("data-d"));
    });
  });
  el.querySelectorAll(".sk").forEach((s) => s.remove());
  MS.bigPrev = { w: MS.sel, d: MS.delay, val: w.values[0] };
  msWalletFrameUpdate(MS.delay);
}
function msWalletFrameUpdate(rd) {
  const el = $("#msWalletCard");
  if (!el) return;
  if (!el._refs || !el._refs.big || !el._refs.big.isConnected) {
    el._refs = {
      big: el.querySelector("#wret"),
      sub: el.querySelector("#wsub"),
      wp: el.querySelector("#wtpill"),
      mk: el.querySelector("#mKeptK"),
      mv: el.querySelector("#mKept"),
      rows: Array.from(el.querySelectorAll(".costrow")),
      lastNear: -1,
      lastMk: null,
      lastMv: null,
      lastMvTitle: null,
    };
  }
  const refs = el._refs;
  if (!refs.big) return;
  const w = msSelW();
  if (!w) return;
  const r0 = w.values[0];
  const r = msValueAt(w, rd);
  const key = msVerdictKeyFast(w, r);
  const dTxt = Math.round(rd);
  const measured = msIsMeasuredNow(rd);
  const big = refs.big;
  const cls = r === null ? "neu" : r > 0 ? "pos" : r < 0 ? "neg" : "neu";
  if (big._cls !== cls) {
    big.className = `wret ${cls}`;
    big._cls = cls;
  }
  const txt = r === null ? "—" : fp(r);
  if (big._txt !== txt) {
    big.innerHTML = bigNumHtml(txt);
    big._txt = txt;
  }
  const bigTitle = measured ? "Measured at this delay" : "Interpolated between measured delays";
  if (big._title !== bigTitle) {
    big.title = bigTitle;
    big._title = bigTitle;
  }
  const sub = refs.sub;
  if (sub) {
    const stxt =
      dTxt === 0 && measured
        ? "at 0s · zero-delay baseline"
        : r === null || r0 === null
          ? `no data at ${dTxt}s`
          : `at ${dTxt}s${measured ? "" : " (interpolated)"} · ${msPts(r - r0)} vs 0s`;
    if (sub._txt !== stxt) {
      sub.textContent = stxt;
      sub._txt = stxt;
    }
  }
  const wp = refs.wp;
  if (wp && wp.getAttribute("data-v") !== key) {
    const v = msVerdictObj(w, rd);
    wp.setAttribute("data-v", v.key);
    wp.className = `pill wtpill ${v.cls}`;
    wp.textContent = v.label;
    wp.title = v.why;
  }
  const mk = refs.mk;
  if (mk) {
    const mkt = `Kept at ${dTxt}s${measured ? "" : " ≈"}`;
    if (refs.lastMk !== mkt) {
      mk.textContent = mkt;
      refs.lastMk = mkt;
    }
  }
  const mv = refs.mv;
  if (mv) {
    const mvt = r === null ? "n/a" : msKeptDisplay(r0, r);
    if (refs.lastMv !== mvt) {
      mv.textContent = mvt;
      refs.lastMv = mvt;
    }
    const mvtTitle = msKeptTitle(r0, r, measured, dTxt);
    if (refs.lastMvTitle !== mvtTitle) {
      mv.title = mvtTitle;
      refs.lastMvTitle = mvtTitle;
    }
  }
  const near = msNearestMeasured(rd);
  if (refs.lastNear !== near) {
    refs.lastNear = near;
    refs.rows.forEach((row) => {
      row.classList.toggle("sel", +row.getAttribute("data-d") === near);
    });
  }
}

/* ---------- movers ---------- */
function msMoverRowHtml(x) {
  const ch = x.w.address.charCodeAt(1) + x.w.address.charCodeAt(3) * 7;
  const hue = (ch || 0) % 360;
  const col = x.val > 0 ? "pos" : x.val < 0 ? "neg" : "";
  const name = x.w.label || shortAddr(x.w.address);
  const meta = [x.w.label ? shortAddr(x.w.address) : "", x.w.token].filter(Boolean).join(" · ");
  return (
    `<button class="mrow" type="button" data-i="${x.w._i}">` +
    `<span class="av" style="background:hsl(${hue},38%,26%)">${esc((x.w.address || "?").charAt(0).toUpperCase())}</span>` +
    `<span class="mname"><span class="a">${esc(name)}</span><span class="t">${esc(meta)}</span></span>` +
    `<span class="mval"><span class="v ${col}">${fp(x.val)}</span><span class="d">${esc(x.delta)}</span></span>` +
    `</button>`
  );
}
function msRenderMovers() {
  const d = MS.replay ? msNearestMeasured(MS.delay) : msNearestMeasured(MS.delay);
  const base = MS.wallets.filter((w) => w.rated).map((w) => ({ w, r: msValueAt(w, d), r0: w.values[0] }));
  const surv = base
    .filter((x) => x.r !== null)
    .sort((a, b) => b.r - a.r)
    .slice(0, 5);
  surv.forEach((x) => {
    x.val = x.r;
    x.delta = x.r0 === null ? "—" : `${msPts(x.r - x.r0)} vs 0s`;
  });
  const dec = base
    .filter((x) => x.r !== null && x.r0 !== null)
    .map((x) => {
      x.dec = x.r0 - x.r;
      return x;
    })
    .sort((a, b) => b.dec - a.dec)
    .slice(0, 5);
  dec.forEach((x) => {
    x.val = x.r;
    x.delta = `decay ${x.dec.toFixed(2)} pts`;
  });
  const empty = '<div class="muted" style="font-size:12px;padding:6px">No wallets with data at this delay.</div>';
  msApplyMoverList($("#survivorList"), surv, empty);
  msApplyMoverList($("#decayList"), dec, empty);
}
function msApplyMoverList(host, list, empty) {
  if (!host) return;
  if (!list.length) {
    if (host._empty !== true) {
      host.innerHTML = empty;
      host._empty = true;
    }
    return;
  }
  if (
    host._empty === true ||
    host.children.length !== list.length ||
    !host.firstElementChild ||
    !host.firstElementChild.classList.contains("mrow")
  ) {
    host.innerHTML = list.map(msMoverRowHtml).join("");
    host._empty = false;
    return;
  }
  list.forEach((x, i) => {
    const b = host.children[i];
    const ch = x.w.address.charCodeAt(1) + x.w.address.charCodeAt(3) * 7;
    const hue = (ch || 0) % 360;
    const col = x.val > 0 ? "pos" : x.val < 0 ? "neg" : "";
    b.setAttribute("data-i", x.w._i);
    const av = b.querySelector(".av");
    const a = b.querySelector(".mname .a");
    const t = b.querySelector(".mname .t");
    const v = b.querySelector(".mval .v");
    const dd = b.querySelector(".mval .d");
    const name = x.w.label || shortAddr(x.w.address);
    const meta = [x.w.label ? shortAddr(x.w.address) : "", x.w.token].filter(Boolean).join(" · ");
    if (av) {
      av.textContent = (x.w.address || "?").charAt(0).toUpperCase();
      av.style.background = `hsl(${hue},38%,26%)`;
    }
    if (a) a.textContent = name;
    if (t) t.textContent = meta;
    if (v) {
      v.className = `v ${col}`;
      v.textContent = fp(x.val);
    }
    if (dd) dd.textContent = x.delta;
  });
}

/* ---------- filters & table ---------- */
function msVerdictBucket(v) {
  if (v.key === "COPYABLE") return "copyable";
  if (v.key === "MARGINAL") return "marginal";
  if (v.key === "UNCOPYABLE") return "unprofitable";
  if (v.key === "NOEDGE") return "noedge";
  return "unrated";
}
function msVerdictCounts(d) {
  const counts = { all: MS.wallets.length, copyable: 0, marginal: 0, unprofitable: 0, noedge: 0, unrated: 0 };
  MS.wallets.forEach((w) => {
    const bucket = msVerdictBucket(msVerdictObj(w, d));
    counts[bucket] += 1;
  });
  return counts;
}
function msRenderChips() {
  const d = MS.delay;
  const counts = msVerdictCounts(d);
  const items = [
    ["all", "ALL"],
    ["copyable", "COPYABLE"],
    ["marginal", "MARGINAL"],
    ["unprofitable", "UNPROFITABLE"],
    ["noedge", "NO EDGE"],
    ["unrated", "UNRATED"],
  ];
  const host = $("#chips");
  if (!host) return;
  const btns = host.children;
  if (btns.length === items.length && btns[0].classList.contains("chip")) {
    items.forEach((it, i) => {
      const b = btns[i];
      b.classList.toggle("active", MS.filter === it[0]);
      const sp = b.querySelector("span");
      if (sp && sp.textContent !== String(counts[it[0]])) sp.textContent = counts[it[0]];
    });
  } else {
    host.innerHTML = items
      .map(
        (it) =>
          `<button type="button" class="chip ${MS.filter === it[0] ? "active" : ""}" data-f="${it[0]}">${it[1]} <span style="color:#9AA59B">${counts[it[0]]}</span></button>`
      )
      .join("");
  }
}
function msRowsForTable() {
  const d = MS.delay;
  let rows = MS.wallets.map((w) => ({ w, r: msValueAt(w, d), v: msVerdictObj(w, d) }));
  rows.sort((a, b) => {
    if (a.r === null && b.r === null) return a.w._i - b.w._i;
    if (a.r === null) return 1;
    if (b.r === null) return -1;
    return b.r - a.r;
  });
  if (MS.filter === "copyable") rows = rows.filter((x) => x.v.key === "COPYABLE");
  else if (MS.filter === "marginal") rows = rows.filter((x) => x.v.key === "MARGINAL");
  else if (MS.filter === "unprofitable") rows = rows.filter((x) => x.v.key === "UNCOPYABLE");
  else if (MS.filter === "noedge") rows = rows.filter((x) => x.v.key === "NOEDGE");
  else if (MS.filter === "unrated") rows = rows.filter((x) => x.v.key === "UNRATED" || x.v.key === "NODATA");
  return rows;
}
function msMeasureColumns() {
  const th = $("#thead");
  if (!th) return;
  const ths = th.querySelectorAll("th");
  if (ths.length < 6) {
    MS.cols.centers = null;
    MS.cols.lefts = null;
    return;
  }
  const scroll = $("#tableScroll");
  if (!scroll) return;
  const sr = scroll.getBoundingClientRect();
  const centers = [];
  const lefts = [];
  for (let k = 0; k < MS_DELAYS.length; k += 1) {
    const r = ths[1 + k].getBoundingClientRect();
    lefts.push(r.left - sr.left + scroll.scrollLeft);
    centers.push(r.left - sr.left + scroll.scrollLeft + r.width / 2);
  }
  MS.cols.centers = centers;
  MS.cols.lefts = lefts;
  MS.cols.span = Math.abs(centers[1] - centers[0]) || 80;
}
function msMissingSpan(duration) {
  return `<span class="muted" title="No priced fill at ${duration}s delay; shown as n/a rather than counted as 0%.">n/a</span>`;
}
function msHeatCell(w, dd, d, nearest) {
  const v = w.values[MS_DELAYS.indexOf(dd)];
  const cls = `rev${dd === nearest ? " colsel" : ""}`;
  if (v === null || v === undefined) return `<td class="${cls}">${msMissingSpan(dd)}</td>`;
  const a = ((Math.min(Math.abs(v), 30) / 30) * 0.26).toFixed(3);
  const bg = v > 0 ? `rgba(91,214,140,${a})` : `rgba(255,107,94,${a})`;
  const col = v > 0 ? "#7FE3AA" : v < 0 ? "#FF9A90" : "#EDE5D3";
  return `<td class="${cls}" style="background-color:${bg};color:${col}">${fp(v)}</td>`;
}
function msRenderTable() {
  const d = MS.delay;
  const tb = $("#tbody");
  const th = $("#thead");
  if (!tb || !th) return;
  const rows = msRowsForTable();
  const nearest = MS_DELAYS.indexOf(msNearestMeasured(d));
  const dTxt = Math.round(d);
  const measured = msIsMeasuredNow(d);
  const old = {};
  tb.querySelectorAll("tr").forEach((tr) => {
    old[tr.getAttribute("data-a")] = tr.getBoundingClientRect().top;
  });
  th.innerHTML =
    "<tr><th>Wallet</th>" +
    MS_DELAYS.map((x, i) => `<th class="rev${i === nearest ? " colsel" : ""}" title="${i === nearest && !measured ? "Nearest measured delay while replaying" : "Measured delay"}">${x}s</th>`).join("") +
    `<th title="${measured ? `${dTxt}s return as % of 0s return` : "Interpolated between measured delays"}">Kept @${dTxt}s${measured ? "" : " ≈"}</th><th>Verdict</th></tr>`;
  tb.innerHTML = rows
    .map((x) => {
      const w = x.w;
      const r0 = w.values[0];
      const r = x.r;
      const kept = r === null ? "n/a" : msKeptDisplay(r0, r);
      const name = w.label || shortAddr(w.address);
      const meta = [w.label ? shortAddr(w.address) : "", w.token].filter(Boolean).join(" · ");
      const keptTitle = r === null ? `No priced fill at ${dTxt}s delay; shown as n/a` : msKeptTitle(r0, r, measured, dTxt);
      return (
        `<tr data-a="${esc(w.address)}" data-i="${w._i}" tabindex="0" class="${w._i === MS.sel ? "sel" : ""}" title="${esc(w.address)}">` +
        `<td class="rev"><div class="wname"><span class="a">${esc(name)}</span><span class="wmeta"><span class="t">${esc(meta || shortAddr(w.address))}</span>${msThinTag(w)}</span></div></td>` +
        MS_DELAYS.map((dd) => msHeatCell(w, dd, d, nearest)).join("") +
        `<td class="keptcell" title="${esc(keptTitle)}" style="color:${kept === "—" || kept === "n/a" ? "#9AA59B" : "#C6CCBF"}">${kept}</td>` +
        `<td class="vcell">${msPill(x.v)}</td>` +
        `</tr>`
      );
    })
    .join("");
  msMeasureColumns();
  msRenderTableTotal();
  msApplyRevealNow(true);
  msUpdateReplayMarker();
  if (!motionOff()) {
    const moving = [];
    const fresh = tb.querySelectorAll("tr");
    const newTops = [];
    for (let i = 0; i < fresh.length; i += 1) newTops.push(fresh[i].getBoundingClientRect().top);
    for (let i = 0; i < fresh.length; i += 1) {
      const tr = fresh[i];
      const o = old[tr.getAttribute("data-a")];
      if (o === undefined) continue;
      const dy = o - newTops[i];
      if (Math.abs(dy) >= 1) moving.push({ tr, dy });
    }
    moving.forEach((m) => {
      m.tr.classList.add("flip");
      const anim = m.tr.animate(
        [{ transform: `translateY(${m.dy.toFixed(2)}px)` }, { transform: "translateY(0px)" }],
        { duration: 600, easing: "cubic-bezier(.2,.75,.25,1)" }
      );
      m.tr._flipAnim = anim;
      anim.onfinish = () => {
        if (m.tr._flipAnim === anim) m.tr._flipAnim = null;
        m.tr.classList.remove("flip");
      };
      anim.oncancel = () => {
        if (m.tr._flipAnim === anim) m.tr._flipAnim = null;
        m.tr.classList.remove("flip");
      };
    });
  }
  msUpdateReplayMarker();
}
function msRenderTableTotal() {
  const el = $("#tableTotal");
  if (!el) return;
  const meds = MS_DELAYS.map((d) => msMedianAtD(d));
  const nearest = MS_DELAYS.indexOf(msNearestMeasured(MS.delay));
  const cells = meds
    .map((m, i) => {
      const sel = i === nearest ? " colsel" : "";
      if (m === null) return `<td class="${sel.trim()}">${msMissingSpan(MS_DELAYS[i])}</td>`;
      const cls = (m > 0 ? "pos" : m < 0 ? "neg" : "neu") + sel;
      return `<td class="${cls}">${fp(m)}</td>`;
    })
    .join("");
  el.innerHTML =
    `<table><tbody><tr>` +
    `<td><div class="wname"><span class="a">Median</span><span class="t">rated wallets with data</span></div></td>` +
    cells +
    `<td><span class="muted">—</span></td><td><span class="muted">—</span></td>` +
    `</tr></tbody></table>`;
}

/* ---------- replay: continuous sweep, reveal, trail, recede ---------- */
function msReplayMarkerX(rd) {
  const c = MS.cols;
  if (!c.centers) return null;
  const startX = c.lefts ? c.lefts[0] : c.centers[0];
  if (rd <= MS_DELAYS[0]) return startX;
  if (rd >= MS_DELAYS[MS_DELAYS.length - 1]) return c.centers[MS_DELAYS.length - 1];
  let lo = 0;
  while (lo < MS_DELAYS.length - 1 && rd > MS_DELAYS[lo + 1]) lo += 1;
  const a = MS_DELAYS[lo];
  const b = MS_DELAYS[lo + 1];
  const t = (rd - a) / (b - a);
  const xa = lo === 0 ? startX : c.centers[lo];
  return xa + (c.centers[lo + 1] - xa) * t;
}
function msRevealProgress(rd, colIdx, rowFrac) {
  if (!MS.replay) return 1;
  const c = MS.cols;
  if (!c.centers) return 1;
  if (rd >= MS_DELAYS[MS_DELAYS.length - 1]) return 1;
  const cx = msReplayMarkerX(rd);
  const span = (c.span || 80) * 0.55;
  const dist = c.centers[colIdx] - cx + (rowFrac || 0) * span * 0.4;
  if (dist >= span) return 0;
  if (dist <= 0) return 1;
  const k = 1 - dist / span;
  return k * k * (3 - 2 * k);
}
function msApplyCellReveal(el, p) {
  const q = Math.round(p * 200) / 200;
  const off = p < 0.2;
  const rest = p >= 1;
  if (el._rvQ === q && el._rvOff === off && el._rvRest === rest) return;
  if (el._rvQ !== q || el._rvRest !== rest) {
    el.style.opacity = p.toFixed(3);
    el.style.transform = rest ? "" : `translateY(${((1 - p) * 6).toFixed(2)}px)`;
    el._rvQ = q;
    el._rvRest = rest;
  }
  if (el._rvOff !== off) {
    el.classList.toggle("off", off);
    el._rvOff = off;
  }
}
function msApplyCellRevealHead(th, p) {
  const q = Math.round(p * 200) / 200;
  const off = p < 0.2;
  const rest = p >= 1;
  if (th._rvQ === q && th._rvOff === off && th._rvRest === rest) return;
  if (th._rvQ !== q || th._rvRest !== rest) {
    th.style.opacity = rest ? "" : p.toFixed(3);
    th._rvQ = q;
    th._rvRest = rest;
  }
  if (th._rvOff !== off) {
    th.classList.toggle("off", off);
    th._rvOff = off;
  }
}
function msApplyRevealNow() {
  const tb = $("#tbody");
  const th = $("#thead");
  if (!tb) return;
  if (!MS.replay) {
    tb.querySelectorAll("td.rev").forEach((td) => {
      td.style.opacity = "";
      td.style.transform = "";
      td.classList.remove("off");
      td._rvQ = undefined;
      td._rvOff = undefined;
      td._rvRest = undefined;
    });
    if (th)
      th.querySelectorAll("th.rev").forEach((t) => {
        t.style.opacity = "";
        t.classList.remove("off");
        t._rvQ = undefined;
        t._rvOff = undefined;
        t._rvRest = undefined;
      });
    return;
  }
  const rd = MS.replay.d;
  if (th) {
    th.querySelectorAll("th.rev").forEach((t, i) => {
      if (i < 1) return;
      msApplyCellRevealHead(t, msRevealProgress(rd, i - 1, 0));
    });
  }
  const trs = tb.querySelectorAll("tr");
  const n = trs.length;
  trs.forEach((tr, ri) => {
    const rowFrac = n > 1 ? ri / (n - 1) : 0;
    const tds = tr.querySelectorAll("td.rev");
    for (let i = 0; i < MS_DELAYS.length; i += 1) {
      const td = tds[i + 1];
      if (td) msApplyCellReveal(td, msRevealProgress(rd, i, rowFrac));
    }
  });
}
function msMeasureMarkerBox() {
  const scroll = $("#tableScroll");
  const th = $("#thead");
  if (!scroll || !th) return;
  const ths = th.querySelectorAll("th");
  if (ths.length < 6) return;
  const sr = scroll.getBoundingClientRect();
  const hr = ths[1].getBoundingClientRect();
  MS.mark.top = hr.top - sr.top + scroll.scrollTop;
  const scrollH = Math.min(scroll.scrollHeight, scroll.clientHeight);
  MS.mark.h = Math.max(80, scrollH - MS.mark.top - 4);
}
/* afterglow trail (fixed pool of segments, one shared rAF) */
const MS_TRAIL_N = 8;
function msTrailInit() {
  if (MS.trail.els.length) return;
  const mark = $("#replayMark");
  const host = $("#tableScroll");
  if (!mark || !host) return;
  for (let i = 0; i < MS_TRAIL_N; i += 1) {
    const t = document.createElement("div");
    t.className = "trail";
    t.style.opacity = "0";
    host.insertBefore(t, mark);
    MS.trail.els.push(t);
  }
}
function msUpdateTrailEl(el, now) {
  const k = Math.min(1, (now - el._t0) / 1000);
  const op = 1 - k;
  if (k < 0.35) {
    const m = k / 0.35;
    el.style.background = `linear-gradient(90deg,rgba(245,165,36,0),rgba(${Math.round(245 + (79 - 245) * m)},${Math.round(165 + (168 - 165) * m)},${Math.round(36 + (255 - 36) * m)},.20),rgba(79,168,255,0))`;
  } else {
    el.style.background = "linear-gradient(90deg,rgba(79,168,255,0),rgba(79,168,255,.18),rgba(79,168,255,0))";
  }
  el.style.opacity = (op * 0.55).toFixed(3);
  if (k >= 1) {
    el.style.opacity = "0";
    el._on = false;
  }
}
function msTrailAdvance(now) {
  const els = MS.trail.els;
  for (let i = 0; i < els.length; i += 1) {
    const el = els[i];
    if (el._on) msUpdateTrailEl(el, now);
  }
}
function msTrailTick(x, now) {
  if (motionOff() || !MS.replay) return;
  if (!MS.trail.els.length) msTrailInit();
  if (!MS.trail.els.length) return;
  const t = now != null ? now : performance.now();
  MS.trail.lastT = t;
  const seg = MS.trail.els[MS.trail.ptr];
  MS.trail.ptr = (MS.trail.ptr + 1) % MS_TRAIL_N;
  seg.style.top = `${MS.mark.top.toFixed(1)}px`;
  seg.style.height = `${MS.mark.h.toFixed(1)}px`;
  seg.style.transform = `translate3d(${x.toFixed(2)}px,0,0)`;
  seg.style.opacity = "0.55";
  seg.classList.remove("cool", "warm");
  seg.classList.add("cool");
  seg.style.background = "linear-gradient(90deg,rgba(245,165,36,0),rgba(245,165,36,.20),rgba(245,165,36,0))";
  seg._t0 = t;
  seg._on = true;
}
function msHideTrails() {
  if (MS.trail.raf) {
    cancelAnimationFrame(MS.trail.raf);
    MS.trail.raf = 0;
  }
  MS.trail.els.forEach((t) => {
    t._on = false;
    t.style.opacity = "0";
  });
}
function msUpdateReplayMarker(now) {
  const mark = $("#replayMark");
  if (!mark) return;
  if (!MS.replay) {
    mark.classList.remove("on");
    return;
  }
  if (!MS.cols.centers) msMeasureColumns();
  if (!MS.cols.centers) {
    mark.classList.remove("on");
    return;
  }
  const d = MS.replay.d;
  const cx = msReplayMarkerX(d);
  if (!mark.classList.contains("on")) mark.classList.add("on");
  if (mark._h !== MS.mark.h) {
    mark.style.height = `${MS.mark.h.toFixed(1)}px`;
    mark._h = MS.mark.h;
  }
  if (mark._top !== MS.mark.top) {
    mark.style.top = `${MS.mark.top.toFixed(1)}px`;
    mark._top = MS.mark.top;
  }
  const tf = `translate3d(${cx.toFixed(2)}px,0,0)`;
  if (mark._tf !== tf) {
    mark.style.transform = tf;
    mark._tf = tf;
  }
  if (cx !== MS.trail.lastX && !motionOff()) {
    MS.trail.lastX = cx;
    msTrailTick(cx, now);
  }
}
/* EFFECT 2: losers recede smoothly — only for negative values, never profitable rows */
function msClearRowRecede() {
  const tb = $("#tbody");
  if (!tb) return;
  tb.querySelectorAll("tr").forEach((tr) => {
    tr.style.transform = "";
    tr.style.opacity = "";
    tr.style.filter = "";
    tr.classList.remove("rec001", "rec002", "rec003");
  });
}
function msSetRowRecede(tr, r, rated, row) {
  if (motionOff()) {
    if (!row || row.recedeKey !== 0) {
      tr.style.transform = "";
      tr.style.opacity = "";
      tr.style.filter = "";
      if (row) row.recedeKey = 0;
    }
    return;
  }
  let s = 0;
  if (rated && r !== null && r !== undefined) {
    if (r <= -1.5) s = 1;
    else if (r < 0) s = 1 + r / 1.5;
  }
  const key = Math.round(s * 200) / 200;
  if (row) {
    if (row.recedeKey === key) return;
    row.recedeKey = key;
  }
  if (key <= 0) {
    if (tr.style.transform) tr.style.transform = "";
    if (tr.style.opacity) tr.style.opacity = "";
    if (tr.style.filter) tr.style.filter = "";
    return;
  }
  const sc = 1 - 0.03 * key;
  const ty = 2 * key;
  const op = 1 - 0.55 * key;
  tr.style.transform = `translateY(${ty.toFixed(2)}px) scale(${sc.toFixed(4)})`;
  tr.style.opacity = op.toFixed(3);
  if (tr.style.filter) tr.style.filter = "";
}
function msTableFrameUpdate(rd, rowsArg) {
  const tb = $("#tbody");
  const thead = $("#thead");
  if (!tb || !thead) return;
  const replaying = Boolean(MS.replay);
  const measured = msIsMeasuredNow(rd);
  const near = msNearestMeasured(rd);
  const nearIdx = MS_DELAYS.indexOf(near);
  const dTxt = Math.round(rd);
  const ths = thead.querySelectorAll("th");
  let rows = rowsArg;
  if (!rows) {
    if (MS.replay && MS.replay.rows) rows = MS.replay.rows;
    else {
      const built = msBuildReplayRows();
      rows = built ? built.rows : [];
    }
  }
  if (ths.length > 6) {
    if (thead._nearIdx !== nearIdx) {
      for (let i = 0; i < MS_DELAYS.length; i += 1) {
        const th = ths[1 + i];
        if (th) th.classList.toggle("colsel", i === nearIdx);
      }
      thead._nearIdx = nearIdx;
    }
    const keptHeader = `Kept @${dTxt}s${measured ? "" : " ≈"}`;
    if (thead._keptText !== keptHeader) {
      ths[6].textContent = keptHeader;
      thead._keptText = keptHeader;
    }
    const keptTitle = measured ? `${dTxt}s return as % of 0s return` : "Interpolated between measured delays";
    if (ths[6].title !== keptTitle) ths[6].title = keptTitle;
    if (replaying) {
      for (let i = 0; i < MS_DELAYS.length; i += 1) {
        const th = ths[1 + i];
        if (th) msApplyCellRevealHead(th, msRevealProgress(rd, i, 0));
      }
    }
  }
  for (let ri = 0; ri < rows.length; ri += 1) {
    const row = rows[ri];
    const tr = row.tr;
    if (!tr || !tr.isConnected) continue;
    const w = row.w;
    const r0 = w.values[0];
    const r = msValueAt(w, rd);
    const key = msVerdictKeyFast(w, r);
    if (row.lastKey !== key) {
      row.lastKey = key;
      if (row.vCell) {
        const v = msVerdictObj(w, rd);
        row.vCell.setAttribute("data-v", v.key);
        row.vCell.innerHTML = msPill(v);
      }
    }
    if (row.keptCell) {
      const kept = r === null ? "n/a" : msKeptDisplay(r0, r);
      if (row.lastKept !== kept) {
        row.keptCell.textContent = kept;
        row.lastKept = kept;
        const tone = kept === "—" || kept === "n/a" ? "#9AA59B" : "#C6CCBF";
        if (row.lastKeptTone !== tone) {
          row.keptCell.style.color = tone;
          row.lastKeptTone = tone;
        }
      }
      const keptTitle = r === null ? `No priced fill at ${dTxt}s delay; shown as n/a` : msKeptTitle(r0, r, measured, dTxt);
      if (row.lastKeptTitle !== keptTitle) {
        row.keptCell.title = keptTitle;
        row.lastKeptTitle = keptTitle;
      }
    }
    const tds = row.delayTds;
    if (row._lastNear !== nearIdx) {
      row._lastNear = nearIdx;
      for (let i = 0; i < MS_DELAYS.length; i += 1) {
        const td = tds[i];
        if (td) td.classList.toggle("colsel", i === nearIdx);
      }
    }
    if (replaying) {
      for (let i = 0; i < MS_DELAYS.length; i += 1) {
        const td = tds[i];
        if (td) msApplyCellReveal(td, msRevealProgress(rd, i, row.rowFrac));
      }
      const gtd = tds[nearIdx];
      if (gtd) {
        if (row.glowIdx !== nearIdx) {
          if (row.glowIdx >= 0 && tds[row.glowIdx]) tds[row.glowIdx].classList.remove("glow-on");
          row.glowIdx = nearIdx;
          gtd.classList.add("glow-on");
          row.lastGlowKey = null;
        }
        let glow;
        let tw;
        if (r === null || r === undefined) {
          glow = 0;
          tw = 0;
        } else {
          const mag = Math.min(1, Math.abs(r) / 12);
          const positive = r > 0;
          glow = positive ? 0.45 + 0.5 * mag : Math.max(0.1, 0.26 * (1 - mag * 0.5));
          tw = positive ? 0.3 + 0.7 * mag : 0.18;
        }
        const glowKey = `${Math.round(glow * 40)}|${Math.round(tw * 30)}`;
        if (row.lastGlowKey !== glowKey) {
          gtd.style.setProperty("--glow", glow.toFixed(3));
          gtd.style.setProperty("--tw", tw.toFixed(3));
          row.lastGlowKey = glowKey;
        }
      }
    } else if (row.glowIdx >= 0) {
      if (tds[row.glowIdx]) tds[row.glowIdx].classList.remove("glow-on");
      row.glowIdx = -1;
      row.lastGlowKey = null;
    }
    msSetRowRecede(tr, r, w.rated, row);
  }
}
function msReplayApplyContinuous(d, force, now) {
  if (!Number.isFinite(Number(d))) return;
  d = Number(d);
  const R = MS.replay;
  if (!R) return;
  const prevD = R.prevD;
  R.d = d;
  MS.delay = d;
  if (prevD !== null && Math.abs(prevD - d) < 1e-7 && !force) return;
  R.prevD = d;
  const t = now != null ? now : performance.now();
  msApplyAccentContinuous(d);
  const stats = msReplayQuickStats(d);
  const hlKey = `${Math.round(d)}|${stats.measured ? 1 : 0}|${stats.counts.UNCOPYABLE || 0}|${stats.counts.NOEDGE || 0}|${stats.missing}|${stats.ratedTotal}|${state.cost}`;
  if (force || (R.lastHeadlineKey !== hlKey && t - (R.lastHeadlineAt || 0) >= 90)) {
    R.lastHeadlineKey = hlKey;
    R.lastHeadlineAt = t;
    msSetHeadline(msHeadlineParts(d), false);
  }
  if (force || R.lastKpiSig !== stats.kpiSig) {
    R.lastKpiSig = stats.kpiSig;
    msKpiFrameUpdate(d);
  }
  msRenderDelayCap();
  const near = msNearestMeasured(d);
  if (R.near !== near) {
    R.near = near;
    msRenderSeg();
    msEdgeSel();
    msBarsHL();
    msRenderChips();
    if (R.movNear !== near) {
      R.movNear = near;
      msRenderMovers();
    }
  }
  msTableFrameUpdate(d);
  msWalletFrameUpdate(d);
  msUpdateReplayMarker(t);
}
function msUpdateReplayFrame(now) {
  const R = MS.replay;
  if (!R || R.token !== MS.replayToken) return;
  if (R.scrubbing) {
    MS.replayRaf = 0;
    return;
  }
  const last = R.lastNow || now;
  const rawDt = Math.max(0, Math.min(60, now - last));
  R.lastNow = now;
  msTrailAdvance(now);
  if (!motionOff() && MS.particles.ctx) msDrawHeaderParticles(rawDt / 1000, false, now);
  if (R.phase === "return") {
    const elapsed = Math.max(0, now - R.returnStart);
    const k = Math.min(1, elapsed / MS_RETURN_MS);
    const e = k < 0.5 ? 4 * k * k * k : 1 - Math.pow(-2 * k + 2, 3) / 2;
    const d = R.returnFrom + (R.returnTo - R.returnFrom) * e;
    R.vms = MS_DURATION;
    msReplayApplyContinuous(d, false, now);
    if (k >= 1) {
      msFinishReplay();
      return;
    }
    MS.replayRaf = requestAnimationFrame(msUpdateReplayFrame);
    return;
  }
  R.vms = (R.vms || 0) + rawDt * (R.slow ? 0.3 : 1);
  const ms = R.vms;
  if (ms >= MS_DURATION) {
    R.vms = MS_DURATION;
    R.phase = "return";
    R.returnStart = now;
    R.returnFrom = 600;
    R.returnTo = MS_RETURN_DELAY;
    R.prevD = null;
    msReplayApplyContinuous(600, true, now);
    MS.replayRaf = requestAnimationFrame(msUpdateReplayFrame);
    return;
  }
  const r = msReplayValueAt(ms);
  msReplayApplyContinuous(r.d, false, now);
  MS.replayRaf = requestAnimationFrame(msUpdateReplayFrame);
}
function msUpdateReplayStepped(now) {
  const R = MS.replay;
  if (!R || R.token !== MS.replayToken) return;
  const ms = Math.max(0, now - R.t0);
  const stepMs = (MS_DURATION + MS_RETURN_MS) / MS_DELAYS.length;
  const i = Math.max(0, Math.min(MS_DELAYS.length - 1, Math.floor(ms / stepMs)));
  if (i !== R.idx || R.stepInit !== i) {
    R.idx = i;
    R.stepInit = i;
    msReplayApplyContinuous(MS_DELAYS[i], true, now);
  }
  if (ms >= stepMs * MS_DELAYS.length) {
    msFinishReplay();
    return;
  }
  MS.replayRaf = requestAnimationFrame(msUpdateReplayStepped);
}
function msStartReplay() {
  if (!MS.wallets.length) return;
  if (MS.replay) msStopReplay(false);
  if (MS.replayRaf) {
    cancelAnimationFrame(MS.replayRaf);
    MS.replayRaf = 0;
  }
  MS.replayToken = (MS.replayToken || 0) + 1;
  const built = msBuildReplayRows();
  MS.replay = {
    token: MS.replayToken,
    t0: performance.now(),
    vms: 0,
    lastNow: performance.now(),
    slow: false,
    d: 0,
    prevD: null,
    near: null,
    movNear: null,
    idx: 0,
    stepInit: -1,
    scrubbing: false,
    phase: "forward",
    returnStart: 0,
    returnFrom: 600,
    returnTo: MS_RETURN_DELAY,
    rows: built ? built.rows : [],
    ths: built ? built.ths : null,
    thRev: built ? built.thRev : null,
    startFilter: MS.filter,
    lastKpiSig: null,
    lastHeadlineKey: null,
    lastHeadlineAt: 0,
  };
  const btn = $("#replayBtn");
  if (btn) {
    btn.classList.add("playing");
    btn.setAttribute("aria-pressed", "true");
    const rbi = btn.querySelector(".rbi");
    const rbl = btn.querySelector(".rbl");
    if (rbi) rbi.textContent = "■";
    if (rbl) rbl.textContent = "Stop";
    btn.setAttribute("aria-label", "Stop replay");
  }
  document.body.classList.add("replaying");
  msStopParticles();
  msParticlesSetIntensity(true);
  msTrailInit();
  MS.trail.lastX = -1;
  MS.rowOrder = Array.from($("#tbody").querySelectorAll("tr")).map((tr) => tr.getAttribute("data-a"));
  msMeasureColumns();
  msMeasureMarkerBox();
  msReplayApplyContinuous(0, true, performance.now());
  if (motionOff()) {
    MS.replay.t0 = performance.now();
    MS.replayRaf = requestAnimationFrame(msUpdateReplayStepped);
  } else {
    MS.replayRaf = requestAnimationFrame(msUpdateReplayFrame);
  }
}
function msRestoreRowOrder() {
  const tb = $("#tbody");
  if (!tb || !MS.rowOrder || !MS.rowOrder.length) return;
  const rows = Array.from(tb.querySelectorAll("tr"));
  if (rows.length !== MS.rowOrder.length) return;
  const byAddr = new Map(rows.map((tr) => [tr.getAttribute("data-a"), tr]));
  const ordered = MS.rowOrder.map((address) => byAddr.get(address));
  if (ordered.some((tr) => !tr)) return;
  const frag = document.createDocumentFragment();
  ordered.forEach((tr) => {
    tr.style.transition = "";
    tr.style.transform = "";
    tr.classList.remove("flip");
    tr.style.zIndex = "";
    frag.appendChild(tr);
  });
  tb.appendChild(frag);
}
function msStopReplay(final, celebrate, stopDelay) {
  if (!MS.replay) return;
  if (MS.replayRaf) {
    cancelAnimationFrame(MS.replayRaf);
    MS.replayRaf = 0;
  }
  const stopD = stopDelay != null ? stopDelay : final ? 600 : msNearestMeasured(MS.replay.d);
  const wasFinal = final;
  const replayRows = MS.replay.rows || [];
  const startFilter = MS.replay.startFilter;
  MS.replayToken = (MS.replayToken || 0) + 1;
  MS.replay = null;
  document.body.classList.remove("replaying");
  document.body.classList.remove("scrubbing");
  document.body.classList.remove("slowmo");
  msClearRowRecede();
  msHideTrails();
  const btn = $("#replayBtn");
  if (btn) {
    btn.classList.remove("playing");
    btn.setAttribute("aria-pressed", "false");
    const rbi = btn.querySelector(".rbi");
    const rbl = btn.querySelector(".rbl");
    if (rbi) rbi.textContent = "▶";
    if (rbl) rbl.textContent = "Replay";
    btn.setAttribute("aria-label", "Replay sweep");
  }
  msParticlesSetIntensity(false);
  if (!motionOff()) msStartParticles();
  const mark = $("#replayMark");
  if (mark) mark.classList.remove("on");
  MS.delay = stopD;
  msApplyAccent(stopD);
  MS.kpiPrev = null;
  MS.bigPrev = null;
  msRenderDelayCap();
  msSetHeadline(msHeadlineParts(stopD), false);
  msRenderKpis();
  msRenderSeg();
  msEdgeSel();
  msBarsHL();
  msWalletCard();
  msRenderMovers();
  msRenderChips();
  const keepDom =
    replayRows.length > 0 &&
    MS.filter === startFilter &&
    replayRows.every((r) => r.tr && r.tr.isConnected) &&
    replayRows.length === $("#tbody").querySelectorAll("tr").length;
  if (keepDom) {
    replayRows.forEach((row) => {
      row.delayTds.forEach((td) => {
        if (!td) return;
        td.classList.remove("glow-on");
        td.style.removeProperty("--glow");
        td.style.removeProperty("--tw");
      });
      row.tr.classList.remove("win-flash");
      row.glowIdx = -1;
      row.lastGlowKey = null;
      row.recedeKey = null;
    });
    msClearRowRecede();
    msApplyRevealNow();
    msTableFrameUpdate(stopD, replayRows);
    const curOrder = Array.from($("#tbody").querySelectorAll("tr")).map((tr) => tr.getAttribute("data-a"));
    if (!MS.rowOrder || curOrder.join("|") !== MS.rowOrder.join("|")) msRestoreRowOrder();
    msRenderTableTotal();
  } else {
    msRenderTable();
    msRestoreRowOrder();
    msRenderTableTotal();
    msApplyRevealNow();
  }
  if (wasFinal) msEndVerdictSettle();
  if (celebrate) msStartFinale();
}
function msFinishReplay() {
  msStopReplay(true, true, MS_RETURN_DELAY);
}
function msStartFinale() {
  if (motionOff()) return;
  SFX.finale();
  const scroll = $("#tableScroll");
  const tb = $("#tbody");
  if (!scroll || !tb) return;
  msMeasureColumns();
  msMeasureMarkerBox();
  const trs = tb.querySelectorAll("tr");
  let shown = 0;
  for (let i = 0; i < trs.length && shown < 3; i += 1) {
    const tr = trs[i];
    const w = MS.wallets[+tr.getAttribute("data-i")];
    if (!w) continue;
    const rr = msValueAt(w, MS.delay);
    if (rr !== null && rr > 0) {
      tr.classList.add("win-flash");
      shown += 1;
      const row = tr;
      const extra = shown * 90;
      setTimeout(() => row.classList.remove("win-flash"), 1900 + extra);
    }
  }
  const k3 = $("#k3");
  const kc = k3 && k3.closest ? k3.closest(".card") : null;
  if (kc) {
    kc.classList.remove("kpi-final");
    void kc.offsetWidth;
    kc.classList.add("kpi-final");
    setTimeout(() => kc.classList.remove("kpi-final"), 1900);
  }
  if (MS.cols.centers && MS.cols.centers.length) {
    const oldWave = document.getElementById("finishWave");
    if (oldWave) oldWave.remove();
    const wv = document.createElement("div");
    wv.className = "finishwave";
    wv.id = "finishWave";
    const bandH = 110;
    const colW = MS.cols.span * 0.9;
    wv.style.left = `${(MS.cols.centers[MS.cols.centers.length - 1] - colW / 2).toFixed(1)}px`;
    wv.style.top = `${MS.mark.top.toFixed(1)}px`;
    wv.style.width = `${colW.toFixed(1)}px`;
    wv.style.height = `${bandH}px`;
    wv.style.setProperty("--waveDist", `${Math.max(0, MS.mark.h - bandH).toFixed(1)}px`);
    scroll.appendChild(wv);
    setTimeout(() => wv.remove(), 1700);
  }
}

/* ---------- delay accent + header particles ---------- */
const MS_ACC_G = [34, 197, 94];
const MS_ACC_B = [79, 168, 255];
function msMixAccent(t) {
  t = Math.max(0, Math.min(1, t));
  const r = Math.round(MS_ACC_G[0] + (MS_ACC_B[0] - MS_ACC_G[0]) * t);
  const g = Math.round(MS_ACC_G[1] + (MS_ACC_B[1] - MS_ACC_G[1]) * t);
  const b = Math.round(MS_ACC_G[2] + (MS_ACC_B[2] - MS_ACC_G[2]) * t);
  const hex = `#${((1 << 24) + (r << 16) + (g << 8) + b).toString(16).slice(1)}`;
  return { r, g, b, hex };
}
function msAccentTForDelay(d) {
  d = Number(d);
  if (!Number.isFinite(d)) return 0;
  const i = MS_DELAYS.indexOf(d);
  if (i >= 0) return i / (MS_DELAYS.length - 1);
  let t = 0;
  if (d <= MS_DELAYS[0]) t = 0;
  else if (d >= MS_DELAYS[MS_DELAYS.length - 1]) t = 1;
  else {
    let i2 = 0;
    while (i2 < MS_DELAYS.length - 1 && d > MS_DELAYS[i2 + 1]) i2 += 1;
    const a = MS_DELAYS[i2];
    const b = MS_DELAYS[i2 + 1];
    const k = (d - a) / (b - a);
    const ta = i2 / (MS_DELAYS.length - 1);
    const tb = (i2 + 1) / (MS_DELAYS.length - 1);
    t = ta + (tb - ta) * k;
  }
  return t;
}
function msApplyAccentContinuous(d) {
  const t = msAccentTForDelay(d);
  const c = msMixAccent(t);
  const card = document.querySelector(".delaycard");
  if (card && card._accHex !== c.hex) {
    card.style.setProperty("--acc", c.hex);
    card.style.setProperty("--acc-wash", `rgba(${c.r},${c.g},${c.b},0.07)`);
    card._accHex = c.hex;
  }
  const mark = $("#replayMark");
  if (mark && mark._accHex !== c.hex) {
    mark.style.boxShadow = `0 0 14px 3px ${c.hex}`;
    mark._accHex = c.hex;
  }
  const P = MS.particles;
  P.target = t;
  P.replayDelay = d;
  if (motionOff()) {
    P.t = t;
    P.start = 0;
    if (P.ctx) msDrawHeaderParticles(0, true, performance.now());
  }
}
function msApplyAccent(d) {
  const t = msAccentTForDelay(d);
  const c = msMixAccent(t);
  const card = document.querySelector(".delaycard");
  if (card) {
    card.style.setProperty("--acc", c.hex);
    card.style.setProperty("--acc-wash", `rgba(${c.r},${c.g},${c.b},0.07)`);
    card._accHex = c.hex;
  }
  const mark = $("#replayMark");
  if (mark) mark._accHex = null;
  const P = MS.particles;
  P.target = t;
  P.replayDelay = null;
  if (motionOff()) {
    P.t = t;
    P.start = 0;
    if (P.ctx) msDrawHeaderParticles(0, true, performance.now());
  }
}
const MS_P_MAX = 140;
function msMakeParticleField() {
  const P = MS.particles;
  if (P.field) return;
  P.field = new Array(MS_P_MAX);
  for (let i = 0; i < MS_P_MAX; i += 1) {
    const z = Math.random();
    P.field[i] = {
      x: Math.random(),
      y: Math.random(),
      r: 0.6 + z * 1.1,
      a: 0.25 + z * 0.35,
      vx: 0.008 + Math.random() * 0.018,
      vy: (Math.random() * 2 - 1) * 0.006,
      ph: Math.random() * 6.283185307,
      fr: 0.15 + Math.random() * 0.35,
    };
  }
}
function msParticlesSetIntensity(on) {
  const P = MS.particles;
  P.intTarget = on ? 1 : 0;
  P.intStart = 0;
  if (motionOff()) {
    P.inten = P.intTarget;
    if (P.ctx) msDrawHeaderParticles(0, true, performance.now());
  }
}
function msResizeHeaderParticles() {
  const P = MS.particles;
  if (!P.canvas) return;
  const host = P.canvas.parentElement;
  if (!host) return;
  const r = host.getBoundingClientRect();
  const w = Math.max(1, Math.round(r.width));
  const h = Math.max(1, Math.round(r.height || 1));
  const dpr = Math.min(window.devicePixelRatio || 1, 1.5);
  if (w === P.w && h === P.h && dpr === P.dpr) return;
  P.w = w;
  P.h = h;
  P.dpr = dpr;
  P.canvas.width = Math.max(1, Math.round(w * dpr));
  P.canvas.height = Math.max(1, Math.round(h * dpr));
  if (P.ctx) P.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  if (motionOff()) msDrawHeaderParticles(0, true, performance.now());
}
function msDrawHeaderParticles(dt, staticFrame, now) {
  const P = MS.particles;
  if (!P.ctx || !P.field) return;
  now = now || performance.now();
  const reduced = motionOff();
  if (!reduced) {
    if (P.t !== P.target) {
      if (!P.start) {
        P.start = now;
        P.from = P.t;
      }
      const k = Math.min(1, (now - P.start) / 450);
      const e = 1 - Math.pow(1 - k, 3);
      P.t = P.from + (P.target - P.from) * e;
      if (k >= 1) {
        P.t = P.target;
        P.start = 0;
      }
    } else if (P.start) P.start = 0;
    if (P.inten !== P.intTarget) {
      if (!P.intStart) {
        P.intStart = now;
        P.intFrom = P.inten;
      }
      const k = Math.min(1, (now - P.intStart) / 600);
      const e = k < 0.5 ? 2 * k * k : 1 - Math.pow(-2 * k + 2, 2) / 2;
      P.inten = P.intFrom + (P.intTarget - P.intFrom) * e;
      if (k >= 1) {
        P.inten = P.intTarget;
        P.intStart = 0;
      }
    } else if (P.intStart) P.intStart = 0;
  } else {
    P.t = P.target;
    P.inten = P.intTarget;
  }
  const rr = Math.round(MS_ACC_G[0] + (MS_ACC_B[0] - MS_ACC_G[0]) * P.t);
  const gg = Math.round(MS_ACC_G[1] + (MS_ACC_B[1] - MS_ACC_G[1]) * P.t);
  const bb = Math.round(MS_ACC_G[2] + (MS_ACC_B[2] - MS_ACC_G[2]) * P.t);
  const inten = P.inten;
  const count = Math.round(60 + (MS_P_MAX - 60) * inten);
  let speedBase = 1 - 0.82 * P.t;
  if (MS.replay && P.replayDelay !== null) {
    const nd = Math.max(0, Math.min(1, P.replayDelay / 600));
    speedBase = 1 - 0.8 * nd;
  }
  const dotAlpha = 0.045 + 0.62 * (inten * inten);
  const step = Math.min(dt || 0, 0.05) * speedBase;
  if (!staticFrame && !reduced && step > 0) {
    for (let i = 0; i < count; i += 1) {
      const p = P.field[i];
      p.x += (p.vx + Math.sin(now * 0.00045 * p.fr + p.ph) * 0.0015) * step;
      p.y += p.vy * step;
      if (p.y < -0.06) p.y = 1.06;
      if (p.x < -0.06) p.x = 1.06;
      else if (p.x > 1.06) p.x = -0.06;
    }
  }
  P.ctx.clearRect(0, 0, P.w, P.h);
  const hostW = P.canvas.parentElement ? P.canvas.parentElement.getBoundingClientRect().width : P.w;
  const titleEl = document.querySelector(".topbar h1");
  const headlineEl = document.getElementById("headline");
  function blocked(px, py) {
    const hr = P.canvas.getBoundingClientRect();
    if (titleEl) {
      const r = titleEl.getBoundingClientRect();
      if (px > r.left - hr.left - 12 && px < r.right - hr.left + 12 && py > r.top - hr.top - 6 && py < r.bottom - hr.top + 6) return true;
    }
    if (headlineEl && headlineEl.textContent) {
      const r = headlineEl.getBoundingClientRect();
      if (px > r.left - hr.left - 10 && px < r.right - hr.left + 10 && py > r.top - hr.top - 4 && py < r.bottom - hr.top + 4) return true;
    }
    return false;
  }
  for (let i = 0; i < count; i += 1) {
    const p = P.field[i];
    const ex = Math.min(1, Math.min(p.x, 1 - p.x) / 0.14);
    const ey = Math.min(1, Math.min(p.y, 1 - p.y) / 0.2);
    const ex2 = 0.08 + 0.35 * p.x;
    const edge = Math.max(0, Math.min(ex, ey, Math.min(1, ex2 / 0.8)));
    if (edge <= 0.01) continue;
    const px = p.x * P.w;
    const py = p.y * P.h;
    if (blocked(px, py)) continue;
    const a = (0.55 + 0.45 * p.a) * dotAlpha * edge;
    if (a <= 0.006) continue;
    const radP = (1.5 + p.r * 0.9) * (0.85 + 0.55 * inten);
    P.ctx.globalAlpha = Math.min(1, a);
    const g = P.ctx.createRadialGradient(px, py, 0, px, py, radP * 2.2);
    g.addColorStop(0, `rgba(${rr},${gg},${bb},1)`);
    g.addColorStop(0.35, `rgba(${rr},${gg},${bb},0.55)`);
    g.addColorStop(1, `rgba(${rr},${gg},${bb},0)`);
    P.ctx.fillStyle = g;
    P.ctx.beginPath();
    P.ctx.arc(px, py, radP * 2.2, 0, 6.283185307);
    P.ctx.fill();
  }
  P.ctx.globalAlpha = 1;
}
function msParticleTick(now) {
  const P = MS.particles;
  if (!P.running) return;
  if (document.hidden) {
    P.running = false;
    P.raf = 0;
    return;
  }
  const dt = (now - P.last) / 1000;
  P.last = now;
  msDrawHeaderParticles(dt, false, now);
  P.raf = requestAnimationFrame(msParticleTick);
}
function msStartParticles() {
  const P = MS.particles;
  if (motionOff() || document.hidden || P.running) return;
  P.running = true;
  P.last = performance.now();
  P.raf = requestAnimationFrame(msParticleTick);
}
function msStopParticles() {
  const P = MS.particles;
  P.running = false;
  if (P.raf) cancelAnimationFrame(P.raf);
  P.raf = 0;
}
function msInitHeaderParticles() {
  const P = MS.particles;
  if (P.canvas) return;
  P.canvas = document.getElementById("headerParticles");
  if (!P.canvas) return;
  P.ctx = P.canvas.getContext("2d");
  if (!P.ctx) return;
  msMakeParticleField();
  P.t = msAccentTForDelay(MS.delay);
  P.target = P.t;
  P.from = P.t;
  P.start = 0;
  msResizeHeaderParticles();
  if (motionOff()) msDrawHeaderParticles(0, true, performance.now());
  else msStartParticles();
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) {
      msStopParticles();
      if (MS.replay) msStopReplay(false);
    } else if (motionOff()) {
      msDrawHeaderParticles(0, true, performance.now());
    } else {
      msStartParticles();
    }
  });
}

/* ---------- delay selection & scrubbing ---------- */
function msSetDelay(d) {
  msStopReplay(false);
  if (MS.delay === d) return;
  MS.delay = d;
  msApplyAccent(d);
  msSetHeadline(msHeadlineParts(d), false);
  msRenderSeg();
  msRenderKpis();
  msEdgeSel();
  msBarsHL();
  msWalletCard();
  msRenderMovers();
  msRenderChips();
  msRenderTable();
  msApplyRevealNow(true);
}
function msToggleReplay() {
  SFX.unlock();
  if (MS.replay) {
    msStopReplay(false);
    SFX.click();
  } else {
    SFX.lever();
    SFX.resetDelay();
    msStartReplay();
  }
}
function msSnapRailDelay(d) {
  const f = msDelayLogFrac(d);
  let best = d;
  let bd = 0.05;
  for (let i = 0; i < MS_DELAYS.length; i += 1) {
    const dist = Math.abs(f - msDelayLogFrac(MS_DELAYS[i]));
    if (dist < bd) {
      bd = dist;
      best = MS_DELAYS[i];
    }
  }
  return best;
}
function msDelayForMarkerX(x) {
  const c = MS.cols;
  if (!c.centers) return 0;
  const startX = c.lefts ? c.lefts[0] : c.centers[0];
  const dx = [0];
  const xs = [startX];
  for (let i = 1; i < MS_DELAYS.length; i += 1) {
    dx.push(MS_DELAYS[i]);
    xs.push(c.centers[i]);
  }
  if (x <= xs[0]) return 0;
  if (x >= xs[xs.length - 1]) return MS_DELAYS[MS_DELAYS.length - 1];
  for (let i = 0; i < xs.length - 1; i += 1) {
    if (x <= xs[i + 1]) {
      const t = (x - xs[i]) / (xs[i + 1] - xs[i]);
      return dx[i] + (dx[i + 1] - dx[i]) * t;
    }
  }
  return MS_DELAYS[MS_DELAYS.length - 1];
}
function msMsForDelay(target) {
  if (target <= 0) return 0;
  if (target >= MS_DELAYS[MS_DELAYS.length - 1]) return MS_DURATION;
  let lo = 0;
  let hi = MS_DURATION;
  for (let i = 0; i < 28; i += 1) {
    const mid = (lo + hi) / 2;
    if (msReplayValueAt(mid).d < target) lo = mid;
    else hi = mid;
  }
  return hi;
}
function msSnapMarkerDelay(d) {
  if (!MS.cols.centers) return d;
  const curX = msReplayMarkerX(d);
  let best = d;
  let bd = 18;
  for (let i = 0; i < MS_DELAYS.length; i += 1) {
    const sx = msReplayMarkerX(MS_DELAYS[i]);
    const dist = Math.abs(curX - sx);
    if (dist < bd) {
      bd = dist;
      best = MS_DELAYS[i];
    }
  }
  return best;
}
function msStepDelay(dir) {
  SFX.click();
  if (MS.replay) msStopReplay(false);
  let i = MS_DELAYS.indexOf(msNearestMeasured(MS.delay));
  if (i < 0) i = 0;
  i = (i + dir + MS_DELAYS.length) % MS_DELAYS.length;
  msSetDelay(MS_DELAYS[i]);
  msBumpRailPlay();
}
function msSelectWallet(i, instant) {
  i = +i;
  if (Number.isNaN(i) || i === MS.sel || !MS.wallets[i]) return;
  if (MS.replay) msStopReplay(false);
  MS.sel = i;
  MS.bigPrev = null;
  msEdgeTitle();
  if (!instant && !motionOff()) {
    msWalletCard(true);
    setTimeout(() => {
      msWalletCard();
      msEdgeSel(true);
      msMeasureColumns();
    }, 250);
  } else {
    msWalletCard();
  }
  msEdgeBuild();
  msRenderMovers();
  msRenderTable();
  msMeasureColumns();
}

/* ---------- data hooks used by app.js ---------- */
function msSyncScans(data) {
  const updated = data.updated_at || null;
  msRenderScanMode(data);
  const t = updated ? String(updated).slice(11, 16) : "—";
  const side = $("#scanSide");
  if (side) side.textContent = t;
  const win = $("#windowSide");
  if (win) win.textContent = `Window ${data.window_days || 30}d`;
  const foot = $("#msFoot");
  if (foot) {
    const parts = [];
    if (data.source === "benchmarks") {
      parts.push("Bundled benchmark set — live market scan is off on this deployment.");
    } else if (data.pinned) {
      const pools = (data.pools_scanned || []).length;
      parts.push(`Pinned snapshot · ${updated ? shortDate(updated) : "—"} · ${pools} pools · ${(data.wallets || []).length} scanned / ${data.aggregate?.total || 0} judged`);
    } else {
      const pools = (data.pools_scanned || []).length;
      parts.push(
        `${data.source === "live" ? "Live scan" : "Market Scan"} · ${pools} pools · ${(data.wallets || []).length} scanned` +
          (updated ? ` · ${shortDate(updated)}` : "")
      );
    }
    if (data.cost_note) parts.push(data.cost_note);
    if (data.method) parts.push(data.method);
    parts.push(SCAN_ENTRY_BASIS);
    if (state.cost) parts.push(`Showing net returns after ${state.cost.toFixed(1)}% extra round-trip cost.`);
    const warnings = data.warnings || [];
    if (warnings.length) parts.push(`Warning${warnings.length === 1 ? "" : "s"}: ${warnings.join("; ")}`);
    parts.push("Scores are Afterglow's own calculations. Returns are gross, incl. unrealized (mark-to-market). All times UTC.");
    foot.textContent = parts.join(" · ").replace(/:\s*$/, "");
  }
}
function msSetBusy(busy) {
  MS.rescanBusy = Boolean(busy);
  const btn = $("#msRescan");
  if (btn) {
    btn.disabled = Boolean(busy);
    btn.textContent = busy ? "Scanning…" : "Rescan";
  }
}
function msRenderScanMode(data) {
  const bar = $("#snapshotBar");
  const label = $("#scanModeLabel");
  const back = $("#backToSnapshot");
  if (!bar || !label || !back) return;
  const snapshot = state.snapshotScan && state.snapshotScan.pinned ? state.snapshotScan : null;
  const isPinned = Boolean(data && data.pinned);
  const isLive = state.scanMode === "live" && data && (data.source === "live" || data.live);
  if (isPinned) {
    const when = data.updated_at ? shortDate(data.updated_at) : "Dec 14 19:11 UTC";
    label.textContent = `Snapshot · ${when} — featured in demo video`;
    bar.hidden = false;
    bar.className = "snapshotbar mono snapshot";
    label.classList.remove("live");
    back.hidden = true;
  } else if (isLive) {
    const scanning = Boolean(data.scanning || data.progress?.scanning);
    label.textContent =
      scanning || !data.updated_at
        ? scanning
          ? "Live scan · running…"
          : "Live scan · waiting for results…"
        : `Live scan · ${shortDate(data.updated_at)}`;
    bar.hidden = false;
    bar.className = "snapshotbar mono live";
    label.classList.add("live");
    back.hidden = !snapshot;
  } else {
    bar.hidden = true;
    label.textContent = "";
    label.classList.remove("live");
    back.hidden = true;
  }
}
function msBackToSnapshot() {
  if (MS.replay) msStopReplay(false);
  if (activeScans.market) {
    activeScans.market.canceled = true;
    activeScans.market.controller.abort();
    activeScans.market = null;
    setMarketCancelVisible(false);
  }
  clearTimeout(state.scanTimer);
  state.scanTries = 0;
  if (state.snapshotScan && state.snapshotScan.pinned) {
    state.scanMode = "snapshot";
    state.scan = state.snapshotScan;
    msOnScanData(state.snapshotScan, { force: false });
    if (state.view === "scan") {
      setScanStatus();
      setNote(scanNote());
      refreshViewHeadline();
    }
    msSetBusy(false);
  } else {
    loadScan(false, false);
  }
}
function msSetScanError(msg) {
  msSetBusy(false);
  msSetPlainHeadline(esc(msg));
  const tb = $("#tbody");
  if (tb) tb.innerHTML = `<tr><td colspan="${MS_DELAYS.length + 3}"><span class="muted">${esc(msg)}</span></td></tr>`;
  const kp = $("#msKpis");
  if (kp) kp.innerHTML = "";
  const wc = $("#msWalletCard");
  if (wc) wc.innerHTML = `<p class="muted" style="font-size:12px">${esc(msg)}</p>`;
  const foot = $("#msFoot");
  if (foot) foot.textContent = msg;
}
function msRenderScanNotReady(data) {
  const progress = (data && data.progress) || {};
  const done = progress.done || 0;
  const total = progress.total || 0;
  msSetBusy(Boolean(progress.scanning));
  msSetPlainHeadline(
    progress.scanning
      ? `<b>${done}/${total || "…"}</b> trending traders replayed — the leaderboard appears as wallets finish.`
      : "The market scan has not run yet."
  );
  const kp = $("#msKpis");
  if (kp) kp.innerHTML = "";
  const tb = $("#tbody");
  if (tb) {
    tb.innerHTML = `<tr><td colspan="${MS_DELAYS.length + 3}"><span class="muted">${esc(
      progress.stage === "discovering" ? "Finding top traders on trending tokens…" : "Replaying recent trades at 0s / 30s / 60s / 600s…"
    )}</span></td></tr>`;
  }
  const th = $("#thead");
  if (th) th.innerHTML = "";
  const wc = $("#msWalletCard");
  if (wc) wc.innerHTML = '<p class="muted" style="font-size:12px">Waiting for the first wallets to finish…</p>';
  const foot = $("#msFoot");
  if (foot) foot.textContent = [data?.note, progress.warning].filter(Boolean).join(" ") || "Live scan runs in the background; cached leaderboards refresh every 6 hours.";
}
function msOnScanData(data, opts) {
  MS.scan = data;
  state.scan = data;
  msRenderScanMode(data);
  if (!data || !data.ready) {
    msRenderScanNotReady(data);
    return;
  }
  const prevAddr = MS.wallets[MS.sel]?.address;
  const prevIds = MS.wallets.map((w) => w.address);
  MS.wallets = (data.wallets || []).map(msNormalizeRow);
  let idx = -1;
  if (prevAddr) idx = MS.wallets.findIndex((w) => w.address === prevAddr);
  if (idx < 0 && MS.wallets.length) {
    idx = MS.wallets.findIndex((w) => w.rated);
    if (idx < 0) idx = 0;
  }
  MS.sel = idx < 0 ? 0 : idx;
  if (typeof MS.delay !== "number" || Number.isNaN(MS.delay)) MS.delay = 30;
  msSyncScans(data);
  msSetBusy(Boolean(data.progress?.scanning));
  if (!MS.wallets.length) {
    msSetPlainHeadline("No wallets could be judged in this scan yet.");
    const tb = $("#tbody");
    if (tb) tb.innerHTML = `<tr><td colspan="${MS_DELAYS.length + 3}"><span class="muted">No wallets with priced fills yet.</span></td></tr>`;
    return;
  }
  msRailBuild();
  msRenderSeg();
  msRenderHeadline();
  msBuildKpis();
  msRenderKpis();
  msEdgeTitle();
  msEdgeBuild();
  msBarsBuild();
  msWalletCard();
  msRenderMovers();
  msRenderChips();
  msRenderTable();
  msMeasureColumns();
  msMeasureMarkerBox();
  msApplyAccent(MS.delay);
  msSheenify();
  msKpiFrameUpdate(MS.delay);
  if (opts && opts.force) setNote(scanNote());
}
function msOnCostChange() {
  if (!MS.scan || !MS.scan.ready || !MS.wallets.length) return;
  if (MS.replay) msStopReplay(false);
  const addr = MS.wallets[MS.sel]?.address;
  MS.wallets = (MS.scan.wallets || []).map(msNormalizeRow);
  let idx = MS.wallets.findIndex((w) => w.address === addr);
  if (idx < 0) idx = Math.max(0, MS.wallets.findIndex((w) => w.rated));
  MS.sel = idx;
  msRailBuild();
  msRenderSeg();
  msSetHeadline(msHeadlineParts(MS.delay), true);
  msRenderKpis();
  msEdgeTitle();
  msEdgeBuild();
  msBarsBuild();
  msWalletCard();
  msRenderMovers();
  msRenderChips();
  msRenderTable();
  msMeasureColumns();
  msMeasureMarkerBox();
  msSyncScans(MS.scan);
}
function msSelectByAddress(address) {
  if (!address || !MS.wallets.length) return;
  const idx = MS.wallets.findIndex((w) => w.address === address);
  if (idx >= 0) msSelectWallet(idx);
}
function msEnterScan() {
  if (!MS.wallets.length) return;
  requestAnimationFrame(() => {
    msEdgeBuild();
    msBarsBuild();
    msRailBuild();
    msMeasureColumns();
    msMeasureMarkerBox();
    msUpdateReplayMarker();
    msResizeHeaderParticles();
    msWalletFrameUpdate(MS.delay);
  });
}
function msOnLeaveScan() {
  if (MS.replay) msStopReplay(false);
  msHideRailTip();
}
let msResizeTimer = 0;
function msOnResize() {
  clearTimeout(msResizeTimer);
  msResizeTimer = setTimeout(() => {
    if (!MS.wallets.length) {
      msResizeHeaderParticles();
      return;
    }
    msEdgeBuild();
    msBarsBuild();
    msRailBuild();
    msResizeHeaderParticles();
    msMeasureColumns();
    msMeasureMarkerBox();
    if (MS.replay) msUpdateReplayMarker();
  }, 120);
}

/* ---------- sheen, magnetics, entrance, sound toggle ---------- */
function msSheenify() {
  document.querySelectorAll(".card").forEach((c) => c.classList.add("sheen"));
}
function msEntrance() {
  if (motionOff()) {
    document.body.classList.add("ready");
    return;
  }
  document.body.classList.add("entering");
  document.body.classList.add("stagger");
  requestAnimationFrame(() => {
    requestAnimationFrame(() => {
      document.body.classList.remove("entering");
      document.body.classList.add("ready");
      setTimeout(() => document.body.classList.remove("stagger"), 950);
    });
  });
}
function msInitSoundBtn() {
  const btn = $("#soundBtn");
  const lbl = $("#soundLbl");
  if (!btn) return;
  function sync() {
    const on = SFX.on;
    btn.setAttribute("aria-pressed", on ? "true" : "false");
    btn.classList.toggle("off", !on);
    if (lbl) lbl.textContent = on ? "Sound on" : "Sound off";
  }
  btn.addEventListener("click", function () {
    SFX.toggle();
    sync();
    if (SFX.on) SFX.click();
    btn.blur();
  });
  sync();
}

/* ---------- init ---------- */
function msInit() {
  if (MS.inited) return;
  MS.inited = true;
  msInitHeaderParticles();
  msInitSoundBtn();
  SFX.prewarm();
  msEntrance();
  document.addEventListener("pointerdown", function () { SFX.unlock(); }, { passive: true, capture: true });
  document.addEventListener("keydown", function () { SFX.unlock(); }, { capture: true });
  const replayBtn = $("#replayBtn");
  if (replayBtn) replayBtn.addEventListener("click", msToggleReplay);

  const seg = $("#msSeg");
  if (seg) {
    seg.addEventListener("click", function (e) {
      const b = e.target.closest("button[data-d]");
      if (!b) return;
      SFX.click();
      if (MS.replay) msStopReplay(false);
      msSetDelay(+b.getAttribute("data-d"));
      msBumpRailPlay();
    });
    seg.addEventListener("pointerover", function (e) {
      const b = e.target.closest("button[data-d]");
      if (!b || MS.replay) return;
      msShowRailTip(+b.getAttribute("data-d"));
    });
    seg.addEventListener("pointerout", function (e) {
      const b = e.target.closest("button[data-d]");
      if (!b || b.contains(e.relatedTarget)) return;
      msHideRailTip();
    });
    seg.addEventListener("keydown", function (e) {
      if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(e.key)) return;
      e.preventDefault();
      SFX.click();
      let i = MS_DELAYS.indexOf(msNearestMeasured(MS.delay));
      i += e.key === "ArrowRight" || e.key === "ArrowDown" ? 1 : -1;
      i = (i + MS_DELAYS.length) % MS_DELAYS.length;
      msSetDelay(MS_DELAYS[i]);
      msBumpRailPlay();
      const btn = seg.querySelector(`button[data-d="${MS_DELAYS[i]}"]`);
      if (btn) btn.focus();
    });
  }
  const prev = $("#prevStep");
  const next = $("#nextStep");
  if (prev) prev.addEventListener("click", () => msStepDelay(-1));
  if (next) next.addEventListener("click", () => msStepDelay(1));

  const survList = $("#survivorList");
  if (survList)
    survList.addEventListener("click", function (e) {
      const b = e.target.closest(".mrow");
      if (b) msSelectWallet(b.getAttribute("data-i"));
    });
  const decList = $("#decayList");
  if (decList)
    decList.addEventListener("click", function (e) {
      const b = e.target.closest(".mrow");
      if (b) msSelectWallet(b.getAttribute("data-i"));
    });
  const chips = $("#chips");
  if (chips)
    chips.addEventListener("click", function (e) {
      const b = e.target.closest(".chip");
      if (!b) return;
      MS.filter = b.getAttribute("data-f");
      msRenderChips();
      msRenderTable();
    });
  const tbody = $("#tbody");
  if (tbody) {
    tbody.addEventListener("click", function (e) {
      const tr = e.target.closest("tr");
      if (tr && tr.getAttribute("data-i") != null) msSelectWallet(tr.getAttribute("data-i"));
    });
    tbody.addEventListener("keydown", function (e) {
      if (e.key !== "Enter" && e.key !== " ") return;
      const tr = e.target.closest("tr");
      if (!tr) return;
      e.preventDefault();
      msSelectWallet(tr.getAttribute("data-i"));
    });
  }
  const barsChart = $("#barsChart");
  if (barsChart)
    barsChart.addEventListener("click", function (e) {
      const t = e.target.closest(".bhit,.bar");
      if (!t || !MS.barGeo) return;
      const i = +t.getAttribute("data-i");
      if (MS_DELAYS[i] !== undefined) msSetDelay(MS_DELAYS[i]);
    });

  /* edge chart hover */
  const edgeSvg = $("#edgeChart");
  const edgeTip = $("#edgeTip");
  const edgeWrap = $("#edgeWrap");
  if (edgeSvg && edgeTip && edgeWrap) {
    edgeSvg.addEventListener("mousemove", function (e) {
      const g = MS.edgeGeo;
      if (!g || !g.pts || !g.pts.length) {
        edgeTip.style.opacity = 0;
        return;
      }
      const r = edgeSvg.getBoundingClientRect();
      const wr = edgeWrap.getBoundingClientRect();
      const scale = r.width / g.W;
      const x = (e.clientX - r.left) / scale;
      let best = null;
      let bd = Infinity;
      g.pts.forEach((p) => {
        const dd = Math.abs(p.x - x);
        if (dd < bd) {
          bd = dd;
          best = p;
        }
      });
      if (!best || bd > 46) {
        edgeTip.style.opacity = 0;
        return;
      }
      edgeTip.innerHTML =
        `<div style="font-weight:600;margin-bottom:3px">${best.d}s delay · measured</div>` +
        `<div style="color:#A6AFA2">return <span style="color:${best.v > 0 ? "#7FE3AA" : best.v < 0 ? "#FF9A90" : "#EDE5D3"}">${fp(best.v)}</span></div>` +
        `<div style="color:#A6AFA2">coverage ${best.cov !== null && best.cov !== undefined ? `${Number(best.cov).toFixed(1)}%` : "—"}</div>`;
      edgeTip.style.left = `${r.left - wr.left + best.x * scale}px`;
      edgeTip.style.top = `${r.top - wr.top + best.y * scale - 12}px`;
      edgeTip.style.opacity = 1;
    });
    edgeSvg.addEventListener("mouseleave", function () {
      edgeTip.style.opacity = 0;
    });
  }

  /* drag-scrub the replay marker */
  const mark = $("#replayMark");
  if (mark) {
    let dragging = false;
    function scrubTo(e) {
      const scroll = $("#tableScroll");
      if (!scroll || !MS.replay) return;
      const sr = scroll.getBoundingClientRect();
      const x = e.clientX - sr.left + scroll.scrollLeft;
      const d = msDelayForMarkerX(x);
      MS.replay.prevD = null;
      msReplayApplyContinuous(d, true);
      msShowRailTip(d);
    }
    mark.addEventListener("pointerdown", function (e) {
      if (motionOff() || !MS.replay) return;
      if (e.button !== undefined && e.button !== 0) return;
      e.preventDefault();
      dragging = true;
      try {
        mark.setPointerCapture(e.pointerId);
      } catch (_) {}
      if (MS.replayRaf) {
        cancelAnimationFrame(MS.replayRaf);
        MS.replayRaf = 0;
      }
      MS.replay.scrubbing = true;
      document.body.classList.add("scrubbing");
      scrubTo(e);
    });
    mark.addEventListener("pointermove", function (e) {
      if (!dragging || !MS.replay) return;
      e.preventDefault();
      scrubTo(e);
    });
    function endScrub() {
      if (!dragging) return;
      dragging = false;
      document.body.classList.remove("scrubbing");
      if (!MS.replay) return;
      MS.replay.scrubbing = false;
      msHideRailTip();
      let d = MS.replay.d;
      const sd = msSnapMarkerDelay(d);
      if (sd !== d) {
        d = sd;
        SFX.snap();
        msBumpRailPlay();
        MS.replay.prevD = null;
        msReplayApplyContinuous(d, true);
      }
      if (d >= MS_DELAYS[MS_DELAYS.length - 1]) {
        msFinishReplay();
        return;
      }
      if (motionOff()) return;
      MS.replay.vms = msMsForDelay(d);
      MS.replay.lastNow = performance.now();
      MS.replay.prevD = null;
      if (!MS.replayRaf) MS.replayRaf = requestAnimationFrame(msUpdateReplayFrame);
    }
    mark.addEventListener("pointerup", endScrub);
    mark.addEventListener("pointercancel", endScrub);
  }

  /* drag/click the delay timeline rail */
  const track = $("#railTrack");
  if (track) {
    let dragging = false;
    let scrubbingReplay = false;
    function fracAt(e) {
      const r = track.getBoundingClientRect();
      const pad = 12;
      return Math.max(0, Math.min(1, (e.clientX - r.left - pad) / Math.max(1, r.width - 2 * pad)));
    }
    function apply(e) {
      const d = msFracToDelay(fracAt(e));
      if (MS.replay && !motionOff()) {
        MS.replay.prevD = null;
        msReplayApplyContinuous(d, true);
        msShowRailTip(d);
      } else {
        const nd = msNearestMeasured(d);
        msSetDelay(nd);
        msShowRailTip(nd);
      }
    }
    track.addEventListener("pointerdown", function (e) {
      if (e.button !== undefined && e.button !== 0) return;
      e.preventDefault();
      dragging = true;
      try {
        track.setPointerCapture(e.pointerId);
      } catch (_) {}
      if (MS.replay && !motionOff()) {
        scrubbingReplay = true;
        if (MS.replayRaf) {
          cancelAnimationFrame(MS.replayRaf);
          MS.replayRaf = 0;
        }
        MS.replay.scrubbing = true;
        document.body.classList.add("scrubbing");
      } else {
        scrubbingReplay = false;
      }
      apply(e);
    });
    track.addEventListener("pointermove", function (e) {
      if (!dragging) return;
      e.preventDefault();
      apply(e);
    });
    function end() {
      if (!dragging) return;
      dragging = false;
      msHideRailTip();
      if (scrubbingReplay) {
        scrubbingReplay = false;
        document.body.classList.remove("scrubbing");
        if (!MS.replay) return;
        MS.replay.scrubbing = false;
        let d = MS.replay.d;
        const sd = msSnapRailDelay(d);
        if (sd !== d) {
          d = sd;
          SFX.snap();
          msBumpRailPlay();
          MS.replay.prevD = null;
          msReplayApplyContinuous(d, true);
        }
        if (d >= MS_DELAYS[MS_DELAYS.length - 1]) {
          msFinishReplay();
          return;
        }
        if (motionOff()) return;
        MS.replay.vms = msMsForDelay(d);
        MS.replay.lastNow = performance.now();
        MS.replay.prevD = null;
        if (!MS.replayRaf) MS.replayRaf = requestAnimationFrame(msUpdateReplayFrame);
      }
    }
    track.addEventListener("pointerup", end);
    track.addEventListener("pointercancel", end);
  }

  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && MS.replay) {
      msStopReplay(false);
      return;
    }
    if (e.code === "Space" && e.type === "keydown" && MS.replay && !motionOff()) {
      const t = e.target;
      if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable)) return;
      e.preventDefault();
      if (!MS.replay.slow) {
        MS.replay.slow = true;
        MS.replay.lastNow = performance.now();
        document.body.classList.add("slowmo");
        msRenderDelayCap();
      }
    }
  });
  document.addEventListener("keyup", function (e) {
    if (e.code === "Space" && MS.replay && MS.replay.slow) {
      MS.replay.slow = false;
      MS.replay.lastNow = performance.now();
      document.body.classList.remove("slowmo");
      msRenderDelayCap();
    }
  });
  window.addEventListener("blur", function () {
    if (MS.replay && MS.replay.slow) {
      MS.replay.slow = false;
      MS.replay.lastNow = performance.now();
      document.body.classList.remove("slowmo");
      msRenderDelayCap();
    }
  });
  document.addEventListener("visibilitychange", function () {
    if (document.hidden && MS.replay) msStopReplay(false);
  });
  document.addEventListener(
    "pointermove",
    function (e) {
      if (motionOff() || MS.replay || window.innerWidth <= 900) return;
      if (!window.matchMedia("(hover:hover) and (pointer:fine)").matches) return;
      const c = e.target && e.target.closest ? e.target.closest(".card") : null;
      if (!c) return;
      const r = c.getBoundingClientRect();
      c.style.setProperty("--mx", `${((e.clientX - r.left) / r.width * 100).toFixed(1)}%`);
      c.style.setProperty("--my", `${((e.clientY - r.top) / r.height * 100).toFixed(1)}%`);
    },
    { passive: true }
  );
}

/* ---------- shared headline for non-scan views ---------- */
function refreshViewHeadline() {
  if (state.view === "scan") {
    if (MS.wallets.length) msRenderHeadline();
    else if (state.scan && !state.scan.ready) msRenderScanNotReady(state.scan);
    else if (!MS.hlText) msSetPlainHeadline("Loading the live market scan…");
    return;
  }
  if (state.view === "token") {
    const data = state.token.data;
    if (data && data.ready) {
      const verdict = tokenVerdict(tokenRows());
      const banner = tokenPartialBanner(data);
      msSetPlainHeadline(esc(banner ? `${banner} — ${verdict.label}` : verdict.label));
    } else if (state.token.notice || state.token.error) {
      msSetPlainHeadline(esc(tokenNote()));
    } else if (state.token.query) {
      const partialRows = tokenRows();
      const provisional = tokenVerdict(partialRows, { partial: true });
      if (partialRows.length && provisional.judged > 0) {
        msSetPlainHeadline(esc(provisional.label));
      } else {
        msSetPlainHeadline(
          `Scanning ${esc(tokenDisplaySymbol())} for active traders · replaying 1s candles…`
        );
      }
    } else {
      msSetPlainHeadline("Search a token symbol or paste a Solana mint to rank its recent buyers.");
    }
    return;
  }
  if (state.view === "single") {
    if (!state.analysis) {
      msSetPlainHeadline(
        state.analysisNote === UNRATED_MESSAGE
          ? esc(UNRATED_MESSAGE)
          : "Replay any Solana wallet at 0s–600s copy delays on real 1-second candles."
      );
      return;
    }
    const values = effective();
    const p0 = values[0];
    const p30 = values[2];
    const info = stampInfo(p0, p30, state.st.f, state.coverage);
    const label = verdictLabel(info.key, p0);
    const name = esc(state.currentLabel || shortAddr(state.analysis.wallet));
    const nums = p0 == null && p30 == null ? "" : ` · <b>0s ${fp(p0)}</b> → <b>30s ${fp(p30)}</b>`;
    msSetPlainHeadline(`Copying <b>${name}</b> 30s late: <span class="blue">${esc(label)}</span>${nums}`);
    return;
  }
  if (state.view === "methodology") {
    msSetPlainHeadline("How Afterglow computes every number: replay rules, verdicts, execution costs and limits.");
  }
}

/* ------------------------------------------------------------------- boot */
function renderDemoPicks() {
  const host = $("#demopicks");
  if (!host) return;
  const picks = [state.samples.find((s) => s.kindKey === "sniper" && s.role !== "hero"), state.samples.find((s) => s.role === "survivor")].filter(Boolean);
  host.innerHTML =
    "<span>Demo picks:</span>" +
    picks.map((s) => `<button type="button" class="mini" data-demo="${esc(s.wallet)}">${esc(s.name)} ${esc(s.short)}</button>`).join("");
  host.querySelectorAll("[data-demo]").forEach((btn) =>
    btn.addEventListener("click", () => openDemoPick(btn.dataset.demo))
  );
}

async function init() {
  initKpis();
  initPaper();
  setEmptyState();
  applyViewport();
  bindEvents();
  msInit();
  moveViewHl();
  setLoading(true, "Loading the benchmark set…");

  try {
    const [health, samples, scan] = await Promise.all([
      fetchJson("/api/health"),
      fetchJson("/api/samples").catch(() => ({ samples: [] })),
      fetchJson("/api/market-scan").catch(() => null),
    ]);
    state.health = health;
    state.demo = Boolean(health.demo_mode);
    state.samples = sortSamples((samples.samples || []).map(sampleMeta));
    state.scan = scan;
    if (scan && scan.pinned) {
      state.snapshotScan = scan;
      state.scanMode = "snapshot";
    } else if (scan && scan.source === "benchmarks") {
      state.scanMode = "benchmarks";
    } else if (scan) {
      state.scanMode = "live";
    }
    renderTabs();
    renderLadder();
    renderDemoPicks();
    if (scan) msOnScanData(scan);
    else msSetScanError("Could not reach the Market Scan endpoint.");

    const params = new URLSearchParams(location.search);
    const walletParam = (params.get("wallet") || "").trim();
    const viewParam = params.get("view");
    const qParam = (params.get("q") || "").trim();
    let target = "scan";
    if (viewParam === "token") target = "token";
    else if (viewParam === "methodology") target = "methodology";
    else if (viewParam === "wallet") target = "single";
    else if (walletParam) target = "single";
    else if (location.hash && location.hash !== "#scan") {
      if (state.samples.some((sample) => sample.key === location.hash.slice(1))) target = "single";
    }

    if (target === "token") {
      if (qParam) loadTokenScan(qParam);
      else switchView("token");
    } else if (target === "methodology") {
      switchView("methodology");
    } else if (target === "single") {
      switchView("single", { noAuto: true });
      if (walletParam) {
        const sample = state.samples.find((item) => item.wallet === walletParam);
        const scanned = state.scan?.ready ? (state.scan.wallets || []).find((row) => row.wallet === walletParam) : null;
        if (sample) await loadSample(sample, { initial: true });
        else if (scanned) {
          applyScanRow(scanned);
          setLoading(false);
        } else {
          const cachedWallet = await fetchJson(`/api/cached-wallet/${encodeURIComponent(walletParam)}`).catch(() => null);
          if (cachedWallet?.source === "market_scan") {
            applyScanRow(cachedWallet.row);
            setLoading(false);
          } else if (cachedWallet?.source === "token_scan") {
            applyTokenRow(cachedWallet.row);
            setLoading(false);
          } else {
            await loadWallet(walletParam, { initial: true });
          }
        }
      } else {
        const fromHash = state.samples.find((sample) => sample.key === location.hash.slice(1));
        const hero = fromHash || state.samples.find((sample) => sample.role === "hero") || state.samples[0];
        if (hero) await loadSample(hero, { initial: true });
        else setLoading(false);
      }
    } else {
      if (!state.samples.length) {
        setLoading(false);
        setNote("No samples found. Run with DEMO_MODE=0 and a key, or rebuild samples/.", "err");
      } else {
        const hero = state.samples.find((sample) => sample.role === "hero") || state.samples[0];
        loadSample(hero, { initial: true });
      }
      switchView("scan");
    }
    if (location.hash === "#scan" && target !== "scan") switchView("scan");
  } catch (error) {
    setLoading(false);
    setNote(`Cannot reach the API: ${error.message}`, "err");
    msSetScanError(`Cannot reach the API: ${error.message}`);
  }
}

init();
requestAnimationFrame(() => applyViewport());
setTimeout(() => applyViewport(), 500);
