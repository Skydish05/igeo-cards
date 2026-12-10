# Gemini API: billing and the production key

How Gemini is paid for and locked down, done by hand in the browser (December 2026). The app's own limits (500 Gemini requests per Seoul day across everyone, the kill switch) are in docs/ARCHITECTURE.md, section 5; this page is Google's side.

## What is set up

| Setting | Value | Why |
| --- | --- | --- |
| Project | AI Studio's "Default Gemini Project", Tier 1 (paid) | On the paid tier Google doesn't use prompts and responses to improve its products, which matters once the vision fallback sends users' photos. It also lifts the free tier's rate limits. |
| Payment | **Prepaid** credit (₩8,000 bought), **auto-reload off** | The hardest cap available: Gemini can't spend more than the balance. At ₩0 requests fail and the card isn't charged. Credit expires a year after purchase. |
| Account cap | Tier 1's $250 per month, set by Google | A last line if auto-reload is ever turned on. |
| Production key | One key in that project, used only by the server (Parameter Store `/igeo-cards/GEMINI_API_KEY`) | |
| Key: API restriction | Gemini API only (`generativelanguage.googleapis.com`) | A leaked key can't be used for any other Google API. |
| Key: application restriction | IP address `3.37.27.247` (the server's Elastic IP) | A leaked key is refused from anywhere else. |
| Key: service account | Bound to the project's AI Studio service account (AI Studio creates keys this way) | Google is phasing out unbound, unrestricted standard keys. |
| Laptop key | A separate key, not IP-restricted (a home address changes) | Revoking or rotating one never breaks the other. |

## Steps, for next time

1. **Billing:** AI Studio → Billing → set up billing on the project. The embedded sign-up form, and the Cloud console's free-trial form, refused to continue on a South Korea account (the Continue button stayed blocked with the terms box ticked); **buying prepaid credit in AI Studio's Billing page worked**. Leave auto-reload off.
2. **Key:** AI Studio → API Keys → Create API key in the billed project.
3. **Restrict it** (AI Studio has no restriction settings): Google Cloud console → APIs & Services → Credentials, with the project selected → the key →
   - API restrictions: **Gemini API** (the console's current name for the Generative Language API)
   - Application restrictions: **IP addresses**, add the Elastic IP (`terraform -chdir=infra/terraform output -raw public_ip`)
   - Save. It can take a few minutes to apply.
4. **Store it** for the server (hidden prompt; never in the chat, the repo or shell history):
   ```bash
   read -rsp 'Prod Gemini key: ' k && echo && aws ssm put-parameter --profile igeo --name /igeo-cards/GEMINI_API_KEY --type SecureString --overwrite --value="$k" > /dev/null && unset k
   ```
   The server reads it on the next deploy (`deploy.sh` rewrites the env file).
5. **Check from the server** that the key is accepted without spending tokens: a `GET https://generativelanguage.googleapis.com/v1beta/models/<model>` with the key in the `x-goog-api-key` header, run through SSM, should return 200.

## If the Elastic IP ever changes

A new EIP (for example after rebuilding the server with `terraform apply`) makes every Gemini call fail with 403 until the key's IP restriction is updated to the new address.
