# Outbound network allowlist

The server needs to reach only the hosts below. Block everything else at the
office firewall (egress rules for this server's address), and on the host.

| Destination | Port | Used by | When |
|---|---|---|---|
| `healthcare.us.stedi.com` | 443 | backend, worker | Eligibility (270/271) once `ELIGIBILITY_ADAPTER=stedi` |
| Open Dental API Service, LAN address of the Open Dental server (`OPENDENTAL_BASE_URL`) | 30223 | backend, worker | Schedule, coverage, benefits; write-back when enabled |
| `api.anthropic.com` | 443 | backend | Phase 3 only (`EXTRACTOR=claude`), after a BAA and with redaction on |
| OS package mirror and container registry (`registry-1.docker.io`, `auth.docker.io`, `production.cloudflare.docker.com`, `pypi.org`, `files.pythonhosted.org`, `registry.npmjs.org`) | 443 | host, during updates only | Open for the maintenance window, closed otherwise |
| NTP (office router or `time.nist.gov`) | 123/udp | host | TOTP codes need an accurate clock |

Never allowed: any payer portal, Vyne Trellis, DentalXChange web sites. The
tool does not sign in to websites; staff paste or upload what they look up.

Inside Docker, the database sits on an internal network with no route out.
Only `backend` and `worker` are attached to the egress network, and only
`proxy` publishes a port.

Host firewall example (ufw), assuming the Open Dental server is 192.168.1.10
and office PCs are on 192.168.1.0/24:

```bash
sudo ufw default deny incoming
sudo ufw default deny outgoing
sudo ufw allow in from 192.168.1.0/24 to any port 443 proto tcp
sudo ufw allow out to 192.168.1.10 port 30223 proto tcp
sudo ufw allow out to any port 53
sudo ufw allow out to any port 123 proto udp
# Stedi publishes no fixed address list: allow 443 out through an egress proxy
# or firewall rule that filters on the host name healthcare.us.stedi.com.
```

Docker manages its own iptables chains, so container egress is not filtered by
ufw. Filter container traffic at the office firewall by this server's address,
or add rules to the `DOCKER-USER` chain.
