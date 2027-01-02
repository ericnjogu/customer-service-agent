"""Check rendered GitOps workloads and quota without accessing a cluster."""

import base64
import io
import json
import subprocess
import sys
import tarfile
from importlib.metadata import version
from pathlib import Path

import yaml
from packaging.version import Version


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
server = yaml.safe_load((chart / "Chart.yaml").read_text())["appVersion"]
for package in ("openhands-sdk", "openhands-tools"):
    assert version(package) == server, f"{package} must match Agent Server {server}"
if len(sys.argv) > 1:
    defaults = json.loads(Path(sys.argv[1]).read_text())
    minimum = defaults["compatibility"]["minimumAgentServer"]
    assert Version(server) >= Version(minimum), (
        f"Canvas requires Agent Server >= {minimum}, chart specifies {server}"
    )
    print(f"Agent Server {server} meets Canvas minimum {minimum}")

quota = next(
    doc["spec"]["hard"]
    for doc in yaml.safe_load_all((root / "software-factory-namespace.yaml").read_text())
    if doc["kind"] == "ResourceQuota"
)
cmd = ["helm", "template", "software-factory", str(chart)]
for filename in source["helm"]["valueFiles"]:
    cmd.extend(["-f", str(chart / filename)])

for cluster_ui in (False, True):
    overrides = (
        []
        if cluster_ui
        else ["--set", "ui.enabled=false,automation.enabled=false,reviewer.cpuLimit=1"]
    )
    manifests = list(yaml.safe_load_all(subprocess.check_output(cmd + overrides)))
    deployments = {
        doc["metadata"]["name"]: doc["spec"] for doc in manifests if doc["kind"] == "Deployment"
    }
    runtime = deployments["openhands-runtime"]["template"]["spec"]["containers"][0]
    assert runtime["image"].startswith(f"ghcr.io/openhands/agent-server:{server}-python@sha256:")
    runtime_spec = deployments["openhands-runtime"]["template"]["spec"]
    assert runtime_spec["initContainers"][0]["name"] == "reader-checkout"
    assert runtime["args"][-4:-2] == ["--extra-python-path", "/factory-source/plugin"]
    assert runtime["args"][-2:] == ["--import-modules", "repository_tool"]
    assert {"name": "source", "readOnly": True, "mountPath": "/factory-source"} in runtime[
        "volumeMounts"
    ]
    assert all(mount["name"] != "bundle" for mount in runtime["volumeMounts"])
    expected = {"codex-reviewer", "openhands-runtime"}
    if cluster_ui:
        expected.update(("openhands-ui", "openhands-automation"))
        pilot = deployments["openhands-automation"]["template"]["spec"]
        assert pilot["automountServiceAccountToken"] is False
        automation, gateway = pilot["containers"]
        assert "-factory-automation@sha256:" in automation["image"]
        assert "location /api/automation/" in gateway["args"][0]
        assert "location / { return 404; }" in gateway["args"][0]
        assert all(mount["name"] != "data" for mount in gateway["volumeMounts"])
        env = {item["name"]: item for item in automation["env"]}
        assert env["AUTOMATION_DB_NAME"]["value"] == "openhands_automation"
        assert env["AUTOMATION_DB_USER"]["value"] == "openhands_automation_runner"
        assert env["AUTOMATION_DB_SSL_MODE"]["value"] == "require"
        for name in ("AUTOMATION_DB_PASS", "AUTOMATION_KV_SECRET"):
            assert env[name]["valueFrom"]["secretKeyRef"] == {
                "name": "openhands-automation",
                "key": name,
            }
        for name in ("AUTOMATION_LOCAL_API_KEY", "AUTOMATION_AGENT_SERVER_API_KEY"):
            assert env[name]["valueFrom"]["secretKeyRef"]["key"] == "SESSION_API_KEY"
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
    coordinator = next(c for c in pod["containers"] if c["name"] == "coordinator")
    assert any(
        item["name"] == "FACTORY_ATTACHMENT_MAX_BYTES" and int(item["value"]) > 0
        for item in coordinator["env"]
    )
    bundle = next(doc for doc in manifests if doc["kind"] == "ConfigMap")
    assert any(
        v.get("configMap", {}).get("name") == bundle["metadata"]["name"] for v in pod["volumes"]
    )
    archive = base64.b64decode(bundle["binaryData"]["source.tar.gz"])
    with tarfile.open(fileobj=io.BytesIO(archive)) as files:
        assert not any(name.startswith("factory/automation/") for name in files.getnames())
        assert {
            "factory/jira_events.py",
            "factory/launcher.py",
            "factory/adviser.py",
            "factory/attachment_pages.py",
            "factory/repository_tool.py",
            "factory/reader_workspace.py",
            "factory/issue_context.py",
            "factory/media_extract.py",
            "factory/stage_context.py",
            "docs/engineering/authentication.md",
            "docs/engineering/data-model.md",
            "docs/engineering/security.md",
            "docs/engineering/infrastructure.md",
            "docs/engineering/ui-conventions.md",
            "factory/stages.json",
            "AGENTS.md",
        } <= set(files.getnames())
    assert len(deployments) <= int(quota["pods"])
    storage = sum(
        quantity(doc["spec"]["resources"]["requests"]["storage"])
        for doc in manifests
        if doc["kind"] == "PersistentVolumeClaim"
    )
    assert storage <= quantity(quota["requests.storage"])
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
