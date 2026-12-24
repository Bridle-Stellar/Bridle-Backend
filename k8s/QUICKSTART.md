# Kubernetes Quick Start

Deploy Bridle Backend to Kubernetes in 5 minutes.

## Prerequisites

- Kubernetes cluster with `kubectl` access
- Docker image built: `docker build -t bridle-backend:0.2.0 .`
- Stellar contract ID and relayer account (from Bridle-Contract deployment)
- Generated API key digest (run `python -m app.security new-key`)

## 1. Update secrets

Edit `example-deployment.yaml` and find the `bridle-backend-secrets` Secret:

```yaml
stringData:
  BRIDLE_CONTRACT_ID: "CAICNEKY..."      # ← Replace
  RELAYER_SECRET_KEY: "S..."              # ← Replace  
  BRIDLE_API_KEYS: "..."                  # ← Replace
```

Get these from:
- **BRIDLE_CONTRACT_ID**: Bridle-Contract's deployment documentation
- **RELAYER_SECRET_KEY**: Stellar account private key (funded with XLM for fees)
- **BRIDLE_API_KEYS**: Run `python -m app.security new-key` to generate

## 2. Deploy

```bash
kubectl apply -f example-deployment.yaml
kubectl apply -f example-service.yaml
```

## 3. Verify

```bash
# Watch pod startup
kubectl get pods -l app=bridle-backend -w

# Once running, check readiness
kubectl get pods -o custom-columns=NAME:metadata.name,READY:status.conditions[?(@.type=="Ready")].status

# Test the endpoint
kubectl port-forward service/bridle-backend 8000:8000
curl http://localhost:8000/health
curl http://localhost:8000/ready
```

## 4. Scale (optional)

Uncomment the `HorizontalPodAutoscaler` section in `example-deployment.yaml` and reapply:

```bash
# Then Kubernetes scales automatically based on CPU/memory usage
kubectl autoscale deployment bridle-backend --min=1 --max=3
```

## Common tasks

### Update container image

```bash
docker build -t my-registry.com/bridle-backend:0.2.1 .
docker push my-registry.com/bridle-backend:0.2.1
kubectl set image deployment/bridle-backend \
  bridle-backend=my-registry.com/bridle-backend:0.2.1
```

### View logs

```bash
kubectl logs deployment/bridle-backend
kubectl logs deployment/bridle-backend -f  # Follow
```

### Check a failed readiness probe

```bash
kubectl describe pod <POD_NAME>
# Look for "Readiness probe failed" in the events

kubectl logs <POD_NAME>
# Check the error (typically: RPC misconfiguration, missing contract ID)
```

### Access the API

**From within the cluster:**
```bash
kubectl run -it --rm debug --image=alpine --restart=Never -- \
  wget -qO- http://bridle-backend:8000/health
```

**From outside (port-forward):**
```bash
kubectl port-forward service/bridle-backend 8000:8000
curl -H "X-API-Key: $(python -m app.security new-key | grep digest)" \
  http://localhost:8000/transactions
```

**With an ingress (production):**
```bash
curl -H "X-API-Key: <KEY>" https://bridle.example.com/transactions
```

### View resource usage

```bash
kubectl top pod -l app=bridle-backend
kubectl top node
```

## Common issues

| Issue | Solution |
|-------|----------|
| Pod stuck in `Pending` | Check node resources: `kubectl describe nodes` |
| Pod crash-looping | Check logs: `kubectl logs <POD_NAME>` |
| Readiness probe failing | Check /ready response: `kubectl port-forward` and curl |
| API key not working | Verify digest in Secret matches your key |
| Contract errors | Verify BRIDLE_CONTRACT_ID and NETWORK_PASSPHRASE match |

## See Also

- `example-deployment.yaml`: Full manifest with comments
- `example-service.yaml`: Service definition
- `README.md`: Detailed customization and troubleshooting
- `docs/DEPLOYMENT.md`: Backend configuration reference

