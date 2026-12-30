# How the Clinicflow AWS deployment was set up

Clinicflow uses one EC2 host for FastAPI and one private PostgreSQL instance on
Amazon RDS in US East (N. Virginia). A GitHub Actions job publishes the app to
Amazon ECR and deploys it through Systems Manager. An EventBridge schedule
deletes the demo stack 21 days after provisioning starts.

## Cost and automatic cleanup

The demo runs in `us-east-1` on a `t3.micro` EC2 instance and a Single-AZ
`db.t4g.micro` RDS instance with one public Elastic IP attached to EC2.
On a paid AWS account, eligible usage draws on available promotional credits.
Uncovered usage and applicable taxes can still incur charges.

EventBridge Scheduler requests deletion of the `clinicflow-demo` stack.
This removes the EC2 host and disk, Elastic IP, ECR images, database secret
and RDS database. All synthetic bookings are discarded without a final
snapshot. The separate `clinicflow-control` stack holds the schedule and IAM
roles. Deployments skip an expired or missing demo stack.
See [AWS scheduling](https://docs.aws.amazon.com/scheduler/latest/UserGuide/schedule-types.html#one-time)
and [CloudFormation deletion policies](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-attribute-deletionpolicy.html).

## What each file does

| File | Purpose |
| --- | --- |
| [`control.yml`](control.yml) | Creates the EC2 runtime and GitHub deployment roles, the role allowed to delete the demo stack, and the one-time deletion schedule. This stack is kept separate from the one it deletes. |
| [`demo.yml`](demo.yml) | Creates EC2, private RDS PostgreSQL, the database secret, the ECR image repository, the firewall settings, and the public Elastic IP. The database, backups, images and EC2 disk are configured for cleanup with the stack. |
| [`setup.ps1`](setup.ps1) | Checks AWS access, selects two subnets in different Availability Zones, checks PostgreSQL availability, and ensures GitHub's OIDC provider exists. It creates the control stack and verifies the schedule before it creates the demo stack. It can also set the GitHub repository variable. |
| [`release.sh`](release.sh) | Runs in GitHub Actions. It checks that the commit is current and the demo is within its lifetime, publishes the image, submits an SSM command, and waits for public HTTPS readiness. |
| [`deploy.sh`](deploy.sh) | Runs on EC2 through Systems Manager. It reads the database secret, tests the candidate container against PostgreSQL, replaces the running container, and configures Caddy to obtain, serve, and renew the public IP certificate. |
| [`.github/workflows/ci.yml`](../../.github/workflows/ci.yml) | Runs tests on PRs and on `main`. A successful run on `main` can deploy. PR runs have no AWS deployment permissions. |
| [`.gitattributes`](../../.gitattributes) | Keeps the AWS Bash scripts in LF format when checked out on Windows. |

The booking code and Dockerfile are the same as the local demo. The old Render
Blueprint was replaced by these AWS files.

## Commands used for setup

Run these from PowerShell in the repository root with AWS CLI v2 and GitHub CLI
installed. For the assisted setup, AWS CLI was unpacked into a temporary folder
and passed to `setup.ps1` using `-Aws`.

```powershell
aws login --profile clinicflow --region us-east-1
gh auth login --hostname github.com --web --git-protocol https
aws cloudformation validate-template --profile clinicflow --region us-east-1 --template-body file://infra/aws/control.yml
aws cloudformation validate-template --profile clinicflow --region us-east-1 --template-body file://infra/aws/demo.yml
./infra/aws/setup.ps1 -Profile clinicflow -ConfigureGitHub
```

The setup script uses `aws cloudformation deploy` for each stack, then reads
stack outputs and sets `AWS_DEPLOY_ROLE_ARN` with `gh variable set`. GitHub Actions
gets temporary AWS credentials from this role. The database password stays in
Secrets Manager and is read by the EC2 host.

The GitHub setup used a feature branch and a separate AWS PR. The repository
rules require a pull request and the **PostgreSQL integration tests** check on
`main`. The check also covers lint, formatting, a Docker build, and validation
of the two CloudFormation templates.

## Do the setup through the web console

1. **Create the GitHub identity provider.** In AWS IAM, open **Identity
   providers → Add provider → OpenID Connect**. Set the provider URL to
   `https://token.actions.githubusercontent.com` and the audience to
   `sts.amazonaws.com`. If the provider already exists with that audience,
   use it. [AWS OIDC setup](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_providers_create_oidc.html)
2. **Create the control stack first.** In CloudFormation in **US East (N.
   Virginia)**, choose **Create stack → With new resources → Upload a template
   file** and upload `control.yml`. Name the stack `clinicflow-control`, leave
   the demo stack name as `clinicflow-demo`, keep the repository's immutable
   `GitHubSubjectPrefix`, and set `DeleteAtUtc` to 21 days ahead in UTC without
   a trailing `Z`. Acknowledge the IAM resources when prompted.
   [GitHub immutable subject claims](https://docs.github.com/en/actions/reference/security/oidc#immutable-subject-claims)
3. **Check the timer.** In **Amazon EventBridge → Scheduler → Schedules**, open
   `clinicflow-demo-delete` in group `clinicflow-demo-expiry`. Confirm that it
   is enabled, uses UTC, and targets CloudFormation `DeleteStack` with
   `StackName` set to `clinicflow-demo`. [AWS Scheduler](https://docs.aws.amazon.com/scheduler/latest/UserGuide/schedule-types.html#one-time)
4. **Create the demo stack.** Upload `demo.yml` in CloudFormation and name the
   stack `clinicflow-demo`. Choose the default VPC and two of its subnets in
   different Availability Zones for RDS. Choose one of those subnets for EC2.
   Enter a supported PostgreSQL 17 minor version and copy `RuntimeProfileName`
   and `DeleteAtUtc` from the control stack's **Outputs**.
5. **Connect GitHub and launch.** In GitHub, go to **Settings → Secrets and
   variables → Actions → Variables** and add `AWS_DEPLOY_ROLE_ARN` using the
   control stack's `GitHubDeployRoleArn` output. When the workflow is on
   `main`, open **Actions → CI → Run workflow** for the first deployment if
   needed. After a normal merge to `main`, GitHub starts deployment once tests pass.
6. **Verify the deploy.** Open the deployment job's URL and check `/health`
   and `/docs`. The actual scheduled deletion was rehearsed on a separate
   stack containing a non-billable security group. CloudFormation reported
   `DELETE_COMPLETE` after the schedule fired, and the temporary test stack
   and control resources were removed.

These screens let you set up the infrastructure without typing shell commands.
GitHub Actions still runs the build and deploy scripts on your behalf. Once
the cutoff arrives, the deployment job cannot recreate the demo stack.
