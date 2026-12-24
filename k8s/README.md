# Kubernetes Deployment Examples

This directory contains example Kubernetes manifests for deploying Bridle Backend.
These manifests demonstrate how to wire the health and readiness probes correctly
using the `/health` and `/ready` endpoints.

## ⚠️ Important: Not Production-Hardened

These examples are **not production-ready** and are meant for development and testing only.
Before deploying to production, you must add:

- Resource limits and requests sized for your workload
- Persistent volume claims (PVCs) for the SQLite database
- Network policies and security contexts
- Role-based access control (RBAC)
- Ingress controller and TLS termination
- Pod disruption budgets (PDBs)
- Monitoring and alerting rules
- Proper secret management (consider using sealed-secrets, external-secrets, etc.)
- Database backup strategy
- Node affinity and pod anti-affinity rules
- Production-grade logging and observability
- Security scanning and policy enforcement

See `docs/DEPLOYMENT.md` for more details on running Bridle Backend in production.

## Files

- **`example-deployment.yaml`**: Complete Deployment spec with health probes, ConfigMap, Secret, and optional HPA.
- **`example-service.yaml`**: ClusterIP Service exposing the Deployment internally.

## Quick Start

### 1. Build the container image

```bash
docker build -t bridle-backend:0.2.0 .
```

If using a container registry (required for most Kubernetes clusters):

```bash
docker tag bridle-backend:0.2.0 your-registry.com/bridle-backend:0.2.0
docker push your-registry.com/bridle-backend:0.2.0
# Then update example-deployment.yaml to use your-registry.com/bridle-backend:0.2.0
```

### 2. Configure secrets

Edit `example-deployment.yaml` and replace the placeholder values in the `bridle-backend-secrets` Secret:

```yaml
stringData:
  BRIDLE_CONTRACT_ID: "CAICNEKY..."  # From Bridle Contract deployment
  RELAYER_SECRET_KEY: "S..."          # Relayer's Stellar secret key
  BRIDLE_API_KEYS: "..."              # Comma-separated API key digests
```

To generate an API key and its digest:

```bash
python -m app.security new-key
```

For the relayer secret key, use the secret seed of a Stellar account funded with a small amount of XLM for fees.

### 3. Deploy

```bash
kubectl apply -f example-deployment.yaml
kubectl apply -f example-service.yaml
```

### 4. Verify

```bash
# Check deployment status
kubectl get deployments bridle-backend

# View pod status
kubectl get pods -l app=bridle-backend

# Check readiness
kubectl get pods -o custom-columns=NAME:metadata.name,READY:status.conditions[?(@.type=="Ready")].status

# View logs
kubectl logs -f deployment/bridle-backend

# Test the service (from within the cluster or via port-forward)
kubectl port-forward service/bridle-backend 8000:8000
curl http://localhost:8000/health
curl http://localhost:8000/ready
```

## Health and Readiness Probes Explained

### Liveness Probe: `/health`

- **Endpoint**: `GET /health`
- **Purpose**: Determines if the process is alive and serving HTTP.
- **Checks**: None (no external dependencies).
- **Action on failure**: Container is restarted.
- **Why no RPC check**: An outage at the Soroban RPC endpoint should not get the container
  restarted; the dependency might recover soon. Restarting the container is expensive and
  prevents graceful degradation.

Configuration in the manifest:
```yaml
livenessProbe:
  httpGet:
    path: /health
    port: http
  initialDelaySeconds: 10
  periodSeconds: 30
  timeoutSeconds: 5
  failureThreshold: 3
```

### Readiness Probe: `/ready`

- **Endpoint**: `GET /ready`
- **Purpose**: Determines if the instance can handle requests right now.
- **Checks**:
  - Database: Can a trivial query succeed?
  - RPC endpoint: Does it answer? Is the network passphrase correct?
  - Contract configuration: Is `BRIDLE_CONTRACT_ID` set and valid?
- **Response codes**: `200` (ready) or `503` (not ready).
- **Action on failure**: Pod is removed from service but NOT restarted, allowing time for dependencies to recover.

Configuration in the manifest:
```yaml
readinessProbe:
  httpGet:
    path: /ready
    port: http
  initialDelaySeconds: 5
  periodSeconds: 10
  timeoutSeconds: 5
  failureThreshold: 1
```

The `/ready` endpoint also includes a caching layer (configurable via `READY_CACHE_SECONDS`)
to avoid expensive checks on every probe interval.

## ConfigMap and Secret

### ConfigMap: `bridle-backend-config`

Holds non-sensitive configuration that doesn't change between deployments:
- Network settings (RPC URL, network passphrase)
- Performance tuning (cache TTL, rate limits)
- Logging format
- CORS origins

### Secret: `bridle-backend-secrets`

Holds sensitive values that **must be set before deploying**:
- `BRIDLE_CONTRACT_ID`: Contract address (testnet or mainnet)
- `RELAYER_SECRET_KEY`: Relayer's Stellar secret key
- `BRIDLE_API_KEYS`: Comma-separated API key digests

**Never commit these values to version control.**

## Customization

### Environment variables

Both ConfigMap and Secret values are injected as environment variables via `envFrom`.
See `app/config.py` for all available settings.

For example, to use a different RPC endpoint:

```yaml
# In example-deployment.yaml, ConfigMap section
data:
  SOROBAN_RPC_URL: "https://soroban-mainnet.stellar.org"
  NETWORK_PASSPHRASE: "Public Global Stellar Network ; September 2015"
```

### Persistent data

The example uses `emptyDir` implicitly (no volume specified), so data is lost when the
pod restarts. To persist the SQLite database:

1. Create a PersistentVolumeClaim:

```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: bridle-data
  namespace: default
spec:
  accessModes:
    - ReadWriteOnce
  storageClassName: standard  # Adjust to your cluster's default
  resources:
    requests:
      storage: 10Gi
```

2. Mount it in the Deployment:

```yaml
      containers:
      - name: bridle-backend
        # ... other fields ...
        volumeMounts:
        - name: data
          mountPath: /data
      volumes:
      - name: data
        persistentVolumeClaim:
          claimName: bridle-data
```

### Scaling

The example includes a HorizontalPodAutoscaler (HPA) commented out. To enable it:

1. Uncomment the HPA section in `example-deployment.yaml`.
2. Ensure your cluster has metrics-server running:

```bash
kubectl get deployment metrics-server --namespace kube-system
```

3. Apply the manifest. Kubernetes will now scale the Deployment based on CPU and memory usage.

**Important**: Rate limits and the background sync worker are per-process. With N replicas,
you get N times the configured rate limit and N times the sync worker polling. For
production, consider using a shared rate-limit store and a single sync-worker leader.
See `docs/DEPLOYMENT.md` for details.

### Networking

The example Service uses `type: ClusterIP`, which exposes the backend only within the cluster.
For external access, use an Ingress:

```yaml
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: bridle-backend
  namespace: default
spec:
  ingressClassName: nginx  # Adjust to your ingress controller
  rules:
  - host: bridle.example.com
    http:
      paths:
      - path: /
        pathType: Prefix
        backend:
          service:
            name: bridle-backend
            port:
              number: 8000
```

Terminate TLS at the ingress; the API key travels in a header and must not cross the
network in clear text. See `docs/DEPLOYMENT.md` for more details.

## Validation

The manifests pass `kubeconform`, the Kubernetes manifest validator:

```bash
kubeconform -summary -output json example-deployment.yaml example-service.yaml
```

## Monitoring

After deployment, monitor `/ready` to track dependency health:

```bash
# Check deployment readiness continuously
watch -n 1 'kubectl get pods -l app=bridle-backend -o custom-columns=NAME:metadata.name,READY:status.conditions[?(@.type=="Ready")].status'

# View readiness details
kubectl get pod <POD_NAME> -o jsonpath='{.status.conditions[?(@.type=="Ready")]}'
```

For production, integrate `GET /metrics` with Prometheus for detailed metrics.
See `docs/DEPLOYMENT.md` for the metrics available.

## Troubleshooting

### Pod not becoming ready

Check the readiness probe:

```bash
kubectl describe pod <POD_NAME>
# Look for "Readiness probe failed" events

kubectl logs deployment/bridle-backend
# Check for errors in startup logs
```

### "BRIDLE_CONTRACT_ID is not set"

Ensure the Secret is created and contains a valid value:

```bash
kubectl get secret bridle-backend-secrets -o jsonpath='{.data.BRIDLE_CONTRACT_ID}' | base64 -d
```

### "RPC serves 'Public ...' but NETWORK_PASSPHRASE is 'Test SDF...'"

The RPC endpoint and the configured network passphrase do not match.
Update the ConfigMap or the Secret to fix the mismatch.

### "relayer account has insufficient XLM"

The relayer is out of funds. Add XLM to the relayer account (the Stellar account
corresponding to `RELAYER_SECRET_KEY`) from your Stellar account or a faucet.

## See Also

- `docs/DEPLOYMENT.md`: Full deployment guide, including production settings and monitoring.
- `docs/FRONTEND_HANDOFF.md`: API endpoints and authentication.
- `Dockerfile`: Container image specification.
- README: Bridle Backend overview and architecture.

