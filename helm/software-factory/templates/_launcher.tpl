{{- define "factory.launcher" -}}
- name: coordinator
  image: {{ .Values.reviewer.image | quote }}
  command: ["/bin/bash","-ec"]
  args:
    - |
      umask 077
      cd /tmp
      mkdir -p repo
      cd repo
      export FACTORY_SOURCE_REVISION="$(cat /bundle/revision)"
      tar -xzf /bundle/source.tar.gz
      git init -q
      git add app tests web
      git diff --cached --quiet || git -c user.email=local@localhost -c user.name=launcher commit -qm snapshot
      hash=$(sha256sum /bundle/requirements.txt | cut -d' ' -f1)
      export PYTHONPATH="/work/$hash"
      {{- with .Values.coordinator.canvasProfiles }}
      CANVAS_PROFILES={{ . | toJson | squote }} python - <<'PY' || echo 'Canvas profile setup failed' >&2
{{ $.Files.Get "files/profiles.py" | indent 6 }}
      PY
      {{- end }}
      unset OPENROUTER_API_KEY
      exec python -u factory/jira_events.py
  ports:
    - {name: jira-http, containerPort: 8081}
  readinessProbe:
    httpGet: {path: /health, port: jira-http}
  livenessProbe:
    httpGet: {path: /health, port: jira-http}
    initialDelaySeconds: 60
    failureThreshold: 6
  envFrom:
    - secretRef: {name: factory-jira-reporter}
    - secretRef: {name: openrouter-inference}
  env:
    - {name: FACTORY_ATTACHMENT_MAX_BYTES, value: {{ .Values.coordinator.attachmentMaxBytes | int | quote }}}
    - name: FACTORY_DATABASE_URL
      valueFrom:
        secretKeyRef: {name: factory-webhook, key: FACTORY_DATABASE_URL}
    - name: JIRA_WEBHOOK_SECRET
      valueFrom:
        secretKeyRef: {name: factory-webhook, key: JIRA_WEBHOOK_SECRET}
    - name: OPENHANDS_RUNTIME_API_KEY
      valueFrom:
        secretKeyRef: {name: openhands-runtime, key: SESSION_API_KEY}
    - {name: OPENHANDS_RUNTIME_URL, value: "http://openhands-runtime:8000"}
    - {name: HOME, value: /tmp}
    - {name: LITELLM_LOCAL_MODEL_COST_MAP, value: "True"}
    - {name: OPENHANDS_SUPPRESS_BANNER, value: "1"}
    - {name: FACTORY_APPROVER, value: {{ .Values.coordinator.approver | quote }}}
    - {name: FACTORY_ACTIVE, value: {{ .Values.coordinator.active | quote }}}
  resources:
    requests: {cpu: 200m, memory: 512Mi}
    limits: {cpu: "1", memory: 1250Mi}
  securityContext:
    allowPrivilegeEscalation: false
    readOnlyRootFilesystem: true
    capabilities: {drop: ["ALL"]}
  volumeMounts:
    - {name: work, mountPath: /work}
    - {name: bundle, mountPath: /bundle, readOnly: true}
    - {name: scratch, mountPath: /tmp}
{{- end }}
{{- define "factory.dependencies" -}}
- name: dependencies
  image: {{ .Values.reviewer.image | quote }}
  command: ["/bin/bash","-ec"]
  args:
    - |
      export HOME=/tmp
      hash=$(sha256sum /bundle/requirements.txt | cut -d' ' -f1)
      if [ ! -f "/work/$hash/ready" ]; then
        python -m pip install --no-cache-dir --disable-pip-version-check --only-binary=:all: --no-binary=func-timeout --retries 2 --upgrade --require-hashes --no-deps -q --target "/work/$hash" -r /bundle/requirements.txt
        touch "/work/$hash/ready"
      fi
  resources:
    requests: {cpu: 200m, memory: 512Mi}
    limits: {cpu: "1", memory: 1250Mi}
  securityContext:
    allowPrivilegeEscalation: false
    readOnlyRootFilesystem: true
    capabilities: {drop: ["ALL"]}
  volumeMounts:
    - {name: work, mountPath: /work}
    - {name: bundle, mountPath: /bundle, readOnly: true}
    - {name: scratch, mountPath: /tmp}
{{- end }}
