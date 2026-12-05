# Fleet Dispatch for a first-time operator

Work through the local test before buying a server. Use synthetic routes and photos until the production checks pass.

## 1. Understand the components

| Component | What it does | Where you develop or inspect it |
| --- | --- | --- |
| Git and GitHub | Store the source and identify the exact revision you deploy. | The repository branch is `codex/fleet-local-execution`. A commit is the immutable identifier for one revision. |
| Django and Gunicorn | Django provides the login, admin screens and upload API. Gunicorn runs it in production. | `fleet/`, `operations/` and `templates/`. |
| Driver web app | Drivers open it in their phone browser. It queues photos on the device while offline and uploads when the app can reach the server again. | `static/fleet/`. The service worker and app manifest are served by Django. |
| PostgreSQL | Keeps logins, vans, routes, audits and photo references. | `operations/models.py` defines the tables. `operations/migrations/` records schema changes. |
| Amazon S3 | Holds the actual JPEGs in a private bucket. Django checks each stored photo against its SHA-256 checksum. | `operations/storage.py` contains the storage adapter. The deployment role needs the policy in section 6. |
| Retention worker | Removes eligible database records, S3 photos and audit entries. | `operations/management/commands/expire_operations.py`. The worker scans once per minute. |
| Docker Compose | Starts the app and its supporting processes from one configuration file. | `Dockerfile` builds the app image. `compose.yaml` lists the services. |
| Lightsail, DNS and Caddy | Lightsail runs Docker in London. DNS points the chosen hostname to the server. Caddy serves HTTPS. | AWS and your DNS provider, with the proxy configuration in `deploy/Caddyfile`. |

### Test and develop locally

Install [Git](https://git-scm.com/install/) and [Python 3.12](https://www.python.org/downloads/) on your computer. Then open a terminal and run:

```sh
git clone --branch codex/fleet-local-execution https://github.com/jass111-adlf/drivers-app-.git
cd drivers-app-
git rev-parse HEAD
```

On macOS or Linux, create a virtual environment to keep Fleet Dispatch's Python packages separate from your other projects. Run the following in the project directory. Choose two temporary passwords of at least 12 characters at the prompts. Windows users can use the PowerShell commands in **Run the local demo** in [README.md](README.md).

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
export FLEET_DEMO=1
export FLEET_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(64))')"
export FLEET_DEMO_ADMIN_PASSWORD="$(python -c 'import getpass; print(getpass.getpass("Demo admin password "))')"
export FLEET_DEMO_DRIVER_PASSWORD="$(python -c 'import getpass; print(getpass.getpass("Demo driver password "))')"
python manage.py migrate
python manage.py seed_fleet_demo
python manage.py runserver 127.0.0.1:3000 --noreload --nothreading
```

The local demo uses SQLite and local photo files. Open `http://localhost:3000/login/` and sign in as `dispatcher` or `driver` with the temporary passwords. Run the seed step once on an empty demo database. Press **Ctrl+C** in the server terminal to stop the demo.

For each change, edit the relevant component above and try it in the local browser. Create a migration only when you change the database schema. Check the generated migration into Git with the model change. Run the following commands from the project folder with your Python virtual environment active and `FLEET_DEMO=1` set:

```sh
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test operations
```

Change the service-worker cache version when changing cached driver assets so phones can receive the new files. Test the driver flow with an offline capture and a reconnect. Test the admin page on a separate login. A production release must also pass the server-side checks below.

## 2. Record the business and AWS decisions

| Record before launch | Value or decision |
| --- | --- |
| GitHub source | `https://github.com/jass111-adlf/drivers-app-`, branch `codex/fleet-local-execution`. Use the full deployment commit from the release handover. |
| AWS account and region | Record the account ID you see under the account menu. Use Europe (London), `eu-west-2`, for the instance and bucket. |
| Server | Ubuntu **24.04 LTS**, OS Only. Start with Small-2GB Linux with public IPv4 for the pilot. AWS lists it at US$12/month before separate S3, domain, monitoring and tax costs. |
| Assignment clock | `Europe/London`. An assignment expires 48 elapsed hours after midnight at the end of its assignment date. |
| HTTPS hostname and DNS owner | Record the exact hostname containing `v1distribution`, the name of its DNS provider and who can edit it. `v1distribution-fleet.uk` is a candidate to check with a registrar. |
| Alerts | Record the person and email inbox that will receive and act on web and retention alerts. |
| Backup approval | Record the approving owner, date, and approval of the single-server recovery trade-off before using real data. |

The agreed daily export is a ZIP saved on the administrator's PC. Save it outside cloud-synced folders. Keep instance and disk snapshots, database backups, S3 versioning, replication and account-wide backups of these production resources disabled. The PostgreSQL volume persists across ordinary container restarts. Disk or instance loss can lose live database records and their links to S3 objects, and the downloaded ZIP is an evidence archive. Approve a database and bucket recovery procedure for that case as part of the sign-off. Hosted deletion runs on the first successful scan after the deadline. Monitor and resolve storage failures promptly. Unconfirmed photos on a driver device follow the earlier upload confirmation rule. [Lightsail bundles](https://docs.aws.amazon.com/lightsail/latest/userguide/amazon-lightsail-bundles.html) · [Lightsail snapshots](https://docs.aws.amazon.com/lightsail/latest/userguide/amazon-lightsail-configuring-automatic-snapshots.html)

### Check your US$20 limit in your account

1. Sign in to the business AWS account. Open **Billing and Cost Management → Budgets**. Locate the $20 setting and confirm whether it is an AWS cost budget or a separate limit set elsewhere.
2. Open the budget details. Confirm the account, amount, currency and monthly period. Review **Scope** and any filters. Check whether Lightsail, S3, domain registration, taxes, and any monitoring charges appear in the budget scope. Check the cost options for credits and taxes. An account-wide budget may also count other projects.
3. Check **Alerts** for actual and forecast thresholds, recipients, and notification status. For example, choose an early actual-cost warning at $15 and a forecast warning at $20. Verify the recipient receives AWS's notifications.
4. Review **Actions** separately. A standard budget provides notifications, and AWS notes that billing notifications can lag. The instance actions listed by AWS target EC2 or RDS. Treat the $20 AWS budget as an alert unless you have verified a different enforcement mechanism for your account.
5. Check **Bills** during the pilot. Reconcile the Lightsail line with S3 and any domain or other charges. If $20 is an absolute ceiling, obtain approval of the full cost before launching. The account's actual $20 configuration needs to be checked in your AWS console. [View budgets](https://docs.aws.amazon.com/cost-management/latest/userguide/bcm-lite-view-budget.html) · [Budget filters](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-create-filters.html) · [Budget actions](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-controls.html) · [S3 pricing](https://aws.amazon.com/s3/pricing/)

## 3. Create the Lightsail server and connect

1. In the [Lightsail console](https://lightsail.aws.amazon.com/ls/webapp/home/instances), choose **Create instance**. Choose **Europe (London)**, **Linux/Unix → OS Only → Ubuntu 24.04 LTS**, and the **2 GB public IPv4** plan. Name it `v1distribution-fleet`. Leave automatic snapshots disabled.
2. On the instance's **Networking** tab, allocate and attach a **static IPv4 address**. Record it. Open TCP **80** and **443** for the app and certificate issuance. Limit TCP **22** to the deployment operator's trusted public IP if using SSH from your computer. Check both IPv4 and IPv6 firewall settings if IPv6 is enabled.
3. First try the browser SSH button on the instance's **Connect** tab. The prompt is now running on the server. Run `whoami` and `lsb_release -ds`. For the chosen blueprint, expect `ubuntu` and Ubuntu 24.04 LTS.
4. To use your computer's terminal instead, determine which key pair you selected when creating the server. For the default key, open **Lightsail → account menu → Account → SSH keys → Default keys**. Download the private key for **Europe (London)**. For a custom key, use the private key you saved when you created the key or its matching local pair. Keep the `.pem` in a folder accessible only to your own account. If you lost a custom key, use browser SSH to arrange access with a new public key.
5. On macOS or Linux, adjust the download path and use the static IP from step 2. Before accepting a first-time host key prompt, compare it with the server's key fingerprint from the trusted browser SSH session. The command there is `sudo ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` for an ED25519 prompt.

```sh
chmod 400 ~/Downloads/LightsailDefaultKey-eu-west-2.pem
ssh -i ~/Downloads/LightsailDefaultKey-eu-west-2.pem ubuntu@YOUR_STATIC_IPV4
```

On Windows, use browser SSH for the simplest start, or use the Windows SSH client with the PEM's permissions restricted to your account. [Ubuntu blueprint](https://docs.aws.amazon.com/lightsail/latest/userguide/compare-options-choose-lightsail-instance-image.html) · [Lightsail SSH keys](https://docs.aws.amazon.com/lightsail/latest/userguide/amazon-lightsail-managing-ssh-keys.html) · [Terminal SSH](https://docs.aws.amazon.com/lightsail/latest/userguide/amazon-lightsail-ssh-using-terminal.html)

## 4. Configure DNS before starting HTTPS

1. Confirm you own the domain and can edit its DNS records. Run `nslookup -type=NS YOUR_DOMAIN` to identify the authoritative nameservers and sign in to the DNS provider that operates them. If you do not yet own a suitable domain, first check availability and the registration and renewal price.
2. Check the intended hostname's existing records in that account. If they point to another application, pick an unused hostname containing `v1distribution` or agree a cutover with that application's owner.
3. Create an **A** record for your chosen hostname, pointing to the Lightsail static IPv4. For a subdomain, enter the hostname portion as required by the DNS provider. Create a matching AAAA record only for working IPv6 on the new host.
4. From your own computer, use `nslookup YOUR_HOSTNAME` and verify it resolves to the Lightsail address. Caddy will request a certificate after Docker starts. It needs the correct hostname and public connectivity. [Lightsail DNS](https://docs.aws.amazon.com/lightsail/latest/userguide/lightsail-how-to-create-dns-entry.html)

## 5. Install Docker on the server

Run this block in the **Ubuntu server terminal**. It adds Docker's official Ubuntu 24.04 package repository and installs Git, Docker and Compose. Run it on the fresh server.

```sh
sudo apt-get update
sudo apt-get install -y ca-certificates curl git nano openssl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
sudo tee /etc/apt/sources.list.d/docker.sources >/dev/null <<'DOCKER_REPO'
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: noble
Components: stable
Signed-By: /etc/apt/keyrings/docker.asc
DOCKER_REPO
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo systemctl enable --now docker
sudo docker version
sudo docker compose version
```

Use `sudo docker` on the server for the rest of this guide. The Docker installation should show both client and server versions and report the Docker Compose plugin version. [Docker Engine on Ubuntu](https://docs.docker.com/engine/install/ubuntu/)

## 6. Create the Amazon S3 bucket and its application credential

### Bucket

1. Open **Amazon S3 → General purpose buckets → Create bucket**. Choose **Europe (London)** and a globally unique name, for example `v1distribution-fleet-evidence-<unique-suffix>`. Copy the exact name.
2. Set **Object Ownership** to **Bucket owner enforced**. Enable **Block all public access**. Keep versioning and Object Lock disabled. Choose **SSE-S3** in Default encryption. Create the bucket.
3. Open the bucket and verify the region and settings you selected. Leave replication, backup policies and object retention locks disabled for this bucket.

### Review the IAM policy before you generate keys

Lightsail bucket resource access applies to Lightsail object storage. This app uses an **Amazon S3 general-purpose bucket** and authenticates with a dedicated IAM user on the host. The AWS identity that creates resources is separate from the app's user. [Lightsail bucket resource access](https://docs.aws.amazon.com/lightsail/latest/userguide/amazon-lightsail-configuring-bucket-resource-access.html)

Use the full policy from [deploy/evidence-iam-policy.json](deploy/evidence-iam-policy.json). Its contents follow.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "CheckBucketSettingsAndObjectExistence",
      "Effect": "Allow",
      "Action": [
        "s3:GetBucketPublicAccessBlock",
        "s3:GetBucketVersioning",
        "s3:ListBucket"
      ],
      "Resource": "arn:aws:s3:::REPLACE_WITH_EVIDENCE_BUCKET"
    },
    {
      "Sid": "ManageEvidenceObjects",
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
      "Resource": "arn:aws:s3:::REPLACE_WITH_EVIDENCE_BUCKET/evidence/*"
    }
  ]
}
```

Replace **both** instances of `REPLACE_WITH_EVIDENCE_BUCKET` with the exact name from the S3 console. The first statement reads bucket settings and allows S3 to return a distinct missing-object response. The second manages JPEGs and the synthetic release probe under one prefix. Review the resource names before continuing. [GetPublicAccessBlock permission](https://docs.aws.amazon.com/AmazonS3/latest/API/API_GetPublicAccessBlock.html) · [HeadObject responses](https://docs.aws.amazon.com/AmazonS3/latest/API/API_HeadObject.html)

### Create the policy, IAM user and access key

1. Open **IAM → Policies → Create policy → JSON**. Paste the edited JSON, resolve any validation errors, then continue to review. Name the policy `FleetEvidenceBucketAccess` and create it.
2. Open **IAM → Users → Create user**. Name the user `fleet-evidence-app`. Leave console access disabled. On the permissions screen, choose **Attach policies directly**, select only `FleetEvidenceBucketAccess`, and finish creating the user.
3. Open that user. Under **Permissions**, verify it has the one policy and the bucket matches the app's bucket. Under **Security credentials → Access keys → Create access key**, proceed through the use-case and description screens. Describe it as the Fleet Dispatch production workload key.
4. Save the **access key ID** and **secret access key** in the business password manager at creation. The secret is shown at this step. Enter the values into the private file in section 8. Keep keys out of chat, screenshots and Git. [Create and attach an IAM policy](https://docs.aws.amazon.com/IAM/latest/UserGuide/tutorial_managed-policies.html) · [Manage IAM access keys](https://docs.aws.amazon.com/IAM/latest/UserGuide/access-keys-admin-managed.html)

## 7. Check out and verify the production release

Run on the server. For a first installation, the directory will be empty. For an existing installation, follow the update procedure in section 12.

```sh
sudo install -d -m 0750 -o "$(id -un)" -g "$(id -gn)" /opt/fleet-dispatch
cd /opt/fleet-dispatch
git clone --branch codex/fleet-local-execution https://github.com/jass111-adlf/drivers-app-.git .
git switch --detach FULL_DEPLOYMENT_COMMIT_FROM_HANDOVER
git rev-parse HEAD
ls Dockerfile compose.yaml deploy/production.env.example deploy/evidence-iam-policy.json
ls operations/management/commands/{create_fleet_admin,check_deployment,expire_operations}.py
```

Replace `FULL_DEPLOYMENT_COMMIT_FROM_HANDOVER` with the verified full SHA. Compare the printed SHA with the handover. Proceed only when all the listed files are present.

### What this Compose release contains

| Service | Expected behaviour |
| --- | --- |
| `db` | PostgreSQL 17 starts and becomes healthy. The private `postgres_data` volume stores the database. The init script creates a limited `fleet` login to own the app's schema. |
| `release` | Runs migrations and the S3 probe once. It exits successfully when the schema is current and it has verified writing, reading and removing a synthetic JPEG. |
| `web` | Builds the Django image and serves it with Gunicorn on internal port 8000. Starts after `release` succeeds. |
| `retention` | Starts after `release` succeeds. Its health check reads the timestamp of its most recent successful scan. |
| `proxy` | Caddy listens publicly on TCP 80 and 443. It requests the certificate and forwards HTTPS traffic to `web`. |

The database is reachable only on the internal Docker network. Django uses an application database password. PostgreSQL traffic in this Compose setup stays on the single host's internal network. Keep the production bucket, login, proxy and worker out of the local demo configuration.

## 8. Create the environment file and start production

Still in `/opt/fleet-dispatch`, make the environment file. The dot at the beginning of the filename makes it a hidden file. These commands use the shipped example and preserve a file that already exists.

```sh
umask 077
cp -n deploy/production.env.example .env.production
chmod 600 .env.production
git rev-parse --short=12 HEAD
nano .env.production
```

Fill every value below. Use the revision printed above for `FLEET_RELEASE`. Use the exact hostname without `https://`, a port or a trailing slash. Generate three separate values by running `openssl rand -hex 32` in a private terminal, one time per key. The database password is hexadecimal so Compose can put it into a PostgreSQL connection URL safely.

```dotenv
FLEET_RELEASE=PASTE_THE_12_CHARACTER_COMMIT_ID
FLEET_DOMAIN=YOUR_ACTUAL_V1DISTRIBUTION_HOSTNAME
FLEET_TIME_ZONE=Europe/London
FLEET_EVIDENCE_BUCKET=YOUR_EXACT_BUCKET
AWS_DEFAULT_REGION=eu-west-2
FLEET_SECRET_KEY=PASTE_FIRST_RANDOM_HEX_VALUE
FLEET_DATABASE_PASSWORD=PASTE_SECOND_RANDOM_HEX_VALUE
FLEET_POSTGRES_PASSWORD=PASTE_THIRD_RANDOM_HEX_VALUE
AWS_ACCESS_KEY_ID=PASTE_SCOPED_IAM_ACCESS_KEY_ID
AWS_SECRET_ACCESS_KEY=PASTE_SCOPED_IAM_SECRET_ACCESS_KEY
AWS_SESSION_TOKEN=
```

Leave `AWS_SESSION_TOKEN` blank for the IAM user's access key. Save in Nano with **Ctrl+O**, **Enter**, then **Ctrl+X**. Retain the original database passwords on subsequent restarts. Changing the environment file alone does not rotate a password in an initialized PostgreSQL volume.

Validate, build and start. Use `config --quiet` so Compose checks the configuration without printing interpolated secrets.

```sh
sudo docker compose --env-file .env.production config --quiet
sudo docker compose --env-file .env.production config --services
sudo docker compose --env-file .env.production pull db proxy
sudo docker compose --env-file .env.production build --pull web
sudo docker compose --env-file .env.production up -d --wait --wait-timeout 180
sudo docker compose --env-file .env.production ps -a
sudo docker compose --env-file .env.production logs --tail 30 release
```

Expect the five services in section 7. `db`, `web` and `retention` should be healthy. `proxy` should be running. `release` should show **Exited (0)** and report that the database schema and private evidence storage are ready.

From **your own computer**, load `https://YOUR_HOSTNAME/healthz/` in the browser. It should show `ok` with a valid public HTTPS certificate. Use `https://YOUR_HOSTNAME/login/` to sign in. If the certificate is missing, check DNS, ports 80 and 443, and `sudo docker compose --env-file .env.production logs --tail 50 proxy`. If `release` fails at the S3 check, first check the region, bucket and both access-key entries, followed by the IAM policy. Rerun the start command once the underlying issue is fixed.

## 9. Create the first account and run a phone test

Create the administrator using this **server terminal** command. Type a unique password at the prompt and record it in the password manager.

```sh
sudo docker compose --env-file .env.production exec web \
  python manage.py create_fleet_admin dispatcher --name "Dispatch supervisor"
```

1. On your PC, open `https://YOUR_HOSTNAME/login/` and sign in as `dispatcher`. In **Accounts** add a synthetic driver and in **Vans** add a synthetic van. Use a separate password for the driver. In **New assignment**, choose today's London date and a one-drop route for testing.
2. On an iPhone and an Android phone, open the same HTTPS origin and sign in as the test driver. On iPhone use Safari's **Share → Add to Home Screen**. On Android use Chrome's **Install app** or **Add to Home screen** option. Sign in from the installed app if the browser prompts again.
3. Capture a test photo while offline. Check that the app queues it, then reconnect and verify the upload finishes. Complete the inspections and required delivery photos on the test route and submit it. Use both phone types before inviting drivers.
4. Back on the administrator's PC, open the route and review its evidence. Click **Download day** for that date, save the ZIP to a local folder outside cloud sync and open it to check the route and drop folders. The driver account should receive an access denial if it requests the administrator download URL.

## 10. Prove expiry and preservation of the PC download

Run this before adding real records. Use a **separate synthetic driver and van** for this test so their shift is easy to identify.

1. On **New assignment**, choose the date two calendar days before today's London date. Name it `Retention check` and assign one drop. If that date has already expired, use yesterday instead. Leave the test route open. The driver can access their older open assignments within the retention window.
2. Sign in as the synthetic driver and upload at least one synthetic delivery photo. As the administrator, select that assignment date, review the uploaded photo and download the ZIP to a local PC folder. Note the retention deadline shown on the route's evidence panel.
3. Copy the number from the route address ending in `/operations/routes/NUMBER/`. On the server, replace `123` in the following read-only command with that number. Save the printed shift ID and the test object keys in your temporary verification notes.

```sh
sudo docker compose --env-file .env.production exec -T web python manage.py shell --verbosity 0 <<'PY'
from zoneinfo import ZoneInfo
from operations.models import Photo, Route

route = Route.objects.get(pk=123, name="Retention check")
shift = route.shift
print("Route ID", route.pk, "Shift ID", shift.pk)
print("London expiry", shift.expires_at.astimezone(ZoneInfo("Europe/London")).isoformat())
for photo in shift.photos.filter(state=Photo.State.VERIFIED):
    print("S3 test key", photo.object_key)
PY
```

4. Wait until the printed deadline and a successful worker scan. Confirm the expired route and its audit entries disappear from the admin view. Open the ZIP from the folder on the PC and confirm the file is still there.
5. Verify the database and S3 independently. In the next command, fill in the recorded shift ID and every recorded test key. The script uses the app's own S3 credential and performs read-only checks. A missing-object HTTP **404** is evidence of removal. A **403** is a failed verification requiring a credentials or permissions check.

```sh
sudo docker compose --env-file .env.production exec -T web python manage.py shell --verbosity 0 <<'PY'
from botocore.exceptions import ClientError
from django.conf import settings
import boto3
from operations.models import Audit, Shift

shift_id = 456
keys = ["evidence/456/REPLACE_WITH_THE_TEST_PHOTO_ID.jpg"]
assert not Shift.objects.filter(pk=shift_id).exists(), "Shift still exists"
assert not Audit.objects.filter(shift_id=shift_id).exists(), "Shift audit entries still exist"
s3 = boto3.client("s3")
for key in keys:
    try:
        s3.head_object(Bucket=settings.EVIDENCE_BUCKET, Key=key)
    except ClientError as error:
        if error.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
            raise
    else:
        raise RuntimeError(f"Test photo still exists in S3: {key}")
print("Expired shift, audit entries and recorded S3 photos are gone.")
PY
```

If the rows or photos remain, check `sudo docker compose --env-file .env.production logs --tail 100 retention` and verify `retention` is healthy. Recheck after fixing any S3 or database error and observing a successful scan. A failed scan retries automatically. S3 objects are linked to their deadlines through PostgreSQL. An irrecoverable loss of that database can orphan S3 objects, so the approving owner needs an incident procedure for the bucket. Keep the production test and its real expiry separate from shortened tests on an isolated disposable database.

## 11. Set up monitoring and choose the email destination

The Docker health status checks both web/database availability and retention worker progress. A healthy worker has completed a scan within the last five minutes. Docker shows this status locally. Use an external heartbeat monitor so the nominated inbox is alerted even when the server stops sending checks.

### Set up the external check

1. Create a business-owned project in **Healthchecks.io**. Add a check named `v1distribution-fleet`, using a **simple** schedule with a **1 minute period** and **5 minute grace time**. Confirm your chosen plan's price before activating it.
2. Add an **Email** integration to the project, enter the monitored inbox selected in section 2, complete any confirmation steps, and associate the integration with this check.
3. Copy the check's private UUID ping URL, of the form `https://hc-ping.com/<uuid>`. On the server, create the configuration file and edit it as root.

```sh
sudo touch /etc/fleet-monitor.env
sudo chmod 600 /etc/fleet-monitor.env
sudo nano /etc/fleet-monitor.env
```

Enter the actual values:

```dotenv
FLEET_MONITOR_HOST=YOUR_ACTUAL_HTTPS_HOSTNAME
FLEET_MONITOR_PING_URL=https://hc-ping.com/YOUR_PRIVATE_CHECK_UUID
```

The provided `deploy/monitor.sh` checks the retention container and the app's HTTPS health from the host. It sends a success or failure signal to Healthchecks.io. The monitor receives status only. Use your PC to test public DNS and firewall connectivity separately. [Healthchecks.io pricing](https://healthchecks.io/pricing/) · [Simple schedules](https://healthchecks.io/docs/configuring_checks/) · [Ping and failure endpoints](https://healthchecks.io/docs/http_api/)

### Schedule the check

On the server, open `sudo nano /etc/systemd/system/fleet-monitor.service` and paste this unit file.

```ini
[Unit]
Description=Check Fleet Dispatch and report health
After=docker.service network-online.target

[Service]
Type=oneshot
WorkingDirectory=/opt/fleet-dispatch
EnvironmentFile=/etc/fleet-monitor.env
ExecStart=/bin/sh /opt/fleet-dispatch/deploy/monitor.sh
```

Open `sudo nano /etc/systemd/system/fleet-monitor.timer` and paste this unit file.

```ini
[Unit]
Description=Check Fleet Dispatch every minute

[Timer]
OnBootSec=1min
OnUnitActiveSec=1min

[Install]
WantedBy=timers.target
```

Enable and check:

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now fleet-monitor.timer
sudo systemctl start fleet-monitor.service
sudo systemctl status fleet-monitor.timer
sudo journalctl -u fleet-monitor.service --since "10 minutes ago"
```

Wait for the external check to show **Up**. To test the recipient without interrupting the app, send one synthetic failure signal, check the alert inbox, then start the service again to send recovery. Run this only after notifying the person receiving the test alert.

```sh
sudo sh -c '. /etc/fleet-monitor.env
  printf "url = \"%s/fail\"\n" "$FLEET_MONITOR_PING_URL" |
  curl --config - --fail --silent --show-error --max-time 10 --output /dev/null'
sudo systemctl start fleet-monitor.service
```

## 12. Update the app and connect other services

### Updates and maintenance

1. On your computer, make the change in a new Git branch and run the local tests from section 1. Review and publish the intended release commit.
2. On the server, run `git status --short` and review any pending changes, then `git fetch origin`. Check out the new verified SHA with `git switch --detach FULL_NEW_SHA`. Update only `FLEET_RELEASE` in `.env.production` to the new 12-character commit ID. Keep credentials and the hostname stable.
3. In a maintenance window, build the new image, review the migration plan and repeat the Compose startup and web/S3 checks. The migration-plan command for the newly built image is `sudo docker compose --env-file .env.production run --rm --no-deps release python manage.py migrate --plan`.
4. Rotate the S3 key by creating a second key on the restricted IAM user, entering it on the server, recreating the app services and verifying the S3 probe. Then deactivate and remove the old key in IAM. A web rollback needs a prior build compatible with the database's current schema.
5. Watch memory during a real 30-driver pilot and a full-day ZIP export before confirming the server size. Review the AWS bill after the pilot.

### Other deployment services

| Service | Procedure |
| --- | --- |
| GitHub build integration or private image registry | Give the chosen service read access to the repository or pull access to a private image. Build the repo's Dockerfile from the verified SHA. Supply runtime secrets through the host or platform secret store. |
| Managed PostgreSQL | Create a dedicated database and a schema-owner account with no server superuser privilege. Set `DATABASE_URL` with percent-encoded credentials. Use private networking and `FLEET_DATABASE_SSLMODE=verify-full` with `PGSSLROOTCERT` pointing to the provider's trusted CA bundle when supported. Verify that provider backups and expiry match the business decision before storing real records there. |
| Managed HTTPS proxy | Route HTTPS for the exact hostname to port 8000. Set `FLEET_ALLOWED_HOSTS`, `FLEET_TRUSTED_ORIGINS` and `FLEET_TRUST_PROXY=1` when the trusted proxy overwrites `X-Forwarded-Proto`. Allow a 5 MiB JPEG request and streamed ZIP downloads. Use HTTPS `/healthz/` for the web/database probe. |
| Release job and worker | Run `python manage.py migrate --noinput` and then `python manage.py check_deployment` in a release job. Start the new web service and one always-on worker only when both pass. Use `python manage.py expire_operations --apply --watch --heartbeat-file /tmp/fleet-retention.alive` for the worker and the shipped heartbeat probe for monitoring. |
| Other object storage | Verify private access, persisted SHA-256 checksums and confirmed deletion against that provider's API before switching. The supplied adapter is verified against the Amazon S3 contract. |
