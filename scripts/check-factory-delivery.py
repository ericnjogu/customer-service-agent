"""Check rendered GitOps workloads and quota without accessing a cluster."""

import base64
import io
import subprocess
import tarfile
from pathlib import Path

import yaml


def quantity(value):
    """Normalize chart CPU and memory values to millicores and MiB for quota checks."""
    text = str(value)
    if text.endswith("Mi"):
        return int(text[:-2])
    if text.endswith("Gi"):
        return int(text[:-2]) * 1024
    if text.endswith("m"):
        return int(text[:-1])
    return int(text) * 1000


root = Path("gitops/production")
app = yaml.safe_load((root / "software-factory.yaml").read_text())
source = app["spec"]["source"]
chart = Path(source["path"])
quota = next(
    doc["spec"]["hard"]
    for doc in yaml.safe_load_all((root / "software-factory-namespace.yaml").read_text())
    if doc["kind"] == "ResourceQuota"
)
cmd = ["helm", "template", "software-factory", str(chart)]
for filename in source["helm"]["valueFiles"]:
    cmd.extend(["-f", str(chart / filename)])

for cluster_ui in (False, True):
    overrides = [] if cluster_ui else ["--set", "ui.enabled=false,reviewer.cpuLimit=1"]
    manifests = list(yaml.safe_load_all(subprocess.check_output(cmd + overrides)))
    deployments = {
        doc["metadata"]["name"]: doc["spec"] for doc in manifests if doc["kind"] == "Deployment"
    }
    expected = {"codex-reviewer", "openhands-runtime"}
    if cluster_ui:
        expected.add("openhands-ui")
        ui = deployments["openhands-ui"]["template"]["spec"]
        assert "-factory-ui@sha256:" in ui["containers"][0]["image"]
    (ingress,) = [doc["spec"] for doc in manifests if doc["kind"] == "Ingress"]
    (rule,) = ingress["rules"]
    assert rule["host"] == "factory.ristoh.co.ke" == ingress["tls"][0]["hosts"][0]
    assert rule["http"]["paths"] == [
        {
            "path": "/webhooks/jira",
            "pathType": "Exact",
            "backend": {"service": {"name": "factory-webhook", "port": {"number": 8081}}},
        }
    ]
    service = next(
        doc["spec"]
        for doc in manifests
        if doc["kind"] == "Service" and doc["metadata"]["name"] == "factory-webhook"
    )
    assert service["selector"] == {"app": "codex-reviewer"}
    assert service["ports"] == [{"port": 8081, "targetPort": "jira-http"}]
    assert deployments.keys() == expected
    pod = deployments["codex-reviewer"]["template"]["spec"]
    assert {c["name"] for c in pod["containers"]} == {"coordinator", "reviewer"}
    bundle = next(doc for doc in manifests if doc["kind"] == "ConfigMap")
    assert any(
        v.get("configMap", {}).get("name") == bundle["metadata"]["name"] for v in pod["volumes"]
    )
    archive = base64.b64decode(bundle["binaryData"]["source.tar.gz"])
    with tarfile.open(fileobj=io.BytesIO(archive)) as files:
        assert {
            "factory/jira_events.py",
            "factory/launcher.py",
            "factory/stages.json",
            "AGENTS.md",
        } <= set(files.getnames())
    for key in ("requests.cpu", "requests.memory", "limits.cpu", "limits.memory"):
        scope, resource = key.split(".")
        total = 0
        for deployment in deployments.values():
            spec = deployment["template"]["spec"]
            assert deployment["strategy"]["type"] == "Recreate"
            regular = sum(quantity(c["resources"][scope][resource]) for c in spec["containers"])
            init = [
                quantity(c["resources"][scope][resource]) for c in spec.get("initContainers", [])
            ]
            total += deployment["replicas"] * max([regular, *init])
        print(f"cluster_ui={cluster_ui} {key} {total}/{quantity(quota[key])}")
        assert total <= quantity(quota[key])
