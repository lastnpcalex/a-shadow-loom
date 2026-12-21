"""Standalone TLS 1.3 HTTPS server for the isolated `exo-secrets` broker.

Run under the dedicated `exo-secrets` Windows standard user from an admin-owned
read-only install directory (`C:\\Program Files\\ExoSecretBroker\\`) using:
    python.exe -I -B -E -s -m exo.secrets_broker.server
"""

from __future__ import annotations

import argparse
import html
import json
import os
import ssl
import sys
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

if __name__ == "__main__" and not __package__:
    _root = str(Path(__file__).resolve().parents[2])
    if _root not in sys.path:
        sys.path.insert(0, _root)

from exo.secrets_broker.core import (
    BrokerError,
    BrokerState,
    ensure_tls_cert,
    verify_manifest,
)

COOKIE_NAME = "__Host-exo_broker"
MAX_REQUEST_BYTES = 512 * 1024

_UI_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>EXO Isolated Secret Broker</title>
<style>
:root{color-scheme:dark;font-family:system-ui,sans-serif;background:#090c15;color:#dce8f4}
body{max-width:920px;margin:2rem auto;padding:0 1rem}
.card{border:1px solid #26324c;border-radius:12px;background:#101726;padding:1rem 1.2rem;margin-bottom:1rem}
h1,h2{margin:.2rem 0 .6rem;color:#7bdff5}
input,select,textarea,button{background:#0c1220;color:inherit;border:1px solid #364460;border-radius:6px;padding:.45rem .6rem;font:inherit}
button{cursor:pointer;background:#173647}button.warn{background:#4d232b;border-color:#7d3341}
pre{white-space:pre-wrap;word-break:break-word;background:#0b101b;padding:.6rem;border-radius:6px}
.row{display:flex;gap:.5rem;flex-wrap:wrap;margin:.4rem 0;align-items:center}
.muted{color:#8fa5bd;font-size:.9rem}[hidden]{display:none!important}
</style></head><body>
<h1>EXO Isolated Secret Broker</h1>
<p class="muted">Instance: <code id="iid">...</code> · Isolated account boundary. Loom/agents can only submit &amp; poll — only this UI can approve, deny, or manage secrets.</p>
<div id="auth-card" class="card" hidden>
  <h2 id="auth-title">Sign in</h2>
  <form id="auth-form" class="row">
    <input id="setup-tok" placeholder="Bootstrap setup.token (first run only)" autocomplete="off">
    <input id="pw" type="password" placeholder="Broker password (12+ chars)" required>
    <input id="otp" placeholder="6-digit TOTP code" inputmode="numeric" maxlength="6">
    <button id="auth-btn" type="submit">Continue</button>
  </form>
  <div id="seed-box" hidden><p class="muted">Save this TOTP seed in your authenticator now (shown once):</p><pre id="seed-val"></pre></div>
  <p id="auth-msg" class="muted"></p>
</div>
<div id="main-ui" hidden>
  <div class="card">
    <div class="row"><h2 style="margin-right:auto">Pending Approval Requests</h2><button id="refresh-btn">Refresh</button><button id="logout-btn" class="warn">Sign out</button></div>
    <div id="pending-list" class="muted">Loading...</div>
  </div>
  <div class="card">
    <h2>Add / Update Secret</h2>
    <form id="secret-form" class="row">
      <input id="s-name" placeholder="SECRET_NAME" required>
      <input id="s-desc" placeholder="Description">
      <input id="s-val" type="password" placeholder="Secret value">
      <input id="s-hosts" placeholder="Allowed hosts (comma-sep)">
      <select id="s-scope"><option value="wide">wide</option><option value="repos">repos</option><option value="local_only">local_only</option></select>
      <button type="submit">Save</button>
    </form>
    <div id="secrets-list" class="muted"></div>
  </div>
  <div class="card">
    <h2>Add / Update SSH Host Alias</h2>
    <form id="ssh-form" class="row">
      <input id="h-alias" placeholder="alias (e.g. prod-box)" required>
      <input id="h-host" placeholder="hostname / IP" required>
      <input id="h-user" placeholder="user" required>
      <input id="h-port" type="number" value="22" style="width:80px">
      <input id="h-cmds" placeholder="Allowed regexes (comma-sep)">
      <button type="submit">Save alias</button>
    </form>
    <div id="ssh-list" class="muted"></div>
  </div>
</div>
<script>
const $=id=>document.getElementById(id);
let configured=false;
async function api(path,method='GET',body=null){
  const opts={method,cache:'no-store',credentials:'same-origin'};
  if(body!==null){opts.headers={'Content-Type':'application/json'};opts.body=JSON.stringify(body);}
  const r=await fetch(path,opts);
  const j=await r.json().catch(()=>({}));
  if(!r.ok)throw Error(j.error||('HTTP '+r.status));
  return j;
}
function el(tag,text,cls){const n=document.createElement(tag);if(text!=null)n.textContent=text;if(cls)n.className=cls;return n;}
async function loadState(){
  const s=await api('/api/broker/status');
  $('iid').textContent=s.instance_id;
  configured=s.configured;
  $('otp').hidden=!configured;
  $('setup-tok').hidden=configured;
  $('auth-title').textContent=configured?'Sign in to Secret Broker':'Initial Broker Setup';
  $('auth-btn').textContent=configured?'Sign in':'Create Owner & Generate TOTP';
  $('auth-card').hidden=s.authenticated;
  $('main-ui').hidden=!s.authenticated;
  if(s.authenticated)await refreshAll();
}
async function refreshAll(){
  const [p,sec,ssh]=await Promise.all([api('/api/broker/pending'),api('/api/broker/secrets'),api('/api/broker/ssh-aliases')]);
  const pl=$('pending-list');pl.replaceChildren();
  if(!p.requests.length)pl.append(el('p','No pending requests.','muted'));
  for(const req of p.requests){
    const box=el('div',null,'card');
    box.append(el('div',`[${req.request_code}] ${req.kind.toUpperCase()} · sha256=${req.request_hash.slice(0,16)}…`));
    box.append(el('pre',JSON.stringify(req.payload,null,2)));
    const row=el('div',null,'row');
    const ok=el('button','Approve & Run Once');
    ok.onclick=async()=>{await api('/api/broker/decide','POST',{request_id:req.request_id,expected_hash:req.request_hash,approve:true});await refreshAll();};
    const no=el('button','Deny','warn');
    no.onclick=async()=>{await api('/api/broker/decide','POST',{request_id:req.request_id,expected_hash:req.request_hash,approve:false});await refreshAll();};
    row.append(ok,no);box.append(row);pl.append(box);
  }
  const sl=$('secrets-list');sl.replaceChildren();
  for(const s of sec.secrets){sl.append(el('div',`${s.name} (${s.scope}) hosts=[${(s.allowed_hosts||[]).join(', ')}] — ${s.description||''}`));}
  const hl=$('ssh-list');hl.replaceChildren();
  for(const h of ssh.aliases){hl.append(el('div',`${h.alias} — ${h.description||''} cmds=[${(h.allowed_commands||[]).join(', ')}]`));}
}
$('auth-form').onsubmit=async e=>{
  e.preventDefault();$('auth-msg').textContent='';
  try{
    if(!configured){
      const r=await api('/api/broker/setup','POST',{password:$('pw').value,setup_token:$('setup-tok').value});
      $('seed-val').textContent=r.totp_seed_base32;$('seed-box').hidden=false;configured=true;$('otp').hidden=false;$('setup-tok').hidden=true;
      $('auth-title').textContent='Sign in to Secret Broker';$('auth-btn').textContent='Sign in';$('pw').value='';$('setup-tok').value='';
    }else{
      await api('/api/broker/login','POST',{password:$('pw').value,totp:$('otp').value});
      $('pw').value='';$('otp').value='';$('seed-box').hidden=true;await loadState();
    }
  }catch(err){$('auth-msg').textContent=err.message;}
};
$('refresh-btn').onclick=refreshAll;
$('logout-btn').onclick=async()=>{await api('/api/broker/logout','POST',{});await loadState();};
$('secret-form').onsubmit=async e=>{
  e.preventDefault();
  await api('/api/broker/secrets','POST',{name:$('s-name').value,description:$('s-desc').value,value:$('s-val').value||null,allowed_hosts:$('s-hosts').value,scope:$('s-scope').value});
  e.target.reset();await refreshAll();
};
$('ssh-form').onsubmit=async e=>{
  e.preventDefault();
  await api('/api/broker/ssh-aliases','POST',{alias:$('h-alias').value,hostname:$('h-host').value,user:$('h-user').value,port:Number($('h-port').value||22),allowed_commands:$('h-cmds').value.split(',').map(x=>x.trim()).filter(Boolean)});
  e.target.reset();await refreshAll();
};
loadState().catch(err=>{$('auth-msg').textContent=err.message;});
</script></body></html>
"""


def make_handler(state: BrokerState, *, host: str, port: int):
    expected_origin = f"https://{host}:{port}"

    class BrokerHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            # H6: Never log request paths/headers/bodies/secrets.
            pass

        def _send_json(self, status: int, data: dict, *, set_cookie: str | None = None) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            if set_cookie:
                self.send_header("Set-Cookie", set_cookie)
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(self, body: str) -> None:
            raw = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(raw)

        def _cookie(self) -> str:
            raw = self.headers.get("Cookie", "")
            if not raw:
                return ""
            jar = SimpleCookie()
            jar.load(raw)
            return jar[COOKIE_NAME].value if COOKIE_NAME in jar else ""

        def _require_same_origin(self) -> bool:
            origin = self.headers.get("Origin", "")
            return origin in {expected_origin, f"https://localhost:{port}"}

        def _require_human(self) -> bool:
            if not state.validate_session(self._cookie()):
                self._send_json(401, {"error": "Broker sign-in required"})
                return False
            return True

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length < 0 or length > MAX_REQUEST_BYTES:
                raise BrokerError("Request too large")
            raw = self.rfile.read(length) if length else b"{}"
            obj = json.loads(raw.decode("utf-8"))
            if not isinstance(obj, dict):
                raise BrokerError("Expected JSON object")
            return obj

        def do_GET(self) -> None:  # noqa: N802
            path = urlsplit(self.path).path
            if path in {"/", "/login"}:
                return self._send_html(_UI_HTML)
            if path == "/v1/health":
                return self._send_json(200, {
                    "ok": True,
                    "instance_id": state.instance_id,
                    "openssl": ssl.OPENSSL_VERSION,
                    "pq_kex": "X25519MLKEM768" if ssl.OPENSSL_VERSION_INFO >= (3, 5, 0, 0, 0) else None,
                })
            if path == "/v1/secrets/metadata":
                return self._send_json(200, {"secrets": state.list_secrets_metadata()})
            if path == "/v1/ssh/aliases":
                return self._send_json(200, {"aliases": state.list_ssh_aliases()})
            if path.startswith("/v1/requests/"):
                req_id = path.split("/", 3)[3]
                auth = self.headers.get("Authorization", "")
                token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
                try:
                    return self._send_json(200, state.poll_request(req_id, token))
                except BrokerError as exc:
                    return self._send_json(403 if "token" in str(exc).lower() else 404, {"error": str(exc)})
            if path == "/api/broker/status":
                return self._send_json(200, {
                    "instance_id": state.instance_id,
                    "configured": state.is_configured(),
                    "authenticated": state.validate_session(self._cookie()),
                })
            if path == "/api/broker/pending":
                if not self._require_human():
                    return
                return self._send_json(200, {"requests": state.list_pending_for_human()})
            if path == "/api/broker/secrets":
                if not self._require_human():
                    return
                return self._send_json(200, {"secrets": state._list_secrets_internal()})
            if path == "/api/broker/ssh-aliases":
                if not self._require_human():
                    return
                return self._send_json(200, {"aliases": state.list_ssh_aliases_full()})
            return self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            path = urlsplit(self.path).path
            try:
                data = self._read_json()
            except Exception as exc:
                return self._send_json(400, {"error": html.escape(str(exc)) if isinstance(exc, BrokerError) else "Invalid JSON"})

            if path == "/v1/requests":
                try:
                    res = state.submit_request(str(data.get("kind") or ""), data.get("payload") or {})
                    return self._send_json(201, res)
                except BrokerError as exc:
                    return self._send_json(400, {"error": str(exc)})

            # Everything below is human-only interactive broker UI (strict same-origin!).
            if not self._require_same_origin():
                return self._send_json(403, {"error": "Same-origin broker UI request required"})

            if path == "/api/broker/setup":
                try:
                    seed = state.setup_owner(
                        str(data.get("password") or ""),
                        setup_token=data.get("setup_token"),
                    )
                    return self._send_json(201, {"totp_seed_base32": seed})
                except BrokerError as exc:
                    return self._send_json(400, {"error": str(exc)})
            if path == "/api/broker/login":
                token = state.login(str(data.get("password") or ""), str(data.get("totp") or ""))
                if not token:
                    return self._send_json(401, {"error": "Invalid password or TOTP code"})
                cookie = f"{COOKIE_NAME}={token}; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=43200"
                return self._send_json(200, {"ok": True}, set_cookie=cookie)
            if path == "/api/broker/logout":
                state.logout(self._cookie())
                cookie = f"{COOKIE_NAME}=; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=0"
                return self._send_json(200, {"ok": True}, set_cookie=cookie)

            if not self._require_human():
                return

            if path == "/api/broker/decide":
                try:
                    res = state.decide_and_execute(
                        str(data.get("request_id") or ""),
                        approve=bool(data.get("approve")),
                        expected_hash=str(data.get("expected_hash") or ""),
                    )
                    return self._send_json(200, res)
                except BrokerError as exc:
                    return self._send_json(400, {"error": str(exc)})
            if path == "/api/broker/secrets":
                try:
                    res = state.upsert_secret(
                        name=data.get("name", ""),
                        value=data.get("value"),
                        description=data.get("description", ""),
                        kind=data.get("kind", "api_key"),
                        scope=data.get("scope", "wide"),
                        allowed_hosts=data.get("allowed_hosts"),
                        allowed_commands=data.get("allowed_commands"),
                    )
                    return self._send_json(200, res)
                except BrokerError as exc:
                    return self._send_json(400, {"error": str(exc)})
            if path == "/api/broker/ssh-aliases":
                try:
                    res = state.upsert_ssh_alias(
                        alias=data.get("alias", ""),
                        hostname=data.get("hostname", ""),
                        user=data.get("user", ""),
                        port=int(data.get("port") or 22),
                        description=data.get("description", ""),
                        allowed_commands=data.get("allowed_commands"),
                        allow_any_command=bool(data.get("allow_any_command")),
                    )
                    return self._send_json(200, res)
                except BrokerError as exc:
                    return self._send_json(400, {"error": str(exc)})
            return self._send_json(404, {"error": "Not found"})

    return BrokerHandler


def run_server(*, host: str = "127.0.0.1", port: int = 3099, data_dir: Path, install_dir: Path | None = None) -> None:
    if install_dir is not None:
        verify_manifest(install_dir)
    cert_path, key_path, pin = ensure_tls_cert(data_dir)
    pin_dir = Path(os.environ.get("EXO_BROKER_PIN_OUT_DIR") or str(data_dir))
    pin_dir.mkdir(parents=True, exist_ok=True)
    pin_file = pin_dir / "broker-pin.json"
    state = BrokerState(data_dir)
    if not state.is_configured():
        state.ensure_setup_token()
    pin_info = {
        "url": f"https://{host}:{port}",
        "spki_sha256": pin,
        "instance_id": state.instance_id,
    }
    try:
        pin_file.write_text(json.dumps(pin_info, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))

    class _TLSServer(ThreadingHTTPServer):
        def finish_request(self, request, client_address) -> None:
            # M12: Perform TLS handshake inside the worker thread with a timeout.
            request.settimeout(10.0)
            try:
                request.do_handshake()
            except OSError:
                return
            super().finish_request(request, client_address)

    httpd = _TLSServer((host, port), make_handler(state, host=host, port=port))
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True, do_handshake_on_connect=False)
    print(f"[EXO-SECRET-BROKER] Listening on https://{host}:{port} instance={state.instance_id} spki={pin[:16]}...", flush=True)
    httpd.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="Isolated EXO secret broker service")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("EXO_SECRET_BROKER_PORT", "3099")))
    parser.add_argument("--data-dir", default=os.environ.get("EXO_SECRET_BROKER_DIR", ""))
    parser.add_argument("--install-dir", default=os.environ.get("EXO_SECRET_BROKER_INSTALL_DIR", ""))
    args = parser.parse_args()
    if args.host not in {"127.0.0.1", "::1"}:
        raise SystemExit("Isolated broker must bind loopback only")
    data_dir = Path(args.data_dir) if args.data_dir else (Path.home() / "AppData/Local/ExoSecretBroker")
    install_dir = Path(args.install_dir) if args.install_dir else None
    run_server(host=args.host, port=args.port, data_dir=data_dir, install_dir=install_dir)


if __name__ == "__main__":
    main()
