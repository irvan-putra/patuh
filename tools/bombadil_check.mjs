#!/usr/bin/env node
// Drive the built site in a real browser: bombadil takes random actions and fails the run when a
// page throws, rejects a promise it never handles, logs an error or answers 4xx/5xx. Nothing here
// describes a particular page, so the defaults are the test.
//
// This check is only for a repository that builds a site: it drives what the build produced. A
// repository with no site must not wire it at all, and one that wires it without a site fails
// here rather than passing with a note, because a check that cannot run is a misconfiguration and
// a green from it would say nothing.
//
// It serves the built site on 127.0.0.1, under the /<repo>/ path the deployed project site uses
// as well as at the root, and never touches the deployed URL: a check that contacts a real site
// is an external-site check, and those are manual here.
//
// The binary's version and digest appear in this file and nowhere else.
//
// Run: npm run bombadil                  sixty seconds of exploration
//      npm run bombadil -- --seconds 20  a shorter run
//      node tools/bombadil_check.mjs --serve --port 4321
//                                         only serve the site, to replay a trace against
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { execFileSync, spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { fileURLToPath } from "node:url";

const ROOT = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const VERSION = "0.9.0";
const URL_BASE = `https://github.com/antithesishq/bombadil/releases/download/v${VERSION}/bombadil-x86_64-linux`;
const SHA256 = "8c5d4a2963a2856931f3251630c5627b8b5e84cd1c5f02f0198f6db23c00b7a4";
const BASE = "site";
const BIN = path.join(ROOT, ".tools", "bin", "bombadil");
const TRACE = path.join(ROOT, ".tools", "bombadil", "trace.bin");
const DEFAULT_SECONDS = 60;
const GRACE_SECONDS = 120;
const PREFIX = "/" + path.basename(ROOT) + "/";
// Where the site's real first page is, inside the built directory. A site whose root is only a
// redirect to its pages says nothing when driven from the redirect, so this names the page.
const START = "";
const TYPES = {
  ".css": "text/css; charset=utf-8",
  ".gif": "image/gif",
  ".html": "text/html; charset=utf-8",
  ".ico": "image/x-icon",
  ".jpeg": "image/jpeg",
  ".jpg": "image/jpeg",
  ".js": "text/javascript; charset=utf-8",
  ".json": "application/json",
  ".map": "application/json",
  ".mjs": "text/javascript; charset=utf-8",
  ".png": "image/png",
  ".svg": "image/svg+xml",
  ".txt": "text/plain; charset=utf-8",
  ".wasm": "application/wasm",
  ".webmanifest": "application/manifest+json",
  ".webp": "image/webp",
  ".woff2": "font/woff2",
  ".xml": "application/xml",
};

function digest(file) {
  return createHash("sha256").update(fs.readFileSync(file)).digest("hex");
}

/** Fetch the pinned binary once, and check it is the one this file names. */
async function binary() {
  if (fs.existsSync(BIN) && digest(BIN) === SHA256) return BIN;
  fs.mkdirSync(path.dirname(BIN), { recursive: true });
  process.stdout.write(`bombadil: fetching ${VERSION}\n`);
  const response = await fetch(URL_BASE);
  if (!response.ok) throw new Error(`fetching bombadil: ${response.status} ${response.statusText}`);
  fs.writeFileSync(BIN, Buffer.from(await response.arrayBuffer()));
  const got = digest(BIN);
  if (got !== SHA256) {
    fs.rmSync(BIN, { force: true });
    throw new Error(`the file fetched is sha256 ${got}, not the ${SHA256} this file pins`);
  }
  fs.chmodSync(BIN, 0o755);
  return BIN;
}

function fileFor(base, urlPath) {
  let rel;
  try {
    rel = decodeURIComponent(urlPath);
  } catch {
    return null;
  }
  if (rel.endsWith("/")) rel += "index.html";
  const file = path.join(base, rel);
  const inside = path.relative(base, file);
  return inside.startsWith("..") || path.isAbsolute(inside) ? null : file;
}

function serve(base, port) {
  return new Promise((resolve, reject) => {
    const server = http.createServer((req, res) => {
      let urlPath = (req.url || "/").split("?")[0].split("#")[0];
      if (urlPath.startsWith(PREFIX)) urlPath = "/" + urlPath.slice(PREFIX.length);
      const file = fileFor(base, urlPath);
      if (!file || !fs.existsSync(file) || !fs.statSync(file).isFile()) {
        const body = `not found: ${urlPath}\n`;
        res.writeHead(404, { "content-type": "text/plain; charset=utf-8" });
        res.end(body);
        return;
      }
      const body = fs.readFileSync(file);
      res.writeHead(200, {
        "content-type": TYPES[path.extname(file).toLowerCase()] || "application/octet-stream",
        "content-length": body.length,
      });
      res.end(body);
    });
    server.on("error", reject);
    server.listen(port, "127.0.0.1", () => {
      resolve({
        url: `http://127.0.0.1:${server.address().port}/${START}`,
        close: () => new Promise((done) => server.close(() => done())),
      });
    });
  });
}

function run(bin, url, seconds) {
  const args = [
    "browser", "test", "--headless", "--no-sandbox", "--exit-on-violation",
    "--time-limit", `${seconds}s`, "--output-path", TRACE, "--output-path-overwrite", url,
  ];
  return new Promise((resolve) => {
    const child = spawn(bin, args, { cwd: ROOT });
    const out = [];
    let timedOut = false;
    const timer = setTimeout(() => {
      timedOut = true;
      child.kill("SIGKILL");
    }, (seconds + GRACE_SECONDS) * 1000);
    child.stdout.on("data", (d) => out.push(String(d)));
    child.stderr.on("data", (d) => out.push(String(d)));
    child.on("error", (e) => {
      clearTimeout(timer);
      resolve({ code: null, output: out.join("") + e.message, timedOut });
    });
    child.on("close", (code) => {
      clearTimeout(timer);
      resolve({ code, output: out.join(""), timedOut });
    });
  });
}

function readTrace(bin) {
  try {
    return execFileSync(bin, ["trace", "--json", TRACE], { cwd: ROOT, maxBuffer: 64 << 20 }).toString();
  } catch {
    return "";
  }
}

function explored(json) {
  const actions = new Map();
  const locations = new Set();
  let states = 0;
  for (const line of json.split("\n")) {
    if (!line.trim()) continue;
    const state = JSON.parse(line);
    states += 1;
    const action = state.metadata && state.metadata.action;
    const names = typeof action === "string" ? [action] : action ? Object.keys(action) : [];
    for (const name of names) actions.set(name, (actions.get(name) || 0) + 1);
    const url = state.metadata && state.metadata.state && state.metadata.state.url;
    if (url) locations.add(url);
  }
  const counted = [...actions.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  return { states, actions: counted, locations: [...locations].sort() };
}

function violations(json) {
  const out = [];
  for (const line of json.split("\n")) {
    if (!line.trim()) continue;
    const state = JSON.parse(line);
    for (const one of (state.metadata && state.metadata.violations) || [])
      out.push({ property: one.name, url: (state.metadata.state && state.metadata.state.url) || "" });
  }
  return out;
}

function flag(argv, name, fallback) {
  const at = argv.indexOf(name);
  const value = at > -1 ? Number(argv[at + 1]) : NaN;
  return Number.isFinite(value) && value > 0 ? value : fallback;
}

async function main(argv) {
  const site = path.join(ROOT, BASE);
  if (argv.includes("--serve")) {
    const served = await serve(site, flag(argv, "--port", 0));
    process.stdout.write(`serving ${BASE} at ${served.url} - replay a trace against it, then stop this with ctrl-c\n`);
    for (const signal of ["SIGINT", "SIGTERM"]) process.on(signal, () => process.exit(0));
    return 0;
  }
  if (!fs.existsSync(site)) {
    process.stdout.write(`bombadil check: no ${BASE}/ directory, so this check has nothing to drive; it is only for a repository that builds a site\n`);
    return 1;
  }
  if (!fs.readdirSync(site).length) {
    process.stdout.write(`bombadil check: ${BASE}/ is empty, so there is no page to drive and a pass would say nothing\n`);
    return 1;
  }
  const seconds = flag(argv, "--seconds", DEFAULT_SECONDS);
  let bin;
  try {
    bin = await binary();
  } catch (e) {
    process.stdout.write(`bombadil check: ${e.message}\n`);
    return 1;
  }
  fs.mkdirSync(path.dirname(TRACE), { recursive: true });
  let served;
  try {
    served = await serve(site, 0);
  } catch (e) {
    process.stdout.write(`bombadil check: could not serve ${BASE}/ on 127.0.0.1: ${e.message}\n`);
    return 1;
  }
  let ran;
  try {
    ran = await run(bin, served.url, seconds);
  } finally {
    await served.close();
  }
  const json = readTrace(bin);
  const broken = violations(json);
  if (broken.length) {
    for (const one of broken)
      process.stdout.write(`bombadil check: ${one.url || served.url}: ${one.property}\n`);
    const port = new URL(served.url).port;
    process.stdout.write(`bombadil check: replay it: .tools/bin/bombadil browser test '${served.url}' --headless --no-sandbox --reproduce ${path.relative(ROOT, TRACE)}\n`);
    process.stdout.write(`bombadil check: serve the site on that port first: node tools/bombadil_check.mjs --serve --port ${port}\n`);
    return 1;
  }
  if (ran.timedOut || (ran.code !== 0 && ran.code !== null)) {
    process.stdout.write(`bombadil check: the run ended with ${ran.code}${ran.timedOut ? " (timed out)" : ""}\n`);
    if (ran.output.trim()) process.stdout.write(ran.output.trimEnd() + "\n");
    return 1;
  }
  const seen = explored(json);
  if (!seen.states || !seen.actions.length) {
    process.stdout.write(`bombadil check: the run drove nothing: ${seen.states} states, ${seen.actions.length} kinds of action, so a pass here would say nothing about the site\n`);
    if (ran.output.trim()) process.stdout.write(ran.output.trimEnd() + "\n");
    return 1;
  }
  const kinds = seen.actions.map(([name, count]) => `${count} ${name}`).join(", ");
  process.stdout.write(
    `bombadil check: ${seen.states} states, ${seen.locations.length} ${seen.locations.length === 1 ? "location" : "locations"}, ${kinds}, in ${seconds}s\n`,
  );
  return 0;
}

process.exitCode = await main(process.argv.slice(2));
