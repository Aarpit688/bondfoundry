# BondFoundry Deployment

Deployment configurations for BondFoundry.

## Verifying published images

The image workflow builds `engine`, `agent`, `web`, and `mcp` images with an SBOM and
maximum-detail build provenance. Version-tagged images are additionally keylessly signed.
Authenticate to GHCR first if the package is private, then verify the release image and its
GitHub registry attestation:

```bash
TAG=v0.3.0
IMAGE=ghcr.io/esploro-group/bondfoundry-engine:${TAG}

cosign verify "$IMAGE" \
  --certificate-identity-regexp '^https://github\.com/esploro-group/bondfoundry/\.github/workflows/publish-images\.yml@refs/tags/v[0-9]+\.[0-9]+\.[0-9]+$' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com

gh attestation verify "oci://$IMAGE" -R esploro-group/bondfoundry
cosign download sbom "$IMAGE"
```

Replace `engine` with `agent`, `web`, or `mcp` to verify another component. Forks publish
under the fork owner's lowercase GHCR namespace when `workflow_dispatch` is run, so fork
testing does not publish to `esploro-group`.

## Container user and writable paths

The `engine`, `agent` and `web` images do not run as root and work with a read-only root filesystem:

| Image | Default user | Port | Writable paths |
|---|---|---|---|
| `engine` (also the worker) | 1000:1000 | 8000, 8001, 6000, 9876 | `/tmp` |
| `agent` | 1000:1000 | 9000 | `/tmp`, `/app/data` (session database) |
| `web` | 101:101 | 8080 | `/tmp` |

They also run under an arbitrary UID in group 0, as on OpenShift.
`bash scripts/smoke/images.sh` starts each one both ways and checks that they answer.

`docker compose` keeps the agent's session database in the `agentdata` volume. To carry over
a `./data/agent.db` from an earlier checkout, run this before `docker compose up`:

```bash
docker compose run --rm --no-deps --user 0 -v "$PWD/data:/old:ro" agent \
  sh -c 'cp /old/agent.db /app/data/ && chown 1000:0 /app/data/agent.db'
```

## Kubernetes

### Prerequisites

- Kubernetes cluster (1.25+)
- kubectl configured
- Nginx Ingress Controller (optional)
- Cert-Manager (optional, for TLS)
- Prometheus Operator (optional, for monitoring)

### Quick Start

1. **Create secrets** (update values first):
   ```bash
   # Edit secret.yaml with your actual credentials
   vim deploy/kubernetes/secret.yaml
   ```

2. **Apply manifests**:
   ```bash
   kubectl apply -k deploy/kubernetes/
   ```

3. **Verify deployment**:
   ```bash
   kubectl -n bondfoundry get pods
   kubectl -n bondfoundry get svc
   ```

### Configuration

#### ConfigMap (`configmap.yaml`)

Environment-specific configuration:

| Variable | Description | Default |
|----------|-------------|---------|
| `ENVIRONMENT` | Environment name | `production` |
| `LOG_LEVEL` | Logging level | `INFO` |
| `LOG_JSON` | JSON log format | `true` |
| `AUTH_ENABLED` | Enable API key auth | `true` |
| `RATE_LIMIT_ENABLED` | Enable rate limiting | `true` |
| `RATE_LIMIT_RPM` | Requests per minute | `100` |
| `METRICS_ENABLED` | Enable Prometheus metrics | `true` |

#### Secrets (`secret.yaml`)

Sensitive configuration (base64 encoded in production):

| Variable | Description |
|----------|-------------|
| `DATABASE_URL` | PostgreSQL connection string |
| `REDIS_URL` | Redis connection string |
| `SECRET_KEY` | Application signing key |
| `API_KEYS` | Comma-separated API keys |

### Scaling

#### Horizontal Pod Autoscaler

The HPA is configured to scale based on CPU and memory:

- **API**: 2-10 replicas, scales at 70% CPU
- **Worker**: 2-8 replicas, scales at 80% CPU

```bash
# Check HPA status
kubectl -n bondfoundry get hpa
```

#### Policy ledger across replicas

The policy gate adds up each actor's notional per portfolio over a rolling 24-hour
window, so an order split into small trades still needs approval. With several API
replicas that running total has to be shared. The engine keeps it in Postgres, in the
`policy_ledger_entries` table that migration `013_policy_ledger` creates, so run the
migration job before rolling out this version. Every replica, and every process after a
restart, then sees the same total.

`BONDFOUNDRY_LEDGER_STORE=memory` switches to a per-process store. Use it only for
single-process local development: each replica and worker would keep its own total. The
engine logs a warning at startup if you set it with more than one worker
(`WEB_CONCURRENCY`) or outside the `dev` environment.

### Monitoring

#### Prometheus

ServiceMonitor and PrometheusRules are included:

```bash
# Check if ServiceMonitor is detected
kubectl -n bondfoundry get servicemonitor

# View alerts
kubectl -n bondfoundry get prometheusrules
```

#### Available Metrics

| Metric | Type | Description |
|--------|------|-------------|
| `http_requests_total` | Counter | Total HTTP requests |
| `http_request_duration_seconds` | Histogram | Request latency |
| `http_requests_in_progress` | Gauge | Current in-flight requests |
| `pricing_calculations_total` | Counter | Pricing operations |
| `eod_valuations_total` | Counter | EOD valuations run |
| `curve_ingestions_total` | Counter | Curve ingestion operations |

### Ingress

Update `ingress.yaml` with your domain:

```yaml
spec:
  tls:
    - hosts:
        - api.your-domain.com
      secretName: bondfoundry-tls
  rules:
    - host: api.your-domain.com
```

### Customization with Kustomize

Create overlays for different environments:

```
deploy/kubernetes/
├── base/
│   └── kustomization.yaml
├── overlays/
│   ├── staging/
│   │   └── kustomization.yaml
│   └── production/
│       └── kustomization.yaml
```

Example staging overlay:

```yaml
# overlays/staging/kustomization.yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization

resources:
  - ../../base

namespace: bondfoundry-staging

patches:
  - patch: |
      - op: replace
        path: /spec/replicas
        value: 1
    target:
      kind: Deployment
```

### Troubleshooting

#### Check logs
```bash
kubectl -n bondfoundry logs -l app.kubernetes.io/component=api -f
```

#### Check events
```bash
kubectl -n bondfoundry get events --sort-by='.lastTimestamp'
```

#### Test health endpoint
```bash
kubectl -n bondfoundry port-forward svc/bondfoundry-api 8000:80
curl http://localhost:8000/health
```

## Docker Compose

For local development, use `docker-compose.yml` in the repository root:

```bash
docker compose up -d
```

See main README for development setup instructions.
