"""Zero-dependency local interactive Hardware Workbench UI (`hw ui --port 7410`)."""

from __future__ import annotations

import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional

from .calibrate import calibrate_linear_rig
from .discovery import scan_all
from .drivers.camera import read_host_power, verify_stream_liveness
from .mhs_server import HardwareRuntime
from .protocol import DeviceHaltedError, SafetyViolationError

INDEX_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Hardware-Anything · Local Workbench</title>
<style>
  :root { --bg:#0b0d12; --card:#141822; --line:#242b3a; --fg:#e8edf6; --muted:#95a2b8; --accent:#4cc9f0; --ok:#38d39f; --warn:#ffb703; --bad:#ff5c77; }
  * { box-sizing:border-box; }
  body { margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--fg); font-size:15px; line-height:1.5; }
  header { padding:20px 28px; border-bottom:1px solid var(--line); display:flex; justify-content:space-between; align-items:center; }
  header h1 { margin:0; font-size:20px; letter-spacing:-0.02em; }
  header span { color:var(--muted); font-size:13px; }
  main { max-width:1180px; margin:0 auto; padding:24px; display:grid; grid-template-columns:1.1fr 1fr; gap:20px; }
  @media (max-width:900px){ main { grid-template-columns:1fr; } }
  .card { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:18px; }
  .card h2 { margin:0 0 12px; font-size:16px; display:flex; justify-content:space-between; align-items:center; }
  .tag { font-size:12px; padding:2px 8px; border-radius:99px; background:#1e2638; color:var(--accent); font-weight:600; }
  .tag.real { color:var(--ok); }
  .tag.sim { color:var(--warn); }
  .dev { display:flex; justify-content:space-between; padding:10px 12px; border:1px solid var(--line); border-radius:8px; margin-bottom:8px; }
  .dev strong { display:block; font-size:14px; }
  .dev small { color:var(--muted); }
  .controls { display:flex; flex-wrap:wrap; gap:8px; margin:12px 0; }
  button { background:#1d2536; color:var(--fg); border:1px solid #303b52; padding:8px 13px; border-radius:8px; cursor:pointer; font-size:14px; font-weight:500; }
  button:hover { border-color:var(--accent); }
  button.primary { background:#16344a; border-color:var(--accent); }
  button.danger { background:#3a1622; border-color:var(--bad); color:#ffd5dc; }
  .rail { height:42px; background:#0e121b; border:1px solid var(--line); border-radius:8px; position:relative; margin:14px 0; overflow:hidden; }
  .bar { position:absolute; top:0; bottom:0; left:0; background:linear-gradient(90deg,#1d4e89,#4cc9f0); transition:width .25s ease; }
  .marker { position:absolute; top:0; bottom:0; width:3px; background:var(--warn); }
  pre { background:#090b10; border:1px solid var(--line); border-radius:8px; padding:12px; overflow:auto; font-size:12.5px; max-height:290px; color:#c8d4e8; }
  .kv { display:grid; grid-template-columns:repeat(3,1fr); gap:10px; margin-top:10px; }
  .kv div { background:#0e121b; border:1px solid var(--line); border-radius:8px; padding:10px; }
  .kv span { display:block; color:var(--muted); font-size:12px; }
  .kv b { font-size:16px; }
</style>
</head>
<body>
<header>
  <h1>Hardware-Anything · Agent Hardware Workbench</h1>
  <span id="health">Connected · localhost</span>
</header>
<main>
  <section class="card">
    <h2>Discovered Hardware <button onclick="loadState()">Rescan</button></h2>
    <div id="devices">Loading...</div>
    <h2 style="margin-top:18px;">Sensor Freshness Guard</h2>
    <div class="controls">
      <button onclick="runFreshness('healthy')">Test Live Stream</button>
      <button class="danger" onclick="runFreshness('frozen')">Simulate Frozen Camera (Connected=True)</button>
      <button onclick="runPower()">Read Real Host Power</button>
    </div>
    <pre id="sensorOut">Click any test above to inspect live telemetry or stream freshness.</pre>
  </section>
  <section class="card">
    <h2>Guarded Actuator Bench <span class="tag sim" id="estopBadge">READY</span></h2>
    <div class="rail">
      <div class="bar" id="posBar" style="width:0%"></div>
      <div class="marker" id="contactMarker" style="left:25%" title="Hidden contact offset"></div>
    </div>
    <div class="kv">
      <div><span>Load Position</span><b id="vPos">0.0 mm</b></div>
      <div><span>Contact Force</span><b id="vForce">0.00 N</b></div>
      <div><span>Target Triggered</span><b id="vTrig">false</b></div>
    </div>
    <div class="controls">
      <button class="primary" onclick="callApi('/api/calibrate',{})">1. Active Self-Calibrate</button>
      <button onclick="callApi('/api/move',{target_mm:15.5,force_n:2.0})">2. Safe Move (2.0 N)</button>
      <button class="danger" onclick="callApi('/api/move',{target_mm:15.5,force_n:12.0})">3. Test Unsafe 12 N Block</button>
      <button onclick="callApi('/api/disconnect_test',{})">4. Test Drop -> UNKNOWN_OUTCOME</button>
      <button class="danger" onclick="callApi('/api/estop',{})">E-STOP</button>
      <button onclick="callApi('/api/reset',{})">Reset Bench</button>
    </div>
    <pre id="actOut">Ready. Endpoint safety envelope: force <= 5.0 N, travel [0, 50] mm.</pre>
  </section>
</main>
<script>
async function callApi(path, body) {
  const r = await fetch(path, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
  const data = await r.json();
  document.getElementById('actOut').textContent = JSON.stringify(data, null, 2);
  await loadState();
}
async function runFreshness(mode) {
  const r = await fetch('/api/freshness?mode=' + mode);
  document.getElementById('sensorOut').textContent = JSON.stringify(await r.json(), null, 2);
}
async function runPower() {
  const r = await fetch('/api/power');
  document.getElementById('sensorOut').textContent = JSON.stringify(await r.json(), null, 2);
}
async function loadState() {
  const r = await fetch('/api/state');
  const d = await r.json();
  document.getElementById('devices').innerHTML = d.devices.map(x =>
    `<div class="dev"><div><strong>${x.name}</strong><small>${x.device_id} · ${x.kind} · ${x.actions.join(', ')}</small></div>` +
    `<span class="tag ${x.simulation?'sim':'real'}">${x.simulation?'SIM':'REAL'}</span></div>`
  ).join('');
  const s = d.rig;
  document.getElementById('vPos').textContent = s.load_pos_mm + ' mm';
  document.getElementById('vForce').textContent = s.contact_force_n + ' N';
  document.getElementById('vTrig').textContent = String(s.target_triggered);
  document.getElementById('posBar').style.width = Math.min(100, (s.load_pos_mm / 50) * 100) + '%';
  document.getElementById('contactMarker').style.left = Math.min(100, (d.hidden_contact_mm / 50) * 100) + '%';
  const badge = document.getElementById('estopBadge');
  badge.textContent = s.estopped ? 'E-STOP LATCHED' : (d.unknowns > 0 ? 'UNKNOWN_OUTCOME HOLD' : 'READY');
  badge.style.color = (s.estopped || d.unknowns > 0) ? '#ff5c77' : '#38d39f';
  document.getElementById('health').textContent = `Receipts: ${d.chain.checked} (valid=${d.chain.valid})`;
}
loadState();
</script>
</body>
</html>
"""


def serve_ui(host: str = "127.0.0.1", port: int = 7410, runtime: Optional[HardwareRuntime] = None) -> None:
    rt = runtime or HardwareRuntime()

    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, code: int, obj: Any) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/" or self.path == "/index.html":
                body = INDEX_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/api/state":
                self._send_json(
                    200,
                    {
                        "devices": scan_all(include_sim=True),
                        "rig": rt.rig.sense_state(),
                        "hidden_contact_mm": rt.rig.cfg.contact_offset_mm,
                        "unknowns": len(rt.ledger.list_unknown_outcomes()),
                        "chain": rt.ledger.verify_chain(),
                    },
                )
                return
            if self.path == "/api/power":
                self._send_json(200, read_host_power())
                return
            if self.path.startswith("/api/freshness"):
                now = int(time.time() * 1000)
                frames = (
                    [(b"frame-1", now - 200), (b"frame-2", now - 100), (b"frame-3", now)]
                    if "healthy" in self.path
                    else [(b"stuck", now - 200), (b"stuck", now - 100), (b"stuck", now)]
                )
                self._send_json(200, verify_stream_liveness(frames, max_age_ms=5000, now_ms=now))
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            body = json.loads(raw.decode("utf-8"))
            try:
                if self.path == "/api/calibrate":
                    self._send_json(200, calibrate_linear_rig(rt.rig))
                elif self.path == "/api/move":
                    res = rt.rig.act_move(
                        target_mm=float(body.get("target_mm", 15.0)),
                        max_force_n=float(body.get("force_n", 2.0)),
                    )
                    self._send_json(200, res)
                elif self.path == "/api/disconnect_test":
                    rt.rig.cfg.inject_disconnect_next = True
                    res = rt.rig.act_move(target_mm=8.0, max_force_n=1.5)
                    self._send_json(200, res)
                elif self.path == "/api/estop":
                    self._send_json(200, rt.rig.estop(command_id=f"ui_estop_{int(time.time()*1000)}"))
                elif self.path == "/api/reset":
                    for unk in rt.ledger.list_unknown_outcomes():
                        rt.rig.reconcile_unknown(unk["command_id"])
                    if rt.rig.estopped:
                        rt.rig.reset_estop(command_id=f"ui_reset_{int(time.time()*1000)}", operator_confirm=True)
                    self._send_json(200, rt.rig.reset_rig())
                else:
                    self._send_json(404, {"error": "not_found"})
            except (SafetyViolationError, DeviceHaltedError) as exc:
                self._send_json(400, {"blocked": True, "error": str(exc)})

        def log_message(self, fmt: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer((host, port), Handler)
    print(f"Hardware-Anything Workbench listening at http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
