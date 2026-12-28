# Product and business rules

Ristoh CSS helps organizations answer customer questions from their own information.
A tenant is an organization. Its administrator configures the assistant. A customer
is the person messaging that organization. An agent in a customer conversation
is human support. A factory agent is a software development worker.

A verified account email is required. A website and social profiles are optional.
Without a website, collect a manual summary. With a website, establish ownership
before research. Verification of an account is separate from permission to manage
a provisioned tenant. See app/onboarding_sessions.py and app/onboarding_jobs.py.

Answer from tenant evidence. Runtime website search is limited to configured
sites. With no eligible site, skip search. Previous bot replies are not independent
evidence. Imported WhatsApp history does not generate replies. A human echo pauses
only the affected chat by default. See docs/whatsapp-coexistence.md.

## SCRUM-1 — confirmed requirements, pending implementation

Support Gmail and Google Workspace. Match the verified Google address to the
verified onboarding administrator address using the existing email normalization.
A shared domain is insufficient. Require current administrator authorization.
Desktop navigation uses a left sidebar. Mobile uses full-screen nested accordions.
The attached video needs visual verification. JWT and Zitadel were suggestions.
The tenant picker and a separate platform administrator role remain proposals.
