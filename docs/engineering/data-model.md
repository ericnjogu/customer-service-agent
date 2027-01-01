# Onboarding evidence

Start with app/onboarding_sessions.py and app/adapters/postgres.py.
onboarding_sessions.admin_email and username_email_verified establish
account verification. submitted_job_id links to onboarding_jobs.job_id.
Require status = 'succeeded' and use that job's tenant_id. Check the same
tenant and normalized email against tenant_memberships and its current role.
Verify record retention before relying on old sessions for authentication.

app/onboarding_jobs.py saves the owner before finishing provisioning.
app/whatsapp_connections.py activates WhatsApp and updates the job.
The Telegram branch marks the job succeeded after webhook setup.
Neither an owner row nor a missing error proves successful provisioning.
