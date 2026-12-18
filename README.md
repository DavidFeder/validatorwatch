# ValidatorWatch

ValidatorWatch is a status page for one PulseChain validator machine. It shows whether the PC, geth, the beacon, the validator client, and mev-boost are up, plus peer counts, the public IP, and a simple internet check. It only watches the machine it runs on. It does not restart your clients.

![ValidatorWatch dashboard](image.jpg)

## Install

On the validator machine:

```bash
git clone https://github.com/DavidFeder/validatorwatch ~/validatorwatch && ~/validatorwatch/install.sh
```

That clones into `~/validatorwatch`, writes a default `.env` if you do not have one, and starts the dashboard. Running it again is safe: it updates the checkout, keeps your `.env`, and rebuilds. It does not start a No-IP updater.

`install.sh` clones from GitHub unless you set `VALIDATORWATCH_REPO`:

```bash
VALIDATORWATCH_REPO='https://example.com/validatorwatch.git' ./install.sh
```

To put the files somewhere else, clone that path and run the script that lands there:

```bash
git clone https://github.com/DavidFeder/validatorwatch /opt/validatorwatch && /opt/validatorwatch/install.sh
```

## Open the dashboard

On the validator machine, open `http://127.0.0.1:8080`.

From another computer on your network, open `http://<that-machine-ip>:8080`. The install script prints the address when it finishes.

There is no login. Do not forward this port to the internet. If another machine on your LAN cannot connect, allow the port from your own subnet only. The [technical notes](docs/TECHNICAL.md) have a ufw example.

## Configuration

Settings live in `~/validatorwatch/.env`. The usual names for a single validator are already filled in:

```bash
CONTAINER_GETH=geth
CONTAINER_BEACON=beacon
CONTAINER_VALIDATOR=validator
CONTAINER_MEVBOOST=mev-boost
BIND_ADDRESS=0.0.0.0
PORT=8080
GETH_P2P_PORT=30303
BEACON_P2P_PORT=12000,13000
```

Change the `CONTAINER_*` lines if `docker ps` shows different names. `PORT` is the dashboard. If something else is already on 8080, pick another port, such as `8090`. `GETH_P2P_PORT` and `BEACON_P2P_PORT` are the peer ports you forward; the page names them on the chain cards. Use `12000,13000` when the beacon listens on both.

After you edit `.env`, run the update command below. Every other setting, including beacon and geth URLs, is listed in `.env.example` and in the [technical notes](docs/TECHNICAL.md).

## Update and stop

Update (pull, rebuild, and start):

```bash
~/validatorwatch/install.sh
```

Follow the logs:

```bash
cd ~/validatorwatch && docker compose logs -f validatorwatch
```

Stop the dashboard without removing it:

```bash
cd ~/validatorwatch && docker compose stop
```

Start it again with `docker compose start` from that same directory, or run `install.sh`.

## Optional: No-IP

You do not need this if your firewall already updates your hostname.

ValidatorWatch can check a hostname. It does not update No-IP. To keep a No-IP name pointed at this machine, use No-IP's own image, `ghcr.io/noipcom/noip-duc:latest`. The steps, including the `docker run` command, are in the [technical notes](docs/TECHNICAL.md#optional-keep-a-no-ip-hostname-updated). Leave that container off unless you want it. `install.sh` does not start it.

## For developers

Build, configuration reference, peer checks, colors, security, and troubleshooting: [docs/TECHNICAL.md](docs/TECHNICAL.md). The license is [MIT](LICENSE).
