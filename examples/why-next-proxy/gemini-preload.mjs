// Route a Node script's Gemini calls through the RunActuals proxy without code changes:
//   node --import ./gemini-preload.mjs your-script.mjs
// Env: RA_PROXY (default http://127.0.0.1:8787/gemini), RA_TRACEPARENT (join an SDK run),
//      RA_AGENT (agent name), RA_USAGE_LOG (optional JSONL of the provider's own usageMetadata,
//      read from the response the client receives, for cross-checking the recorder).
// The API key stays in the request headers; nothing here logs it.
import fs from 'node:fs';
const UP = 'https://generativelanguage.googleapis.com', PROXY = process.env.RA_PROXY || 'http://127.0.0.1:8787/gemini';
const LOG = process.env.RA_USAGE_LOG, TP = process.env.RA_TRACEPARENT, AGENT = process.env.RA_AGENT || 'proxy';
const orig = globalThis.fetch;
globalThis.fetch = async (input, init = {}) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
  if (!url.startsWith(UP)) return orig(input, init);
  const path = url.slice(UP.length);
  const headers = { ...(init.headers || {}), 'x-runactuals-agent': AGENT };
  if (TP) headers.traceparent = TP;
  const r = await orig(PROXY + path, { ...init, headers });
  if (LOG) {
    const m = path.match(/models\/([^:]+):(\w+)/);
    try { const j = await r.clone().json();
      fs.appendFileSync(LOG, JSON.stringify({ t: Date.now(), status: r.status, model: m && m[1], method: m && m[2], usage: j.usageMetadata || null }) + '\n') }
    catch (e) { fs.appendFileSync(LOG, JSON.stringify({ t: Date.now(), status: r.status, parseError: String(e) }) + '\n') } }
  return r };
