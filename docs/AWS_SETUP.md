# AWS setup by hand (phase 2)

These are the one-time steps of the phase 2 item "AWS by hand: root MFA, admin user, Terraform state bucket, domain". You do them yourself: they involve your passwords, MFA devices and a purchase. Everything after this point is Terraform.

Never paste a password, MFA code, recovery code or access key into a chat, an issue or this repo. Nothing in this checklist needs one to be shared.

AWS facts below were checked on 2026-12-10 against the pages listed under [Sources](#sources).

## 0. Install the tools on your laptop

You need AWS CLI v2 **2.32.0 or newer** (for `aws login`) and a current Terraform (S3 state locking without DynamoDB needs 1.10 or newer). For Ubuntu on x86_64, as on the dev laptop:

```bash
curl -fsSL https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip -o /tmp/awscliv2.zip && unzip -q -o /tmp/awscliv2.zip -d /tmp && sudo /tmp/aws/install --update
```

```bash
wget -O - https://apt.releases.hashicorp.com/gpg | sudo gpg --dearmor -o /usr/share/keyrings/hashicorp-archive-keyring.gpg
```

```bash
echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/hashicorp-archive-keyring.gpg] https://apt.releases.hashicorp.com $(. /etc/os-release && echo "$UBUNTU_CODENAME") main" | sudo tee /etc/apt/sources.list.d/hashicorp.list
```

```bash
sudo apt update && sudo apt install terraform
```

- [ ] `aws --version` shows 2.32.0 or newer
- [ ] `terraform version` shows 1.10 or newer

## 1. Account and plan

If you don't have an account yet, sign up at aws.amazon.com. Accounts opened since July 15, 2025 choose a **Free plan** or a **Paid plan**:

- The Free plan never charges you. It ends after 6 months or when the credits are used up, whichever comes first. Then the account closes, and AWS deletes it and everything in it 90 days later unless you upgrade.
- Upgrading to Paid is one-way. Leftover credits carry over and pay the first bills.
- The Free plan can't use AWS Organizations or IAM Identity Center. Joining an organization upgrades the account automatically.

**Recommendation:** start on the Free plan, and upgrade before the 6 months run out, because the app has to stay up for interviews after testing ends. Upgrade sooner if a step here or in Terraform is refused because of the plan.

An account opened before July 15, 2025 has the older free tier and is already pay-as-you-go. Everything below works the same.

- [ ] Note which one you have: Free plan, Paid plan, or older account. It answers open question 2 in `ARCHITECTURE.md`, and it decides how urgent the budget alert in the Terraform item is.

**Region: Asia Pacific (Sydney) ap-southeast-2.** The Free plan account is limited to the one region AWS assigned it, and this account got Sydney. Opening Seoul shows "Asia Pacific (Seoul) region unavailable" until the plan is upgraded and "advanced features" are activated. We decided (2026-12-10) to stay on the Free plan and build in Sydney rather than upgrade early. Moving regions later means rebuilding and migrating the data, so plan on staying in Sydney after the upgrade too.

The console stays in the region you used last. If it shows another one, open https://ap-southeast-2.console.aws.amazon.com/console/home?region=ap-southeast-2. IAM and domain registration are global and ignore the region; S3 and everything Terraform creates do not.

## 2. Secure the root user

Sign in as the root user (the email address the account was opened with).

- [ ] **MFA:** account menu (top right) → **Security credentials** → **Multi-factor authentication** → **Assign MFA device**. A passkey/security key or an authenticator app both work. Register a second device if you have one: losing the only one locks you out of root.
- [ ] On the same page, **Access keys** is empty. The root user should never have access keys; delete any that exist.
- [ ] **Billing access for IAM:** account menu → **Account** → **IAM user and role access to Billing information** → **Edit** → **Activate IAM Access**. Without it, the admin user from step 3 can't see credits or bills, and you'd need root for that.

After this step, use root only for tasks that need root (closing the account, changing the root email, the setting above).

## 3. Admin user (IAM user with MFA)

`docs/PLAN.md` said "IAM Identity Center". That doesn't fit this account. Giving an Identity Center user access to an AWS account needs an organization instance, which needs AWS Organizations, which the Free plan doesn't allow (joining upgrades the account). An account-only Identity Center instance can't grant AWS account access at all.

An IAM user gives the same safety for one person: MFA on every console sign-in, and `aws login` gives the CLI credentials that expire, so no long-lived access key exists anywhere.

In the IAM console:

- [ ] **User groups** → **Create group** `admins`, with the AWS managed policies `AdministratorAccess` and `SignInLocalDevelopmentAccess` (the second one allows `aws login`).
- [ ] **Users** → **Create user** `admin`. Tick **Provide user access to the AWS Management Console** and choose an IAM user (not Identity Center). Set a strong password from your password manager. Add the user to `admins`.
- [ ] Bookmark the **console sign-in URL** shown at the end (`https://<account-id>.signin.aws.amazon.com/console`).
- [ ] Sign out of root and sign in at that URL as `admin`.
- [ ] **Users** → `admin` → **Security credentials** → **Assign MFA device**.
- [ ] Do **not** create access keys for `admin`.

## 4. Sign in from the CLI

```bash
aws configure set region ap-southeast-2
```

```bash
aws login
```

`aws login` opens the browser; sign in as `admin` with MFA. The session lasts up to 12 hours; run `aws login` again when it expires, and `aws logout` to end it early.

```bash
aws sts get-caller-identity
```

- [ ] The `Arn` ends in `:user/admin`, not `:root`.

If Terraform doesn't pick up this session in the next item, `eval "$(aws configure export-credentials --format env)"` puts the same short-lived credentials into the current shell. That gets checked in the Terraform item.

## 5. Terraform state bucket

Terraform keeps its state (what it created, with IDs) in this bucket. It's made by hand because Terraform can't store its state in a bucket it hasn't created yet.

```bash
STATE_BUCKET="igeo-cards-tfstate-$(openssl rand -hex 4)"
```

```bash
aws s3api create-bucket --bucket "$STATE_BUCKET" --region ap-southeast-2 --create-bucket-configuration LocationConstraint=ap-southeast-2
```

```bash
aws s3api put-bucket-versioning --bucket "$STATE_BUCKET" --versioning-configuration Status=Enabled
```

```bash
aws s3api get-public-access-block --bucket "$STATE_BUCKET" && aws s3api get-bucket-encryption --bucket "$STATE_BUCKET" && echo "$STATE_BUCKET"
```

- [ ] `BlockPublicAcls`, `IgnorePublicAcls`, `BlockPublicPolicy` and `RestrictPublicBuckets` are all `true`, and `SSEAlgorithm` is `AES256`. New buckets have both by default; this only confirms it.
- [ ] Note the bucket name. It isn't a secret: it goes in `infra/terraform/` as the backend config.

Why these settings:

- **Random suffix:** bucket names are global across all AWS accounts, so a plain `igeo-cards-tfstate` may be taken.
- **Versioning:** HashiCorp recommends it. A bad apply or a deleted state file can be rolled back to an earlier version.
- **No DynamoDB table:** the backend's `use_lockfile = true` locks with a `.tflock` file next to the state. The DynamoDB lock option is deprecated.

## 6. Domain

The live site needs a domain: the HTTPS certificate is issued for a name, and Google sign-in (phase 4) only accepts redirect URLs on a real domain, not an IP address.

- [ ] Pick a short name that's easy to type on a phone. Compare the **renewal** price, not only the first-year price. `.com` is the safe default.

Then one of:

- **Route 53 (simplest):** Route 53 → **Registered domains** → **Register domains**. It creates the DNS hosted zone for you.
  - Keep **privacy protection** on, so WHOIS doesn't show your name and address.
  - Keep **auto-renew** on.
  - Click the verification link in the email AWS sends, or the domain is suspended.
  - The AWS page on Free-plan services lists Route 53 but doesn't say whether domain registration is included. If the purchase is refused, that's why: upgrade, or use another registrar.
- **Another registrar:** just buy the domain. The Terraform item then creates the Route 53 hosted zone, and you set the registrar's name servers to the four it lists.

- [ ] Don't create DNS records yet: the first-deploy item points the domain at the server.

## 7. Done: what to tell Claude

None of these are secrets:

- [ ] Free plan, Paid plan, or older account
- [ ] The state bucket name
- [ ] The domain, and whether it's registered in Route 53 or elsewhere
- [ ] That `aws sts get-caller-identity` shows `user/admin`

Next is the Terraform item, which creates the budget alert first.

## Sources

- [Choosing an AWS Free Tier plan](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html): plan length, account closing, joining Organizations upgrades
- [Upgrade your account](https://docs.aws.amazon.com/accounts/latest/reference/upgrade-account.html): one-way upgrade, credits carry over
- [Services on the Free plan](https://docs.aws.amazon.com/accounts/latest/reference/supported-services-sign-up-new.html): IAM Identity Center and Organizations not supported
- [IAM Identity Center account instances](https://docs.aws.amazon.com/singlesignon/latest/userguide/account-instances-identity-center.html): no permission sets, so no AWS account access
- [Sign in through the AWS CLI](https://docs.aws.amazon.com/signin/latest/userguide/command-line-sign-in.html): `aws login`, CLI 2.32.0, `SignInLocalDevelopmentAccess`, 12-hour sessions
- [Terraform S3 backend](https://developer.hashicorp.com/terraform/language/backend/s3): `use_lockfile`, versioning recommended, DynamoDB locking deprecated
