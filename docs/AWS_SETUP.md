# AWS setup by hand (phase 2)

These are the one-time steps of the phase 2 item "AWS by hand: Builder ID and root MFA, Paid plan and organization, Seoul in the region SCP, CLI sign-in, Terraform state bucket, domain". You do them yourself: they involve your sign-in, MFA devices and a purchase. Everything after this point is Terraform. The checklist records what was actually done for this project's account, in order.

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

- [x] `aws --version` shows 2.32.0 or newer
- [x] `terraform version` shows 1.10 or newer

## 1. What the account looks like

The account was opened with AWS's **new sign-up experience** (Projects, Team and Settings at settings.aws.com). An **AWS Builder ID** owns it; project accounts have no root user. On 2026-12-10 it was upgraded and turned into an **AWS Organization** (steps 3 and 4), so it now holds:

| Account | What it's for |
| --- | --- |
| **igeo-cards-team Management Account** | Billing and organization settings (policies). Has a root user. Never build here. |
| **Igeo Cards** | Everything this project creates: S3, EC2, ECR, Route 53, IAM roles. |
| First Principles | An earlier project. Unused. |
| igeo-cards-team Identity Delegated Admin | Created and managed by AWS. Leave it alone. |

Day to day you sign in with the Builder ID, which opens each account through its `AccountFullAccessRole`. There are no IAM users and no access keys.

**Region: Asia Pacific (Seoul) ap-northeast-2**, because the testers are in Korea (`ARCHITECTURE.md`, open question 2). The org's region policy also allows `us-east-1`, which AWS uses for global services such as Organizations, Route 53 domains and Route 53 health-check alarms.

## 2. Secure your Builder ID

The Builder ID opens every account, so it gets MFA first.

- [x] https://settings.aws.com → the menu next to your name (bottom left) → **Manage security and sign-in**, or https://profile.aws.amazon.com → **Security** → **Register device**. A passkey or an authenticator app; a second device if you have one.
- [x] If you signed up with Google, GitHub or Apple, turn on 2-step verification there as well: that login opens the AWS account too. Not applicable here: this Builder ID signs in with email and password, which the MFA above covers.

## 3. Upgrade to the Paid plan

The Free plan can't register domains and closes the account after 6 months. **Upgrading is one-way.**

- [x] settings.aws.com → **Billing** → **Upgrade** → **Get started** → add a payment method → **Upgrade account**.
- [x] Check whether the Free plan's remaining credits carried over. They did (2026-12-10). Since the activation in step 4, they sit with the management account, which pays for the whole organization, so the Credits page in Igeo Cards shows $0. Domain registration is never paid from credits.

## 4. Activate advanced features and allow Seoul

A new-experience project is locked to the one region AWS assigned it (here Sydney), even on the Paid plan. Other regions need **advanced features**, which **can't be undone**: they create an AWS Organization with a management account, make each project a member account, and **remove project spend limits** (so the Terraform item's budget alert is the only cost guard).

- [x] settings.aws.com → **Projects** → **Actions** → **Explore advanced features**. Team name `igeo-cards-team`; a management-account email you control (a Gmail `+alias` works); verify it; complete activation.
- [x] **Root MFA on the management account.** This account has a real root user. In a private window: https://signin.aws.amazon.com/console → **Root user** → the management email (**Forgot password?** if you have none yet). Then account menu → **Security credentials** → **Assign MFA device**: a passkey, plus an authenticator app as a backup. Check that **Access keys** is empty. AWS makes root MFA mandatory anyway.
- [x] **Allow Seoul.** Signed in to the management account: **AWS Organizations** → **Policies** → **Service control policies** → `AdvancedModeRegionRestrictionSecurityControlPolicy` → **Edit policy**. In the statement `"Sid": "RegionFloor"`, add `"ap-northeast-2"` to the `aws:RequestedRegion` list and change nothing else. The other entries (`ap-southeast-2`, `unspecified`, `us-east-1`, `us-west-2`) stay: AWS's project setup relies on them.
- [x] Console only: if a page says "Region Asia Pacific (Seoul) restricted", that's a per-user display setting, not a permission. Set Seoul as the default region in **Unified Settings**.

What not to touch in the organization:

- `ManagedAccountSecurityControlPolicy` (attached to Root): stops accounts from leaving the org or being closed from inside, and protects AWS's roles under the IAM path `/managed/`. It doesn't affect us, as long as our own roles aren't under `/managed/`.
- `BudgetsSpendLimitDeny*` policies: attached to nothing. AWS attaches them when a project spend limit is hit; activation removed spend limits, so they stay dormant.
- `FullAWSAccess`: the default allow-everything baseline that the other policies narrow.

## 5. Sign in from the CLI

Two named profiles, so a command can't land in the wrong account:

```bash
aws configure set region ap-northeast-2 --profile igeo
```

```bash
aws configure set region us-east-1 --profile igeo-mgmt
```

```bash
aws login --profile igeo
```

```bash
aws login --profile igeo-mgmt
```

Each `aws login` opens an account picker in the browser. For `igeo` choose **Igeo Cards**; for `igeo-mgmt` choose the **Management Account** tile that says **AccountFullAccessRole**. **Never choose a tile that says "Account access: root"**: that would give the CLI root credentials. When a session expires, run the same `aws login` again; `aws logout --profile …` ends one early.

```bash
aws sts get-caller-identity --profile igeo
```

- [x] The `Arn` is `arn:aws:sts::<Igeo Cards account id>:assumed-role/AccountFullAccessRole/<session>`, and `aws ec2 describe-availability-zones --profile igeo` lists `ap-northeast-2a` to `2d`.

Terraform uses the same profile through `AWS_PROFILE=igeo`. If it doesn't pick up the `aws login` session, `eval "$(aws configure export-credentials --profile igeo --format env)"` puts the same short-lived credentials into the current shell. That gets checked in the Terraform item.

## 6. Terraform state bucket

Terraform keeps its state (what it created, with IDs) in this bucket. It's made by hand because Terraform can't store its state in a bucket it hasn't created yet.

```bash
STATE_BUCKET="igeo-cards-tfstate-$(openssl rand -hex 4)"
```

```bash
aws s3api create-bucket --bucket "$STATE_BUCKET" --region ap-northeast-2 --create-bucket-configuration LocationConstraint=ap-northeast-2 --profile igeo
```

```bash
aws s3api put-bucket-versioning --bucket "$STATE_BUCKET" --versioning-configuration Status=Enabled --profile igeo
```

```bash
aws s3api get-public-access-block --bucket "$STATE_BUCKET" --profile igeo && aws s3api get-bucket-encryption --bucket "$STATE_BUCKET" --profile igeo && echo "$STATE_BUCKET"
```

- [x] `BlockPublicAcls`, `IgnorePublicAcls`, `BlockPublicPolicy` and `RestrictPublicBuckets` are all `true`, and `SSEAlgorithm` is `AES256`. New buckets have both by default; this only confirms it.
- [x] Note the bucket name. It isn't a secret: it goes in `infra/terraform/` as the backend config. It's `igeo-cards-tfstate-d042f22d`.
- [x] Delete the first, empty state bucket, which was made in First Principles (Sydney) before the move: `aws s3 rb s3://igeo-cards-tfstate-13107da3` with the default profile.

Why these settings:

- **Random suffix:** bucket names are global across all AWS accounts, so a plain `igeo-cards-tfstate` may be taken.
- **Versioning:** HashiCorp recommends it. A bad apply or a deleted state file can be rolled back to an earlier version.
- **No DynamoDB table:** the backend's `use_lockfile = true` locks with a `.tflock` file next to the state. The DynamoDB lock option is deprecated.

## 7. Domain

The live site needs a domain: the HTTPS certificate is issued for a name, and Google sign-in (phase 4) only accepts redirect URLs on a real domain, not an IP address.

- [x] Pick a short name that's easy to type on a phone. Compare the **renewal** price, not only the first-year price. `.com` is the safe default.
- [x] Buy it in Route 53 **in the Igeo Cards account** (Route 53 → **Registered domains** → **Register domains**), so the hosted zone it creates sits next to everything else. The fee goes on the card: AWS credits never cover domain registration.
  - Keep **privacy protection** on, so WHOIS doesn't show your name and address.
  - Turn **auto-renew** on (it was off after registration) and **transfer lock** on, which stops anyone from moving the domain to another registrar: Route 53 → Registered domains → the domain. Both done 2026-12-10 (`aws route53domains enable-domain-auto-renew` / `enable-domain-transfer-lock`, region us-east-1).
  - Click the verification link in the email AWS sends, or the domain is suspended.
- [x] Don't create DNS records yet: the first-deploy item points the domain at the server.

## 8. Done: what to tell Claude

None of these are secrets:

- [x] The state bucket name: `igeo-cards-tfstate-d042f22d`
- [x] The domain: `igeocards.com`, registered in Route 53 in Igeo Cards on 2026-12-10, with its hosted zone created automatically
- [x] Whether the credits carried over: yes, held by the management account

Next is the Terraform item, which creates the budget alert first.

## Sources

- [Compare sign-up options](https://docs.aws.amazon.com/accounts/latest/reference/sign-up-for-aws.html): no root user in project accounts (a Builder ID owns them), IAM users only for programmatic access
- [Register MFA devices](https://docs.aws.amazon.com/accounts/latest/reference/register-mfa-devices.html): MFA on the Builder ID through settings.aws.com
- [Sign in (new experience)](https://docs.aws.amazon.com/accounts/latest/reference/sign-in-new.html): `aws login` and choosing the account
- [Project Regions](https://docs.aws.amazon.com/accounts/latest/reference/project-regions.html): one region per project, picked from the contact address
- [Upgrade your account](https://docs.aws.amazon.com/accounts/latest/reference/upgrade-account.html): one-way upgrade, separate from advanced features
- [Activate advanced features](https://docs.aws.amazon.com/accounts/latest/reference/activate-advanced-features.html): organization, management account, spend limits removed, add regions to `RegionFloor`, can't be reversed
- [SCPs and RCPs for projects](https://docs.aws.amazon.com/accounts/latest/reference/scps-and-rcps-for-projects.html): the region, security and spend-limit policies
- [Create a spend limit](https://docs.aws.amazon.com/accounts/latest/reference/create-spend-limit.html): what spend limits did before activation removed them
- [AWS Promotional Credit terms](https://aws.amazon.com/awscredits/): Route 53 domain registration is an ineligible service
- [Terraform S3 backend](https://developer.hashicorp.com/terraform/language/backend/s3): `use_lockfile`, versioning recommended, DynamoDB locking deprecated
