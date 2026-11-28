# wg-agent

[![CI](https://github.com/ikergcalvino/wg-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/ikergcalvino/wg-agent/actions/workflows/ci.yml)
[![Python 3.15](https://img.shields.io/badge/python-3.15-blue)](https://www.python.org/downloads/)
[![License](https://img.shields.io/github/license/ikergcalvino/wg-agent)](https://github.com/ikergcalvino/wg-agent/blob/main/LICENSE)

**wg-agent** runs on a host and exposes its [WireGuard](https://www.wireguard.com/) interfaces and peers through a
REST API, built with [FastAPI](https://fastapi.tiangolo.com/). A web interface, a controller or any other client
manages the host's VPN through it, without SSH or shell scripts.

It is a thin layer over WireGuard's own tools: `wg-quick` brings interfaces up and down and saves them, and everything
else runs against the live kernel state with `wg show` and `wg set`. It writes a `.conf` file only to create an
interface, and never parses them: existing `.conf` files in `/etc/wireguard` are picked up as they are.

## Highlights

- **Interfaces and peers** — create, delete, bring up and down interfaces, and add, update or remove peers on running
  ones
- **Explicit persistence** — runtime changes reach the `.conf` file only when you call `save`
- **Offline visibility** — interfaces with a `.conf` file are listed even when they are down
- **Safe by default** — API key required, loopback only, inputs validated before they reach `wg`, no shell, and
  private keys passed through a pipe and never returned
- **One container** — `python:3.15-alpine` with `wireguard-tools`, `iptables` and `nftables`, for `linux/amd64` and
  `linux/arm64`

## Quick start

The agent runs in Docker, on the host network and with the `NET_ADMIN` capability, so it manages the host's
WireGuard interfaces directly. The host needs Docker Compose and the WireGuard kernel module.

```bash
git clone https://github.com/ikergcalvino/wg-agent.git
cd wg-agent
cp .env.example .env    # set API_KEY: openssl rand -hex 32
make up                 # or: docker compose up -d --build
```

The API listens on `127.0.0.1:8000`. Check it, and list the interfaces of the host:

```bash
curl http://127.0.0.1:8000/api/v1/health
curl -H "X-API-Key: your-secret-api-key" http://127.0.0.1:8000/api/v1/interfaces
```

The interactive docs are at <http://127.0.0.1:8000/api/v1/docs>. To reach the agent from other machines, put a
[reverse proxy](#behind-a-reverse-proxy) with TLS in front of it. `make logs` follows the logs and `make down` stops
it. Each [release](https://github.com/ikergcalvino/wg-agent/releases) also publishes the image to
`ghcr.io/ikergcalvino/wg-agent`.

### Host requirements

- The WireGuard kernel module (`sudo modprobe wireguard`)
- IP forwarding enabled if the host routes traffic for peers (`sysctl net.ipv4.ip_forward=1`)
- For full-tunnel configs (`AllowedIPs = 0.0.0.0/0`): `sysctl net.ipv4.conf.all.src_valid_mark=1`. `wg-quick`
  sets it itself, but it cannot from inside the container, so set it on the host (e.g. in `/etc/sysctl.d/`)

## API Reference

Everything is served under `/api/v1`, including the interactive docs: `/api/v1/docs` (Swagger UI) and
`/api/v1/redoc` (ReDoc). Every endpoint requires the `X-API-Key: <key>` header, except the health check.

### Interfaces

| Method   | Path                             | Description                                                 |
|----------|----------------------------------|-------------------------------------------------------------|
| `GET`    | `/api/v1/interfaces`             | List running interfaces and those with a `.conf` file       |
| `POST`   | `/api/v1/interfaces`             | Create an interface (writes its `.conf`, left down)         |
| `GET`    | `/api/v1/interfaces/{name}`      | Get an interface                                            |
| `PATCH`  | `/api/v1/interfaces/{name}`      | Update `private_key`, `listen_port` or `fwmark` at runtime  |
| `DELETE` | `/api/v1/interfaces/{name}`      | Delete a down interface (removes its `.conf`)               |
| `POST`   | `/api/v1/interfaces/{name}/up`   | Bring the interface up (`wg-quick up`)                      |
| `POST`   | `/api/v1/interfaces/{name}/down` | Bring the interface down (`wg-quick down`)                  |
| `POST`   | `/api/v1/interfaces/{name}/save` | Save the runtime state to its `.conf` (`wg-quick save`)     |

An interface has a `status` of `"up"` or `"down"`. Running interfaces also report `address`, `public_key`,
`listen_port`, `fwmark` and `num_peers`; an interface that only has a `.conf` file is reported by name. `PATCH`
changes only the fields you send, and the interface must be up. A `listen_port` of `0` picks a random free port.

`POST` takes `name`, `address`, `private_key` and an optional `listen_port` and writes them to a new `.conf` file
(`0600`), leaving the interface down: bring it up with `POST /up`. It never writes hooks such as `PostUp`: for those,
write the `.conf` yourself. `DELETE` removes the `.conf` of a down interface, and answers `409` while it is up: bring
it down first with `POST /down`. Every endpoint that changes an interface, except `DELETE`, returns the interface as it
is afterwards.

### Peers

| Method   | Path                                                | Description |
|----------|-----------------------------------------------------|-------------|
| `GET`    | `/api/v1/interfaces/{interface}/peers`              | List peers  |
| `POST`   | `/api/v1/interfaces/{interface}/peers`              | Add peer    |
| `GET`    | `/api/v1/interfaces/{interface}/peers/{public_key}` | Get peer    |
| `PATCH`  | `/api/v1/interfaces/{interface}/peers/{public_key}` | Update peer |
| `DELETE` | `/api/v1/interfaces/{interface}/peers/{public_key}` | Remove peer |

Peers are managed on running interfaces only. `POST` requires only `public_key`, as `wg` does; `PATCH` changes only
the fields you send, on an existing peer. Public keys can be used in the path as they are, even when they contain `/`.

- `allowed_ips` replaces the list, as `wg set` does. Prefix entries with `+` or `-` to add or remove them instead
  (`"+10.0.0.3/32, -10.0.0.2/32"`), or send `""` to remove them all.
- `preshared_key` cannot be set through the API for now. Preshared keys in a `.conf` still work, and are never
  returned.
- `persistent_keepalive` of `0` turns it off.

> [!NOTE]
> Peer and interface changes apply to the running interface only. Call `POST /api/v1/interfaces/{name}/save` to
> persist them, or they are lost when the interface goes down. The exception is a `.conf` with `SaveConfig = true`:
> `wg-quick` then saves them itself on `down`.

### Health

| Method | Path             | Description                           |
|--------|------------------|---------------------------------------|
| `GET`  | `/api/v1/health` | Health check and version (no API key) |

Errors:

| Status | When                                                                                                                                                                                 |
|--------|--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `400`  | `wg` or `wg-quick` failed; `detail` is its error message                                                                                                                             |
| `401`  | Missing or wrong `X-API-Key`                                                                                                                                                         |
| `404`  | The interface is not running and has no `.conf` file, or the peer does not exist                                                                                                     |
| `409`  | The interface or peer already exists (create), or the interface is in the wrong state: down for runtime and peer changes or `save`, up for `up` or `DELETE`, already down for `down` |
| `422`  | Invalid input                                                                                                                                                                        |
| `503`  | `wg` or `wg-quick` cannot be used: not installed, or the API lacks `CAP_NET_ADMIN`; or the `.conf` of a new interface cannot be written                                              |
| `504`  | A command did not finish within 30 seconds                                                                                                                                           |

The health check reports the agent's `version`, and answers `503` with `"status": "error"` and every problem in `errors`
when the agent cannot manage WireGuard: `wg`, `wg-quick` or `ip` is not installed, the container lacks `NET_ADMIN`, or
`/etc/wireguard` is not writable (missing, or mounted read-only). It runs no command, and Docker marks the container
unhealthy on `503`. It does not check the WireGuard kernel module: the kernel loads it when the first interface comes
up, so a host where it is not loaded yet is fine.

## Examples

```bash
# Bring up an interface defined in /etc/wireguard/wg0.conf
curl -X POST http://localhost:8000/api/v1/interfaces/wg0/up \
  -H "X-API-Key: your-secret-api-key"

# Add a peer
curl -X POST http://localhost:8000/api/v1/interfaces/wg0/peers \
  -H "Content-Type: application/json" \
  -H "X-API-Key: your-secret-api-key" \
  -d '{
    "public_key": "<peer-public-key>",
    "allowed_ips": "10.0.0.2/32"
  }'

# Change the listen port of the running interface
curl -X PATCH http://localhost:8000/api/v1/interfaces/wg0 \
  -H "Content-Type: application/json" \
  -H "X-API-Key: your-secret-api-key" \
  -d '{"listen_port": 51821}'

# Persist the runtime state to /etc/wireguard/wg0.conf
curl -X POST http://localhost:8000/api/v1/interfaces/wg0/save \
  -H "X-API-Key: your-secret-api-key"
```

## Configuration

| Variable       | Default       | Description                                                                 |
|----------------|---------------|-----------------------------------------------------------------------------|
| `API_KEY`      | (required)    | API key for authentication, at least 16 characters                          |
| `LOG_LEVEL`    | `INFO`        | Log level: DEBUG, INFO, WARNING, ERROR, CRITICAL                            |
| `UVICORN_HOST` | `127.0.0.1`   | Address the API listens on, at port `8000`; `0.0.0.0` is every host address |

They are read from `.env` (see [`.env.example`](.env.example)) when the container starts. After editing it, run
`make restart` (`docker compose up -d --force-recreate`): no rebuild is needed. `docker compose restart` is not
enough, since it keeps the environment the container was created with.

### Behind a reverse proxy

Since everything lives under `/api/v1`, a reverse proxy only has to forward that path as is, next to whatever else
it serves. With nginx:

```nginx
location /api/v1/ {
    proxy_pass http://127.0.0.1:8000;   # no trailing slash: keep /api/v1 in the path
}
```

## Development

Open the repository in its **Dev Container**, which has Python 3.15, uv, the WireGuard tools and Docker; see
[CONTRIBUTING.md](CONTRIBUTING.md). Then:

```bash
make dev           # run with hot reload and real WireGuard, isolated from the host
make check         # ruff, ty and pytest
make integration   # integration tests against the Docker image and real WireGuard
```

## How It Works

```mermaid
flowchart LR
    client["Client"] -- "HTTPS" --> proxy["Reverse proxy"]
    proxy -- "HTTP, X-API-Key" --> agent["wg-agent<br/>127.0.0.1:8000"]
    agent -- "wg show / wg set" --> kernel[("WireGuard<br/>kernel module")]
    agent -- "wg-quick up / down / save" --> conf[("/etc/wireguard<br/>*.conf")]
    conf -. "read by wg-quick" .-> kernel
```

- **Lifecycle** — `up`, `down` and `save` run `wg-quick`, which reads `/etc/wireguard/<name>.conf`, including its
  `Address`, `DNS`, routes and `PreUp`/`PostUp` hooks
- **Runtime** — interface details and peers come from `wg show <name> dump`, and addresses from `ip address`, which
  `wg show` does not report; changes are applied with `wg set`.
  Endpoint hostnames that do not resolve fail at once instead of being retried; set
  `WG_ENDPOINT_RESOLUTION_RETRIES` in the container to change that (see `wg(8)`)
- **Persistence** — `wg-quick save` rewrites the `.conf` file from the running interface, keeping its `wg-quick`
  settings; nothing is saved automatically
- **Down interfaces** — any `<name>.conf` in the config directory is listed as `down` without reading its contents
- **Concurrency** — the API adds no locking of its own: two requests on the same interface at once behave as
  running `wg` or `wg-quick` twice by hand would

## Security

Read [SECURITY.md](SECURITY.md) before exposing the API. In short:

- Use a long random `API_KEY`: anyone who has it controls the host's WireGuard interfaces and peers. The API
  refuses to start without one
- Keep the API off untrusted networks and terminate TLS in a reverse proxy in front of it
- Interface names, keys, CIDRs and fwmarks are validated, and commands never go through a shell
- Private and preshared keys are never returned by the API. Private keys are passed to `wg` through a pipe, never as
  arguments

## License

[MIT](LICENSE)
