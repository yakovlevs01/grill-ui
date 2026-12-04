// HTTP API client for the local grill-ui backend server (see references/api.md).
// Reads server.json to discover loopback port & capability token; supports both
// local direct fetch() and remote herdr-core execution via exec().
import { exec, readTextFile } from "herdr";

const REMOTE_BRIDGE = `
import json, sys, urllib.error, urllib.request
from pathlib import Path
from urllib.parse import urlsplit
session, method, path = sys.argv[1], sys.argv[2], sys.argv[3]
body = sys.argv[4] if len(sys.argv) > 4 else ""
info = json.loads((Path(session) / "server.json").read_text())
u = urlsplit(info["url"])
if u.scheme != "http" or u.hostname != "127.0.0.1" or not u.fragment:
    raise SystemExit(json.dumps({"ok": False, "error": "Invalid local grill endpoint"}))
hdrs = {"X-Grill-Token": u.fragment}
data = None
if method == "POST":
    hdrs["Content-Type"] = "application/json"
    data = body.encode()
req = urllib.request.Request(f"http://{u.netloc}{path}", data=data, headers=hdrs, method=method)
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    with opener.open(req, timeout=5) as resp:
        print(json.dumps({"ok": True, "data": json.load(resp)}, ensure_ascii=False))
except urllib.error.HTTPError as exc:
    with exc:
        try:
            msg = json.load(exc).get("error", str(exc))
        except Exception:
            msg = str(exc)
    print(json.dumps({"ok": False, "status": exc.code, "error": msg}, ensure_ascii=False))
except Exception as exc:
    print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
`.trim();

function parseEndpoint(raw) {
  const info = JSON.parse(raw);
  const url = String(info?.url ?? "");
  const hash = url.indexOf("#");
  if (!url.startsWith("http://127.0.0.1:") || hash < 0) {
    throw new Error("Invalid local grill endpoint in server.json");
  }
  const base = url.slice(0, hash).replace(/\/+$/, "");
  const token = url.slice(hash + 1);
  if (!token) throw new Error("Missing grill capability token");
  return { base, token, instance: info.instance ?? null };
}

export class GrillClient {
  constructor(session, machine = null) {
    this.session = session;
    this.machine = machine || null;
    this.endpoint = null;
  }

  async loadEndpoint(force = false) {
    if (this.endpoint && !force) return this.endpoint;
    const text = await readTextFile(`${this.session}/server.json`, { on: this.machine });
    if (!text) throw new Error("Сервер grill не запущен (нет server.json)");
    this.endpoint = parseEndpoint(text);
    return this.endpoint;
  }

  async request(path, payload = null, { retry = false } = {}) {
    if (this.machine) {
      return this.requestRemote(path, payload);
    }
    const method = payload === null ? "GET" : "POST";
    const attempt = async (forceReload) => {
      const ep = await this.loadEndpoint(forceReload);
      const headers = { "X-Grill-Token": ep.token };
      const init = { method, headers };
      if (method === "POST") {
        headers["Content-Type"] = "application/json";
        init.body = JSON.stringify(payload);
      }
      const resp = await fetch(`${ep.base}${path}`, init);
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        const err = new Error(data?.error || `HTTP ${resp.status}`);
        err.httpStatus = resp.status;
        throw err;
      }
      return data;
    };
    try {
      return await attempt(false);
    } catch (err) {
      // Only retry GET or explicitly idempotent calls after reloading server.json.
      if ((method === "GET" || retry) && !err.httpStatus) {
        this.endpoint = null;
        return await attempt(true);
      }
      throw err;
    }
  }

  async requestRemote(path, payload = null) {
    const method = payload === null ? "GET" : "POST";
    const args = ["-c", REMOTE_BRIDGE, this.session, method, path];
    if (method === "POST") args.push(JSON.stringify(payload));
    const r = await exec("python3", args, { on: this.machine, timeout: 15000 });
    if (r.code !== 0) throw new Error(r.stderr.trim() || r.stdout.trim() || `python3 exited ${r.code}`);
    const parsed = JSON.parse(r.stdout);
    if (!parsed.ok) throw new Error(parsed.error || "Grill request failed");
    return parsed.data;
  }
}
