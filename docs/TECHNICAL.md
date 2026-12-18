# ValidatorWatch technical notes

Day-to-day install, the dashboard URL, and stopping or updating are in the [README](../README.md). This file is the longer reference: configuration, peers, No-IP, colors, security, troubleshooting, and development.

ValidatorWatch is a single-container status page for one PulseChain validator PC. Leave it open in a browser. It shows whether that machine, its four client containers, its public address, and its path to the internet are fine.

It watches the host it runs on. It does not scrape a fleet and it does not restart anything.

The page listens on every interface, port 8080. On the validator machine that is `http://127.0.0.1:8080`. From another machine on the LAN, use that host's address and the same port. It shows:

- A color banner: green healthy, yellow warning, red down. Gray means that check could not be measured.
- Host CPU, memory, disk free (the chain-data volume when it can be found), load, uptime, and network throughput. CPU and memory keep a short sparkline.
- Public IP, plus whether that address has changed since it was first recorded, and TCP latency to Cloudflare (`1.1.1.1`), Google (`8.8.8.8`), and Quad9 (`9.9.9.9`). An optional hostname check compares the public IPv4 address with a dynamic-DNS name.
- `geth`, `beacon`, `validator`, and `mev-boost`: running or not, uptime, restarts, CPU, memory, and the last 25 log lines. Error lines are highlighted. Routine peer-dial noise is left out of that tail: failed reconnects, dial backoff, and peer connection refused. Sync, database, crash, and attestation lines stay. If the tail is only that noise, the card says there are no recent actionable log lines.
- Execution, beacon, and mev-boost chain checks when those ports answer.

The page refreshes every 10 seconds. A failed check is shown as unknown or warning. It does not crash the page.

## Quick start

The usual install is the one-liner in the [README](../README.md). If you already have a checkout, from this directory:

```bash
docker compose down && docker compose up -d --build
```

Open `http://127.0.0.1:8080` on this host, or `http://<validator-ip>:8080` from another machine on the LAN. After a code or bind change, use that same `down` and `up --build` pair so the new process replaces the old one.

The same container without compose:

```bash
docker run -d --name validatorwatch --restart unless-stopped \
  --network host \
  -v /var/run/docker.sock:/var/run/docker.sock:ro \
  -v validatorwatch-data:/data \
  -v /:/host:ro \
  -e HOST_ROOT=/host \
  -e HOST_PROC=/host/proc \
  -e BIND_ADDRESS=0.0.0.0 \
  -e PORT=8080 \
  validatorwatch:local
```

Stop it with `docker rm -f validatorwatch` or `docker compose down`.

Check the API from this host or from the LAN address:

```bash
curl -fsS http://127.0.0.1:8080/api/health
curl -fsS http://127.0.0.1:8080/api/status
```

`network_mode: host` is the supported setup. The clients listen on `127.0.0.1`, and the public-IP check should be the host's address. Do not add a `ports:` key to this service while it uses host networking.

## Add it to an existing validator compose file

Paste a second service next to geth, beacon, validator, and mev-boost. Keep their networks as they are. This service uses the host network so it can see localhost RPC ports and the Docker socket.

```yaml
  validatorwatch:
    image: validatorwatch:local
    container_name: validatorwatch
    restart: unless-stopped
    network_mode: host
    environment:
      BIND_ADDRESS: 0.0.0.0
      PORT: "8080"
      HOST_ROOT: /host
      HOST_PROC: /host/proc
      CONTAINER_GETH: geth
      CONTAINER_BEACON: beacon
      CONTAINER_VALIDATOR: validator
      CONTAINER_MEVBOOST: mev-boost
      GETH_RPC: http://127.0.0.1:8545
      BEACON_API: http://127.0.0.1:5052
      MEV_BOOST_URL: http://127.0.0.1:18550
      DDNS_HOSTNAME: ""
      WAN_STATE_PATH: /data/wan.json
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro
      - validatorwatch-data:/data
      - /:/host:ro
```

`validatorwatch-data` is a named volume. Declare it at the bottom of the compose file (`volumes: validatorwatch-data:`). The public-IP history file lives there.

Build the image on that machine first (`docker build -t validatorwatch:local .`), or load it with `docker load`. Compose will not pull `validatorwatch:local` from a registry.

If the stack is started with `docker run` scripts instead of compose, run the `docker run` command above after the clients are up. Do not fold it into a client start script unless you want this page to be part of that boot path.

Container names that differ from `geth`, `beacon`, `validator`, and `mev-boost` go in the matching `CONTAINER_*` variable. Several validator clients on one host can be a comma-separated list:

```bash
CONTAINER_VALIDATOR=validator-alice,validator-bob
```

Each name gets its own card.

## Prysm Pulse hosts

The defaults match a Lighthouse-style HTTP layout (`8545` and `5052`). Prysm is different:

| Check | Default in this app | Typical Prysm |
| --- | --- | --- |
| Beacon REST | `http://127.0.0.1:5052` | `http://127.0.0.1:3500` |
| Execution HTTP | `http://127.0.0.1:8545` | often not open; set `GETH_IPC` to the socket |
| mev-boost | `http://127.0.0.1:18550` | `http://127.0.0.1:18550` |
| This page | `0.0.0.0:8080` | `8080` is often beacon metrics. Use another `PORT`, such as `8090` |

Example, with the host root mounted at `/host`:

```bash
PORT=8090 \
BEACON_API=http://127.0.0.1:3500 \
GETH_IPC=/host/home/validator/blockchain/geth.ipc \
DATA_DIR=/host/home/validator/blockchain \
docker compose up -d
```

If `GETH_IPC` is empty and HTTP on `8545` does not answer, the app looks for `geth.ipc` under the mounted host root: `blockchain/geth.ipc`, the usual geth data directories, and `blockchain/geth.ipc` inside each home directory. The IPC file is often mode `0600` and owned by root, so the container runs as root. An unreachable execution or beacon port stays on its card as unknown. The banner does not go red only because a port is closed.

## k3s

These manifests are for a node that should show **its own** Docker containers. They do not reach containers on a different machine. On a host that is not a Kubernetes node, use Docker Compose instead.

k3s runs containerd. `docker.sock` is absent unless Docker is installed on that node as well. On a containerd-only node, remove the `docker-sock` volume and volumeMount from `k8s/deployment.yaml` before apply. Container cards then stay unknown. Host, disk, WAN, and chain cards still work. Leaving the socket mount in place on a node without Docker keeps the pod from starting (`hostPath` type `Socket` will not invent a directory).

Build on a machine with Docker, import onto the node that will run the pod, then pin `nodeName` in the Deployment to that node:

```bash
docker build -t validatorwatch:local .
docker save validatorwatch:local | ssh <node> 'sudo k3s ctr -n k8s.io images import -'
# The imported name should be docker.io/library/validatorwatch:local.
# Uncomment nodeName in k8s/deployment.yaml, then:
kubectl apply -k k8s/
```

`kubectl apply -f k8s/namespace.yaml -f k8s/deployment.yaml -f k8s/service.yaml` is the same set.

The Deployment uses `hostNetwork` and `BIND_ADDRESS=0.0.0.0`, so the page is on that node's LAN address at port 8080. Do not publish the port on the WAN. Probes still call `127.0.0.1`, which answers because `0.0.0.0` includes loopback. Set `BIND_ADDRESS=127.0.0.1` if the page should stay on the node only, then reach it with an SSH tunnel:

```bash
ssh -L 8080:127.0.0.1:8080 <node>
```

The pod mounts the node root at `/host` so disk numbers are the node's disks. That mount can read the node's files. A narrower `hostPath` plus `DATA_DIR` is enough when you only care about one chain directory.

Chain RPC defaults are `127.0.0.1` inside the pod network namespace, which with `hostNetwork` is the node. Ports bound only on `127.0.0.1` of a *different* machine are not visible here.

## Configuration

Copy `.env.example` to `.env` next to `docker-compose.yml`. Compose picks those values up for the `${VAR:-default}` lines. An empty or invalid number keeps the default.

| Variable | Default | Purpose |
| --- | --- | --- |
| `BIND_ADDRESS` | `0.0.0.0` | IP to listen on. Must be an address, not a hostname. `0.0.0.0` is every interface. `127.0.0.1` keeps the page on this machine. |
| `PORT` | `8080` | HTTP port. |
| `CONTAINER_GETH` | `geth` | Execution container name. |
| `CONTAINER_BEACON` | `beacon` | Beacon container name. |
| `CONTAINER_VALIDATOR` | `validator` | Validator container name. Comma-separated for more than one. |
| `CONTAINER_MEVBOOST` | `mev-boost` | mev-boost container name. |
| `GETH_RPC` | `http://127.0.0.1:8545` | Execution HTTP JSON-RPC. Set `off` to skip HTTP. |
| `GETH_IPC` | empty | Unix socket. When set, HTTP is not used. |
| `BEACON_API` | `http://127.0.0.1:5052` | Beacon REST root. Set `off` to skip. |
| `GETH_P2P_PORT` | `30303` | Execution P2P port named in the port-forward hint. Comma-separate extras. |
| `BEACON_P2P_PORT` | `12000,13000` | Consensus P2P ports named on the card and in the hint. Comma-separate to change the list. |
| `MEV_BOOST_URL` | `http://127.0.0.1:18550` | mev-boost base URL. Status is `GET /eth/v1/builder/status`. |
| `DATA_DIR` | empty | Chain data directory as seen inside the container. Empty auto-detects a `blockchain` or geth mount under `HOST_ROOT`. |
| `HOST_ROOT` | `/host` when that mount exists | Host filesystem root inside the container. |
| `HOST_PROC` | `$HOST_ROOT/proc` or `/proc` | `/proc` to read for CPU, memory, and load. |
| `REFRESH_SECONDS` | `10` | Page refresh. Clamped to 5–120. |
| `HTTP_TIMEOUT` | `4` | Timeout for RPC, WAN, and TCP checks, in seconds. |
| `LOG_LINES` | `25` | Log lines requested per container. Clamped to 5–100. Peer-dial noise is omitted from what is shown. |
| `DDNS_HOSTNAME` | empty | Optional No-IP or other dynamic-DNS name. Empty disables the hostname check. |
| `WAN_STATE_PATH` | `/data/wan.json` | File that remembers the last different public address. |

`/api/status` is the whole snapshot. `/api/health` is only `{"status":"ok"}` for probes.

## Public IP history

Each fresh public-IP lookup is compared with the last address in `WAN_STATE_PATH`. The compose file keeps that file on the `validatorwatch-data` volume, so a recreate does not wipe it. A successful lookup is reused for one minute, so the IP services are not called on every page refresh. The three TCP checks still run on each refresh. The first address stored is a baseline, not a change. The Public IP card then says "Unchanged since …". A later different address says "Changed from … at …". A failed lookup that shows the last known address does not count as a new sample.

For about 10 minutes after a change, that sentence is also a banner alert. The note remains after the alert drops. The page does not call an address static or dynamic. It only reports whether the address it has seen has changed.

## Optional hostname check

Set `DDNS_HOSTNAME` to a No-IP hostname or any other dynamic-DNS name. Leave it empty and the card stays unchanged: no hostname pill, and the banner does not mention DNS. The app resolves the name at most once a minute and compares those IPv4 answers with the current public IPv4 address. Several A records count as a match when the public address is one of them.

| Pill | Meaning |
| --- | --- |
| `name match` | The public IPv4 address is one of the name's A records. |
| `name mismatch` | It is not. The banner stays yellow until the name catches up. |
| `name DNS failed` | The lookup failed, or it returned only a private address. This is a note. It does not mark the internet down. |

This check does not call No-IP's update API and it does not store a username, password, or update key. To have No-IP update the name, use the official client below.

## Peers and port forwarding

The Execution card asks geth for `admin_peers` on `GETH_RPC` (or the IPC socket when that is what answers). That list includes direction. If the admin API is disabled, the card uses `net_peerCount` and shows only the total. The Consensus card reads `/eth/v1/node/peers` for direction and falls back to `/eth/v1/node/peer_count` for a total. A closed API shows `Peers: unknown` and still names the configured P2P port. Nothing here crashes the page.

A line looks like `Peers: 14 (in: 2 / out: 12)` when direction is known. The Consensus card lists both default ports, `P2P ports 12000 / 13000`. When outbound peers are present and inbound stays at 0 for three checks in a row, the banner turns yellow: `No inbound peers – check port forwarding on 30303 / 12000 / 13000`, using `GETH_P2P_PORT` and `BEACON_P2P_PORT`. The app cannot see firewall rules. This is only that signal. A total with no direction does not raise it.

## Optional: Keep a No-IP hostname updated

ValidatorWatch reads the public IP and, when `DDNS_HOSTNAME` is set, resolves that name. It does not update No-IP. People who do not use No-IP can skip this section. The default `docker compose up -d` does not start an updater.

No-IP publishes an official Dynamic Update Client image, `ghcr.io/noipcom/noip-duc:latest`. A DDNS Key is the account to use. With a key, set the hostname to `all.ddnskey.com` and the client updates every name on that key. A single hostname works in `NOIP_HOSTNAMES` instead when you want only one name updated.

Create `noip-duc.env` next to `docker-compose.yml` and restrict it to the owner (`chmod 600`). Do not commit it.

```bash
NOIP_USERNAME=your-ddns-key-user
NOIP_PASSWORD=your-ddns-key-password
NOIP_HOSTNAMES=all.ddnskey.com   # or a specific hostname
```

Run the official container by itself:

```bash
docker run -d --name noip-duc --restart=unless-stopped --env-file noip-duc.env ghcr.io/noipcom/noip-duc:latest
```

Or uncomment the `noip-duc` service in `docker-compose.yml`. It is commented out so a normal start leaves it alone. After it is uncommented, one command starts ValidatorWatch and the updater:

```yaml
  noip-duc:
    image: ghcr.io/noipcom/noip-duc:latest
    container_name: noip-duc
    env_file:
      - noip-duc.env
    restart: unless-stopped
```

```bash
docker compose up -d
```

The service publishes no ports. Official setup, including IPv6, is documented at <https://www.noip.com/support/knowledgebase/ip-linux-duc-docker>.

## What the colors mean

Green: the check is in range (container running, disk under 85% used, beacon sync distance at most 2, internet probes up and under 500 ms).

Yellow: disk at least 85% used, CPU or memory at least 85%, load at least 2.5 per core, container restarting or with 5 or more restarts, only some internet probes up, execution still syncing, beacon syncing or distance above 2, mev-boost answering with a non-200 status, the optional hostname does not match the public IP, or inbound peers stay at 0 while outbound peers exist. A public-IP change is yellow for about 10 minutes.

Red: a configured container is missing or exited, disk at least 95% used, CPU or memory at least 95%, beacon execution client offline or sync distance above 16, or every internet probe failed.

Unknown is not red. A closed `8545` or a missing Docker socket stays on that card and is listed under the banner as a note. The banner turns red only for a measured failure.

Disk alerts use the host mount, not the container's own writable layer. If `/` is not mounted at `/host`, the disk card says so and does not raise a disk alert.

## Security

- The default bind is `0.0.0.0`. Any machine that can open port 8080 on this host can read metrics and container logs. Logs can contain validator pubkeys. There is no login. That is the trade-off for opening the page from other machines on the LAN.
- Do not port-forward this to the WAN. Keep the port on the admin LAN. Set `BIND_ADDRESS=127.0.0.1` when the page should stay on this machine, and use an SSH tunnel from elsewhere.
- There is no CORS header. A website in the same browser cannot read the API from another origin.
- `docker.sock` is root-equivalent on the host. This process only lists, inspects, reads logs, and reads one-shot stats. It has no start, stop, or exec routes. A read-only mount is still a privileged read of the engine. If the engine rejects calls on a `:ro` socket, mount it without `:ro`. That does not make the socket safer; it only lets the API connection write its requests.
- Mounting the host root at `/host` is how disk free space is measured. The process can then read host files, including paths you did not mean to expose. Mount only the chain data directory and set `DATA_DIR` if you want a narrower view. The app does not open validator keystores or password files on purpose.
- The k3s Deployment drops the service-account token (`automountServiceAccountToken: false`). It does not need the Kubernetes API.

## Troubleshooting

**The page does not load.** Rebuild and replace the container so it picks up the bind:

```bash
docker compose down && docker compose up -d --build
```

`docker ps` should show `validatorwatch`. `docker logs validatorwatch` prints `listening on 0.0.0.0:8080` unless you set another `BIND_ADDRESS`. `curl -fsS http://127.0.0.1:8080/api/health` should return JSON. A bind error usually means the port is taken.

**Another machine gets connection refused or a timeout.** On this host, `ss -ltn | grep 8080` should show `0.0.0.0:8080`. If it shows `127.0.0.1:8080`, the running container still has the old bind: run the compose command above, and check that `.env` does not set `BIND_ADDRESS=127.0.0.1`. If the socket is `0.0.0.0:8080` and other machines still cannot connect, the host firewall is dropping the port. With ufw:

```bash
sudo ufw allow from 192.168.1.0/24 to any port 8080 proto tcp
sudo ufw status
```

Replace `192.168.1.0/24` with your own LAN subnet. Allow that subnet only. Do not use `ufw allow 8080` without a `from` address.

**Port 8080 is already in use.** Prysm beacon metrics listen on `127.0.0.1:8080`. Set `PORT=8090` and open that URL.

**Every container card says unknown.** The socket is missing or not readable. The note under the banner says which. The process needs to be root or in the host's `docker` group. On k3s without Docker, this is expected until you remove the socket mount.

**A container card says missing.** The name does not match `docker ps`. Set `CONTAINER_GETH` and the other name variables. Names are exact.

**Execution or beacon says connection refused.** The URL is wrong for this client, or the client binds another interface. Prysm REST is port `3500`. Some execution clients have no HTTP `8545`; set `GETH_IPC` or mount the host root so the IPC socket can be found. Unknown here is a closed port, not a stopped container. Use the container card for that.

**Beacon looks unknown while the container is running.** `BEACON_API` is still the Lighthouse default `5052`. Point it at `http://127.0.0.1:3500`.

**Public IP is unknown but the internet pills are green.** The outbound TCP checks passed and the IP services did not. The card keeps the last good address for 10 minutes and marks it "last known". Internet status does not depend on ipify.

**Internet is red.** All three TCP checks failed (Cloudflare, Google, and Quad9). One failure is yellow.

**Disk looks like a few GB and says it is the container filesystem.** `/` is not mounted on `/host`. Add the host root mount or set `DATA_DIR` to a path that exists inside the container.

**Disk did not pick the chain volume.** Set `DATA_DIR` to that directory as the container sees it (`/host/home/validator/blockchain` when the host root is mounted at `/host` and the chain data is `~/blockchain`).

**The k3s pod stays ContainerCreating.** The socket hostPath is missing. Remove that volume on a containerd node, or install and start Docker on the node you pinned.

**The Service has no endpoints that answer.** The pod is not ready, or `BIND_ADDRESS` was set back to `127.0.0.1`. Loopback does not accept traffic that arrives on the node address. Set `BIND_ADDRESS=0.0.0.0` and restart the pod.

**Styles or charts never appear.** They are served from `/static/vendor/` by this app, not from a CDN at view time. Hard-refresh. `curl -I http://127.0.0.1:8080/static/app.js` should be HTTP 200.

## Development

Python 3.12. Runtime pins are in `requirements.txt`.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest
.venv/bin/python -m app
```

The image build needs network access to PyPI once. The browser does not.

Frontend libraries (Alpine.js 3.14.9, Chart.js 4.4.9, Tailwind CSS browser runtime) are vendored under `static/vendor/` so a WAN outage does not blank the page. See `static/vendor/README.md` for versions and licenses. There is no frontend build.

## Repository

GitHub repo [DavidFeder/validatorwatch](https://github.com/DavidFeder/validatorwatch). The install command in the [README](../README.md) uses that URL.

`install.sh` clones `https://github.com/DavidFeder/validatorwatch` unless `VALIDATORWATCH_REPO` is set:

```bash
VALIDATORWATCH_REPO='https://example.com/validatorwatch.git' ./install.sh
```

Use `VALIDATORWATCH_REPO` if you keep a different clone URL. Keep real host addresses out of committed files. The license is MIT (`LICENSE`).
