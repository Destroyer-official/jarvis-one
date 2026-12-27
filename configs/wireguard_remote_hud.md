# Reaching the JARVIS HUD Remotely via WireGuard

The JARVIS ONE gateway binds to **loopback only** (`127.0.0.1:8000`) by design. Never expose port `8000` directly to the public internet or disable its token authentication / DNS-rebinding protections.

Instead, terminate a private **WireGuard** tunnel on your host (or home router) and forward only traffic arriving over the encrypted tunnel to `127.0.0.1:8000`.

## Security Checklist Before Enabling Remote Access

1. **Require a strong gateway token** (`>= 32` chars):
   ```powershell
   # Generate a cryptographically random token locally (do not commit it!)
   artifacts\venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
   ```
   Set it in your local environment / `.env` (never committed):
   ```text
   JARVIS_GATEWAY_TOKEN=<YOUR_32_PLUS_CHAR_TOKEN>
   ```
2. **Keep the gateway bound to loopback:** do **not** change `--host` to `0.0.0.0`.
3. **Keep DNS-rebinding protection enabled:** if you access the HUD by a private hostname or tunnel IP, add only that exact origin/host to the gateway's explicit allowed-hosts setting rather than disabling the check or using wildcards.
4. **Never commit keys or configs:** store WireGuard `.conf` files strictly outside the repository (e.g., `/etc/wireguard/` on Linux or `%ProgramFiles%\WireGuard\Data\Configurations\` on Windows).

## 1. Generate Fresh Keys on Each Peer

Run locally on the server and on each client (phone/laptop). Do not reuse keys across devices:

```bash
wg genkey | tee private.key | wg pubkey > public.key
```

## 2. Minimal Tunnel Configuration Template

Replace every `<...>` placeholder with values generated on your own devices.

**Server (`/etc/wireguard/wg0.conf` or Windows WireGuard client/service):**
```ini
[Interface]
PrivateKey = <SERVER_PRIVATE_KEY>
Address = <SERVER_WG_CIDR>          # e.g. a private RFC 1918 / ULA tunnel address /24
ListenPort = <WG_UDP_PORT>          # default WireGuard port is 51820/udp

[Peer]
# Phone or laptop
PublicKey = <CLIENT_PUBLIC_KEY>
AllowedIPs = <CLIENT_WG_IP>/32
```

**Client (phone/laptop WireGuard app):**
```ini
[Interface]
PrivateKey = <CLIENT_PRIVATE_KEY>
Address = <CLIENT_WG_IP>/32

[Peer]
PublicKey = <SERVER_PUBLIC_KEY>
Endpoint = <SERVER_PUBLIC_HOST>:<WG_UDP_PORT>
AllowedIPs = <SERVER_WG_IP>/32      # split-tunnel: route only traffic to JARVIS host
PersistentKeepalive = 25
```

## 3. Forward Only Tunnel Traffic to Loopback `127.0.0.1:8000`

Because the gateway stays bound to `127.0.0.1:8000`, reach it over the tunnel using one of these safe options:

- **Option A — SSH local port forward over WireGuard (simplest, no extra daemon):**
  From your laptop/phone SSH client connected over the tunnel:
  ```bash
  ssh -N -L 8000:127.0.0.1:8000 <USER>@<SERVER_WG_IP>
  ```
  Then open `http://127.0.0.1:8000` in your browser. Host header stays `127.0.0.1:8000`, so DNS-rebinding protections pass with zero configuration changes.

- **Option B — Reverse proxy bound strictly to `<SERVER_WG_IP>`:**
  Bind Caddy/Nginx strictly to `<SERVER_WG_IP>:8443` (never `0.0.0.0`), proxy to `http://127.0.0.1:8000`, preserve `X-Forwarded-Proto` and WebSocket upgrade headers, and allowlist only `<SERVER_WG_IP>` (or your private MagicDNS/LAN hostname) in your gateway host policy.

## 4. Verify & Operate Safely

- Inspect tunnel health from JARVIS (read-only): use the `wireguard.status` and `wireguard.list_tunnels` tools.
- `wireguard.tunnel_up` / `wireguard.tunnel_down` are marked `dangerous` and require administrator/root privileges; non-elevated runs fail honestly with `requires_elevation: true`.
- Authenticate every HUD request / WebSocket connection with `JARVIS_GATEWAY_TOKEN` (keep it out of URL query logs on shared proxies; use the HUD sign-in flow or `Authorization: Bearer <TOKEN>` header).
- Rotate `JARVIS_GATEWAY_TOKEN` and revoke the peer's public key immediately if a phone or laptop is lost.
