# Local WhatsApp signup and credential storage

`scripts/deploy-local.sh` bootstraps a separate persistent OpenBao when WhatsApp
signup is enabled (the default). This is **Rancher Desktop Kubernetes only**;
the script pins every Kubernetes/Helm operation to `rancher-desktop` and does not
change the current kube context. Do not point it at production.

## Message webhook routing

Signup subscribes the WABA with an explicit callback override derived from
`WEB_PUBLIC_BASE_URL`: `<public-base>/api/webhooks/whatsapp`. It uses the configured
`AGENT_META_WEBHOOK_VERIFICATION_TOKEN` to verify that destination. HTTPS is
required outside tests. Missing configuration fails instead of falling back to
the shared Meta app's default webhook (which may point at production).

This URL is separate from `/api/onboarding/whatsapp/callback`, the OAuth return
page. Successful signup retries reassert the message callback. Existing active
connections are **not** rerouted simply by changing an environment variable or
restarting: explicitly reconcile their WABA subscription with Meta after checking
the new destination. Never change the shared app-level production callback just
to test locally.

Overrides apply to the entire WABA, including all its numbers—not one local
tenant. Do not share a WABA across local and production environments. Meta documents
this override for `messages` notifications; do not assume it also reroutes history,
human-message echoes or other app-level event subscriptions. Use a separate Meta
test app when those events need complete isolation.

## Diagnosing a failed Meta return

For coexistence, Meta confirms registration through `is_on_biz_app=true` and
`platform_type=CLOUD_API`. A separate `code_verification_status=VERIFIED` is not
required for that combination; other numbers still require it. Token permissions,
WABA grants, phone membership and the configured signup mode remain enforced.
See [Meta's coexistence status check](https://developers.facebook.com/documentation/business-messaging/whatsapp/embedded-signup/onboarding-business-app-users).

The callback page redirects back to onboarding, but sanitized failure diagnostics
remain in the application logs. No global DEBUG setting is necessary:

```bash
kubectl --context rancher-desktop -n customer-service logs \
  deployment/cs-local-customer-service-app --since=10m | grep 'WhatsApp.*failed'
```

`WhatsApp redirect completion failed` records the application error code.
`WhatsApp Meta request failed` records the operation, HTTP status, numeric Meta
error/subcode and Meta trace ID (when supplied). Provider messages, exception
text, callback URLs, codes, tokens, cookies and session IDs are excluded. Do not
enable HTTP payload logging or paste callback request bodies into tickets.

## First setup

WhatsApp signup attempts expire after 30 minutes. For longer Meta setup flows,
set `AGENT_ONBOARDING_WHATSAPP_ATTEMPT_TTL_MINUTES=60` when running
`scripts/deploy-local.sh` (allowed range: 1–120 minutes). The Helm equivalent is
`onboarding.whatsappAttemptTtlMinutes`. This affects new attempts only, not
email-verification codes or existing signup attempts. Meta's authorization code
has its own lifetime; increasing our timeout does not extend it. Expired or used
callbacks must be restarted from onboarding, retaining the verified browser and
saved form. Never paste callback URLs into logs or tickets: they contain codes.

Start Rancher Desktop with Kubernetes/containerd enabled. Install `kubectl`,
`helm`, `nerdctl`, `uv` and `openssl`. Keep the existing local PostgreSQL, API-key
and application setup used by `deploy-local.sh`.

Create an ignored `local-docs/local-meta.env` file containing your **development**
Meta configuration (not production vault credentials):

```dotenv
AGENT_META_APP_ID=your-development-app-id
AGENT_META_SIGNUP_CONFIGURATION_ID=your-signup-configuration-id
AGENT_META_APP_SECRET=your-development-app-secret
AGENT_META_WEBHOOK_VERIFICATION_TOKEN=your-random-local-verification-token
```

Protect the file and create a dedicated local Secret, keeping it separate from
any existing `app-configs` keys:

```bash
chmod 600 local-docs/local-meta.env
kubectl --context rancher-desktop create namespace customer-service \
  --dry-run=client -o yaml | kubectl --context rancher-desktop apply -f -
kubectl --context rancher-desktop -n customer-service create secret generic local-meta-configs \
  --from-env-file=local-docs/local-meta.env --dry-run=client -o yaml \
  | kubectl --context rancher-desktop apply -f -

LOCAL_META_CONFIG_SECRET=local-meta-configs \
WEB_PUBLIC_BASE_URL=https://your-tunnel.ngrok-free.app \
  bash scripts/deploy-local.sh
```

Alternatively put all four keys in the local `app-configs` Secret and omit
`LOCAL_META_CONFIG_SECRET`. The bootstrap checks non-empty key names without
printing values. It does not decrypt SOPS, copy production secrets, or create a
Meta app. Real Meta permissions, allowed domains and HTTPS webhook/tunnel setup
must still be configured. Point the tunnel to the local web service; the webhook
path is `/api/webhooks/whatsapp`. The same public URL must be used by the browser.

## What happens

- The pinned official OpenBao chart runs one replica in `openbao-local`, with
  a 1-GiB local-path PVC, private ClusterIP services and verified TLS.
- Bootstrap generates a **new local** static seal key and self-signed TLS
  certificate. No production peers, fil.one credentials, backups, cert-manager
  or monitoring CRDs are used. The development vault has no NetworkPolicy;
  authentication/policies protect access within this trusted local cluster.
- It initializes once and configures KV v2 plus Kubernetes authentication. A
  role bound to the exact local app namespace and service account grants only
  the WhatsApp credential prefix. The application receives a projected JWT and
  the public CA, never the root token or seal key.
- Completing signup writes the access token and registration PIN directly to
  `tenant-credentials/whatsapp/<connection-id>` in **local OpenBao**. PostgreSQL
  stores only a reference. No tenant Kubernetes Secret is created.
- Repeat deploys reuse the key, certificate, initialization and persistent data.
  Restarts auto-unseal. Missing/mismatched recovery files stop bootstrap instead
  of silently replacing keys or deleting data.

Local recovery files are owner-only under
`local-docs/openbao-local/rancher-desktop/` (ignored by Git). Unlike production,
the development bootstrap root token is retained there for repeat configuration;
never share that directory or mount it into application pods. Protect it along
with the local database if you need to preserve development connections. TLS
certificates expire after one year; bootstrap refuses expired certificates.
This local setup is not a production security or backup configuration.

You can bootstrap without rebuilding app images:

```bash
uv run python scripts/bootstrap-local-openbao.py \
  --context rancher-desktop --namespace customer-service \
  --service-account cs-local-customer-service-app \
  --role customer-service-cs-local --meta-secret local-meta-configs
```

For development without WhatsApp:

```bash
AGENT_ONBOARDING_WHATSAPP_ENABLED=false bash scripts/deploy-local.sh
```

This skips vault bootstrap and explicitly disables the feature; it does **not**
delete an existing vault or credentials. Add
`AGENT_ONBOARDING_TELEGRAM_ENABLED=true` if you want the legacy setup screens.

Browser QA still uses mocked Meta/OpenBao endpoints. Do not use its dummy
configuration or `AGENT_DEPLOYMENT_ENVIRONMENT=test` for real customer signup.

## Messages without a customer phone number

WhatsApp can omit `from` and supply `from_user_id` (a business-scoped user ID,
or BSUID). The receiver accepts that identifier, including the country prefix,
and sends replies using Meta's `recipient` field. Phone-number replies continue
using `to`. Contact names, archived media and human-reply pauses also support
BSUIDs. Invalid sender identifiers produce a sanitized warning without message
content or identifiers.

Identifiers remain scoped to their tenant. When a phone number is present it
remains the conversation key; this change does not merge previously separate
phone-number and BSUID conversations or backfill dropped webhooks.

See [Meta's BSUID documentation](https://developers.facebook.com/documentation/business-messaging/whatsapp/business-scoped-user-ids).

## Resuming in another browser

The session ID in a resume link identifies a draft; it does not authorize WhatsApp
or Drive access. If the `onboarding-<session-id>` cookie is missing or expired,
the WhatsApp screen offers **Verify this browser**. Request a code, enter it in
the same browser, then continue from the saved step. The email goes only to the
session's existing account address. Account verification and the draft are not reset.

Recovery uses separate HMAC-hashed codes, a Strict/HttpOnly challenge cookie,
a ten-minute expiry, five attempts, and a 60-second resend cooldown. Resending
invalidates the earlier challenge. Successful recovery replaces the session's
authorized-browser token, so the previously authorized browser must reverify
before further protected operations. Cookies are Secure when the public URL is HTTPS.

## Business prefill and public fallback page

Both Meta launch paths prefill the saved organization's name (Meta's 75-character
limit), verified administrator account email and website. The business-profile
email is not used; an unverified administrator email is omitted.
Country is omitted because the current profile has only free-text location fields.
Website selection is: organization website, first valid saved social/contact URL,
then `<WEB_PUBLIC_BASE_URL>/business/<reserved-slug>`. Meta applies this information
when the customer creates a new business portfolio; an existing portfolio retains
its own details. Customers can edit the prefilled information.

A fallback slug is reserved per verified onboarding session and stays stable across
retries and organization renames. It is an organization-page identifier, not the
later tenant slug. The public page shows the supplied name and summary as escaped
text, without account email, credentials or session identifiers. Unknown or disabled
slugs return 404. Do not put confidential information in the business summary.

Successful WhatsApp provisioning atomically enqueues `public_business_short_link`
in PgQueuer. The worker reads credentials from OpenBao, lists QR-code short links
for that connection's phone-number ID, and creates one if no valid link exists.
This is an API-managed link; it is not guaranteed to equal the Business App's
previous short link. The worker retries transient failures through PgQueuer and
holds exhausted jobs. The interim page remains available on failures. Requeue a
held job with `Queries.requeue_jobs([queue_id])`; its ID is stored in
`public_business_pages.queue_id`. Already stored links are not recreated on retries.
The public route redirects with HTTP 302 and no-store only while the associated
connection is active. Destinations are restricted to WhatsApp hosts, never supplied
by URL query parameters. Set `public_business_pages.disabled=true` to withdraw a page.

### App/proxy routing

The page is served by the application and proxied at `/business/` by the Helm web
container and Vite. Its public origin comes from `WEB_PUBLIC_BASE_URL`, so production
uses `https://css.ristoh.co.ke/business/<slug>` and local/ngrok deployments use their
own public origin. No changes to the main Sites website are required.

The Meta business portfolio retains this stable URL. The documented Business update
API does not expose a writable website parameter; no unsupported portfolio mutation
is attempted. Once the short link is stored, the app URL redirects to it. This is
separate from the WhatsApp phone profile's websites field.

Verify a reserved URL returns 200 before signup, 302 after successful provisioning
and link retrieval, and 404 for an unknown slug. Meta's acceptance requires a real
signup check; automated tests do not establish website-review acceptance.

### Human takeover state

A live WhatsApp Business app reply is stored as an `AGENT` message. When
`pause_on_human_reply` is enabled, `whatsapp_paused_chats` stores the pause as a
row keyed by `(connection_id, chat_id)`. The same transaction sets the matching
WhatsApp conversation to `HUMAN_ACTIVE` and records its previous state in
`conversation_state_events`. Duplicate echoes do not duplicate the transition.
Pauses staged before tenant provisioning are applied when those messages are
attached to the tenant. Historical messages alone do not initiate a takeover.
There is no automatic resume. Previously paused conversations are reconciled on
the next coexistence import for their connection; this change does not perform
a database-wide backfill.

### Bot reply prefix

Automated WhatsApp replies start with `🤖 Ristoh AI:` followed by a newline.
The explicit `tenants.bot_response_prefix` column stores the tenant override;
startup adds it idempotently for existing databases. Prefixes must be non-empty,
single-line text of at most 80 characters. Formatting happens only when sending:
stored answers, issue processing, imported messages and human replies are unchanged.

For an operator-managed change:

```sql
UPDATE tenants
SET bot_response_prefix = '🤖 Your organization AI:', updated_at = now()
WHERE tenant_id = '<tenant-id>';
```

A direct SQL update does not invalidate cached tenant configuration. With Redis,
wait for the configured tenant-cache TTL or invalidate that tenant's cache entry;
with the in-process memory cache, restart the application. The future authenticated
dashboard settings API must update this column and refresh/invalidate the tenant
cache. No dashboard or new public settings endpoint is added by this change.
